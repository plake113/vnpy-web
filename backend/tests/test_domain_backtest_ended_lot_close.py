"""v1 已结束批次的排队平仓报告测试（issue #19）。

只通过公开 ``run_backtest`` 入口验收：开盘跳空保护性止损先于上一 Action 的
``closes`` 结算；已被保护性止损平掉的批次在后续排队平仓时报告为 ``ended``
（批次已结束），不重复成交、不重复收费或计盈亏；同一 Action 的其他平仓与
开仓继续处理，且止损先结算的现金、权益与风险占用变化对同根后续开仓可见。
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


def open_long_action(stop_price: Decimal = Decimal("98")) -> Action:
    return Action(opens=[Open(instrument_key=KEY, stop_price=stop_price)])


def open_short_action(stop_price: Decimal = Decimal("104")) -> Action:
    return Action(opens=[Open(instrument_key=KEY, stop_price=stop_price)])


@pytest.mark.parametrize(
    "close_fraction",
    [Decimal("1"), Decimal("0.5")],
)
def test_long_gap_stop_reports_queued_close_as_ended_without_duplicate_accounting(
    close_fraction: Decimal,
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
            open=Decimal("95"),
            high=Decimal("96"),
            low=Decimal("94"),
            close=Decimal("95"),
        ),
    ]
    spec = make_spec(slippage=Decimal("0.5"), fee_per_unit=Decimal("2"))
    policy = ScriptedPolicy(
        {
            0: open_long_action(Decimal("98")),
            1: Action(
                closes=[Close(lot_id=1, close_fraction=close_fraction)]
            ),
        }
    )

    result = run(bars, spec=spec, policy=policy)

    # 入场 101.5，止损 98，风险 3.5 -> 571 单位；开仓费用 1142。
    qty = 571
    entry_price = Decimal("101.5")
    open_fee = Decimal(qty) * Decimal("2")
    available_after_open = Decimal("100000") - Decimal(qty) * entry_price - open_fee
    # bar2 开盘 95 跳空穿过止损 98：按开盘 95 触发再减滑点 0.5。
    exit_price = Decimal("95") - Decimal("0.5")
    close_fee = Decimal(qty) * Decimal("2")
    gross_pnl = (exit_price - entry_price) * Decimal(qty)
    realized_pnl = gross_pnl - open_fee - close_fee
    expected_equity = Decimal("100000") + realized_pnl
    expected_available = (
        available_after_open + exit_price * Decimal(qty) - close_fee
    )
    assert realized_pnl == Decimal("-6281")
    assert expected_equity == expected_available == Decimal("93719")

    final = result.final_observation
    assert final.positions == ()
    assert final.account.realized_equity == expected_equity
    assert final.account.available_funds == expected_available
    assert final.account.month_reserved_risk == Decimal("0")

    assert final.last_execution is not None
    assert [record.kind for record in final.last_execution] == ["stop_loss", "ended"]
    stop_record, ended_record = final.last_execution
    assert stop_record.kind == "stop_loss"
    assert stop_record.reason is not None
    assert "开盘跳空" in stop_record.reason
    assert stop_record.lot_id == 1
    assert stop_record.price == exit_price
    assert stop_record.qty == qty
    assert stop_record.fee == close_fee
    assert stop_record.realized_pnl == realized_pnl

    assert ended_record.kind == "ended"
    assert ended_record.reason is not None
    assert "已结束" in ended_record.reason
    assert ended_record.instrument_key == KEY
    assert ended_record.lot_id == 1
    assert ended_record.price is None
    assert ended_record.qty is None
    assert ended_record.fee is None
    assert ended_record.realized_pnl is None

    # 只有开仓与一笔止损两次成交，排队平仓没有再次收费或记盈亏。
    assert [record.kind for record in result.executions] == [
        "open",
        "stop_loss",
        "ended",
    ]


def test_short_gap_stop_reports_queued_close_as_ended() -> None:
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
            open=Decimal("110"),
            high=Decimal("111"),
            low=Decimal("109"),
            close=Decimal("110"),
        ),
    ]
    spec = make_spec(slippage=Decimal("0.5"), fee_per_unit=Decimal("2"))
    policy = ScriptedPolicy(
        {
            0: open_short_action(Decimal("104")),
            1: Action(closes=[Close(lot_id=1)]),
        }
    )

    result = run(bars, spec=spec, policy=policy)

    # 入场 99 - 0.5 = 98.5，止损 104，风险 5.5 -> 363 单位；开仓费用 726。
    qty = 363
    entry_price = Decimal("98.5")
    open_fee = Decimal(qty) * Decimal("2")
    available_after_open = Decimal("100000") - Decimal(qty) * entry_price - open_fee
    # bar2 开盘 110 跳空穿过止损 104：按开盘 110 触发再加滑点 0.5。
    exit_price = Decimal("110") + Decimal("0.5")
    close_fee = Decimal(qty) * Decimal("2")
    gross_pnl = (entry_price - exit_price) * Decimal(qty)
    realized_pnl = gross_pnl - open_fee - close_fee
    expected_equity = Decimal("100000") + realized_pnl
    expected_available = (
        available_after_open + entry_price * Decimal(qty) + gross_pnl - close_fee
    )
    assert realized_pnl == Decimal("-5808")
    assert expected_equity == expected_available == Decimal("94192")

    final = result.final_observation
    assert final.positions == ()
    assert final.account.realized_equity == expected_equity
    assert final.account.available_funds == expected_available
    assert final.account.month_reserved_risk == Decimal("0")
    assert final.last_execution is not None
    assert [record.kind for record in final.last_execution] == ["stop_loss", "ended"]
    stop_record, ended_record = final.last_execution
    assert stop_record.lot_id == 1
    assert stop_record.price == exit_price
    assert stop_record.qty == qty
    assert stop_record.realized_pnl == realized_pnl
    assert stop_record.reason is not None
    assert "开盘跳空" in stop_record.reason
    assert ended_record.kind == "ended"
    assert ended_record.lot_id == 1
    assert ended_record.instrument_key == KEY
    assert ended_record.reason is not None
    assert "已结束" in ended_record.reason
    assert [record.kind for record in result.executions] == [
        "open",
        "stop_loss",
        "ended",
    ]


def test_gap_stop_settlement_is_visible_to_same_bar_open_and_ended_close_changes_nothing() -> (
    None
):
    bars = [
        standard_bar(0, close=Decimal("100")),
        standard_bar(1, close=Decimal("100")),
        make_bar(
            2,
            open=Decimal("85"),
            high=Decimal("86"),
            low=Decimal("84"),
            close=Decimal("85"),
        ),
    ]
    policy = ScriptedPolicy(
        {
            0: open_long_action(Decimal("90")),
            1: Action(
                closes=[Close(lot_id=1)],
                opens=[Open(instrument_key=KEY, stop_price=Decimal("80"))],
            ),
        }
    )

    result = run(bars, policy=policy)

    # 批次 1：入场 100，止损 90，风险 10 -> 200 单位；占用可用资金 20000。
    # bar2 开盘 85 跳空止损：亏损 (85 - 100) * 200 = -3000，权益降到 97000，
    # 可用资金 80000 + 85 * 200 = 97000，风险占用清零。
    # 随后排队的平仓报告已结束，不改账；再开多止损 80，入场 85，风险 5：
    # 预算 97000 * 2% = 1940 -> 1940 / 5 = 388 单位（若用旧权益 100000 会是 400）。
    final = result.final_observation
    assert len(final.positions) == 1
    lot2 = final.positions[0]
    assert lot2.lot_id == 2
    assert lot2.direction is Direction.LONG
    assert lot2.entry_price == Decimal("85")
    assert lot2.initial_stop == Decimal("80")
    assert lot2.remaining_qty == 388
    assert final.account.realized_equity == Decimal("97000")
    assert final.account.available_funds == Decimal("64020")
    assert final.account.month_reserved_risk == Decimal("1940")

    assert final.last_execution is not None
    assert [record.kind for record in final.last_execution] == [
        "stop_loss",
        "ended",
        "open",
    ]
    stop_record, ended_record, open_record = final.last_execution
    assert stop_record.lot_id == 1
    assert stop_record.price == Decimal("85")
    assert stop_record.realized_pnl == Decimal("-3000")
    assert ended_record.kind == "ended"
    assert ended_record.lot_id == 1
    assert ended_record.reason is not None
    assert "已结束" in ended_record.reason
    assert open_record.kind == "open"
    assert open_record.lot_id == 2
    assert open_record.price == Decimal("85")
    assert open_record.qty == 388

    assert [record.kind for record in result.executions] == [
        "open",
        "stop_loss",
        "ended",
        "open",
    ]
    assert [record.lot_id for record in result.executions] == [1, 1, 1, 2]


def test_ended_queued_close_does_not_block_other_close_or_open_intents() -> None:
    # 两个批次：批次 1 在 bar2 开盘跳空止损，批次 2 止损更低、继续存活。
    # 同一 Action 依次要求平掉 1 和 2 并开新仓：1 报告已结束，2 正常平仓，
    # 新开仓按两笔结算后的资金与权益定量。
    bars = [
        standard_bar(0, close=Decimal("100")),
        standard_bar(1, close=Decimal("100")),
        make_bar(
            2,
            open=Decimal("85"),
            high=Decimal("86"),
            low=Decimal("84"),
            close=Decimal("85"),
        ),
    ]
    spec = make_spec(fee_per_unit=Decimal("1"))
    policy = ScriptedPolicy(
        {
            0: Action(
                opens=[
                    Open(instrument_key=KEY, stop_price=Decimal("90")),
                    Open(instrument_key=KEY, stop_price=Decimal("80")),
                ]
            ),
            1: Action(
                closes=[Close(lot_id=1), Close(lot_id=2)],
                opens=[Open(instrument_key=KEY, stop_price=Decimal("80"))],
            ),
        }
    )

    result = run(bars, spec=spec, policy=policy)

    # 批次 1：入场 100，止损 90，风险 10 -> 200 单位，费用 200。
    # 批次 2：入场 100，止损 80，风险 20 -> 预算 2000/20 = 100 单位，费用 100。
    # 开仓后可用 100000 - (20000 + 200) - (10000 + 100) = 69700。
    # bar2 开盘 85：批次 1 跳空止损，净盈亏 (85 - 100) * 200 - 200 - 200 = -3400，
    # 收回 85 * 200 - 200 = 16800，可用 86500，权益 96600。
    # 批次 2 排队平仓按开盘 85 成交，净盈亏 (85 - 100) * 100 - 100 - 100 = -1700，
    # 收回 85 * 100 - 100 = 8400，可用与权益同为 94900。
    assert [record.kind for record in result.executions] == [
        "open",
        "open",
        "stop_loss",
        "ended",
        "close",
        "open",
    ]
    assert [record.lot_id for record in result.executions] == [1, 2, 1, 1, 2, 3]

    stop_record = result.executions[2]
    ended_record = result.executions[3]
    close_record = result.executions[4]
    assert stop_record.kind == "stop_loss"
    assert stop_record.price == Decimal("85")
    assert stop_record.realized_pnl == Decimal("-3400")
    assert ended_record.kind == "ended"
    assert ended_record.lot_id == 1
    assert ended_record.reason is not None
    assert "已结束" in ended_record.reason
    assert close_record.kind == "close"
    assert close_record.lot_id == 2
    assert close_record.price == Decimal("85")
    assert close_record.realized_pnl == Decimal("-1700")

    # 新开批次 3：止损 80，入场 85，风险 5；权益 94900 -> 2% = 1898，
    # 但当日已实现亏损 3400 + 1700 = 5100，月限额 6000 的剩余额度只有 900，
    # 900 / 5 = 180 单位小于预算数量 379，按额度向下缩仓为 180 单位。
    final = result.final_observation
    assert len(final.positions) == 1
    lot3 = final.positions[0]
    assert lot3.lot_id == 3
    assert lot3.remaining_qty == 180
    assert final.account.realized_equity == Decimal("94900")
    assert final.account.available_funds == (
        Decimal("94900") - Decimal("180") * Decimal("85") - Decimal("180")
    )
    assert final.account.month_reserved_risk == Decimal("5") * Decimal("180")
    assert final.account.monthly_limit == Decimal("6000")
    assert final.account.month_realized_loss == Decimal("5100")

    final_records = final.last_execution
    assert final_records is not None
    assert [record.kind for record in final_records] == [
        "stop_loss",
        "ended",
        "close",
        "open",
    ]
