"""证券主数据 service（``services.instruments``）的测试。

核心是**幂等**：行情导入会反复按同一个 ``(mic, symbol)`` 解析标的，
重复调用必须返回同一个 ``id``、只留一行，且不覆盖已有元数据。
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.crud.instruments import list_instruments
from app.services.instruments import resolve_instrument


async def test_resolve_instrument_is_idempotent(db_session: AsyncSession) -> None:
    first = await resolve_instrument(
        db_session,
        "XSGE",
        "rb2410",
        source="datafeed:STATIC",
    )
    second = await resolve_instrument(
        db_session,
        "XSGE",
        "rb2410",
        source="datafeed:OTHER",
    )

    assert first == second

    rows = await list_instruments(db_session, mic="XSGE")
    assert len(rows) == 1
    record = rows[0]
    assert record.symbol == "rb2410"
    assert record.mic == "XSGE"
    # 兜底登记只写知道的：来源留痕，分类 / 交易属性留空（不编）
    assert record.source == "datafeed:STATIC"  # 已存在的行不被后来的 source 覆盖
    assert record.asset_class == "UNKNOWN"
    assert record.instrument_type == "UNKNOWN"
    assert record.status == "ACTIVE"
    assert record.currency == "CNY"
    assert record.tick_size is None
    assert record.lot_size is None
    assert record.price_precision is None
    assert record.list_date is None
    assert record.delist_date is None


async def test_resolve_instrument_keeps_known_metadata(db_session: AsyncSession) -> None:
    """传入的已知信息照写；未知字段仍然是 NULL。"""
    instrument_id = await resolve_instrument(
        db_session,
        "XSHG",
        "600000",
        source="vendor:tushare.stock_basic",
        asset_class="EQUITY",
        instrument_type="COMMON_STOCK",
        name="浦发银行",
    )

    rows = await list_instruments(db_session, mic="XSHG")
    assert [row.id for row in rows] == [instrument_id]
    assert rows[0].name == "浦发银行"
    assert rows[0].asset_class == "EQUITY"
    assert rows[0].tick_size is None
