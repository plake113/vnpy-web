"""真实日线适配与参考交易日历测试（issue #41）。

全部用临时 Parquet 行情夹具（``tests.market_seed``）验证，不访问或修改正式行情库：

- ``BarData`` → V2 ``Bar`` 的 Decimal 转换、aware UTC 收盘时刻原样保留、V2 契约校验；
- 空数据、非法价格/量额、重复与逆序时间、非日线周期的明确拒绝；
- 参考指数 ``000300.XSHG`` 构造交易日历，候选品种数据不参与日历生成。
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from app.domain.enums import Exchange, Interval
from app.domain.market import BarData
from app.domain.strategy import Bar
from app.services.backtest.daily import (
    REFERENCE_CALENDAR_INSTRUMENT_KEY,
    adapt_daily_bar,
    adapt_daily_bars,
    load_daily_bars,
    load_reference_calendar,
    reference_calendar_from_bars,
)
from app.services.market_store import MarketStore
from tests.market_seed import write_daily

REF_KEY = REFERENCE_CALENDAR_INSTRUMENT_KEY
CANDIDATE_KEY = "600000.XSHG"


def close_utc(day: int) -> datetime:
    """交易日 15:00 上海收盘 = 07:00 UTC（aware）。"""
    return datetime(2024, 1, day, 7, 0, tzinfo=UTC)


def close_naive(day: int) -> datetime:
    """Parquet 里的 naive UTC 墙钟收盘时刻。"""
    return datetime(2024, 1, day, 7, 0)


def daily_row(
    mic: str,
    symbol: str,
    day: int,
    *,
    open_price: float = 10.05,
    high_price: float = 10.25,
    low_price: float = 9.95,
    close_price: float = 10.15,
    volume: int = 300,
    amount: float = 3045.75,
    bar_count: int = 3,
) -> tuple[Any, ...]:
    return (
        mic,
        symbol,
        close_naive(day),
        open_price,
        high_price,
        low_price,
        close_price,
        volume,
        amount,
        bar_count,
    )


def make_bar_data(**overrides: Any) -> BarData:
    values: dict[str, Any] = {
        "gateway_name": "",
        "symbol": "600000",
        "exchange": Exchange.XSHG,
        "datetime": close_utc(2),
        "interval": Interval.DAILY,
        "volume": 300,
        "turnover": 3045.75,
        "open_interest": 0.0,
        "open_price": 10.05,
        "high_price": 10.25,
        "low_price": 9.95,
        "close_price": 10.15,
    }
    values.update(overrides)
    return BarData(**values)


def make_market_store(root: Path) -> MarketStore:
    rows: list[tuple[Any, ...]] = []
    for day in (2, 3, 4):
        rows.append(daily_row("XSHG", "000300", day))
    # 候选品种在参考日历之外多一个交易日（1 月 5 日），不得进入日历。
    for day in (2, 3, 5):
        rows.append(
            daily_row(
                "XSHG",
                "600000",
                day,
                open_price=11.0,
                high_price=11.5,
                low_price=10.8,
                close_price=11.2,
                volume=500,
                amount=5600.0,
            )
        )
    write_daily(root, rows)
    return MarketStore(root)


@pytest.fixture
def store(tmp_path: Path) -> MarketStore:
    instance = make_market_store(tmp_path)
    try:
        yield instance
    finally:
        instance.close()


# ------------------------------------------------------------------ 单根适配


def test_adapt_daily_bar_converts_decimals_and_preserves_utc_ts() -> None:
    ts = close_utc(2)
    raw = make_bar_data(datetime=ts)

    bar = adapt_daily_bar(raw)

    assert isinstance(bar, Bar)
    assert bar.ts == ts
    assert bar.ts is ts
    assert bar.ts.tzinfo is UTC
    assert bar.open == Decimal("10.05")
    assert bar.high == Decimal("10.25")
    assert bar.low == Decimal("9.95")
    assert bar.close == Decimal("10.15")
    assert bar.volume == Decimal("300")
    assert bar.amount == Decimal("3045.75")
    assert isinstance(bar.open, Decimal)
    assert isinstance(bar.volume, Decimal)
    assert isinstance(bar.amount, Decimal)
    # V2 契约不含交易资格字段，适配不推断可交易性。
    assert not hasattr(bar, "buyable")
    assert not hasattr(bar, "sellable")


def test_adapt_daily_bar_accepts_missing_interval_and_zero_volume_amount() -> None:
    raw = make_bar_data(interval=None, volume=0, turnover=0.0)

    bar = adapt_daily_bar(raw)

    assert bar.volume == Decimal("0")
    assert bar.amount == Decimal("0")


def test_adapt_daily_bar_accepts_non_utc_aware_without_shifting() -> None:
    from datetime import timedelta, timezone

    local_ts = datetime(2024, 1, 2, 15, 0, tzinfo=timezone(timedelta(hours=8)))
    bar = adapt_daily_bar(make_bar_data(datetime=local_ts))

    # 原样保留时刻与偏移，不做时区换算或加减时间。
    assert bar.ts is local_ts
    assert bar.ts.utcoffset() == timedelta(hours=8)


@pytest.mark.parametrize(
    "overrides",
    [
        {"interval": Interval.MINUTE},
        {"datetime": datetime(2024, 1, 2, 7, 0)},
        {"open_price": 0.0},
        {"high_price": -1.0},
        {"low_price": float("nan")},
        {"close_price": float("inf")},
        {"volume": -1},
        {"turnover": -0.01},
        {"turnover": float("nan")},
    ],
)
def test_adapt_daily_bar_rejects_invalid_contract(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        adapt_daily_bar(make_bar_data(**overrides))


@pytest.mark.parametrize(
    "overrides",
    [
        {"open_price": 10.3},
        {"open_price": 9.9},
        {"close_price": 10.3},
        {"close_price": 9.9},
        {"high_price": 9.9, "low_price": 10.0},
        {
            "high_price": 10.0,
            "low_price": 10.0,
            "open_price": 10.0,
            "close_price": 10.1,
        },
    ],
)
def test_adapt_daily_bar_rejects_invalid_ohlc_relationship(
    overrides: dict[str, Any],
) -> None:
    raw = make_bar_data(**overrides)

    with pytest.raises(ValueError) as excinfo:
        adapt_daily_bar(raw)

    message = str(excinfo.value)
    assert "OHLC 价格关系非法" in message
    assert CANDIDATE_KEY in message
    assert "bar_data" in message
    assert close_utc(2).isoformat() in message
    assert "open=" in message and "high=" in message
    assert "low=" in message and "close=" in message


@pytest.mark.parametrize(
    "prices",
    [
        (10.0, 10.0, 10.0, 10.0),
        (10.0, 10.5, 10.0, 10.5),
        (10.5, 10.5, 10.0, 10.0),
    ],
)
def test_adapt_daily_bar_accepts_legal_boundary_ohlc(
    prices: tuple[float, float, float, float],
) -> None:
    open_price, high_price, low_price, close_price = prices

    bar = adapt_daily_bar(
        make_bar_data(
            open_price=open_price,
            high_price=high_price,
            low_price=low_price,
            close_price=close_price,
        )
    )

    assert bar.open == Decimal(str(open_price))
    assert bar.high == Decimal(str(high_price))
    assert bar.low == Decimal(str(low_price))
    assert bar.close == Decimal(str(close_price))


# ------------------------------------------------------------------ 序列适配


def test_adapt_daily_bars_checks_increasing_time_and_instrument() -> None:
    first = make_bar_data(datetime=close_utc(2))
    second = make_bar_data(datetime=close_utc(3))

    bars = adapt_daily_bars([first, second], instrument_key=CANDIDATE_KEY)

    assert [bar.ts for bar in bars] == [close_utc(2), close_utc(3)]
    assert all(isinstance(bar, Bar) for bar in bars)
    assert bars[0].ts is first.datetime


def test_adapt_daily_bars_rejects_empty_sequence() -> None:
    with pytest.raises(ValueError):
        adapt_daily_bars([])


def test_adapt_daily_bars_rejects_duplicate_time() -> None:
    first = make_bar_data(datetime=close_utc(2))
    duplicate = make_bar_data(datetime=close_utc(2))

    with pytest.raises(ValueError, match="重复"):
        adapt_daily_bars([first, duplicate])


def test_adapt_daily_bars_rejects_descending_time() -> None:
    later = make_bar_data(datetime=close_utc(3))
    earlier = make_bar_data(datetime=close_utc(2))

    with pytest.raises(ValueError, match="严格递增"):
        adapt_daily_bars([later, earlier])


def test_adapt_daily_bars_rejects_instrument_mismatch() -> None:
    raw = make_bar_data()

    with pytest.raises(ValueError, match="不一致"):
        adapt_daily_bars([raw], instrument_key="000001.XSHE")


def test_adapt_daily_bars_reports_row_context_for_invalid_ohlc() -> None:
    first = make_bar_data(datetime=close_utc(2))
    bad = make_bar_data(datetime=close_utc(3), close_price=12.0)

    with pytest.raises(ValueError) as excinfo:
        adapt_daily_bars([first, bad], instrument_key=CANDIDATE_KEY)

    message = str(excinfo.value)
    assert "bar_data[1]" in message
    assert CANDIDATE_KEY in message
    assert close_utc(3).isoformat() in message
    assert "OHLC 价格关系非法" in message
    assert "close" in message and "high" in message
    assert "close=Decimal('12" in message
    assert "high=Decimal('10.25')" in message
    assert "low=Decimal('9.95')" in message
    assert "open=Decimal('10.05')" in message


def test_load_daily_bars_rejects_invalid_ohlc_from_parquet(tmp_path: Path) -> None:
    root = tmp_path / "bad-ohlc"
    rows = [daily_row("XSHG", "000300", day) for day in (2, 3, 4)]
    rows.extend(
        [
            daily_row("XSHG", "600000", 2),
            daily_row("XSHG", "600000", 3, open_price=10.05, high_price=10.25,
                      low_price=9.95, close_price=10.9),
        ]
    )
    write_daily(root, rows)
    bad_store = MarketStore(root)
    try:
        with pytest.raises(ValueError) as excinfo:
            load_daily_bars(bad_store, CANDIDATE_KEY, close_utc(1), close_utc(6))
    finally:
        bad_store.close()

    message = str(excinfo.value)
    assert CANDIDATE_KEY in message
    assert "bar_data[1]" in message
    assert close_utc(3).isoformat() in message
    assert "OHLC 价格关系非法" in message
    assert "close=Decimal('10.9')" in message
    assert "high=Decimal('10.25')" in message


# ------------------------------------------------------------------ 行情库读取


def test_load_daily_bars_reads_and_adapts_from_parquet(store: MarketStore) -> None:
    bars = load_daily_bars(
        store, CANDIDATE_KEY, close_utc(1), close_utc(6)
    )

    assert len(bars) == 3
    assert [bar.ts for bar in bars] == [close_utc(2), close_utc(3), close_utc(5)]
    assert all(bar.ts.tzinfo is UTC for bar in bars)
    assert bars[0].open == Decimal("11")
    assert bars[0].high == Decimal("11.5")
    assert bars[0].low == Decimal("10.8")
    assert bars[0].close == Decimal("11.2")
    assert bars[0].volume == Decimal("500")
    assert bars[0].amount == Decimal("5600")


def test_load_daily_bars_respects_half_open_range(store: MarketStore) -> None:
    bars = load_daily_bars(store, CANDIDATE_KEY, close_utc(2), close_utc(4))

    assert [bar.ts for bar in bars] == [close_utc(2), close_utc(3)]


def test_load_daily_bars_rejects_empty_query_result(store: MarketStore) -> None:
    with pytest.raises(ValueError, match="没有"):
        load_daily_bars(store, CANDIDATE_KEY, close_utc(10), close_utc(11))


def test_load_daily_bars_rejects_naive_bounds_and_invalid_key(store: MarketStore) -> None:
    with pytest.raises(ValueError):
        load_daily_bars(store, CANDIDATE_KEY, close_naive(1), close_utc(6))
    with pytest.raises(ValueError):
        load_daily_bars(store, CANDIDATE_KEY, close_utc(6), close_utc(1))
    with pytest.raises(ValueError):
        load_daily_bars(store, "not-a-key", close_utc(1), close_utc(6))


# ------------------------------------------------------------------ 参考日历


def test_load_reference_calendar_uses_reference_index_only(store: MarketStore) -> None:
    calendar = load_reference_calendar(store, close_utc(1), close_utc(6))

    assert calendar.sessions == (close_utc(2), close_utc(3), close_utc(4))
    assert list(calendar.sessions) == sorted(calendar.sessions)
    assert len(set(calendar.sessions)) == len(calendar.sessions)
    assert all(moment.tzinfo is UTC for moment in calendar.sessions)
    # 候选品种 1 月 5 日有 bar，但参考指数没有，不能进入日历。
    assert close_utc(5) not in calendar.sessions


def test_reference_calendar_from_bars_rejects_candidate_data() -> None:
    candidate_bar = make_bar_data(symbol="600000", exchange=Exchange.XSHG)

    with pytest.raises(ValueError, match="参考指数"):
        reference_calendar_from_bars([candidate_bar])


def test_reference_calendar_from_bars_rejects_empty_duplicate_and_naive() -> None:
    ref = make_bar_data(symbol="000300", exchange=Exchange.XSHG)

    with pytest.raises(ValueError):
        reference_calendar_from_bars([])
    with pytest.raises(ValueError, match="重复"):
        reference_calendar_from_bars([ref, ref])
    with pytest.raises(ValueError):
        reference_calendar_from_bars(
            [make_bar_data(symbol="000300", exchange=Exchange.XSHG,
                           datetime=close_naive(2))]
        )


def test_load_reference_calendar_rejects_empty_and_duplicate_rows(tmp_path: Path) -> None:
    empty_store = make_market_store(tmp_path / "empty")
    try:
        with pytest.raises(ValueError, match="没有日线"):
            load_reference_calendar(empty_store, close_utc(10), close_utc(11))
    finally:
        empty_store.close()

    dup_root = tmp_path / "dup"
    write_daily(
        dup_root,
        [
            daily_row("XSHG", "000300", 2),
            daily_row("XSHG", "000300", 2),
            daily_row("XSHG", "000300", 3),
        ],
    )
    dup_store = MarketStore(dup_root)
    try:
        with pytest.raises(ValueError, match="重复"):
            load_reference_calendar(dup_store, close_utc(1), close_utc(6))
    finally:
        dup_store.close()
