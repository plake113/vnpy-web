"""回测任务受理服务：唯一执行名额、幂等去重、恢复核对与启动失败留痕（issue #120 / #135）。

受理顺序固定为：

1. 请求与 ``Idempotency-Key`` 已由 :mod:`task_submission` 完成字段级预检；
2. 在状态锁内读取最新任务状态，先按提交键判断幂等重放或冲突，再核对显式复跑来源
   任务（不存在返回 ``404``，尚未进入终态返回 ``409 BACKTEST_SOURCE_NOT_TERMINAL``；
   来源只做关联，不合并旧配置，重放不重新解析来源），随后非阻塞尝试取得该结果根的
   唯一执行名额：名额被占说明原执行者或其他进程仍在运行，按当前活动任务
   返回 ``409`` 忙或 ``503 BACKTEST_TASK_RECOVERY_REQUIRED``，不接管、不写状态、
   不消耗新提交键；名额空闲说明原执行者已退出（仅凭跨进程执行锁释放判断，不依赖
   进程号或超时），在同一状态锁内复核最新状态与提交键，把遗留活动任务按恢复规则
   处理（``accepted`` / ``running`` 记 ``interrupted`` 并保留脱敏原因，
   ``cancel_requested`` 收尾为 ``cancelled``，``publishing`` 按实际可见结果补记
   ``succeeded`` / ``interrupted`` 或保留待核对并落盘原因，不自动续跑），若仍有
   无法确认的待核对活动任务则落盘后按当前状态拒绝新提交；否则把新 ``accepted``
   任务（任务标识、规范化请求、提交键、创建时间与当前活动任务标识）与恢复结果
   一并原子写入隐藏状态文件并确认受理；写入失败释放名额并返回 ``503``，不确认受理、
   不消费提交键；
3. 在状态锁外调用可注入执行器。执行器启动抛错时，任务在状态锁内迁移为
   ``failed``（开始时间为空、无运行标识、错误码稳定），随后释放执行名额；
   执行器正常返回则保持活动状态，由后续后台执行流程更新并释放名额。

恢复核对另有两个触发点：应用生命周期启动时调用 :func:`recover_abandoned_task`
（见 :mod:`app.main`），后台工作单元异常退出释放名额后立即尝试同样核对。只读查询
接口与只读重放不触发恢复或文件修复。生产环境由应用生命周期启动后台执行器（见
:mod:`task_execution`）；没有可用执行器时入口仍明确返回
``503 BACKTEST_TASK_STORAGE_UNAVAILABLE``，测试可显式注入或禁用执行器以控制执行时机。
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import uuid
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.core.exceptions import (
    ConflictError,
    NotFoundError,
    ServiceUnavailableError,
)
from app.core.logging import get_request_id
from app.schemas.backtest_workflow import (
    BacktestTaskProgressRead,
    BacktestTaskSummaryRead,
)
from app.schemas.common import Page
from app.services.backtest.query import BacktestResultQueryService
from app.services.backtest.task_store import (
    BacktestTaskError,
    BacktestTaskProgress,
    BacktestTaskPublishIntent,
    BacktestTaskRecord,
    BacktestTaskState,
    BacktestTaskStore,
    TaskExecutionSlot,
    TaskStage,
    TaskStatus,
    TaskStoreError,
)
from app.services.backtest.task_submission import (
    BACKTEST_TASK_STORAGE_UNAVAILABLE,
    PreparedBacktestTaskSubmission,
)

__all__ = [
    "BACKTEST_CANCEL_TOO_LATE",
    "BACKTEST_IDEMPOTENCY_CONFLICT",
    "BACKTEST_TASK_BUSY",
    "BACKTEST_TASK_EXECUTION_FAILED",
    "BACKTEST_TASK_INTERRUPTED",
    "BACKTEST_TASK_NOT_FOUND",
    "BACKTEST_TASK_PUBLISH_FAILED",
    "BACKTEST_TASK_PUBLISH_UNCONFIRMED",
    "BACKTEST_SOURCE_NOT_TERMINAL",
    "BACKTEST_TASK_RECOVERY_REQUIRED",
    "BACKTEST_TASK_START_FAILED",
    "BacktestTaskService",
    "TaskExecutionHandle",
    "TaskExecutor",
    "TaskSubmissionOutcome",
    "TaskTransitionError",
    "process_owned_task_ids",
    "reconcile_owned_unpublished_tasks",
    "recover_abandoned_task",
]

logger = logging.getLogger(__name__)

BACKTEST_TASK_BUSY = "BACKTEST_TASK_BUSY"
BACKTEST_CANCEL_TOO_LATE = "BACKTEST_CANCEL_TOO_LATE"
BACKTEST_IDEMPOTENCY_CONFLICT = "BACKTEST_IDEMPOTENCY_CONFLICT"
BACKTEST_TASK_NOT_FOUND = "BACKTEST_TASK_NOT_FOUND"
BACKTEST_TASK_START_FAILED = "BACKTEST_TASK_START_FAILED"
BACKTEST_TASK_EXECUTION_FAILED = "BACKTEST_TASK_EXECUTION_FAILED"
BACKTEST_TASK_INTERRUPTED = "BACKTEST_TASK_INTERRUPTED"
BACKTEST_TASK_PUBLISH_FAILED = "BACKTEST_TASK_PUBLISH_FAILED"
BACKTEST_TASK_PUBLISH_UNCONFIRMED = "BACKTEST_TASK_PUBLISH_UNCONFIRMED"
BACKTEST_TASK_RECOVERY_REQUIRED = "BACKTEST_TASK_RECOVERY_REQUIRED"
BACKTEST_SOURCE_NOT_TERMINAL = "BACKTEST_SOURCE_NOT_TERMINAL"

_START_FAILED_MESSAGE = "回测任务执行器启动失败"
_INTERRUPTED_MESSAGE = "回测任务原执行进程已退出，任务已中断"
_PUBLISH_UNCONFIRMED_MESSAGE = "回测结果发布未确认，需要核对完整结果包"
_PUBLISH_UNCONFIRMED_REASON = "PUBLISH_UNCONFIRMED"

_STAGE_SEQUENCE: tuple[TaskStage, ...] = (
    TaskStage.PREPARING,
    TaskStage.LOADING,
    TaskStage.SIMULATING,
    TaskStage.PACKAGING,
    TaskStage.PUBLISHING,
)

#: 进程内已受理任务的执行名额登记表：跨 service 实例按任务标识释放名额。
_SLOT_REGISTRY_LOCK = threading.Lock()
_TASK_SLOTS: dict[str, TaskExecutionSlot] = {}


def _register_task_slot(task_id: str, slot: TaskExecutionSlot) -> None:
    with _SLOT_REGISTRY_LOCK:
        _TASK_SLOTS[task_id] = slot


def _peek_task_slot(task_id: str) -> TaskExecutionSlot | None:
    with _SLOT_REGISTRY_LOCK:
        return _TASK_SLOTS.get(task_id)


def _take_task_slot(task_id: str) -> TaskExecutionSlot | None:
    with _SLOT_REGISTRY_LOCK:
        return _TASK_SLOTS.pop(task_id, None)


def _release_slot_safely(slot: TaskExecutionSlot | None, task_id: str) -> None:
    if slot is None:
        return
    try:
        slot.release()
    except Exception:  # noqa: BLE001 - 终态已落盘，不得回退为失败
        logger.warning("回测任务终态释放执行名额异常 task_id=%s", task_id)


def process_owned_task_ids(root: Path | str) -> tuple[str, ...]:
    """返回本进程为指定物理结果根登记执行名额的任务标识。

    仅用于停服时识别本进程受理、尚未进入发布的任务；不访问状态文件，
    也不包含其他进程持有的活动任务。结果根等价路径按解析后的物理路径比较。
    """
    raw_root = Path(root)
    try:
        resolved = raw_root.resolve()
    except (OSError, RuntimeError, ValueError):
        return ()
    with _SLOT_REGISTRY_LOCK:
        items = list(_TASK_SLOTS.items())
    owned: list[str] = []
    for task_id, slot in items:
        try:
            slot_root = slot.root.resolve()
        except (OSError, RuntimeError, ValueError):
            continue
        if slot_root == resolved:
            owned.append(task_id)
    return tuple(sorted(owned))


def reconcile_owned_unpublished_tasks(
    root: Path | str,
    *,
    exclude_task_ids: Collection[str] = (),
) -> None:
    """正常停服时按取消规则收尾本进程持有名额、尚未进入发布的活动任务。

    应用生命周期在执行器停止后调用：处理测试注入执行器或已脱离当前执行器、但仍在
    本进程登记名额的 ``accepted`` / ``running`` / ``cancel_requested`` 活动任务；
    已进入 ``publishing`` 的任务保持原样等待发布完成，其他进程持有名额的任务不触碰。
    """
    try:
        store = BacktestTaskStore(root)
    except ValueError:
        return
    owned = set(process_owned_task_ids(store.root))
    if not owned:
        return
    try:
        state = store.load_state()
    except Exception as exc:  # noqa: BLE001 - 状态不可读时保持原样等待恢复
        logger.warning(
            "停服核对活动任务时状态不可读 error_type=%s",
            type(exc).__name__,
        )
        return
    active_id = state.active_task_id
    if (
        active_id is None
        or active_id in exclude_task_ids
        or active_id not in owned
    ):
        return
    record = state.tasks.get(active_id)
    if record is None or record.is_terminal:
        return
    if record.status is TaskStatus.PUBLISHING:
        return
    service = BacktestTaskService(store)
    try:
        updated = service.cancel_task(active_id)
        if updated.status is TaskStatus.CANCEL_REQUESTED:
            service.mark_cancelled(active_id)
    except ConflictError:
        # 核对期间已进入发布或终态：保持原状态等待发布核对 / 终态查询。
        return
    except Exception as exc:  # noqa: BLE001 - 保留原状态等待恢复核对
        logger.warning(
            "停服收尾本进程活动任务失败 task_id=%s error_type=%s",
            active_id,
            type(exc).__name__,
        )


@dataclass(frozen=True, slots=True)
class TaskExecutionHandle:
    """交给受控 / 后台执行器的受理上下文；执行器必须负责后续状态迁移。"""

    record: BacktestTaskRecord
    store: BacktestTaskStore
    slot: TaskExecutionSlot

    def release(self) -> None:
        """工作单元结束后移交恢复，待核对状态仍由受理服务把关。"""
        _take_task_slot(self.record.task_id)
        _release_slot_safely(self.slot, self.record.task_id)


type TaskExecutor = Callable[[TaskExecutionHandle], None]


def _executor_accepts_submissions(executor: TaskExecutor) -> bool:
    """执行器若声明受理状态则按其判断；受控测试函数保持默认受理。"""
    accepting = getattr(executor, "accepting_submissions", None)
    if accepting is None:
        return True
    return bool(accepting() if callable(accepting) else accepting)


def _executor_is_stopping(executor: TaskExecutor) -> bool:
    """执行器若声明停止状态则按其判断；受控测试函数保持未停止。"""
    stopping = getattr(executor, "is_stopping", None)
    if stopping is None:
        return False
    return bool(stopping() if callable(stopping) else stopping)


@dataclass(frozen=True, slots=True)
class TaskSubmissionOutcome:
    """一次提交的结果；``created`` 为假表示幂等重放。"""

    record: BacktestTaskRecord
    created: bool


class TaskTransitionError(RuntimeError):
    """任务状态迁移前置条件不满足或状态落盘失败；不覆盖其他终态 / 取消。"""


def _normalized_request_payload(
    prepared: PreparedBacktestTaskSubmission,
) -> dict[str, Any]:
    payload = prepared.preflight.normalized_request.model_dump(
        mode="json",
        exclude_unset=True,
    )
    return dict(payload)


def _request_digest(payload: Mapping[str, Any]) -> str:
    canonical = json.dumps(
        dict(payload),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _busy_error(active_task_id: str | None) -> ConflictError:
    return ConflictError(
        "当前结果根已有活动回测任务，请等待其结束后再提交",
        code=BACKTEST_TASK_BUSY,
        details={"active_task_id": active_task_id},
    )


def _recovery_required_error(
    record: BacktestTaskRecord,
) -> ServiceUnavailableError:
    details: dict[str, Any] = {"active_task_id": record.task_id}
    if record.error is not None and record.error.details is not None:
        reason = record.error.details.get("reason")
        if isinstance(reason, str) and reason.strip():
            details["reason"] = reason
    return ServiceUnavailableError(
        "回测结果发布待核对，需完成恢复核对后才能提交新任务",
        code=BACKTEST_TASK_RECOVERY_REQUIRED,
        details=details,
    )


def _active_task_conflict(
    state: BacktestTaskState,
) -> ConflictError | ServiceUnavailableError | None:
    """活动任务占用名额时的拒绝：发布待核对返回 503，其余运行中返回 409。"""
    if state.active_task_id is None:
        return None
    record = state.tasks.get(state.active_task_id)
    if record is not None and record.recovery_required:
        return _recovery_required_error(record)
    return _busy_error(state.active_task_id)


def _idempotency_conflict_error() -> ConflictError:
    return ConflictError(
        "同一 Idempotency-Key 对应不同的提交配置",
        code=BACKTEST_IDEMPOTENCY_CONFLICT,
    )


def _match_existing_submission(
    existing: BacktestTaskRecord | None,
    request_digest: str,
) -> BacktestTaskRecord | None:
    """命中已受理提交键时核对规范化摘要；一致返回原记录，不一致返回冲突。"""
    if existing is None:
        return None
    if _request_digest(dict(existing.request)) != request_digest:
        raise _idempotency_conflict_error()
    return existing


def _validate_source_task(
    request: Mapping[str, Any],
    state: BacktestTaskState,
) -> None:
    """核对显式复跑来源任务：只检查存在与终态，不合并来源配置或重用其结果。"""
    source_task_id = request.get("source_task_id")
    if source_task_id is None:
        return
    if not isinstance(source_task_id, str) or not source_task_id.strip():
        raise ValueError("source_task_id 必须是非空字符串")
    source = state.tasks.get(source_task_id)
    if source is None:
        raise NotFoundError(
            "未找到指定复跑来源任务",
            code=BACKTEST_TASK_NOT_FOUND,
            details={"source_task_id": source_task_id},
        )
    if not source.is_terminal:
        raise ConflictError(
            "复跑来源任务尚未结束，不能作为复跑来源",
            code=BACKTEST_SOURCE_NOT_TERMINAL,
            details={
                "source_task_id": source_task_id,
                "status": source.status.value,
            },
        )


def _validate_source_run(root: Path, request: Mapping[str, Any]) -> None:
    """核对显式复跑来源运行：沿用结果只读接口的发现与契约校验。

    来源可以是已有任务发布的运行，也可以是未创建任务记录的 CLI v3 结果包；
    只做只读关联，不合并来源配置、不补造任务记录。未知运行返回 ``404``，
    损坏、重复标识或不支持的 schema 版本沿用结果接口的 ``409`` 错误码。
    """
    source_run_id = request.get("source_run_id")
    if source_run_id is None:
        return
    if not isinstance(source_run_id, str) or not source_run_id.strip():
        raise ValueError("source_run_id 必须是非空字符串")
    try:
        BacktestResultQueryService(root).get_result_detail(source_run_id)
    except NotFoundError as exc:
        raise NotFoundError(
            "未找到指定复跑来源运行",
            code=exc.code,
            details={"source_run_id": source_run_id},
        ) from exc


def _storage_error() -> ServiceUnavailableError:
    return ServiceUnavailableError(
        "回测任务状态存储不可用，无法确认本次受理",
        code=BACKTEST_TASK_STORAGE_UNAVAILABLE,
    )


def _interrupted_error() -> BacktestTaskError:
    return BacktestTaskError(
        code=BACKTEST_TASK_INTERRUPTED,
        message=_INTERRUPTED_MESSAGE,
        details={"reason": "EXECUTION_PROCESS_EXITED"},
    )


def _publish_unconfirmed_error(reason: str | None) -> BacktestTaskError:
    return BacktestTaskError(
        code=BACKTEST_TASK_PUBLISH_UNCONFIRMED,
        message=_PUBLISH_UNCONFIRMED_MESSAGE,
        details={"reason": reason or _PUBLISH_UNCONFIRMED_REASON},
    )


def _task_request_text(record: BacktestTaskRecord, key: str) -> str:
    """从规范化请求中读取文本字段；缺失或类型不符时返回空字符串。"""
    value = record.request.get(key)
    return value if isinstance(value, str) else ""


def _task_summary(record: BacktestTaskRecord) -> BacktestTaskSummaryRead:
    return BacktestTaskSummaryRead(
        task_id=record.task_id,
        request_id=record.request_id,
        strategy_id=_task_request_text(record, "strategy_id"),
        strategy_version=_task_request_text(record, "strategy_version"),
        instrument_key=_task_request_text(record, "instrument_key"),
        status=record.status.value,
        stage=None if record.stage is None else record.stage.value,
        progress=BacktestTaskProgressRead(
            completed_sessions=record.progress.completed_sessions,
            total_sessions=record.progress.total_sessions,
        ),
        run_id=record.run_id,
        created_at=record.created_at,
        started_at=record.started_at,
        updated_at=record.updated_at,
        finished_at=record.finished_at,
    )


class BacktestTaskService:
    """回测任务受理与只读查询；不直接访问数据库、行情库或执行回测。"""

    def __init__(
        self,
        store: BacktestTaskStore,
        executor: TaskExecutor | None = None,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if not isinstance(store, BacktestTaskStore):
            raise ValueError("store 必须是 BacktestTaskStore")
        if executor is not None and not callable(executor):
            raise ValueError("executor 必须可调用或为空")
        if clock is not None and not callable(clock):
            raise ValueError("clock 必须可调用或为空")
        self._store = store
        self._executor = executor
        self._clock = clock or (lambda: datetime.now(UTC))

    def _now(self) -> datetime:
        now = self._clock()
        if not isinstance(now, datetime):
            raise ValueError("clock 必须返回 datetime")
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("clock 必须返回带时区的 datetime")
        return now.astimezone(UTC)

    def submit(
        self,
        prepared: PreparedBacktestTaskSubmission,
        *,
        request_id: str | None = None,
    ) -> TaskSubmissionOutcome:
        """受理一次已通过预检的提交；返回任务记录与是否新建。

        ``request_id`` 为初次提交请求的追踪标识，缺省取当前请求上下文；它只写入
        任务记录供诊断追踪，不参与幂等键判定，也不会被后续轮询请求覆盖。
        """
        if not isinstance(prepared, PreparedBacktestTaskSubmission):
            raise ValueError("prepared 必须是 PreparedBacktestTaskSubmission")
        resolved_request_id = get_request_id() if request_id is None else request_id
        if (
            not isinstance(resolved_request_id, str)
            or not resolved_request_id.strip()
        ):
            raise ValueError("request_id 必须是非空字符串")
        if self._executor is None:
            raise ServiceUnavailableError(
                "回测任务后台执行器不可用，无法确认本次受理",
                code=BACKTEST_TASK_STORAGE_UNAVAILABLE,
            )
        if not _executor_accepts_submissions(self._executor):
            raise ServiceUnavailableError(
                "回测任务后台执行器正在停止，无法受理新任务",
                code=BACKTEST_TASK_STORAGE_UNAVAILABLE,
            )
        request_payload = _normalized_request_payload(prepared)
        request_digest = _request_digest(request_payload)

        slot: TaskExecutionSlot | None = None
        created_record: BacktestTaskRecord | None = None
        try:
            with self._store.state_lock():
                state = self._store.load_state_locked()
                existing = _match_existing_submission(
                    state.find_submission(prepared.idempotency_key),
                    request_digest,
                )
                if existing is not None:
                    return TaskSubmissionOutcome(record=existing, created=False)

                _validate_source_task(request_payload, state)
                _validate_source_run(self._store.root, request_payload)

                slot = self._store.try_acquire_execution_slot(state)
                if slot is None:
                    # 原执行者或其他进程仍持有执行名额：不接管活动任务，
                    # 只读按当前状态返回忙时冲突或发布待核对，不写状态。
                    conflict = _active_task_conflict(state)
                    if conflict is not None:
                        raise conflict
                    raise _busy_error(state.active_task_id)

                # 取得执行名额说明原执行者已退出（跨进程文件锁与进程内互斥锁
                # 均随执行者停止而释放）；在同一状态锁内复核最新记录：重放优先
                # 于收尾，防止覆盖其他进程已落盘的任务或重复受理同一提交键。
                latest = self._store.load_state_locked()
                existing = _match_existing_submission(
                    latest.find_submission(prepared.idempotency_key),
                    request_digest,
                )
                if existing is not None:
                    slot.release()
                    slot = None
                    return TaskSubmissionOutcome(record=existing, created=False)
                loaded = latest
                latest = self._recovered_state_locked(latest)
                if latest.active_task_id is not None:
                    # 发布结果仍无法确认时保留 publishing / 待核对并落盘原因；
                    # 未收尾的活动任务不接管，按当前状态拒绝新提交。
                    if latest is not loaded:
                        try:
                            self._store.save_state_locked(latest)
                        except (OSError, ValueError, TaskStoreError) as exc:
                            slot.release()
                            slot = None
                            raise _storage_error() from exc
                    conflict = _active_task_conflict(latest)
                    slot.release()
                    slot = None
                    if conflict is not None:
                        raise conflict
                    raise _busy_error(latest.active_task_id)

                now = self._now()
                record = BacktestTaskRecord(
                    task_id=uuid.uuid4().hex,
                    submission_key=prepared.idempotency_key,
                    request_id=resolved_request_id,
                    status=TaskStatus.ACCEPTED,
                    stage=None,
                    request=request_payload,
                    progress=BacktestTaskProgress(),
                    created_at=now,
                    updated_at=now,
                )
                new_state = latest.with_task(record, active_task_id=record.task_id)
                try:
                    self._store.save_state_locked(new_state)
                except (OSError, ValueError, TaskStoreError) as exc:
                    slot.release()
                    slot = None
                    raise _storage_error() from exc
                created_record = record
        except TaskStoreError as exc:
            if slot is not None and created_record is None:
                slot.release()
                slot = None
            raise _storage_error() from exc
        except BaseException:
            if slot is not None and created_record is None:
                slot.release()
                slot = None
            raise

        # 受理已确认，以下在状态锁外调用执行器；执行器启动失败必须可查且释放名额。
        if slot is None or created_record is None:  # pragma: no cover - 防御性兜底
            raise _storage_error()
        _register_task_slot(created_record.task_id, slot)
        handle = TaskExecutionHandle(
            record=created_record,
            store=self._store,
            slot=slot,
        )
        try:
            self._executor(handle)
        except Exception as exc:  # noqa: BLE001 - 启动失败必须转为可查记录
            if _executor_is_stopping(self._executor):
                logger.warning(
                    "回测任务受理后执行器正在停止 task_id=%s request_id=%s error_type=%s",
                    created_record.task_id,
                    created_record.request_id,
                    type(exc).__name__,
                )
                cancelled = self._finalize_startup_cancelled(
                    created_record.task_id,
                    created_record.request_id,
                )
                return TaskSubmissionOutcome(
                    record=created_record if cancelled is None else cancelled,
                    created=True,
                )
            logger.warning(
                "回测任务执行器启动失败 task_id=%s request_id=%s error_type=%s",
                created_record.task_id,
                created_record.request_id,
                type(exc).__name__,
            )
            failed = self._finalize_startup_failure(
                created_record.task_id,
                created_record.request_id,
            )
            return TaskSubmissionOutcome(
                record=created_record if failed is None else failed,
                created=True,
            )
        return TaskSubmissionOutcome(record=created_record, created=True)

    def replay_existing(
        self,
        idempotency_key: str,
        canonical_request: Mapping[str, Any],
    ) -> BacktestTaskRecord | None:
        """按提交键找回已受理任务；只读状态，不要求执行器或策略仍可用。

        未找到提交键返回 ``None``；找到但规范化配置摘要不一致抛出
        ``409 BACKTEST_IDEMPOTENCY_CONFLICT``；不触发执行、不写状态文件。
        """
        if not isinstance(idempotency_key, str) or not idempotency_key:
            raise ValueError("idempotency_key 必须是非空字符串")
        if not isinstance(canonical_request, Mapping):
            raise ValueError("canonical_request 必须是映射")
        request_digest = _request_digest(canonical_request)
        try:
            self._store.state_path.lstat()
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise _storage_error() from exc
        try:
            state = self._store.load_state()
        except TaskStoreError as exc:
            raise _storage_error() from exc
        existing = state.find_submission(idempotency_key)
        if existing is None:
            return None
        if _request_digest(dict(existing.request)) != request_digest:
            raise _idempotency_conflict_error()
        return existing

    def _recover_publishing_record_locked(
        self,
        current: BacktestTaskRecord,
        now: datetime,
    ) -> BacktestTaskRecord:
        """按实际可见结果核对原执行者退出时仍在发布中的任务。

        只认唯一匹配的六类产物与清单摘要：匹配则补记 ``succeeded`` 并沿用
        原发布意图中的 ``run_id``，不再写包；完整扫描确认无包记为
        ``interrupted``（区别于进程仍在且明确发布失败的 ``failed``）；存储
        不可读、重复标识、包损坏或摘要不符则保留发布意图并标记待核对。
        """
        # 延迟导入避免 task_service 与 task_execution 顶层循环依赖。
        from app.services.backtest import task_execution as execution_module

        intent = current.publish_intent
        if intent is None:  # pragma: no cover - 记录校验已保证 publishing 必有意图
            return current
        try:
            verification = execution_module.verify_published_package(
                self._store.root,
                intent,
            )
        except Exception:  # noqa: BLE001 - 核对异常按待核对保留发布意图
            verification = execution_module.PublishVerification(
                execution_module.PublishVerificationStatus.UNCONFIRMED,
                reason="无法核对结果根",
            )
        status = verification.status
        if status is execution_module.PublishVerificationStatus.MATCHED:
            return replace(
                current,
                status=TaskStatus.SUCCEEDED,
                run_id=intent.run_id,
                error=None,
                recovery_required=False,
                finished_at=now,
                updated_at=now,
            )
        if status is execution_module.PublishVerificationStatus.NOT_FOUND:
            return replace(
                current,
                status=TaskStatus.INTERRUPTED,
                run_id=None,
                error=_interrupted_error(),
                recovery_required=False,
                finished_at=now,
                updated_at=now,
            )
        error = _publish_unconfirmed_error(verification.reason)
        if (
            current.recovery_required
            and current.error is not None
            and current.error.to_payload() == error.to_payload()
        ):
            return current
        return replace(
            current,
            recovery_required=True,
            error=error,
            updated_at=now,
        )

    def _recovered_state_locked(self, state: BacktestTaskState) -> BacktestTaskState:
        """在已持有状态锁与执行名额时收尾原执行者已退出的活动任务。

        ``accepted`` / ``running`` 记为 ``interrupted``（保留阶段、进度与开始
        时刻并记录脱敏原因），``cancel_requested`` 收尾为 ``cancelled``；
        ``publishing`` 按实际可见结果补记成功 / 确认无包记中断 / 无法确认则保留
        发布意图并标记待核对。不自动续跑，也不写盘；无变化时返回原状态对象，
        由调用方决定是否落盘。
        """
        active_task_id = state.active_task_id
        if active_task_id is None:
            return state
        current = state.tasks.get(active_task_id)
        if current is None:
            return state
        now = self._now()
        if current.status in (TaskStatus.ACCEPTED, TaskStatus.RUNNING):
            updated = replace(
                current,
                status=TaskStatus.INTERRUPTED,
                error=_interrupted_error(),
                finished_at=now,
                updated_at=now,
            )
        elif current.status is TaskStatus.CANCEL_REQUESTED:
            updated = replace(
                current,
                status=TaskStatus.CANCELLED,
                finished_at=now,
                updated_at=now,
            )
        elif current.status is TaskStatus.PUBLISHING:
            updated = self._recover_publishing_record_locked(current, now)
            if updated is current:
                return state
        else:
            return state
        if updated.is_terminal:
            return state.with_task(updated, active_task_id=None)
        return state.with_task(updated)

    def recover_abandoned_task(self) -> BacktestTaskRecord | None:
        """应用启动或再次接单前核对原执行者是否仍在运行并收尾未发布任务。

        以非阻塞取得唯一执行名额作为判断原执行者已退出的唯一依据，不依赖进程号
        或超时：其他进程仍持有执行名额时不接管、不写状态；取得名额后在同一状态
        锁内读取最新记录，``accepted`` / ``running`` 记为 ``interrupted`` 并保留
        失败原因，``cancel_requested`` 收尾为 ``cancelled``，``publishing`` 按
        实际可见结果补记 ``succeeded`` 或记 ``interrupted``，无法确认时保留
        发布意图并标记待核对；不自动续跑，终态保持不变且重复核对不写状态。
        """
        active_task_id: str | None = None
        recovered: BacktestTaskState | None = None
        try:
            # 首次启动且尚未建立状态时，不为一次空核对初始化锁文件。
            try:
                self._store.state_path.lstat()
            except FileNotFoundError:
                return None
            with self._store.state_lock():
                state = self._store.load_state_locked()
                if state.active_task_id is None:
                    return None
                slot = self._store.try_acquire_execution_slot(state)
                if slot is None:
                    return None
                try:
                    active_task_id = state.active_task_id
                    updated = self._recovered_state_locked(state)
                    if updated is not state:
                        self._store.save_state_locked(updated)
                        recovered = updated
                finally:
                    slot.release()
        except (OSError, ValueError, TaskStoreError) as exc:
            raise _storage_error() from exc
        if recovered is None or active_task_id is None:
            return None
        return recovered.tasks.get(active_task_id)

    def _finalize_startup_cancelled(
        self,
        task_id: str,
        request_id: str = "-",
    ) -> BacktestTaskRecord | None:
        """停服竞争下把尚未开始的 accepted 任务按取消规则收尾并释放名额。"""
        now = self._now()
        updated: BacktestTaskRecord | None = None
        slot = _peek_task_slot(task_id)
        try:
            with self._store.state_lock():
                state = self._store.load_state_locked()
                current = state.tasks.get(task_id)
                if current is None:
                    raise TaskStoreError("任务记录不存在")
                if current.status is TaskStatus.ACCEPTED:
                    updated = replace(
                        current,
                        status=TaskStatus.CANCELLED,
                        stage=None,
                        error=None,
                        started_at=None,
                        finished_at=now,
                        updated_at=now,
                    )
                    new_state = state.with_task(
                        updated,
                        active_task_id=(
                            None
                            if state.active_task_id == task_id
                            else state.active_task_id
                        ),
                    )
                    self._store.save_state_locked(new_state)
                    if slot is not None:
                        try:
                            slot.release()
                        except Exception:  # noqa: BLE001 - 终态已落盘，不得回退为失败
                            logger.warning(
                                "回测任务停服取消释放执行名额异常 task_id=%s request_id=%s",
                                task_id,
                                request_id,
                            )
                else:
                    updated = current
        except (OSError, ValueError, TaskStoreError) as exc:
            _release_slot_safely(_take_task_slot(task_id), task_id)
            logger.warning(
                "回测任务停服取消状态落盘失败 task_id=%s request_id=%s error_type=%s",
                task_id,
                request_id,
                type(exc).__name__,
            )
            return None
        popped = _take_task_slot(task_id)
        _release_slot_safely(popped, task_id)
        return updated

    def _finalize_startup_failure(
        self,
        task_id: str,
        request_id: str = "-",
    ) -> BacktestTaskRecord | None:
        now = self._now()
        updated: BacktestTaskRecord | None = None
        slot = _peek_task_slot(task_id)
        try:
            with self._store.state_lock():
                state = self._store.load_state_locked()
                current = state.tasks.get(task_id)
                if current is None:
                    raise TaskStoreError("任务记录不存在")
                if current.status is TaskStatus.ACCEPTED:
                    updated = replace(
                        current,
                        status=TaskStatus.FAILED,
                        stage=None,
                        error=BacktestTaskError(
                            code=BACKTEST_TASK_START_FAILED,
                            message=_START_FAILED_MESSAGE,
                        ),
                        started_at=None,
                        finished_at=now,
                        updated_at=now,
                    )
                    new_state = state.with_task(
                        updated,
                        active_task_id=(
                            None
                            if state.active_task_id == task_id
                            else state.active_task_id
                        ),
                    )
                    self._store.save_state_locked(new_state)
                    if slot is not None:
                        try:
                            slot.release()
                        except Exception:  # noqa: BLE001 - 终态已落盘，不得回退为失败
                            logger.warning(
                                "回测任务启动失败释放执行名额异常 task_id=%s request_id=%s",
                                task_id,
                                request_id,
                            )
                else:
                    updated = current
        except (OSError, ValueError, TaskStoreError) as exc:
            _release_slot_safely(_take_task_slot(task_id), task_id)
            logger.warning(
                "回测任务启动失败状态落盘失败 task_id=%s request_id=%s error_type=%s",
                task_id,
                request_id,
                type(exc).__name__,
            )
            return None
        popped = _take_task_slot(task_id)
        _release_slot_safely(popped, task_id)
        return updated

    def _transition(
        self,
        task_id: str,
        transform: Callable[[BacktestTaskRecord, datetime], BacktestTaskRecord],
        *,
        slot: TaskExecutionSlot | None = None,
    ) -> BacktestTaskRecord:
        """在短状态锁内验证身份与当前状态并原子保存一次迁移。

        终态迁移传入 ``slot`` 时，在同一状态锁内保存终态后立即释放执行名额，
        避免其他请求看到活动任务已清空却仍因锁尚未释放而收到无活动任务标识的
        忙时冲突。
        """
        if not isinstance(task_id, str) or not task_id.strip():
            raise TaskTransitionError("任务标识非法")
        now = self._now()
        try:
            with self._store.state_lock():
                state = self._store.load_state_locked()
                current = state.tasks.get(task_id)
                if current is None:
                    raise TaskTransitionError("任务记录不存在")
                if current.is_terminal:
                    raise TaskTransitionError("任务已进入终态，不可再迁移")
                updated = transform(current, now)
                active_task_id = (
                    None
                    if updated.is_terminal and state.active_task_id == task_id
                    else state.active_task_id
                )
                new_state = state.with_task(updated, active_task_id=active_task_id)
                self._store.save_state_locked(new_state)
                if updated.is_terminal:
                    registered = _take_task_slot(task_id)
                    _release_slot_safely(slot, task_id)
                    if registered is not slot:
                        _release_slot_safely(registered, task_id)
                return updated
        except TaskTransitionError:
            raise
        except TaskStoreError as exc:
            raise TaskTransitionError("任务状态存储不可用") from exc
        except (OSError, ValueError) as exc:
            raise TaskTransitionError("任务状态写入失败") from exc

    def start_task(self, task_id: str) -> BacktestTaskRecord:
        """`accepted` → `running`：记录开始时刻并进入 `preparing` 阶段。"""
        def transform(current: BacktestTaskRecord, now: datetime) -> BacktestTaskRecord:
            if (
                current.status is not TaskStatus.ACCEPTED
                or current.stage is not None
                or current.started_at is not None
            ):
                raise TaskTransitionError("只有尚未开始的 accepted 任务可以开始执行")
            return replace(
                current,
                status=TaskStatus.RUNNING,
                stage=TaskStage.PREPARING,
                started_at=now,
                updated_at=now,
            )

        return self._transition(task_id, transform)

    def advance_task(
        self,
        task_id: str,
        *,
        stage: TaskStage,
        progress: BacktestTaskProgress | None = None,
    ) -> BacktestTaskRecord:
        """`running` 任务推进阶段并按需合并写入单调进度。"""
        if not isinstance(stage, TaskStage) or stage is TaskStage.PUBLISHING:
            raise TaskTransitionError("阶段非法或须经发布意图进入 publishing")

        def transform(current: BacktestTaskRecord, now: datetime) -> BacktestTaskRecord:
            if current.status is not TaskStatus.RUNNING:
                raise TaskTransitionError("只有 running 任务可以推进阶段")
            if current.stage is None:
                raise TaskTransitionError("任务尚未进入执行阶段")
            try:
                current_index = _STAGE_SEQUENCE.index(current.stage)
                next_index = _STAGE_SEQUENCE.index(stage)
            except ValueError as exc:  # pragma: no cover - 枚举已限定
                raise TaskTransitionError("阶段非法") from exc
            if next_index < current_index:
                raise TaskTransitionError("阶段不能回退")
            if progress is not None and not isinstance(
                progress, BacktestTaskProgress
            ):
                raise TaskTransitionError("进度必须是 BacktestTaskProgress")
            if progress is not None:
                if progress.completed_sessions < current.progress.completed_sessions:
                    raise TaskTransitionError("已完成会话数不能减少")
                if (
                    current.progress.total_sessions is not None
                    and progress.total_sessions is not None
                    and progress.total_sessions != current.progress.total_sessions
                ):
                    raise TaskTransitionError("会话总数确定后不能改变")
                next_progress = progress
            else:
                next_progress = current.progress
            return replace(
                current,
                stage=stage,
                progress=next_progress,
                updated_at=now,
            )

        return self._transition(task_id, transform)

    def begin_publishing(
        self,
        task_id: str,
        intent: BacktestTaskPublishIntent,
    ) -> BacktestTaskRecord:
        """`running` → `publishing`：在同一短锁内保存发布意图与状态。"""
        if not isinstance(intent, BacktestTaskPublishIntent):
            raise TaskTransitionError("发布意图类型非法")

        def transform(current: BacktestTaskRecord, now: datetime) -> BacktestTaskRecord:
            if current.status is not TaskStatus.RUNNING:
                raise TaskTransitionError("只有 running 任务可以写入发布意图")
            if current.stage is not TaskStage.PACKAGING:
                raise TaskTransitionError("只有打包完成的任务可以写入发布意图")
            return replace(
                current,
                status=TaskStatus.PUBLISHING,
                stage=TaskStage.PUBLISHING,
                publish_intent=intent,
                updated_at=now,
            )

        return self._transition(task_id, transform)

    def mark_succeeded(
        self,
        task_id: str,
        run_id: str,
        *,
        slot: TaskExecutionSlot | None = None,
    ) -> BacktestTaskRecord:
        """`publishing` → `succeeded`：确认唯一匹配包后暴露运行标识。"""
        if not isinstance(run_id, str) or not run_id.strip():
            raise TaskTransitionError("运行标识非法")

        def transform(current: BacktestTaskRecord, now: datetime) -> BacktestTaskRecord:
            if current.status is not TaskStatus.PUBLISHING:
                raise TaskTransitionError("只有 publishing 任务可以标记成功")
            if current.publish_intent is None or current.publish_intent.run_id != run_id:
                raise TaskTransitionError("成功运行标识与发布意图不一致")
            return replace(
                current,
                status=TaskStatus.SUCCEEDED,
                run_id=run_id,
                error=None,
                recovery_required=False,
                finished_at=now,
                updated_at=now,
            )

        return self._transition(task_id, transform, slot=slot)

    def mark_failed(
        self,
        task_id: str,
        error: BacktestTaskError,
        *,
        publishing: bool = False,
        slot: TaskExecutionSlot | None = None,
    ) -> BacktestTaskRecord:
        """`running` / `publishing` → `failed`：记录脱敏错误并释放逻辑名额。"""
        if not isinstance(error, BacktestTaskError):
            raise TaskTransitionError("任务错误类型非法")

        def transform(current: BacktestTaskRecord, now: datetime) -> BacktestTaskRecord:
            expected = TaskStatus.PUBLISHING if publishing else TaskStatus.RUNNING
            if current.status is not expected:
                raise TaskTransitionError("当前状态不允许标记失败")
            return replace(
                current,
                status=TaskStatus.FAILED,
                error=error,
                recovery_required=False,
                finished_at=now,
                updated_at=now,
            )

        return self._transition(task_id, transform, slot=slot)

    def mark_cancelled(
        self,
        task_id: str,
        *,
        slot: TaskExecutionSlot | None = None,
    ) -> BacktestTaskRecord:
        """`cancel_requested` → `cancelled`：工作单元停止后收尾并释放名额。

        由后台工作单元在检查点发现已受理取消后调用：保留最后执行阶段、进度与开始
        时刻，写入结束与更新时间，不记录错误，并在同一状态锁内释放执行名额。
        """
        def transform(current: BacktestTaskRecord, now: datetime) -> BacktestTaskRecord:
            if current.status is not TaskStatus.CANCEL_REQUESTED:
                raise TaskTransitionError("只有 cancel_requested 任务可以收尾为取消")
            return replace(
                current,
                status=TaskStatus.CANCELLED,
                finished_at=now,
                updated_at=now,
            )

        return self._transition(task_id, transform, slot=slot)

    def mark_publish_unconfirmed(
        self,
        task_id: str,
        error: BacktestTaskError,
    ) -> BacktestTaskRecord:
        """保持 `publishing` 并标记需恢复核对；保留发布意图且不暴露运行标识。"""
        if not isinstance(error, BacktestTaskError):
            raise TaskTransitionError("任务错误类型非法")

        def transform(current: BacktestTaskRecord, now: datetime) -> BacktestTaskRecord:
            if current.status is not TaskStatus.PUBLISHING:
                raise TaskTransitionError("只有 publishing 任务可以标记待核对")
            if current.publish_intent is None:
                raise TaskTransitionError("待核对任务缺少发布意图")
            return replace(
                current,
                recovery_required=True,
                error=error,
                updated_at=now,
            )

        return self._transition(task_id, transform)

    def cancel_task(self, task_id: str) -> BacktestTaskRecord:
        """取消尚未进入发布的任务；未知标识返回 404，过晚返回 409。

        ``accepted`` 直接转为 ``cancelled`` 并释放执行名额（开始时间为空、无结果），
        使迟到的执行器启动回调因终态检查而失效；``running`` 转为 ``cancel_requested``
        并保留名额，由后续工作单元停止后收尾为 ``cancelled``。重复取消保持幂等：
        ``cancel_requested`` 返回原记录（调用方返回 202），``cancelled`` 返回原记录
        （调用方返回 200），均不改写状态。``publishing`` 与其余终态返回
        ``409 BACKTEST_CANCEL_TOO_LATE``。
        """
        if not isinstance(task_id, str) or not task_id.strip():
            raise NotFoundError(
                "未找到指定回测任务",
                code=BACKTEST_TASK_NOT_FOUND,
            )
        try:
            with self._store.state_lock():
                state = self._store.load_state_locked()
                current = state.tasks.get(task_id)
                if current is None:
                    raise NotFoundError(
                        "未找到指定回测任务",
                        code=BACKTEST_TASK_NOT_FOUND,
                    )
                if current.status in (
                    TaskStatus.CANCEL_REQUESTED,
                    TaskStatus.CANCELLED,
                ):
                    return current
                if current.status is TaskStatus.ACCEPTED:
                    now = self._now()
                    updated = replace(
                        current,
                        status=TaskStatus.CANCELLED,
                        finished_at=now,
                        updated_at=now,
                    )
                    new_state = state.with_task(
                        updated,
                        active_task_id=(
                            None
                            if state.active_task_id == task_id
                            else state.active_task_id
                        ),
                    )
                    try:
                        self._store.save_state_locked(new_state)
                    except (OSError, ValueError, TaskStoreError) as exc:
                        raise _storage_error() from exc
                    _release_slot_safely(_take_task_slot(task_id), task_id)
                    return updated
                if current.status is TaskStatus.RUNNING:
                    now = self._now()
                    updated = replace(
                        current,
                        status=TaskStatus.CANCEL_REQUESTED,
                        updated_at=now,
                    )
                    new_state = state.with_task(updated)
                    try:
                        self._store.save_state_locked(new_state)
                    except (OSError, ValueError, TaskStoreError) as exc:
                        raise _storage_error() from exc
                    return updated
                raise ConflictError(
                    "任务已进入发布或终态，无法取消",
                    code=BACKTEST_CANCEL_TOO_LATE,
                    details={"status": current.status.value},
                )
        except TaskStoreError as exc:
            raise _storage_error() from exc

    def list_tasks(
        self,
        *,
        page: int,
        page_size: int,
        status: TaskStatus | None = None,
        strategy_id: str | None = None,
        instrument_key: str | None = None,
    ) -> Page[BacktestTaskSummaryRead]:
        """筛选并分页返回历史任务摘要；不触发恢复、发布或重算，也不写状态。

        状态、策略与标的筛选条件均可单独或组合指定，组合取交集；先筛选后分页，
        按 ``created_at`` 降序、同刻按 ``task_id`` 升序稳定排序。``total`` 为筛选
        后的全部任务数，空结果与越界页码返回空 ``items`` 与正确页数。
        """
        if isinstance(page, bool) or not isinstance(page, int) or page < 1:
            raise ValueError("page 必须是正整数")
        if (
            isinstance(page_size, bool)
            or not isinstance(page_size, int)
            or page_size < 1
        ):
            raise ValueError("page_size 必须是正整数")
        if status is not None and not isinstance(status, TaskStatus):
            raise ValueError("status 必须是 TaskStatus 或 None")
        try:
            state = self._store.load_state()
        except TaskStoreError as exc:
            raise _storage_error() from exc

        records = list(state.tasks.values())
        if status is not None:
            records = [item for item in records if item.status is status]
        if strategy_id is not None:
            records = [
                item
                for item in records
                if _task_request_text(item, "strategy_id") == strategy_id
            ]
        if instrument_key is not None:
            records = [
                item
                for item in records
                if _task_request_text(item, "instrument_key") == instrument_key
            ]
        # 两次稳定排序：先按任务标识升序，再按创建时间降序，确保同刻按标识升序。
        records.sort(key=lambda item: item.task_id)
        records.sort(key=lambda item: item.created_at, reverse=True)

        total = len(records)
        offset = (page - 1) * page_size
        page_records = (
            records[offset : offset + page_size] if offset < total else []
        )
        return Page[BacktestTaskSummaryRead].create(
            items=[_task_summary(item) for item in page_records],
            total=total,
            page=page,
            page_size=page_size,
        )

    def get_task(self, task_id: str) -> BacktestTaskRecord:
        """按任务标识读取一条记录；未知标识返回 ``404``，不把标识拼入路径。"""
        if not isinstance(task_id, str) or not task_id.strip():
            raise NotFoundError(
                "未找到指定回测任务",
                code=BACKTEST_TASK_NOT_FOUND,
            )
        try:
            state = self._store.load_state()
        except TaskStoreError as exc:
            raise _storage_error() from exc
        record = state.tasks.get(task_id)
        if record is None:
            raise NotFoundError(
                "未找到指定回测任务",
                code=BACKTEST_TASK_NOT_FOUND,
            )
        return record


def recover_abandoned_task(
    root: Path | str,
    *,
    clock: Callable[[], datetime] | None = None,
) -> BacktestTaskRecord | None:
    """应用启动或再次接单前核对原执行者是否仍在运行并处理活动任务。

    返回被收尾或因无法确认而更新为待核对的任务记录；其他进程仍持有执行名额、
    无可处理活动任务或状态未变化时返回 ``None``，不写状态文件。
    """
    service = BacktestTaskService(BacktestTaskStore(root), clock=clock)
    return service.recover_abandoned_task()
