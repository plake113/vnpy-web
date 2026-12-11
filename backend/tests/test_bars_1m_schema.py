"""``instruments`` / ``bars_1m`` 的表结构契约测试。

这两张表是「删库重来」后的历史 1 分钟线底座，契约一旦松动（加回代理键、改宽价格列、
丢了复合主键）就会在 50 亿行量级上重新踩回 ``serial`` 溢出与索引膨胀，因此用测试钉住：

- ``bars_1m`` 的主键必须恰好是 ``(instrument_id, ts)``，且没有代理键；
- 同一标的同一分钟重复写入必须失败（幂等靠主键，不靠应用层去重）；
- ``numeric(12,4)`` 往返后仍是精确十进制，不经过二进制浮点；
- ``instruments`` 的唯一性是「在市」部分索引：同码不同期可共存，两个在市行不行。
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.market_data import Bar1mRecord, InstrumentRecord


def make_instrument(
    *, mic: str = "XSHG", symbol: str = "600087", delist: date | None = None
) -> InstrumentRecord:
    return InstrumentRecord(
        mic=mic,
        symbol=symbol,
        asset_class="EQUITY",
        instrument_type="COMMON_STOCK",
        tick_size=Decimal("0.01"),
        source="manual",
        delist_date=delist,
    )


def make_bar(instrument_id: int = 1, *, minute: int = 31) -> Bar1mRecord:
    return Bar1mRecord(
        instrument_id=instrument_id,
        ts=datetime(2024, 12, 10, 1, minute, tzinfo=UTC),
        open=Decimal("10.23"),
        high=Decimal("10.50"),
        low=Decimal("10.00"),
        close=Decimal("10.40"),
        volume=120_000,
        amount=Decimal("1248000.0000"),
    )


def test_primary_key_is_instrument_and_ts() -> None:
    """主键必须是复合自然键；没有代理键、没有审计列。"""
    primary_key = Bar1mRecord.__table__.primary_key
    assert [column.name for column in primary_key.columns] == ["instrument_id", "ts"]
    assert [column.name for column in Bar1mRecord.__table__.columns] == [
        "instrument_id",
        "ts",
        "open",
        "high",
        "low",
        "close",
        "volume",
        "amount",
    ]


async def test_duplicate_minute_rejected(db_session: AsyncSession) -> None:
    db_session.add(make_bar())
    await db_session.flush()

    db_session.add(make_bar())
    with pytest.raises(IntegrityError):
        await db_session.flush()
    await db_session.rollback()


async def test_numeric_prices_round_trip_exactly(db_session: AsyncSession) -> None:
    db_session.add(make_bar())
    await db_session.commit()

    stored = await db_session.get(Bar1mRecord, (1, datetime(2024, 12, 10, 1, 31, tzinfo=UTC)))
    assert stored is not None
    # 10.23 用 float4 存会变成 10.2299995；numeric 必须原样回来。
    assert stored.open == Decimal("10.23")
    assert stored.amount == Decimal("1248000.0000")


async def test_same_code_can_have_history_rows(db_session: AsyncSession) -> None:
    """退市行 + 在市行可以共存：唯一性只在「在市」行之间要求。"""
    db_session.add(make_instrument(delist=date(2014, 6, 5)))
    db_session.add(make_instrument())
    await db_session.flush()


async def test_two_active_rows_same_code_rejected(db_session: AsyncSession) -> None:
    db_session.add(make_instrument())
    await db_session.flush()

    db_session.add(make_instrument())
    with pytest.raises(IntegrityError):
        await db_session.flush()
    await db_session.rollback()
