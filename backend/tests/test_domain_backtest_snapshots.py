"""V2 引擎逐日收盘快照测试（issue #38）。

只通过公开 ``run_backtest`` 入口验收：每个交易日（含最后一日）在当日全部事件与
有利极值更新完成后、调用策略之前生成一份快照，包含 ``as_of``、完整账户、按创建
顺序排列的在场批次报告视图（含剩余未摊销开仓费）与活跃标的收盘标记价；报告视图
不进入策略可见的 Observation，也不改变 ``LotView`` 字段。
"""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from app.domain.backtest import (
    BacktestResult,
    DailySnapshot,
    LotReport,
    run_backtest,
)
from app.domain.enums import Direction
from app.domain.environment import AlwaysTradable, InstrumentSpec, Tradability
from app.domain.strategy import (
    Action,
    Bar,
    Close,
    LotView,
    Observation,
    Open,
    StopUpdate,
)
from tests.backtest_env import environment_for_bars

KEY = "rb2410.XSGE"
TZ = timezone(timedelta(hours=8))
BASE_TS = datetime(2026, 1, 5, 9, 0, tzinfo=TZ)


def make_spec(instrument_key: str = KEY, **overrides: Any) -> InstrumentSpec:
    values: dict[str, Any] = {
        "instrument_key": instrument_key,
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
    ts: datetime | None = None,
    open_: Decimal = Decimal("100"),
    high: Decimal = Decimal("101"),
    low: Decimal = Decimal("99"),
    close: Decimal = Decimal("100"),
) -> Bar:
    return Bar(
        ts=BASE_TS + timedelta(minutes=index) if ts is None else ts,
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
    bars: Any,
    policy: ScriptedPolicy,
    *,
    specs: Any = None,
    tradability: Tradability | None = None,
) -> BacktestResult:
    backtest_environment = environment_for_bars(
        bars,
        instrument_specs=make_spec() if specs is None else specs,
        tradability=AlwaysTradable() if tradability is None else tradability,
    )
    return run_backtest(
        environment=backtest_environment,
        bars=bars,
        initial_capital=Decimal("100000"),
        lookback_bars=5,
        policy=policy,
    )


def _lot_fields(lot: LotReport | LotView) -> tuple[Any, ...]:
    return (
        lot.lot_id,
        lot.instrument_key,
        lot.direction,
        lot.entry_time,
        lot.entry_price,
        lot.remaining_qty,
        lot.initial_stop,
        lot.current_stop,
        lot.favorable_extreme,
    )


