"""证券主数据仓储（instruments）：标的元数据的读写。

``instruments`` 是标的的**唯一**元数据来源：场所用 MIC（ISO 10383）、
``asset_class`` + ``instrument_type`` 两级分类、生命周期可空、``source`` 留痕。
交易表与主数据脚本靠这张表做「MIC ↔ 厂商码」的对齐；行情（K 线 / Tick）在
Parquet 行情库里自带 ``mic`` / ``symbol``，不依赖它。

写入路径只有两个：

- :func:`ensure_instrument`：导入 / 导出时兜底登记（``source="bootstrap"``），
  已存在则直接返回 id，不覆盖已有元数据；
- :func:`save_instruments`：厂商同步 / 人工补录，按 ``(mic, symbol)`` 的**在市**行更新。

唯一性依赖 ``schema.sql`` 里的部分索引
``uq_instruments_active_code ON (mic, symbol) WHERE delist_date IS NULL``：
同一代码允许有历史行，但在市行只能有一条。

本模块只 ``flush`` 不 ``commit``，事务由 service / 脚本控制。
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.market_data import InstrumentRecord

__all__ = [
    "catalog_metadata",
    "ensure_instrument",
    "get_instrument",
    "list_instruments",
    "save_instruments",
]


async def catalog_metadata(db: AsyncSession) -> dict[tuple[str, str], InstrumentRecord]:
    """同一代码优先在市主数据，否则展示最新登记的历史记录。"""
    statement = select(InstrumentRecord).order_by(
        InstrumentRecord.delist_date.is_(None), InstrumentRecord.id
    )
    return {(row.mic, row.symbol): row for row in await db.scalars(statement)}


async def get_instrument(
    db: AsyncSession,
    *,
    mic: str,
    symbol: str,
    active_only: bool = True,
) -> InstrumentRecord | None:
    """按 ``(mic, symbol)`` 取一条标的；默认只在市（``delist_date IS NULL``）。

    同一代码可能有历史行，所以取 ``id`` 最大的一条（最新登记）。
    """
    statement = select(InstrumentRecord).where(
        InstrumentRecord.mic == mic,
        InstrumentRecord.symbol == symbol,
    )
    if active_only:
        statement = statement.where(InstrumentRecord.delist_date.is_(None))
    statement = statement.order_by(InstrumentRecord.id.desc()).limit(1)

    result = await db.execute(statement)
    return result.scalars().first()


async def list_instruments(
    db: AsyncSession,
    *,
    mic: str | None = None,
    asset_class: str | None = None,
    active_only: bool = True,
    offset: int = 0,
    limit: int = 100,
) -> Sequence[InstrumentRecord]:
    """按场所 / 资产大类过滤，按 ``(mic, symbol)`` 排序分页。"""
    statement = select(InstrumentRecord)
    if mic is not None:
        statement = statement.where(InstrumentRecord.mic == mic)
    if asset_class is not None:
        statement = statement.where(InstrumentRecord.asset_class == asset_class)
    if active_only:
        statement = statement.where(InstrumentRecord.delist_date.is_(None))
    statement = (
        statement.order_by(InstrumentRecord.mic, InstrumentRecord.symbol)
        .offset(offset)
        .limit(limit)
    )

    result = await db.execute(statement)
    return result.scalars().all()


async def ensure_instrument(
    db: AsyncSession,
    *,
    mic: str,
    symbol: str,
    asset_class: str,
    instrument_type: str,
    source: str,
    tick_size: Decimal | None = None,
    lot_size: int | None = None,
    price_precision: int | None = None,
    name: str | None = None,
    list_date: date | None = None,
) -> int:
    """取在市标的的 id；不存在时按「导入兜底」登记一条并返回。

    ``source`` 用来区分「厂商同步（``vendor:xxx``）/ 人工（``manual``）/
    导入兜底（``bootstrap``）」，便于事后回答「哪些行是猜的」。
    """
    existing = await get_instrument(db, mic=mic, symbol=symbol)
    if existing is not None:
        return existing.id

    record = InstrumentRecord(
        mic=mic,
        symbol=symbol,
        asset_class=asset_class,
        instrument_type=instrument_type,
        source=source,
        tick_size=tick_size,
        lot_size=lot_size,
        price_precision=price_precision,
        name=name,
        list_date=list_date,
    )
    db.add(record)
    await db.flush()
    return record.id


async def save_instruments(
    db: AsyncSession,
    rows: Sequence[dict[str, Any]],
) -> int:
    """按 ``(mic, symbol)`` 的在市行做插入或更新；返回写入条数。

    每行至少要有 ``mic`` 与 ``symbol``，其余字段按传入值覆盖（未传的保持原值）。
    行数在万级以内，逐条查询即可；批量导入走 ``ensure_instrument``。
    """
    written = 0
    for row in rows:
        if "mic" not in row or "symbol" not in row:
            raise ValueError("instruments 行必须包含 mic 与 symbol")

        existing = await get_instrument(db, mic=row["mic"], symbol=row["symbol"])
        if existing is None:
            db.add(InstrumentRecord(**row))
        else:
            for key, value in row.items():
                setattr(existing, key, value)
            existing.updated_at = datetime.now(UTC)
        written += 1

    await db.flush()
    return written
