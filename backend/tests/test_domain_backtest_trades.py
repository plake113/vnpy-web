"""V2 引擎平仓交易明细测试（issue #40）。

只通过公开 ``run_backtest`` 入口验收：策略全平、部分平仓与保护性止损的每次平仓
成交各形成一条独立 :class:`ClosedTrade`；同一批次多次部分平仓共享 ``lot_id`` 但
不合并；金额、分摊开仓费、平仓费与已实现净盈亏同执行账本及账户已实现权益对账；
盈亏分类严格按净盈亏与 0 比较；持仓交易日跨度与自然日跨度正确；非平仓事件与
期末未平批次不进入交易明细，且不改变引擎原有交易行为。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from app.domain.backtest import (
    BacktestResult,
    ClosedTrade,
    TradeOutcome,
    run_backtest,
)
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
from tests.tradability import ScriptedTradability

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


def make_bar(
    day: int,
    *,
    open_: Decimal = Decimal("100"),
    high: Decimal = Decimal("101"),
    low: Decimal = Decimal("99"),
    close: Decimal = Decimal("100"),
) -> Bar:
    return Bar(
        ts=BASE_TS + timedelta(days=day),
        open=open_,
        high=high,
        low=low,
        close=close,
        volume=Decimal("1000"),
        amount=Decimal("100000"),
    )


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
    policy: Any,
    *,
    spec: InstrumentSpec | None = None,
    tradability: Tradability | None = None,
    capital: Decimal = Decimal("100000"),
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
        lookback_bars=5,
        policy=policy,
    )


def _trade_fields(trade: ClosedTrade) -> tuple[Any, ...]:
    return (
        trade.lot_id,
        trade.instrument_key,
        trade.direction,
        trade.entry_time,
        trade.entry_price,
        trade.exit_time,
        trade.exit_price,
        trade.qty,
        trade.allocated_open_fee,
        trade.close_fee,
        trade.realized_pnl,
        trade.outcome,
        trade.holding_sessions,
        trade.holding_calendar_days,
    )


def test_partial_and_full_closes_produce_one_trade_per_fill_with_fees() -> None:
    """同一批次多次部分平仓与最后全平各占一行，共享 lot_id 并分摊开仓费。"""
    bars = [
        make_bar(0, open_=Decimal("100"), close=Decimal("100")),
        make_bar(1, open_=Decimal("100"), close=Decimal("100")),
        make_bar(2, open_=Decimal("110"), high=Decimal("111"), low=Decimal("109"),
                 close=Decimal("110")),
        make_bar(3, open_=Decimal("108"), high=Decimal("109"), low=Decimal("107"),
                 close=Decimal("108")),
        make_bar(4, open_=Decimal("107"), high=Decimal("108"), low=Decimal("106"),
                 close=Decimal("107")),
    ]
    spec = make_spec(slippage=Decimal("0.5"), fee_per_unit=Decimal("1"))
    policy = ScriptedPolicy(
        {
            0: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("90"))]),
            1: Action(closes=[Close(lot_id=1, close_fraction=Decimal("0.5"))]),
            2: Action(closes=[Close(lot_id=1, close_fraction=Decimal("0.5"))]),
            3: Action(closes=[Close(lot_id=1)]),
        }
    )

    result = run(bars, policy, spec=spec)
    trades = result.trades

    # 手算：入场 100+0.5=100.5，风险 10.5，预算 2000 -> 190 单位，开仓费 190。
    # 第 1 笔：bar2 开盘 110-0.5=109.5，平 95，结转 95，平仓费 95 -> 净 665。
    # 第 2 笔：bar3 开盘 108-0.5=107.5，平 47，结转 47，平仓费 47 -> 净 235。
    # 第 3 笔：bar4 开盘 107-0.5=106.5，清尾 48，结转剩余 48，平仓费 48 -> 净 192。
    assert len(trades) == 3
    assert all(isinstance(trade, ClosedTrade) for trade in trades)
    assert [_trade_fields(trade) for trade in trades] == [
        (
            1,
            KEY,
            Direction.LONG,
            bars[1].ts,
            Decimal("100.5"),
            bars[2].ts,
            Decimal("109.5"),
            95,
            Decimal("95"),
            Decimal("95"),
            Decimal("665"),
            TradeOutcome.WIN,
            1,
            1,
        ),
        (
            1,
            KEY,
            Direction.LONG,
            bars[1].ts,
            Decimal("100.5"),
            bars[3].ts,
            Decimal("107.5"),
            47,
            Decimal("47"),
            Decimal("47"),
            Decimal("235"),
            TradeOutcome.WIN,
            2,
            2,
        ),
        (
            1,
            KEY,
            Direction.LONG,
            bars[1].ts,
            Decimal("100.5"),
            bars[4].ts,
            Decimal("106.5"),
            48,
            Decimal("48"),
            Decimal("48"),
            Decimal("192"),
            TradeOutcome.WIN,
            3,
            3,
        ),
    ]
    # 同一批次多次平仓共享 lot_id，但各自独立成行不合并。
    assert {trade.lot_id for trade in trades} == {1}
    # 分摊开仓费之和恰好等于开仓费用一次。
    assert sum((trade.allocated_open_fee for trade in trades), Decimal("0")) == Decimal("190")

    # 平仓交易明细与执行账本逐字段对账：每次 close 成交恰好对应一条交易。
    close_events = [
        event for event in result.execution_ledger if event.kind in {"close", "stop_loss"}
    ]
    assert len(close_events) == len(trades)
    for trade, event in zip(trades, close_events, strict=True):
        assert event.kind == "close"
        assert event.lot_id == trade.lot_id
        assert event.instrument_key == trade.instrument_key
        assert event.session_ts == trade.exit_time
        assert event.price == trade.exit_price
        assert event.qty == trade.qty
        assert event.fee == trade.close_fee
        assert event.realized_pnl == trade.realized_pnl

    # 总量与账户已实现权益一致。
    assert sum((trade.realized_pnl for trade in trades), Decimal("0")) == Decimal("1092")
    assert (
        result.final_observation.account.realized_equity - Decimal("100000")
        == Decimal("1092")
    )


def test_partial_close_then_intraday_stop_loss_allocates_remaining_open_fee() -> None:
    """部分平仓后的剩余批次被盘中止损全平，结转剩余开仓费并分类为亏损。"""
    bars = [
        make_bar(0, open_=Decimal("100"), close=Decimal("100")),
        make_bar(1, open_=Decimal("100"), close=Decimal("100")),
        make_bar(2, open_=Decimal("105"), high=Decimal("106"), low=Decimal("104"),
                 close=Decimal("105")),
        make_bar(3, open_=Decimal("95"), high=Decimal("96"), low=Decimal("88"),
                 close=Decimal("90")),
    ]
    spec = make_spec(fee_per_unit=Decimal("1"))
    policy = ScriptedPolicy(
        {
            0: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("90"))]),
            1: Action(closes=[Close(lot_id=1, close_fraction=Decimal("0.5"))]),
        }
    )

    result = run(bars, policy, spec=spec)

    assert [_trade_fields(trade) for trade in result.trades] == [
        (
            1,
            KEY,
            Direction.LONG,
            bars[1].ts,
            Decimal("100"),
            bars[2].ts,
            Decimal("105"),
            100,
            Decimal("100"),
            Decimal("100"),
            Decimal("300"),
            TradeOutcome.WIN,
            1,
            1,
        ),
        (
            1,
            KEY,
            Direction.LONG,
            bars[1].ts,
            Decimal("100"),
            bars[3].ts,
            Decimal("90"),
            100,
            Decimal("100"),
            Decimal("100"),
            Decimal("-1200"),
            TradeOutcome.LOSS,
            2,
            2,
        ),
    ]
    stop_events = [
        event for event in result.execution_ledger if event.kind == "stop_loss"
    ]
    assert len(stop_events) == 1
    stop_event = stop_events[0]
    assert stop_event.session_ts == bars[3].ts
    assert stop_event.price == Decimal("90")
    assert stop_event.qty == 100
    assert stop_event.fee == Decimal("100")
    assert stop_event.realized_pnl == Decimal("-1200")
    assert result.trades[1].realized_pnl == stop_event.realized_pnl
    assert (
        result.final_observation.account.realized_equity - Decimal("100000")
        == sum((trade.realized_pnl for trade in result.trades), Decimal("0"))
        == Decimal("-900")
    )


def test_same_session_open_and_stop_loss_has_zero_holding_spans() -> None:
    """同一会话内开仓并触发保护性止损，交易日与自然日跨度均为 0。"""
    bars = [
        make_bar(0, open_=Decimal("100"), high=Decimal("101"), low=Decimal("99"),
                 close=Decimal("100")),
        # 开盘 100 成交入场，当根最低 94 触及止损 95，同会话内退出。
        make_bar(1, open_=Decimal("100"), high=Decimal("101"), low=Decimal("94"),
                 close=Decimal("96")),
    ]
    policy = ScriptedPolicy(
        {0: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("95"))])}
    )

    result = run(bars, policy)

    assert len(result.trades) == 1
    trade = result.trades[0]
    assert trade.entry_time == bars[1].ts
    assert trade.exit_time == bars[1].ts
    assert trade.entry_price == Decimal("100")
    assert trade.exit_price == Decimal("95")
    assert trade.qty == 400
    assert trade.realized_pnl == Decimal("-2000")
    assert trade.outcome is TradeOutcome.LOSS
    assert trade.holding_sessions == 0
    assert trade.holding_calendar_days == 0
    assert [event.kind for event in result.execution_ledger] == ["open", "stop_loss"]
    assert result.execution_ledger[1].session_ts == trade.exit_time


def test_short_trade_outcomes_and_open_gap_stop_reconcile() -> None:
    """空头部分平仓与开盘跳空止损的方向、盈亏分类和两类跨度正确。"""
    bars = [
        make_bar(0, open_=Decimal("100"), close=Decimal("100")),
        make_bar(1, open_=Decimal("100"), close=Decimal("100")),
        make_bar(2, open_=Decimal("95"), high=Decimal("96"), low=Decimal("94"),
                 close=Decimal("95")),
        # 开盘 115 高于空头止损 110，触发开盘跳空止损。
        make_bar(3, open_=Decimal("115"), high=Decimal("116"), low=Decimal("112"),
                 close=Decimal("114")),
    ]
    spec = make_spec(fee_per_unit=Decimal("1"))
    policy = ScriptedPolicy(
        {
            0: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("110"))]),
            1: Action(closes=[Close(lot_id=1, close_fraction=Decimal("0.5"))]),
        }
    )

    result = run(bars, policy, spec=spec)

    assert [_trade_fields(trade) for trade in result.trades] == [
        (
            1,
            KEY,
            Direction.SHORT,
            bars[1].ts,
            Decimal("100"),
            bars[2].ts,
            Decimal("95"),
            100,
            Decimal("100"),
            Decimal("100"),
            Decimal("300"),
            TradeOutcome.WIN,
            1,
            1,
        ),
        (
            1,
            KEY,
            Direction.SHORT,
            bars[1].ts,
            Decimal("100"),
            bars[3].ts,
            Decimal("115"),
            100,
            Decimal("100"),
            Decimal("100"),
            Decimal("-1700"),
            TradeOutcome.LOSS,
            2,
            2,
        ),
    ]
    gap_stop = result.execution_ledger[-1]
    assert gap_stop.kind == "stop_loss"
    assert gap_stop.reason == "开盘跳空触发保护性止损"
    assert gap_stop.session_ts == bars[3].ts
    assert gap_stop.price == result.trades[1].exit_price
    assert gap_stop.realized_pnl == result.trades[1].realized_pnl
    assert result.final_observation.account.realized_equity == Decimal("98600")


def test_breakeven_classification_is_strict_zero_after_fees() -> None:
    """净盈亏恰好为 0（价差正好覆盖分摊开仓费与平仓费）归为保本。"""
    bars = [
        make_bar(0, open_=Decimal("100"), close=Decimal("100")),
        make_bar(1, open_=Decimal("100"), close=Decimal("100")),
        make_bar(2, open_=Decimal("102"), high=Decimal("103"), low=Decimal("101"),
                 close=Decimal("102")),
    ]
    spec = make_spec(fee_per_unit=Decimal("1"))
    policy = ScriptedPolicy(
        {
            0: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("90"))]),
            1: Action(closes=[Close(lot_id=1)]),
        }
    )

    result = run(bars, policy, spec=spec)

    # 开仓 200 单位、开仓费 200；以 102 全平：价差 2*200=400，
    # 分摊开仓费 200、平仓费 200 -> 净盈亏恰好 0。
    assert len(result.trades) == 1
    trade = result.trades[0]
    assert trade.qty == 200
    assert trade.allocated_open_fee == Decimal("200")
    assert trade.close_fee == Decimal("200")
    assert trade.realized_pnl == Decimal("0")
    assert trade.outcome is TradeOutcome.BREAKEVEN
    assert result.final_observation.account.realized_equity == Decimal("100000")


def test_non_closing_events_and_open_lot_are_excluded_from_trades() -> None:
    """开仓、跳过、过期、拒绝、调止损与期末未平批次不进入平仓交易明细。"""
    bars = [
        make_bar(0, open_=Decimal("100"), close=Decimal("100")),
        make_bar(1, open_=Decimal("100"), close=Decimal("100")),
        make_bar(2, open_=Decimal("105"), high=Decimal("106"), low=Decimal("104"),
                 close=Decimal("105")),
        make_bar(3, open_=Decimal("105"), high=Decimal("106"), low=Decimal("104"),
                 close=Decimal("105")),
        make_bar(4, open_=Decimal("100"), high=Decimal("101"), low=Decimal("99"),
                 close=Decimal("100")),
        make_bar(5, open_=Decimal("98"), high=Decimal("99"), low=Decimal("97"),
                 close=Decimal("98")),
        make_bar(6, open_=Decimal("98"), high=Decimal("99"), low=Decimal("97"),
                 close=Decimal("98")),
    ]
    tradability = ScriptedTradability(by_time={bars[6].ts: (True, False)})
    policy = ScriptedPolicy(
        {
            # bar1 开多批次 1；bar2 调止损生效；bar3 全平批次 1 后开多批次 2。
            0: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("90"))]),
            1: Action(stop_updates=[StopUpdate(lot_id=1, stop_price=Decimal("95"))]),
            2: Action(
                closes=[Close(lot_id=1)],
                opens=[Open(instrument_key=KEY, stop_price=Decimal("90"))],
            ),
            # bar3 收到非法放宽止损 -> 整批拒绝挂到 bar4。
            3: Action(stop_updates=[StopUpdate(lot_id=2, stop_price=Decimal("80"))]),
            # bar4 的开仓意图在 bar5 开盘 98 穿过止损 99 时跳过。
            4: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("99"))]),
            # bar5 的平仓意图在不可卖出的 bar6 过期，批次 2 期末仍未平。
            5: Action(closes=[Close(lot_id=2)]),
        }
    )

    result = run(bars, policy, tradability=tradability)

    kinds = [event.kind for event in result.execution_ledger]
    for excluded in ("open", "stop_update", "rejected", "skipped", "expired"):
        assert excluded in kinds
    assert "ended" not in kinds

    # 只有批次 1 的平仓构成一笔交易；批次 2 期末未平，不进交易明细。
    assert len(result.trades) == 1
    trade = result.trades[0]
    assert trade.lot_id == 1
    assert trade.instrument_key == KEY
    assert trade.direction is Direction.LONG
    assert trade.entry_time == bars[1].ts
    assert trade.entry_price == Decimal("100")
    assert trade.exit_time == bars[3].ts
    assert trade.exit_price == Decimal("105")
    assert trade.qty == 200
    assert trade.allocated_open_fee == Decimal("0")
    assert trade.close_fee == Decimal("0")
    assert trade.realized_pnl == Decimal("1000")
    assert trade.outcome is TradeOutcome.WIN
    assert trade.holding_sessions == 2
    assert trade.holding_calendar_days == 2
    # 期末仍有未平批次在场，但其未实现盈亏不进入已实现权益。
    assert [lot.lot_id for lot in result.final_observation.positions] == [2]
    assert result.final_observation.account.realized_equity == Decimal("101000")
    assert sum((item.realized_pnl for item in result.trades), Decimal("0")) == Decimal("1000")


def test_closed_trades_are_deterministic_across_runs() -> None:
    """相同输入重复运行产生完全一致的平仓交易明细。"""
    bars = [
        make_bar(0, open_=Decimal("100"), close=Decimal("100")),
        make_bar(1, open_=Decimal("100"), close=Decimal("100")),
        make_bar(2, open_=Decimal("110"), high=Decimal("111"), low=Decimal("109"),
                 close=Decimal("110")),
    ]
    spec = make_spec(fee_per_unit=Decimal("1"))
    actions = {
        0: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("90"))]),
        1: Action(closes=[Close(lot_id=1)]),
    }

    first = run(bars, ScriptedPolicy(actions), spec=spec)
    second = run(bars, ScriptedPolicy(actions), spec=spec)

    assert len(first.trades) == 1
    assert second.trades == first.trades
    assert second.final_observation == first.final_observation