def test_snapshot_matches_observation_and_carries_partial_open_fee() -> None:
    bars = [
        make_bar(0, open_=Decimal("100"), high=Decimal("101"), low=Decimal("99"),
                 close=Decimal("100")),
        make_bar(1, open_=Decimal("100"), high=Decimal("115"), low=Decimal("99"),
                 close=Decimal("104")),
        make_bar(2, open_=Decimal("108"), high=Decimal("109"), low=Decimal("107"),
                 close=Decimal("108")),
        make_bar(3, open_=Decimal("108"), high=Decimal("110"), low=Decimal("106"),
                 close=Decimal("107")),
        make_bar(4, open_=Decimal("108"), high=Decimal("110"), low=Decimal("107"),
                 close=Decimal("109")),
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

    assert [snapshot.as_of for snapshot in result.snapshots] == [bar.ts for bar in bars]
    observations = [*policy.observations, result.final_observation]
    for snapshot, observation in zip(result.snapshots, observations, strict=True):
        assert isinstance(snapshot, DailySnapshot)
        assert snapshot.as_of == observation.as_of
        assert snapshot.account == observation.account
        assert tuple(_lot_fields(lot) for lot in snapshot.positions) == tuple(
            _lot_fields(lot) for lot in observation.positions
        )
        assert snapshot.mark_prices == {
            key: window.bars[-1].close for key, window in observation.features.items()
        }

    # bar0：尚未开仓的空仓快照仍记录收盘价与初始账户。
    first = result.snapshots[0]
    assert first.positions == ()
    assert first.mark_prices == {KEY: Decimal("100")}
    assert first.account.realized_equity == Decimal("100000")
    assert first.account.available_funds == Decimal("100000")
    assert first.account.monthly_limit == Decimal("6000")
    assert first.account.month_reserved_risk == Decimal("0")

    # bar1：多头 190 单位 @100.5，开仓费 190 尚未摊销，有利极值取自当根最高价。
    second = result.snapshots[1]
    assert len(second.positions) == 1
    lot = second.positions[0]
    assert isinstance(lot, LotReport)
    assert _lot_fields(lot) == (
        1,
        KEY,
        Direction.LONG,
        bars[1].ts,
        Decimal("100.5"),
        190,
        Decimal("90"),
        Decimal("90"),
        Decimal("115"),
    )
    assert lot.unamortized_open_fee == Decimal("190")
    assert second.account.realized_equity == Decimal("100000")
    assert second.account.available_funds == Decimal("80715")
    assert second.account.month_reserved_risk == Decimal("1995")
    assert second.mark_prices == {KEY: Decimal("104")}

    # bar2：部分平仓 30 单位后剩余 160，结转 30 开仓费后余额 160；止损尚未更新。
    third = result.snapshots[2]
    assert len(third.positions) == 1
    lot = third.positions[0]
    assert _lot_fields(lot) == (
        1,
        KEY,
        Direction.LONG,
        bars[1].ts,
        Decimal("100.5"),
        160,
        Decimal("90"),
        Decimal("90"),
        Decimal("115"),
    )
    assert lot.unamortized_open_fee == Decimal("160")
    assert third.account.realized_equity == Decimal("100150")
    assert third.account.available_funds == Decimal("83910")
    assert third.account.month_reserved_risk == Decimal("1680")
    assert third.mark_prices == {KEY: Decimal("108")}

    # bar3：上一根调止损在本根开始生效，快照中当前止损已更新、有利极值不变。
    fourth = result.snapshots[3]
    assert len(fourth.positions) == 1
    lot = fourth.positions[0]
    assert _lot_fields(lot) == (
        1,
        KEY,
        Direction.LONG,
        bars[1].ts,
        Decimal("100.5"),
        160,
        Decimal("90"),
        Decimal("96"),
        Decimal("115"),
    )
    assert lot.unamortized_open_fee == Decimal("160")
    assert fourth.account.month_reserved_risk == Decimal("720")
    assert fourth.mark_prices == {KEY: Decimal("107")}

    # bar4（最后一日）：全平后空仓，快照与最终 Observation 一致。
    last = result.snapshots[4]
    assert last.positions == ()
    assert last.account.realized_equity == Decimal("100950")
    assert last.account.available_funds == Decimal("100950")
    assert last.account.month_reserved_risk == Decimal("0")
    assert last.mark_prices == {KEY: Decimal("109")}
    assert result.final_observation.account == last.account
    assert result.final_observation.positions == ()

    # 报告视图不进入 Observation，也不扩展策略可见的 LotView 字段。
    assert policy.observations[1].positions[0].__class__ is LotView
    assert [field.name for field in dataclasses.fields(LotView)] == [
        "lot_id",
        "instrument_key",
        "direction",
        "entry_time",
        "entry_price",
        "remaining_qty",
        "initial_stop",
        "current_stop",
        "favorable_extreme",
    ]
    assert not hasattr(policy.observations[1].positions[0], "unamortized_open_fee")

    # 相同输入重复运行得到完全相同的快照。
    repeat = run(bars, ScriptedPolicy(policy.actions), specs=spec)
    assert repeat.snapshots == result.snapshots
    assert repeat.final_observation == result.final_observation


def test_snapshot_takes_month_reset_and_last_day_gap_stop() -> None:
    bars = [
        # 交易所本地（Asia/Shanghai）2026-01-29 / 01-30 / 01-31。
        make_bar(0, ts=datetime(2026, 1, 29, 1, 0, tzinfo=UTC),
                 open_=Decimal("100"), high=Decimal("100"), low=Decimal("100"),
                 close=Decimal("100")),
        make_bar(1, ts=datetime(2026, 1, 30, 1, 0, tzinfo=UTC),
                 open_=Decimal("100"), high=Decimal("101"), low=Decimal("99"),
                 close=Decimal("100")),
        make_bar(2, ts=datetime(2026, 1, 31, 1, 0, tzinfo=UTC),
                 open_=Decimal("98"), high=Decimal("99"), low=Decimal("97"),
                 close=Decimal("98")),
        # UTC 仍是 1 月 31 日，交易所本地已是 2026-02-01：月初重置。
        make_bar(3, ts=datetime(2026, 1, 31, 16, 30, tzinfo=UTC),
                 open_=Decimal("99"), high=Decimal("100"), low=Decimal("95"),
                 close=Decimal("97")),
        # 最后一日开盘 88 跳空穿过止损 90。
        make_bar(4, ts=datetime(2026, 2, 1, 1, 0, tzinfo=UTC),
                 open_=Decimal("88"), high=Decimal("92"), low=Decimal("87"),
                 close=Decimal("90")),
    ]
    spec = make_spec(min_trade_unit=1)
    policy = ScriptedPolicy(
        {
            0: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("90"))]),
            1: Action(closes=[Close(lot_id=1)]),
            2: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("90"))]),
            3: Action(),
        }
    )

    result = run(bars, policy, specs=spec)

    assert len(result.snapshots) == len(bars)
    for snapshot, observation in zip(
        result.snapshots[:-1], policy.observations, strict=True
    ):
        assert snapshot.as_of == observation.as_of
        assert snapshot.account == observation.account
        assert tuple(_lot_fields(lot) for lot in snapshot.positions) == tuple(
            _lot_fields(lot) for lot in observation.positions
        )

    # bar1：200 单位多头在场，收盘有利极值 101。
    assert len(result.snapshots[1].positions) == 1
    assert result.snapshots[1].positions[0].remaining_qty == 200
    assert result.snapshots[1].positions[0].favorable_extreme == Decimal("101")

    # bar2：平仓实现 1 月亏损 400，空仓快照保留月已实现亏损。
    january_close = result.snapshots[2]
    assert january_close.positions == ()
    assert january_close.account.realized_equity == Decimal("99600")
    assert january_close.account.available_funds == Decimal("99600")
    assert january_close.account.month_start_equity == Decimal("100000")
    assert january_close.account.monthly_limit == Decimal("6000")
    assert january_close.account.month_realized_loss == Decimal("400")
    assert january_close.account.month_reserved_risk == Decimal("0")
    assert january_close.mark_prices == {KEY: Decimal("98")}

    # bar3：月初重置先于开仓，快照反映重置后的月基准、月限以及新批次有利极值。
    february_open = result.snapshots[3]
    assert february_open.account.realized_equity == Decimal("99600")
    assert february_open.account.month_start_equity == Decimal("99600")
    assert february_open.account.monthly_limit == Decimal("5976")
    assert february_open.account.month_realized_loss == Decimal("0")
    assert february_open.account.month_reserved_risk == Decimal("1989")
    assert len(february_open.positions) == 1
    lot = february_open.positions[0]
    assert _lot_fields(lot) == (
        2,
        KEY,
        Direction.LONG,
        bars[3].ts,
        Decimal("99"),
        221,
        Decimal("90"),
        Decimal("90"),
        Decimal("100"),
    )
    assert lot.unamortized_open_fee == Decimal("0")
    assert february_open.mark_prices == {KEY: Decimal("97")}

    # bar4（最后一日）：开盘跳空止损已在形成快照前结算，快照为空仓且计入亏损。
    last = result.snapshots[4]
    assert last.positions == ()
    assert last.account.realized_equity == Decimal("97169")
    assert last.account.available_funds == Decimal("97169")
    assert last.account.month_start_equity == Decimal("99600")
    assert last.account.monthly_limit == Decimal("5976")
    assert last.account.month_realized_loss == Decimal("2431")
    assert last.account.month_reserved_risk == Decimal("0")
    assert last.mark_prices == {KEY: Decimal("90")}
    assert result.final_observation.account == last.account
    assert result.final_observation.positions == ()


