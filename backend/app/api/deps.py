"""FastAPI 依赖注入定义。

集中存放依赖类型别名，endpoint 直接标注使用，例如::

    async def endpoint(db: SessionDep, service: ItemServiceDep) -> ...:
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from typing import Annotated

from fastapi import Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.database import get_db
from app.core.exceptions import ServiceUnavailableError
from app.services.backtest.query import BacktestResultQueryService
from app.services.backtest.task_service import TaskExecutor
from app.services.item import ItemService
from app.services.market_store import MarketStore
from app.services.trading.market_data import MarketDataService
from app.services.trading.orders import TradingOrderService
from app.services.trading.queries import MarketQueryService, TradingQueryService
from app.services.trading.runtime import TradingRuntime

# ---------------------------------------------------------------- 基础设施依赖
SessionDep = Annotated[AsyncSession, Depends(get_db)]
SettingsDep = Annotated[Settings, Depends(get_settings)]


# ---------------------------------------------------------------- 分页依赖
@dataclass(frozen=True, slots=True)
class PaginationParams:
    """统一分页参数。"""

    page: int
    page_size: int

    @property
    def offset(self) -> int:
        return (self.page - 1) * self.page_size


def get_pagination(
    page: Annotated[int, Query(ge=1, description="页码，从 1 开始")] = 1,
    page_size: Annotated[int, Query(ge=1, le=100, description="每页数量，最大 100")] = 20,
) -> PaginationParams:
    return PaginationParams(page=page, page_size=page_size)


PaginationDep = Annotated[PaginationParams, Depends(get_pagination)]


def get_market_pagination(
    page: Annotated[int, Query(ge=1, description="页码，从 1 开始")] = 1,
    page_size: Annotated[
        int,
        Query(ge=1, le=5000, description="每页数量；行情区间查询通常较大，上限 5000"),
    ] = 500,
) -> PaginationParams:
    return PaginationParams(page=page, page_size=page_size)


MarketPaginationDep = Annotated[PaginationParams, Depends(get_market_pagination)]


# ---------------------------------------------------------------- 业务依赖
def get_item_service(session: SessionDep) -> ItemService:
    """为单次请求构造示例资源 service。"""
    return ItemService(session)


ItemServiceDep = Annotated[ItemService, Depends(get_item_service)]


# ---------------------------------------------------------------- 交易运行时依赖
def get_runtime(request: Request) -> TradingRuntime:
    """从 lifespan 注入的 ``app.state`` 取交易运行时。"""
    runtime = getattr(request.app.state, "runtime", None)
    if runtime is None:
        raise ServiceUnavailableError("交易运行时未初始化", code="RUNTIME_NOT_READY")

    return runtime


RuntimeDep = Annotated[TradingRuntime, Depends(get_runtime)]


# ---------------------------------------------------------------- 行情库依赖
@lru_cache(maxsize=1)
def get_market_store() -> MarketStore:
    """行情库单例：Parquet 数据集 + 一个 DuckDB 连接，进程内只建一次。

    数据集根目录来自 ``Settings.market_root``（环境变量 ``MARKET_ROOT``）。
    DuckDB 是进程内库、连接不跨进程复用，因此用一个模块级 ``lru_cache`` 而不是
    ``app.state``：测试可以用 ``dependency_overrides`` 换成 ``tmp_path`` 下的微型数据集。
    """
    try:
        # Web 只读查询不能触发行情事务恢复。
        return MarketStore(get_settings().market_root, recover=False)
    except (ValueError, OSError) as exc:
        raise ServiceUnavailableError(
            "行情库暂不可读，请核对结构和待处理事务", code="MARKET_STORE_UNAVAILABLE"
        ) from exc


MarketStoreDep = Annotated[MarketStore, Depends(get_market_store)]


def get_market_query_service(store: MarketStoreDep) -> MarketQueryService:
    return MarketQueryService(store)


MarketQueryServiceDep = Annotated[MarketQueryService, Depends(get_market_query_service)]


def get_trading_query_service(
    session: SessionDep,
    runtime: RuntimeDep,
) -> TradingQueryService:
    return TradingQueryService(session, runtime.oms)


TradingQueryServiceDep = Annotated[
    TradingQueryService,
    Depends(get_trading_query_service),
]


def get_trading_order_service(
    session: SessionDep,
    runtime: RuntimeDep,
) -> TradingOrderService:
    return TradingOrderService(session, runtime)


TradingOrderServiceDep = Annotated[
    TradingOrderService,
    Depends(get_trading_order_service),
]


def get_market_data_service(runtime: RuntimeDep) -> MarketDataService:
    return MarketDataService(runtime)


MarketDataServiceDep = Annotated[
    MarketDataService,
    Depends(get_market_data_service),
]


# ---------------------------------------------------------------- 回测结果依赖
def get_backtest_result_query_service(
    settings: SettingsDep,
) -> BacktestResultQueryService:
    """按配置的结果根目录构造只读结果查询服务（列表 / 详情共用）；未配置时返回 503。"""
    return BacktestResultQueryService(settings.backtest_result_root)


BacktestResultQueryServiceDep = Annotated[
    BacktestResultQueryService,
    Depends(get_backtest_result_query_service),
]


# ---------------------------------------------------------------- 回测任务依赖
def get_backtest_task_executor(request: Request) -> TaskExecutor | None:
    """取应用生命周期启动的后台执行器或测试显式注入的执行器；不可用时返回 ``None``。"""
    executor = getattr(request.app.state, "backtest_task_executor", None)
    if executor is None or not callable(executor):
        return None
    return executor


BacktestTaskExecutorDep = Annotated[
    TaskExecutor | None,
    Depends(get_backtest_task_executor),
]
