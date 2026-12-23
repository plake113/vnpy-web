"""回测任务提交入口的请求校验与写入门禁（issue #119，BT06）。

``POST /api/v1/backtest-tasks`` 在真正受理任务前先完成两件事：

- 复用离线配置预检解析原始 JSON 请求体并校验提交配置，同时校验
  ``Idempotency-Key`` 请求头（非空、1–128 个 ASCII 字母、数字、点、下划线或连字符）；
  配置或请求头错误统一返回 ``422 VALIDATION_ERROR`` 字段级反馈，不回显提交值或
  本机路径，也不写入任何状态；
- 按 ``BACKTEST_TASKS_ENABLED`` 与 ``BACKTEST_RESULT_ROOT`` 检查写入前置条件：
  默认关闭、结果根未配置、不存在 / 不是目录或不可写时返回可区分的 ``503``，
  不创建旁路目录、不写任务记录或结果包，也不访问数据库或行情库；
- 提供不访问策略登记表的提交结构归一化探针，供入口在完整预检前只读查找已受理
  幂等记录（运行中 / 终态同键重放不要求原策略仍可用）；探针不输出错误、不写文件，
  JSON / 请求头 / 基础结构非法时返回空并回退完整预检。

任务状态记录、执行名额与后台执行由受理服务（:mod:`task_service`）和后台执行器
（:mod:`task_execution`）接入；本模块负责请求校验、重放探针与写入前置门禁，不写任何文件。
"""

from __future__ import annotations

import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.core.config import Settings
from app.core.exceptions import ServiceUnavailableError, ValidationFailedError
from app.domain.strategy_registry import StrategyRegistry
from app.schemas.backtest_workflow import BacktestPreflightRead
from app.services.backtest.preflight import (
    canonicalize_backtest_request_shape,
    decode_backtest_request_json,
    validate_backtest_preflight,
)
from app.services.backtest.query import (
    BACKTEST_RESULT_ROOT_NOT_CONFIGURED,
    BACKTEST_RESULT_ROOT_UNAVAILABLE,
)

__all__ = [
    "BACKTEST_RESULT_ROOT_NOT_CONFIGURED",
    "BACKTEST_RESULT_ROOT_NOT_WRITABLE",
    "BACKTEST_RESULT_ROOT_UNAVAILABLE",
    "BACKTEST_TASK_STORAGE_UNAVAILABLE",
    "BACKTEST_TASKS_DISABLED",
    "IDEMPOTENCY_KEY_HEADER",
    "PreparedBacktestTaskSubmission",
    "ProbedTaskSubmission",
    "ensure_task_write_ready",
    "parse_idempotency_key",
    "probe_task_submission_replay",
    "resolve_task_query_root",
    "validate_task_submission",
]

BACKTEST_TASKS_DISABLED = "BACKTEST_TASKS_DISABLED"
BACKTEST_RESULT_ROOT_NOT_WRITABLE = "BACKTEST_RESULT_ROOT_NOT_WRITABLE"
BACKTEST_TASK_STORAGE_UNAVAILABLE = "BACKTEST_TASK_STORAGE_UNAVAILABLE"

IDEMPOTENCY_KEY_HEADER = "Idempotency-Key"
_IDEMPOTENCY_KEY_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,128}$")

_READ_MODE_BITS = stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH
_WRITE_MODE_BITS = stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH
_EXECUTE_MODE_BITS = stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH


@dataclass(frozen=True, slots=True)
class PreparedBacktestTaskSubmission:
    """通过配置预检与请求头校验的一次提交（尚未受理）。"""

    idempotency_key: str
    preflight: BacktestPreflightRead


@dataclass(frozen=True, slots=True)
class ProbedTaskSubmission:
    """仅通过结构归一化与请求头校验的提交快照，用于幂等重放预判。"""

    idempotency_key: str
    canonical_request: dict[str, Any]


def _header_error(message: str, type_: str) -> dict[str, object]:
    return {
        "loc": ["header", IDEMPOTENCY_KEY_HEADER],
        "msg": message,
        "type": type_,
    }


def parse_idempotency_key(value: str | None) -> str:
    """校验 ``Idempotency-Key``；缺失或非法时返回字段级 ``422``。"""
    if value is None:
        raise ValidationFailedError(
            details=[
                _header_error(
                    f"缺少必填请求头 {IDEMPOTENCY_KEY_HEADER}",
                    "missing",
                )
            ]
        )
    if _IDEMPOTENCY_KEY_PATTERN.fullmatch(value) is None:
        raise ValidationFailedError(
            details=[
                _header_error(
                    f"{IDEMPOTENCY_KEY_HEADER} 必须为 1–128 个 ASCII 字母、数字、"
                    "点、下划线或连字符",
                    "value_error",
                )
            ]
        )
    return value