def test_empty_position_snapshots_record_marks_on_every_session() -> None:
    bars = [
        make_bar(
            0, open_=Decimal("10"), high=Decimal("11"), low=Decimal("9"), close=Decimal("10")
        ),
        make_bar(
            1, open_=Decimal("11"), high=Decimal("12"), low=Decimal("10"), close=Decimal("11")
        ),
        make_bar(
            2, open_=Decimal("12"), high=Decimal("13"), low=Decimal("11"), close=Decimal("12")
        ),
    ]
    policy = ScriptedPolicy()

    result = run(bars, policy)

    assert len(result.snapshots) == 3
    assert [snapshot.as_of for snapshot in result.snapshots] == [bar.ts for bar in bars]
    assert [snapshot.positions for snapshot in result.snapshots] == [(), (), ()]
    assert [snapshot.mark_prices for snapshot in result.snapshots] == [
        {KEY: Decimal("10")},
        {KEY: Decimal("11")},
        {KEY: Decimal("12")},
    ]
    for snapshot in result.snapshots:
        assert snapshot.account.realized_equity == Decimal("100000")
        assert snapshot.account.available_funds == Decimal("100000")
        assert snapshot.account.month_reserved_risk == Decimal("0")
    # 最后一根不调用 Policy，但其快照仍然生成并与最终 Observation 一致。
    assert len(policy.observations) == 2
    assert result.final_observation.account == result.snapshots[-1].account


