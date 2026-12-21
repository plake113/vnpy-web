"""报告层收盘盯市估值与逐日结果测试（issue #46）。

只通过公开入口验收：对真实 ``run_backtest`` 产出的逐日快照构建报告，手算断言：

- 每交易日一行，``nav = realized_equity + 未实现盈亏合计 − 未摊销开仓费``；
- 逐日持仓明细与快照批次及剩余费用余额一致（含部分平仓后的费用余额）；
- 每日盈亏与收益率以前一交易日 ``nav`` 为前值，首日取 ``initial_capital``，
  前值非正时收益率为 ``None`` 并给出原因；
- 空仓、多空暴露、负前值边界以及报告只读性（不回写 AccountSnapshot）；
- 损坏快照输入被明确拒绝。
"""

from __future__ import annotations

import dataclasses
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest

from app.domain.backtest import BacktestResult, run_backtest
from app.domain.enums import Direction
from app.domain.environment import AlwaysTradable, InstrumentSpec, Tradability
from app.domain.strategy import Action, Bar, Close, Observation, Open, StopUpdate
from app.services.backtest import DailyPositionReport, build_daily_report
from tests.backtest_env import environment_for_bars

KEY = "rb2410.XSGE"
TZ = timezone(timedelta(hours=8))
BASE_TS = datetime(2026, 1, 5, 9, 0, tzinfo=TZ)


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


def make_bar(
    index: int = 0,
    *,
    open_: Decimal = Decimal("100"),
    high: Decimal = Decimal("101"),
    low: Decimal = Decimal("99"),
    close: Decimal = Decimal("100"),
) -> Bar:
    return Bar(
        ts=BASE_TS + timedelta(minutes=index),
        open=open_,
        high=high,
        low=low,
        close=close,
        volume=Decimal("1000"),
        amount=Decimal("100000"),
    )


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
    policy: ScriptedPolicy,
    *,
    specs: InstrumentSpec | None = None,
    tradability: Tradability | None = None,
    initial_capital: Decimal = Decimal("100000"),
) -> BacktestResult:
    backtest_environment = environment_for_bars(
        bars,
        instrument_specs=make_spec() if specs is None else specs,
        tradability=AlwaysTradable() if tradability is None else tradability,
    )
    return run_backtest(
        environment=backtest_environment,
        bars=bars,
        initial_capital=initial_capital,
        lookback_bars=5,
        policy=policy,
    )


