"""v1 调止损的收紧校验与下一根生效测试（issue #15）。

只通过公开 ``run_backtest`` 入口验收：``stop_updates`` 在紧邻下一根开盘跳空检查之前
应用；只接受正数、对齐 tick、多头严格上移或空头严格下移的新止损；``initial_stop``
永远保持开仓首次给出的值；调止损可位于上一收盘价的非保护侧并仍按保护性止损规则
在下一根成交；相等、放宽、错侧、未对齐或非正数都使整批 Action 被拒绝且不能修改当前止损。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest

from app.domain.backtest import BacktestResult, run_backtest
from app.domain.environment import AlwaysTradable, InstrumentSpec, Tradability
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


def update_action(lot_id: int, stop_price: Decimal) -> Action:
    return Action(stop_updates=[StopUpdate(lot_id=lot_id, stop_price=stop_price)])


def test_long_stop_update_applies_before_next_gap_check_and_preserves_initial_stop() -> None:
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
            low=Decimal("101.5"),
            close=Decimal("102"),
        ),
        make_bar(
            3,
            open=Decimal("101"),
            high=Decimal("102"),
            low=Decimal("100"),
            close=Decimal("101"),
        ),
    ]
    spec = make_spec(slippage=Decimal("0.5"), fee_per_unit=Decimal("2"))
    policy = ScriptedPolicy(
        {
            0: open_action(Decimal("98")),
            1: update_action(1, Decimal("100")),
            2: update_action(1, Decimal("102")),
        }
    )

    result = run(bars, spec=spec, policy=policy)

    # bar1 入场 101.5，风险距离 3.5，预算 2000 / 3.5 -> 571 单位。
    qty = 571
    entry_price = Decimal("101.5")
    open_fee = Decimal(qty) * Decimal("2")
    # bar2 应用第一笔调止损后未触发；仓位可见当前止损已更新而初始止损不变。
    after_first_update = policy.observations[2]
    assert len(after_first_update.positions) == 1
    lot = after_first_update.positions[0]
    assert lot.lot_id == 1
    assert lot.initial_stop == Decimal("98")
    assert lot.current_stop == Decimal("100")
    # 风险占用立即按新止损重算：(101.5 - 100) * 571。
    assert after_first_update.account.month_reserved_risk == Decimal("856.5")

    # bar3 应用第二笔调止损 102 后，开盘 101 <= 102 触发跳空止损。
    exit_price = Decimal("101") - Decimal("0.5")
    close_fee = Decimal(qty) * Decimal("2")
    gross_pnl = (exit_price - entry_price) * Decimal(qty)
    realized_pnl = gross_pnl - open_fee - close_fee
    available_after_open = (
        Decimal("100000") - Decimal(qty) * entry_price - open_fee
    )
    expected_available = available_after_open + exit_price * Decimal(qty) - close_fee
    assert gross_pnl == Decimal("-571")
    assert realized_pnl == Decimal("-2855")
    assert expected_available == Decimal("97145")
    assert Decimal("100000") + realized_pnl == expected_available

    final = result.final_observation
    assert final.positions == ()
    assert final.account.realized_equity == expected_available
    assert final.account.available_funds == expected_available
    assert final.account.month_reserved_risk == Decimal("0")

    assert final.last_execution is not None
    assert [record.kind for record in final.last_execution] == [
        "stop_update",
        "stop_loss",
    ]
    stop_update_record, stop_record = final.last_execution
    assert stop_update_record.lot_id == 1
    assert stop_update_record.price == Decimal("102")
    assert stop_record.kind == "stop_loss"
    assert stop_record.reason == "开盘跳空触发保护性止损"
    assert stop_record.lot_id == 1
    assert stop_record.price == exit_price
    assert stop_record.qty == qty
    assert stop_record.fee == close_fee
    assert stop_record.realized_pnl == realized_pnl

    assert [record.kind for record in result.executions] == [
        "open",
        "stop_update",
        "stop_update",
        "stop_loss",
    ]
    assert result.executions[1].price == Decimal("100")


def test_long_stop_update_above_last_close_triggers_as_stop_not_limit() -> None:
    bars = [
        standard_bar(0, close=Decimal("100")),
        make_bar(
            1,
            open=Decimal("101"),
            high=Decimal("103"),
            low=Decimal("100"),
            close=Decimal("101"),
        ),
        make_bar(
            2,
            open=Decimal("104"),
            high=Decimal("105"),
            low=Decimal("101"),
            close=Decimal("103"),
        ),
    ]
    spec = make_spec(slippage=Decimal("0.5"))
    policy = ScriptedPolicy(
        {
            0: open_action(Decimal("98")),
            # 多头止损 102 位于 bar1 收盘价 101 上方（非保护侧）。
            1: update_action(1, Decimal("102")),
        }
    )

    result = run(bars, spec=spec, policy=policy)

    # 下一根开盘 104 未触发开盘跳空，最低 101 触及 102，按止损价而非限价成交。
    final = result.final_observation
    assert final.positions == ()
    assert final.last_execution is not None
    assert [record.kind for record in final.last_execution] == [
        "stop_update",
        "stop_loss",
    ]
    stop_record = final.last_execution[1]
    assert stop_record.kind == "stop_loss"
    assert stop_record.reason == "最低价触及保护性止损"
    assert stop_record.price == Decimal("102") - Decimal("0.5")
    # 若被当成限价卖单，开盘 104 会得到更优成交价；实际仍按止损规则在 102 触发。
    assert stop_record.price != Decimal("104") - Decimal("0.5")
    # 入场 101.5，出场 101.5，费用为零，已实现盈亏为零。
    assert stop_record.realized_pnl == Decimal("0")
    assert final.account.realized_equity == Decimal("100000")
    assert final.account.available_funds == Decimal("100000")


def test_short_stop_update_lowers_stop_and_triggers_gap_at_next_open() -> None:
    bars = [
        standard_bar(0, close=Decimal("100")),
        make_bar(
            1,
            open=Decimal("99"),
            high=Decimal("100"),
            low=Decimal("98"),
            close=Decimal("99"),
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
        {
            0: open_action(Decimal("102")),
            1: update_action(1, Decimal("98")),
        }
    )

    result = run(bars, spec=spec, policy=policy)

    # bar1 空头入场 99 - 0.5 = 98.5，风险 102 - 98.5 = 3.5，预算 2000 / 3.5 -> 571。
    qty = 571
    entry_price = Decimal("98.5")
    open_fee = Decimal(qty) * Decimal("2")
    # bar2 开盘 100 >= 新止损 98，按开盘 100 + 0.5 买回。
    exit_price = Decimal("100") + Decimal("0.5")
    close_fee = Decimal(qty) * Decimal("2")
    gross_pnl = (entry_price - exit_price) * Decimal(qty)
    realized_pnl = gross_pnl - open_fee - close_fee
    assert gross_pnl == Decimal("-1142")
    assert realized_pnl == Decimal("-3426")

    available_after_open = (
        Decimal("100000") - Decimal(qty) * entry_price - open_fee
    )
    expected_available = (
        available_after_open
        + entry_price * Decimal(qty)
        + gross_pnl
        - close_fee
    )
    assert expected_available == Decimal("96574")

    final = result.final_observation
    assert final.positions == ()
    assert final.account.realized_equity == expected_available
    assert final.account.available_funds == expected_available
    assert final.account.month_reserved_risk == Decimal("0")
    assert final.last_execution is not None
    assert [record.kind for record in final.last_execution] == [
        "stop_update",
        "stop_loss",
    ]
    stop_record = final.last_execution[1]
    assert stop_record.kind == "stop_loss"
    assert stop_record.reason == "开盘跳空触发保护性止损"
    assert stop_record.price == exit_price
    assert stop_record.qty == qty
    assert stop_record.fee == close_fee
    assert stop_record.realized_pnl == realized_pnl


def test_short_stop_update_keeps_initial_stop_and_triggers_intraday_at_new_stop() -> None:
    bars = [
        standard_bar(0, close=Decimal("100")),
        make_bar(
            1,
            open=Decimal("99"),
            high=Decimal("100"),
            low=Decimal("98"),
            close=Decimal("99"),
        ),
        make_bar(
            2,
            open=Decimal("98"),
            high=Decimal("98.5"),
            low=Decimal("97"),
            close=Decimal("98"),
        ),
        make_bar(
            3,
            open=Decimal("96"),
            high=Decimal("97.5"),
            low=Decimal("95"),
            close=Decimal("96"),
        ),
    ]
    policy = ScriptedPolicy(
        {
            0: open_action(Decimal("102")),
            1: update_action(1, Decimal("99")),
            2: update_action(1, Decimal("97")),
        }
    )

    result = run(bars, policy=policy)

    # bar1 入场 99，风险 3，预算 2000 / 3 -> 666 单位。
    qty = 666
    # bar2 应用止损 99 后未触发；当前止损更新到入场价，初始止损与批次不变。
    after_first_update = policy.observations[2]
    assert len(after_first_update.positions) == 1
    lot = after_first_update.positions[0]
    assert lot.lot_id == 1
    assert lot.entry_price == Decimal("99")
    assert lot.remaining_qty == qty
    assert lot.initial_stop == Decimal("102")
    assert lot.current_stop == Decimal("99")
    assert lot.favorable_extreme == Decimal("97")
    assert after_first_update.account.month_reserved_risk == Decimal("0")

    # bar3 应用止损 97 后开盘 96 未穿过，最高 97.5 触及 97，按新止损盘中成交。
    final = result.final_observation
    assert final.positions == ()
    assert final.account.realized_equity == Decimal("100000") + Decimal("1332")
    assert final.account.available_funds == Decimal("101332")
    assert final.last_execution is not None
    assert [record.kind for record in final.last_execution] == [
        "stop_update",
        "stop_loss",
    ]
    stop_record = final.last_execution[1]
    assert stop_record.reason == "最高价触及保护性止损"
    assert stop_record.price == Decimal("97")
    assert stop_record.qty == qty
    assert stop_record.realized_pnl == Decimal("1332")
    assert [record.kind for record in result.executions] == [
        "open",
        "stop_update",
        "stop_update",
        "stop_loss",
    ]


@pytest.mark.parametrize(
    "candidate",
    [
        Decimal("98"),  # 与当前止损相等
        Decimal("97"),  # 放宽到当前止损下方
        Decimal("98.5"),  # 高于当前止损但未对齐 tick
        Decimal("0"),  # 非正数
        Decimal("-1"),  # 负数
    ],
)
def test_invalid_long_stop_update_leaves_current_stop_unchanged(
    candidate: Decimal,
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
            open=Decimal("102"),
            high=Decimal("103"),
            low=Decimal("101"),
            close=Decimal("102"),
        ),
        make_bar(
            3,
            open=Decimal("102"),
            high=Decimal("103"),
            low=Decimal("102"),
            close=Decimal("102"),
        ),
    ]
    policy = ScriptedPolicy(
        {
            0: open_action(Decimal("98")),
            1: update_action(1, candidate),
        }
    )

    result = run(bars, policy=policy)

    observation = policy.observations[2]
    assert len(observation.positions) == 1
    lot = observation.positions[0]
    assert lot.initial_stop == Decimal("98")
    assert lot.current_stop == Decimal("98")
    assert observation.last_execution is not None
    record = observation.last_execution[0]
    assert record.kind == "rejected"
    assert record.instrument_key == KEY
    assert record.lot_id == 1
    assert record.reason is not None
    assert "止损" in record.reason
    # 后续 bar 未触及原止损，仓位保持在场。
    final = result.final_observation
    assert len(final.positions) == 1
    assert final.positions[0].current_stop == Decimal("98")
    assert final.account.month_reserved_risk == Decimal("3") * Decimal("666")


@pytest.mark.parametrize(
    "candidate",
    [
        Decimal("102"),  # 与当前止损相等
        Decimal("103"),  # 放宽到当前止损上方
        Decimal("101.5"),  # 低于当前止损但未对齐 tick
        Decimal("0"),  # 非正数
        Decimal("-1"),  # 负数
    ],
)
def test_invalid_short_stop_update_leaves_current_stop_unchanged(
    candidate: Decimal,
) -> None:
    bars = [
        standard_bar(0, close=Decimal("100")),
        make_bar(
            1,
            open=Decimal("99"),
            high=Decimal("100"),
            low=Decimal("98"),
            close=Decimal("99"),
        ),
        make_bar(
            2,
            open=Decimal("99"),
            high=Decimal("100"),
            low=Decimal("98.5"),
            close=Decimal("99"),
        ),
        make_bar(
            3,
            open=Decimal("99"),
            high=Decimal("100"),
            low=Decimal("98.5"),
            close=Decimal("99"),
        ),
    ]
    policy = ScriptedPolicy(
        {
            0: open_action(Decimal("102")),
            1: update_action(1, candidate),
        }
    )

    result = run(bars, policy=policy)

    observation = policy.observations[2]
    assert len(observation.positions) == 1
    lot = observation.positions[0]
    assert lot.initial_stop == Decimal("102")
    assert lot.current_stop == Decimal("102")
    assert observation.last_execution is not None
    record = observation.last_execution[0]
    assert record.kind == "rejected"
    assert record.instrument_key == KEY
    assert record.lot_id == 1
    assert record.reason is not None
    assert "止损" in record.reason
    final = result.final_observation
    assert len(final.positions) == 1
    assert final.positions[0].current_stop == Decimal("102")
    assert final.account.month_reserved_risk == Decimal("3") * Decimal("666")


def test_stop_update_tick_alignment_accepts_fractional_tick_and_rejects_unaligned() -> None:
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
            low=Decimal("101"),
            close=Decimal("102"),
        ),
        make_bar(
            3,
            open=Decimal("102"),
            high=Decimal("103"),
            low=Decimal("101"),
            close=Decimal("102"),
        ),
        make_bar(
            4,
            open=Decimal("102"),
            high=Decimal("103"),
            low=Decimal("101"),
            close=Decimal("102"),
        ),
    ]
    spec = make_spec(price_tick=Decimal("0.5"))
    policy = ScriptedPolicy(
        {
            0: open_action(Decimal("98")),
            # 98.5 是 0.5 的整数倍，且严格高于当前止损 98。
            1: update_action(1, Decimal("98.5")),
            # 98.75 未对齐 0.5 的 tick，应被拒绝且不改动 98.5。
            2: update_action(1, Decimal("98.75")),
        }
    )

    result = run(bars, spec=spec, policy=policy)

    after_valid = policy.observations[2]
    assert len(after_valid.positions) == 1
    assert after_valid.positions[0].initial_stop == Decimal("98")
    assert after_valid.positions[0].current_stop == Decimal("98.5")
    assert after_valid.last_execution is not None
    assert after_valid.last_execution[0].kind == "stop_update"
    assert after_valid.last_execution[0].price == Decimal("98.5")

    after_invalid = policy.observations[3]
    assert len(after_invalid.positions) == 1
    assert after_invalid.positions[0].initial_stop == Decimal("98")
    assert after_invalid.positions[0].current_stop == Decimal("98.5")
    assert after_invalid.last_execution is not None
    rejected = after_invalid.last_execution[0]
    assert rejected.kind == "rejected"
    assert rejected.lot_id == 1
    assert rejected.reason is not None
    assert "tick" in rejected.reason

    assert result.final_observation.positions[0].current_stop == Decimal("98.5")
