"""证券主数据的 service：把 ``(mic, symbol)`` 解析成 ``instrument_id``。

用途：交易侧（合约 / 委托 / 成交 / 持仓）需要标的的整数 ID。数据源给的是
``symbol`` + 交易所 MIC，转换就发生在这里。

**行情落盘不经过这里**：Parquet 行情库的每一行自带 ``mic`` 与 ``symbol``
（``services/market_store.py``），写 K 线不需要 ``instrument_id``，也不需要先在
PostgreSQL 登记主数据——行情链路因此与 ORM 解耦。

两条硬约定：

- **不编元数据**：``tick_size`` / ``lot_size`` / ``price_precision`` 一律不填（留 NULL）。
  未知就用 NULL 表达，编一个默认值会静默放行错数据（见 ``InstrumentRecord`` 文档）；
- **不 commit**：本模块只 ``flush``，事务边界留在调用方（AGENTS.md §3）。

写入路径只有「兜底登记」一条：需要 ID 时发现标的还没登记，就按 ``source`` 留痕
登记一条在市行（``asset_class`` / ``instrument_type`` 默认 ``UNKNOWN``）。
厂商同步 / 人工补录走 ``crud.instruments.save_instruments``，不经过这里。
"""

from __future__ import annotations

from datetime import date

from sqlalchemy.ext.asyncio import AsyncSession

from app.crud.instruments import ensure_instrument

__all__ = ["resolve_instrument"]


async def resolve_instrument(
    db: AsyncSession,
    mic: str,
    symbol: str,
    *,
    source: str,
    asset_class: str = "UNKNOWN",
    instrument_type: str = "UNKNOWN",
    name: str | None = None,
    list_date: date | None = None,
) -> int:
    """返回 ``(mic, symbol)`` 在市标的的 ``id``；没有就登记一条再返回。

    :param db: 调用方的事务性会话
    :param mic: 交易所 MIC（ISO 10383），即 ``Exchange.value``，例如 ``XSGE``
    :param symbol: 交易所内代码，例如 ``rb2410``
    :param source: 元数据来源留痕，例如 ``datafeed:STATIC`` / ``vendor:tushare``
    :param asset_class: 资产大类；数据源不提供时保持 ``UNKNOWN``，不要猜
    :param instrument_type: 细分品种；同样不猜
    :param name: 简称；未知留空
    :param list_date: 上市日；未知留空

    幂等：同一 ``(mic, symbol)`` 的在市行只会有一条，重复调用返回同一个 ``id``
    （已存在的行**不覆盖**已有元数据——覆盖是厂商同步的职责）。
    """
    return await ensure_instrument(
        db,
        mic=mic,
        symbol=symbol,
        asset_class=asset_class,
        instrument_type=instrument_type,
        source=source,
        name=name,
        list_date=list_date,
    )