def validate_task_submission(
    raw_body: bytes | str,
    idempotency_key: str | None,
    *,
    registry: StrategyRegistry | None = None,
) -> PreparedBacktestTaskSubmission:
    """复用配置预检与提交键校验；同时收集两处字段级错误后再拒绝。"""
    errors: list[dict[str, object]] = []
    preflight: BacktestPreflightRead | None = None
    try:
        preflight = validate_backtest_preflight(raw_body, registry=registry)
    except ValidationFailedError as exc:
        if isinstance(exc.details, list):
            errors.extend(exc.details)
        else:
            errors.append(
                {"loc": ["body"], "msg": exc.message, "type": "value_error"}
            )

    key: str | None = None
    try:
        key = parse_idempotency_key(idempotency_key)
    except ValidationFailedError as exc:
        if isinstance(exc.details, list):
            errors.extend(exc.details)
        else:
            errors.append(
                {
                    "loc": ["header", IDEMPOTENCY_KEY_HEADER],
                    "msg": exc.message,
                    "type": "value_error",
                }
            )

    if errors:
        raise ValidationFailedError(details=errors)
    if preflight is None or key is None:  # pragma: no cover - 防御性兜底
        raise ValidationFailedError(
            details=[
                {"loc": ["body"], "msg": "请求校验失败", "type": "value_error"}
            ]
        )
    return PreparedBacktestTaskSubmission(
        idempotency_key=key,
        preflight=preflight,
    )


def probe_task_submission_replay(
    raw_body: bytes | str,
    idempotency_key: str | None,
) -> ProbedTaskSubmission | None:
    """尝试只按提交结构规范化请求，用于在完整预检前查找已受理任务。

    不访问策略登记表、数据库、行情库或结果根。JSON、请求头或基础结构非法时
    返回 ``None``，由调用方回退到 :func:`validate_task_submission` 以获得与
    普通提交一致的字段级 ``422`` 反馈；本函数自身不输出错误、不写任何文件。
    """
    try:
        payload = decode_backtest_request_json(raw_body)
        key = parse_idempotency_key(idempotency_key)
        canonical = canonicalize_backtest_request_shape(payload)
    except ValidationFailedError:
        return None
    return ProbedTaskSubmission(
        idempotency_key=key,
        canonical_request=canonical,
    )


def _root_unavailable(message: str) -> ServiceUnavailableError:
    return ServiceUnavailableError(
        message,
        code=BACKTEST_RESULT_ROOT_UNAVAILABLE,
    )


def _configured_root_path(settings: Settings) -> Path:
    raw = settings.backtest_result_root
    if raw is None:
        raise ServiceUnavailableError(
            "回测结果根目录未配置（请设置 BACKTEST_RESULT_ROOT）",
            code=BACKTEST_RESULT_ROOT_NOT_CONFIGURED,
        )
    if isinstance(raw, str):
        if not raw.strip():
            raise ServiceUnavailableError(
                "回测结果根目录未配置（请设置 BACKTEST_RESULT_ROOT）",
                code=BACKTEST_RESULT_ROOT_NOT_CONFIGURED,
            )
        return Path(raw)
    if isinstance(raw, Path):
        return raw
    raise _root_unavailable("回测结果根目录配置非法")


def _resolve_available_root(settings: Settings) -> Path:
    path = _configured_root_path(settings)
    try:
        resolved = path.resolve(strict=True)
    except (OSError, RuntimeError, ValueError) as exc:
        raise _root_unavailable("回测结果根目录不可用：目录不存在或无法访问") from exc

    try:
        if not resolved.is_dir():
            raise _root_unavailable("回测结果根目录不可用：路径不是目录")
        mode = resolved.stat().st_mode
        readable = (
            os.access(resolved, os.R_OK | os.X_OK)
            and bool(mode & _READ_MODE_BITS)
            and bool(mode & _EXECUTE_MODE_BITS)
        )
        if not readable or not os.access(resolved, os.X_OK):
            raise _root_unavailable("回测结果根目录不可用：目录不可读取")
    except ServiceUnavailableError:
        raise
    except OSError as exc:
        raise _root_unavailable("回测结果根目录不可用：目录无法访问") from exc
    return resolved


def resolve_task_query_root(settings: Settings) -> Path:
    """只读解析任务记录所在结果根；不要求写开关或写权限。"""
    return _resolve_available_root(settings)


def ensure_task_write_ready(settings: Settings) -> Path:
    """检查写入开关与结果根可写性；只读探测，不创建目录或文件。"""
    if not settings.backtest_tasks_enabled:
        raise ServiceUnavailableError(
            "回测任务写入未开启（请设置 BACKTEST_TASKS_ENABLED=true）",
            code=BACKTEST_TASKS_DISABLED,
        )

    resolved = _resolve_available_root(settings)
    try:
        mode = resolved.stat().st_mode
        writable = (
            os.access(resolved, os.W_OK | os.X_OK)
            and bool(mode & _WRITE_MODE_BITS)
            and bool(mode & _EXECUTE_MODE_BITS)
        )
        if not writable:
            raise ServiceUnavailableError(
                "回测结果根目录不可写（请检查挂载目录权限）",
                code=BACKTEST_RESULT_ROOT_NOT_WRITABLE,
            )
    except ServiceUnavailableError:
        raise
    except OSError as exc:
        raise _root_unavailable("回测结果根目录不可用：目录无法访问") from exc
    return resolved
