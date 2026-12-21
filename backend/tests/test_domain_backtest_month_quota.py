"""v1 月剩余风险额度封顶、缩仓与禁开测试（issue #22）。

只通过公开 ``run_backtest`` 入口验收：当月剩余风险额度等于
``monthly_limit − month_realized_loss − month_reserved_risk``，可为负且不截为零；
新开仓数量上限同时来自 2% 单笔预算、当月剩余额度除以每单位风险与可用资金可负担
数量，三者取最小后向下取到最小交易单位；额度不足时向下缩仓，缩到不足一个最小
交易单位就跳过并说明原因；剩余额度不为正时当月不再新开仓，已有持仓不被自动平仓，
止损、调止损与平仓仍按原规则执行；计划风险与额度占用只按实际入场价与止损价差乘
实际数量计算，不预估费用或额外滑点。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from app.domain.backtest import BacktestResult, run_backtest
from app.domain.enums import Direction
from app.domain.environment import AlwaysTradable, InstrumentSpec, Tradability
from app.domain.strategy import (
    Action,
    Bar,
    Close,
    Observation,
    Open,
    StopUpdate,
)
from tests.backtest_env import environment_for_bars

TZ = timezone(timedelta(hours=8))
BASE_TS = datetime(2026, 1, 5, 9, 0, tzinfo=TZ)
KEY = "rb2410.XSGE"


def make_spec(**overrides: Any) -> InstrumentSpec:
    values: dict[str, Any] = {
        "instrument_key": KEY,
        "price_tick": Decimal("1"),
        "min_trade_unit": 1,
        "slippage": Decimal("0"),
        "fee_per_unit": Decimal("0"),
    }
    values.update(overrides)
    return InstrumentSpec(**values)


def make_bar(index: int = 0, **overrides: Any) -> Bar:
    values: dict[str, Any] = {
        "ts": BASE_TS + timedelta(minutes=index),
        "open": Decimal("100"),
        "high": Decimal("101"),
        "low": Decimal("99"),
        "close": Decimal("100"),
        "volume": Decimal("1000"),
        "amount": Decimal("100000"),
    }
    values.update(overrides)
    return Bar(**values)


def standard_bar(index: int, **overrides: Any) -> Bar:
    values: dict[str, Any] = {
        "open": Decimal("100"),
        "high": Decimal("101"),
        "low": Decimal("99"),
        "close": Decimal("100"),
    }
    values.update(overrides)
    return make_bar(index, **values)


class ScriptedPolicy:
    """按调用序号返回预设 Action，并记录收到的 Observation。"""

    def __init__(self, actions: dict[int, Action] | None = None) -> None:
        self.actions = actions or {}
        self.observations: list[Observation] = []

    def __call__(self, observation: Observation) -> Action:
        index = len(self.observations)
        self.observations.append(observation)
        return self.actions.get(index, Action())


def run(
    bars: list[Bar],
    *,
    spec: InstrumentSpec | None = None,
    capital: Decimal = Decimal("100000"),
    lookback_bars: int = 5,
    policy: Any = None,
    tradability: Tradability | None = None,
) -> BacktestResult:
    backtest_environment = environment_for_bars(
        bars,
        instrument_specs=make_spec() if spec is None else spec,
        tradability=AlwaysTradable() if tradability is None else tradability,
    )
    return run_backtest(
        environment=backtest_environment,
        bars=bars,
        initial_capital=capital,
        lookback_bars=lookback_bars,
        policy=ScriptedPolicy() if policy is None else policy,
    )


def test_month_remaining_quota_caps_and_floors_new_open_quantity() -> None:
    """月剩余额度比 2% 预算更紧时按额度缩仓，并向下取到最小交易单位。"""
    bars = [
        standard_bar(0, close=Decimal("100")),
        standard_bar(1, close=Decimal("100")),
        make_bar(
            2,
            open=Decimal("75"),
            high=Decimal("76"),
            low=Decimal("74"),
            close=Decimal("75"),
        ),
        make_bar(
            3,
            open=Decimal("75"),
            high=Decimal("76"),
            low=Decimal("74"),
            close=Decimal("75"),
        ),
        make_bar(
            4,
            open=Decimal("75"),
            high=Decimal("76"),
            low=Decimal("74"),
            close=Decimal("75"),
        ),
    ]
    spec = make_spec(min_trade_unit=100)
    policy = ScriptedPolicy(
        {
            0: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("90"))]),
            2: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("66"))]),
            3: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("65"))]),
        }
    )

    result = run(bars, spec=spec, policy=policy)
    observations = [*policy.observations, result.final_observation]

    # bar1：多头 200 单位 @100、止损 90，计划风险 10 × 200 = 2000；
    # 月限额 6000，剩余额度 4000。
    after_first_open = observations[1]
    assert after_first_open.positions[0].remaining_qty == 200
    assert after_first_open.account.monthly_limit == Decimal("6000")
    assert after_first_open.account.month_realized_loss == Decimal("0")
    assert after_first_open.account.month_reserved_risk == Decimal("2000")

    # bar2 开盘跳空 75 触发止损：净亏 (75 − 100) × 200 = 5000，权益 95000；
    # 月已实现亏损 5000，剩余额度 6000 − 5000 = 1000。
    after_stop = observations[2]
    assert after_stop.positions == ()
    assert after_stop.account.realized_equity == Decimal("95000")
    assert after_stop.account.month_realized_loss == Decimal("5000")
    assert after_stop.account.month_reserved_risk == Decimal("0")

    # bar3 新开止损 66、入场 75，每单位风险 9：
    # 2% 预算 1900 / 9 -> 向下取最小单位 200；月额度 1000 / 9 = 111.11；
    # 两者取小再向下取到最小交易单位 100 单位，实际占用 9 × 100 = 900 < 1000。
    after_scaled_open = observations[3]
    assert len(after_scaled_open.positions) == 1
    lot = after_scaled_open.positions[0]
    assert lot.lot_id == 2
    assert lot.direction is Direction.LONG
    assert lot.entry_price == Decimal("75")
    assert lot.current_stop == Decimal("66")
    assert lot.remaining_qty == 100
    assert after_scaled_open.account.month_reserved_risk == Decimal("900")
    assert after_scaled_open.account.month_realized_loss == Decimal("5000")

    # bar4 再开仓：剩余额度约定为 100 正数，但不足一个最小交易单位对应的风险；
    # 预算足够也被跳过并说明原因，已有持仓不被自动平仓。
    final = result.final_observation
    assert [item.lot_id for item in final.positions] == [2]
    assert final.positions[0].remaining_qty == 100
    assert final.last_execution is not None
    skipped = final.last_execution[0]
    assert skipped.kind == "skipped"
    assert skipped.reason == "当月剩余风险额度不足一个最小交易单位"
    assert skipped.instrument_key == KEY
    assert final.account.month_reserved_risk == Decimal("900")

    assert [record.kind for record in result.executions] == [
        "open",
        "stop_loss",
        "open",
        "skipped",
    ]
    assert [record.qty for record in result.executions] == [200, 200, 100, None]


def test_month_quota_uses_actual_entry_price_without_fee_inflation() -> None:
    """额度只按实际入场价与止损价差乘数量占用，不把费用或额外滑点算进风险。"""
    bars = [
        standard_bar(0, close=Decimal("100")),
        standard_bar(1, close=Decimal("100")),
        make_bar(
            2,
            open=Decimal("83"),
            high=Decimal("84"),
            low=Decimal("82"),
            close=Decimal("83"),
        ),
        make_bar(
            3,
            open=Decimal("83"),
            high=Decimal("84"),
            low=Decimal("82"),
            close=Decimal("83"),
        ),
        make_bar(
            4,
            open=Decimal("83"),
            high=Decimal("84"),
            low=Decimal("82"),
            close=Decimal("83"),
        ),
    ]
    spec = make_spec(
        price_tick=Decimal("0.01"),
        slippage=Decimal("0.5"),
        fee_per_unit=Decimal("2"),
    )
    policy = ScriptedPolicy(
        {
            0: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("90"))]),
            2: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("73"))]),
        }
    )

    result = run(bars, spec=spec, policy=policy)
    observations = [*policy.observations, result.final_observation]

    # 首笔：入场 100.5、止损 90，风险 10.5 -> 预算 190 单位，开仓费 380；
    # bar2 开盘跳空 83 触发止损，成交 82.5，净亏 (82.5 − 100.5) × 190 − 380 − 380
    # = −4180，权益 95820，月已实现亏损 4180，剩余额度 6000 − 4180 = 1820。
    after_stop = observations[2]
    assert after_stop.positions == ()
    assert after_stop.account.realized_equity == Decimal("95820")
    assert after_stop.account.month_realized_loss == Decimal("4180")
    assert after_stop.account.month_reserved_risk == Decimal("0")

    # 第二笔：决策收盘 83、止损 73，入场 83.5，每单位风险 10.5（含实际入场滑点）；
    # 2% 预算 1916.4 / 10.5 -> 182 单位；月额度 1820 / 10.5 -> 173 单位（额度更紧）。
    # 费用与额外滑点不预估进计划风险，占用恰为 10.5 × 173 = 1816.5。
    after_open = observations[3]
    assert len(after_open.positions) == 1
    lot = after_open.positions[0]
    assert lot.lot_id == 2
    assert lot.entry_price == Decimal("83.5")
    assert lot.current_stop == Decimal("73")
    assert lot.remaining_qty == 173
    assert after_open.account.month_reserved_risk == Decimal("10.5") * Decimal("173")
    assert after_open.account.month_reserved_risk == Decimal("1816.5")
    assert after_open.account.month_realized_loss == Decimal("4180")
    expected_available = (
        Decimal("95820")
        - Decimal("173") * Decimal("83.5")
        - Decimal("173") * Decimal("2")
    )
    assert after_open.account.available_funds == expected_available
    assert after_open.account.available_funds == Decimal("81028.5")

    assert [record.kind for record in result.executions] == [
        "open",
        "stop_loss",
        "open",
    ]
    assert result.executions[0].qty == 190
    assert result.executions[0].price == Decimal("100.5")
    assert result.executions[0].fee == Decimal("380")
    assert result.executions[1].realized_pnl == Decimal("-4180")
    assert result.executions[2].qty == 173
    assert result.executions[2].price == Decimal("83.5")
    assert result.executions[2].fee == Decimal("346")
    assert result.final_observation.account.month_reserved_risk == Decimal("1816.5")


def test_negative_month_quota_blocks_opens_but_allows_stop_updates_and_closes() -> None:
    """月剩余额度为负也不截零；只挡新开仓，止损、调止损与平仓照常执行。"""
    bars = [
        standard_bar(0, close=Decimal("100")),
        standard_bar(1, close=Decimal("100")),
        make_bar(
            2,
            open=Decimal("70"),
            high=Decimal("71"),
            low=Decimal("69"),
            close=Decimal("70"),
        ),
        make_bar(
            3,
            open=Decimal("70"),
            high=Decimal("71"),
            low=Decimal("69"),
            close=Decimal("70"),
        ),
        make_bar(
            4,
            open=Decimal("70"),
            high=Decimal("71"),
            low=Decimal("69"),
            close=Decimal("70"),
        ),
    ]
    policy = ScriptedPolicy(
        {
            0: Action(
                opens=[
                    Open(instrument_key=KEY, stop_price=Decimal("90")),
                    Open(instrument_key=KEY, stop_price=Decimal("60")),
                ]
            ),
            2: Action(
                stop_updates=[StopUpdate(lot_id=2, stop_price=Decimal("65"))],
                opens=[Open(instrument_key=KEY, stop_price=Decimal("60"))],
            ),
            3: Action(closes=[Close(lot_id=2)]),
        }
    )

    result = run(bars, policy=policy)
    observations = [*policy.observations, result.final_observation]

    # bar1：批次 1 风险 10 × 200 = 2000；批次 2 风险 40 × 50 = 2000；
    # 合计占用 4000，月限额 6000，剩余额度 2000。
    after_open = observations[1]
    assert [(lot.lot_id, lot.remaining_qty) for lot in after_open.positions] == [
        (1, 200),
        (2, 50),
    ]
    assert after_open.account.month_reserved_risk == Decimal("4000")

    # bar2 开盘 70：批次 1 跳空止损净亏 (70 − 100) × 200 = −6000；
    # 批次 2 止损 60 未触发并保留，占用 (100 − 60) × 50 = 2000。
    # 剩余额度 = 6000 − 6000 − 2000 = −2000，可为负且不截为零。
    after_gap_loss = observations[2]
    assert [(lot.lot_id, lot.current_stop) for lot in after_gap_loss.positions] == [
        (2, Decimal("60"))
    ]
    assert after_gap_loss.account.realized_equity == Decimal("94000")
    assert after_gap_loss.account.monthly_limit == Decimal("6000")
    assert after_gap_loss.account.month_realized_loss == Decimal("6000")
    assert after_gap_loss.account.month_reserved_risk == Decimal("2000")
    remaining = (
        after_gap_loss.account.monthly_limit
        - after_gap_loss.account.month_realized_loss
        - after_gap_loss.account.month_reserved_risk
    )
    assert remaining == Decimal("-2000")

    # bar3：调止损 60 -> 65 正常生效，占用重算 (100 − 65) × 50 = 1750；
    # 同根新开仓因剩余额度 −1750 不为正被跳过，批次 2 不被自动平仓。
    after_update = observations[3]
    assert len(after_update.positions) == 1
    assert after_update.positions[0].lot_id == 2
    assert after_update.positions[0].current_stop == Decimal("65")
    assert after_update.account.month_reserved_risk == Decimal("1750")
    assert after_update.last_execution is not None
    assert [record.kind for record in after_update.last_execution] == [
        "stop_update",
        "skipped",
    ]
    skipped = after_update.last_execution[1]
    assert skipped.reason == "当月剩余风险额度不为正"
    assert skipped.instrument_key == KEY

    # bar4：月额度仍为负，平仓批次 2 照常按开盘 70 成交，净亏 1500，权益 92500。
    final = result.final_observation
    assert final.positions == ()
    assert final.account.realized_equity == Decimal("92500")
    assert final.account.month_realized_loss == Decimal("7500")
    assert final.account.month_reserved_risk == Decimal("0")
    assert final.last_execution is not None
    close_record = final.last_execution[0]
    assert close_record.kind == "close"
    assert close_record.lot_id == 2
    assert close_record.price == Decimal("70")
    assert close_record.qty == 50
    assert close_record.realized_pnl == Decimal("-1500")

    assert [record.kind for record in result.executions] == [
        "open",
        "open",
        "stop_loss",
        "stop_update",
        "skipped",
        "close",
    ]
