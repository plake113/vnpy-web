"""V2 环境侧可交易性规则测试（issue #14、#36）。

只通过公开 ``run_backtest`` 入口验收：多空开平仓各按方向所需的 ``Tradability`` 判定成交
或过期，不把不可交易 bar 的 OHLC 当作可成交价格；保护性止损在不可交易 bar 上不触发、
继续等待，在之后第一个真正可交易的 bar 上按自身的开盘与高低价重新判断；上一收盘发出的
市价意图只在紧邻下一根有效，遇到不可交易 bar 即过期并报告，不占用更晚 bar。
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
KEY_A = "rb2410.XSGE"
KEY_B = "ag2412.XSHG"


def make_spec(instrument_key: str = KEY, **overrides: Any) -> InstrumentSpec:
    values: dict[str, Any] = {
        "instrument_key": instrument_key,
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
    bars: list[Bar] | dict[str, list[Bar]],
    *,
    spec: InstrumentSpec | dict[str, InstrumentSpec] | None = None,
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


def open_short_action(stop_price: Decimal = Decimal("102")) -> Action:
    return Action(opens=[Open(instrument_key=KEY, stop_price=stop_price)])


def close_action(lot_id: int = 1) -> Action:
    return Action(closes=[Close(lot_id=lot_id)])


def test_long_open_expires_on_unbuyable_bar_without_consuming_price() -> None:
    bars = [
        standard_bar(0),
        standard_bar(1),
        standard_bar(2),
    ]
    policy = ScriptedPolicy({0: open_long_action()})

    result = run(
        bars,
        policy=policy,
        tradability=ScriptedTradability(by_time={bars[1].ts: (False, True)}),
    )

    bar1_observation = policy.observations[1]
    assert bar1_observation.positions == ()
    assert bar1_observation.last_execution is not None
    assert len(bar1_observation.last_execution) == 1
    expired = bar1_observation.last_execution[0]
    assert expired.kind == "expired"
    assert expired.instrument_key == KEY
    assert expired.reason is not None
    assert "不可买入" in expired.reason
    assert expired.price is None
    assert expired.qty is None
    assert expired.fee is None
    assert bar1_observation.account.realized_equity == Decimal("100000")
    assert bar1_observation.account.available_funds == Decimal("100000")
    assert bar1_observation.account.month_reserved_risk == Decimal("0")

    # 下一根可买也不补成交：市价意图只在紧邻下一根有效。
    assert result.final_observation.positions == ()
    assert result.final_observation.last_execution is None
    assert result.executions == (expired,)


def test_long_open_fills_when_buyable_and_same_bar_stop_waits_for_sellable() -> None:
    bars = [
        standard_bar(0),
        make_bar(
            1,
            open=Decimal("100"),
            high=Decimal("101"),
            low=Decimal("97"),
            close=Decimal("100"),
        ),
        make_bar(
            2,
            open=Decimal("101"),
            high=Decimal("102"),
            low=Decimal("99"),
            close=Decimal("101"),
            amount=Decimal("100000"),
        ),
        make_bar(
            3,
            open=Decimal("99"),
            high=Decimal("100"),
            low=Decimal("97"),
            close=Decimal("98"),
            amount=Decimal("100000"),
        ),
    ]
    policy = ScriptedPolicy({0: open_long_action(Decimal("98"))})

    result = run(
        bars,
        policy=policy,
        tradability=ScriptedTradability(by_time={bars[1].ts: (True, False)}),
    )

    # bar1 可买不可卖：开盘 100 建仓 1000 单位；当根最低 97 穿过止损，但不可卖不成交。
    bar1_observation = policy.observations[1]
    assert [lot.lot_id for lot in bar1_observation.positions] == [1]
    lot = bar1_observation.positions[0]
    assert lot.direction is Direction.LONG
    assert lot.entry_price == Decimal("100")
    assert lot.remaining_qty == 1000
    assert lot.current_stop == Decimal("98")
    assert bar1_observation.last_execution is not None
    assert [record.kind for record in bar1_observation.last_execution] == ["open"]
    assert bar1_observation.account.available_funds == Decimal("0")
    assert bar1_observation.account.month_reserved_risk == Decimal("2000")

    # bar2 第一个可卖 bar 自身最低 99 未触及止损，批次保持（不沿用 bar1 的低点）。
    bar2_observation = policy.observations[2]
    assert [lot.lot_id for lot in bar2_observation.positions] == [1]
    assert bar2_observation.last_execution is None
    assert bar2_observation.positions[0].current_stop == Decimal("98")

    # bar3 可卖且最低 97 触及止损，按止损 98 成交。
    final = result.final_observation
    assert final.positions == ()
    assert final.account.realized_equity == Decimal("98000")
    assert final.account.available_funds == Decimal("98000")
    assert final.account.month_reserved_risk == Decimal("0")
    assert final.last_execution is not None
    stop_record = final.last_execution[0]
    assert stop_record.kind == "stop_loss"
    assert stop_record.price == Decimal("98")
    assert stop_record.qty == 1000
    assert stop_record.realized_pnl == Decimal("-2000")
    assert [item.kind for item in result.executions] == ["open", "stop_loss"]


def test_short_open_expires_on_unsellable_bar_without_consuming_price() -> None:
    bars = [
        standard_bar(0),
        standard_bar(1),
        standard_bar(2),
    ]
    policy = ScriptedPolicy({0: open_short_action()})

    result = run(
        bars,
        policy=policy,
        tradability=ScriptedTradability(by_time={bars[1].ts: (True, False)}),
    )

    bar1_observation = policy.observations[1]
    assert bar1_observation.positions == ()
    assert bar1_observation.last_execution is not None
    expired = bar1_observation.last_execution[0]
    assert expired.kind == "expired"
    assert expired.instrument_key == KEY
    assert expired.reason is not None
    assert "不可卖出" in expired.reason
    assert expired.price is None
    assert bar1_observation.account.available_funds == Decimal("100000")
    assert bar1_observation.account.month_reserved_risk == Decimal("0")

    assert result.final_observation.positions == ()
    assert result.final_observation.last_execution is None
    assert result.executions == (expired,)


def test_short_open_fills_when_sellable_and_same_bar_stop_waits_for_buyable() -> None:
    bars = [
        standard_bar(0),
        make_bar(
            1,
            open=Decimal("100"),
            high=Decimal("103"),
            low=Decimal("99"),
            close=Decimal("100"),
        ),
        make_bar(
            2,
            open=Decimal("99"),
            high=Decimal("101"),
            low=Decimal("98"),
            close=Decimal("100"),
            amount=Decimal("100000"),
        ),
        make_bar(
            3,
            open=Decimal("100"),
            high=Decimal("103"),
            low=Decimal("99"),
            close=Decimal("100"),
            amount=Decimal("100000"),
        ),
    ]
    policy = ScriptedPolicy({0: open_short_action(Decimal("102"))})

    result = run(
        bars,
        policy=policy,
        tradability=ScriptedTradability(by_time={bars[1].ts: (False, True)}),
    )

    # bar1 可卖不可买：开盘 100 建空 1000 单位；当根最高 103 穿过止损，但不可买不成交。
    bar1_observation = policy.observations[1]
    assert [lot.lot_id for lot in bar1_observation.positions] == [1]
    lot = bar1_observation.positions[0]
    assert lot.direction is Direction.SHORT
    assert lot.entry_price == Decimal("100")
    assert lot.remaining_qty == 1000
    assert lot.current_stop == Decimal("102")
    assert bar1_observation.last_execution is not None
    assert [record.kind for record in bar1_observation.last_execution] == ["open"]
    assert bar1_observation.account.available_funds == Decimal("0")
    assert bar1_observation.account.month_reserved_risk == Decimal("2000")

    # bar2 第一个可买 bar 自身最高 101 未触及止损，批次保持（不沿用 bar1 的高点）。
    bar2_observation = policy.observations[2]
    assert [lot.lot_id for lot in bar2_observation.positions] == [1]
    assert bar2_observation.last_execution is None
    assert bar2_observation.positions[0].current_stop == Decimal("102")

    # bar3 可买且最高 103 触及止损，按止损 102 成交。
    final = result.final_observation
    assert final.positions == ()
    assert final.account.realized_equity == Decimal("98000")
    assert final.account.available_funds == Decimal("98000")
    assert final.account.month_reserved_risk == Decimal("0")
    assert final.last_execution is not None
    stop_record = final.last_execution[0]
    assert stop_record.kind == "stop_loss"
    assert stop_record.price == Decimal("102")
    assert stop_record.qty == 1000
    assert stop_record.realized_pnl == Decimal("-2000")
    assert [item.kind for item in result.executions] == ["open", "stop_loss"]


def test_long_close_expires_on_unsellable_bar_and_later_uses_sellable_only() -> None:
    bars = [
        standard_bar(0),
        standard_bar(1),
        standard_bar(2),
        make_bar(
            3,
            open=Decimal("101"),
            high=Decimal("102"),
            low=Decimal("100"),
            close=Decimal("101"),
        ),
    ]
    policy = ScriptedPolicy(
        {0: open_long_action(Decimal("95")), 1: close_action(1), 2: close_action(1)}
    )

    result = run(
        bars,
        policy=policy,
        tradability=ScriptedTradability(
            by_time={
                bars[2].ts: (True, False),
                bars[3].ts: (False, True),
            }
        ),
    )

    # bar2 不可卖：平仓过期且不成交；下一根可卖即按开盘 101 成交，不受买入限制影响。
    bar2_observation = policy.observations[2]
    assert [lot.lot_id for lot in bar2_observation.positions] == [1]
    assert bar2_observation.last_execution is not None
    expired = bar2_observation.last_execution[0]
    assert expired.kind == "expired"
    assert expired.lot_id == 1
    assert expired.reason is not None
    assert "不可卖出" in expired.reason
    assert expired.price is None
    assert bar2_observation.account.available_funds == Decimal("60000")
    assert bar2_observation.account.month_reserved_risk == Decimal("2000")

    final = result.final_observation
    assert final.positions == ()
    assert final.account.realized_equity == Decimal("100400")
    assert final.account.available_funds == Decimal("100400")
    assert final.account.month_reserved_risk == Decimal("0")
    assert final.last_execution is not None
    closed = final.last_execution[0]
    assert closed.kind == "close"
    assert closed.lot_id == 1
    assert closed.price == Decimal("101")
    assert closed.qty == 400
    assert closed.realized_pnl == Decimal("400")
    assert [item.kind for item in result.executions] == ["open", "expired", "close"]


def test_short_close_expires_on_unbuyable_bar_and_later_uses_buyable_only() -> None:
    bars = [
        standard_bar(0),
        standard_bar(1),
        standard_bar(2),
        make_bar(
            3,
            open=Decimal("99"),
            high=Decimal("100"),
            low=Decimal("98"),
            close=Decimal("99"),
        ),
    ]
    policy = ScriptedPolicy(
        {0: open_short_action(Decimal("105")), 1: close_action(1), 2: close_action(1)}
    )

    result = run(
        bars,
        policy=policy,
        tradability=ScriptedTradability(
            by_time={
                bars[2].ts: (False, True),
                bars[3].ts: (True, False),
            }
        ),
    )

    # bar2 不可买：空头平仓过期且不成交；下一根可买即按开盘 99 成交，不受卖出限制影响。
    bar2_observation = policy.observations[2]
    assert [lot.lot_id for lot in bar2_observation.positions] == [1]
    assert bar2_observation.last_execution is not None
    expired = bar2_observation.last_execution[0]
    assert expired.kind == "expired"
    assert expired.lot_id == 1
    assert expired.reason is not None
    assert "不可买入" in expired.reason
    assert expired.price is None
    assert bar2_observation.account.available_funds == Decimal("60000")
    assert bar2_observation.account.month_reserved_risk == Decimal("2000")

    final = result.final_observation
    assert final.positions == ()
    assert final.account.realized_equity == Decimal("100400")
    assert final.account.available_funds == Decimal("100400")
    assert final.account.month_reserved_risk == Decimal("0")
    assert final.last_execution is not None
    closed = final.last_execution[0]
    assert closed.kind == "close"
    assert closed.lot_id == 1
    assert closed.price == Decimal("99")
    assert closed.qty == 400
    assert closed.realized_pnl == Decimal("400")
    assert [item.kind for item in result.executions] == ["open", "expired", "close"]


def test_untradable_bar_expires_pending_market_intents_while_stop_waits_for_gap_bar() -> (
    None
):
    bars = [
        standard_bar(0),
        standard_bar(1),
        make_bar(
            2,
            open=Decimal("90"),
            high=Decimal("91"),
            low=Decimal("89"),
            close=Decimal("90"),
        ),
        make_bar(
            3,
            open=Decimal("95"),
            high=Decimal("96"),
            low=Decimal("94"),
            close=Decimal("95"),
            amount=Decimal("100000"),
        ),
    ]
    policy = ScriptedPolicy(
        {
            0: open_long_action(Decimal("98")),
            1: Action(
                closes=[Close(lot_id=1)],
                opens=[Open(instrument_key=KEY, stop_price=Decimal("98"))],
            ),
        }
    )

    result = run(
        bars,
        policy=policy,
        tradability=ScriptedTradability(by_time={bars[2].ts: (False, False)}),
    )

    # bar2 不可买卖：平仓与开仓意图都过期；批次仍在、止损不变、无成交。
    bar2_observation = policy.observations[2]
    assert [lot.lot_id for lot in bar2_observation.positions] == [1]
    assert bar2_observation.positions[0].current_stop == Decimal("98")
    assert bar2_observation.account.realized_equity == Decimal("100000")
    assert bar2_observation.account.available_funds == Decimal("0")
    assert bar2_observation.account.month_reserved_risk == Decimal("2000")
    assert bar2_observation.last_execution is not None
    assert [record.kind for record in bar2_observation.last_execution] == [
        "expired",
        "expired",
    ]
    expired_close, expired_open = bar2_observation.last_execution
    assert expired_close.lot_id == 1
    assert expired_close.reason is not None
    assert "不可卖出" in expired_close.reason
    assert expired_close.price is None
    assert expired_open.instrument_key == KEY
    assert expired_open.reason is not None
    assert "不可买入" in expired_open.reason
    assert expired_open.price is None

    # bar3 第一个可交易 bar：开盘 95 跳空穿过止损 98，按自身开盘 95 成交而非 bar2 的 90。
    final = result.final_observation
    assert final.positions == ()
    assert final.account.realized_equity == Decimal("95000")
    assert final.account.available_funds == Decimal("95000")
    assert final.account.month_reserved_risk == Decimal("0")
    assert final.last_execution is not None
    assert len(final.last_execution) == 1
    stop_record = final.last_execution[0]
    assert stop_record.kind == "stop_loss"
    assert stop_record.lot_id == 1
    assert stop_record.reason is not None
    assert "开盘" in stop_record.reason
    assert stop_record.price == Decimal("95")
    assert stop_record.qty == 1000
    assert stop_record.realized_pnl == Decimal("-5000")
    # 过期意图没有在 bar3 补成交，也没有重复计费。
    assert [item.kind for item in result.executions] == [
        "open",
        "expired",
        "expired",
        "stop_loss",
    ]


def test_untradable_bar_crossed_stop_is_rejudged_on_each_later_tradable_bar() -> None:
    bars = [
        standard_bar(0),
        standard_bar(1),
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
            low=Decimal("99"),
            close=Decimal("99"),
            amount=Decimal("100000"),
        ),
        make_bar(
            4,
            open=Decimal("99"),
            high=Decimal("100"),
            low=Decimal("97"),
            close=Decimal("98"),
            amount=Decimal("100000"),
        ),
    ]
    policy = ScriptedPolicy({0: open_long_action(Decimal("98"))})

    result = run(
        bars,
        policy=policy,
        tradability=ScriptedTradability(by_time={bars[2].ts: (False, False)}),
    )

    # bar2 不可卖：开盘与最低都穿过止损 98，但不成交，批次与止损保持。
    bar2_observation = policy.observations[2]
    assert [lot.lot_id for lot in bar2_observation.positions] == [1]
    assert bar2_observation.positions[0].current_stop == Decimal("98")
    assert bar2_observation.last_execution is None
    assert bar2_observation.account.available_funds == Decimal("0")
    assert bar2_observation.account.month_reserved_risk == Decimal("2000")

    # bar3 第一个可交易 bar 自身价格未触及止损，批次继续等待。
    bar3_observation = policy.observations[3]
    assert [lot.lot_id for lot in bar3_observation.positions] == [1]
    assert bar3_observation.positions[0].current_stop == Decimal("98")
    assert bar3_observation.last_execution is None

    # bar4 自身最低 97 触及止损，按止损 98 盘中成交。
    final = result.final_observation
    assert final.positions == ()
    assert final.account.realized_equity == Decimal("98000")
    assert final.account.available_funds == Decimal("98000")
    assert final.last_execution is not None
    stop_record = final.last_execution[0]
    assert stop_record.kind == "stop_loss"
    assert stop_record.reason is not None
    assert "最低" in stop_record.reason
    assert stop_record.price == Decimal("98")
    assert stop_record.qty == 1000
    assert stop_record.realized_pnl == Decimal("-2000")
    assert [item.kind for item in result.executions] == ["open", "stop_loss"]


def test_short_untradable_bar_expires_intents_and_next_tradable_bar_uses_own_open() -> (
    None
):
    bars = [
        standard_bar(0),
        standard_bar(1),
        make_bar(
            2,
            open=Decimal("110"),
            high=Decimal("111"),
            low=Decimal("109"),
            close=Decimal("110"),
        ),
        make_bar(
            3,
            open=Decimal("105"),
            high=Decimal("106"),
            low=Decimal("104"),
            close=Decimal("105"),
        ),
    ]
    policy = ScriptedPolicy(
        {
            0: open_short_action(Decimal("102")),
            1: Action(
                closes=[Close(lot_id=1)],
                opens=[Open(instrument_key=KEY, stop_price=Decimal("112"))],
            ),
        }
    )

    result = run(
        bars,
        policy=policy,
        tradability=ScriptedTradability(
            by_time={
                bars[2].ts: (False, False),
                bars[3].ts: (True, False),
            }
        ),
    )

    bar2_observation = policy.observations[2]
    assert [lot.lot_id for lot in bar2_observation.positions] == [1]
    assert bar2_observation.positions[0].direction is Direction.SHORT
    assert bar2_observation.positions[0].current_stop == Decimal("102")
    assert bar2_observation.last_execution is not None
    assert [record.kind for record in bar2_observation.last_execution] == [
        "expired",
        "expired",
    ]
    expired_close, expired_open = bar2_observation.last_execution
    assert expired_close.reason is not None
    assert "不可买入" in expired_close.reason
    assert expired_open.reason is not None
    assert "不可卖出" in expired_open.reason

    # bar3 可买（卖出受限不影响空头买回）：开盘 105 跳空穿过止损 102，按 105 成交。
    final = result.final_observation
    assert final.positions == ()
    assert final.account.realized_equity == Decimal("95000")
    assert final.account.available_funds == Decimal("95000")
    assert final.account.month_reserved_risk == Decimal("0")
    assert final.last_execution is not None
    stop_record = final.last_execution[0]
    assert stop_record.kind == "stop_loss"
    assert stop_record.reason is not None
    assert "开盘" in stop_record.reason
    assert stop_record.price == Decimal("105")
    assert stop_record.qty == 1000
    assert stop_record.realized_pnl == Decimal("-5000")
    assert [item.kind for item in result.executions] == [
        "open",
        "expired",
        "expired",
        "stop_loss",
    ]


def test_tradability_flags_apply_per_instrument_bar() -> None:
    bars_a = [
        make_bar(
            0,
            ts=BASE_TS,
            open=Decimal("100"),
            high=Decimal("101"),
            low=Decimal("99"),
            close=Decimal("100"),
        ),
        make_bar(
            1,
            ts=BASE_TS + timedelta(minutes=1),
            open=Decimal("100"),
            high=Decimal("101"),
            low=Decimal("99"),
            close=Decimal("100"),
        ),
        make_bar(
            2,
            ts=BASE_TS + timedelta(minutes=2),
            open=Decimal("85"),
            high=Decimal("86"),
            low=Decimal("84"),
            close=Decimal("85"),
        ),
    ]
    bars_b = [
        make_bar(
            0,
            ts=BASE_TS,
            open=Decimal("200"),
            high=Decimal("201"),
            low=Decimal("199"),
            close=Decimal("200"),
        ),
        make_bar(
            1,
            ts=BASE_TS + timedelta(minutes=1),
            open=Decimal("200"),
            high=Decimal("201"),
            low=Decimal("199"),
            close=Decimal("200"),
        ),
        make_bar(
            2,
            ts=BASE_TS + timedelta(minutes=2),
            open=Decimal("175"),
            high=Decimal("176"),
            low=Decimal("174"),
            close=Decimal("175"),
            amount=Decimal("100000"),
        ),
    ]
    specs = {KEY_A: make_spec(KEY_A), KEY_B: make_spec(KEY_B)}
    policy = ScriptedPolicy(
        {
            0: Action(
                opens=[
                    Open(instrument_key=KEY_A, stop_price=Decimal("90")),
                    Open(instrument_key=KEY_B, stop_price=Decimal("180")),
                ]
            )
        }
    )

    tradability = ScriptedTradability(
        by_instrument_time={(KEY_A, bars_a[2].ts): (True, False)}
    )
    result = run(
        {KEY_A: bars_a, KEY_B: bars_b},
        spec=specs,
        policy=policy,
        tradability=tradability,
    )

    # bar2：A 不可卖，止损等待；B 可卖，开盘 175 跳空触发止损。
    bar2_observation = result.final_observation
    assert [lot.lot_id for lot in bar2_observation.positions] == [1]
    survivor = bar2_observation.positions[0]
    assert survivor.instrument_key == KEY_A
    assert survivor.current_stop == Decimal("90")
    assert bar2_observation.account.realized_equity == Decimal("97500")
    assert bar2_observation.account.available_funds == Decimal("77500")
    assert bar2_observation.account.month_reserved_risk == Decimal("2000")
    assert bar2_observation.last_execution is not None
    assert len(bar2_observation.last_execution) == 1
    stopped = bar2_observation.last_execution[0]
    assert stopped.kind == "stop_loss"
    assert stopped.instrument_key == KEY_B
    assert stopped.lot_id == 2
    assert stopped.price == Decimal("175")
    assert stopped.qty == 100
    assert stopped.realized_pnl == Decimal("-2500")
    assert [item.kind for item in result.executions] == ["open", "open", "stop_loss"]
