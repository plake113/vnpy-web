"""回测任务状态记录的本地持久化与进程/进程间互斥（issue #120，BT07）。

同一 ``BACKTEST_RESULT_ROOT`` 下的回测任务记录保存在独立的隐藏普通文件
``.backtest-tasks.json`` 中，不进入六文件结果包，也不被现有结果发现逻辑当作
结果目录：

- 文件带明确 ``schema`` 与 ``schema_version``，包含任务标识、规范化请求、提交键
  去重映射、初次提交的请求标识、创建 / 更新 / 开始 / 结束时刻、状态、阶段、进度、
  运行标识、错误与当前活动任务标识；读取时严格校验版本、字段与状态不变量；
- 每次更新先读取最新状态，在同目录写隐藏临时文件、``fsync`` 后 ``os.replace``
  原子替换；写入失败清理临时文件且保留旧文件，不用空集合覆盖历史；
- 同一物理结果根只有一个执行名额：执行锁非阻塞跨进程尝试，持有到任务终态或
  启动失败落盘；状态锁只保护短暂的去重与读改写，不跨行情读取、引擎计算或发布；
- 锁文件独立稳定（位于共享结果根，按用途分开），避免替换状态
  文件时丢锁；同一进程内也用线程锁互斥，多进程共享同一套本机文件锁；
- 损坏、未知版本、重复键或非法状态路径以 :class:`TaskStoreError` 拒绝，错误
  文本不包含本机路径。
"""

from __future__ import annotations

import contextlib
import errno
import json
import os
import re
import sys
import threading
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType
from typing import Any

from app.core.exceptions import ValidationFailedError
from app.services.backtest.encoding import format_utc_datetime
from app.services.backtest.preflight import canonicalize_backtest_request_shape

__all__ = [
    "ACTIVE_TASK_STATUSES",
    "TERMINAL_TASK_STATUSES",
    "TASK_EXECUTION_LOCK_KIND",
    "TASK_STATE_FILENAME",
    "TASK_STATE_LOCK_KIND",
    "TASK_STATE_SCHEMA",
    "TASK_STATE_SCHEMA_VERSION",
    "TASK_STATE_TEMP_PREFIX",
    "BacktestTaskError",
    "BacktestTaskProgress",
    "BacktestTaskPublishIntent",
    "BacktestTaskRecord",
    "BacktestTaskState",
    "BacktestTaskStore",
    "TaskExecutionSlot",
    "TaskStage",
    "TaskStatus",
    "TaskStoreError",
]

#: 结果根下保存任务记录集合的隐藏普通文件名（不进入六文件结果包）。
TASK_STATE_FILENAME = ".backtest-tasks.json"

#: 任务状态文件格式标识与版本；未知版本明确拒绝。
TASK_STATE_SCHEMA = "backtest.tasks"
TASK_STATE_SCHEMA_VERSION = 2

#: 写入状态文件时位于结果根下的隐藏临时文件前缀。
TASK_STATE_TEMP_PREFIX = ".backtest-tasks-"

#: 锁文件类别；与状态文件分开，不参与原子替换。
TASK_STATE_LOCK_KIND = "state"
TASK_EXECUTION_LOCK_KIND = "execution"


#: 活动状态：占用唯一执行名额，可继续迁移；终态不可再迁移。
ACTIVE_TASK_STATUSES: frozenset[TaskStatus]
TERMINAL_TASK_STATUSES: frozenset[TaskStatus]


class TaskStoreError(RuntimeError):
    """任务状态文件或执行名额锁不可用 / 内容损坏；错误不携带本机路径。"""


class TaskStatus(StrEnum):
    """回测任务状态（调度结果）。"""

    ACCEPTED = "accepted"
    RUNNING = "running"
    CANCEL_REQUESTED = "cancel_requested"
    PUBLISHING = "publishing"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"


class TaskStage(StrEnum):
    """回测任务执行阶段（执行位置）。"""

    PREPARING = "preparing"
    LOADING = "loading"
    SIMULATING = "simulating"
    PACKAGING = "packaging"
    PUBLISHING = "publishing"


ACTIVE_TASK_STATUSES = frozenset(
    {
        TaskStatus.ACCEPTED,
        TaskStatus.RUNNING,
        TaskStatus.CANCEL_REQUESTED,
        TaskStatus.PUBLISHING,
    }
)
TERMINAL_TASK_STATUSES = frozenset(
    {
        TaskStatus.SUCCEEDED,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
        TaskStatus.INTERRUPTED,
    }
)

