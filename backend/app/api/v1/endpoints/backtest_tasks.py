"""回测任务 API：离线配置预检与任务提交写入门禁（issue #117、#118、#119）。

- ``POST /api/v1/backtest-tasks/validate`` 只做离线配置预检：读取原始 JSON 请求体
  以保留重复键语义，校验配置结构、策略参数、日期顺序与最小观察窗口，返回规范化
  请求与仍需在运行时核对的数据项。不访问数据库、行情库或结果根，不创建任务、
  不占执行名额、不写任何文件；
- ``POST /api/v1/backtest-tasks`` 复用同一套预检并校验必填 ``Idempotency-Key``，
  再检查 ``BACKTEST_TASKS_ENABLED`` 写入开关与结果根可用 / 可写性：请求或请求头
  错误返回 ``422`` 字段级反馈，写入门禁不满足返回可区分的 ``503``，均不写任务、
  旁路目录或结果文件。任务持久化与后台执行由后续票接入，当前通过门禁后返回
  ``503 BACKTEST_TASK_STORAGE_UNAVAILABLE``，不假装已受理。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Header, Request

from app.api.deps import SettingsDep
from app.core.exceptions import ServiceUnavailableError
from app.schemas.backtest_workflow import (
    BacktestPreflightRead,
    BacktestTaskValidateRequest,
)
from app.services.backtest.preflight import validate_backtest_preflight
from app.services.backtest.task_submission import (
    BACKTEST_TASK_STORAGE_UNAVAILABLE,
    IDEMPOTENCY_KEY_HEADER,
    ensure_task_write_ready,
    validate_task_submission,
)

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


@router.post(
    "",
    summary="提交单次日线回测任务（写入门禁与请求校验）",
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": _REQUEST_BODY_SCHEMA}},
        }
    },
    responses={
        422: {"description": "请求字段或 Idempotency-Key 校验失败"},
        503: {
            "description": (
                "任务写入未开启、结果根不可用 / 不可写或任务状态存储尚未就绪"
            )
        },
    },
)
async def create_backtest_task(
    request: Request,
    settings: SettingsDep,
    idempotency_key: Annotated[
        str,
        Header(
            alias=IDEMPOTENCY_KEY_HEADER,
            description=(
                "客户端为一次提交生成的非空标识，限 1–128 个 ASCII 字母、数字、"
                "点、下划线或连字符；不可用 request_id 代替"
            ),
        ),
    ],
) -> None:
    """复用预检与提交键校验，再执行写入开关与结果根写入门禁。"""
    raw = await request.body()
    validate_task_submission(raw, idempotency_key)
    ensure_task_write_ready(settings)
    raise ServiceUnavailableError(
        "回测任务状态记录尚未接入，无法确认本次受理",
        code=BACKTEST_TASK_STORAGE_UNAVAILABLE,
    )
