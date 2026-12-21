"""策略调用止损 helper 的端到端止损闭环测试（issue #33）。

只通过公开 ``run_backtest`` 入口与公开止损 helper 验收：脚本 Policy 只读收到的
Observation，调用 ``initial_stop_price`` 为开仓给出对齐 tick 的止损，随后调用
``trailing_stop_price`` 在达到 1R 后把止损移到成本价、再按当次新确认分形收紧，
把返回值放入 ``stop_updates``；环境通过正常校验并保存新止损，更新从下一根起按
开盘跳空或盘中止损规则成交，最终批次、成交、已实现权益与执行报告和手算一致。
另验证不调用 helper、由策略直接给出合法绝对止损价的 Policy 也按同一环境规则
运行，证明止损算法属于策略选择而非环境写死的规则。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest

from app.domain.backtest import run_backtest
from app.domain.enums import Direction
from app.domain.environment import AlwaysTradable, InstrumentSpec
from app.domain.stop_loss import initial_stop_price, trailing_stop_price
from app.domain.strategy import (
    Action,
    Bar,
    Observation,
    Open,
    StopUpdate,
)
from tests.backtest_env import environment_for_bars

TZ = timezone(timedelta(hours=8))
BASE_TS = datetime(2026, 1, 5, 9, 0, tzinfo=TZ)
KEY = "rb2410.XSGE"
MIRROR_AXIS = Decimal("200")


def make_spec(**overrides: Any) -> InstrumentSpec:
    values: dict[str, Any] = {
        "instrument_key": KEY,
        "price_tick": Decimal("1"),
        "min_trade_unit": 1,
        "slippage": Decimal("1"),
        "fee_per_unit": Decimal("2"),
    }
    values.update(overrides)
    return InstrumentSpec(**values)


def make_bar(
    index: int,
    *,
    open: Decimal = Decimal("100"),
    high: Decimal = Decimal("101"),
    low: Decimal = Decimal("99"),
    close: Decimal = Decimal("100"),
) -> Bar:
    return Bar(
        ts=BASE_TS + timedelta(minutes=index),
        open=open,
        high=high,
        low=low,
        close=close,
        volume=Decimal("1000"),
        amount=Decimal("100000"),
    )


def mirror_bar(bar: Bar) -> Bar:
    """围绕 200 镜像 OHLC，把多头场景变换为空头镜像场景。"""
    return Bar(
        ts=bar.ts,
        open=MIRROR_AXIS - bar.open,
        high=MIRROR_AXIS - bar.low,
        low=MIRROR_AXIS - bar.high,
        close=MIRROR_AXIS - bar.close,
        volume=bar.volume,
        amount=bar.amount,
    )


def lifecycle_bars(*, trigger: str) -> list[Bar]:
    """构造多头止损闭环场景；bar 0–14 预热出 ATR14=2，bar 15 入场，之后走完跟踪路径。"""
    bars = [make_bar(index) for index in range(15)]
    bars.extend(
        [
            make_bar(15),
            make_bar(
                16,
                open=Decimal("104"),
                high=Decimal("107"),
                low=Decimal("104"),
                close=Decimal("106"),
            ),
            make_bar(
                17,
                open=Decimal("103"),
                high=Decimal("104"),
                low=Decimal("103"),
                close=Decimal("103"),
            ),
            make_bar(
                18,
                open=Decimal("104"),
                high=Decimal("105"),
                low=Decimal("104"),
                close=Decimal("104"),
            ),
        ]
    )
    if trigger == "gap":
        bars.append(
            make_bar(
                19,
                open=Decimal("101.5"),
                high=Decimal("102"),
                low=Decimal("101.5"),
                close=Decimal("101.5"),
            )
        )
    else:
        bars.append(
            make_bar(
                19,
                open=Decimal("103"),
                high=Decimal("103"),
                low=Decimal("101.5"),
                close=Decimal("102"),
            )
        )
    return bars


class HelperDrivenPolicy:
    """只读 Observation、显式调用公开止损 helper 的脚本 Policy。"""

    def __init__(self, *, direction: Direction, spec: InstrumentSpec) -> None:
        self.direction = direction
        self.spec = spec
        self.observations: list[Observation] = []
        self.open_requested = False

    def __call__(self, observation: Observation) -> Action:
        self.observations.append(observation)
        window = observation.features[KEY]
        if not observation.positions:
            if self.open_requested:
                return Action()
            stop_price = initial_stop_price(
                window,
                direction=self.direction,
                reference_price=window.bars[-1].close,
                price_tick=self.spec.price_tick,
            )
            if stop_price is None:
                return Action()
            self.open_requested = True
            return Action(opens=[Open(instrument_key=KEY, stop_price=stop_price)])
        lot = observation.positions[0]
        stop_price = trailing_stop_price(
            lot, window, price_tick=self.spec.price_tick
        )
        if stop_price is None:
            return Action()
        return Action(stop_updates=[StopUpdate(lot_id=lot.lot_id, stop_price=stop_price)])


@pytest.mark.parametrize("direction", [Direction.LONG, Direction.SHORT])
@pytest.mark.parametrize("trigger", ["gap", "intraday"])
def test_helper_policy_end_to_end_stop_lifecycle(
    direction: Direction, trigger: str
) -> None:
    # 15 根预热 bar 的 true range 恒为 2，ATR14 = 2；窗口内无合格分形走 2×ATR 兜底：
    # 多头参考收盘 100 → 100 − 2×2 = 96，空头镜像 100 + 2×2 = 104。
    # bar15 开盘 100，滑点 1 → 多头入场 101、空头入场 99；风险距离均为 5。
    # 预算 100000×2% ÷ 5 = 400 手，开仓费用 400×2 = 800。
    # bar16 有利极值达到 1R（多头 107 ≥ 101+5，空头 93 ≤ 99−5），
    # trailing helper 只给保守对齐 tick 的成本价 101（空头 99），不叠加当次分形。
    # bar17 为中间根：多头低点 103 严格低于左右 104/104，空头高点 97 严格高于 96/96；
    # bar18 收盘确认后候选 103 − 0.25×ATR18 ≈ 102.41 向下对齐 tick 1 得 102
    # （空头 97 + 0.25×ATR18 ≈ 97.59 向上对齐得 98），严格收紧当前止损 101/99。
    long_bars = lifecycle_bars(trigger=trigger)
    bars = long_bars if direction is Direction.LONG else [mirror_bar(b) for b in long_bars]
    spec = make_spec()
    policy = HelperDrivenPolicy(direction=direction, spec=spec)

    backtest_environment = environment_for_bars(
        bars,
        instrument_specs=spec,
        tradability=AlwaysTradable(),
    )
    result = run_backtest(
        environment=backtest_environment,
        bars=bars,
        initial_capital=Decimal("100000"),
        lookback_bars=5,
        policy=policy,
    )

    is_long = direction is Direction.LONG
    entry_price = Decimal("101") if is_long else Decimal("99")
    initial_stop = Decimal("96") if is_long else Decimal("104")
    cost_stop = entry_price
    tight_stop = Decimal("102") if is_long else Decimal("98")
    favorable_after_entry = Decimal("101") if is_long else Decimal("99")
    favorable_after_1r = Decimal("107") if is_long else Decimal("93")
    available_after_entry = (
        Decimal("58800") if is_long else Decimal("59600")
    )
    if trigger == "gap":
        exit_price = Decimal("100.5") if is_long else Decimal("99.5")
        reason = "开盘跳空触发保护性止损"
        realized_pnl = Decimal("-1800")
        final_equity = Decimal("98200")
        month_realized_loss = Decimal("1800")
    else:
        exit_price = entry_price
        reason = "最低价触及保护性止损" if is_long else "最高价触及保护性止损"
        realized_pnl = Decimal("-1600")
        final_equity = Decimal("98400")
        month_realized_loss = Decimal("1600")

    # 最后第 19 根不调用 Policy，因此策略共收到 bar 0–18 的 19 份 Observation。
    assert len(policy.observations) == 19
    at_decision = policy.observations[14]
    assert at_decision.as_of == bars[14].ts
    assert at_decision.features[KEY].atr14 == Decimal("2")
    assert at_decision.positions == ()

    # bar15 按 helper 给出的初始止损成交并登记批次，环境原样保存止损价。
    after_entry = policy.observations[15]
    assert len(after_entry.positions) == 1
    lot = after_entry.positions[0]
    assert lot.lot_id == 1
    assert lot.instrument_key == KEY
    assert lot.direction is direction
    assert lot.entry_time == bars[15].ts
    assert lot.entry_price == entry_price
    assert lot.remaining_qty == 400
    assert lot.initial_stop == initial_stop
    assert lot.current_stop == initial_stop
    assert lot.favorable_extreme == favorable_after_entry
    assert after_entry.account.initial_capital == Decimal("100000")
    assert after_entry.account.realized_equity == Decimal("100000")
    assert after_entry.account.available_funds == available_after_entry
    assert after_entry.account.month_start_equity == Decimal("100000")
    assert after_entry.account.monthly_limit == Decimal("6000")
    assert after_entry.account.month_realized_loss == Decimal("0")
    assert after_entry.account.month_reserved_risk == Decimal("2000")

    # bar16 收盘已有 1R 有利极值，但成本价更新要到下一根才生效。
    at_1r = policy.observations[16]
    assert at_1r.positions[0].current_stop == initial_stop
    assert at_1r.positions[0].initial_stop == initial_stop
    assert at_1r.positions[0].favorable_extreme == favorable_after_1r

    # bar17 已应用成本价止损；当次窗口中间根不是新分形，不再更新。
    at_cost = policy.observations[17]
    assert at_cost.positions[0].initial_stop == initial_stop
    assert at_cost.positions[0].current_stop == cost_stop
    assert at_cost.positions[0].favorable_extreme == favorable_after_1r

    # bar18 收盘只用当次新确认分形给出更紧止损，同样下一根才生效。
    at_fractal = policy.observations[18]
    assert at_fractal.positions[0].initial_stop == initial_stop
    assert at_fractal.positions[0].current_stop == cost_stop

    assert [record.kind for record in result.executions] == [
        "open",
        "stop_update",
        "stop_update",
        "stop_loss",
    ]
    open_record = result.executions[0]
    assert open_record.instrument_key == KEY
    assert open_record.lot_id == 1
    assert open_record.price == entry_price
    assert open_record.qty == 400
    assert open_record.fee == Decimal("800")
    assert open_record.realized_pnl is None

    cost_record = result.executions[1]
    assert cost_record.instrument_key == KEY
    assert cost_record.lot_id == 1
    assert cost_record.reason == "止损收紧"
    assert cost_record.price == cost_stop
    assert cost_record.qty is None
    assert cost_record.fee is None
    assert cost_record.realized_pnl is None

    tight_record = result.executions[2]
    assert tight_record.instrument_key == KEY
    assert tight_record.lot_id == 1
    assert tight_record.reason == "止损收紧"
    assert tight_record.price == tight_stop

    # 下一根 bar19 按更新后的当前止损触发开盘跳空或盘中止损并全量退出。
    stop_record = result.executions[3]
    assert stop_record.instrument_key == KEY
    assert stop_record.lot_id == 1
    assert stop_record.reason == reason
    assert stop_record.price == exit_price
    assert stop_record.qty == 400
    assert stop_record.fee == Decimal("800")
    assert stop_record.realized_pnl == realized_pnl

    final = result.final_observation
    assert final.as_of == bars[19].ts
    assert final.positions == ()
    assert final.account.initial_capital == Decimal("100000")
    assert final.account.realized_equity == final_equity
    assert final.account.available_funds == final_equity
    assert final.account.month_start_equity == Decimal("100000")
    assert final.account.monthly_limit == Decimal("6000")
    assert final.account.month_realized_loss == month_realized_loss
    assert final.account.month_reserved_risk == Decimal("0")
    assert final.last_execution == tuple(result.executions[2:])


def test_policy_with_direct_absolute_stop_works_without_helpers() -> None:
    bars = [
        make_bar(0),
        make_bar(1),
        make_bar(
            2,
            open=Decimal("99"),
            high=Decimal("100"),
            low=Decimal("97"),
            close=Decimal("98"),
        ),
    ]
    spec = make_spec(slippage=Decimal("0"), fee_per_unit=Decimal("0"))

    class DirectPolicy:
        """不调用任何 helper，直接给出合法绝对止损价的策略。"""

        def __init__(self) -> None:
            self.observations: list[Observation] = []

        def __call__(self, observation: Observation) -> Action:
            self.observations.append(observation)
            if not observation.positions and observation.as_of == bars[0].ts:
                return Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("98"))])
            return Action()

    policy = DirectPolicy()
    backtest_environment = environment_for_bars(
        bars,
        instrument_specs=spec,
        tradability=AlwaysTradable(),
    )
    result = run_backtest(
        environment=backtest_environment,
        bars=bars,
        initial_capital=Decimal("100000"),
        lookback_bars=5,
        policy=policy,
    )

    # bar0 只有一根 bar，ATR14 为空且 helper 无法给出初始止损；环境仍接受并保存
    # 策略直接给出的合法绝对止损价，随后按同一保护性止损规则运行。
    first_observation = policy.observations[0]
    assert first_observation.features[KEY].atr14 is None
    assert (
        initial_stop_price(
            first_observation.features[KEY],
            direction=Direction.LONG,
            reference_price=Decimal("100"),
            price_tick=spec.price_tick,
        )
        is None
    )

    after_entry = policy.observations[1]
    assert len(after_entry.positions) == 1
    lot = after_entry.positions[0]
    assert lot.lot_id == 1
    assert lot.direction is Direction.LONG
    assert lot.entry_price == Decimal("100")
    assert lot.remaining_qty == 1000
    assert lot.initial_stop == Decimal("98")
    assert lot.current_stop == Decimal("98")

    assert [record.kind for record in result.executions] == ["open", "stop_loss"]
    open_record, stop_record = result.executions
    assert open_record.price == Decimal("100")
    assert open_record.qty == 1000
    assert open_record.fee == Decimal("0")
    assert stop_record.reason == "最低价触及保护性止损"
    assert stop_record.price == Decimal("98")
    assert stop_record.qty == 1000
    assert stop_record.fee == Decimal("0")
    assert stop_record.realized_pnl == Decimal("-2000")

    final = result.final_observation
    assert final.positions == ()
    assert final.account.realized_equity == Decimal("98000")
    assert final.account.available_funds == Decimal("98000")
    assert final.account.month_realized_loss == Decimal("2000")
    assert final.account.month_reserved_risk == Decimal("0")
    assert final.last_execution == (stop_record,)
