"""v1 月初重置与跨月执行测试（issue #23）。

只通过公开 ``run_backtest`` 入口验收：在交易所本地日历月的新月第一根 bar 上，
先于任何事件把 ``month_start_equity`` 设为当时已实现权益并据此固定本月 6% 限额，
清零 ``month_realized_loss``；上月结转批次不强制平仓、不改止损，按当前止损重新
占用新月份额度；上月最后一个收盘发出的 Action 仍可在新月第一根执行，月内平仓
亏损计入新月，月初跳空止损不改变重置基准；累计已实现权益、可用资金与冻结抵押
不因月界变化；月中开始的首月以起始已实现权益为基准。
"""

from __future__ import annotations

from datetime import UTC, datetime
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
    StopUpdate,
)
from tests.backtest_env import environment_for_bars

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


def make_bar(ts: datetime, **overrides: Any) -> Bar:
    values: dict[str, Any] = {
        "ts": ts,
        "open": Decimal("100"),
        "high": Decimal("101"),
        "low": Decimal("99"),
        "close": Decimal("100"),
        "volume": Decimal("1000"),
        "amount": Decimal("100000"),
    }
    values.update(overrides)
    return Bar(**values)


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


def test_month_reset_uses_exchange_local_month_and_keeps_carryover_lot() -> None:
    """月界按交易所本地日历月识别；重置基准取当时权益，结转批次与资金不变。"""
    bars = [
        make_bar(datetime(2026, 1, 29, 1, 0, tzinfo=UTC)),
        make_bar(datetime(2026, 1, 30, 1, 0, tzinfo=UTC)),
        make_bar(
            datetime(2026, 1, 31, 1, 0, tzinfo=UTC),
            open=Decimal("95"),
            high=Decimal("96"),
            low=Decimal("94"),
            close=Decimal("95"),
        ),
        # UTC 仍是 1 月 31 日，但交易所本地（Asia/Shanghai）已是 2 月 1 日 00:30。
        make_bar(
            datetime(2026, 1, 31, 16, 30, tzinfo=UTC),
            open=Decimal("95"),
            high=Decimal("96"),
            low=Decimal("94"),
            close=Decimal("95"),
        ),
    ]
    policy = ScriptedPolicy(
        {
            0: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("90"))]),
            1: Action(
                closes=[Close(lot_id=1)],
                opens=[Open(instrument_key=KEY, stop_price=Decimal("85"))],
            ),
        }
    )

    result = run(bars, policy=policy)
    observations = [*policy.observations, result.final_observation]

    # bar1：批次 1 开仓 200 @100、止损 90，占用 2000。
    after_open = observations[1]
    assert after_open.positions[0].remaining_qty == 200
    assert after_open.account.month_reserved_risk == Decimal("2000")
    assert after_open.account.available_funds == Decimal("80000")

    # bar2（1 月最后一个交易日）：平掉批次 1 亏 1000，权益 99000、月已实现亏损 1000；
    # 同根开批次 2：入场 95、止损 85，预算 1980/10 = 198 单位（月额度 5000/10 更宽）。
    after_roll = observations[2]
    assert after_roll.account.realized_equity == Decimal("99000")
    assert after_roll.account.month_start_equity == Decimal("100000")
    assert after_roll.account.monthly_limit == Decimal("6000")
    assert after_roll.account.month_realized_loss == Decimal("1000")
    assert after_roll.account.available_funds == Decimal("80190")
    assert [(lot.lot_id, lot.remaining_qty) for lot in after_roll.positions] == [(2, 198)]
    assert after_roll.account.month_reserved_risk == Decimal("1980")

    # bar3（交易所本地 2 月第一根）：重置基准 99000、月限 5940、月亏损清零；
    # 结转批次 2 不被强平、止损不变，按当前止损重新占用 1980；可用资金不变。
    after_reset = result.final_observation
    assert after_reset.account.realized_equity == Decimal("99000")
    assert after_reset.account.month_start_equity == Decimal("99000")
    assert after_reset.account.monthly_limit == Decimal("5940")
    assert after_reset.account.month_realized_loss == Decimal("0")
    assert after_reset.account.available_funds == Decimal("80190")
    assert after_reset.account.month_reserved_risk == Decimal("1980")
    assert len(after_reset.positions) == 1
    lot = after_reset.positions[0]
    assert lot.lot_id == 2
    assert lot.direction is Direction.LONG
    assert lot.entry_price == Decimal("95")
    assert lot.remaining_qty == 198
    assert lot.initial_stop == Decimal("85")
    assert lot.current_stop == Decimal("85")

    assert [record.kind for record in result.executions] == [
        "open",
        "close",
        "open",
    ]


