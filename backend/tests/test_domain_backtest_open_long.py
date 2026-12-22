"""v1 多头下一根开盘建仓测试（issue #6）。

只通过公开 ``run_backtest`` 入口验收：开仓意图只在紧邻下一根生效、入场价含滑点、
2% 单笔预算与可用资金／最小单位定量、多头批次登记、现金与月风险占用更新、
``last_execution`` 报告成交或跳过／过期原因。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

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


def open_action(stop_price: Decimal = Decimal("98")) -> Action:
    return Action(opens=[Open(instrument_key=KEY, stop_price=stop_price)])


def test_long_open_executes_next_bar_at_open_plus_slippage() -> None:
    bar0 = standard_bar(0)
    bar1 = make_bar(
        1,
        open=Decimal("101"),
        high=Decimal("103"),
        low=Decimal("100"),
        close=Decimal("102"),
    )
    spec = make_spec(slippage=Decimal("0.5"), fee_per_unit=Decimal("2"))
    policy = ScriptedPolicy({0: open_action(Decimal("98"))})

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

    final = result.final_observation
    assert len(final.positions) == 1
    lot = final.positions[0]
    assert lot.entry_time == bar1.ts
    assert lot.entry_price == Decimal("101.5")
    assert lot.remaining_qty == 571


def test_long_open_creates_lot_and_account_updates() -> None:
    bar0 = standard_bar(0, close=Decimal("100"))
    bar1 = make_bar(
        1,
        open=Decimal("101"),
        high=Decimal("103"),
        low=Decimal("100"),
        close=Decimal("102"),
    )
    spec = make_spec(slippage=Decimal("0.5"), fee_per_unit=Decimal("2"))
    policy = ScriptedPolicy({0: open_action(Decimal("98"))})

    result = run([bar0, bar1], spec=spec, policy=policy)

    final = result.final_observation
    entry_price = Decimal("101.5")
    qty = 571
    fee = Decimal(qty) * Decimal("2")
    notional = Decimal(qty) * entry_price
    available = Decimal("100000") - notional - fee

    assert len(final.positions) == 1
    lot = final.positions[0]
    assert lot.lot_id == 1
    assert lot.instrument_key == KEY
    assert lot.direction is Direction.LONG
    assert lot.entry_time == bar1.ts
    assert lot.entry_price == entry_price
    assert lot.remaining_qty == qty
    assert lot.initial_stop == Decimal("98")
    assert lot.current_stop == Decimal("98")
    assert lot.favorable_extreme == Decimal("103")

    assert final.account == AccountSnapshot(
        initial_capital=Decimal("100000"),
        realized_equity=Decimal("100000"),
        available_funds=available,
        month_start_equity=Decimal("100000"),
        monthly_limit=Decimal("6000"),
        month_realized_loss=Decimal("0"),
        month_reserved_risk=Decimal("3.5") * Decimal(qty),
    )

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


def test_open_intent_only_executes_on_immediately_next_bar() -> None:
    bars = [make_bar(index) for index in range(3)]
    # 在第二份 Observation（bar1 收盘）发出的意图只能在 bar2 成交。
    policy = ScriptedPolicy({1: open_action(Decimal("98"))})

    result = run(bars, policy=policy)

    first_received, second_received = policy.observations
    assert first_received.positions == ()
    assert second_received.positions == ()
    assert second_received.last_execution is None
    assert len(result.final_observation.positions) == 1
    assert result.final_observation.positions[0].entry_time == bars[2].ts


def test_unbuyable_next_bar_expires_intent_and_does_not_retry() -> None:
    bar0 = make_bar(0)
    bar1 = make_bar(1)
    bar2 = make_bar(2)
    policy = ScriptedPolicy({0: open_action(Decimal("98"))})

    result = run(
        [bar0, bar1, bar2],
        policy=policy,
        tradability=ScriptedTradability(by_time={bar1.ts: (False, True)}),
    )

    bar1_observation = policy.observations[1] if len(policy.observations) > 1 else None
    assert bar1_observation is not None
    assert bar1_observation.positions == ()
    assert bar1_observation.last_execution is not None
    assert len(bar1_observation.last_execution) == 1
    expired = bar1_observation.last_execution[0]
    assert expired.kind == "expired"
    assert expired.instrument_key == KEY
    assert expired.reason is not None
    assert "不可买入" in expired.reason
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


def test_open_skipped_when_next_bar_opens_through_initial_stop() -> None:
    bar0 = standard_bar(0, close=Decimal("100"))
    bar1 = standard_bar(
        1, open=Decimal("97"), high=Decimal("98"), low=Decimal("96"), close=Decimal("97")
    )
    policy = ScriptedPolicy({0: open_action(Decimal("99"))})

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


def test_open_skipped_when_slippage_makes_risk_per_unit_non_positive() -> None:
    bar0 = standard_bar(0, close=Decimal("100"))
    bar1 = standard_bar(
        1, open=Decimal("98"), high=Decimal("99"), low=Decimal("97"), close=Decimal("98")
    )
    spec = make_spec(slippage=Decimal("2"))
    policy = ScriptedPolicy({0: open_action(Decimal("99"))})

    result = run([bar0, bar1], spec=spec, policy=policy)

    final = result.final_observation
    assert final.positions == ()
    assert final.account.available_funds == Decimal("100000")
    assert final.last_execution is not None
    assert final.last_execution[0].kind == "skipped"


def test_quantity_uses_two_percent_budget_and_min_trade_unit_floor() -> None:
    bar0 = standard_bar(0, close=Decimal("100"))
    bar1 = standard_bar(1)
    spec = make_spec(min_trade_unit=10, fee_per_unit=Decimal("1"))
    # 资金 1000 -> 单笔预算 20；风险距离 3 -> 20/3 = 6.66 不够一个 10 单位的最小交易单位。
    policy = ScriptedPolicy({0: open_action(Decimal("97"))})

    result = run([bar0, bar1], spec=spec, capital=Decimal("1000"), policy=policy)

    final = result.final_observation
    assert final.positions == ()
    assert final.last_execution is not None
    record = final.last_execution[0]
    assert record.kind == "skipped"
    assert record.reason is not None
    assert "预算" in record.reason
    assert result.executions == (record,)


def test_quantity_floors_to_min_trade_unit_multiple() -> None:
    bar0 = standard_bar(0, close=Decimal("100"))
    bar1 = standard_bar(1)
    spec = make_spec(min_trade_unit=10, slippage=Decimal("1"), fee_per_unit=Decimal("1"))
    policy = ScriptedPolicy({0: open_action(Decimal("97"))})

    result = run([bar0, bar1], spec=spec, capital=Decimal("100000"), policy=policy)

    # 入场价 101，风险距离 4；预算 2000 / 4 = 500 -> 500 是 10 的倍数。
    lot = result.final_observation.positions[0]
    assert lot.entry_price == Decimal("101")
    assert lot.remaining_qty == 500
    assert lot.remaining_qty % 10 == 0
    fee = Decimal("500") * Decimal("1")
    expected_available = Decimal("100000") - Decimal("500") * Decimal("101") - fee
    assert result.final_observation.account.available_funds == expected_available


def test_available_funds_caps_quantity_including_open_fee() -> None:
    bar0 = standard_bar(
        0, open=Decimal("10"), high=Decimal("10"), low=Decimal("9.99"), close=Decimal("10")
    )
    bar1 = standard_bar(
        1, open=Decimal("10"), high=Decimal("10"), low=Decimal("9.99"), close=Decimal("10")
    )
    spec = make_spec(price_tick=Decimal("0.01"), fee_per_unit=Decimal("1"))
    # 资金 100，预算 2，风险 0.02 -> 预算允许 100 单位；
    # 每单位占用 10 + 1 = 11，资金最多 9 单位（9×10 + 9 = 99 ≤ 100；10 单位需 110）。
    policy = ScriptedPolicy({0: open_action(Decimal("9.98"))})

    result = run([bar0, bar1], spec=spec, capital=Decimal("100"), policy=policy)

    lot = result.final_observation.positions[0]
    assert lot.remaining_qty == 9
    assert lot.entry_price == Decimal("10")
    assert result.final_observation.account.available_funds == Decimal("1")
    record = result.final_observation.last_execution
    assert record is not None
    assert record[0].qty == 9
    assert record[0].fee == Decimal("9")


def test_available_funds_below_min_unit_skips_open() -> None:
    bar0 = standard_bar(0, close=Decimal("100"))
    bar1 = standard_bar(1)
    spec = make_spec(min_trade_unit=10, price_tick=Decimal("0.01"))
    policy = ScriptedPolicy({0: open_action(Decimal("99.99"))})

    # 资金 100，预算 2，风险 0.01 -> 预算允许 200，但资金只够 0 个最小交易单位（10）。
    result = run([bar0, bar1], spec=spec, capital=Decimal("100"), policy=policy)

    final = result.final_observation
    assert final.positions == ()
    assert final.account.available_funds == Decimal("100")
    assert final.last_execution is not None
    record = final.last_execution[0]
    assert record.kind == "skipped"
    assert record.reason is not None
    assert "资金" in record.reason


def test_multiple_opens_create_independent_lots_in_order() -> None:
    bar0 = standard_bar(0, close=Decimal("100"))
    bar1 = standard_bar(
        1, open=Decimal("100"), high=Decimal("104"), low=Decimal("99"), close=Decimal("102")
    )
    action = Action(
        opens=[
            Open(instrument_key=KEY, stop_price=Decimal("90")),
            Open(instrument_key=KEY, stop_price=Decimal("90")),
        ]
    )
    policy = ScriptedPolicy({0: action})

    result = run([bar0, bar1], policy=policy)

    final = result.final_observation
    assert [lot.lot_id for lot in final.positions] == [1, 2]
    assert all(lot.entry_price == Decimal("100") for lot in final.positions)
    assert all(lot.entry_time == bar1.ts for lot in final.positions)
    assert all(lot.favorable_extreme == Decimal("104") for lot in final.positions)
    assert final.last_execution is not None
    assert [record.lot_id for record in final.last_execution] == [1, 2]
    assert result.executions == final.last_execution


def test_stop_above_decision_close_is_opened_as_short() -> None:
    bar0 = standard_bar(0, close=Decimal("100"))
    bar1 = standard_bar(1)
    policy = ScriptedPolicy({0: open_action(Decimal("102"))})

    result = run([bar0, bar1], policy=policy)

    final = result.final_observation
    assert len(final.positions) == 1
    lot = final.positions[0]
    assert lot.direction is Direction.SHORT
    assert lot.entry_price == Decimal("100")
    assert lot.initial_stop == Decimal("102")
    assert lot.current_stop == Decimal("102")
    assert lot.favorable_extreme == Decimal("99")
    assert lot.remaining_qty == 1000
    assert final.account.realized_equity == Decimal("100000")
    assert final.account.available_funds == Decimal("0")
    assert final.account.month_reserved_risk == Decimal("2000")
    assert final.last_execution is not None
    record = final.last_execution[0]
    assert record.kind == "open"
    assert record.lot_id == 1
    assert record.price == Decimal("100")


def test_repeated_runs_with_open_produce_identical_results() -> None:
    bar0 = standard_bar(0, close=Decimal("100"))
    bar1 = standard_bar(
        1, open=Decimal("101"), high=Decimal("103"), low=Decimal("100"), close=Decimal("102")
    )
    spec = make_spec(slippage=Decimal("0.5"), fee_per_unit=Decimal("2"))

    first_policy = ScriptedPolicy({0: open_action(Decimal("98"))})
    second_policy = ScriptedPolicy({0: open_action(Decimal("98"))})
    first = run([bar0, bar1], spec=spec, policy=first_policy)
    second = run([bar0, bar1], spec=spec, policy=second_policy)

    assert first.final_observation == second.final_observation
    assert first.executions == second.executions
    assert first_policy.observations == second_policy.observations
