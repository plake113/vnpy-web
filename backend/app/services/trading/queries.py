"""交易 / 行情查询 service。

职责边界：

- **行情历史**：走 Parquet 行情库（``MarketStore``），支持区间 + 分页；
  PostgreSQL 不再参与行情读取。DuckDB 调用是阻塞的，这里用 ``asyncio.to_thread``
  包一层，事件循环不被 IO 卡住；
- **交易数据**：DB 是事实来源，OMS 是尚未落库的即时状态；查询时按业务键合并，
  同一键以 OMS 为准（更新鲜），从而掩盖“事件已到、持久化还没写完”的窗口；
- 当前合并后再内存分页，交易数据量小可以接受；数据量上来后应改为 DB 分页 +
  对当前页的键做 OMS 覆盖（已在 ``MIGRATION.md`` 记录）。行情同理：区间查询
  先取全量再切页，``total`` 因此是精确值（见 ``MIGRATION.md`` 的已知限制）。

API 层只依赖本 service；时间参数在这里做 aware 校验，区间语义 ``[start, end)``。
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime
from typing import TypeVar

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import BadRequestError, NotFoundError, ServiceUnavailableError
from app.crud.instruments import catalog_metadata
from app.crud.trading import (
    get_order as get_order_record,
)
from app.crud.trading import (
    load_accounts,
    load_contracts,
    load_orders,
    load_positions,
    load_quotes,
    load_trades,
)
from app.domain.accounts import AccountData
from app.domain.contracts import ContractData
from app.domain.enums import Interval
from app.domain.orders import OrderData
from app.domain.positions import PositionData
from app.domain.quotes import QuoteData
from app.domain.symbols import parse_instrument_key
from app.domain.trades import TradeData
from app.schemas.common import Page
from app.schemas.market_data import (
    BarOverviewRead,
    BarRead,
    InstrumentCoverage,
    MarketInstrumentPage,
    MarketInstrumentRead,
    MarketOverviewRead,
)
from app.schemas.trading import (
    AccountRead,
    ContractRead,
    OrderRead,
    PositionRead,
    QuoteRead,
    TradeRead,
)
from app.services.market_store import MarketStore
from app.services.trading.oms import OmsService
from app.utils.pagination import compute_pages

__all__ = ["MarketQueryService", "TradingQueryService"]

_T = TypeVar("_T")

#: 行情库只有这两种周期；其余（1h / 周线 / tick）没有对应布局。
_SUPPORTED_INTERVALS = (Interval.MINUTE, Interval.DAILY)


def _merge_by_key(
    db_items: list[_T],
    oms_items: list[_T],
    key: Callable[[_T], str],
) -> list[_T]:
    """按业务键合并 DB 与 OMS，OMS 覆盖同键的 DB 记录，结果按键排序。"""
    merged: dict[str, _T] = {key(item): item for item in db_items}
    for item in oms_items:
        merged[key(item)] = item

    return [merged[item_key] for item_key in sorted(merged)]


def _paginate(items: list[_T], page: int, page_size: int) -> list[_T]:
    offset = (page - 1) * page_size
    return items[offset : offset + page_size]


async def _in_thread(func: Callable[..., _T], *args: object, **kwargs: object) -> _T:
    """把阻塞的 DuckDB 调用挪到线程池；查询超时映射成 503 而不是 500。

    DuckDB 的 ``interrupt()`` 抛的是 ``duckdb.InterruptException``，
    ``MarketStore`` 已把它转成 ``TimeoutError``（缩小时间区间可以避免）。
    """
    try:
        return await asyncio.to_thread(func, *args, **kwargs)
    except TimeoutError as exc:
        raise ServiceUnavailableError(str(exc), code="MARKET_QUERY_TIMEOUT") from exc


def _require_aware(name: str, value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise BadRequestError(
            f"{name} 必须带时区（ISO 8601，例如 2024-01-01T00:00:00Z）",
            code="INVALID_DATETIME",
        )


class MarketQueryService:
    """历史行情只读行情库，目录另关联可用的主数据。"""

    def __init__(self, store: MarketStore) -> None:
        self._store = store

    async def list_instruments(
        self,
        session: AsyncSession,
        *,
        code: str,
        name: str,
        market: str,
        product: str,
        interval: str | None,
        page: int,
        page_size: int,
    ) -> MarketInstrumentPage:
        try:
            coverage = await _in_thread(self._store.instrument_coverage)
        except (OSError, ValueError) as exc:
            raise ServiceUnavailableError(
                "行情分区不完整或正在更新，请重试", code="MARKET_CATALOG_UNAVAILABLE"
            ) from exc
        available = True
        try:
            metadata = await catalog_metadata(session)
        except (SQLAlchemyError, OSError):
            metadata, available = {}, False

        items: list[MarketInstrumentRead] = []
        total = 0
        offset = (page - 1) * page_size
        for (mic, symbol), periods in sorted(coverage.items()):
            key = f"{symbol}.{mic}"
            row = metadata.get((mic, symbol))
            if (
                (market and mic != market)
                or (interval and interval not in periods)
                or ("." in code and code.casefold() != key.casefold())
                or ("." not in code and code.casefold() not in symbol.casefold())
                or (name and (not row or name.casefold() not in (row.name or "").casefold()))
                or (product and (not row or product not in (row.asset_class, row.instrument_type)))
            ):
                continue
            total += 1
            if total <= offset or len(items) == page_size:
                continue
            items.append(
                MarketInstrumentRead(
                    instrument_key=key,
                    symbol=symbol,
                    exchange=mic,
                    name=row.name if row else None,
                    asset_class=row.asset_class if row else None,
                    instrument_type=row.instrument_type if row else None,
                    tick_size=row.tick_size if row else None,
                    lot_size=row.lot_size if row else None,
                    source=row.source if row else None,
                    coverage=[
                        InstrumentCoverage(
                            interval=period, rows=c.rows, first_ts=c.first_ts, last_ts=c.last_ts
                        )
                        for period, c in periods.items()
                    ],
                )
            )
        return MarketInstrumentPage(
            items=items,
            total=total,
            page=page,
            page_size=page_size,
            pages=compute_pages(total, page_size),
            metadata_available=available,
        )

    async def list_bars(
        self,
        *,
        instrument_key: str,
        interval: Interval,
        start: datetime,
        end: datetime,
        page: int,
        page_size: int,
    ) -> Page[BarRead]:
        """按合约 + 周期 + 时间区间（``[start, end)``）分页查询 K 线。

        区间按 **收盘时刻**（``BarData.datetime``）筛选。
        分页下推：``limit`` / ``offset`` 直接进 DuckDB，``total`` 用一次 ``count(*)``
        （靠 row group 统计裁剪，20 年区间约 0.13 秒）。这样深区间也不会把整段数据
        取回内存——之前是「取全量再切片」，20 年请求会拉 115 万行、构造对象要 30 秒。
        区间本身仍应由调用方收窄：全历史单标的查询是研究侧的活。

        :raises BadRequestError: 时间不是 aware、区间反了、合约键格式非法、周期无布局
        :raises ServiceUnavailableError: 查询超时（DuckDB 被 ``interrupt``）
        """
        _require_aware("start", start)
        _require_aware("end", end)
        if start > end:
            raise BadRequestError("start 不能晚于 end", code="INVALID_TIME_RANGE")

        try:
            parse_instrument_key(instrument_key)
        except ValueError as exc:
            raise BadRequestError(
                f"合约键格式非法：{instrument_key!r}",
                code="INVALID_INSTRUMENT_KEY",
            ) from exc

        if interval not in _SUPPORTED_INTERVALS:
            raise BadRequestError(
                f"行情库只有 1m 与 d 两种周期，不支持 {interval.value}",
                code="INVALID_INTERVAL",
            )

        bars = await _in_thread(
            self._store.bars,
            instrument_key,
            interval,
            start,
            end,
            limit=page_size,
            offset=(page - 1) * page_size,
        )
        total = await _in_thread(
            self._store.count_bars,
            instrument_key,
            interval,
            start,
            end,
        )

        return Page[BarRead].create(
            items=[BarRead.model_validate(bar) for bar in bars],
            total=total,
            page=page,
            page_size=page_size,
        )

    async def get_overview(self) -> MarketOverviewRead:
        """返回行情库的月份级概览与日线概览。"""
        rows = await _in_thread(self._store.overview)
        daily = next((item for item in rows if item.month == "d"), None)

        return MarketOverviewRead(
            bars=[
                BarOverviewRead.model_validate(item) for item in rows if item.month != "d"
            ],
            daily=BarOverviewRead.model_validate(daily) if daily is not None else None,
        )


class TradingQueryService:
    """交易数据查询：DB 事实 + OMS 即时状态。"""

    def __init__(self, session: AsyncSession, oms: OmsService) -> None:
        self._session = session
        self._oms = oms

    async def list_orders(
        self,
        *,
        page: int,
        page_size: int,
        instrument_key: str | None = None,
        active_only: bool = False,
    ) -> Page[OrderRead]:
        """分页查询委托；同键以 OMS 最新状态为准。"""
        orders: list[OrderData] = _merge_by_key(
            await load_orders(self._session),
            self._oms.get_all_orders(),
            lambda order: order.order_key,
        )
        if instrument_key is not None:
            orders = [order for order in orders if order.instrument_key == instrument_key]
        if active_only:
            orders = [order for order in orders if order.is_active()]

        return Page[OrderRead].create(
            items=[OrderRead.model_validate(order) for order in _paginate(orders, page, page_size)],
            total=len(orders),
            page=page,
            page_size=page_size,
        )

    async def get_order(self, order_key: str) -> OrderRead:
        """按委托键查询；OMS 未命中时回落数据库。"""
        order: OrderData | None = self._oms.get_order(order_key)
        if order is None:
            order = await get_order_record(self._session, order_key)

        if order is None:
            raise NotFoundError(
                f"委托 {order_key!r} 不存在",
                code="ORDER_NOT_FOUND",
            )

        return OrderRead.model_validate(order)

    async def list_trades(
        self,
        *,
        page: int,
        page_size: int,
        instrument_key: str | None = None,
    ) -> Page[TradeRead]:
        """分页查询成交；同键以 OMS 为准。"""
        trades: list[TradeData] = _merge_by_key(
            await load_trades(self._session),
            self._oms.get_all_trades(),
            lambda trade: trade.trade_key,
        )
        if instrument_key is not None:
            trades = [trade for trade in trades if trade.instrument_key == instrument_key]

        return Page[TradeRead].create(
            items=[TradeRead.model_validate(trade) for trade in _paginate(trades, page, page_size)],
            total=len(trades),
            page=page,
            page_size=page_size,
        )

    async def list_positions(self, *, page: int, page_size: int) -> Page[PositionRead]:
        """分页查询持仓；同键以 OMS 为准。"""
        positions: list[PositionData] = _merge_by_key(
            await load_positions(self._session),
            self._oms.get_all_positions(),
            lambda position: position.position_key,
        )

        return Page[PositionRead].create(
            items=[
                PositionRead.model_validate(position)
                for position in _paginate(positions, page, page_size)
            ],
            total=len(positions),
            page=page,
            page_size=page_size,
        )

    async def list_accounts(self, *, page: int, page_size: int) -> Page[AccountRead]:
        """分页查询账户；同键以 OMS 为准。"""
        accounts: list[AccountData] = _merge_by_key(
            await load_accounts(self._session),
            self._oms.get_all_accounts(),
            lambda account: account.account_key,
        )

        return Page[AccountRead].create(
            items=[
                AccountRead.model_validate(account)
                for account in _paginate(accounts, page, page_size)
            ],
            total=len(accounts),
            page=page,
            page_size=page_size,
        )

    async def list_contracts(
        self,
        *,
        page: int,
        page_size: int,
        instrument_key: str | None = None,
    ) -> Page[ContractRead]:
        """分页查询合约；可按合约键精确过滤。"""
        contracts: list[ContractData] = _merge_by_key(
            await load_contracts(self._session),
            self._oms.get_all_contracts(),
            lambda contract: contract.instrument_key,
        )
        if instrument_key is not None:
            contracts = [
                contract for contract in contracts if contract.instrument_key == instrument_key
            ]

        return Page[ContractRead].create(
            items=[
                ContractRead.model_validate(contract)
                for contract in _paginate(contracts, page, page_size)
            ],
            total=len(contracts),
            page=page,
            page_size=page_size,
        )

    async def list_quotes(
        self,
        *,
        page: int,
        page_size: int,
        instrument_key: str | None = None,
    ) -> Page[QuoteRead]:
        """分页查询报价；同键以 OMS 为准。"""
        quotes: list[QuoteData] = _merge_by_key(
            await load_quotes(self._session),
            self._oms.get_all_quotes(),
            lambda quote: quote.quote_key,
        )
        if instrument_key is not None:
            quotes = [quote for quote in quotes if quote.instrument_key == instrument_key]

        return Page[QuoteRead].create(
            items=[QuoteRead.model_validate(quote) for quote in _paginate(quotes, page, page_size)],
            total=len(quotes),
            page=page,
            page_size=page_size,
        )
