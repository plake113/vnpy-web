"""内置冒烟多头策略测试（issue #45）。

用脚本化 ``Observation`` 与临时真实日线覆盖：

- 无持仓且有合法多头初始止损时发出一次 ``Open``；缺特征、数据不足（ATR14 不可用）
  或止损不合法（非正 / 不严格低于收盘价）时只等待；
- 有在场批次时只对已跨过至少一个会话的批次发出全量 ``Close``，刚成交的批次等待，
  且不在有持仓时重复开仓；
- 策略名称与版本常量可由运行上下文记录，通过既有 ``Policy`` 协议被服务调用；
- 冒烟策略经内存运行服务跑通真实日线 ``Open → 等待 → Close`` 完整生命周期，
  数据不足时全程等待。
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from app.domain.enums import Direction
from app.domain.smoke_strategy import (
    SMOKE_LONG_STRATEGY_ID,
    SMOKE_LONG_STRATEGY_VERSION,
    SmokeLongStrategy,
)
from app.domain.stop_loss import initial_stop_price
from app.domain.strategy import (
    AccountSnapshot,
    Action,
    Bar,
    Close,
    FeatureWindow,
    LotView,
    Observation,
    Open,
)
from app.services.backtest import (
    InstrumentMetadata,
    InstrumentSpecPreset,
    RunInput,
    run_daily_backtest,
)
from app.services.market_store import MarketStore
from tests.market_seed import write_daily_attributed

KEY = "600000.XSHG"
TZ = timezone(timedelta(hours=8))
BASE_TS = datetime(2026, 1, 5, 15, 0, tzinfo=TZ)


def make_bar(
    index: int = 0,
    *,
    open_price: str = "100",
    high: str = "102",
    low: str = "99",
    close: str = "100.5",
) -> Bar:
    return Bar(
        ts=BASE_TS + timedelta(days=index),
        open=Decimal(open_price),
        high=Decimal(high),
        low=Decimal(low),
        close=Decimal(close),
        volume=Decimal("1000"),
        amount=Decimal("100000"),
    )


def make_account() -> AccountSnapshot:
    return AccountSnapshot(
        initial_capital=Decimal("100000"),
        realized_equity=Decimal("100000"),
        available_funds=Decimal("100000"),
        month_start_equity=Decimal("100000"),
        monthly_limit=Decimal("6000"),
        month_realized_loss=Decimal("0"),
        month_reserved_risk=Decimal("0"),
    )


def make_lot(
    lot_id: int,
    *,
    entry_time: datetime,
    direction: Direction = Direction.LONG,
) -> LotView:
    return LotView(
        lot_id=lot_id,
        instrument_key=KEY,
        direction=direction,
        entry_time=entry_time,
        entry_price=Decimal("100"),
        remaining_qty=100,
        initial_stop=Decimal("95"),
        current_stop=Decimal("95"),
        favorable_extreme=Decimal("103"),
    )


def make_observation(
    *,
    as_of: datetime = BASE_TS,
    features: dict[str, FeatureWindow] | None = None,
    positions: tuple[LotView, ...] = (),
) -> Observation:
    return Observation(
        as_of=as_of,
        known_at=as_of,
        features=features if features is not None else {KEY: make_window()},
        account=make_account(),
        positions=positions,
    )


def make_window(
    *,
    bars: tuple[Bar, ...] | None = None,
    atr14: Decimal | None = Decimal("1"),
) -> FeatureWindow:
    return FeatureWindow(
        bars=(make_bar(),) if bars is None else bars,
        atr14=atr14,
    )


def make_strategy(
    *,
    instrument_key: object = KEY,
    price_tick: object = Decimal("0.01"),
) -> SmokeLongStrategy:
    return SmokeLongStrategy(
        instrument_key=instrument_key,  # type: ignore[arg-type]
        price_tick=price_tick,  # type: ignore[arg-type]
    )


# ------------------------------------------------------------------ 构造与身份


def test_strategy_requires_explicit_valid_key_and_price_tick() -> None:
    with pytest.raises(TypeError):
        SmokeLongStrategy()  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        SmokeLongStrategy(KEY)  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        SmokeLongStrategy(price_tick=Decimal("0.01"))  # type: ignore[call-arg]

    with pytest.raises(ValueError, match="instrument_key"):
        make_strategy(instrument_key="")
    with pytest.raises(ValueError, match="instrument_key"):
        make_strategy(instrument_key="600000")
    with pytest.raises(ValueError, match="instrument_key"):
        make_strategy(instrument_key=123)

    for tick in (
        Decimal("0"),
        Decimal("-0.01"),
        Decimal("NaN"),
        Decimal("Infinity"),
        0.01,
        "0.01",
        True,
    ):
        with pytest.raises(ValueError, match="price_tick"):
            make_strategy(price_tick=tick)


def test_strategy_identity_constants_are_exposed() -> None:
    strategy = make_strategy()

    assert SMOKE_LONG_STRATEGY_ID == "smoke-long"
    assert SMOKE_LONG_STRATEGY_VERSION == "1"
    assert strategy.strategy_id == SMOKE_LONG_STRATEGY_ID
    assert strategy.strategy_version == SMOKE_LONG_STRATEGY_VERSION


# ------------------------------------------------------------------ 开仓与等待


def test_opens_long_when_valid_initial_stop_is_available() -> None:
    window = make_window(
        bars=(
            make_bar(0, high="101", low="99", close="100"),
            make_bar(1, high="100", low="97", close="99"),
            make_bar(2, high="101", low="100", close="100.5"),
        ),
        atr14=Decimal("1.5"),
    )
    strategy = make_strategy(price_tick=Decimal("0.1"))
    observation = make_observation(features={KEY: window})

    action = strategy(observation)

    expected_stop = initial_stop_price(
        window,
        direction=Direction.LONG,
        reference_price=Decimal("100.5"),
        price_tick=Decimal("0.1"),
    )
    assert expected_stop is not None
    assert expected_stop < Decimal("100.5")
    assert action == Action(opens=(Open(KEY, expected_stop),))
    assert action.closes == ()
    assert action.stop_updates == ()
    # 确定性：同一 Observation 重复调用结果完全相同。
    assert strategy(observation) == action


def test_waits_when_feature_window_missing_or_empty() -> None:
    strategy = make_strategy()

    assert strategy(make_observation(features={})) == Action()
    assert strategy(make_observation(features={"other.XSHG": make_window()})) == Action()
    assert strategy(make_observation(features={KEY: make_window(bars=())})) == Action()


def test_waits_when_atr14_is_insufficient_or_unusable() -> None:
    strategy = make_strategy()

    for atr14 in (
        None,
        Decimal("NaN"),
        Decimal("Infinity"),
        Decimal("-1"),
    ):
        observation = make_observation(features={KEY: make_window(atr14=atr14)})
        assert strategy(observation) == Action()


def test_waits_when_stop_is_not_strictly_below_close_or_not_positive() -> None:
    # ATR14 为 0 且无分形时兜底止损等于收盘价，不构成合法多头止损。
    equal_stop_window = make_window(
        bars=(make_bar(0, high="101", low="99", close="100"),),
        atr14=Decimal("0"),
    )
    assert (
        make_strategy(price_tick=Decimal("1"))(
            make_observation(features={KEY: equal_stop_window})
        )
        == Action()
    )

    # 兜底价向下取整后不为正，helper 返回 None，策略只等待。
    non_positive_window = make_window(
        bars=(make_bar(0, open_price="0.8", high="0.9", low="0.7", close="0.7"),),
        atr14=Decimal("0.5"),
    )
    assert (
        make_strategy(price_tick=Decimal("1"))(
            make_observation(features={KEY: non_positive_window})
        )
        == Action()
    )


# ------------------------------------------------------------------ 平仓与批次生命周期


def test_closes_only_lots_that_crossed_at_least_one_session() -> None:
    strategy = make_strategy()
    as_of = BASE_TS + timedelta(days=2)
    old_lot = make_lot(1, entry_time=BASE_TS)
    fresh_lot = make_lot(2, entry_time=as_of)
    observation = make_observation(
        as_of=as_of,
        positions=(old_lot, fresh_lot),
    )

    action = strategy(observation)

    assert action == Action(closes=(Close(lot_id=1),))
    assert action.closes[0].close_fraction == Decimal("1")
    assert action.opens == ()
    assert action.stop_updates == ()


def test_closes_every_elapsed_lot_in_position_order() -> None:
    strategy = make_strategy()
    as_of = BASE_TS + timedelta(days=3)
    lots = (
        make_lot(4, entry_time=BASE_TS),
        make_lot(7, entry_time=BASE_TS + timedelta(days=1)),
    )

    action = strategy(make_observation(as_of=as_of, positions=lots))

    assert action == Action(closes=(Close(lot_id=4), Close(lot_id=7)))
    assert [close.close_fraction for close in action.closes] == [
        Decimal("1"),
        Decimal("1"),
    ]


def test_fresh_position_waits_and_never_opens_again() -> None:
    strategy = make_strategy()
    as_of = BASE_TS + timedelta(days=1)
    fresh_lot = make_lot(1, entry_time=as_of)
    # 即使特征窗口能给出合法止损，有在场批次时也不重复开仓。
    observation = make_observation(
        as_of=as_of,
        positions=(fresh_lot,),
    )

    assert strategy(observation) == Action()


# ------------------------------------------------------------------ 真实日线服务链路


def close_naive(day: int) -> datetime:
    return datetime(2024, 1, day, 7, 0)


def close_utc(day: int) -> datetime:
    return datetime(2024, 1, day, 7, 0, tzinfo=UTC)


def write_daily_fixture(root: Path, sessions: int) -> None:
    """写参考指数与候选品种各 ``sessions`` 天的温和上涨日线。"""
    rows: list[tuple[Any, ...]] = []
    for index in range(sessions):
        day = index + 1
        rows.append(
            (
                "XSHG",
                "000300",
                close_naive(day),
                10.0,
                10.2,
                9.9,
                10.1,
                100,
                1010.0,
                3,
            )
        )
        open_price = 10.0 + 0.1 * index
        high_price = open_price + 0.3
        low_price = open_price - 0.2
        close_price = open_price + 0.1
        rows.append(
            (
                "XSHG",
                "600000",
                close_naive(day),
                open_price,
                high_price,
                low_price,
                close_price,
                500,
                close_price * 500,
                3,
            )
        )
    write_daily_attributed(root, rows)


def make_input(
    strategy: SmokeLongStrategy,
    *,
    end_date: date,
) -> RunInput:
    return RunInput(
        instrument_key=KEY,
        start_date=date(2024, 1, 1),
        end_date=end_date,
        initial_capital=Decimal("100000"),
        lookback_bars=15,
        risk_free_rate_annual=Decimal("0.015"),
        spec_preset=InstrumentSpecPreset(
            price_tick=None,
            min_trade_unit=100,
            slippage=Decimal("0.001"),
            fee_per_unit=Decimal("0.0003"),
        ),
        policy=strategy,
        strategy_id=SMOKE_LONG_STRATEGY_ID,
        strategy_version=SMOKE_LONG_STRATEGY_VERSION,
        metadata=InstrumentMetadata(tick_size=Decimal("0.01"), lot_size=None),
    )


def test_smoke_strategy_runs_real_daily_open_wait_close_lifecycle(
    tmp_path: Path,
) -> None:
    root = tmp_path / "market"
    write_daily_fixture(root, sessions=18)
    store = MarketStore(root)
    strategy = SmokeLongStrategy(KEY, Decimal("0.01"))
    try:
        result = run_daily_backtest(
            store,
            make_input(strategy, end_date=date(2024, 1, 18)),
        )
    finally:
        store.close()

    # 运行身份由显式上下文记录，策略仍是既有 Policy 实现。
    assert result.context.policy is strategy
    assert result.context.strategy_id == SMOKE_LONG_STRATEGY_ID
    assert result.context.strategy_version == SMOKE_LONG_STRATEGY_VERSION
    assert callable(strategy)

    sessions = [close_utc(day) for day in range(1, 19)]
    # ATR14 在第 15 根（索引 14）才可用：当日决策开仓 → 下一根成交；
    # 成交当根观察止损等待一个会话 → 再下一根决策全平 → 最后一日成交。
    assert [event.kind for event in result.execution_ledger] == ["open", "close"]
    assert [event.session_ts for event in result.execution_ledger] == [
        sessions[15],
        sessions[17],
    ]
    open_event, close_event = result.execution_ledger
    assert open_event.instrument_key == KEY
    assert open_event.lot_id == close_event.lot_id == 1
    assert close_event.qty == open_event.qty
    assert close_event.qty is not None and close_event.qty % 100 == 0
    assert open_event.price is not None and close_event.price is not None
    assert open_event.price > 0 and close_event.price > 0
    # 期末已全平，只有一笔平仓交易，入场/出场会话与成交账本一致。
    assert result.final_observation.positions == ()
    assert len(result.trades) == 1
    trade = result.trades[0]
    assert trade.lot_id == 1
    assert trade.entry_time == sessions[15]
    assert trade.exit_time == sessions[17]
    assert trade.holding_sessions == 2


def test_smoke_strategy_waits_through_entire_run_without_atr14(
    tmp_path: Path,
) -> None:
    root = tmp_path / "market"
    write_daily_fixture(root, sessions=4)
    store = MarketStore(root)
    try:
        result = run_daily_backtest(
            store,
            make_input(
                SmokeLongStrategy(KEY, Decimal("0.01")),
                end_date=date(2024, 1, 4),
            ),
        )
    finally:
        store.close()

    assert result.context.strategy_id == SMOKE_LONG_STRATEGY_ID
    assert result.execution_ledger == ()
    assert result.trades == ()
    assert len(result.snapshots) == 4
    assert result.final_observation.positions == ()