_RECORD_FIELDS = frozenset(
    {
        "task_id",
        "submission_key",
        "request_id",
        "status",
        "stage",
        "request",
        "progress",
        "can_cancel",
        "recovery_required",
        "run_id",
        "error",
        "created_at",
        "started_at",
        "updated_at",
        "finished_at",
    }
)
_STATE_FIELDS = frozenset(
    {"schema", "schema_version", "tasks", "submissions", "active_task_id"}
)
_ERROR_FIELDS = frozenset({"code", "message", "details"})
_PROGRESS_FIELDS = frozenset({"completed_sessions", "total_sessions"})
_PUBLISH_INTENT_FIELDS = frozenset(
    {"run_id", "manifest_digest", "instrument_spec"}
)
_INSTRUMENT_SPEC_FIELDS = frozenset(
    {
        "instrument_key",
        "price_tick",
        "min_trade_unit",
        "slippage",
        "fee_per_unit",
        "sources",
    }
)
_INSTRUMENT_SPEC_SOURCE_FIELDS = frozenset(
    {"price_tick", "min_trade_unit", "slippage", "fee_per_unit"}
)
_SPEC_SOURCE_VALUES = frozenset({"metadata", "preset"})
_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")


def _require_aware_utc(value: object, name: str) -> datetime:
    if not isinstance(value, datetime):
        raise ValueError(f"{name} 必须是 datetime：{value!r}")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} 必须是带时区的 datetime")
    return value.astimezone(UTC)


def _optional_aware_utc(value: object, name: str) -> datetime | None:
    if value is None:
        return None
    return _require_aware_utc(value, name)


def _parse_datetime_text(value: object, name: str) -> datetime:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{name} 必须是 ISO 8601 时间字符串")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{name} 不是合法的 ISO 8601 时间") from exc
    return _require_aware_utc(parsed, name)


def _parse_json_payload(text: str) -> object:
    def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        mapping: dict[str, Any] = {}
        for key, value in pairs:
            if key in mapping:
                raise ValueError(f"JSON 对象包含重复键：{key}")
            mapping[key] = value
        return mapping

    def _reject_constant(token: str) -> Any:
        raise ValueError(f"不允许的 JSON 常量：{token}")

    return json.loads(
        text,
        object_pairs_hook=_reject_duplicate_keys,
        parse_constant=_reject_constant,
    )


@dataclass(frozen=True, slots=True)
class BacktestTaskError:
    """失败 / 中断任务的可读错误信息（响应与状态文件均不泄露本机路径）。"""

    code: str
    message: str
    details: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.code, str) or not self.code.strip():
            raise ValueError("任务错误 code 必须是非空字符串")
        if not isinstance(self.message, str) or not self.message.strip():
            raise ValueError("任务错误 message 必须是非空字符串")
        if self.details is not None:
            if not isinstance(self.details, Mapping):
                raise ValueError("任务错误 details 必须是对象或空")
            object.__setattr__(
                self, "details", MappingProxyType(dict(self.details))
            )

    def to_payload(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "details": (
                None if self.details is None else dict(self.details)
            ),
        }

    @classmethod
    def from_payload(cls, raw: object) -> BacktestTaskError:
        if not isinstance(raw, dict):
            raise ValueError("任务错误必须是对象")
        if set(raw) != _ERROR_FIELDS:
            raise ValueError("任务错误字段不符合约定")
        details = raw.get("details")
        if details is not None and not isinstance(details, dict):
            raise ValueError("任务错误 details 必须是对象或 null")
        code = raw.get("code")
        message = raw.get("message")
        if not isinstance(code, str) or not code.strip():
            raise ValueError("任务错误缺少有效 code")
        if not isinstance(message, str) or not message.strip():
            raise ValueError("任务错误缺少有效 message")
        return cls(
            code=code,
            message=message,
            details=None if details is None else dict(details),
        )


@dataclass(frozen=True, slots=True)
class BacktestTaskProgress:
    """按已完成交易会话计的执行进度；日历确定前总数为空。"""

    completed_sessions: int = 0
    total_sessions: int | None = None

    def __post_init__(self) -> None:
        if (
            isinstance(self.completed_sessions, bool)
            or not isinstance(self.completed_sessions, int)
            or self.completed_sessions < 0
        ):
            raise ValueError("completed_sessions 必须是非负整数")
        if self.total_sessions is not None:
            if (
                isinstance(self.total_sessions, bool)
                or not isinstance(self.total_sessions, int)
                or self.total_sessions < 0
            ):
                raise ValueError("total_sessions 必须是非负整数或 null")
            if self.completed_sessions > self.total_sessions:
                raise ValueError(
                    "completed_sessions 不能超过 total_sessions"
                )

    def to_payload(self) -> dict[str, Any]:
        return {
            "completed_sessions": self.completed_sessions,
            "total_sessions": self.total_sessions,
        }

    @classmethod
    def from_payload(cls, raw: object) -> BacktestTaskProgress:
        if not isinstance(raw, dict):
            raise ValueError("进度必须是对象")
        if set(raw) != _PROGRESS_FIELDS:
            raise ValueError("进度字段不符合约定")
        return cls(
            completed_sessions=raw["completed_sessions"],
            total_sessions=raw["total_sessions"],
        )


