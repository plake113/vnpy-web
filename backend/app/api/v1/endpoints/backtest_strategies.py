"""离线策略目录 API（issue #116，BT03）。

``GET /api/v1/backtest-strategies`` 只读返回已登记日线策略的版本、用途、周期、
静态窗口下限、参数声明与关联约束，沿用统一 ``Page`` 分页。查询不依赖数据库、
行情库、结果根或写入开关，也不产生任何文件写入。
"""

from __future__ import annotations

from fastapi import APIRouter

from app.api.deps import PaginationDep
from app.schemas.backtest_workflow import BacktestStrategyCatalogItemRead
from app.schemas.common import Page
from app.services.backtest.strategy_discovery import list_backtest_strategies

router = APIRouter()


@router.get(
    "",
    response_model=Page[BacktestStrategyCatalogItemRead],
    summary="离线分页查询已登记日线策略及参数声明",
)
def list_strategy_catalog(
    pagination: PaginationDep,
) -> Page[BacktestStrategyCatalogItemRead]:
    """按策略标识与版本升序稳定分页返回离线策略声明、参数范围与关联约束。"""
    return list_backtest_strategies(
        page=pagination.page,
        page_size=pagination.page_size,
    )
