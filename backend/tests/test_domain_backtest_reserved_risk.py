"""v1 月风险占用随止损与部分平仓重算测试（issue #21）。

只通过公开 ``run_backtest`` 入口验收：``month_reserved_risk`` 始终等于全部在场批次
按当前止损计算的潜在亏损之和——多头 ``max(0, 入场价 − 当前止损) × 剩余数量``，
空头 ``max(0, 当前止损 − 入场价) × 剩余数量``；多空与不同标的的在场批次均计入；
止损在成本或更有利一侧时该批次贡献为零且不产生负占用；有效调止损、部分平仓、
完全退出与新开仓后立即按同一公式重算；``month_reserved_risk`` 只表示按当前止损的
计划潜在亏损，与只累计已平仓净亏损毛额的 ``month_realized_loss`` 分开展示。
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
KEY_A = "rb2410.XSGE"
KEY_B = "ag2412.XSHG"


def make_spec(instrument_key: str = KEY_A, **overrides: Any) -> InstrumentSpec:
    values: dict[str, Any] = {
        "instrument_key": instrument_key,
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
    bars: Any,
    *,
    spec: Any = None,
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


def test_reserved_risk_sums_long_and_short_lots_across_instruments() -> None:
    """多标的在场批次按各自方向累计：多头看入场价减止损，空头看止损减入场价。"""
    bars_long = [make_bar(index) for index in range(4)]
    bars_short = [
        make_bar(
            index,
            open=Decimal("200"),
            high=Decimal("201"),
            low=Decimal("199"),
            close=Decimal("200"),
        )
        for index in range(4)
    ]
    policy = ScriptedPolicy(
        {
            0: Action(
                opens=[
                    Open(instrument_key=KEY_A, stop_price=Decimal("90")),
                    Open(instrument_key=KEY_B, stop_price=Decimal("220")),
                ]
            ),
            1: Action(
                stop_updates=[
                    StopUpdate(lot_id=1, stop_price=Decimal("92")),
                    StopUpdate(lot_id=2, stop_price=Decimal("210")),
                ]
            ),
        }
    )

    result = run(
        {KEY_A: bars_long, KEY_B: bars_short},
        spec={KEY_A: make_spec(KEY_A), KEY_B: make_spec(KEY_B)},
        policy=policy,
    )
    observations = [*policy.observations, result.final_observation]
    assert observations[0].account.month_reserved_risk == Decimal("0")

    # 手算：多头 200 单位 @100、止损 90 -> 10*200=2000；
    # 空头 100 单位 @200、止损 220 -> 20*100=2000；合计 4000。
    after_open = observations[1]
    assert [lot.lot_id for lot in after_open.positions] == [1, 2]
    long_lot, short_lot = after_open.positions
    assert long_lot.direction is Direction.LONG
    assert long_lot.entry_price == Decimal("100")
    assert long_lot.current_stop == Decimal("90")
    assert long_lot.remaining_qty == 200
    assert short_lot.direction is Direction.SHORT
    assert short_lot.entry_price == Decimal("200")
    assert short_lot.current_stop == Decimal("220")
    assert short_lot.remaining_qty == 100
    assert after_open.account.month_reserved_risk == (
        Decimal("10") * Decimal("200") + Decimal("20") * Decimal("100")
    )
    assert after_open.account.month_reserved_risk == Decimal("4000")

    # 下一根调止损：多头 90->92，空头 220->210，占用按新止损重算为 1600+1000。
    after_update = observations[2]
    assert [lot.current_stop for lot in after_update.positions] == [
        Decimal("92"),
        Decimal("210"),
    ]
    assert [lot.initial_stop for lot in after_update.positions] == [
        Decimal("90"),
        Decimal("220"),
    ]
    assert after_update.account.month_reserved_risk == (
        Decimal("8") * Decimal("200") + Decimal("10") * Decimal("100")
    )
    assert after_update.account.month_reserved_risk == Decimal("2600")
    assert result.final_observation.account.month_reserved_risk == Decimal("2600")


def test_reserved_risk_is_zero_and_never_negative_at_or_beyond_entry() -> None:
    """止损位于入场价或更有利一侧时该批次占用为零，且不产生负占用。"""
    bars_long = [
        make_bar(0),
        make_bar(
            1,
            open=Decimal("100"),
            high=Decimal("103"),
            low=Decimal("99"),
            close=Decimal("102"),
        ),
        make_bar(
            2,
            open=Decimal("102"),
            high=Decimal("103"),
            low=Decimal("101"),
            close=Decimal("102"),
        ),
        make_bar(
            3,
            open=Decimal("105"),
            high=Decimal("106"),
            low=Decimal("104"),
            close=Decimal("105"),
        ),
        make_bar(
            4,
            open=Decimal("105"),
            high=Decimal("106"),
            low=Decimal("104"),
            close=Decimal("105"),
        ),
    ]
    bars_short = [
        make_bar(0),
        make_bar(
            1,
            open=Decimal("100"),
            high=Decimal("101"),
            low=Decimal("97"),
            close=Decimal("98"),
        ),
        make_bar(
            2,
            open=Decimal("98"),
            high=Decimal("99"),
            low=Decimal("97"),
            close=Decimal("98"),
        ),
        make_bar(
            3,
            open=Decimal("94"),
            high=Decimal("95"),
            low=Decimal("93"),
            close=Decimal("94"),
        ),
        make_bar(
            4,
            open=Decimal("94"),
            high=Decimal("95"),
            low=Decimal("93"),
            close=Decimal("94"),
        ),
    ]
    policy = ScriptedPolicy(
        {
            0: Action(
                opens=[
                    Open(instrument_key=KEY_A, stop_price=Decimal("90")),
                    Open(instrument_key=KEY_B, stop_price=Decimal("110")),
                ]
            ),
            1: Action(
                stop_updates=[
                    StopUpdate(lot_id=1, stop_price=Decimal("100")),
                    StopUpdate(lot_id=2, stop_price=Decimal("100")),
                ]
            ),
            2: Action(
                stop_updates=[
                    StopUpdate(lot_id=1, stop_price=Decimal("103")),
                    StopUpdate(lot_id=2, stop_price=Decimal("97")),
                ]
            ),
        }
    )

    result = run(
        {KEY_A: bars_long, KEY_B: bars_short},
        spec={KEY_A: make_spec(KEY_A), KEY_B: make_spec(KEY_B)},
        policy=policy,
    )
    observations = [*policy.observations, result.final_observation]
    for observation in observations:
        assert observation.account.month_reserved_risk >= Decimal("0")

    # bar2：多头止损已移到入场价 100、空头止损也已移到入场价 100，占用均归零。
    at_entry = observations[2]
    assert [(lot.current_stop, lot.entry_price) for lot in at_entry.positions] == [
        (Decimal("100"), Decimal("100")),
        (Decimal("100"), Decimal("100")),
    ]
    assert at_entry.account.month_reserved_risk == Decimal("0")

    # bar3：多头止损高于入场价（103 > 100）、空头止损低于入场价（97 < 100），
    # 仍为零而不是负数。
    beyond_entry = observations[3]
    assert [(lot.current_stop, lot.entry_price) for lot in beyond_entry.positions] == [
        (Decimal("103"), Decimal("100")),
        (Decimal("97"), Decimal("100")),
    ]
    assert beyond_entry.account.month_reserved_risk == Decimal("0")
    assert result.final_observation.account.month_reserved_risk == Decimal("0")


def test_reserved_risk_recomputes_after_stop_update_partial_close_exit_and_open() -> None:
    """调止损、部分平仓、完全退出与新开仓都按同一公式即时重算占用。"""
    bars = [
        make_bar(0),
        make_bar(
            1,
            open=Decimal("100"),
            high=Decimal("106"),
            low=Decimal("99"),
            close=Decimal("105"),
        ),
        *[
            make_bar(
                index,
                open=Decimal("105"),
                high=Decimal("106"),
                low=Decimal("104"),
                close=Decimal("105"),
            )
            for index in range(2, 8)
        ],
    ]
    policy = ScriptedPolicy(
        {
            0: Action(opens=[Open(instrument_key=KEY_A, stop_price=Decimal("90"))]),
            1: Action(stop_updates=[StopUpdate(lot_id=1, stop_price=Decimal("95"))]),
            2: Action(closes=[Close(lot_id=1, close_fraction=Decimal("0.5"))]),
            3: Action(opens=[Open(instrument_key=KEY_A, stop_price=Decimal("91"))]),
            4: Action(closes=[Close(lot_id=1)]),
            5: Action(closes=[Close(lot_id=2, close_fraction=Decimal("0.5"))]),
            6: Action(closes=[Close(lot_id=2)]),
        }
    )

    result = run(bars, policy=policy)
    observations = [*policy.observations, result.final_observation]

    # bar1：开仓 200 单位 @100、止损 90 -> 占用 10*200=2000。
    assert observations[1].account.month_reserved_risk == Decimal("2000")
    # bar2：止损上移到 95 -> 按新当前止损重算为 5*200=1000。
    assert observations[2].account.month_reserved_risk == Decimal("1000")
    # bar3：部分平掉 100 单位、剩 100 -> 只按剩余数量计 5*100=500。
    assert observations[3].account.month_reserved_risk == Decimal("500")
    # bar4：新开 lot2 入场 105、止损 91、风险 14；权益 100500 -> 单笔预算 2010 ->
    # 数量 floor(2010/14)=143，实际初始占用 14*143=2002；加 lot1 剩余 500 共 2502。
    after_new_open = observations[4]
    assert [lot.lot_id for lot in after_new_open.positions] == [1, 2]
    assert after_new_open.positions[0].remaining_qty == 100
    assert after_new_open.positions[1].entry_price == Decimal("105")
    assert after_new_open.positions[1].current_stop == Decimal("91")
    assert after_new_open.positions[1].remaining_qty == 143
    assert after_new_open.account.month_reserved_risk == (
        Decimal("5") * Decimal("100") + Decimal("14") * Decimal("143")
    )
    assert after_new_open.account.month_reserved_risk == Decimal("2502")
    # bar5：lot1 完全退出，不再贡献占用，只剩 lot2 的 2002。
    assert [lot.lot_id for lot in observations[5].positions] == [2]
    assert observations[5].account.month_reserved_risk == Decimal("2002")
    # bar6：lot2 部分平掉 71 单位、剩 72 -> 14*72=1008。
    assert observations[6].positions[0].remaining_qty == 72
    assert observations[6].account.month_reserved_risk == Decimal("1008")
    # bar7：lot2 完全退出 -> 占用归零。
    assert result.final_observation.positions == ()
    assert result.final_observation.account.month_reserved_risk == Decimal("0")

    assert [record.kind for record in result.executions] == [
        "open",
        "stop_update",
        "close",
        "open",
        "close",
        "close",
        "close",
    ]
    assert [record.qty for record in result.executions[2:]] == [100, 143, 100, 71, 72]
    assert result.executions[2].reason == "策略部分平仓"
    assert result.executions[4].reason == "策略全量平仓"


def test_reserved_risk_is_reported_separately_from_month_realized_loss() -> None:
    """月风险占用只表示在场批次计划亏损，与已平仓净亏损毛额分开独立展示。"""
    bars = [
        make_bar(0),
        make_bar(1),
        make_bar(
            2,
            open=Decimal("95"),
            high=Decimal("96"),
            low=Decimal("94"),
            close=Decimal("95"),
        ),
        make_bar(
            3,
            open=Decimal("95"),
            high=Decimal("96"),
            low=Decimal("94"),
            close=Decimal("95"),
        ),
        make_bar(
            4,
            open=Decimal("95"),
            high=Decimal("96"),
            low=Decimal("94"),
            close=Decimal("95"),
        ),
    ]
    policy = ScriptedPolicy(
        {
            0: Action(
                opens=[
                    Open(instrument_key=KEY_A, stop_price=Decimal("90")),
                    Open(instrument_key=KEY_A, stop_price=Decimal("110")),
                ]
            ),
            1: Action(closes=[Close(lot_id=1)]),
            2: Action(stop_updates=[StopUpdate(lot_id=2, stop_price=Decimal("105"))]),
            3: Action(closes=[Close(lot_id=2)]),
        }
    )

    result = run(bars, policy=policy)
    observations = [*policy.observations, result.final_observation]

    # bar1：同时开多 lot1（止损 90）与空 lot2（止损 110），各占用 10*200=2000。
    after_open = observations[1]
    assert [(lot.lot_id, lot.direction) for lot in after_open.positions] == [
        (1, Direction.LONG),
        (2, Direction.SHORT),
    ]
    assert after_open.account.month_reserved_risk == Decimal("4000")
    assert after_open.account.month_realized_loss == Decimal("0")

    # bar2：lot1 于 95 全平净亏 -1000，月亏损毛额记 1000；
    # lot2 仍在场按当前止损 110 占用 10*200=2000；两者分开展示、不混加为 3000。
    after_loss = observations[2]
    assert [lot.lot_id for lot in after_loss.positions] == [2]
    assert after_loss.account.month_realized_loss == Decimal("1000")
    assert after_loss.account.month_reserved_risk == Decimal("2000")

    # bar3：lot2 止损收紧到 105 -> 占用重算为 5*200=1000，月亏损毛额不变。
    after_tighten = observations[3]
    assert after_tighten.positions[0].current_stop == Decimal("105")
    assert after_tighten.account.month_reserved_risk == Decimal("1000")
    assert after_tighten.account.month_realized_loss == Decimal("1000")

    # bar4：lot2 于 95 全平盈利 +1000，不回补月亏损毛额；在场清空后占用归零。
    final_account = result.final_observation.account
    assert result.final_observation.positions == ()
    assert final_account.month_reserved_risk == Decimal("0")
    assert final_account.month_realized_loss == Decimal("1000")
    assert final_account.realized_equity == Decimal("100000")