def test_multi_instrument_snapshot_marks_active_only_in_creation_order() -> None:
    key_a = "rb2410.XSGE"
    key_b = "ag2412.XSGE"
    t0 = datetime(2026, 1, 5, 1, 0, tzinfo=UTC)
    t1 = datetime(2026, 1, 6, 1, 0, tzinfo=UTC)
    bars_a = [
        make_bar(ts=t0, open_=Decimal("100"), high=Decimal("100"), low=Decimal("100"),
                 close=Decimal("100")),
        make_bar(ts=t1, open_=Decimal("100"), high=Decimal("102"), low=Decimal("99"),
                 close=Decimal("101")),
    ]
    bars_b = [
        make_bar(ts=t1, open_=Decimal("200"), high=Decimal("201"), low=Decimal("199"),
                 close=Decimal("200")),
    ]
    specs = {
        key_a: make_spec(key_a, min_trade_unit=1),
        key_b: make_spec(key_b, min_trade_unit=1),
    }
    policy = ScriptedPolicy(
        {
            0: Action(
                opens=[
                    Open(instrument_key=key_a, stop_price=Decimal("90")),
                    Open(instrument_key=key_a, stop_price=Decimal("92")),
                ]
            ),
        }
    )

    result = run({key_a: bars_a, key_b: bars_b}, policy, specs=specs)

    assert result.snapshots[0].mark_prices == {key_a: Decimal("100")}
    second = result.snapshots[1]
    assert second.mark_prices == {key_a: Decimal("101"), key_b: Decimal("200")}
    # 在场批次严格按创建顺序（lot_id 1、2），且两笔都来自晚间市前的活跃标的 A。
    assert [lot.lot_id for lot in second.positions] == [1, 2]
    assert [lot.instrument_key for lot in second.positions] == [key_a, key_a]
    assert [lot.remaining_qty for lot in second.positions] == [200, 250]
    assert result.final_observation.account == second.account