def test_month_first_bar_resets_before_queued_action_and_gap_stop() -> None:
    """上月收盘 Action 在新月第一根执行；重置先于调止损与跳空止损，亏损计入新月。"""
    bars = [
        make_bar(datetime(2026, 1, 29, 1, 0, tzinfo=UTC)),
        make_bar(datetime(2026, 1, 30, 1, 0, tzinfo=UTC)),
        make_bar(datetime(2026, 1, 31, 1, 0, tzinfo=UTC)),
        # 交易所本地 2026-02-01 00:30（Asia/Shanghai）。
        make_bar(
            datetime(2026, 1, 31, 16, 30, tzinfo=UTC),
            open=Decimal("94"),
            high=Decimal("95"),
            low=Decimal("93"),
            close=Decimal("94"),
        ),
    ]
    policy = ScriptedPolicy(
        {
            0: Action(
                opens=[
                    Open(instrument_key=KEY, stop_price=Decimal("90")),
                    Open(instrument_key=KEY, stop_price=Decimal("80")),
                ]
            ),
            2: Action(
                stop_updates=[StopUpdate(lot_id=1, stop_price=Decimal("95"))],
                closes=[Close(lot_id=2)],
                opens=[Open(instrument_key=KEY, stop_price=Decimal("84"))],
            ),
        }
    )

    result = run(bars, policy=policy)
    observations = [*policy.observations, result.final_observation]

    # bar1：批次 1 风险 10 × 200 = 2000，批次 2 风险 20 × 100 = 2000。
    after_open = observations[1]
    assert [(lot.lot_id, lot.remaining_qty) for lot in after_open.positions] == [
        (1, 200),
        (2, 100),
    ]
    assert after_open.account.available_funds == Decimal("70000")
    assert after_open.account.month_reserved_risk == Decimal("4000")

    # bar2：1 月最后收盘，Action 待下根执行；账户未变。
    before_reset = observations[2]
    assert before_reset.account.month_start_equity == Decimal("100000")
    assert before_reset.account.monthly_limit == Decimal("6000")
    assert before_reset.account.month_realized_loss == Decimal("0")

    # bar3：先按重置前权益 100000 重置月基准与月限 6000、清零月亏损；
    # 再应用调止损（批次 1 -> 95），开盘 94 跳空止损批次 1 亏 1200；
    # 随后排队平仓批次 2 在开盘 94 亏 600；两笔亏损都计入新月（合计 1800）。
    # 最后按新月剩余额度 6000 − 1800 − 0 = 4200 与 2% 预算 1964 定量开批次 3：
    # 每单位风险 94 − 84 = 10，预算只够 196 单位，占用 1960。
    final = result.final_observation
    assert final.account.realized_equity == Decimal("98200")
    assert final.account.month_start_equity == Decimal("100000")
    assert final.account.monthly_limit == Decimal("6000")
    assert final.account.month_realized_loss == Decimal("1800")
    assert final.account.available_funds == Decimal("79776")
    assert final.account.month_reserved_risk == Decimal("1960")
    assert len(final.positions) == 1
    lot = final.positions[0]
    assert lot.lot_id == 3
    assert lot.entry_price == Decimal("94")
    assert lot.current_stop == Decimal("84")
    assert lot.remaining_qty == 196

    assert [record.kind for record in result.executions] == [
        "open",
        "open",
        "stop_update",
        "stop_loss",
        "close",
        "open",
    ]
    stop_update, gap_stop, queued_close, new_open = result.executions[2:]
    assert stop_update.lot_id == 1
    assert stop_update.price == Decimal("95")
    assert gap_stop.lot_id == 1
    assert gap_stop.price == Decimal("94")
    assert gap_stop.realized_pnl == Decimal("-1200")
    assert queued_close.lot_id == 2
    assert queued_close.price == Decimal("94")
    assert queued_close.realized_pnl == Decimal("-600")
    assert new_open.lot_id == 3
    assert new_open.qty == 196


