"""v1 空头开盘、抵押冻结与费用测试（issue #8）。

只通过公开 ``run_backtest`` 入口验收：止损位于决策收盘价上方时形成空头，只在紧邻
下一根可卖出时按开盘价减不利滑点成交；风险、预算、资金封顶与最小交易
单位定量与多头镜像；开空冻结等额名义金额并支付费用、卖券所得不进入可用资金；
批次记录有利极值从成交 bar 最低价起算，初始风险计入月风险占用快照。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest

from app.domain.backtest import BacktestResult, run_backtest
from app.domain.enums import Direction
from app.domain.environment import AlwaysTradable, InstrumentSpec, Tradability
from app.domain.strategy import (
    AccountSnapshot,
    Action,
    Bar,
    Observation,
    Open,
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


def open_action(stop_price: Decimal = Decimal("102")) -> Action:
    return Action(opens=[Open(instrument_key=KEY, stop_price=stop_price)])


def test_short_open_executes_next_bar_at_open_minus_slippage_and_freezes_notional() -> None:
    bar0 = standard_bar(0, close=Decimal("100"))
    bar1 = make_bar(
        1,
        open=Decimal("101"),
        high=Decimal("103"),
        low=Decimal("99"),
        close=Decimal("102"),
    )
    spec = make_spec(slippage=Decimal("0.5"), fee_per_unit=Decimal("2"))
    policy = ScriptedPolicy({0: open_action(Decimal("104"))})

    result = run([bar0, bar1], spec=spec, policy=policy)

    assert len(policy.observations) == 1
    before = policy.observations[0]
    assert before.positions == ()
    assert before.last_execution is None
    assert before.account == AccountSnapshot(
        initial_capital=Decimal("100000"),
        realized_equity=Decimal("100000"),
        available_funds=Decimal("100000"),
        month_start_equity=Decimal("100000"),
        monthly_limit=Decimal("6000"),
        month_realized_loss=Decimal("0"),
        month_reserved_risk=Decimal("0"),
    )

    # 手算：入场 101 - 0.5 = 100.5，止损 104，风险距离 3.5；
    # 预算 2000 / 3.5 = 571.42 → 571；资金 (100.5 + 2) 每单位，100000 / 102.5 → 975。
    entry_price = Decimal("100.5")
    qty = 571
    fee = Decimal(qty) * Decimal("2")
    notional = Decimal(qty) * entry_price
    expected_available = Decimal("100000") - notional - fee

    final = result.final_observation
    assert len(final.positions) == 1
    lot = final.positions[0]
    assert lot.lot_id == 1
    assert lot.instrument_key == KEY
    assert lot.direction is Direction.SHORT
    assert lot.entry_time == bar1.ts
    assert lot.entry_price == entry_price
    assert lot.remaining_qty == qty
    assert lot.initial_stop == Decimal("104")
    assert lot.current_stop == Decimal("104")
    assert lot.favorable_extreme == Decimal("99")

    assert final.account == AccountSnapshot(
        initial_capital=Decimal("100000"),
        realized_equity=Decimal("100000"),
        available_funds=expected_available,
        month_start_equity=Decimal("100000"),
        monthly_limit=Decimal("6000"),
        month_realized_loss=Decimal("0"),
        month_reserved_risk=Decimal("3.5") * Decimal(qty),
    )
    # 卖券所得不进入可用资金：资金变化恰为冻结名义金额加费用。
    assert final.account.available_funds == Decimal("100000") - notional - fee

    assert final.last_execution is not None
    assert len(final.last_execution) == 1
    record = final.last_execution[0]
    assert record.kind == "open"
    assert record.instrument_key == KEY
    assert record.lot_id == 1
    assert record.price == entry_price
    assert record.qty == qty
    assert record.fee == fee
    assert record.realized_pnl is None
    assert record.reason is None
    assert result.executions == (record,)


def test_short_available_funds_caps_quantity_including_notional_and_fee() -> None:
    bar0 = standard_bar(
        0, open=Decimal("10"), high=Decimal("10"), low=Decimal("9"), close=Decimal("10")
    )
    bar1 = standard_bar(
        1, open=Decimal("10"), high=Decimal("10"), low=Decimal("9"), close=Decimal("10")
    )
    spec = make_spec(price_tick=Decimal("0.01"), fee_per_unit=Decimal("1"))
    # 资金 100，预算 2，风险 0.01 -> 预算允许 200 单位；
    # 每单位占用 10 + 1 = 11，资金最多 9 单位（9×10 + 9 = 99 ≤ 100；10 单位需 110）。
    policy = ScriptedPolicy({0: open_action(Decimal("10.01"))})

    result = run([bar0, bar1], spec=spec, capital=Decimal("100"), policy=policy)

    lot = result.final_observation.positions[0]
    assert lot.direction is Direction.SHORT
    assert lot.remaining_qty == 9
    assert lot.entry_price == Decimal("10")
    assert result.final_observation.account.available_funds == Decimal("1")
    assert result.final_observation.account.realized_equity == Decimal("100")
    assert result.final_observation.account.month_reserved_risk == Decimal("0.09")
    record = result.final_observation.last_execution
    assert record is not None
    assert record[0].qty == 9
    assert record[0].fee == Decimal("9")


def test_short_slippage_enters_risk_distance_and_quantity() -> None:
    bar0 = standard_bar(0, close=Decimal("100"))
    bar1 = standard_bar(1)
    spec = make_spec(min_trade_unit=10, slippage=Decimal("1"), fee_per_unit=Decimal("1"))
    # 入场 100 - 1 = 99，止损 105，风险 6；预算 2000 / 6 = 333.33 → 330（10 的倍数）；
    # 资金 100000 / (99 + 1) = 1000。
    policy = ScriptedPolicy({0: open_action(Decimal("105"))})

    result = run([bar0, bar1], spec=spec, policy=policy)

    lot = result.final_observation.positions[0]
    assert lot.direction is Direction.SHORT
    assert lot.entry_price == Decimal("99")
    assert lot.remaining_qty == 330
    assert lot.remaining_qty % 10 == 0
    fee = Decimal("330") * Decimal("1")
    expected_available = Decimal("100000") - Decimal("330") * Decimal("99") - fee
    assert result.final_observation.account.available_funds == expected_available
    assert result.final_observation.account.month_reserved_risk == Decimal("6") * Decimal("330")


def test_short_budget_below_min_unit_skips_open() -> None:
    bar0 = standard_bar(0, close=Decimal("100"))
    bar1 = standard_bar(1)
    spec = make_spec(min_trade_unit=10, fee_per_unit=Decimal("1"))
    # 资金 1000 -> 单笔预算 20；风险距离 3 -> 20/3 = 6.66 不够一个 10 单位的最小交易单位。
    policy = ScriptedPolicy({0: open_action(Decimal("103"))})

    result = run([bar0, bar1], spec=spec, capital=Decimal("1000"), policy=policy)

    final = result.final_observation
    assert final.positions == ()
    assert final.account.available_funds == Decimal("1000")
    assert final.account.month_reserved_risk == Decimal("0")
    assert final.last_execution is not None
    record = final.last_execution[0]
    assert record.kind == "skipped"
    assert record.reason is not None
    assert "预算" in record.reason
    assert result.executions == (record,)


def test_short_available_funds_below_min_unit_skips_open() -> None:
    bar0 = standard_bar(0, close=Decimal("100"))
    bar1 = standard_bar(1)
    spec = make_spec(min_trade_unit=10, price_tick=Decimal("0.01"))
    # 资金 100，预算 2，风险 0.01 -> 预算允许 200，但资金每单位 100 只够 1 单位。
    policy = ScriptedPolicy({0: open_action(Decimal("100.01"))})

    result = run([bar0, bar1], spec=spec, capital=Decimal("100"), policy=policy)

    final = result.final_observation
    assert final.positions == ()
    assert final.account.available_funds == Decimal("100")
    assert final.last_execution is not None
    record = final.last_execution[0]
    assert record.kind == "skipped"
    assert record.reason is not None
    assert "资金" in record.reason


def test_unsellable_next_bar_expires_short_open_and_does_not_retry() -> None:
    bar0 = standard_bar(0, close=Decimal("100"))
    bar1 = standard_bar(1)
    bar2 = standard_bar(2)
    policy = ScriptedPolicy({0: open_action(Decimal("102"))})

    result = run(
        [bar0, bar1, bar2],
        policy=policy,
        tradability=ScriptedTradability(by_time={bar1.ts: (True, False)}),
    )

    bar1_observation = policy.observations[1]
    assert bar1_observation.positions == ()
    assert bar1_observation.last_execution is not None
    assert len(bar1_observation.last_execution) == 1
    expired = bar1_observation.last_execution[0]
    assert expired.kind == "expired"
    assert expired.instrument_key == KEY
    assert expired.reason is not None
    assert "不可卖出" in expired.reason
    assert bar1_observation.account == AccountSnapshot(
        initial_capital=Decimal("100000"),
        realized_equity=Decimal("100000"),
        available_funds=Decimal("100000"),
        month_start_equity=Decimal("100000"),
        monthly_limit=Decimal("6000"),
        month_realized_loss=Decimal("0"),
        month_reserved_risk=Decimal("0"),
    )
    assert result.final_observation.positions == ()
    assert result.final_observation.account.available_funds == Decimal("100000")
    assert result.final_observation.last_execution is None
    assert result.executions == (expired,)


@pytest.mark.parametrize("next_open", [Decimal("102"), Decimal("104")])
def test_short_open_skipped_when_next_bar_opens_through_initial_stop(
    next_open: Decimal,
) -> None:
    bar0 = standard_bar(0, close=Decimal("100"))
    bar1 = make_bar(
        1,
        open=next_open,
        high=next_open + Decimal("1"),
        low=next_open - Decimal("1"),
        close=next_open,
    )
    policy = ScriptedPolicy({0: open_action(Decimal("102"))})

    result = run([bar0, bar1], policy=policy)

    final = result.final_observation
    assert final.positions == ()
    assert final.account.available_funds == Decimal("100000")
    assert final.account.month_reserved_risk == Decimal("0")
    assert final.last_execution is not None
    record = final.last_execution[0]
    assert record.kind == "skipped"
    assert record.instrument_key == KEY
    assert record.lot_id is None
    assert record.reason is not None
    assert "止损" in record.reason
    assert result.executions == (record,)


def test_short_open_with_stop_equal_to_decision_close_rejects_whole_action() -> None:
    bar0 = standard_bar(0, close=Decimal("100"))
    bar1 = standard_bar(1)
    policy = ScriptedPolicy({0: open_action(Decimal("100"))})

    result = run([bar0, bar1], policy=policy)

    final = result.final_observation
    assert final.positions == ()
    assert final.account.available_funds == Decimal("100000")
    assert final.last_execution is not None
    record = final.last_execution[0]
    assert record.kind == "rejected"
    assert record.reason is not None
    assert "保护侧" in record.reason
    assert result.executions == (record,)


def test_multiple_short_opens_create_independent_lots_in_order() -> None:
    bar0 = standard_bar(0, close=Decimal("100"))
    bar1 = make_bar(
        1,
        open=Decimal("100"),
        high=Decimal("101"),
        low=Decimal("98"),
        close=Decimal("100"),
    )
    action = Action(
        opens=[
            Open(instrument_key=KEY, stop_price=Decimal("110")),
            Open(instrument_key=KEY, stop_price=Decimal("110")),
        ]
    )
    policy = ScriptedPolicy({0: action})

    result = run([bar0, bar1], policy=policy)

    final = result.final_observation
    assert [lot.lot_id for lot in final.positions] == [1, 2]
    assert all(lot.direction is Direction.SHORT for lot in final.positions)
    assert all(lot.entry_price == Decimal("100") for lot in final.positions)
    assert all(lot.entry_time == bar1.ts for lot in final.positions)
    assert all(lot.favorable_extreme == Decimal("98") for lot in final.positions)
    assert all(lot.remaining_qty == 200 for lot in final.positions)
    assert final.account.available_funds == Decimal("60000")
    assert final.account.month_reserved_risk == Decimal("10") * Decimal("400")
    assert final.last_execution is not None
    assert [record.kind for record in final.last_execution] == ["open", "open"]
    assert [record.lot_id for record in final.last_execution] == [1, 2]
    assert result.executions == final.last_execution


def test_short_favorable_extreme_tracks_subsequent_lows() -> None:
    bars = [
        standard_bar(0, close=Decimal("100")),
        make_bar(
            1, open=Decimal("100"), high=Decimal("101"), low=Decimal("99"), close=Decimal("100")
        ),
        make_bar(
            2, open=Decimal("99"), high=Decimal("100"), low=Decimal("95"), close=Decimal("97")
        ),
    ]
    policy = ScriptedPolicy({0: open_action(Decimal("102"))})

    result = run(bars, policy=policy)

    final = result.final_observation
    assert len(final.positions) == 1
    lot = final.positions[0]
    assert lot.direction is Direction.SHORT
    assert lot.favorable_extreme == Decimal("95")
    assert final.account.month_reserved_risk == Decimal("2") * Decimal(lot.remaining_qty)


def test_repeated_short_runs_produce_identical_results() -> None:
    bar0 = standard_bar(0, close=Decimal("100"))
    bar1 = make_bar(
        1,
        open=Decimal("101"),
        high=Decimal("103"),
        low=Decimal("99"),
        close=Decimal("102"),
    )
    spec = make_spec(slippage=Decimal("0.5"), fee_per_unit=Decimal("2"))

    first_policy = ScriptedPolicy({0: open_action(Decimal("104"))})
    second_policy = ScriptedPolicy({0: open_action(Decimal("104"))})
    first = run([bar0, bar1], spec=spec, policy=first_policy)
    second = run([bar0, bar1], spec=spec, policy=second_policy)

    assert first.final_observation == second.final_observation
    assert first.executions == second.executions
    assert first_policy.observations == second_policy.observations
