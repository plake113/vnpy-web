"""行情 API：历史 K 线、行情库概览与实时行情订阅。

K 线 / 概览是只读查询，数据来自 Parquet 行情库（``MarketStore``，经
``MarketQueryService`` 转成 HTTP 契约）；订阅 / 退订走 ``MarketDataService``，指令转发
给网关端口，网关按批回调 tick（实时推送通道另行落地）。
时间戳都是 **收盘时刻**；时间参数要求带时区（UTC ISO），区间是 **``[start, end)``**——
右开才能让按天 / 按月切片不重不漏。
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Path, Query, Response, status

from app.api.deps import (
    MarketDataServiceDep,
    MarketPaginationDep,
    MarketQueryServiceDep,
    MarketStoreDep,
    SessionDep,
)
from app.domain.enums import Interval
from app.schemas.common import Page
from app.schemas.market_data import (
    BarRead,
    MarketInstrumentPage,
    MarketOverviewRead,
    SubscriptionCreate,
)
from app.schemas.market_inspection import BatchRead, InspectionRead
from app.services.market_inspection import inspect_market, list_maintenance

router = APIRouter()


@router.get("/maintenance", summary="按记账时间倒序查看已提交导入批次")
def maintenance(store: MarketStoreDep, pagination: MarketPaginationDep) -> Page[BatchRead]:
    return list_maintenance(store, pagination.page, pagination.page_size)


@router.get("/inspection", summary="只读核对申请区间的覆盖、来源与回测数据条件")
def inspect_interval(
    store: MarketStoreDep,
    instrument_key: Annotated[str, Query(min_length=1, max_length=128)],
    interval: Literal["1m", "d"],
    start_date: date,
    end_date: date,
) -> InspectionRead:
    return inspect_market(store, instrument_key, Interval(interval), start_date, end_date)


@router.get("/instruments", summary="已发布行情标的及可用主数据")
async def list_instruments(
    service: MarketQueryServiceDep,
    session: SessionDep,
    pagination: MarketPaginationDep,
    code: Annotated[str, Query(max_length=128)] = "",
    name: Annotated[str, Query(max_length=128)] = "",
    market: Annotated[str | None, Query(pattern="^[A-Z0-9]{4}$")] = None,
    product: Annotated[str, Query(max_length=32)] = "",
    interval: Literal["1m", "d"] | None = None,
) -> MarketInstrumentPage:
    return await service.list_instruments(
        session,
        code=code.strip(),
        name=name.strip(),
        market=market or "",
        product=product,
        interval=interval,
        page=pagination.page,
        page_size=pagination.page_size,
    )


@router.get("/bars", response_model=Page[BarRead], summary="分页查询历史 K 线")
async def list_bars(
    service: MarketQueryServiceDep,
    pagination: MarketPaginationDep,
    instrument_key: Annotated[str, Query(min_length=1, max_length=128, description="合约键")],
    interval: Annotated[Interval, Query(description="K 线周期（行情库只有 1m / d）")],
    start: Annotated[datetime, Query(description="起始收盘时刻（UTC，含）")],
    end: Annotated[datetime, Query(description="结束收盘时刻（UTC，不含）")],
) -> Page[BarRead]:
    return await service.list_bars(
        instrument_key=instrument_key,
        interval=interval,
        start=start,
        end=end,
        page=pagination.page,
        page_size=pagination.page_size,
    )


@router.get("/overview", response_model=MarketOverviewRead, summary="行情库数据概览")
async def get_market_overview(service: MarketQueryServiceDep) -> MarketOverviewRead:
    return await service.get_overview()


# ---------------------------------------------------------------- 订阅


@router.post(
    "/subscriptions",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    summary="订阅行情",
)
async def create_subscription(
    service: MarketDataServiceDep,
    payload: SubscriptionCreate,
) -> Response:
    """订阅一个合约的行情；重复订阅由网关保证幂等。"""
    await service.subscribe(payload.to_request(), gateway_name=payload.gateway_name)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete(
    "/subscriptions/{instrument_key}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    summary="取消行情订阅",
)
async def delete_subscription(
    service: MarketDataServiceDep,
    instrument_key: Annotated[
        str,
        Path(min_length=3, max_length=128, description="合约键，例如 rb2410.XSGE"),
    ],
    gateway_name: Annotated[
        str,
        Query(
            min_length=1,
            max_length=32,
            pattern=r"^[^.\s]+$",
            description="数据来源网关名；不能含点号",
        ),
    ],
) -> Response:
    """取消订阅；未订阅时由网关静默返回。"""
    await service.unsubscribe_instrument(instrument_key, gateway_name=gateway_name)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
