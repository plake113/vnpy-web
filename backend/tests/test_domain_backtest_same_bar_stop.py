"""v1 新开批次当根受保护测试（issue #13）。

只通过公开 ``run_backtest`` 入口验收：当根开盘成交的新批次从成交后的同一根 bar 起
即接受保护性止损检查（多头用当根最低价、空头用当根最高价镜像），触及止损时按盘中
止损规则成交并完整结算开平仓两次费用与已实现盈亏；已被当根止损的批次不留在
``positions``，``last_execution`` 按发生顺序同时包含开仓与止损成交且 ``lot_id``
只分配一次；未触及的新批次保留且有利极值包含成交当根的高低价。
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
    Action,
    Bar,
    Observation,
    Open,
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


def open_action(stop_price: Decimal = Decimal("98")) -> Action:
    return Action(opens=[Open(instrument_key=KEY, stop_price=stop_price)])


@pytest.mark.parametrize("low", [Decimal("98"), Decimal("97")])
def test_long_new_lot_stopped_in_same_bar_settles_fees_slippage_and_order(
    low: Decimal,
) -> None:
    bars = [
        standard_bar(0, close=Decimal("100")),
        make_bar(
            1,
            open=Decimal("101"),
            high=Decimal("103"),
            low=low,
            close=Decimal("100"),
        ),
    ]
    spec = make_spec(slippage=Decimal("0.5"), fee_per_unit=Decimal("2"))
    policy = ScriptedPolicy({0: open_action(Decimal("98"))})

    result = run(bars, spec=spec, policy=policy)

    # 手算：入场 101.5，止损 98，风险 3.5；预算 2000 / 3.5 = 571 单位。
    qty = 571
    entry_price = Decimal("101.5")
    open_fee = Decimal(qty) * Decimal("2")
    available_after_open = Decimal("100000") - Decimal(qty) * entry_price - open_fee
    # 当根开盘 101 高于止损，最低 98 触及止损：以止损 98 为触发基准再减滑点 0.5。
    exit_price = Decimal("98") - Decimal("0.5")
    close_fee = Decimal(qty) * Decimal("2")
    gross_pnl = (exit_price - entry_price) * Decimal(qty)
    realized_pnl = gross_pnl - open_fee - close_fee
    expected_equity = Decimal("100000") + realized_pnl
    expected_available = available_after_open + exit_price * Decimal(qty) - close_fee
    assert realized_pnl == Decimal("-4568")
    assert expected_equity == expected_available == Decimal("95432")

    final = result.final_observation
    assert final.positions == ()
    assert final.account.realized_equity == expected_equity
    assert final.account.available_funds == expected_available
    assert final.account.month_reserved_risk == Decimal("0")

    assert final.last_execution is not None
    assert [record.kind for record in final.last_execution] == ["open", "stop_loss"]
    open_record, stop_record = final.last_execution
    assert open_record.lot_id == 1
    assert open_record.price == entry_price
    assert open_record.qty == qty
    assert open_record.fee == open_fee
    assert open_record.realized_pnl is None
    assert stop_record.lot_id == 1
    assert stop_record.instrument_key == KEY
    assert stop_record.price == exit_price
    assert stop_record.qty == qty
    assert stop_record.fee == close_fee
    assert stop_record.realized_pnl == realized_pnl
    assert stop_record.reason is not None
    assert "最低" in stop_record.reason
    assert "止损" in stop_record.reason
    assert result.executions == final.last_execution


@pytest.mark.parametrize("high", [Decimal("102"), Decimal("103")])
def test_short_new_lot_stopped_in_same_bar_mirrors_long_rules(
    high: Decimal,
) -> None:
    bars = [
        standard_bar(0, close=Decimal("100")),
        make_bar(
            1,
            open=Decimal("100"),
            high=high,
            low=Decimal("98"),
            close=Decimal("100"),
        ),
    ]
    spec = make_spec(slippage=Decimal("0.5"), fee_per_unit=Decimal("2"))
    policy = ScriptedPolicy({0: open_action(Decimal("102"))})

    result = run(bars, spec=spec, policy=policy)

    # 手算：入场 100 - 0.5 = 99.5，止损 102，风险 2.5；预算 2000 / 2.5 = 800 单位。
    qty = 800
    entry_price = Decimal("99.5")
    open_fee = Decimal(qty) * Decimal("2")
    available_after_open = Decimal("100000") - Decimal(qty) * entry_price - open_fee
    # 当根开盘 100 低于止损，最高 102 触及止损：以止损 102 为触发基准再加滑点 0.5。
    exit_price = Decimal("102") + Decimal("0.5")
    close_fee = Decimal(qty) * Decimal("2")
    gross_pnl = (entry_price - exit_price) * Decimal(qty)
    realized_pnl = gross_pnl - open_fee - close_fee
    expected_equity = Decimal("100000") + realized_pnl
    expected_available = (
        available_after_open + entry_price * Decimal(qty) + gross_pnl - close_fee
    )
    assert realized_pnl == Decimal("-5600")
    assert expected_equity == expected_available == Decimal("94400")

    final = result.final_observation
    assert final.positions == ()
    assert final.account.realized_equity == expected_equity
    assert final.account.available_funds == expected_available
    assert final.account.month_reserved_risk == Decimal("0")

    assert final.last_execution is not None
    assert [record.kind for record in final.last_execution] == ["open", "stop_loss"]
    open_record, stop_record = final.last_execution
    assert open_record.lot_id == 1
    assert open_record.price == entry_price
    assert open_record.qty == qty
    assert open_record.fee == open_fee
    assert stop_record.lot_id == 1
    assert stop_record.instrument_key == KEY
    assert stop_record.price == exit_price
    assert stop_record.qty == qty
    assert stop_record.fee == close_fee
    assert stop_record.realized_pnl == realized_pnl
    assert stop_record.reason is not None
    assert "最高" in stop_record.reason
    assert "止损" in stop_record.reason
    assert result.executions == final.last_execution


def test_long_new_lot_not_touched_stays_with_favorable_extreme_from_entry_bar() -> None:
    bars = [
        standard_bar(0, close=Decimal("100")),
        make_bar(
            1,
            open=Decimal("101"),
            high=Decimal("105"),
            low=Decimal("99"),
            close=Decimal("102"),
        ),
    ]
    spec = make_spec(slippage=Decimal("0.5"), fee_per_unit=Decimal("2"))
    policy = ScriptedPolicy({0: open_action(Decimal("98"))})

    result = run(bars, spec=spec, policy=policy)

    final = result.final_observation
    assert len(final.positions) == 1
    lot = final.positions[0]
    assert lot.lot_id == 1
    assert lot.direction is Direction.LONG
    assert lot.entry_price == Decimal("101.5")
    assert lot.remaining_qty == 571
    assert lot.initial_stop == Decimal("98")
    assert lot.current_stop == Decimal("98")
    assert lot.favorable_extreme == Decimal("105")
    assert final.account.realized_equity == Decimal("100000")
    assert final.account.month_reserved_risk == Decimal("3.5") * Decimal("571")
    assert final.last_execution is not None
    assert [record.kind for record in final.last_execution] == ["open"]
    assert [record.kind for record in result.executions] == ["open"]


def test_short_new_lot_not_touched_stays_with_favorable_extreme_from_entry_bar() -> None:
    bars = [
        standard_bar(0, close=Decimal("100")),
        make_bar(
            1,
            open=Decimal("100"),
            high=Decimal("101"),
            low=Decimal("95"),
            close=Decimal("98"),
        ),
    ]
    spec = make_spec(slippage=Decimal("0.5"), fee_per_unit=Decimal("2"))
    policy = ScriptedPolicy({0: open_action(Decimal("104"))})

    result = run(bars, spec=spec, policy=policy)

    final = result.final_observation
    assert len(final.positions) == 1
    lot = final.positions[0]
    assert lot.lot_id == 1
    assert lot.direction is Direction.SHORT
    assert lot.entry_price == Decimal("99.5")
    assert lot.remaining_qty == 444
    assert lot.initial_stop == Decimal("104")
    assert lot.current_stop == Decimal("104")
    assert lot.favorable_extreme == Decimal("95")
    assert final.account.realized_equity == Decimal("100000")
    assert final.account.month_reserved_risk == Decimal("4.5") * Decimal("444")
    assert final.last_execution is not None
    assert [record.kind for record in final.last_execution] == ["open"]
    assert [record.kind for record in result.executions] == ["open"]


def test_same_bar_stop_updates_state_for_next_decision_and_never_reuses_lot_id() -> None:
    bars = [
        standard_bar(0, close=Decimal("100")),
        make_bar(
            1,
            open=Decimal("101"),
            high=Decimal("103"),
            low=Decimal("97"),
            close=Decimal("100"),
        ),
        make_bar(
            2,
            open=Decimal("100"),
            high=Decimal("101"),
            low=Decimal("99"),
            close=Decimal("100"),
        ),
    ]
    spec = make_spec(slippage=Decimal("0.5"), fee_per_unit=Decimal("2"))
    policy = ScriptedPolicy(
        {0: open_action(Decimal("98")), 1: open_action(Decimal("90"))}
    )

    result = run(bars, spec=spec, policy=policy)

    # bar1 当根开平后已实现权益 95432，下一份 Observation 即可见。
    bar1_observation = policy.observations[1]
    assert bar1_observation.positions == ()
    assert bar1_observation.account.realized_equity == Decimal("95432")
    assert bar1_observation.account.available_funds == Decimal("95432")
    assert bar1_observation.last_execution is not None
    assert [record.kind for record in bar1_observation.last_execution] == [
        "open",
        "stop_loss",
    ]

    # 下一根按更新后权益重算预算：95432 × 2% = 1908.64，风险 100.5 - 90 = 10.5
    # -> 预算上限 181 单位；但月限额 6000 扣除当月已实现亏损 4568 后剩余 1432，
    # 1432 / 10.5 = 136.38 -> 月额度更紧，向下取整 136 单位；新批次得到 lot_id 2。
    final = result.final_observation
    assert len(final.positions) == 1
    lot = final.positions[0]
    assert lot.lot_id == 2
    assert lot.entry_price == Decimal("100.5")
    assert lot.remaining_qty == 136
    assert lot.initial_stop == Decimal("90")
    assert [item.kind for item in result.executions] == ["open", "stop_loss", "open"]
    assert [item.lot_id for item in result.executions] == [1, 1, 2]
