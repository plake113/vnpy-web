"""回测任务 API：配置预检入口（issue #117，BT04）。

``POST /api/v1/backtest-tasks/validate`` 只做离线配置预检：读取原始 JSON 请求体
以保留重复键语义，校验配置结构、策略参数、日期顺序与最小观察窗口，返回规范化
请求与仍需在运行时核对的数据项。不访问数据库、行情库或结果根，不创建任务、
不占执行名额、不写任何文件。
"""

from __future__ import annotations

from fastapi import APIRouter, Request

from app.schemas.backtest_workflow import (
    BacktestPreflightRead,
    BacktestTaskValidateRequest,
)
from app.services.backtest.preflight import validate_backtest_preflight

router = APIRouter()

_REQUEST_BODY_SCHEMA = BacktestTaskValidateRequest.model_json_schema()


@router.post(
    "/validate",
    response_model=BacktestPreflightRead,
    response_model_exclude_unset=True,
    summary="离线预检回测配置并返回规范化请求与实际最小观察窗口",
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": _REQUEST_BODY_SCHEMA}},
        }
    },
)
async def validate_backtest_task(request: Request) -> BacktestPreflightRead:
    """校验策略、参数、标的、日期与交易条件，返回规范化配置与最小窗口要求。"""
    raw = await request.body()
    return validate_backtest_preflight(raw)