def test_daily_report_golden_with_partial_close_and_stop_update() -> None:
    bars = [
        make_bar(
            0,
            open_=Decimal("100"),
            high=Decimal("101"),
            low=Decimal("99"),
            close=Decimal("100"),
        ),
        make_bar(
            1,
            open_=Decimal("100"),
            high=Decimal("115"),
            low=Decimal("99"),
            close=Decimal("104"),
        ),
        make_bar(
            2,
            open_=Decimal("108"),
            high=Decimal("109"),
            low=Decimal("107"),
            close=Decimal("108"),
        ),
        make_bar(
            3,
            open_=Decimal("108"),
            high=Decimal("110"),
            low=Decimal("106"),
            close=Decimal("107"),
        ),
        make_bar(
            4,
            open_=Decimal("108"),
            high=Decimal("110"),
            low=Decimal("107"),
            close=Decimal("109"),
        ),
    ]
    spec = make_spec(slippage=Decimal("0.5"), fee_per_unit=Decimal("1"))
    policy = ScriptedPolicy(
        {
            0: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("90"))]),
            1: Action(closes=[Close(lot_id=1, close_fraction=Decimal("0.17"))]),
            2: Action(stop_updates=[StopUpdate(lot_id=1, stop_price=Decimal("96"))]),
            3: Action(closes=[Close(lot_id=1)]),
        }
    )

    result = run(bars, policy, specs=spec)
    report = build_daily_report(result)

    assert report.session_count == len(bars)
    assert [row.as_of for row in report.rows] == [bar.ts for bar in bars]

    # 每个交易日：v1 账户/月度风险字段原样保留，nav 与逐批重算一致。
    for snapshot, row in zip(result.snapshots, report.rows, strict=True):
        account = snapshot.account
        assert row.initial_capital == account.initial_capital
        assert row.realized_equity == account.realized_equity
        assert row.available_funds == account.available_funds
        assert row.month_start_equity == account.month_start_equity
        assert row.monthly_limit == account.monthly_limit
        assert row.month_realized_loss == account.month_realized_loss
        assert row.month_reserved_risk == account.month_reserved_risk
        assert row.unrealized_pnl == sum(
            (position.unrealized_pnl for position in row.positions), Decimal("0")
        )
        assert row.unamortized_open_fee == sum(
            (position.unamortized_open_fee for position in row.positions),
            Decimal("0"),
        )
        assert row.nav == (
            row.realized_equity + row.unrealized_pnl - row.unamortized_open_fee
        )
        assert row.market_value == sum(
            (
                position.mark_price * Decimal(position.remaining_qty)
                for position in row.positions
            ),
            Decimal("0"),
        )
        assert row.gross_exposure == row.market_value
        assert row.net_exposure == sum(
            (
                (
                    Decimal("1")
                    if position.direction is Direction.LONG
                    else Decimal("-1")
                )
                * position.mark_price
                * Decimal(position.remaining_qty)
                for position in row.positions
            ),
            Decimal("0"),
        )

    # 第 0 日：尚未开仓，空仓且以初始资金为前值。
    day0 = report.rows[0]
    assert day0.unrealized_pnl == Decimal("0")
    assert day0.unamortized_open_fee == Decimal("0")
    assert day0.nav == Decimal("100000")
    assert day0.daily_pnl == Decimal("0")
    assert day0.daily_return == Decimal("0")
    assert day0.daily_return_unavailable_reason is None
    assert day0.position_qty == 0
    assert day0.market_value == Decimal("0")
    assert day0.gross_exposure == Decimal("0")
    assert day0.net_exposure == Decimal("0")
    assert day0.positions == ()

    # 第 1 日：多头 190 单位 @100.5，收盘 104；浮盈 665，未摊销开仓费 190。
    day1 = report.rows[1]
    assert day1.realized_equity == Decimal("100000")
    assert day1.available_funds == Decimal("80715")
    assert day1.month_reserved_risk == Decimal("1995")
    assert day1.unrealized_pnl == Decimal("665")
    assert day1.unamortized_open_fee == Decimal("190")
    assert day1.nav == Decimal("100475")
    assert day1.daily_pnl == Decimal("475")
    assert day1.daily_return == Decimal("0.00475")
    assert day1.daily_return_unavailable_reason is None
    assert day1.position_qty == 190
    assert day1.market_value == Decimal("19760")
    assert day1.gross_exposure == Decimal("19760")
    assert day1.net_exposure == Decimal("19760")
    assert len(day1.positions) == 1
    pos1 = day1.positions[0]
    assert isinstance(pos1, DailyPositionReport)
    assert pos1.as_of == bars[1].ts
    assert pos1.lot_id == 1
    assert pos1.instrument_key == KEY
    assert pos1.direction is Direction.LONG
    assert pos1.entry_time == bars[1].ts
    assert pos1.entry_price == Decimal("100.5")
    assert pos1.remaining_qty == 190
    assert pos1.initial_stop == Decimal("90")
    assert pos1.current_stop == Decimal("90")
    assert pos1.favorable_extreme == Decimal("115")
    assert pos1.mark_price == Decimal("104")
    assert pos1.unrealized_pnl == Decimal("665")
    assert pos1.unamortized_open_fee == Decimal("190")

    # 第 2 日：部分平仓 30 单位后剩 160，费用余额按比例降至 160；收盘 108。
    day2 = report.rows[2]
    assert day2.realized_equity == Decimal("100150")
    assert day2.available_funds == Decimal("83910")
    assert day2.month_reserved_risk == Decimal("1680")
    assert day2.unrealized_pnl == Decimal("1200")
    assert day2.unamortized_open_fee == Decimal("160")
    assert day2.nav == Decimal("101190")
    assert day2.daily_pnl == Decimal("715")
    assert day2.daily_return == (
        Decimal("101190") / Decimal("100475") - Decimal("1")
    )
    assert day2.position_qty == 160
    assert day2.market_value == Decimal("17280")
    assert day2.gross_exposure == Decimal("17280")
    assert day2.net_exposure == Decimal("17280")
    pos2 = day2.positions[0]
    assert pos2.lot_id == 1
    assert pos2.remaining_qty == 160
    assert pos2.unamortized_open_fee == Decimal("160")
    assert pos2.unrealized_pnl == Decimal("1200")
    assert pos2.mark_price == Decimal("108")
    assert pos2.current_stop == Decimal("90")

    # 第 3 日：调止损在本根生效，收盘 107；浮盈 1040，费用余额仍为 160。
    day3 = report.rows[3]
    assert day3.realized_equity == Decimal("100150")
    assert day3.unrealized_pnl == Decimal("1040")
    assert day3.unamortized_open_fee == Decimal("160")
    assert day3.nav == Decimal("101030")
    assert day3.daily_pnl == Decimal("-160")
    assert day3.daily_return == (
        Decimal("101030") / Decimal("101190") - Decimal("1")
    )
    pos3 = day3.positions[0]
    assert pos3.initial_stop == Decimal("90")
    assert pos3.current_stop == Decimal("96")
    assert pos3.favorable_extreme == Decimal("115")

    # 第 4 日：全平后空仓，收盘 109；净值等于已实现权益。
    day4 = report.rows[4]
    assert day4.realized_equity == Decimal("100950")
    assert day4.available_funds == Decimal("100950")
    assert day4.unrealized_pnl == Decimal("0")
    assert day4.unamortized_open_fee == Decimal("0")
    assert day4.nav == Decimal("100950")
    assert day4.daily_pnl == Decimal("-80")
    assert day4.daily_return == (
        Decimal("100950") / Decimal("101030") - Decimal("1")
    )
    assert day4.position_qty == 0
    assert day4.market_value == Decimal("0")
    assert day4.gross_exposure == Decimal("0")
    assert day4.net_exposure == Decimal("0")
    assert day4.positions == ()

    assert [pos.lot_id for pos in report.positions] == [1, 1, 1]
    assert [pos.as_of for pos in report.positions] == [
        bars[1].ts,
        bars[2].ts,
        bars[3].ts,
    ]