@dataclass(frozen=True, slots=True)
class BacktestTaskPublishIntent:
    """发布前保存的内部意图：预分配运行标识、预期清单摘要与实际交易规格。

    该对象只在任务状态文件中内部留痕，不直接出现在任务查询响应；用于发布完成
    或恢复核对时按运行标识查找唯一完整结果包，并确认清单字节与交易规格未被
    截断、替换或误认。
    """

    run_id: str
    manifest_digest: str
    instrument_spec: Mapping[str, Any]

    def __post_init__(self) -> None:
        if not isinstance(self.run_id, str) or not self.run_id.strip():
            raise ValueError("发布意图 run_id 必须是非空字符串")
        if not isinstance(self.manifest_digest, str) or (
            _SHA256_PATTERN.fullmatch(self.manifest_digest) is None
        ):
            raise ValueError("发布意图 manifest_digest 必须是 64 位小写十六进制 SHA-256")
        if not isinstance(self.instrument_spec, Mapping):
            raise ValueError("发布意图 instrument_spec 必须是对象")
        spec = dict(self.instrument_spec)
        if set(spec) != _INSTRUMENT_SPEC_FIELDS:
            raise ValueError("发布意图 instrument_spec 字段不符合约定")
        instrument_key = spec.get("instrument_key")
        if not isinstance(instrument_key, str) or not instrument_key.strip():
            raise ValueError("发布意图 instrument_spec.instrument_key 必须是非空字符串")
        for key in ("price_tick", "slippage", "fee_per_unit"):
            value = spec.get(key)
            if not isinstance(value, str) or not value:
                raise ValueError(
                    f"发布意图 instrument_spec.{key} 必须是十进制字符串"
                )
        min_trade_unit = spec.get("min_trade_unit")
        if (
            isinstance(min_trade_unit, bool)
            or not isinstance(min_trade_unit, int)
            or min_trade_unit <= 0
        ):
            raise ValueError("发布意图 instrument_spec.min_trade_unit 必须是正整数")
        sources = spec.get("sources")
        if not isinstance(sources, Mapping) or set(sources) != _INSTRUMENT_SPEC_SOURCE_FIELDS:
            raise ValueError("发布意图 instrument_spec.sources 字段不符合约定")
        normalized_sources: dict[str, str] = {}
        for key in _INSTRUMENT_SPEC_SOURCE_FIELDS:
            value = sources.get(key)
            if not isinstance(value, str) or value not in _SPEC_SOURCE_VALUES:
                raise ValueError(
                    f"发布意图 instrument_spec.sources.{key} 取值非法"
                )
            normalized_sources[key] = value
        spec["sources"] = normalized_sources
        object.__setattr__(self, "instrument_spec", MappingProxyType(spec))

    def to_payload(self) -> dict[str, Any]:
        spec = dict(self.instrument_spec)
        spec["sources"] = dict(self.instrument_spec["sources"])
        return {
            "run_id": self.run_id,
            "manifest_digest": self.manifest_digest,
            "instrument_spec": spec,
        }

    @classmethod
    def from_payload(cls, raw: object) -> BacktestTaskPublishIntent:
        if not isinstance(raw, dict):
            raise ValueError("发布意图必须是对象")
        if set(raw) != _PUBLISH_INTENT_FIELDS:
            raise ValueError("发布意图字段不符合约定")
        return cls(
            run_id=raw["run_id"],
            manifest_digest=raw["manifest_digest"],
            instrument_spec=raw["instrument_spec"],
        )


