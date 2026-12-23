"""回测任务受理服务：唯一执行名额、幂等去重与启动失败留痕（issue #120，BT07）。

受理顺序固定为：

1. 请求与 ``Idempotency-Key`` 已由 :mod:`task_submission` 完成字段级预检；
2. 在状态锁内读取最新任务状态，先按提交键判断幂等重放或冲突，再检查是否已有
   活动任务；重放返回原记录，冲突或活动名额被占返回 ``409``，不消耗新提交键、
   不覆盖原记录；
3. 取得该结果根非阻塞的唯一执行名额后，将 ``accepted`` 任务（任务标识、规范化
   请求、提交键、创建时间与当前活动任务标识）原子写入隐藏状态文件并确认受理；
   写入失败释放名额并返回 ``503``，不确认受理、不消费提交键；
4. 在状态锁外调用可注入执行器。执行器启动抛错时，任务在状态锁内迁移为
   ``failed``（开始时间为空、无运行标识、错误码稳定），随后释放执行名额；
   执行器正常返回则保持活动状态，由后续后台执行流程更新并释放名额。

生产环境的后台执行器与结果发布由 BT08 接入；当前生产入口在没有执行器时仍
明确返回 ``503 BACKTEST_TASK_STORAGE_UNAVAILABLE``，受控执行器仅供测试通过
应用状态注入，不开放“能接单却不能执行”的生产入口。
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

from app.core.exceptions import (
    ConflictError,
    NotFoundError,
    ServiceUnavailableError,
)
from app.services.backtest.task_store import (
    BacktestTaskError,
    BacktestTaskProgress,
    BacktestTaskRecord,
    BacktestTaskStore,
    TaskExecutionSlot,
    TaskStatus,
    TaskStoreError,
)
from app.services.backtest.task_submission import (
    BACKTEST_TASK_STORAGE_UNAVAILABLE,
    PreparedBacktestTaskSubmission,
)

__all__ = [
    "BACKTEST_IDEMPOTENCY_CONFLICT",
    "BACKTEST_TASK_BUSY",
    "BACKTEST_TASK_NOT_FOUND",
    "BACKTEST_TASK_START_FAILED",
    "BacktestTaskService",
    "TaskExecutionHandle",
    "TaskExecutor",
    "TaskSubmissionOutcome",
]

logger = logging.getLogger(__name__)

BACKTEST_TASK_BUSY = "BACKTEST_TASK_BUSY"
BACKTEST_IDEMPOTENCY_CONFLICT = "BACKTEST_IDEMPOTENCY_CONFLICT"
BACKTEST_TASK_NOT_FOUND = "BACKTEST_TASK_NOT_FOUND"
BACKTEST_TASK_START_FAILED = "BACKTEST_TASK_START_FAILED"

_START_FAILED_MESSAGE = "回测任务执行器启动失败"


@dataclass(frozen=True, slots=True)
class TaskExecutionHandle:
    """交给受控 / 后台执行器的受理上下文；执行器必须负责后续状态迁移。"""

    record: BacktestTaskRecord
    store: BacktestTaskStore
    slot: TaskExecutionSlot


type TaskExecutor = Callable[[TaskExecutionHandle], None]


@dataclass(frozen=True, slots=True)
class TaskSubmissionOutcome:
    """一次提交的结果；``created`` 为假表示幂等重放。"""

    record: BacktestTaskRecord
    created: bool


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


def _storage_error() -> ServiceUnavailableError:
    return ServiceUnavailableError(
        "回测任务状态存储不可用，无法确认本次受理",
        code=BACKTEST_TASK_STORAGE_UNAVAILABLE,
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
        self._slots: dict[str, TaskExecutionSlot] = {}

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
    ) -> TaskSubmissionOutcome:
        """受理一次已通过预检的提交；返回任务记录与是否新建。"""
        if not isinstance(prepared, PreparedBacktestTaskSubmission):
            raise ValueError("prepared 必须是 PreparedBacktestTaskSubmission")
        if self._executor is None:
            raise ServiceUnavailableError(
                "回测任务后台执行器尚未接入，无法确认本次受理",
                code=BACKTEST_TASK_STORAGE_UNAVAILABLE,
            )
        request_payload = _normalized_request_payload(prepared)
        request_digest = _request_digest(request_payload)

        slot: TaskExecutionSlot | None = None
        created_record: BacktestTaskRecord | None = None
        try:
            with self._store.state_lock():
                state = self._store.load_state_locked()
                existing = state.find_submission(prepared.idempotency_key)
                if existing is not None:
                    if _request_digest(dict(existing.request)) != request_digest:
                        raise ConflictError(
                            "同一 Idempotency-Key 对应不同的提交配置",
                            code=BACKTEST_IDEMPOTENCY_CONFLICT,
                        )
                    return TaskSubmissionOutcome(record=existing, created=False)

                if state.active_task_id is not None:
                    raise _busy_error(state.active_task_id)

                slot = self._store.try_acquire_execution_slot()
                if slot is None:
                    raise _busy_error(state.active_task_id)

                now = self._now()
                record = BacktestTaskRecord(
                    task_id=uuid.uuid4().hex,
                    submission_key=prepared.idempotency_key,
                    status=TaskStatus.ACCEPTED,
                    stage=None,
                    request=request_payload,
                    progress=BacktestTaskProgress(),
                    created_at=now,
                    updated_at=now,
                )
                new_state = state.with_task(record, active_task_id=record.task_id)
                try:
                    self._store.save_state_locked(new_state)
                except (OSError, ValueError, TaskStoreError) as exc:
                    slot.release()
                    slot = None
                    raise _storage_error() from exc
                created_record = record
        except TaskStoreError as exc:
            if slot is not None:
                slot.release()
            raise _storage_error() from exc

        # 受理已确认，以下在状态锁外调用执行器；执行器启动失败必须可查且释放名额。
        if slot is None or created_record is None:  # pragma: no cover - 防御性兜底
            raise _storage_error()
        self._slots[created_record.task_id] = slot
        handle = TaskExecutionHandle(
            record=created_record,
            store=self._store,
            slot=slot,
        )
        try:
            self._executor(handle)
        except Exception as exc:  # noqa: BLE001 - 启动失败必须转为可查记录
            logger.warning(
                "回测任务执行器启动失败 task_id=%s error_type=%s",
                created_record.task_id,
                type(exc).__name__,
            )
            failed = self._finalize_startup_failure(created_record.task_id)
            return TaskSubmissionOutcome(
                record=created_record if failed is None else failed,
                created=True,
            )
        return TaskSubmissionOutcome(record=created_record, created=True)

    def _finalize_startup_failure(
        self,
        task_id: str,
    ) -> BacktestTaskRecord | None:
        now = self._now()
        updated: BacktestTaskRecord | None = None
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
                else:
                    updated = current
        except (OSError, ValueError, TaskStoreError) as exc:
            logger.warning(
                "回测任务启动失败状态落盘失败 task_id=%s error_type=%s",
                task_id,
                type(exc).__name__,
            )
            return None
        slot = self._slots.pop(task_id, None)
        if slot is not None:
            slot.release()
        return updated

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
