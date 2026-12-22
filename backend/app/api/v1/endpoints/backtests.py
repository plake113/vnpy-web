"""回测结果 API：只读查询已发布结果包的列表与单次详情（issue #82 / #83）。

数据来自 ``Settings.backtest_result_root`` 下已发布的六文件结果包，服务只做安全发现、
契约校验与字段投影；不访问数据库或行情库，不重跑策略、不重算指标，也不提供写入入口。
路径参数只作为运行标识精确匹配 manifest 的 ``run_id``，不会拼进文件系统路径。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Path

from app.api.deps import BacktestResultQueryServiceDep, PaginationDep
from app.schemas.backtest import (
    BacktestResultDetailRead,
    BacktestResultListItemRead,
)
from app.schemas.common import Page

router = APIRouter()


@router.get(
    "",
    response_model=Page[BacktestResultListItemRead],
    summary="分页查询已发布回测结果列表",
)
def list_backtest_results(
    service: BacktestResultQueryServiceDep,
    pagination: PaginationDep,
) -> Page[BacktestResultListItemRead]:
    """按创建时间降序、同时间按运行标识升序分页返回有效结果摘要。"""
    return service.list_results(
        page=pagination.page,
        page_size=pagination.page_size,
    )


@router.get(
    "/{run_id}",
    response_model=BacktestResultDetailRead,
    summary="按运行标识查询已发布回测结果详情",
)
def get_backtest_result(
    service: BacktestResultQueryServiceDep,
    run_id: Annotated[
        str,
        Path(
            min_length=1,
            max_length=256,
            description="结果包运行标识（只读精确匹配，不接受文件路径）",
        ),
    ],
) -> BacktestResultDetailRead:
    """只读返回运行身份、策略参数、区间、规格、假设、快照、归属摘要与指标。"""
    return service.get_result_detail(run_id)
