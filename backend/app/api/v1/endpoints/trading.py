"""交易 API：委托 / 成交 / 持仓 / 账户 / 合约 / 报价的查询，以及下单、撤单。

查询由 ``TradingQueryService`` 合并 DB（事实来源）与 OMS（尚未落库的最新状态）。
写操作走 ``TradingOrderService``：开平转换在服务端完成，一条请求可能返回多个
``order_key``；风控前置、资金校验与权限不在这一层（单用户、无认证）。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Path, Query, Response, status

from app.api.deps import (
    PaginationDep,
    TradingOrderServiceDep,
    TradingQueryServiceDep,
)
from app.schemas.common import Page
from app.schemas.trading import (
    AccountRead,
    ContractRead,
    OrderCreate,
    OrderCreateResult,
    OrderRead,
    PositionRead,
    QuoteRead,
    TradeRead,
)

router = APIRouter()


@router.get("/orders", response_model=Page[OrderRead], summary="分页查询委托")
async def list_orders(
    service: TradingQueryServiceDep,
    pagination: PaginationDep,
    instrument_key: Annotated[
        str | None,
        Query(max_length=128, description="按合约键过滤"),
    ] = None,
    active_only: Annotated[
        bool,
        Query(description="只返回提交中 / 未成交 / 部分成交的委托"),
    ] = False,
) -> Page[OrderRead]:
    return await service.list_orders(
        page=pagination.page,
        page_size=pagination.page_size,
        instrument_key=instrument_key,
        active_only=active_only,
    )


@router.get("/orders/{order_key}", response_model=OrderRead, summary="查询委托详情")
async def get_order(
    service: TradingQueryServiceDep,
    order_key: Annotated[
        str,
        Path(min_length=1, max_length=160, description="跨网关委托键，例如 CTP.12345"),
    ],
) -> OrderRead:
    return await service.get_order(order_key)


@router.get("/trades", response_model=Page[TradeRead], summary="分页查询成交")
async def list_trades(
    service: TradingQueryServiceDep,
    pagination: PaginationDep,
    instrument_key: Annotated[
        str | None,
        Query(max_length=128, description="按合约键过滤"),
    ] = None,
) -> Page[TradeRead]:
    return await service.list_trades(
        page=pagination.page,
        page_size=pagination.page_size,
        instrument_key=instrument_key,
    )


@router.get("/positions", response_model=Page[PositionRead], summary="分页查询持仓")
async def list_positions(
    service: TradingQueryServiceDep,
    pagination: PaginationDep,
) -> Page[PositionRead]:
    return await service.list_positions(
        page=pagination.page,
        page_size=pagination.page_size,
    )


@router.get("/accounts", response_model=Page[AccountRead], summary="分页查询资金账户")
async def list_accounts(
    service: TradingQueryServiceDep,
    pagination: PaginationDep,
) -> Page[AccountRead]:
    return await service.list_accounts(
        page=pagination.page,
        page_size=pagination.page_size,
    )


@router.get("/contracts", response_model=Page[ContractRead], summary="分页查询合约")
async def list_contracts(
    service: TradingQueryServiceDep,
    pagination: PaginationDep,
    instrument_key: Annotated[
        str | None,
        Query(max_length=128, description="按合约键精确过滤"),
    ] = None,
) -> Page[ContractRead]:
    return await service.list_contracts(
        page=pagination.page,
        page_size=pagination.page_size,
        instrument_key=instrument_key,
    )


@router.get("/quotes", response_model=Page[QuoteRead], summary="分页查询报价")
async def list_quotes(
    service: TradingQueryServiceDep,
    pagination: PaginationDep,
    instrument_key: Annotated[
        str | None,
        Query(max_length=128, description="按合约键过滤"),
    ] = None,
) -> Page[QuoteRead]:
    return await service.list_quotes(
        page=pagination.page,
        page_size=pagination.page_size,
        instrument_key=instrument_key,
    )


# ---------------------------------------------------------------- 写操作


@router.post(
    "/orders",
    response_model=OrderCreateResult,
    status_code=status.HTTP_201_CREATED,
    summary="发送委托",
)
async def create_order(
    service: TradingOrderServiceDep,
    payload: OrderCreate,
) -> OrderCreateResult:
    """发送一条委托；返回转换后实际发到网关的全部委托键。"""
    order_keys = await service.send_order(
        payload.to_request(),
        gateway_name=payload.gateway_name,
    )
    return OrderCreateResult(gateway_name=payload.gateway_name, order_keys=order_keys)


@router.delete(
    "/orders/{order_key}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    summary="撤销委托",
)
async def cancel_order(
    service: TradingOrderServiceDep,
    order_key: Annotated[
        str,
        Path(min_length=3, max_length=160, description="跨网关委托键，例如 CTP.12345"),
    ],
) -> Response:
    """撤销一条委托；成功时返回空体 204，委托不存在返回 404。"""
    await service.cancel_order(order_key)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