@dataclass(frozen=True, slots=True)
class BacktestTaskRecord:
    """一条不可变的任务记录（更新通过创建新记录并原子替换状态文件）。"""

    task_id: str
    submission_key: str
    request_id: str
    status: TaskStatus
    request: Mapping[str, Any]
    created_at: datetime
    updated_at: datetime
    stage: TaskStage | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    run_id: str | None = None
    error: BacktestTaskError | None = None
    progress: BacktestTaskProgress = field(
        default_factory=BacktestTaskProgress
    )
    recovery_required: bool = False
    publish_intent: BacktestTaskPublishIntent | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.task_id, str) or not self.task_id.strip():
            raise ValueError("task_id 必须是非空字符串")
        if (
            not isinstance(self.submission_key, str)
            or not self.submission_key.strip()
        ):
            raise ValueError("submission_key 必须是非空字符串")
        if not isinstance(self.request_id, str) or not self.request_id.strip():
            raise ValueError("request_id 必须是非空字符串")
        if not isinstance(self.status, TaskStatus):
            raise ValueError(f"status 必须是 TaskStatus：{self.status!r}")
        if self.stage is not None and not isinstance(self.stage, TaskStage):
            raise ValueError(f"stage 必须是 TaskStage 或 null：{self.stage!r}")
        if not isinstance(self.request, Mapping):
            raise ValueError("request 必须是对象")
        object.__setattr__(
            self, "request", MappingProxyType(dict(self.request))
        )
        object.__setattr__(
            self, "created_at", _require_aware_utc(self.created_at, "created_at")
        )
        object.__setattr__(
            self, "updated_at", _require_aware_utc(self.updated_at, "updated_at")
        )
        object.__setattr__(
            self,
            "started_at",
            _optional_aware_utc(self.started_at, "started_at"),
        )
        object.__setattr__(
            self,
            "finished_at",
            _optional_aware_utc(self.finished_at, "finished_at"),
        )
        if not isinstance(self.progress, BacktestTaskProgress):
            raise ValueError("progress 必须是 BacktestTaskProgress")
        if not isinstance(self.recovery_required, bool):
            raise ValueError("recovery_required 必须是布尔值")
        if self.publish_intent is not None and not isinstance(
            self.publish_intent, BacktestTaskPublishIntent
        ):
            raise ValueError("publish_intent 必须是 BacktestTaskPublishIntent 或 null")
        if self.recovery_required and self.status is not TaskStatus.PUBLISHING:
            raise ValueError("只有 publishing 任务可以标记 recovery_required")

        if self.status is TaskStatus.SUCCEEDED:
            if not isinstance(self.run_id, str) or not self.run_id.strip():
                raise ValueError("succeeded 任务必须有非空 run_id")
        elif self.run_id is not None:
            raise ValueError("只有 succeeded 任务可以记录 run_id")

        if self.publish_intent is not None:
            if self.status in (
                TaskStatus.ACCEPTED,
                TaskStatus.RUNNING,
                TaskStatus.CANCEL_REQUESTED,
                TaskStatus.CANCELLED,
            ):
                raise ValueError("未进入发布或终态的任务不能记录发布意图")
            if self.run_id is not None and self.publish_intent.run_id != self.run_id:
                raise ValueError("任务 run_id 与发布意图不一致")
        if self.status is TaskStatus.PUBLISHING and self.publish_intent is None:
            raise ValueError("publishing 任务必须有发布意图")

        if self.status in (TaskStatus.FAILED, TaskStatus.INTERRUPTED):
            if not isinstance(self.error, BacktestTaskError):
                raise ValueError("failed / interrupted 任务必须有 error")
            if self.recovery_required:
                raise ValueError("failed / interrupted 任务不能标记待核对")
        elif self.status is TaskStatus.PUBLISHING and self.recovery_required:
            if not isinstance(self.error, BacktestTaskError):
                raise ValueError("待核对任务必须有 error")
        elif self.status is TaskStatus.PUBLISHING:
            if self.error is not None:
                raise ValueError("正常 publishing 任务不能有 error")
        elif self.error is not None:
            raise ValueError("只有失败、中断或待核对任务可以记录 error")

        if self.status in TERMINAL_TASK_STATUSES:
            if self.finished_at is None:
                raise ValueError("终态任务必须有 finished_at")
        elif self.finished_at is not None:
            raise ValueError("未结束任务不能有 finished_at")

    @property
    def is_active(self) -> bool:
        return self.status in ACTIVE_TASK_STATUSES

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL_TASK_STATUSES

    @property
    def can_cancel(self) -> bool:
        """查询当刻是否允许首次取消（仅 accepted / running）。"""
        return self.status in (TaskStatus.ACCEPTED, TaskStatus.RUNNING)

    def to_payload(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "submission_key": self.submission_key,
            "request_id": self.request_id,
            "status": self.status.value,
            "stage": None if self.stage is None else self.stage.value,
            "request": dict(self.request),
            "progress": self.progress.to_payload(),
            "can_cancel": self.can_cancel,
            "recovery_required": self.recovery_required,
            "run_id": self.run_id,
            "error": None if self.error is None else self.error.to_payload(),
            "publish_intent": (
                None
                if self.publish_intent is None
                else self.publish_intent.to_payload()
            ),
            "created_at": format_utc_datetime(self.created_at, name="created_at"),
            "started_at": (
                None
                if self.started_at is None
                else format_utc_datetime(self.started_at, name="started_at")
            ),
            "updated_at": format_utc_datetime(self.updated_at, name="updated_at"),
            "finished_at": (
                None
                if self.finished_at is None
                else format_utc_datetime(self.finished_at, name="finished_at")
            ),
        }

    @classmethod
    def from_payload(cls, raw: object) -> BacktestTaskRecord:
        if not isinstance(raw, dict):
            raise ValueError("任务记录必须是对象")
        keys = set(raw)
        if not _RECORD_FIELDS <= keys <= (_RECORD_FIELDS | {"publish_intent"}):
            raise ValueError("任务记录字段不符合约定")
        raw_status = raw.get("status")
        if not isinstance(raw_status, str):
            raise ValueError("任务记录缺少有效 status")
        try:
            status = TaskStatus(raw_status)
        except ValueError as exc:
            raise ValueError(f"未知任务状态：{raw_status!r}") from exc
        raw_stage = raw.get("stage")
        stage: TaskStage | None
        if raw_stage is None:
            stage = None
        elif isinstance(raw_stage, str):
            try:
                stage = TaskStage(raw_stage)
            except ValueError as exc:
                raise ValueError(f"未知任务阶段：{raw_stage!r}") from exc
        else:
            raise ValueError("任务 stage 必须是字符串或 null")
        request = raw.get("request")
        if not isinstance(request, dict):
            raise ValueError("任务 request 必须是对象")
        # v2 落盘将省略的 price_tick 表示为 null。只核对结构和规范值，
        # 不能用当前策略目录否定历史任务，也不能让损坏记录参与后续写入。
        shape = dict(request)
        if shape.get("price_tick") is None:
            shape.pop("price_tick", None)
        try:
            normalized = canonicalize_backtest_request_shape(shape)
        except ValidationFailedError as exc:
            raise ValueError("任务 request 结构非法") from exc
        if normalized != request:
            raise ValueError("任务 request 与规范化配置不一致")
        progress = BacktestTaskProgress.from_payload(raw.get("progress"))
        raw_error = raw.get("error")
        error = (
            None if raw_error is None else BacktestTaskError.from_payload(raw_error)
        )
        run_id = raw.get("run_id")
        if run_id is not None and not isinstance(run_id, str):
            raise ValueError("任务 run_id 必须是字符串或 null")
        raw_can_cancel = raw.get("can_cancel")
        if not isinstance(raw_can_cancel, bool):
            raise ValueError("任务 can_cancel 必须是布尔值")
        if raw_can_cancel != (status in (TaskStatus.ACCEPTED, TaskStatus.RUNNING)):
            raise ValueError("任务 can_cancel 与状态不一致")
        task_id = raw.get("task_id")
        submission_key = raw.get("submission_key")
        request_id = raw.get("request_id")
        recovery_required = raw.get("recovery_required")
        if not isinstance(task_id, str) or not task_id.strip():
            raise ValueError("任务记录缺少有效 task_id")
        if not isinstance(submission_key, str) or not submission_key.strip():
            raise ValueError("任务记录缺少有效 submission_key")
        if not isinstance(request_id, str) or not request_id.strip():
            raise ValueError("任务记录缺少有效 request_id")
        if not isinstance(recovery_required, bool):
            raise ValueError("任务 recovery_required 必须是布尔值")
        raw_intent = raw.get("publish_intent")
        publish_intent = (
            None
            if raw_intent is None
            else BacktestTaskPublishIntent.from_payload(raw_intent)
        )
        return cls(
            task_id=task_id,
            submission_key=submission_key,
            request_id=request_id,
            status=status,
            stage=stage,
            request=request,
            progress=progress,
            created_at=_parse_datetime_text(raw.get("created_at"), "created_at"),
            started_at=(
                None
                if raw.get("started_at") is None
                else _parse_datetime_text(raw.get("started_at"), "started_at")
            ),
            updated_at=_parse_datetime_text(raw.get("updated_at"), "updated_at"),
            finished_at=(
                None
                if raw.get("finished_at") is None
                else _parse_datetime_text(raw.get("finished_at"), "finished_at")
            ),
            run_id=run_id,
            error=error,
            recovery_required=recovery_required,
            publish_intent=publish_intent,
        )


