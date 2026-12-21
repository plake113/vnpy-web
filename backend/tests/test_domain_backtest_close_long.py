"""v1 多头全平与已实现盈亏测试（issue #7）。

只通过公开 ``run_backtest`` 入口验收：全平意图只在紧邻下一根可卖时按开盘价减不利
滑点成交；平仓净盈亏结转开仓费用并扣除平仓费用；已实现权益与可用资金即时更新；
批次退出且 ``lot_id`` 不复用；后续开仓按更新后的已实现权益重算 2% 单笔预算。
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
    Close,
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


def close_action(lot_id: int = 1) -> Action:
    return Action(closes=[Close(lot_id=lot_id)])


def test_long_full_close_executes_next_bar_at_open_minus_slippage_and_fees() -> None:
    bars = [
        standard_bar(0, close=Decimal("100")),
        make_bar(
            1,
            open=Decimal("101"),
            high=Decimal("103"),
            low=Decimal("100"),
            close=Decimal("102"),
        ),
        make_bar(
            2,
            open=Decimal("110"),
            high=Decimal("111"),
            low=Decimal("109"),
            close=Decimal("110"),
        ),
    ]
    spec = make_spec(slippage=Decimal("0.5"), fee_per_unit=Decimal("2"))
    policy = ScriptedPolicy({0: open_action(Decimal("98")), 1: close_action(1)})

    result = run(bars, spec=spec, policy=policy)

    # 手算：入场 101.5，止损 98，风险距离 3.5；预算 2000 / 3.5 = 571 单位。
    qty = 571
    entry_price = Decimal("101.5")
    open_fee = Decimal(qty) * Decimal("2")
    available_after_open = (
        Decimal("100000") - Decimal(qty) * entry_price - open_fee
    )
    exit_price = Decimal("110") - Decimal("0.5")
    close_fee = Decimal(qty) * Decimal("2")
    gross_pnl = (exit_price - entry_price) * Decimal(qty)
    realized_pnl = gross_pnl - open_fee - close_fee
    expected_equity = Decimal("100000") + realized_pnl
    expected_available = (
        available_after_open + exit_price * Decimal(qty) - close_fee
    )
    assert realized_pnl == Decimal("2284")
    assert expected_available == expected_equity == Decimal("102284")

    final = result.final_observation
    assert final.positions == ()
    assert final.account.realized_equity == expected_equity
    assert final.account.available_funds == expected_available
    assert final.account.month_reserved_risk == Decimal("0")

    assert final.last_execution is not None
    assert len(final.last_execution) == 1
    record = final.last_execution[0]
    assert record.kind == "close"
    assert record.reason == "策略全量平仓"
    assert record.instrument_key == KEY
    assert record.lot_id == 1
    assert record.price == exit_price
    assert record.qty == qty
    assert record.fee == close_fee
    assert record.realized_pnl == realized_pnl

    assert len(result.executions) == 2
    open_record, close_record = result.executions
    assert open_record.kind == "open"
    assert open_record.lot_id == 1
    assert close_record == record


def test_long_full_close_loss_reduces_equity_and_available_funds() -> None:
    bars = [
        standard_bar(0, close=Decimal("100")),
        make_bar(
            1,
            open=Decimal("101"),
            high=Decimal("103"),
            low=Decimal("100"),
            close=Decimal("102"),
        ),
        make_bar(
            2,
            open=Decimal("99"),
            high=Decimal("100"),
            low=Decimal("99"),
            close=Decimal("99"),
        ),
    ]
    spec = make_spec(slippage=Decimal("0.5"), fee_per_unit=Decimal("2"))
    policy = ScriptedPolicy({0: open_action(Decimal("98")), 1: close_action(1)})

    result = run(bars, spec=spec, policy=policy)

    # 出场 99 - 0.5 = 98.5；(98.5 - 101.5) * 571 - 2 * 1142 = -3997。
    final = result.final_observation
    assert final.positions == ()
    assert final.account.realized_equity == Decimal("96003")
    assert final.account.available_funds == Decimal("96003")
    assert final.last_execution is not None
    record = final.last_execution[0]
    assert record.kind == "close"
    assert record.price == Decimal("98.5")
    assert record.realized_pnl == Decimal("-3997")


def test_unsellable_next_bar_expires_close_and_keeps_lot_without_retry() -> None:
    bars = [
        standard_bar(0, close=Decimal("100")),
        standard_bar(1, close=Decimal("100")),
        standard_bar(2, close=Decimal("100")),
        standard_bar(3, close=Decimal("100")),
    ]
    policy = ScriptedPolicy({0: open_action(Decimal("90")), 1: close_action(1)})

    result = run(
        bars,
        capital=Decimal("100000"),
        policy=policy,
        tradability=ScriptedTradability(by_time={bars[2].ts: (True, False)}),
    )

    # 入场 100，风险 10，预算 2000 -> 200 单位；开仓占用 20000。
    bar2_observation = policy.observations[2]
    assert bar2_observation.last_execution is not None
    expired = bar2_observation.last_execution[0]
    assert expired.kind == "expired"
    assert expired.instrument_key == KEY
    assert expired.lot_id == 1
    assert expired.reason is not None
    assert "不可卖出" in expired.reason
    assert [lot.lot_id for lot in bar2_observation.positions] == [1]

    final = result.final_observation
    assert len(final.positions) == 1
    lot = final.positions[0]
    assert lot.lot_id == 1
    assert lot.remaining_qty == 200
    assert lot.entry_price == Decimal("100")
    assert final.account.realized_equity == Decimal("100000")
    assert final.account.available_funds == Decimal("80000")
    assert final.account.month_reserved_risk == Decimal("2000")
    assert final.last_execution is None
    assert len(result.executions) == 2
    assert result.executions[1] == expired


@pytest.mark.parametrize(
    ("exit_open", "expected_equity", "expected_next_qty"),
    [
        (Decimal("110"), Decimal("102284"), 584),
        (Decimal("99"), Decimal("96003"), 548),
    ],
)
def test_next_open_recomputes_two_percent_budget_from_updated_equity(
    exit_open: Decimal,
    expected_equity: Decimal,
    expected_next_qty: int,
) -> None:
    bars = [
        standard_bar(0, close=Decimal("100")),
        make_bar(
            1,
            open=Decimal("101"),
            high=Decimal("103"),
            low=Decimal("100"),
            close=Decimal("102"),
        ),
        make_bar(
            2,
            open=exit_open,
            high=exit_open + Decimal("1"),
            low=exit_open - Decimal("1"),
            close=exit_open,
        ),
        make_bar(
            3,
            open=Decimal("101"),
            high=Decimal("103"),
            low=Decimal("100"),
            close=Decimal("102"),
        ),
    ]
    spec = make_spec(slippage=Decimal("0.5"), fee_per_unit=Decimal("2"))
    policy = ScriptedPolicy(
        {
            0: open_action(Decimal("98")),
            1: close_action(1),
            2: open_action(Decimal("98")),
        }
    )

    result = run(bars, spec=spec, policy=policy)

    final = result.final_observation
    assert len(final.positions) == 1
    second_lot = final.positions[0]
    assert second_lot.lot_id == 2
    assert second_lot.remaining_qty == expected_next_qty
    assert second_lot.entry_price == Decimal("101.5")
    assert final.account.realized_equity == expected_equity
    # 盈亏已通过平仓结算，新的开仓费用尚未进入已实现权益。
    assert result.executions[1].kind == "close"
    assert result.executions[2].kind == "open"
    assert result.executions[2].lot_id == 2


def test_second_open_after_close_does_not_reuse_lot_id() -> None:
    bars = [
        standard_bar(0, close=Decimal("100")),
        standard_bar(1, close=Decimal("100")),
        standard_bar(2, close=Decimal("100")),
        standard_bar(3, close=Decimal("100")),
    ]
    policy = ScriptedPolicy(
        {
            0: open_action(Decimal("90")),
            1: close_action(1),
            2: open_action(Decimal("90")),
        }
    )

    result = run(bars, policy=policy)

    final = result.final_observation
    assert [lot.lot_id for lot in final.positions] == [2]
    assert [record.kind for record in result.executions] == ["open", "close", "open"]
    assert [record.lot_id for record in result.executions] == [1, 1, 2]
    assert final.positions[0].direction is Direction.LONG


def test_close_and_open_in_same_action_process_close_first() -> None:
    bars = [
        standard_bar(0, close=Decimal("100")),
        standard_bar(1, close=Decimal("100")),
        make_bar(
            2,
            open=Decimal("110"),
            high=Decimal("111"),
            low=Decimal("109"),
            close=Decimal("110"),
        ),
    ]
    spec = make_spec(slippage=Decimal("0"), fee_per_unit=Decimal("0"))
    policy = ScriptedPolicy(
        {
            0: open_action(Decimal("90")),
            1: Action(
                closes=[Close(lot_id=1)],
                opens=[Open(instrument_key=KEY, stop_price=Decimal("90"))],
            ),
        }
    )

    result = run(bars, spec=spec, policy=policy)

    final = result.final_observation
    assert [lot.lot_id for lot in final.positions] == [2]
    # 首次开仓 200 单位；平仓盈利 10 * 200 = 2000 后，已实现权益 102000，
    # 新开预算 2040，风险距离 20（入场 110 - 止损 90）-> 102 单位。
    assert result.executions[1].kind == "close"
    assert result.executions[1].realized_pnl == Decimal("2000")
    assert result.executions[2].kind == "open"
    assert result.executions[2].lot_id == 2
    assert result.executions[2].qty == 102
    assert final.positions[0].remaining_qty == 102
