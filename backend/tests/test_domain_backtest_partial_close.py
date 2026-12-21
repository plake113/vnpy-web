"""v1 部分平仓的数量与批次存续测试（issue #16）。

只通过公开 ``run_backtest`` 入口验收：``close_fraction`` 省略或为 1 时清空全部
剩余数量；比例小于 1 时按执行前剩余数量向下取到最小交易单位，只减少目标批次的
剩余数量并保留其身份、入场价、止损与有利极值；多空都按紧邻下一根开盘加不利滑点
成交，``last_execution`` 报告实际成交数量；未被引用的批次保持不变。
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
        "min_trade_unit": 10,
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


def test_long_partial_close_floors_to_min_unit_and_keeps_lot_identity() -> None:
    bars = [
        standard_bar(0, close=Decimal("100")),
        make_bar(
            1,
            open=Decimal("100"),
            high=Decimal("115"),
            low=Decimal("99"),
            close=Decimal("104"),
        ),
        make_bar(
            2,
            open=Decimal("108"),
            high=Decimal("109"),
            low=Decimal("107"),
            close=Decimal("108"),
        ),
    ]
    spec = make_spec(slippage=Decimal("0.5"), fee_per_unit=Decimal("1"))
    policy = ScriptedPolicy(
        {
            0: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("90"))]),
            1: Action(closes=[Close(lot_id=1, close_fraction=Decimal("0.17"))]),
        }
    )

    result = run(bars, spec=spec, policy=policy)

    # 手算：入场 100 + 0.5 = 100.5，风险 10.5；预算 2000 / 10.5 = 190.47，
    # 向下取到最小交易单位 10 -> 190 单位；开仓费用 190。
    # 190 * 0.17 = 32.3，向下取到 10 -> 实际平仓 30，剩余 160。
    qty = 30
    exit_price = Decimal("107.5")
    close_fee = Decimal("30")
    allocated_open_fee = Decimal("190") * Decimal(qty) / Decimal("190")
    gross_pnl = (exit_price - Decimal("100.5")) * Decimal(qty)
    realized_pnl = gross_pnl - allocated_open_fee - close_fee
    expected_equity = Decimal("100000") + realized_pnl
    expected_available = (
        Decimal("100000")
        - Decimal("190") * Decimal("100.5")
        - Decimal("190")
        + exit_price * Decimal(qty)
        - close_fee
    )
    assert realized_pnl == Decimal("150")
    assert expected_equity == Decimal("100150")
    assert expected_available == Decimal("83910")

    partial_observation = policy.observations[1]
    assert partial_observation.positions[0].remaining_qty == 190
    final = result.final_observation
    assert len(final.positions) == 1
    lot = final.positions[0]
    assert lot.lot_id == 1
    assert lot.direction is Direction.LONG
    assert lot.entry_price == Decimal("100.5")
    assert lot.initial_stop == Decimal("90")
    assert lot.current_stop == Decimal("90")
    assert lot.favorable_extreme == Decimal("115")
    assert lot.remaining_qty == 160
    assert final.account.realized_equity == expected_equity
    assert final.account.available_funds == expected_available
    assert final.account.month_reserved_risk == Decimal("10.5") * Decimal("160")

    assert final.last_execution is not None
    record = final.last_execution[0]
    assert record.kind == "close"
    assert record.reason == "策略部分平仓"
    assert record.instrument_key == KEY
    assert record.lot_id == 1
    assert record.price == exit_price
    assert record.qty == qty
    assert record.fee == close_fee
    assert record.realized_pnl == realized_pnl
    assert result.executions[-1] == record


def test_subsequent_partial_and_full_close_use_new_remaining_and_clear_all() -> None:
    bars = [standard_bar(index) for index in range(5)]
    spec = make_spec(fee_per_unit=Decimal("1"))
    policy = ScriptedPolicy(
        {
            0: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("90"))]),
            1: Action(closes=[Close(lot_id=1, close_fraction=Decimal("0.5"))]),
            2: Action(closes=[Close(lot_id=1, close_fraction=Decimal("0.5"))]),
            3: Action(closes=[Close(lot_id=1)]),
        }
    )

    result = run(bars, spec=spec, policy=policy)

    # 开仓 200 单位，费用 200；三次平仓分别 100、50、50，均在下一根开盘 100 成交。
    assert [record.kind for record in result.executions] == [
        "open",
        "close",
        "close",
        "close",
    ]
    assert [record.qty for record in result.executions[1:]] == [100, 50, 50]
    assert all(record.kind == "close" for record in result.executions[1:])
    assert result.executions[3].reason == "策略全量平仓"
    # 结转的开仓费用依次为 100、50、剩余 50，共 200。
    assert [record.realized_pnl for record in result.executions[1:]] == [
        Decimal("-200"),
        Decimal("-100"),
        Decimal("-100"),
    ]
    final = result.final_observation
    assert final.positions == ()
    assert final.account.realized_equity == Decimal("99600")
    assert final.account.available_funds == Decimal("99600")
    assert final.account.month_reserved_risk == Decimal("0")
    assert final.last_execution is not None
    assert final.last_execution[0].qty == 50


def test_short_partial_close_releases_collateral_and_settles_pnl() -> None:
    bars = [
        standard_bar(0, close=Decimal("100")),
        make_bar(
            1,
            open=Decimal("100"),
            high=Decimal("101"),
            low=Decimal("98"),
            close=Decimal("100"),
        ),
        make_bar(
            2,
            open=Decimal("97"),
            high=Decimal("98"),
            low=Decimal("96"),
            close=Decimal("97"),
        ),
    ]
    spec = make_spec(slippage=Decimal("0.5"), fee_per_unit=Decimal("2"))
    policy = ScriptedPolicy(
        {
            0: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("110"))]),
            1: Action(closes=[Close(lot_id=1, close_fraction=Decimal("0.33"))]),
        }
    )

    result = run(bars, spec=spec, policy=policy)

    # 手算：入场 100 - 0.5 = 99.5，风险 10.5；预算 2000 / 10.5 = 190.47，
    # 向下取到 10 -> 190 单位；开仓费用 380，冻结名义 18905。
    # 190 * 0.33 = 62.7，向下取到 10 -> 实际平仓 60，剩余 130。
    qty = 60
    entry_price = Decimal("99.5")
    exit_price = Decimal("97.5")
    close_fee = Decimal("120")
    allocated_open_fee = Decimal("380") * Decimal(qty) / Decimal("190")
    gross_pnl = (entry_price - exit_price) * Decimal(qty)
    realized_pnl = gross_pnl - allocated_open_fee - close_fee
    expected_available = (
        Decimal("100000")
        - Decimal("190") * entry_price
        - Decimal("380")
        + entry_price * Decimal(qty)
        + gross_pnl
        - close_fee
    )
    assert gross_pnl == Decimal("120")
    assert realized_pnl == Decimal("-120")
    assert expected_available == Decimal("86685")

    final = result.final_observation
    assert len(final.positions) == 1
    lot = final.positions[0]
    assert lot.lot_id == 1
    assert lot.direction is Direction.SHORT
    assert lot.entry_price == entry_price
    assert lot.initial_stop == Decimal("110")
    assert lot.current_stop == Decimal("110")
    assert lot.remaining_qty == 130
    assert final.account.available_funds == expected_available
    assert final.account.realized_equity == Decimal("99880")
    # 剩余批次按剩余数量继续占用月风险额度。
    assert final.account.month_reserved_risk == Decimal("10.5") * Decimal("130")

    assert final.last_execution is not None
    record = final.last_execution[0]
    assert record.kind == "close"
    assert record.reason == "策略部分平仓"
    assert record.lot_id == 1
    assert record.price == exit_price
    assert record.qty == qty
    assert record.fee == close_fee
    assert record.realized_pnl == realized_pnl


def test_partial_close_only_affects_target_lot() -> None:
    bars = [
        standard_bar(0),
        make_bar(1, open=Decimal("102"), high=Decimal("103"), low=Decimal("101"),
                 close=Decimal("102")),
        standard_bar(2, open=Decimal("104"), high=Decimal("105"), low=Decimal("103"),
                     close=Decimal("104")),
        standard_bar(3),
    ]
    spec = make_spec()
    policy = ScriptedPolicy(
        {
            0: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("90"))]),
            1: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("90"))]),
            2: Action(closes=[Close(lot_id=1, close_fraction=Decimal("0.5"))]),
        }
    )

    result = run(bars, spec=spec, policy=policy)

    final = result.final_observation
    assert [lot.lot_id for lot in final.positions] == [1, 2]
    first, second = final.positions
    assert first.remaining_qty == 80
    assert first.entry_price == Decimal("102")
    assert first.initial_stop == Decimal("90")
    assert first.current_stop == Decimal("90")
    # 开仓时 bar1 高 103、低 101；bar2 高 105、低 103 使有利极值更新为 105。
    assert first.favorable_extreme == Decimal("105")
    # 未被引用的第二批保持原入场价、数量、止损与有利极值。
    assert second.remaining_qty == 140
    assert second.entry_price == Decimal("104")
    assert second.initial_stop == Decimal("90")
    assert second.current_stop == Decimal("90")
    assert second.favorable_extreme == Decimal("105")
    assert final.last_execution is not None
    assert final.last_execution[0].lot_id == 1
    assert final.last_execution[0].qty == 80


def test_untradable_next_bar_expires_partial_close_and_keeps_remaining() -> None:
    bars = [
        standard_bar(0),
        standard_bar(1),
        standard_bar(2),
        standard_bar(3),
    ]
    spec = make_spec()
    policy = ScriptedPolicy(
        {
            0: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("90"))]),
            1: Action(closes=[Close(lot_id=1, close_fraction=Decimal("0.25"))]),
        }
    )

    result = run(
        bars,
        spec=spec,
        policy=policy,
        tradability=ScriptedTradability(by_time={bars[2].ts: (True, False)}),
    )

    expired_observation = policy.observations[2]
    assert expired_observation.last_execution is not None
    expired = expired_observation.last_execution[0]
    assert expired.kind == "expired"
    assert expired.lot_id == 1
    assert expired.qty is None
    assert expired_observation.positions[0].remaining_qty == 200

    final = result.final_observation
    assert len(final.positions) == 1
    assert final.positions[0].remaining_qty == 200
    assert final.account.realized_equity == Decimal("100000")
    assert final.account.available_funds == Decimal("80000")
    assert final.last_execution is None
