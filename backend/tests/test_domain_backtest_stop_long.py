"""v1 多头既有批次的保护性止损测试（issue #11）。

只通过公开 ``run_backtest`` 入口验收：已在场多头批次在后续可卖 bar 上按当前止损检查，
开盘不高于止损以开盘为触发基准、否则最低触及止损以止损价为触发基准；触发基准施加
不利滑点并扣平仓费用，结转批次开仓成本后更新已实现权益与可用资金；批次退出且
``lot_id`` 不复用；不可卖 bar 不成交并继续等待；最后一根 bar 仍执行检查并形成最终
Observation。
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


def test_long_intraday_stop_exits_at_stop_with_slippage_fees_and_settlement() -> None:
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
            open=Decimal("102"),
            high=Decimal("103"),
            low=Decimal("97"),
            close=Decimal("101"),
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
    exit_price = Decimal("98") - Decimal("0.5")
    close_fee = Decimal(qty) * Decimal("2")
    gross_pnl = (exit_price - entry_price) * Decimal(qty)
    realized_pnl = gross_pnl - open_fee - close_fee
    expected_equity = Decimal("100000") + realized_pnl
    expected_available = available_after_open + exit_price * Decimal(qty) - close_fee
    assert realized_pnl == Decimal("-4568")
    assert expected_available == expected_equity == Decimal("95432")

    final = result.final_observation
    assert final.positions == ()
    assert final.account.realized_equity == expected_equity
    assert final.account.available_funds == expected_available
    assert final.account.month_reserved_risk == Decimal("0")

    assert final.last_execution is not None
    assert len(final.last_execution) == 1
    record = final.last_execution[0]
    assert record.kind == "stop_loss"
    assert record.reason is not None
    assert "止损" in record.reason
    assert "最低" in record.reason
    assert record.instrument_key == KEY
    assert record.lot_id == 1
    assert record.price == exit_price
    assert record.qty == qty
    assert record.fee == close_fee
    assert record.realized_pnl == realized_pnl

    assert len(result.executions) == 2
    open_record, stop_record = result.executions
    assert open_record.kind == "open"
    assert open_record.lot_id == 1
    assert open_record.price == entry_price
    assert open_record.qty == qty
    assert stop_record == record


def test_long_gap_below_stop_exits_at_open_minus_slippage() -> None:
    bars = [
        standard_bar(0, close=Decimal("100")),
        make_bar(
            1,
            open=Decimal("100"),
            high=Decimal("101"),
            low=Decimal("99"),
            close=Decimal("100"),
        ),
        make_bar(
            2,
            open=Decimal("95"),
            high=Decimal("96"),
            low=Decimal("94"),
            close=Decimal("95"),
        ),
    ]
    spec = make_spec(slippage=Decimal("0.5"), fee_per_unit=Decimal("2"))
    policy = ScriptedPolicy({0: open_action(Decimal("98"))})

    result = run(bars, spec=spec, policy=policy)

    # 入场 100.5，风险 2.5 -> 预算 2000 / 2.5 = 800 单位。
    qty = 800
    entry_price = Decimal("100.5")
    open_fee = Decimal(qty) * Decimal("2")
    available_after_open = Decimal("100000") - Decimal(qty) * entry_price - open_fee
    # 开空低 95 低于止损 98，以开盘 95 为触发基准，再减滑点 0.5。
    exit_price = Decimal("95") - Decimal("0.5")
    close_fee = Decimal(qty) * Decimal("2")
    gross_pnl = (exit_price - entry_price) * Decimal(qty)
    realized_pnl = gross_pnl - open_fee - close_fee
    assert realized_pnl == Decimal("-8000")
    expected_equity = Decimal("92000")
    expected_available = available_after_open + exit_price * Decimal(qty) - close_fee
    assert expected_available == expected_equity

    final = result.final_observation
    assert final.positions == ()
    assert final.account.realized_equity == expected_equity
    assert final.account.available_funds == expected_available
    assert final.account.month_reserved_risk == Decimal("0")
    assert final.last_execution is not None
    record = final.last_execution[0]
    assert record.kind == "stop_loss"
    assert record.reason is not None
    assert "开盘" in record.reason
    assert "止损" in record.reason
    assert record.price == exit_price
    assert record.qty == qty
    assert record.fee == close_fee
    assert record.realized_pnl == realized_pnl
    assert [item.kind for item in result.executions] == ["open", "stop_loss"]


@pytest.mark.parametrize(
    ("bar2", "reason_fragment"),
    [
        (
            make_bar(
                2,
                open=Decimal("98"),
                high=Decimal("99"),
                low=Decimal("97"),
                close=Decimal("98"),
            ),
            "开盘",
        ),
        (
            make_bar(
                2,
                open=Decimal("99"),
                high=Decimal("100"),
                low=Decimal("98"),
                close=Decimal("99"),
            ),
            "最低",
        ),
    ],
)
def test_long_stop_triggers_on_exact_touch_at_open_or_intraday_low(
    bar2: Bar,
    reason_fragment: str,
) -> None:
    bars = [
        standard_bar(0, close=Decimal("100")),
        make_bar(
            1,
            open=Decimal("100"),
            high=Decimal("101"),
            low=Decimal("99"),
            close=Decimal("100"),
        ),
        bar2,
    ]
    spec = make_spec(slippage=Decimal("0.5"))
    policy = ScriptedPolicy({0: open_action(Decimal("98"))})

    result = run(bars, spec=spec, policy=policy)

    # 入场 100.5，风险 2.5 -> 800 单位；两种触发基准都等于止损 98，实际成交 97.5。
    final = result.final_observation
    assert final.positions == ()
    assert final.last_execution is not None
    record = final.last_execution[0]
    assert record.kind == "stop_loss"
    assert record.reason is not None
    assert reason_fragment in record.reason
    assert record.price == Decimal("97.5")
    assert record.qty == 800


def test_unsellable_bar_waits_and_next_sellable_bar_uses_its_own_prices() -> None:
    bars = [
        standard_bar(0, close=Decimal("100")),
        make_bar(
            1,
            open=Decimal("100"),
            high=Decimal("101"),
            low=Decimal("99"),
            close=Decimal("100"),
        ),
        make_bar(
            2,
            open=Decimal("90"),
            high=Decimal("91"),
            low=Decimal("89"),
            close=Decimal("90"),
        ),
        make_bar(
            3,
            open=Decimal("99"),
            high=Decimal("100"),
            low=Decimal("97"),
            close=Decimal("98"),
        ),
    ]
    spec = make_spec(slippage=Decimal("0.5"), fee_per_unit=Decimal("2"))
    policy = ScriptedPolicy({0: open_action(Decimal("98"))})

    result = run(
        bars,
        spec=spec,
        policy=policy,
        tradability=ScriptedTradability(by_time={bars[2].ts: (True, False)}),
    )

    # bar2 不可卖：即使开盘与最低都穿过止损也不成交，批次与当前止损保持。
    bar2_observation = policy.observations[2]
    assert bar2_observation.last_execution is None
    assert [lot.lot_id for lot in bar2_observation.positions] == [1]
    lot = bar2_observation.positions[0]
    assert lot.current_stop == Decimal("98")
    assert bar2_observation.account.realized_equity == Decimal("100000")
    assert bar2_observation.account.available_funds == Decimal("18000")
    assert bar2_observation.account.month_reserved_risk == Decimal("2000")

    # bar3 可卖：开盘 99 高于止损，最低 97 触及止损，按止损 98 减滑点成交。
    final = result.final_observation
    assert final.positions == ()
    assert final.account.realized_equity == Decimal("94400")
    assert final.account.available_funds == Decimal("94400")
    assert final.account.month_reserved_risk == Decimal("0")
    assert final.last_execution is not None
    record = final.last_execution[0]
    assert record.kind == "stop_loss"
    assert record.reason is not None
    assert "最低" in record.reason
    assert record.price == Decimal("97.5")
    assert record.qty == 800
    assert record.realized_pnl == Decimal("-5600")
    assert [item.kind for item in result.executions] == ["open", "stop_loss"]


def test_lot_above_stop_survives_to_final_observation() -> None:
    bars = [
        standard_bar(0, close=Decimal("100")),
        make_bar(
            1,
            open=Decimal("100"),
            high=Decimal("101"),
            low=Decimal("99"),
            close=Decimal("100"),
        ),
        make_bar(
            2,
            open=Decimal("100"),
            high=Decimal("103"),
            low=Decimal("99"),
            close=Decimal("102"),
        ),
    ]
    policy = ScriptedPolicy({0: open_action(Decimal("98"))})

    result = run(bars, policy=policy)

    final = result.final_observation
    assert len(final.positions) == 1
    lot = final.positions[0]
    assert lot.lot_id == 1
    assert lot.direction is Direction.LONG
    assert lot.current_stop == Decimal("98")
    assert lot.favorable_extreme == Decimal("103")
    assert final.account.month_reserved_risk == Decimal("2000")
    assert final.last_execution is None
    assert [item.kind for item in result.executions] == ["open"]


def test_stop_exit_only_removes_target_lot_and_keeps_other_lot_untouched() -> None:
    bars = [
        standard_bar(0, close=Decimal("100")),
        make_bar(
            1,
            open=Decimal("100"),
            high=Decimal("102"),
            low=Decimal("99"),
            close=Decimal("100"),
        ),
        make_bar(
            2,
            open=Decimal("99"),
            high=Decimal("100"),
            low=Decimal("85"),
            close=Decimal("90"),
        ),
    ]
    action = Action(
        opens=[
            Open(instrument_key=KEY, stop_price=Decimal("90")),
            Open(instrument_key=KEY, stop_price=Decimal("80")),
        ]
    )
    policy = ScriptedPolicy({0: action})

    result = run(bars, policy=policy)

    # 批次 1：止损 90、风险 10 -> 200 单位；批次 2：止损 80、风险 20 -> 100 单位。
    final = result.final_observation
    assert [lot.lot_id for lot in final.positions] == [2]
    survivor = final.positions[0]
    assert survivor.instrument_key == KEY
    assert survivor.entry_price == Decimal("100")
    assert survivor.remaining_qty == 100
    assert survivor.initial_stop == Decimal("80")
    assert survivor.current_stop == Decimal("80")
    assert survivor.favorable_extreme == Decimal("102")

    assert final.account.realized_equity == Decimal("98000")
    assert final.account.available_funds == Decimal("88000")
    assert final.account.month_reserved_risk == Decimal("2000")

    assert final.last_execution is not None
    assert len(final.last_execution) == 1
    record = final.last_execution[0]
    assert record.kind == "stop_loss"
    assert record.lot_id == 1
    assert record.price == Decimal("90")
    assert record.qty == 200
    assert record.realized_pnl == Decimal("-2000")
    assert [item.kind for item in result.executions] == ["open", "open", "stop_loss"]
    assert [item.lot_id for item in result.executions] == [1, 2, 1]


def test_stop_exit_updates_equity_for_next_open_and_never_reuses_lot_id() -> None:
    bars = [
        standard_bar(0, close=Decimal("100")),
        make_bar(
            1,
            open=Decimal("100"),
            high=Decimal("101"),
            low=Decimal("99"),
            close=Decimal("100"),
        ),
        make_bar(
            2,
            open=Decimal("99"),
            high=Decimal("100"),
            low=Decimal("96"),
            close=Decimal("97"),
        ),
        make_bar(
            3,
            open=Decimal("100"),
            high=Decimal("102"),
            low=Decimal("99"),
            close=Decimal("100"),
        ),
        make_bar(
            4,
            open=Decimal("100"),
            high=Decimal("101"),
            low=Decimal("99"),
            close=Decimal("100"),
        ),
    ]
    spec = make_spec(slippage=Decimal("0.5"), fee_per_unit=Decimal("2"))
    policy = ScriptedPolicy(
        {0: open_action(Decimal("98")), 2: open_action(Decimal("90"))}
    )

    result = run(bars, spec=spec, policy=policy)

    # 首次开仓入场 100.5，止损 98，风险 2.5 -> 800 单位；止损成交后权益 94400。
    # 新开预算 94400 × 2% = 1888，风险 100.5 - 90 = 10.5 -> 预算上限 179 单位；
    # 月限额 6000 扣除已实现亏损 5600 后剩余 400，400 / 10.5 = 38.09 -> 月额度更紧，
    # 向下取整 38 单位。
    assert policy.observations[2].last_execution is not None
    stop_record = policy.observations[2].last_execution[0]
    assert stop_record.kind == "stop_loss"
    assert stop_record.lot_id == 1

    final = result.final_observation
    assert len(final.positions) == 1
    lot = final.positions[0]
    assert lot.lot_id == 2
    assert lot.entry_price == Decimal("100.5")
    assert lot.remaining_qty == 38
    assert lot.initial_stop == Decimal("90")
    assert final.account.realized_equity == Decimal("94400")
    expected_available = (
        Decimal("94400") - Decimal("38") * Decimal("100.5") - Decimal("38") * Decimal("2")
    )
    assert final.account.available_funds == expected_available
    assert final.account.month_reserved_risk == Decimal("10.5") * Decimal("38")

    assert [item.kind for item in result.executions] == ["open", "stop_loss", "open"]
    assert [item.lot_id for item in result.executions] == [1, 1, 2]


def test_repeated_long_stop_runs_are_identical() -> None:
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
            open=Decimal("102"),
            high=Decimal("103"),
            low=Decimal("97"),
            close=Decimal("101"),
        ),
    ]
    spec = make_spec(slippage=Decimal("0.5"), fee_per_unit=Decimal("2"))
    first_policy = ScriptedPolicy({0: open_action(Decimal("98"))})
    second_policy = ScriptedPolicy({0: open_action(Decimal("98"))})

    first = run(bars, spec=spec, policy=first_policy)
    second = run(bars, spec=spec, policy=second_policy)

    assert first.final_observation == second.final_observation
    assert first.executions == second.executions
    assert first_policy.observations == second_policy.observations
