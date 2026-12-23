"""回测任务后台执行、发布意图与结果核对（issue #121，BT08）。

应用生命周期在显式开启任务写入时启动单个专用后台工作线程；HTTP 请求只负责在
受理记录落盘后把 ``TaskExecutionHandle`` 交给执行器即返回，客户端断开不会取消
任务。工作线程不共享请求作用域的数据库会话或行情库连接：

- 每次执行独立创建 SQLAlchemy 异步引擎 / 会话读取合约元数据，完成后释放引擎；
- 每次执行独立打开并在 ``finally`` 中关闭 :class:`MarketStore`；
- 复用 :func:`prepare_single_backtest` 与
  :func:`publish_prepared_single_backtest`，不拼装 CLI 命令；
- 开始执行时写入 ``started_at`` 并按 ``preparing`` → ``loading`` → ``simulating``
  → ``packaging`` → ``publishing`` 单调推进阶段，每次迁移更新 ``updated_at``；
  终态保留最后阶段并写入 ``finished_at``，时间统一使用 UTC，终态后不再改写；
- 进度 ``completed_sessions`` 按已完成逐日快照单调推进（包含末个不调用策略的会话），
  ``total_sessions`` 在交易日历确定前保持为空，阶段切换时随阶段一起刷新；进度回调
  只读，不改变观察、成交、净值或 CLI 结果，计算完成到发布前不暴露运行标识；
- 执行中受理取消（``cancel_requested``）后，工作单元在读取行情前后、交易会话边界、
  打包前后与进入发布前检查取消并协作式停止，记为 ``cancelled``（保留最后阶段与进度、
  写入结束时刻、不产出任何结果包或截断报告）；清理完成前保留执行名额，若计算同时
  报错仍按已受理取消结束，停止后名额恢复。取消与发布意图在同一状态锁内裁决先后：
  取消先持久化则写入发布意图失败、不调用发布且不留下结果包；发布意图先持久化则
  取消返回 ``409`` 且已发布结果保持完整；终态后的迟到回调不能改写记录。

发布前预分配运行标识并保存内部发布意图（运行标识、预期 manifest 字节的
SHA-256 与实际交易规格）；发布意图先随任务状态原子落盘，之后才调用原子发布。
发布后按运行标识扫描结果根并核对唯一完整结果包（v3、清单摘要、实际规格、六类
普通文件与只读契约校验）才把任务记为 ``succeeded`` 并暴露 ``run_id``。明确发布
失败且确认无包记 ``failed`` 并保留稳定原因；结果不可读、重复标识、包损坏或摘要不符保留
``publishing`` 与发布意图并标记 ``recovery_required``，不暴露运行标识、不覆盖或
删除结果。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import threading
import uuid
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import Settings
from app.core.exceptions import ConflictError
from app.core.logging import reset_request_id, set_request_id
from app.domain.enums import Interval
from app.domain.strategy_catalog import builtin_strategy_registry
from app.domain.strategy_registry import (
    StrategyDescriptor,
    StrategyParameterType,
)
from app.services.backtest.configuration import (
    ExplicitBacktestConfig,
    ValidatedBacktestConfiguration,
    validate_backtest_configuration,
)
from app.services.backtest.encoding import canonical_decimal
from app.services.backtest.package import (
    ARTIFACT_FILENAMES,
    MANIFEST_FILENAME,
    MANIFEST_SCHEMA,
    RESULT_SCHEMA_VERSION,
)
from app.services.backtest.rejections import BacktestInputRejection
from app.services.backtest.single_run import (
    PreparedSingleBacktest,
    prepare_single_backtest,
    publish_prepared_single_backtest,
)
from app.services.backtest.spec import InstrumentMetadata, load_instrument_metadata
from app.services.backtest.task_service import (
    BACKTEST_TASK_EXECUTION_FAILED,
    BACKTEST_TASK_PUBLISH_FAILED,
    BACKTEST_TASK_PUBLISH_UNCONFIRMED,
    BacktestTaskService,
    TaskExecutionHandle,
    TaskTransitionError,
    reconcile_owned_unpublished_tasks,
    recover_abandoned_task,
)
from app.services.backtest.task_store import (
    BacktestTaskError,
    BacktestTaskProgress,
    BacktestTaskPublishIntent,
    TaskExecutionSlot,
    TaskStage,
    TaskStatus,
)
from app.services.backtest.view import load_result_view
from app.services.market_store import MarketStore

__all__ = [
    "BacktestTaskBackgroundExecutor",
    "PublishVerification",
    "PublishVerificationStatus",
    "build_publish_intent",
    "validated_configuration_from_task_request",
    "verify_published_package",
]

logger = logging.getLogger(__name__)

_ALLOWED_REQUEST_FIELDS = frozenset(
    {
        "strategy_id",
        "strategy_version",
        "strategy_parameters",
        "instrument_key",
        "start_date",
        "end_date",
        "initial_capital",
        "lookback_bars",
        "risk_free_rate_annual",
        "min_trade_unit",
        "price_tick",
        "slippage",
        "fee_per_unit",
        "source_task_id",
        "source_run_id",
    }
)
_SLUG_PATTERN = re.compile(r"[^A-Za-z0-9._-]+")
_EXECUTION_FAILED_MESSAGE = "回测任务执行失败"
_PUBLISH_FAILED_MESSAGE = "回测结果发布失败"
_PUBLISH_FAILED_REASON = "PUBLISH_FAILED_NO_VISIBLE_PACKAGE"
_PUBLISH_UNCONFIRMED_MESSAGE = "回测结果发布未确认，需要核对完整结果包"
_STAGE_BY_NAME: dict[str, TaskStage] = {
    "preparing": TaskStage.PREPARING,
    "loading": TaskStage.LOADING,
    "simulating": TaskStage.SIMULATING,
    "packaging": TaskStage.PACKAGING,
}
_REQUEST_CONTEXT_KEYS = ("instrument_key", "start_date", "end_date")


class PublishVerificationStatus(StrEnum):
    """发布完成核对结果。"""

    MATCHED = "matched"
    NOT_FOUND = "not_found"
    UNCONFIRMED = "unconfirmed"


@dataclass(frozen=True, slots=True)
class PublishVerification:
    """按发布意图核对结果根的结论；原因文本不包含本机路径。"""

    status: PublishVerificationStatus
    reason: str | None = None


def _require_request_text(request: Mapping[str, Any], key: str) -> str:
    value = request.get(key)
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError(f"任务请求字段 {key} 不是有效非空字符串")
    return value


def _require_request_int(request: Mapping[str, Any], key: str) -> int:
    value = request.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"任务请求字段 {key} 不是整数")
    return value


def _parse_decimal_text(value: object, label: str) -> Decimal:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(f"{label} 必须是十进制字符串")
    try:
        parsed = Decimal(value)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{label} 不是合法十进制字符串") from exc
    if not parsed.is_finite():
        raise ValueError(f"{label} 必须是有限十进制字符串")
    return parsed


def _require_request_decimal(request: Mapping[str, Any], key: str) -> Decimal:
    value = request.get(key)
    if value is None:
        raise ValueError(f"任务请求字段 {key} 必须是十进制字符串")
    return _parse_decimal_text(value, f"任务请求字段 {key}")


def _optional_request_decimal(
    request: Mapping[str, Any], key: str
) -> Decimal | None:
    value = request.get(key)
    if value is None:
        return None
    return _parse_decimal_text(value, f"任务请求字段 {key}")


def _require_request_date(request: Mapping[str, Any], key: str) -> date:
    value = request.get(key)
    if not isinstance(value, str) or not value:
        raise ValueError(f"任务请求字段 {key} 必须是日期字符串")
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"任务请求字段 {key} 不是合法日期") from exc
    if parsed.isoformat() != value:
        raise ValueError(f"任务请求字段 {key} 必须是 YYYY-MM-DD")
    return parsed


def _strategy_parameters_from_request(
    request: Mapping[str, Any],
    descriptor: StrategyDescriptor,
) -> dict[str, int | Decimal]:
    raw = request.get("strategy_parameters")
    if not isinstance(raw, Mapping):
        raise ValueError("任务请求字段 strategy_parameters 必须是对象")
    declared = {spec.name: spec for spec in descriptor.parameters}
    converted: dict[str, int | Decimal] = {}
    for name, value in raw.items():
        spec = declared.get(name)
        if spec is None:
            raise ValueError(f"任务请求包含未声明策略参数 {name}")
        if spec.value_type is StrategyParameterType.INTEGER:
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"策略参数 {name} 必须是整数")
            converted[name] = value
        else:
            converted[name] = _parse_decimal_text(value, f"策略参数 {name}")
    return converted


def validated_configuration_from_task_request(
    request: Mapping[str, Any],
) -> ValidatedBacktestConfiguration:
    """把已持久化的规范化请求还原为统一校验入口接受的显式配置。

    ``price_tick = null`` 保持“省略、待元数据补齐”的含义；可选复跑来源字段不参与
    执行条件。任何被篡改、缺项或非法值仍经 :func:`validate_backtest_configuration`
    拒绝。
    """
    if not isinstance(request, Mapping):
        raise ValueError("任务请求必须是对象")
    unknown = set(request) - _ALLOWED_REQUEST_FIELDS
    if unknown:
        raise ValueError(
            f"任务请求包含不允许的字段：{', '.join(sorted(unknown))}"
        )
    source_task_id = request.get("source_task_id")
    source_run_id = request.get("source_run_id")
    if source_task_id is not None and source_run_id is not None:
        raise ValueError("任务请求不能同时提供 source_task_id 与 source_run_id")

    registry = builtin_strategy_registry()
    selection = registry.select(
        _require_request_text(request, "strategy_id"),
        _require_request_text(request, "strategy_version"),
    )
    if selection.descriptor.interval is not Interval.DAILY:
        raise ValueError("任务策略不适用于日线运行")
    config = ExplicitBacktestConfig(
        strategy_id=selection.strategy_id,
        strategy_version=selection.version,
        strategy_parameters=_strategy_parameters_from_request(
            request, selection.descriptor
        ),
        instrument_key=_require_request_text(request, "instrument_key"),
        start_date=_require_request_date(request, "start_date"),
        end_date=_require_request_date(request, "end_date"),
        initial_capital=_require_request_decimal(request, "initial_capital"),
        lookback_bars=_require_request_int(request, "lookback_bars"),
        risk_free_rate_annual=_require_request_decimal(
            request, "risk_free_rate_annual"
        ),
        min_trade_unit=_require_request_int(request, "min_trade_unit"),
        price_tick=_optional_request_decimal(request, "price_tick"),
        slippage=_require_request_decimal(request, "slippage"),
        fee_per_unit=_require_request_decimal(request, "fee_per_unit"),
    )
    return validate_backtest_configuration(config, registry=registry)


def _instrument_spec_payload(prepared: PreparedSingleBacktest) -> dict[str, Any]:
    spec = prepared.resolved_spec.spec
    return {
        "instrument_key": spec.instrument_key,
        "price_tick": canonical_decimal(
            spec.price_tick, name="instrument_spec.price_tick"
        ),
        "min_trade_unit": spec.min_trade_unit,
        "slippage": canonical_decimal(
            spec.slippage, name="instrument_spec.slippage"
        ),
        "fee_per_unit": canonical_decimal(
            spec.fee_per_unit, name="instrument_spec.fee_per_unit"
        ),
        "sources": dict(prepared.resolved_spec.sources.as_dict()),
    }


def build_publish_intent(
    prepared: PreparedSingleBacktest,
) -> BacktestTaskPublishIntent:
    """由内存完整结果包构建发布意图（预分配标识、清单摘要、实际规格）。"""
    if not isinstance(prepared, PreparedSingleBacktest):
        raise ValueError("prepared 必须是 PreparedSingleBacktest")
    manifest_text = prepared.package.files[MANIFEST_FILENAME]
    return BacktestTaskPublishIntent(
        run_id=prepared.run_id,
        manifest_digest=hashlib.sha256(manifest_text.encode("utf-8")).hexdigest(),
        instrument_spec=_instrument_spec_payload(prepared),
    )


def _directory_name_matches_run_id(name: str, run_id: str) -> bool:
    """与原子发布命名一致的兜底识别，仅用于 manifest 不可读时定位候选目录。"""
    slug = _SLUG_PATTERN.sub("-", run_id).strip("-._")[:40] or "run"
    digest = hashlib.sha256(run_id.encode("utf-8")).hexdigest()[:8]
    pattern = (
        rf"^\d{{8}}T\d{{6}}Z-{re.escape(slug)}-{re.escape(digest)}"
        r"(?:-\d+)?$"
    )
    return re.match(pattern, name) is not None


def _visible_directories(root: Path) -> list[Path]:
    entries = sorted(root.iterdir(), key=lambda path: path.name)
    visible: list[Path] = []
    for entry in entries:
        if entry.name.startswith("."):
            continue
        try:
            if entry.is_symlink() or not entry.is_dir():
                continue
            resolved = entry.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            # 可见条目存在但暂时无法访问：扫描证据不足，不能据此认定无包。
            raise OSError("结果目录条目无法访问") from exc
        except ValueError:
            continue
        try:
            resolved.relative_to(root)
        except ValueError:
            continue
        if resolved.parent != root:
            continue
        visible.append(resolved)
    return visible


def _reject_json_constant(token: str) -> Any:
    raise ValueError(f"不允许的 JSON 常量：{token}")


def _read_manifest_identity(
    directory: Path,
) -> Mapping[str, Any] | None:
    path = directory / MANIFEST_FILENAME
    try:
        if path.is_symlink() or not path.is_file():
            return None
        raw = path.read_bytes()
    except FileNotFoundError:
        return None
    except (OSError, RuntimeError) as exc:
        # 存储暂时不可读与“清单缺失 / 损坏”区分开，避免误判为无包。
        raise OSError("结果清单无法读取") from exc
    try:
        payload = json.loads(
            raw.decode("utf-8"),
            parse_constant=_reject_json_constant,
        )
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    return payload if isinstance(payload, dict) else None


def _normalized_intent_spec(intent: BacktestTaskPublishIntent) -> dict[str, Any]:
    expected = dict(intent.instrument_spec)
    expected["sources"] = dict(intent.instrument_spec["sources"])
    return expected


def _validate_published_candidate(
    directory: Path,
    root: Path,
    intent: BacktestTaskPublishIntent,
) -> str | None:
    try:
        if directory.is_symlink():
            return "结果目录不允许符号链接"
        resolved = directory.resolve(strict=True)
        resolved.relative_to(root)
        if resolved.parent != root:
            return "结果目录越出结果根目录"
    except (OSError, RuntimeError, ValueError):
        return "结果目录无法访问"

    manifest_path = resolved / MANIFEST_FILENAME
    try:
        if manifest_path.is_symlink() or not manifest_path.is_file():
            return "结果清单不存在或不是普通文件"
        raw = manifest_path.read_bytes()
    except OSError:
        return "结果清单无法读取"
    if hashlib.sha256(raw).hexdigest() != intent.manifest_digest:
        return "结果清单摘要与发布意图不一致"
    try:
        payload = json.loads(
            raw.decode("utf-8"),
            parse_constant=_reject_json_constant,
        )
    except (UnicodeDecodeError, ValueError, RecursionError):
        return "结果清单损坏"
    if not isinstance(payload, dict):
        return "结果清单必须是对象"
    if payload.get("schema") != MANIFEST_SCHEMA:
        return "结果清单 schema 不符合约定"
    if payload.get("schema_version") != RESULT_SCHEMA_VERSION:
        return "结果清单版本与 v3 约定不一致"
    if payload.get("run_id") != intent.run_id:
        return "结果清单运行标识与发布意图不一致"
    manifest_spec = payload.get("instrument_spec")
    expected_spec = _normalized_intent_spec(intent)
    if not isinstance(manifest_spec, Mapping) or dict(manifest_spec) != expected_spec:
        return "结果清单实际交易规格与发布意图不一致"

    for filename in ARTIFACT_FILENAMES:
        file_path = resolved / filename
        try:
            if file_path.is_symlink():
                return f"结果产物 {filename} 不允许符号链接"
            if not file_path.exists():
                return f"结果包缺少产物 {filename}"
            if not file_path.is_file():
                return f"结果产物 {filename} 不是普通文件"
            file_path.resolve(strict=True).relative_to(resolved)
        except OSError:
            return f"结果产物 {filename} 无法访问"
        except ValueError:
            return f"结果产物 {filename} 越出结果目录"

    try:
        view = load_result_view(resolved)
    except Exception:  # noqa: BLE001 - 任何契约校验失败都按发布未确认处理
        return "结果包损坏或契约校验失败"
    if view.manifest.get("run_id") != intent.run_id:
        return "结果清单运行标识与发布意图不一致"
    if view.manifest.get("schema_version") != RESULT_SCHEMA_VERSION:
        return "结果清单版本与 v3 约定不一致"
    view_spec = view.manifest.get("instrument_spec")
    if not isinstance(view_spec, Mapping) or dict(view_spec) != expected_spec:
        return "结果清单实际交易规格与发布意图不一致"
    return None


def verify_published_package(
    root: Path | str,
    intent: BacktestTaskPublishIntent,
) -> PublishVerification:
    """按发布意图扫描可见结果并核对唯一完整结果包。"""
    if not isinstance(intent, BacktestTaskPublishIntent):
        raise ValueError("intent 必须是 BacktestTaskPublishIntent")
    try:
        raw_root = Path(root) if not isinstance(root, Path) else root
        resolved_root = raw_root.resolve(strict=True)
        if not resolved_root.is_dir():
            return PublishVerification(
                PublishVerificationStatus.UNCONFIRMED,
                reason="结果根不是目录",
            )
        directories = _visible_directories(resolved_root)
    except (OSError, RuntimeError, TypeError, ValueError):
        return PublishVerification(
            PublishVerificationStatus.UNCONFIRMED,
            reason="结果根无法读取",
        )

    candidates: list[Path] = []
    try:
        for directory in directories:
            payload = _read_manifest_identity(directory)
            if payload is not None:
                manifest_run_id = payload.get("run_id")
                if isinstance(manifest_run_id, str) and manifest_run_id.strip():
                    if manifest_run_id == intent.run_id:
                        candidates.append(directory)
                    continue
            if _directory_name_matches_run_id(directory.name, intent.run_id):
                candidates.append(directory)
    except OSError:
        return PublishVerification(
            PublishVerificationStatus.UNCONFIRMED,
            reason="结果根无法读取",
        )

    if not candidates:
        return PublishVerification(PublishVerificationStatus.NOT_FOUND)
    if len(candidates) > 1:
        return PublishVerification(
            PublishVerificationStatus.UNCONFIRMED,
            reason="结果根中存在多个匹配的运行标识",
        )
    reason = _validate_published_candidate(
        candidates[0],
        resolved_root,
        intent,
    )
    if reason is not None:
        return PublishVerification(
            PublishVerificationStatus.UNCONFIRMED,
            reason=reason,
        )
    return PublishVerification(PublishVerificationStatus.MATCHED)


async def _load_metadata_with_fresh_engine(
    database_url: str,
    instrument_key: str,
) -> InstrumentMetadata | None:
    """后台工作线程独立创建并释放数据库引擎与会话，不复用请求作用域连接。"""
    engine = create_async_engine(database_url, pool_pre_ping=True)
    try:
        session_factory = async_sessionmaker(
            bind=engine,
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
        )
        async with session_factory() as session:
            return await load_instrument_metadata(session, instrument_key)
    finally:
        await engine.dispose()


def _execution_error() -> BacktestTaskError:
    return BacktestTaskError(
        code=BACKTEST_TASK_EXECUTION_FAILED,
        message=_EXECUTION_FAILED_MESSAGE,
    )


def _execution_error_from_exception(
    exc: Exception,
    request: Mapping[str, Any],
) -> BacktestTaskError:
    """把结构化输入拒绝转为稳定原因、可修正字段与标的区间；其余保持脱敏泛化。"""
    if not isinstance(exc, BacktestInputRejection):
        return _execution_error()
    details = exc.to_details()
    for key in _REQUEST_CONTEXT_KEYS:
        if key in details:
            continue
        value = request.get(key)
        if isinstance(value, str) and value.strip():
            details[key] = value
    return BacktestTaskError(
        code=BACKTEST_TASK_EXECUTION_FAILED,
        message=exc.public_message(),
        details=details,
    )


def _publish_failed_error() -> BacktestTaskError:
    return BacktestTaskError(
        code=BACKTEST_TASK_PUBLISH_FAILED,
        message=_PUBLISH_FAILED_MESSAGE,
        details={"reason": _PUBLISH_FAILED_REASON},
    )


def _publish_unconfirmed_error(reason: str | None) -> BacktestTaskError:
    details = None if reason is None else {"reason": reason}
    return BacktestTaskError(
        code=BACKTEST_TASK_PUBLISH_UNCONFIRMED,
        message=_PUBLISH_UNCONFIRMED_MESSAGE,
        details=details,
    )


class _TaskCancelledSignal(Exception):
    """协作式取消信号：工作单元在检查点发现已受理取消后抛出，不对外暴露。"""


class BacktestTaskBackgroundExecutor:
    """应用生命周期管理的单后台线程执行器；请求返回后继续执行已受理任务。"""

    def __init__(self, settings: Settings) -> None:
        if not isinstance(settings, Settings):
            raise ValueError("settings 必须是 Settings")
        self._database_url = settings.database_url
        self._market_root = settings.market_root
        self._result_root = settings.backtest_result_root
        self._condition = threading.Condition()
        self._pending: deque[TaskExecutionHandle] = deque()
        self._held_slots: dict[str, TaskExecutionSlot] = {}
        self._active_handle: TaskExecutionHandle | None = None
        self._thread: threading.Thread | None = None
        self._started = False
        self._accepting = False
        self._stopping = False

    @property
    def accepting_submissions(self) -> bool:
        """当前是否仍可受理新任务；停服开始后立即为假。"""
        with self._condition:
            return self._started and self._accepting

    @property
    def is_stopping(self) -> bool:
        """是否已进入或完成正常停服流程。"""
        with self._condition:
            return self._stopping

    def start(self) -> None:
        """启动专用工作线程；重复启动明确失败。"""
        with self._condition:
            if self._started:
                raise RuntimeError("回测任务后台执行器已启动")
            self._started = True
            self._accepting = True
            self._stopping = False
            thread = threading.Thread(
                target=self._run,
                name="backtest-task-executor",
                daemon=True,
            )
            self._thread = thread
        thread.start()

    def __call__(self, handle: TaskExecutionHandle) -> None:
        """提交一个已持久化受理的任务；未就绪时抛错由受理服务回落启动失败。"""
        if not isinstance(handle, TaskExecutionHandle):
            raise TypeError("handle 必须是 TaskExecutionHandle")
        with self._condition:
            if not self._started or not self._accepting:
                raise RuntimeError("回测任务后台执行器不可用")
            self._pending.append(handle)
            self._condition.notify_all()

    def stop(self) -> None:
        """停服：先停止接单，再收尾未发布任务，并等待已进入发布的任务完成。

        未开始的 ``accepted`` 任务直接按取消规则转为 ``cancelled``（``started_at``
        为空、无结果、释放名额）；``running`` 任务受理为 ``cancel_requested``，由
        工作单元在下一检查点安全停止为 ``cancelled``；已进入 ``publishing`` 的任务
        不取消，等待其按既有发布核对流程完成且不改写已有结果包。完成后释放执行器
        线程、持有名额与记录，工作线程在退出前关闭各自数据库引擎与行情库资源。
        """
        with self._condition:
            thread = self._thread
            if thread is None:
                return
            self._accepting = False
            self._stopping = True
            pending = list(self._pending)
            self._pending.clear()
            active = self._active_handle
            self._condition.notify_all()

        handled: set[str] = set()
        for handle in pending:
            handled.add(handle.record.task_id)
            self._cancel_unpublished_handle(handle)
        if active is not None:
            handled.add(active.record.task_id)
            self._cancel_unpublished_handle(active)
        try:
            root = self._resolve_result_root()
        except Exception:  # noqa: BLE001 - 结果根不可用时无可收尾任务
            root = None
        if root is not None:
            reconcile_owned_unpublished_tasks(root, exclude_task_ids=handled)

        if thread is not threading.current_thread():
            thread.join()
        with self._condition:
            self._thread = None
            self._started = False
            held_slots = list(self._held_slots.values())
            self._held_slots.clear()
        for slot in held_slots:
            slot.release()

    def _cancel_unpublished_handle(self, handle: TaskExecutionHandle) -> None:
        """按状态取消一个本执行器持有、尚未进入发布的任务；幂等且不抛出。"""
        task_id = handle.record.task_id
        service = BacktestTaskService(handle.store)
        try:
            current = service.get_task(task_id)
        except Exception as exc:  # noqa: BLE001 - 停服清理不得因状态不可读中断
            logger.warning(
                "停服取消任务时状态不可读 task_id=%s error_type=%s",
                task_id,
                type(exc).__name__,
            )
            return
        if current.is_terminal:
            handle.slot.release()
            return
        if current.status not in (TaskStatus.ACCEPTED, TaskStatus.RUNNING):
            return
        try:
            updated = service.cancel_task(task_id)
        except ConflictError:
            # 取消前已进入发布或终态：按实际状态等待发布完成 / 保持终态。
            return
        except Exception as exc:  # noqa: BLE001 - 存储异常时保持现状等待恢复
            logger.warning(
                "停服取消任务未生效 task_id=%s status=%s error_type=%s",
                task_id,
                current.status.value,
                type(exc).__name__,
            )
            return
        if updated.is_terminal:
            handle.slot.release()

    def _hold_slot(self, task_id: str, slot: TaskExecutionSlot) -> None:
        with self._condition:
            self._held_slots[task_id] = slot

    def _run(self) -> None:
        while True:
            with self._condition:
                while not self._pending and not self._stopping:
                    self._condition.wait()
                if not self._pending:
                    if self._stopping:
                        break
                    continue
                handle = self._pending.popleft()
                self._active_handle = handle
            token = set_request_id(handle.record.request_id)
            try:
                self._process(handle)
            except BaseException:  # noqa: BLE001 - 工作线程不得因单任务异常退出
                logger.exception(
                    "回测任务后台处理异常 task_id=%s request_id=%s",
                    handle.record.task_id,
                    handle.record.request_id,
                )
                handle.slot.release()
                # 工作单元异常退出释放名额后立即按恢复规则收尾遗留活动任务；
                # 其他进程抢到名额时由对方核对，不覆盖其记录。
                self._recover_abandoned_after_failure()
            finally:
                with self._condition:
                    if self._active_handle is handle:
                        self._active_handle = None
                reset_request_id(token)

    def _recover_abandoned_after_failure(self) -> None:
        """执行器异常退出后的恢复尝试；失败只记日志，不影响工作线程。"""
        if self._result_root is None:
            return
        try:
            recovered = recover_abandoned_task(self._result_root)
        except Exception as exc:  # noqa: BLE001 - 恢复失败保持原状态等待后续核对
            logger.warning(
                "回测任务异常退出后恢复失败 error_type=%s",
                type(exc).__name__,
            )
            return
        if recovered is not None:
            logger.warning(
                "回测任务异常退出后已收尾 task_id=%s status=%s",
                recovered.task_id,
                recovered.status.value,
            )

    def _resolve_result_root(self) -> Path:
        if self._result_root is None:
            raise ValueError("回测结果根目录未配置")
        root = Path(self._result_root).resolve(strict=True)
        if not root.is_dir():
            raise ValueError("回测结果根路径不是目录")
        return root

    def _mark_failed_safely(
        self,
        service: BacktestTaskService,
        task_id: str,
        error: BacktestTaskError,
        *,
        allow_publishing: bool,
        slot: TaskExecutionSlot | None = None,
    ) -> bool:
        """尝试把仍为 running / publishing 的任务记为失败；返回是否已处于终态。"""
        try:
            current = service.get_task(task_id)
        except Exception:  # noqa: BLE001 - 状态不可读时保留名额等待恢复
            return False
        if current.is_terminal:
            return True
        try:
            if current.status is TaskStatus.RUNNING:
                service.mark_failed(task_id, error, publishing=False, slot=slot)
                return True
            if current.status is TaskStatus.PUBLISHING and allow_publishing:
                service.mark_failed(task_id, error, publishing=True, slot=slot)
                return True
        except Exception:  # noqa: BLE001 - 状态落盘失败保留名额等待恢复
            logger.warning(
                "回测任务失败状态落盘失败 task_id=%s",
                task_id,
            )
            return False
        return False

    def _is_cancel_requested(
        self,
        service: BacktestTaskService,
        task_id: str,
    ) -> bool:
        try:
            return service.get_task(task_id).status in (
                TaskStatus.CANCEL_REQUESTED,
                TaskStatus.CANCELLED,
            )
        except Exception:  # noqa: BLE001 - 状态不可读时按未确认取消处理
            return False

    def _mark_cancelled_safely(
        self,
        service: BacktestTaskService,
        task_id: str,
        *,
        slot: TaskExecutionSlot | None = None,
    ) -> bool:
        """把已受理取消的任务收尾为 ``cancelled`` 并释放名额；返回是否可释放名额。"""
        try:
            current = service.get_task(task_id)
        except Exception:  # noqa: BLE001 - 状态不可读时保留名额等待恢复
            return False
        if current.is_terminal:
            return True
        if current.status is not TaskStatus.CANCEL_REQUESTED:
            return False
        try:
            service.mark_cancelled(task_id, slot=slot)
            return True
        except Exception:  # noqa: BLE001 - 状态落盘失败保留名额等待恢复
            logger.warning(
                "回测任务取消状态落盘失败 task_id=%s",
                task_id,
            )
            return False

    def _mark_unconfirmed_safely(
        self,
        service: BacktestTaskService,
        task_id: str,
        error: BacktestTaskError,
    ) -> bool:
        """标记发布待核对；若任务已意外处于终态则返回真以释放名额。"""
        try:
            current = service.get_task(task_id)
        except Exception:  # noqa: BLE001 - 状态不可读时保留名额等待恢复
            return False
        if current.is_terminal:
            return True
        try:
            service.mark_publish_unconfirmed(task_id, error)
        except Exception:  # noqa: BLE001 - 保留发布意图与名额等待恢复
            logger.warning(
                "回测任务待核对状态落盘失败 task_id=%s",
                task_id,
            )
            return False
        return False

    def _process(self, handle: TaskExecutionHandle) -> None:
        task_id = handle.record.task_id
        service = BacktestTaskService(handle.store)
        slot_can_release = True
        try:
            try:
                started = service.start_task(task_id)
            except TaskTransitionError:
                logger.warning(
                    "回测任务无法开始执行 task_id=%s request_id=%s",
                    task_id,
                    handle.record.request_id,
                )
                try:
                    current = service.get_task(task_id)
                    slot_can_release = current.is_terminal
                except Exception:  # noqa: BLE001
                    slot_can_release = False
                return

            def ensure_not_cancelled() -> None:
                if self._is_cancel_requested(service, task_id):
                    raise _TaskCancelledSignal

            validated: ValidatedBacktestConfiguration
            prepared: PreparedSingleBacktest
            intent: BacktestTaskPublishIntent
            root: Path
            try:
                root = self._resolve_result_root()
                ensure_not_cancelled()
                validated = validated_configuration_from_task_request(
                    handle.record.request
                )
                ensure_not_cancelled()
                metadata = asyncio.run(
                    _load_metadata_with_fresh_engine(
                        self._database_url,
                        validated.config.instrument_key,
                    )
                )
                ensure_not_cancelled()
                last_stage = started.stage or TaskStage.PREPARING
                progress = started.progress

                def advance_or_cancelled(
                    stage: TaskStage,
                    next_progress: BacktestTaskProgress,
                ) -> None:
                    try:
                        service.advance_task(
                            task_id,
                            stage=stage,
                            progress=next_progress,
                        )
                    except TaskTransitionError:
                        if self._is_cancel_requested(service, task_id):
                            raise _TaskCancelledSignal from None
                        raise

                def on_stage(name: str) -> None:
                    nonlocal last_stage
                    ensure_not_cancelled()
                    stage = _STAGE_BY_NAME.get(name)
                    if stage is None:
                        raise ValueError(f"未知执行阶段：{name!r}")
                    if stage is last_stage:
                        return
                    advance_or_cancelled(stage, progress)
                    last_stage = stage

                def on_progress(completed: int, total: int) -> None:
                    nonlocal progress
                    ensure_not_cancelled()
                    next_progress = BacktestTaskProgress(
                        completed_sessions=completed,
                        total_sessions=total,
                    )
                    if next_progress == progress:
                        return
                    advance_or_cancelled(last_stage, next_progress)
                    progress = next_progress

                def on_checkpoint(_name: str) -> None:
                    ensure_not_cancelled()

                run_id = uuid.uuid4().hex
                created_at = datetime.now(UTC)
                market_store = MarketStore(self._market_root)
                try:
                    prepared = prepare_single_backtest(
                        market_store,
                        validated,
                        metadata=metadata,
                        run_id=run_id,
                        created_at=created_at,
                        on_stage=on_stage,
                        on_progress=on_progress,
                        on_checkpoint=on_checkpoint,
                    )
                finally:
                    market_store.close()
                ensure_not_cancelled()
                session_count = prepared.result.context.session_count
                progress = BacktestTaskProgress(
                    completed_sessions=session_count,
                    total_sessions=session_count,
                )
                advance_or_cancelled(TaskStage.PACKAGING, progress)
                ensure_not_cancelled()
                intent = build_publish_intent(prepared)
                try:
                    service.begin_publishing(task_id, intent)
                except TaskTransitionError:
                    if self._is_cancel_requested(service, task_id):
                        raise _TaskCancelledSignal from None
                    raise
            except _TaskCancelledSignal:
                logger.info(
                    "回测任务已受理取消并停止执行 task_id=%s request_id=%s",
                    task_id,
                    handle.record.request_id,
                )
                slot_can_release = self._mark_cancelled_safely(
                    service,
                    task_id,
                    slot=handle.slot,
                )
                return
            except Exception as exc:  # noqa: BLE001 - 执行失败转脱敏任务错误
                if self._is_cancel_requested(service, task_id):
                    logger.warning(
                        "回测任务取消后执行异常，按已受理取消结束 "
                        "task_id=%s request_id=%s error_type=%s",
                        task_id,
                        handle.record.request_id,
                        type(exc).__name__,
                    )
                    slot_can_release = self._mark_cancelled_safely(
                        service,
                        task_id,
                        slot=handle.slot,
                    )
                    return
                logger.warning(
                    "回测任务执行失败 task_id=%s request_id=%s error_type=%s",
                    task_id,
                    handle.record.request_id,
                    type(exc).__name__,
                )
                slot_can_release = self._mark_failed_safely(
                    service,
                    task_id,
                    _execution_error_from_exception(exc, handle.record.request),
                    allow_publishing=True,
                    slot=handle.slot,
                )
                if not slot_can_release:
                    # 失败迁移与取消受理竞争时，取消先落盘会让 mark_failed 被拒绝；
                    # 此时按已受理取消收尾并释放名额，避免任务停在 cancel_requested。
                    slot_can_release = self._mark_cancelled_safely(
                        service,
                        task_id,
                        slot=handle.slot,
                    )
                return

            try:
                publish_prepared_single_backtest(prepared, root)
            except Exception as exc:  # noqa: BLE001 - 发布异常需核对可见事实
                logger.warning(
                    "回测结果发布调用失败 task_id=%s request_id=%s error_type=%s",
                    task_id,
                    handle.record.request_id,
                    type(exc).__name__,
                )

            try:
                verification = verify_published_package(root, intent)
            except Exception:  # noqa: BLE001 - 核对失败按结果不明处理
                verification = PublishVerification(
                    PublishVerificationStatus.UNCONFIRMED,
                    reason="无法核对结果根",
                )

            if verification.status is PublishVerificationStatus.MATCHED:
                try:
                    service.mark_succeeded(
                        task_id,
                        intent.run_id,
                        slot=handle.slot,
                    )
                    slot_can_release = True
                except TaskTransitionError:
                    logger.error(
                        "回测任务成功状态落盘失败 task_id=%s request_id=%s",
                        task_id,
                        handle.record.request_id,
                    )
                    slot_can_release = self._mark_unconfirmed_safely(
                        service,
                        task_id,
                        _publish_unconfirmed_error("成功状态写入失败"),
                    )
                return

            if verification.status is PublishVerificationStatus.NOT_FOUND:
                slot_can_release = self._mark_failed_safely(
                    service,
                    task_id,
                    _publish_failed_error(),
                    allow_publishing=True,
                    slot=handle.slot,
                )
                return

            slot_can_release = self._mark_unconfirmed_safely(
                service,
                task_id,
                _publish_unconfirmed_error(verification.reason),
            )
        finally:
            if slot_can_release:
                handle.slot.release()
            else:
                self._hold_slot(task_id, handle.slot)