def test_daily_report_short_exposure_and_non_positive_prior_reason() -> None:
    bars = [
        make_bar(
            0,
            open_=Decimal("100"),
            high=Decimal("101"),
            low=Decimal("99"),
            close=Decimal("100"),
        ),
        make_bar(
            1,
            open_=Decimal("100"),
            high=Decimal("100"),
            low=Decimal("99"),
            close=Decimal("100"),
        ),
        make_bar(
            2,
            open_=Decimal("300"),
            high=Decimal("301"),
            low=Decimal("299"),
            close=Decimal("300"),
        ),
        make_bar(
            3,
            open_=Decimal("300"),
            high=Decimal("301"),
            low=Decimal("299"),
            close=Decimal("300"),
        ),
    ]
    spec = make_spec(
        price_tick=Decimal("0.01"),
        min_trade_unit=1,
        slippage=Decimal("1"),
        fee_per_unit=Decimal("2"),
    )
    policy = ScriptedPolicy(
        {0: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("100.01"))])}
    )

    result = run(bars, policy, specs=spec, initial_capital=Decimal("1000"))
    rows = build_daily_report(result).rows

    assert rows[0].nav == Decimal("1000")
    assert rows[0].daily_pnl == Decimal("0")
    assert rows[0].daily_return == Decimal("0")

    # 第 1 日：空头 9 单位 @99，收盘 100；净敞口为负、总敞口为正。
    day1 = rows[1]
    assert day1.realized_equity == Decimal("1000")
    assert day1.available_funds == Decimal("91")
    assert day1.month_reserved_risk == Decimal("9.09")
    assert day1.unrealized_pnl == Decimal("-9")
    assert day1.unamortized_open_fee == Decimal("18")
    assert day1.nav == Decimal("973")
    assert day1.daily_pnl == Decimal("-27")
    assert day1.daily_return == Decimal("-0.027")
    assert day1.daily_return_unavailable_reason is None
    assert day1.position_qty == 9
    assert day1.market_value == Decimal("900")
    assert day1.gross_exposure == Decimal("900")
    assert day1.net_exposure == Decimal("-900")
    pos = day1.positions[0]
    assert pos.direction is Direction.SHORT
    assert pos.entry_price == Decimal("99")
    assert pos.mark_price == Decimal("100")
    assert pos.unrealized_pnl == Decimal("-9")
    assert pos.unamortized_open_fee == Decimal("18")

    # 第 2 日：跳空止损后已实现权益为负；前值 973 仍为正，收益率有定义。
    day2 = rows[2]
    assert day2.realized_equity == Decimal("-854")
    assert day2.available_funds == Decimal("-854")
    assert day2.nav == Decimal("-854")
    assert day2.daily_pnl == Decimal("-1827")
    assert day2.daily_return == Decimal("-854") / Decimal("973") - Decimal("1")
    assert day2.daily_return_unavailable_reason is None
    assert day2.positions == ()
    assert day2.position_qty == 0
    assert day2.gross_exposure == Decimal("0")
    assert day2.net_exposure == Decimal("0")

    # 第 3 日：前一日 nav 为负，收益率置 None 并带原因，盈亏仍照常计算。
    day3 = rows[3]
    assert day3.nav == Decimal("-854")
    assert day3.daily_pnl == Decimal("0")
    assert day3.daily_return is None
    assert day3.daily_return_unavailable_reason is not None
    assert "非正" in day3.daily_return_unavailable_reason