@dataclass(frozen=True, slots=True)
class BacktestTaskState:
    """同一结果根下的全部任务记录、提交键映射与当前活动任务标识。"""

    tasks: Mapping[str, BacktestTaskRecord] = field(default_factory=dict)
    submissions: Mapping[str, str] = field(default_factory=dict)
    active_task_id: str | None = None
    schema: str = TASK_STATE_SCHEMA
    schema_version: int = TASK_STATE_SCHEMA_VERSION

    def __post_init__(self) -> None:
        if self.schema != TASK_STATE_SCHEMA:
            raise ValueError(f"不支持的任务状态 schema：{self.schema!r}")
        if (
            isinstance(self.schema_version, bool)
            or not isinstance(self.schema_version, int)
            or self.schema_version != TASK_STATE_SCHEMA_VERSION
        ):
            raise ValueError(
                f"不支持的任务状态 schema_version：{self.schema_version!r}"
            )
        if not isinstance(self.tasks, Mapping):
            raise ValueError("tasks 必须是对象")
        normalized_tasks: dict[str, BacktestTaskRecord] = {}
        for key, record in self.tasks.items():
            if not isinstance(key, str) or not isinstance(
                record, BacktestTaskRecord
            ):
                raise ValueError("tasks 条目必须是 task_id -> BacktestTaskRecord")
            if key != record.task_id:
                raise ValueError("tasks 键与任务记录的 task_id 不一致")
            normalized_tasks[key] = record
        if not isinstance(self.submissions, Mapping):
            raise ValueError("submissions 必须是对象")
        normalized_submissions: dict[str, str] = {}
        for key, task_id in self.submissions.items():
            if not isinstance(key, str) or not key.strip():
                raise ValueError("submissions 键必须是非空字符串")
            if not isinstance(task_id, str) or task_id not in normalized_tasks:
                raise ValueError("submissions 引用了不存在的任务")
            record = normalized_tasks[task_id]
            if record.submission_key != key:
                raise ValueError("submissions 与任务记录的提交键不一致")
            normalized_submissions[key] = task_id
        expected_submissions = {
            record.submission_key: record.task_id
            for record in normalized_tasks.values()
        }
        if len(expected_submissions) != len(normalized_tasks):
            raise ValueError("多个任务共用了同一提交键")
        if normalized_submissions != expected_submissions:
            raise ValueError("submissions 与任务记录集合不一致")

        active_records = [
            record.task_id
            for record in normalized_tasks.values()
            if record.is_active
        ]
        if len(active_records) > 1:
            raise ValueError("同一结果根只能有一个活动任务")
        expected_active = active_records[0] if active_records else None
        if self.active_task_id != expected_active:
            raise ValueError("active_task_id 与活动任务状态不一致")

        object.__setattr__(
            self, "tasks", MappingProxyType(normalized_tasks)
        )
        object.__setattr__(
            self, "submissions", MappingProxyType(normalized_submissions)
        )

    def find_submission(self, submission_key: str) -> BacktestTaskRecord | None:
        task_id = self.submissions.get(submission_key)
        if task_id is None:
            return None
        return self.tasks.get(task_id)

    def with_task(
        self,
        record: BacktestTaskRecord,
        *,
        active_task_id: str | None | object = ...,
    ) -> BacktestTaskState:
        """返回包含更新后任务的新状态；默认沿用当前活动任务标识。"""
        tasks = dict(self.tasks)
        tasks[record.task_id] = record
        submissions = dict(self.submissions)
        submissions[record.submission_key] = record.task_id
        active = (
            self.active_task_id
            if active_task_id is ...
            else active_task_id
        )
        return BacktestTaskState(
            tasks=tasks,
            submissions=submissions,
            active_task_id=active,  # type: ignore[arg-type]
            schema=self.schema,
            schema_version=self.schema_version,
        )

    def to_payload(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "schema_version": self.schema_version,
            "tasks": {
                task_id: record.to_payload()
                for task_id, record in sorted(self.tasks.items())
            },
            "submissions": dict(sorted(self.submissions.items())),
            "active_task_id": self.active_task_id,
        }

    @classmethod
    def from_payload(cls, raw: object) -> BacktestTaskState:
        if not isinstance(raw, dict):
            raise ValueError("任务状态文件根节点必须是对象")
        if set(raw) != _STATE_FIELDS:
            raise ValueError("任务状态文件字段不符合约定")
        schema = raw.get("schema")
        if schema != TASK_STATE_SCHEMA:
            raise ValueError(f"不支持的任务状态 schema：{schema!r}")
        schema_version = raw.get("schema_version")
        if (
            isinstance(schema_version, bool)
            or not isinstance(schema_version, int)
            or schema_version != TASK_STATE_SCHEMA_VERSION
        ):
            raise ValueError(
                f"不支持的任务状态 schema_version：{schema_version!r}"
            )
        raw_tasks = raw.get("tasks")
        if not isinstance(raw_tasks, dict):
            raise ValueError("任务状态文件缺少 tasks 对象")
        tasks: dict[str, BacktestTaskRecord] = {}
        for key, value in raw_tasks.items():
            if not isinstance(key, str):
                raise ValueError("tasks 键必须是字符串")
            record = BacktestTaskRecord.from_payload(value)
            if record.task_id != key:
                raise ValueError("tasks 键与任务记录的 task_id 不一致")
            tasks[key] = record
        raw_submissions = raw.get("submissions")
        if not isinstance(raw_submissions, dict):
            raise ValueError("任务状态文件缺少 submissions 对象")
        submissions: dict[str, str] = {}
        for key, value in raw_submissions.items():
            if not isinstance(key, str):
                raise ValueError("submissions 键必须是字符串")
            if not isinstance(value, str):
                raise ValueError("submissions 值必须是字符串")
            submissions[key] = value
        active_task_id = raw.get("active_task_id")
        if active_task_id is not None and not isinstance(active_task_id, str):
            raise ValueError("active_task_id 必须是字符串或 null")
        return cls(
            tasks=tasks,
            submissions=submissions,
            active_task_id=active_task_id,
            schema=schema,
            schema_version=schema_version,
        )


