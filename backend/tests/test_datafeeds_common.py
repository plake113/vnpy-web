"""数据源共用的 K 线时间语义：统一为交易所本地语义的收盘时刻。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.domain.enums import Interval
from app.integrations.datafeeds.common import bar_close
from app.integrations.datafeeds.errors import DataFeedConfigError

TZ = ZoneInfo("Asia/Shanghai")


@pytest.mark.parametrize(
    "interval",
    [Interval.MINUTE, Interval.HOUR, Interval.WEEKLY],
)
def test_intraday_source_close_time_is_kept(interval: Interval) -> None:
    source = datetime(2026, 11, 17, 9, 31, tzinfo=TZ)

    assert bar_close(source, interval) == source


def test_daily_date_only_becomes_local_1500_close() -> None:
    source = datetime(2026, 11, 17, 0, 0, tzinfo=TZ)

    result = bar_close(source, Interval.DAILY)

    assert result == datetime(2026, 11, 17, 15, 0, tzinfo=TZ)
    assert result.utcoffset() == timedelta(hours=8)
    assert result.tzinfo is TZ


def test_daily_explicit_close_time_is_not_shifted_again() -> None:
    source = datetime(2026, 11, 17, 15, 0, tzinfo=TZ)

    assert bar_close(source, Interval.DAILY) == source


def test_bar_close_does_not_guess_timezone() -> None:
    naive = datetime(2026, 11, 17)

    result = bar_close(naive, Interval.DAILY)

    assert result == datetime(2026, 11, 17, 15, 0)
    assert result.tzinfo is None


def test_utc_aware_daily_close_is_preserved() -> None:
    source = datetime(2026, 11, 17, 7, 0, tzinfo=UTC)

    assert bar_close(source, Interval.DAILY) == source


@pytest.mark.parametrize("interval", [Interval.TICK, None])
def test_non_bar_interval_is_rejected(interval: Interval | None) -> None:
    source = datetime(2026, 11, 17, 9, 31, tzinfo=TZ)

    with pytest.raises(DataFeedConfigError, match="周期"):
        bar_close(source, interval)  # type: ignore[arg-type]
