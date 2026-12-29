"""回测结果 API：只读查询已发布结果包的列表、详情、逐日 / 持仓 / 执行 / 平仓交易明细
与离线对比（#82 / #83 / #84 / #85 / #86 / #87 / #88 / #89）。

数据来自 ``Settings.backtest_result_root`` 下已发布的六文件结果包，服务只做安全发现、
契约校验与字段投影；仅独立的复盘核验入口读取当前行情，不重跑策略、不重算指标。
路径参数只作为运行标识精确匹配 manifest 的 ``run_id``，不会拼进文件系统路径。
列表支持按策略标识、策略版本、标的与运行创建时间范围组合筛选，筛选条件取交集。
对比接口按基准 A、候选 B 次序接收两个运行标识，复用 CLI ``compare`` 的只读校验与
对比计算，不返回本机路径。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Path, Query, Response

from app.api.deps import BacktestResultQueryServiceDep, PaginationDep, SettingsDep
from app.schemas.backtest import (
    BacktestComparisonRead,
    BacktestDailyRecordRead,
    BacktestExecutionRecordRead,
    BacktestPositionRecordRead,
    BacktestReplayRead,
    BacktestResultDetailRead,
    BacktestResultListFilters,
    BacktestResultListItemRead,
    BacktestTradeRecordRead,
)
from app.schemas.common import Page
from app.services.backtest.replay import read_replay

router = APIRouter()


@router.get(
    "",
    response_model=Page[BacktestResultListItemRead],
    summary="筛选并分页查询已发布回测结果列表",
)
def list_backtest_results(
    service: BacktestResultQueryServiceDep,
    pagination: PaginationDep,
    filters: Annotated[BacktestResultListFilters, Query()],
) -> Page[BacktestResultListItemRead]:
    """按可选策略 / 版本 / 标的 / 创建时间筛选，再按创建时间降序、同时间按运行标识升序分页。"""
    return service.list_results(
        page=pagination.page,
        page_size=pagination.page_size,
        strategy_id=filters.strategy_id,
        strategy_version=filters.strategy_version,
        instrument_key=filters.instrument_key,
        created_from=filters.created_from,
        created_to=filters.created_to,
    )


@router.get(
    "/compare",
    response_model=BacktestComparisonRead,
    summary="按基准 A / 候选 B 运行标识离线对比两个已发布结果包",
)
def compare_backtest_results(
    service: BacktestResultQueryServiceDep,
    base_run_id: Annotated[
        str,
        Query(
            min_length=1,
            max_length=256,
            description="基准侧（A）结果包运行标识（只读精确匹配，不接受文件路径）",
        ),
    ],
    candidate_run_id: Annotated[
        str,
        Query(
            min_length=1,
            max_length=256,
            description="候选侧（B）结果包运行标识（只读精确匹配，不接受文件路径）",
        ),
    ],
) -> BacktestComparisonRead:
    """只读返回两侧身份、条件与策略差异、可比性、六项指标差值与首次执行差异。"""
    return service.compare_results(
        base_run_id=base_run_id,
        candidate_run_id=candidate_run_id,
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


@router.get("/{run_id}/replay", summary="只读核验历史运行与本次复盘日线")
def get_backtest_replay(
    service: BacktestResultQueryServiceDep,
    settings: SettingsDep,
    response: Response,
    run_id: Annotated[str, Path(min_length=1, max_length=256)],
) -> BacktestReplayRead:
    """仅对响应内的日线给出结论，历史结果查询仍可独立离线使用。"""
    response.headers["Cache-Control"] = "no-store"
    return read_replay(service.get_result_detail(run_id), settings.market_root)


@router.get(
    "/{run_id}/daily",
    response_model=Page[BacktestDailyRecordRead],
    summary="按运行标识分页查询逐日净值与双曲线回撤",
)
def list_backtest_daily(
    service: BacktestResultQueryServiceDep,
    pagination: PaginationDep,
    run_id: Annotated[
        str,
        Path(
            min_length=1,
            max_length=256,
            description="结果包运行标识（只读精确匹配，不接受文件路径）",
        ),
    ],
) -> Page[BacktestDailyRecordRead]:
    """按会话时间升序分页返回逐日落盘记录与两条曲线各自的峰值 / 回撤。"""
    return service.list_daily_records(
        run_id,
        page=pagination.page,
        page_size=pagination.page_size,
    )


@router.get(
    "/{run_id}/positions",
    response_model=Page[BacktestPositionRecordRead],
    summary="按运行标识分页查询逐日持仓明细",
)
def list_backtest_positions(
    service: BacktestResultQueryServiceDep,
    pagination: PaginationDep,
    run_id: Annotated[
        str,
        Path(
            min_length=1,
            max_length=256,
            description="结果包运行标识（只读精确匹配，不接受文件路径）",
        ),
    ],
) -> Page[BacktestPositionRecordRead]:
    """按会话时间升序分页返回各交易日收盘在场批次，同会话保留原始批次顺序。"""
    return service.list_position_records(
        run_id,
        page=pagination.page,
        page_size=pagination.page_size,
    )


@router.get(
    "/{run_id}/executions",
    response_model=Page[BacktestExecutionRecordRead],
    summary="按运行标识分页查询执行事件账本",
)
def list_backtest_executions(
    service: BacktestResultQueryServiceDep,
    pagination: PaginationDep,
    run_id: Annotated[
        str,
        Path(
            min_length=1,
            max_length=256,
            description="结果包运行标识（只读精确匹配，不接受文件路径）",
        ),
    ],
) -> Page[BacktestExecutionRecordRead]:
    """按账本序号升序分页返回执行事件，保留同会话执行次序与非成交事件原因。"""
    return service.list_execution_records(
        run_id,
        page=pagination.page,
        page_size=pagination.page_size,
    )


@router.get(
    "/{run_id}/trades",
    response_model=Page[BacktestTradeRecordRead],
    summary="按运行标识分页查询平仓交易明细",
)
def list_backtest_trades(
    service: BacktestResultQueryServiceDep,
    pagination: PaginationDep,
    run_id: Annotated[
        str,
        Path(
            min_length=1,
            max_length=256,
            description="结果包运行标识（只读精确匹配，不接受文件路径）",
        ),
    ],
) -> Page[BacktestTradeRecordRead]:
    """按原始平仓顺序分页返回平仓交易，保留部分平仓逐笔明细与持仓跨度。"""
    return service.list_trade_records(
        run_id,
        page=pagination.page,
        page_size=pagination.page_size,
    )
