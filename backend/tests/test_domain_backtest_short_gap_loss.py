"""v1 空头跳空尾部亏损边界测试（issue #10）。

只通过公开 ``run_backtest`` 入口验收：空头跳空买回亏损超过已冻结抵押时，按实际买回价、
滑点与费用如实结算，可用资金和已实现权益可以为负且不被截零、回滚或抹平；环境不做逐日
盯市、追加保证金或强制平仓；负权益或负可用资金之后的新开仓被非正单笔预算或不足可用
资金挡住并报告原因；其他在场批次保持原入场、数量与止损；同级场景可重复产生相同结果。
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

TZ = timezone(timedelta(hours=8))
BASE_TS = datetime(2026, 1, 5, 9, 0, tzinfo=TZ)
KEY = "rb2410.XSGE"


def make_spec(**overrides: Any) -> InstrumentSpec:
    values: dict[str, Any] = {
        "instrument_key": KEY,
        "price_tick": Decimal("0.01"),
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
    capital: Decimal = Decimal("1000"),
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


def open_short_action(stop_price: Decimal = Decimal("100.01")) -> Action:
    return Action(opens=[Open(instrument_key=KEY, stop_price=stop_price)])


def close_action(lot_id: int = 1) -> Action:
    return Action(closes=[Close(lot_id=lot_id)])


def two_lot_action() -> Action:
    """同一 Action 开空一笔与开多一笔：空头止损 200，多头止损 99.99。"""
    return Action(
        opens=[
            Open(instrument_key=KEY, stop_price=Decimal("200")),
            Open(instrument_key=KEY, stop_price=Decimal("99.99")),
        ]
    )


def test_short_gap_loss_beyond_collateral_keeps_negative_cash_and_equity() -> None:
    bars = [
        standard_bar(0, close=Decimal("100")),
        make_bar(
            1,
            open=Decimal("100"),
            high=Decimal("100"),
            low=Decimal("99"),
            close=Decimal("100"),
        ),
        make_bar(
            2,
            open=Decimal("300"),
            high=Decimal("301"),
            low=Decimal("299"),
            close=Decimal("300"),
        ),
    ]
    spec = make_spec(slippage=Decimal("1"), fee_per_unit=Decimal("2"))
    policy = ScriptedPolicy({0: open_short_action(Decimal("100.01"))})

    result = run(bars, spec=spec, capital=Decimal("1000"), policy=policy)

    # 手算：入场 100 - 1 = 99，止损 100.01，风险 1.01；
    # 预算 1000×2% = 20 → 19 单位，资金 1000/(99+2) = 9 单位，取 9 单位。
    qty = 9
    entry_price = Decimal("99")
    open_fee = Decimal(qty) * Decimal("2")
    frozen_collateral = entry_price * Decimal(qty)
    available_after_open = Decimal("1000") - frozen_collateral - open_fee
    assert available_after_open == Decimal("91")

    # 跳空买回 300 + 滑点 1 = 301；亏损 202×9 = 1818 超过冻结抵押 891。
    exit_price = Decimal("301")
    close_fee = Decimal(qty) * Decimal("2")
    gross_pnl = (entry_price - exit_price) * Decimal(qty)
    assert gross_pnl == Decimal("-1818")
    assert -gross_pnl > frozen_collateral
    realized_pnl = gross_pnl - open_fee - close_fee
    assert realized_pnl == Decimal("-1854")
    expected_available = available_after_open + frozen_collateral + gross_pnl - close_fee

    final = result.final_observation
    assert final.positions == ()
    assert final.account.realized_equity == Decimal("-854")
    assert final.account.available_funds == expected_available == Decimal("-854")
    assert final.account.month_reserved_risk == Decimal("0")

    assert final.last_execution is not None
    record = final.last_execution[0]
    assert record.kind == "stop_loss"
    assert record.reason == "开盘跳空触发保护性止损"
    assert record.lot_id == 1
    assert record.price == exit_price
    assert record.qty == qty
    assert record.fee == close_fee
    assert record.realized_pnl == realized_pnl

    assert [item.kind for item in result.executions] == ["open", "stop_loss"]
    open_record, stop_record = result.executions
    assert open_record.lot_id == 1
    assert open_record.price == entry_price
    assert open_record.qty == qty
    assert open_record.fee == open_fee
    assert stop_record == record


def test_underwater_short_is_not_marked_to_market_or_force_closed() -> None:
    bars = [
        standard_bar(0, close=Decimal("100")),
        make_bar(
            1,
            open=Decimal("100"),
            high=Decimal("100"),
            low=Decimal("99"),
            close=Decimal("100"),
        ),
        make_bar(
            2,
            open=Decimal("100"),
            high=Decimal("100"),
            low=Decimal("99"),
            close=Decimal("100"),
        ),
    ]
    spec = make_spec(slippage=Decimal("1"), fee_per_unit=Decimal("2"))
    policy = ScriptedPolicy({0: open_short_action(Decimal("100.01"))})

    result = run(bars, spec=spec, capital=Decimal("1000"), policy=policy)

    # 价格走高产生浮亏但未触及保护性止损期间与最后一根收盘都没有逐日盯市、
    # 追加保证金或强制平仓。
    for observation in (*policy.observations[1:], result.final_observation):
        assert observation.account.realized_equity == Decimal("1000")
        assert observation.account.available_funds == Decimal("91")
        assert observation.account.month_reserved_risk == Decimal("9.09")
        assert len(observation.positions) == 1

    lot = result.final_observation.positions[0]
    assert lot.lot_id == 1
    assert lot.direction is Direction.SHORT
    assert lot.entry_price == Decimal("99")
    assert lot.remaining_qty == 9
    assert lot.initial_stop == Decimal("100.01")
    assert lot.current_stop == Decimal("100.01")
    assert result.final_observation.account.realized_equity == Decimal("1000")
    assert result.final_observation.account.available_funds == Decimal("91")
    assert [item.kind for item in result.executions] == ["open"]


def test_negative_equity_blocks_new_open_with_non_positive_budget_reason() -> None:
    bars = [
        standard_bar(0, close=Decimal("100")),
        make_bar(
            1,
            open=Decimal("100"),
            high=Decimal("100"),
            low=Decimal("99"),
            close=Decimal("100"),
        ),
        make_bar(
            2,
            open=Decimal("300"),
            high=Decimal("301"),
            low=Decimal("299"),
            close=Decimal("300"),
        ),
        make_bar(
            3,
            open=Decimal("300"),
            high=Decimal("301"),
            low=Decimal("299"),
            close=Decimal("300"),
        ),
    ]
    spec = make_spec(slippage=Decimal("1"), fee_per_unit=Decimal("2"))
    policy = ScriptedPolicy(
        {
            0: open_short_action(Decimal("100.01")),
            2: open_short_action(Decimal("300.01")),
        }
    )

    result = run(bars, spec=spec, capital=Decimal("1000"), policy=policy)

    final = result.final_observation
    assert final.positions == ()
    assert final.account.realized_equity == Decimal("-854")
    assert final.account.available_funds == Decimal("-854")
    assert final.last_execution is not None
    skipped = final.last_execution[0]
    assert skipped.kind == "skipped"
    assert skipped.reason == "单笔预算不为正"
    assert skipped.instrument_key == KEY
    assert skipped.lot_id is None
    assert skipped.qty is None
    assert [item.kind for item in result.executions] == ["open", "stop_loss", "skipped"]


def test_negative_equity_keeps_other_lot_untouched_and_blocks_new_open() -> None:
    bars = [
        standard_bar(0, close=Decimal("100")),
        make_bar(
            1,
            open=Decimal("100"),
            high=Decimal("101"),
            low=Decimal("100"),
            close=Decimal("100"),
        ),
        make_bar(
            2,
            open=Decimal("6000"),
            high=Decimal("6001"),
            low=Decimal("5999"),
            close=Decimal("6000"),
        ),
        make_bar(
            3,
            open=Decimal("6000"),
            high=Decimal("6001"),
            low=Decimal("5999"),
            close=Decimal("6000"),
        ),
    ]
    policy = ScriptedPolicy(
        {
            # 开空 2 单位（止损 200）与开多 98 单位（止损 99.99），耗尽 10000 可用资金。
            0: two_lot_action(),
            2: open_short_action(Decimal("6000.01")),
        }
    )

    result = run(bars, capital=Decimal("10000"), policy=policy)

    assert result.executions[0].lot_id == 1
    assert result.executions[0].qty == 2
    assert result.executions[0].price == Decimal("100")
    assert result.executions[1].lot_id == 2
    assert result.executions[1].qty == 98
    assert result.executions[1].price == Decimal("100")

    # 空头 2 单位在 6000 被买回：亏损 11800，超过初始本金，权益与可用资金同为负。
    assert result.executions[2].kind == "stop_loss"
    assert result.executions[2].realized_pnl == Decimal("-11800")

    final = result.final_observation
    assert final.account.realized_equity == Decimal("-1800")
    # 多头批次仍冻结 98×100 = 9800 名义金额，因此可用资金 = 权益 - 9800。
    assert final.account.available_funds == Decimal("-11600")
    assert len(final.positions) == 1
    survivor = final.positions[0]
    assert survivor.lot_id == 2
    assert survivor.direction is Direction.LONG
    assert survivor.entry_price == Decimal("100")
    assert survivor.remaining_qty == 98
    assert survivor.initial_stop == Decimal("99.99")
    assert survivor.current_stop == Decimal("99.99")
    assert final.account.month_reserved_risk == Decimal("0.98")

    assert final.last_execution is not None
    skipped = final.last_execution[0]
    assert skipped.kind == "skipped"
    assert skipped.reason == "单笔预算不为正"
    assert skipped.instrument_key == KEY
    assert [item.kind for item in result.executions] == [
        "open",
        "open",
        "stop_loss",
        "skipped",
    ]


def test_negative_available_funds_blocks_new_open_without_negative_budget() -> None:
    bars = [
        standard_bar(0, close=Decimal("100")),
        make_bar(
            1,
            open=Decimal("100"),
            high=Decimal("101"),
            low=Decimal("100"),
            close=Decimal("100"),
        ),
        make_bar(
            2,
            open=Decimal("200.01"),
            high=Decimal("201"),
            low=Decimal("199"),
            close=Decimal("200.01"),
        ),
        make_bar(
            3,
            open=Decimal("200"),
            high=Decimal("201"),
            low=Decimal("199"),
            close=Decimal("200"),
        ),
    ]
    policy = ScriptedPolicy(
        {
            0: two_lot_action(),
            2: open_short_action(Decimal("200.02")),
        }
    )

    result = run(bars, capital=Decimal("10000"), policy=policy)

    # 空头 2 单位在 200.01 被买回：亏损 200.02，权益 9799.98 仍为正，
    # 但多头冻结 9800 使可用资金为 -0.02；月限额 6000 扣除已实现亏损后仍有额度，
    # 新开仓因可用资金不足一个最小交易单位被跳过。
    final = result.final_observation
    assert final.account.realized_equity == Decimal("9799.98")
    assert final.account.available_funds == Decimal("-0.02")
    assert final.account.month_realized_loss == Decimal("200.02")
    assert final.account.monthly_limit == Decimal("600")
    assert [lot.lot_id for lot in final.positions] == [2]
    assert final.last_execution is not None
    skipped = final.last_execution[0]
    assert skipped.kind == "skipped"
    assert skipped.reason == "可用资金不足一个最小交易单位"
    assert skipped.instrument_key == KEY
    assert [item.kind for item in result.executions] == [
        "open",
        "open",
        "stop_loss",
        "skipped",
    ]


def test_repeated_short_gap_loss_runs_are_identical() -> None:
    bars = [
        standard_bar(0, close=Decimal("100")),
        make_bar(
            1,
            open=Decimal("100"),
            high=Decimal("101"),
            low=Decimal("100"),
            close=Decimal("100"),
        ),
        make_bar(
            2,
            open=Decimal("6000"),
            high=Decimal("6001"),
            low=Decimal("5999"),
            close=Decimal("6000"),
        ),
        make_bar(
            3,
            open=Decimal("6000"),
            high=Decimal("6001"),
            low=Decimal("5999"),
            close=Decimal("6000"),
        ),
    ]
    actions = {
        0: two_lot_action(),
        1: close_action(1),
        2: open_short_action(Decimal("6000.01")),
    }

    first_policy = ScriptedPolicy(dict(actions))
    second_policy = ScriptedPolicy(dict(actions))
    first = run(bars, capital=Decimal("10000"), policy=first_policy)
    second = run(bars, capital=Decimal("10000"), policy=second_policy)

    assert first.final_observation == second.final_observation
    assert first.executions == second.executions
    assert first_policy.observations == second_policy.observations
