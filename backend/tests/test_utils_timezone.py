"""仓储时区边界的单元测试。

PostgreSQL 的 ``timestamptz`` 会按会话时区解释 naive 参数，因此仓储必须
写入 **UTC aware**；这里把契约钉死，避免以后又改回 naive。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest

from app.utils.timezone import from_utc, to_utc


def test_to_utc_converts_offset_to_utc() -> None:
    beijing = timezone(timedelta(hours=8))

    result = to_utc(datetime(2026, 11, 17, 9, 30, tzinfo=beijing))

    assert result == datetime(2026, 11, 17, 1, 30, tzinfo=UTC)
    assert result.utcoffset() == timedelta(0)


def test_to_utc_rejects_naive_datetime() -> None:
    with pytest.raises(ValueError, match="aware"):
        to_utc(datetime(2026, 11, 17, 9, 30))


def test_from_utc_treats_naive_as_utc() -> None:
    # SQLite 读出的是 naive 墙钟（已按 UTC 存）
    assert from_utc(datetime(2026, 11, 17, 1, 30)) == datetime(
        2026, 11, 17, 1, 30, tzinfo=UTC
    )


def test_from_utc_normalizes_aware_to_utc() -> None:
    beijing = timezone(timedelta(hours=8))

    assert from_utc(datetime(2026, 11, 17, 9, 30, tzinfo=beijing)) == datetime(
        2026, 11, 17, 1, 30, tzinfo=UTC
    )
