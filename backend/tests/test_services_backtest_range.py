"""运行区间与日线完整性测试（issue #42）。

验证运行期传入的 ``instrument_key`` 与 Asia/Shanghai 本地起止交易日如何变成经过
校验的真实输入：

- 起止日按交易所本地日期解释、两端包含，且必须属于参考交易日历；
- 非法代码、空/反向区间、非交易日端点、区间无数据均清晰报错；
- 候选品种从首个有效会话到运行结束逐会话对齐参考日历，缺行、重复、多余时刻、
  非会话日 bar 全部在推进任何状态前拒绝；
- 不补行、不缩区间、不换标的、不施加任何筛选标准。

全部使用临时 Parquet 行情夹具（``tests.market_seed``），不访问正式行情库。
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from app.domain.environment import TradingCalendar
from app.domain.strategy import Bar
from app.services.backtest.daily_range import (
    RUN_TIMEZONE_NAME,
    DailyDateRange,
    ValidatedDailyInput,
    load_validated_daily_input,
    resolve_date_range,
    validate_candidate_bars,
)
from app.services.market_store import MarketStore
from tests.market_seed import write_daily_attributed

REF_KEY = "000300.XSHG"
CANDIDATE_KEY = "600000.XSHG"
SH = timezone(timedelta(hours=8))


def close_utc(day: int) -> datetime:
    """交易日 15:00 上海收盘 = 07:00 UTC（aware）。"""
    return datetime(2024, 1, day, 7, 0, tzinfo=UTC)


def close_naive(day: int) -> datetime:
    return datetime(2024, 1, day, 7, 0)


def daily_row(
    mic: str,
    symbol: str,
    moment: datetime,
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
        moment,
        open_price,
        high_price,
        low_price,
        close_price,
        volume,
        amount,
        bar_count,
    )


def make_store(
    root: Path,
    *,
    reference_days: tuple[int, ...] = (2, 3, 4),
    candidate_days: tuple[int, ...] = (2, 3, 4),
    candidate_extra_moments: tuple[datetime, ...] = (),
) -> MarketStore:
    rows: list[tuple[Any, ...]] = []
    for day in reference_days:
        rows.append(daily_row("XSHG", "000300", close_naive(day)))
    for day in candidate_days:
        rows.append(
            daily_row(
                "XSHG",
                "600000",
                close_naive(day),
                open_price=11.0,
                high_price=11.5,
                low_price=10.8,
                close_price=11.2,
                volume=500,
                amount=5600.0,
            )
        )
    for moment in candidate_extra_moments:
        rows.append(
            daily_row(
                "XSHG",
                "600000",
                moment,
                open_price=11.0,
                high_price=11.5,
                low_price=10.8,
                close_price=11.2,
                volume=500,
                amount=5600.0,
            )
        )
    write_daily_attributed(root, rows)
    return MarketStore(root)


def calendar_of(*moments: datetime) -> TradingCalendar:
    return TradingCalendar(tuple(moments))


def make_bar(ts: datetime, close: str = "11.2") -> Bar:
    price = Decimal(close)
    return Bar(
        ts=ts,
        open=price,
        high=price,
        low=price,
        close=price,
        volume=Decimal("500"),
        amount=Decimal("5600"),
    )


# ------------------------------------------------------------------ 本地日期区间解析


def test_resolve_date_range_uses_local_dates_and_inclusive_endpoints() -> None:
    calendar = calendar_of(close_utc(2), close_utc(3), close_utc(4))

    selected = resolve_date_range(calendar, date(2024, 1, 3), date(2024, 1, 4))

    assert isinstance(selected, DailyDateRange)
    assert selected.start_date == date(2024, 1, 3)
    assert selected.end_date == date(2024, 1, 4)
    assert selected.sessions == (close_utc(3), close_utc(4))
    assert selected.calendar.sessions == selected.sessions
    # 两端相等时是合法的单日区间。
    single = resolve_date_range(calendar, date(2024, 1, 2), date(2024, 1, 2))
    assert single.sessions == (close_utc(2),)


def test_resolve_date_range_interprets_sessions_in_asia_shanghai_local_date() -> None:
    assert RUN_TIMEZONE_NAME == "Asia/Shanghai"
    # 2024-01-02 16:30 UTC = 2024-01-03 00:30 Asia/Shanghai，属于本地 1 月 3 日。
    boundary = datetime(2024, 1, 2, 16, 30, tzinfo=UTC)
    calendar = calendar_of(boundary)

    assert resolve_date_range(calendar, date(2024, 1, 3), date(2024, 1, 3)).sessions == (
        boundary,
    )
    with pytest.raises(ValueError, match="1 月 2 日|2024-01-02"):
        resolve_date_range(calendar, date(2024, 1, 2), date(2024, 1, 2))


def test_resolve_date_range_filters_full_reference_calendar_to_requested_range() -> None:
    calendar = calendar_of(close_utc(1), close_utc(2), close_utc(3), close_utc(5))

    selected = resolve_date_range(calendar, date(2024, 1, 2), date(2024, 1, 3))

    assert selected.sessions == (close_utc(2), close_utc(3))


@pytest.mark.parametrize(
    ("start_date", "end_date"),
    [
        (date(2024, 1, 4), date(2024, 1, 2)),
        (date(2024, 1, 5), date(2024, 1, 2)),
    ],
)
def test_resolve_date_range_rejects_reversed_or_empty_range(
    start_date: date, end_date: date
) -> None:
    calendar = calendar_of(close_utc(2), close_utc(3), close_utc(4))

    with pytest.raises(ValueError, match="不能晚于|反向|空"):
        resolve_date_range(calendar, start_date, end_date)


def test_resolve_date_range_rejects_non_session_endpoints() -> None:
    calendar = calendar_of(close_utc(2), close_utc(3), close_utc(4))

    with pytest.raises(ValueError, match="起始交易日.*不是.*交易日"):
        resolve_date_range(calendar, date(2024, 1, 1), date(2024, 1, 3))
    with pytest.raises(ValueError, match="结束交易日.*不是.*交易日"):
        resolve_date_range(calendar, date(2024, 1, 2), date(2024, 1, 5))
    # 区间内部可以有非交易日（周末/节假日），只要两端是交易日即可。
    weekend_gap = calendar_of(close_utc(2), close_utc(5))
    assert resolve_date_range(weekend_gap, date(2024, 1, 2), date(2024, 1, 5)).sessions == (
        close_utc(2),
        close_utc(5),
    )


@pytest.mark.parametrize(
    ("start_date", "end_date"),
    [
        (datetime(2024, 1, 2, 0, 0), date(2024, 1, 3)),
        (date(2024, 1, 2), "2024-01-03"),
    ],
)
def test_resolve_date_range_rejects_non_date_inputs(
    start_date: Any, end_date: Any
) -> None:
    calendar = calendar_of(close_utc(2), close_utc(3))

    with pytest.raises(ValueError, match="必须是 date|必须是日期"):
        resolve_date_range(calendar, start_date, end_date)


def test_resolve_date_range_rejects_non_calendar() -> None:
    with pytest.raises(ValueError, match="TradingCalendar"):
        resolve_date_range((close_utc(2),), date(2024, 1, 2), date(2024, 1, 2))  # type: ignore[arg-type]


# ------------------------------------------------------------------ 候选日线对齐


def test_validate_candidate_bars_accepts_full_alignment_and_late_listing() -> None:
    calendar = calendar_of(close_utc(2), close_utc(3), close_utc(4))

    full = [make_bar(close_utc(2)), make_bar(close_utc(3)), make_bar(close_utc(4))]
    validated = validate_candidate_bars(CANDIDATE_KEY, full, calendar)
    assert validated == tuple(full)
    assert isinstance(validated, tuple)

    # 候选品种首个有效会话之前允许没有 bar（晚上市）：1 月 3 日起对齐到日历结束。
    late = [make_bar(close_utc(3)), make_bar(close_utc(4))]
    assert validate_candidate_bars(CANDIDATE_KEY, late, calendar) == tuple(late)

    # 单日区间只有一根且与日历对齐。
    single_calendar = calendar_of(close_utc(3))
    assert validate_candidate_bars(
        CANDIDATE_KEY, [make_bar(close_utc(3))], single_calendar
    ) == (make_bar(close_utc(3)),)


def test_validate_candidate_bars_rejects_missing_middle_and_trailing_sessions() -> None:
    calendar = calendar_of(close_utc(2), close_utc(3), close_utc(4))

    with pytest.raises(ValueError, match="缺少.*2024-01-03"):
        validate_candidate_bars(
            CANDIDATE_KEY,
            [make_bar(close_utc(2)), make_bar(close_utc(4))],
            calendar,
        )
    with pytest.raises(ValueError, match="缺少.*2024-01-04"):
        validate_candidate_bars(
            CANDIDATE_KEY,
            [make_bar(close_utc(2)), make_bar(close_utc(3))],
            calendar,
        )
    with pytest.raises(ValueError, match="缺少.*2024-01-04"):
        validate_candidate_bars(
            CANDIDATE_KEY,
            [make_bar(close_utc(3))],
            calendar,
        )


def test_validate_candidate_bars_rejects_duplicate_and_descending_times() -> None:
    calendar = calendar_of(close_utc(2), close_utc(3))

    with pytest.raises(ValueError, match="重复"):
        validate_candidate_bars(
            CANDIDATE_KEY,
            [make_bar(close_utc(2)), make_bar(close_utc(2))],
            calendar,
        )
    with pytest.raises(ValueError, match="严格递增"):
        validate_candidate_bars(
            CANDIDATE_KEY,
            [make_bar(close_utc(3)), make_bar(close_utc(2))],
            calendar,
        )


def test_validate_candidate_bars_rejects_extra_and_non_session_timestamps() -> None:
    calendar = calendar_of(close_utc(2), close_utc(3))

    # 日历结束后仍有多余 bar。
    with pytest.raises(ValueError, match="不在.*交易日历|非会话日"):
        validate_candidate_bars(
            CANDIDATE_KEY,
            [make_bar(close_utc(2)), make_bar(close_utc(3)), make_bar(close_utc(4))],
            calendar,
        )
    # 非会话日的多余时刻（同一天但不在收盘时刻）。
    off_time = datetime(2024, 1, 2, 8, 0, tzinfo=UTC)
    with pytest.raises(ValueError, match="不在.*交易日历|非会话日|多余时刻"):
        validate_candidate_bars(
            CANDIDATE_KEY,
            [make_bar(close_utc(2)), make_bar(off_time), make_bar(close_utc(3))],
            calendar,
        )
    # 非会话日 bar（1 月 3 日不在日历中）。
    with pytest.raises(ValueError, match="不在.*交易日历|非会话日"):
        validate_candidate_bars(
            CANDIDATE_KEY,
            [make_bar(close_utc(2)), make_bar(close_utc(3))],
            calendar_of(close_utc(2)),
        )


def test_validate_candidate_bars_rejects_empty_bars_and_invalid_inputs() -> None:
    calendar = calendar_of(close_utc(2), close_utc(3))

    with pytest.raises(ValueError, match="没有真实日线"):
        validate_candidate_bars(CANDIDATE_KEY, [], calendar)
    with pytest.raises(ValueError):
        validate_candidate_bars("not-a-key", [make_bar(close_utc(2))], calendar)
    with pytest.raises(ValueError, match="Bar"):
        validate_candidate_bars(CANDIDATE_KEY, ["not-a-bar"], calendar)  # type: ignore[list-item]
    with pytest.raises(ValueError, match="带时区"):
        validate_candidate_bars(
            CANDIDATE_KEY,
            [make_bar(datetime(2024, 1, 2, 7, 0))],
            calendar,
        )
    with pytest.raises(ValueError, match="TradingCalendar"):
        validate_candidate_bars(
            CANDIDATE_KEY,
            [make_bar(close_utc(2))],
            (close_utc(2),),  # type: ignore[arg-type]
        )


# ------------------------------------------------------------------ 行情库编排入口


@pytest.fixture
def store(tmp_path: Path) -> MarketStore:
    instance = make_store(
        tmp_path,
        # 候选品种在参考日历之外还有 1 月 5 日数据，选择 1 月 3–4 日时不得带入。
        candidate_days=(2, 3, 4, 5),
    )
    try:
        yield instance
    finally:
        instance.close()


def test_load_validated_daily_input_returns_selected_range_and_aligned_bars(
    store: MarketStore,
) -> None:
    result = load_validated_daily_input(
        store, CANDIDATE_KEY, date(2024, 1, 3), date(2024, 1, 4)
    )

    assert isinstance(result, ValidatedDailyInput)
    assert result.instrument_key == CANDIDATE_KEY
    assert result.start_date == date(2024, 1, 3)
    assert result.end_date == date(2024, 1, 4)
    assert result.sessions == (close_utc(3), close_utc(4))
    assert [bar.ts for bar in result.bars] == [close_utc(3), close_utc(4)]
    assert result.bars[0].close == Decimal("11.2")


def test_load_validated_daily_input_allows_late_listing_without_shrinking_calendar(
    tmp_path: Path,
) -> None:
    store = make_store(tmp_path, candidate_days=(3, 4))
    try:
        result = load_validated_daily_input(
            store, CANDIDATE_KEY, date(2024, 1, 2), date(2024, 1, 4)
        )
    finally:
        store.close()

    # 日历保留完整请求区间（1 月 2 日仍在日历中），候选从 1 月 3 日起对齐。
    assert result.sessions == (close_utc(2), close_utc(3), close_utc(4))
    assert [bar.ts for bar in result.bars] == [close_utc(3), close_utc(4)]


def test_load_validated_daily_input_rejects_missing_candidate_session(
    tmp_path: Path,
) -> None:
    store = make_store(tmp_path, candidate_days=(2, 4))
    try:
        with pytest.raises(ValueError, match="缺少.*2024-01-03"):
            load_validated_daily_input(
                store, CANDIDATE_KEY, date(2024, 1, 2), date(2024, 1, 4)
            )
    finally:
        store.close()


def test_load_validated_daily_input_rejects_non_session_candidate_bar(
    tmp_path: Path,
) -> None:
    # 参考指数在 1 月 3 日无交易（如临时休市），候选品种却有一根 1 月 3 日 bar。
    store = make_store(
        tmp_path,
        reference_days=(2, 4),
        candidate_days=(2, 3, 4),
    )
    try:
        with pytest.raises(ValueError, match="非会话日|不在.*交易日历|多余"):
            load_validated_daily_input(
                store, CANDIDATE_KEY, date(2024, 1, 2), date(2024, 1, 4)
            )
    finally:
        store.close()


def test_load_validated_daily_input_rejects_off_time_candidate_bar(
    tmp_path: Path,
) -> None:
    off_time = datetime(2024, 1, 2, 6, 0)
    store = make_store(
        tmp_path,
        candidate_extra_moments=(off_time,),
    )
    try:
        with pytest.raises(ValueError, match="非会话日|不在.*交易日历|多余时刻"):
            load_validated_daily_input(
                store, CANDIDATE_KEY, date(2024, 1, 2), date(2024, 1, 4)
            )
    finally:
        store.close()


def test_load_validated_daily_input_rejects_empty_candidate_and_bad_endpoints(
    tmp_path: Path,
) -> None:
    store = make_store(tmp_path, reference_days=(2, 3, 4, 5), candidate_days=(3, 4))
    try:
        # 所选区间内候选品种没有真实日线（参考日历里有 1 月 5 日）。
        with pytest.raises(ValueError, match="没有"):
            load_validated_daily_input(
                store, CANDIDATE_KEY, date(2024, 1, 5), date(2024, 1, 5)
            )
        # 非交易日端点直接失败，不缩区间、不换标的。
        with pytest.raises(ValueError, match="起始交易日.*不是.*交易日"):
            load_validated_daily_input(
                store, CANDIDATE_KEY, date(2024, 1, 1), date(2024, 1, 4)
            )
        with pytest.raises(ValueError, match="结束交易日.*不是.*交易日"):
            load_validated_daily_input(
                store, CANDIDATE_KEY, date(2024, 1, 2), date(2024, 1, 6)
            )
        # 区间反向。
        with pytest.raises(ValueError, match="不能晚于|反向|空"):
            load_validated_daily_input(
                store, CANDIDATE_KEY, date(2024, 1, 4), date(2024, 1, 2)
            )
        # 非法合约键。
        with pytest.raises(ValueError):
            load_validated_daily_input(
                store, "not-a-key", date(2024, 1, 2), date(2024, 1, 4)
            )
    finally:
        store.close()


def test_load_validated_daily_input_rejects_range_without_reference_calendar(
    tmp_path: Path,
) -> None:
    store = make_store(tmp_path)
    try:
        with pytest.raises(ValueError, match="没有日线|无法构造交易日历"):
            load_validated_daily_input(
                store, CANDIDATE_KEY, date(2024, 1, 10), date(2024, 1, 11)
            )
    finally:
        store.close()


def test_load_validated_daily_input_rejects_duplicate_candidate_rows(
    tmp_path: Path,
) -> None:
    store = make_store(
        tmp_path,
        candidate_extra_moments=(close_naive(2),),
    )
    try:
        with pytest.raises(ValueError, match="重复"):
            load_validated_daily_input(
                store, CANDIDATE_KEY, date(2024, 1, 2), date(2024, 1, 4)
            )
    finally:
        store.close()


def test_local_date_query_bounds_include_whole_shanghai_day(
    tmp_path: Path,
) -> None:
    # bar 收盘时刻是 15:00 上海（07:00 UTC），本地日期查询必须正确包含首尾两天。
    store = make_store(tmp_path, reference_days=(2,), candidate_days=(2,))
    try:
        result = load_validated_daily_input(
            store, CANDIDATE_KEY, date(2024, 1, 2), date(2024, 1, 2)
        )
    finally:
        store.close()
    assert result.sessions == (close_utc(2),)
    assert [bar.ts for bar in result.bars] == [close_utc(2)]
    assert result.bars[0].close == Decimal("11.2")
