"""证券主数据仓储的测试（SQLite 内存库）。

验证：
- ``ensure_instrument`` 幂等：同代码只登记一次，重复调用返回同一 id；
- ``get_instrument`` 默认只取在市行，已摘牌的不返回；
- ``list_instruments`` 按 MIC / 资产大类过滤；
- ``save_instruments`` 更新已有行的字段，缺 ``mic`` / ``symbol`` 时报错。
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.crud.instruments import (
    ensure_instrument,
    get_instrument,
    list_instruments,
    save_instruments,
)


async def test_ensure_instrument_is_idempotent(db_session: AsyncSession) -> None:
    first = await ensure_instrument(
        db_session,
        mic="XSHG",
        symbol="600000",
        asset_class="EQUITY",
        instrument_type="COMMON_STOCK",
        source="bootstrap",
        tick_size=Decimal("0.01"),
    )
    second = await ensure_instrument(
        db_session,
        mic="XSHG",
        symbol="600000",
        asset_class="EQUITY",
        instrument_type="COMMON_STOCK",
        source="bootstrap",
    )

    assert first == second
    rows = await list_instruments(db_session, mic="XSHG")
    assert len(rows) == 1
    assert rows[0].source == "bootstrap"


async def test_get_instrument_respects_delist(db_session: AsyncSession) -> None:
    await ensure_instrument(
        db_session,
        mic="XSHE",
        symbol="000001",
        asset_class="EQUITY",
        instrument_type="COMMON_STOCK",
        source="manual",
    )
    record = await get_instrument(db_session, mic="XSHE", symbol="000001")
    assert record is not None
    record.delist_date = date(2020, 1, 1)
    await db_session.flush()

    assert await get_instrument(db_session, mic="XSHE", symbol="000001") is None
    assert await get_instrument(db_session, mic="XSHE", symbol="000001", active_only=False)
    rows = await list_instruments(db_session, mic="XSHE")
    assert rows == []


async def test_list_instruments_filters(db_session: AsyncSession) -> None:
    await ensure_instrument(
        db_session,
        mic="XSHG",
        symbol="600000",
        asset_class="EQUITY",
        instrument_type="COMMON_STOCK",
        source="bootstrap",
    )
    await ensure_instrument(
        db_session,
        mic="XSHG",
        symbol="510300",
        asset_class="FUND",
        instrument_type="ETF",
        source="bootstrap",
    )

    equities = await list_instruments(db_session, asset_class="EQUITY")
    funds = await list_instruments(db_session, mic="XSHG", asset_class="FUND")

    assert [row.symbol for row in equities] == ["600000"]
    assert [row.symbol for row in funds] == ["510300"]


async def test_save_instruments_updates_fields(db_session: AsyncSession) -> None:
    await ensure_instrument(
        db_session,
        mic="XSHG",
        symbol="600000",
        asset_class="EQUITY",
        instrument_type="COMMON_STOCK",
        source="bootstrap",
    )

    written = await save_instruments(
        db_session,
        [
            {"mic": "XSHG", "symbol": "600000", "name": "浦发银行", "source": "vendor:sse"},
            {"mic": "XSHG", "symbol": "600001", "asset_class": "EQUITY",
             "instrument_type": "COMMON_STOCK", "source": "bootstrap"},
        ],
    )

    assert written == 2
    updated = await get_instrument(db_session, mic="XSHG", symbol="600000")
    assert updated is not None
    assert updated.name == "浦发银行"
    assert updated.source == "vendor:sse"
    assert updated.asset_class == "EQUITY"


async def test_save_instruments_requires_keys(db_session: AsyncSession) -> None:
    with pytest.raises(ValueError, match="mic 与 symbol"):
        await save_instruments(db_session, [{"symbol": "600000"}])