def _lock_file_path(root: Path, kind: str) -> Path:
    # 与结果根同卷共享，不能依赖每个进程各自的 TEMP 或容器内的挂载路径。
    try:
        path = root.resolve(strict=True) / f".backtest-tasks.{kind}.lock"
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise TaskStoreError("任务锁路径不是普通文件")
        return path
    except (OSError, RuntimeError, ValueError) as exc:
        raise TaskStoreError("回测结果根目录路径无法解析") from exc


_LOCK_TABLE_GUARD = threading.Lock()
_STATE_LOCKS: dict[str, threading.Lock] = {}
_EXECUTION_LOCKS: dict[str, threading.Lock] = {}


def _get_in_process_lock(table: dict[str, threading.Lock], key: str) -> threading.Lock:
    with _LOCK_TABLE_GUARD:
        lock = table.get(key)
        if lock is None:
            lock = threading.Lock()
            table[key] = lock
        return lock


def _ensure_lock_byte(handle: Any) -> None:
    handle.seek(0, os.SEEK_END)
    if handle.tell() == 0:
        handle.write(b"\0")
        handle.flush()
    handle.seek(0)


def _lock_file_blocking(handle: Any, *, read_only: bool) -> None:
    if sys.platform == "win32":  # pragma: no cover - Windows 分支
        import msvcrt

        if not read_only:
            _ensure_lock_byte(handle)
        msvcrt.locking(handle.fileno(), msvcrt.LK_RLCK if read_only else msvcrt.LK_LOCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_SH if read_only else fcntl.LOCK_EX)