def test_report_is_read_only_and_leaves_v1_account_untouched() -> None:
    bars = [
        make_bar(
            0,
            open_=Decimal("100"),
            high=Decimal("101"),
            low=Decimal("99"),
            close=Decimal("100"),
        ),
        make_bar(
            1,
            open_=Decimal("100"),
            high=Decimal("115"),
            low=Decimal("99"),
            close=Decimal("104"),
        ),
        make_bar(
            2,
            open_=Decimal("108"),
            high=Decimal("109"),
            low=Decimal("107"),
            close=Decimal("108"),
        ),
    ]
    spec = make_spec(slippage=Decimal("0.5"), fee_per_unit=Decimal("1"))
    policy = ScriptedPolicy(
        {
            0: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("90"))]),
            1: Action(closes=[Close(lot_id=1)]),
        }
    )

    result = run(bars, policy, specs=spec)
    snapshots_before = result.snapshots
    accounts_before = tuple(snapshot.account for snapshot in result.snapshots)
    trades_before = result.trades
    executions_before = result.executions
    final_before = result.final_observation

    report = build_daily_report(result)
    repeat = build_daily_report(result)

    assert report == repeat
    assert result.snapshots == snapshots_before
    assert tuple(snapshot.account for snapshot in result.snapshots) == accounts_before
    assert result.trades == trades_before
    assert result.executions == executions_before
    assert result.final_observation == final_before

    # 盯市只在报告层：第 1 日 nav 高于已实现权益，但原账户快照保持不变。
    assert result.snapshots[1].account.realized_equity == Decimal("100000")
    assert result.snapshots[1].account.available_funds == Decimal("80715")
    assert report.rows[1].nav == Decimal("100475")
    assert report.rows[1].realized_equity == Decimal("100000")
    assert report.rows[1].unrealized_pnl == Decimal("665")
    assert report.rows[1].unamortized_open_fee == Decimal("190")


def test_build_daily_report_rejects_invalid_results_and_snapshots() -> None:
    bars = [
        make_bar(
            0,
            open_=Decimal("100"),
            high=Decimal("101"),
            low=Decimal("99"),
            close=Decimal("100"),
        ),
        make_bar(
            1,
            open_=Decimal("100"),
            high=Decimal("101"),
            low=Decimal("99"),
            close=Decimal("101"),
        ),
    ]
    policy = ScriptedPolicy(
        {0: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("90"))])}
    )
    result = run(bars, policy)

    with pytest.raises(ValueError, match="BacktestResult"):
        build_daily_report(object())  # type: ignore[arg-type]

    with pytest.raises(ValueError, match="逐日快照"):
        build_daily_report(dataclasses.replace(result, snapshots=()))

    first, second = result.snapshots

    # 有在场批次却缺少该品种的收盘标记价。
    missing_mark = dataclasses.replace(second, mark_prices={})
    with pytest.raises(ValueError, match="收盘标记价"):
        build_daily_report(dataclasses.replace(result, snapshots=(first, missing_mark)))

    # 收盘标记价必须为正数。
    bad_mark = dataclasses.replace(second, mark_prices={KEY: Decimal("0")})
    with pytest.raises(ValueError, match="正数"):
        build_daily_report(dataclasses.replace(result, snapshots=(first, bad_mark)))

    # 快照时间必须严格递增。
    with pytest.raises(ValueError, match="严格递增"):
        build_daily_report(dataclasses.replace(result, snapshots=(second, first)))

    # 同一运行的 initial_capital 必须一致。
    changed_account = dataclasses.replace(
        second.account, initial_capital=Decimal("99999")
    )
    changed = dataclasses.replace(second, account=changed_account)
    with pytest.raises(ValueError, match="initial_capital"):
        build_daily_report(dataclasses.replace(result, snapshots=(first, changed)))
