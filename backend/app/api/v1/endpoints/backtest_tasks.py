"""回测任务 API：离线预检、任务受理、任务列表与详情。

涉及 issue #117、#118、#119、#120、#131、#135、#139、#140。

- ``POST /api/v1/backtest-tasks/validate`` 只做离线配置预检：读取原始 JSON 请求体
  以保留重复键语义，校验配置结构、策略参数、日期顺序与最小观察窗口，返回规范化
  请求与仍需在运行时核对的数据项。不访问数据库、行情库或结果根，不创建任务、
  不占执行名额、不写任何文件；
- ``POST /api/v1/backtest-tasks`` 复用同一套预检并校验必填 ``Idempotency-Key``，
  再检查 ``BACKTEST_TASKS_ENABLED`` 写入开关与结果根可用 / 可写性：请求或请求头
  错误返回 ``422`` 字段级反馈，写入门禁不满足返回可区分的 ``503``，均不写任务、
  旁路目录或结果文件。取得唯一执行名额后把任务标识、规范化请求、提交键与创建
  时间原子写入结果根的隐藏状态文件并返回 ``202``（同键同配置重放返回 ``200``）；
  重放先按提交结构归一化并在状态锁内只读查找已受理记录，运行中与终态均返回原任务，
  忽略对象键顺序与十进制尾零，且不要求原策略仍登记或执行器仍可用；同键异参（含显式
  ``price_tick`` 改为省略或复跑来源改变）或已有运行中的活动任务返回 ``409``；显式
  ``source_task_id`` 只做直接关联（未知来源返回 ``404 BACKTEST_TASK_NOT_FOUND``，
  非终态来源返回 ``409 BACKTEST_SOURCE_NOT_TERMINAL``），不合并来源配置，也不继承
  其账户、持仓、进度、错误或更早来源；复跑任务按当下元数据与行情重新校验并生成
  新任务标识与新运行标识，不改写原任务记录或结果包；活动任务发布待核对时
  新提交返回 ``503 BACKTEST_TASK_RECOVERY_REQUIRED``；状态写入失败返回 ``503`` 且
  不确认受理；执行器启动失败时任务保留为可查的 ``failed`` 并释放名额。开启写开关时应用生命
  周期在启动后台执行器前核对原执行者是否仍在运行：取得执行名额确认原执行者已退出后，
  把遗留的 ``accepted`` / ``running`` 记为 ``interrupted`` 并保留脱敏原因、
  ``cancel_requested`` 收尾为 ``cancelled``（不自动续跑，不凭进程号或超时判断）；
  其他进程仍持有执行名额时不接管。再次接单前同样核对，只读查询与只读重放不触发恢复。
  开启写开关时应用生命周期启动后台执行器：请求在受理记录落盘后返回 ``202``，
  后台独立管理数据库会话与行情读取资源，发布前保存内部发布意图，核对唯一完整结果包
  后才暴露 ``run_id``；执行器不可用时通过门禁仍返回
  ``503 BACKTEST_TASK_STORAGE_UNAVAILABLE``；
- ``GET /api/v1/backtest-tasks`` 只读筛选并分页返回历史任务摘要（状态 / 策略标识 /
  标的复合键组合取交集，按创建时间降序、同刻按任务标识升序，先筛选后分页），
  不要求写开关或执行器，不访问数据库或行情库，不触发恢复、发布或重算，也不写状态；
- ``GET /api/v1/backtest-tasks/{task_id}`` 只读查询任务记录（不要求写开关或执行器，
  不把标识拼入文件路径）；未知标识返回 ``404 BACKTEST_TASK_NOT_FOUND``；
- ``POST /api/v1/backtest-tasks/{task_id}/cancel`` 取消尚未发布的任务：``accepted``
  直接转为 ``cancelled``（``200``，``started_at = null``、``finished_at`` 有值、无结果）
  并释放执行名额，使迟到的启动回调不再迁移；``running`` 转为 ``cancel_requested``
  （``202``）并保留名额，工作单元在读取行情前后、会话边界与打包前后检查取消并安全
  停止为 ``cancelled``（保留最后阶段、无可见结果、恢复名额），清理完成前新提交仍提示
  忙，取消后即使计算报错也按已受理取消结束；重复取消保持幂等（取消中 ``202``、已取消
  ``200``）；未知标识返回 ``404 BACKTEST_TASK_NOT_FOUND``，``publishing`` 与其余终态
  返回 ``409 BACKTEST_CANCEL_TOO_LATE``。取消不删除任务、结果或历史，不改写旧结果包。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Header, Query, Request, Response
from starlette.concurrency import run_in_threadpool

from app.api.deps import (
    BacktestTaskExecutorDep,
    PaginationDep,
    SettingsDep,
)
from app.core.exceptions import ConflictError, ServiceUnavailableError
from app.core.logging import get_request_id
from app.schemas.backtest_workflow import (
    BacktestPreflightRead,
    BacktestTaskErrorRead,
    BacktestTaskListFilters,
    BacktestTaskProgressRead,
    BacktestTaskRead,
    BacktestTaskRequestRead,
    BacktestTaskSummaryRead,
    BacktestTaskValidateRequest,
)
from app.schemas.common import Page
from app.services.backtest.preflight import validate_backtest_preflight
from app.services.backtest.task_service import BacktestTaskService
from app.services.backtest.task_store import (
    BacktestTaskRecord,
    BacktestTaskStore,
    TaskStatus,
)
from app.services.backtest.task_submission import (
    BACKTEST_TASK_STORAGE_UNAVAILABLE,
    IDEMPOTENCY_KEY_HEADER,
    ensure_task_write_ready,
    probe_task_submission_replay,
    resolve_task_query_root,
    validate_task_submission,
)

router = APIRouter()

_REQUEST_BODY_SCHEMA = BacktestTaskValidateRequest.model_json_schema()


def _task_read(record: BacktestTaskRecord) -> BacktestTaskRead:
    request_payload = dict(record.request)
    if request_payload.get("price_tick") is None:
        # 提交时省略 price_tick 的任务，其详情请求也省略该字段，复制出的配置
        # 可直接作为新提交（显式 JSON null 仍会被预检拒绝）。
        request_payload.pop("price_tick", None)
    request = BacktestTaskRequestRead.model_validate(request_payload)
    error: BacktestTaskErrorRead | None = None
    if record.error is not None:
        payload: dict[str, object] = {
            "code": record.error.code,
            "message": record.error.message,
        }
        if record.error.details is not None:
            payload["details"] = dict(record.error.details)
        error = BacktestTaskErrorRead.model_validate(payload)
    return BacktestTaskRead(
        task_id=record.task_id,
        request_id=record.request_id,
        status=record.status.value,
        stage=None if record.stage is None else record.stage.value,
        request=request,
        progress=BacktestTaskProgressRead(
            completed_sessions=record.progress.completed_sessions,
            total_sessions=record.progress.total_sessions,
        ),
        can_cancel=record.can_cancel,
        recovery_required=record.recovery_required,
        run_id=record.run_id,
        error=error,
        created_at=record.created_at,
        started_at=record.started_at,
        updated_at=record.updated_at,
        finished_at=record.finished_at,
    )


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
    response_model=BacktestTaskRead,
    response_model_exclude_unset=True,
    status_code=202,
    summary="提交单次日线回测任务（写入预检、幂等受理与状态记录）",
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": _REQUEST_BODY_SCHEMA}},
        }
    },
    responses={
        200: {"description": "相同 Idempotency-Key 与规范化配置的重放，返回原任务"},
        202: {
            "description": (
                "任务已受理并持久化；Location 指向 GET /backtest-tasks/{task_id}"
            )
        },
        409: {
            "description": (
                "同一提交键对应不同配置，或当前结果根已有运行中的活动任务"
            )
        },
        422: {"description": "请求字段或 Idempotency-Key 校验失败"},
        503: {
            "description": (
                "任务写入未开启、结果根不可用 / 不可写、任务状态存储不可用、"
                "发布待核对或后台执行器不可用"
            )
        },
    },
)
async def create_backtest_task(
    request: Request,
    response: Response,
    settings: SettingsDep,
    executor: BacktestTaskExecutorDep,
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
) -> BacktestTaskRead:
    """校验提交、取得唯一名额并持久化任务记录，再由执行器接管。

    回执丢失后的同键重放先按提交结构归一化并在状态锁内只读查找，命中时直接
    返回原任务，不要求原策略仍登记、执行器仍可用或重新执行；结构非法或未命中
    才进入完整预检与受理流程。受理取得执行名额时若原执行者已退出，先收尾其遗留
    未发布活动任务再确认本次受理。
    """
    raw = await request.body()
    return await run_in_threadpool(
        _submit, raw, response, settings, executor, idempotency_key,
        getattr(request.state, "request_id", None),
    )


def _submit(
    raw: bytes,
    response: Response,
    settings: SettingsDep,
    executor: BacktestTaskExecutorDep,
    idempotency_key: str,
    submission_request_id: str | None,
) -> BacktestTaskRead:
    """线程池内完成阻塞的状态锁、文件扫描与原子落盘。"""
    probe = probe_task_submission_replay(raw, idempotency_key)
    if probe is not None:
        try:
            replay_root = resolve_task_query_root(settings)
            replay_record = BacktestTaskService(
                BacktestTaskStore(replay_root)
            ).replay_existing(
                probe.idempotency_key,
                probe.canonical_request,
            )
        except ConflictError as exc:
            ensure_task_write_ready(settings)
            raise exc
        except ServiceUnavailableError:
            replay_record = None
        if replay_record is not None:
            ensure_task_write_ready(settings)
            response.status_code = 200
            response.headers["Location"] = (
                f"{settings.api_v1_prefix}/backtest-tasks/"
                f"{replay_record.task_id}"
            )
            return _task_read(replay_record)

    prepared = validate_task_submission(raw, idempotency_key)
    root = ensure_task_write_ready(settings)
    if executor is None:
        raise ServiceUnavailableError(
            "回测任务后台执行器不可用，无法确认本次受理",
            code=BACKTEST_TASK_STORAGE_UNAVAILABLE,
        )
    service = BacktestTaskService(BacktestTaskStore(root), executor)
    if not isinstance(submission_request_id, str) or not submission_request_id:
        submission_request_id = get_request_id()
    outcome = service.submit(prepared, request_id=submission_request_id)
    response.status_code = 202 if outcome.created else 200
    response.headers["Location"] = (
        f"{settings.api_v1_prefix}/backtest-tasks/{outcome.record.task_id}"
    )
    return _task_read(outcome.record)


@router.get(
    "",
    response_model=Page[BacktestTaskSummaryRead],
    summary="筛选并分页查询历史回测任务列表",
    responses={
        422: {"description": "筛选条件或分页参数校验失败"},
        503: {"description": "结果根未配置 / 不可用或任务状态存储不可用"},
    },
)
def list_backtest_tasks(
    settings: SettingsDep,
    pagination: PaginationDep,
    filters: Annotated[BacktestTaskListFilters, Query()],
) -> Page[BacktestTaskSummaryRead]:
    """按状态 / 策略 / 标的交集筛选后，按创建时间降序、同刻任务标识升序分页。"""
    root = resolve_task_query_root(settings)
    service = BacktestTaskService(BacktestTaskStore(root))
    status = None if filters.status is None else TaskStatus(filters.status)
    return service.list_tasks(
        page=pagination.page,
        page_size=pagination.page_size,
        status=status,
        strategy_id=filters.strategy_id,
        instrument_key=filters.instrument_key,
    )


@router.post(
    "/{task_id}/cancel",
    response_model=BacktestTaskRead,
    response_model_exclude_unset=True,
    summary="取消尚未发布的回测任务",
    responses={
        200: {"description": "任务已取消（accepted 首次取消或已取消后重复取消）"},
        202: {"description": "运行中的任务已受理取消，等待安全停止"},
        404: {"description": "未找到指定任务"},
        409: {"description": "任务已进入发布或终态，无法取消"},
        503: {
            "description": (
                "任务写入未开启、结果根不可用或任务状态存储不可用"
            )
        },
    },
)
def cancel_backtest_task(
    task_id: str,
    response: Response,
    settings: SettingsDep,
) -> BacktestTaskRead:
    """取消尚未发布的任务；不删除任务、结果或历史，也不改写旧结果包。"""
    root = ensure_task_write_ready(settings)
    service = BacktestTaskService(BacktestTaskStore(root))
    record = service.cancel_task(task_id)
    response.status_code = (
        202 if record.status is TaskStatus.CANCEL_REQUESTED else 200
    )
    return _task_read(record)


@router.get(
    "/{task_id}",
    response_model=BacktestTaskRead,
    response_model_exclude_unset=True,
    summary="查询单次回测任务详情",
    responses={
        404: {"description": "未找到指定任务"},
        503: {"description": "结果根未配置 / 不可用或任务状态存储不可用"},
    },
)
def get_backtest_task(
    task_id: str,
    settings: SettingsDep,
) -> BacktestTaskRead:
    """按任务标识只读返回任务记录；不把标识拼入文件路径。"""
    root = resolve_task_query_root(settings)
    service = BacktestTaskService(BacktestTaskStore(root))
    return _task_read(service.get_task(task_id))