def _try_lock_file(handle: Any) -> bool:
    try:
        if sys.platform == "win32":  # pragma: no cover - Windows 分支
            import msvcrt

            _ensure_lock_byte(handle)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        if (
            isinstance(exc, BlockingIOError)
            or exc.errno in (errno.EACCES, errno.EAGAIN)
        ):
            return False
        raise
    return True


def _unlock_file(handle: Any) -> None:
    if sys.platform == "win32":  # pragma: no cover - Windows 分支
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@contextmanager
def state_lock(root: Path, *, read_only: bool = False) -> Iterator[None]:
    """阻塞获取状态锁：跨进程文件锁 + 进程内线程锁，保护短暂读改写。"""
    lock_path = _lock_file_path(root, TASK_STATE_LOCK_KIND)
    in_process = _get_in_process_lock(_STATE_LOCKS, str(lock_path))
    with in_process:
        try:
            handle = lock_path.open("rb" if read_only else "a+b")
        except FileNotFoundError as exc:
            if read_only:
                # 未写过任务或旧版只读卷上没有锁文件，读取原子替换的快照。
                yield
                return
            raise TaskStoreError("无法打开任务状态锁") from exc
        except OSError as exc:
            raise TaskStoreError("无法打开任务状态锁") from exc
        locked = False
        try:
            try:
                _lock_file_blocking(handle, read_only=read_only)
                locked = True
            except OSError as exc:
                raise TaskStoreError("无法获取任务状态锁") from exc
            yield
        finally:
            if locked:
                with contextlib.suppress(OSError):
                    _unlock_file(handle)
            with contextlib.suppress(OSError):
                handle.close()


class TaskExecutionSlot:
    """已取得的唯一执行名额；释放前持有跨进程文件锁与进程内线程锁。"""

    def __init__(
        self,
        *,
        root: Path,
        lock_path: Path,
        handle: Any,
        in_process: threading.Lock,
    ) -> None:
        self._root = root
        self._lock_path = lock_path
        self._handle = handle
        self._in_process = in_process
        self._released = False
        self._release_guard = threading.Lock()

    @property
    def root(self) -> Path:
        return self._root

    @property
    def lock_path(self) -> Path:
        return self._lock_path

    @property
    def released(self) -> bool:
        return self._released

    def release(self) -> None:
        """释放名额；重复调用安全。"""
        with self._release_guard:
            if self._released:
                return
            self._released = True
        try:
            with contextlib.suppress(OSError):
                _unlock_file(self._handle)
        finally:
            with contextlib.suppress(OSError):
                self._handle.close()
            self._in_process.release()


def try_acquire_execution_slot(root: Path, generation: int) -> TaskExecutionSlot | None:
    """非阻塞尝试取得结果根的唯一执行名额；已被占用返回 ``None``。"""
    lock_path = _lock_file_path(root, f"{TASK_EXECUTION_LOCK_KIND}.{generation}")
    in_process = _get_in_process_lock(_EXECUTION_LOCKS, str(lock_path))
    if not in_process.acquire(blocking=False):
        return None
    handle: Any = None
    try:
        try:
            handle = lock_path.open("a+b")
        except OSError as exc:
            raise TaskStoreError("无法打开执行名额锁") from exc
        try:
            acquired = _try_lock_file(handle)
        except OSError as exc:
            raise TaskStoreError("无法获取执行名额锁") from exc
        if not acquired:
            with contextlib.suppress(OSError):
                handle.close()
            in_process.release()
            return None
    except BaseException:
        with contextlib.suppress(OSError):
            if handle is not None and not handle.closed:
                handle.close()
        if in_process.locked():
            in_process.release()
        raise
    return TaskExecutionSlot(
        root=root,
        lock_path=lock_path,
        handle=handle,
        in_process=in_process,
    )


