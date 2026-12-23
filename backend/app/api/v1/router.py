"""v1 路由聚合。"""

from __future__ import annotations

from fastapi import APIRouter

from app.api.v1.endpoints import (
    backtest_strategies,
    backtest_tasks,
    backtests,
    health,
    items,
    market,
    trading,
    ws,
)

router = APIRouter()

router.include_router(health.router, prefix="/health", tags=["health"])
router.include_router(items.router, prefix="/items", tags=["items"])
router.include_router(market.router, prefix="/market", tags=["market"])
router.include_router(
    backtest_strategies.router,
    prefix="/backtest-strategies",
    tags=["backtest-strategies"],
)
router.include_router(
    backtest_tasks.router,
    prefix="/backtest-tasks",
    tags=["backtest-tasks"],
)
router.include_router(backtests.router, prefix="/backtests", tags=["backtests"])
router.include_router(trading.router, tags=["trading"])
router.include_router(ws.router, tags=["ws"])