def test_first_month_starting_mid_month_uses_initial_equity_and_fixed_limit() -> None:
    """从月中开始的首月以起始已实现权益为基准，不虚构上月已用亏损或历史。"""
    bars = [
        make_bar(
            datetime(2026, 2, 15, 1, 0, tzinfo=UTC),
            open=Decimal("100"),
            high=Decimal("101"),
            low=Decimal("99"),
            close=Decimal("100"),
        ),
        make_bar(
            datetime(2026, 2, 16, 1, 0, tzinfo=UTC),
            open=Decimal("95"),
            high=Decimal("96"),
            low=Decimal("94"),
            close=Decimal("95"),
        ),
        make_bar(
            datetime(2026, 2, 17, 1, 0, tzinfo=UTC),
            open=Decimal("94"),
            high=Decimal("95"),
            low=Decimal("93"),
            close=Decimal("94"),
        ),
    ]
    policy = ScriptedPolicy(
        {
            0: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("90"))]),
            1: Action(closes=[Close(lot_id=1)]),
        }
    )

    result = run(bars, capital=Decimal("50000"), policy=policy)
    observations = [*policy.observations, result.final_observation]

    first = observations[0]
    assert first.account.month_start_equity == Decimal("50000")
    assert first.account.monthly_limit == Decimal("3000")
    assert first.account.month_realized_loss == Decimal("0")

    # bar1 开仓：入场 95、止损 90，预算 1000/5 = 200 单位；开仓不改变已实现权益。
    after_open = observations[1]
    assert after_open.account.realized_equity == Decimal("50000")
    assert after_open.account.month_start_equity == Decimal("50000")
    assert after_open.account.monthly_limit == Decimal("3000")
    assert after_open.account.month_realized_loss == Decimal("0")
    assert after_open.account.month_reserved_risk == Decimal("1000")

    # bar2 平仓亏 200：月亏损累计 200，但月基准与月限月内固定不随权益下降。
    final = result.final_observation
    assert final.account.realized_equity == Decimal("49800")
    assert final.account.month_start_equity == Decimal("50000")
    assert final.account.monthly_limit == Decimal("3000")
    assert final.account.month_realized_loss == Decimal("200")
    assert final.account.month_reserved_risk == Decimal("0")


def test_month_boundary_uses_exchange_local_timezone_not_utc() -> None:
    """月界按品种交易所本地日历月判断：芝加哥 1 月 31 日不因 UTC 已是 2 月而重置。"""
    key = "ES2503.XCME"
    spec = make_spec(instrument_key=key)
    bars = [
        # 芝加哥 2026-01-30 22:00（UTC-6）
        make_bar(datetime(2026, 1, 31, 4, 0, tzinfo=UTC)),
        # 芝加哥 2026-01-30 23:00
        make_bar(datetime(2026, 1, 31, 5, 0, tzinfo=UTC)),
        # 芝加哥 2026-01-31 23:30；UTC 已是 2 月 1 日 05:30，但当地仍是 1 月。
        make_bar(
            datetime(2026, 2, 1, 5, 30, tzinfo=UTC),
            open=Decimal("95"),
            high=Decimal("96"),
            low=Decimal("94"),
            close=Decimal("95"),
        ),
        # 芝加哥 2026-02-01 00:30，本地进入 2 月。
        make_bar(
            datetime(2026, 2, 1, 6, 30, tzinfo=UTC),
            open=Decimal("95"),
            high=Decimal("96"),
            low=Decimal("94"),
            close=Decimal("95"),
        ),
    ]
    policy = ScriptedPolicy(
        {
            0: Action(opens=[Open(instrument_key=key, stop_price=Decimal("90"))]),
            1: Action(closes=[Close(lot_id=1)]),
        }
    )

    result = run(bars, spec=spec, policy=policy)
    observations = [*policy.observations, result.final_observation]

    # 本地 1 月 31 日平仓亏 1000：仍属 1 月，不重置。
    still_january = observations[2]
    assert still_january.account.realized_equity == Decimal("99000")
    assert still_january.account.month_start_equity == Decimal("100000")
    assert still_january.account.monthly_limit == Decimal("6000")
    assert still_january.account.month_realized_loss == Decimal("1000")

    # 本地 2 月 1 日：以 99000 为新基准，月限 5940，月亏损清零。
    february = result.final_observation
    assert february.account.realized_equity == Decimal("99000")
    assert february.account.month_start_equity == Decimal("99000")
    assert february.account.monthly_limit == Decimal("5940")
    assert february.account.month_realized_loss == Decimal("0")