class BacktestTaskStore:
    """结果根上的任务状态文件读写入口；原子替换、严格解析、不覆盖历史。"""

    schema = TASK_STATE_SCHEMA
    schema_version = TASK_STATE_SCHEMA_VERSION

    def __init__(self, root: Path | str) -> None:
        if isinstance(root, str):
            if not root.strip():
                raise ValueError("root 不能为空")
            resolved = Path(root)
        elif isinstance(root, Path):
            resolved = root
        else:
            raise ValueError(f"root 必须是 Path 或字符串：{root!r}")
        self._root = resolved

    @property
    def root(self) -> Path:
        return self._root

    @property
    def state_path(self) -> Path:
        return self._root / TASK_STATE_FILENAME

    def _require_root(self) -> Path:
        try:
            if not self._root.is_dir():
                raise TaskStoreError("回测结果根目录不可用")
            return self._root
        except OSError as exc:
            raise TaskStoreError("回测结果根目录不可用") from exc

    @contextmanager
    def state_lock(self) -> Iterator[None]:
        self._require_root()
        with state_lock(self._root):
            yield

    def load_state_locked(self) -> BacktestTaskState:
        """读取最新状态；调用方必须持有状态锁。文件不存在返回空状态。"""
        root = self._require_root()
        path = root / TASK_STATE_FILENAME
        try:
            path.lstat()
        except FileNotFoundError:
            return BacktestTaskState()
        except OSError as exc:
            raise TaskStoreError("任务状态文件无法访问") from exc
        try:
            if path.is_symlink() or not path.is_file():
                raise TaskStoreError("任务状态路径不是普通文件")
            text = path.read_text(encoding="utf-8")
        except TaskStoreError:
            raise
        except (OSError, UnicodeDecodeError) as exc:
            raise TaskStoreError("任务状态文件无法读取") from exc
        try:
            payload = _parse_json_payload(text)
        except (ValueError, RecursionError) as exc:
            raise TaskStoreError("任务状态文件内容损坏") from exc
        try:
            return BacktestTaskState.from_payload(payload)
        except (TypeError, ValueError) as exc:
            raise TaskStoreError(f"任务状态文件内容损坏：{exc}") from exc

    def save_state_locked(self, state: BacktestTaskState) -> None:
        """原子保存状态；调用方必须持有状态锁。失败保留旧文件并清理临时文件。

        写入前再次确认状态路径不存在或为普通文件：目录、符号链接等其他路径形式
        一律拒绝，避免替换合法路径或写入旁路位置。
        """
        root = self._require_root()
        if not isinstance(state, BacktestTaskState):
            raise ValueError("state 必须是 BacktestTaskState")
        state_path = root / TASK_STATE_FILENAME
        try:
            state_path.lstat()
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise TaskStoreError("任务状态路径无法访问") from exc
        else:
            if state_path.is_symlink() or not state_path.is_file():
                raise TaskStoreError("任务状态路径不是普通文件")
        content = json.dumps(
            state.to_payload(),
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        temp_path = root / f"{TASK_STATE_TEMP_PREFIX}{uuid.uuid4().hex}.tmp"
        try:
            with temp_path.open("x", encoding="utf-8", newline="") as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, root / TASK_STATE_FILENAME)
        except BaseException:
            with contextlib.suppress(OSError):
                temp_path.unlink()
            raise

    def load_state(self) -> BacktestTaskState:
        """在状态锁内读取最新状态（读取不触发恢复或写入）。"""
        with state_lock(self._require_root(), read_only=True):
            return self.load_state_locked()

    def save_state(self, state: BacktestTaskState) -> None:
        """在状态锁内原子保存状态。"""
        with self.state_lock():
            self.save_state_locked(state)

    def try_acquire_execution_slot(
        self, state: BacktestTaskState | None = None,
    ) -> TaskExecutionSlot | None:
        """在同一状态锁内按最新持久记录选择执行锁。"""
        if state is None:
            with self.state_lock():
                return self.try_acquire_execution_slot(self.load_state_locked())
        # 只有启动前取消允许跳过仍由其他进程持有的旧名额。该终态不可变，
        # 历史只追加，故计数可作为跨进程一致的代次，无需额外写入或更改 schema。
        # 旧回调只能释放旧锁，start_task 也会在状态锁内拒绝已取消的任务。
        generation = sum(
            task.status is TaskStatus.CANCELLED and task.started_at is None
            for task in state.tasks.values()
        )
        return try_acquire_execution_slot(self._require_root(), generation)
