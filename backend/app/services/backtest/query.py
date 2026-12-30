"""已发布回测结果包的只读发现、列表、单次详情、逐日 / 持仓 / 执行 / 平仓交易明细
与离线对比查询（#82 / #83 / #84 / #85 / #86 / #87 / #88 / #89）。

本模块只读访问 ``Settings.backtest_result_root`` 指定的结果根目录，复用
:func:`load_result_view` 的结果包契约校验与旧版本兼容规则：

- 根目录未配置、不存在、不是目录或不可读取时返回 503，且不暴露本机绝对路径；
- 只扫描根目录的直接子目录，隐藏临时目录（点号开头）、符号链接与越出根目录的目录
  一律不可见；运行标识仅作为 manifest 的匹配键，绝不拼接进文件系统路径；
- 列表支持按策略标识、策略版本、标的与运行创建时间范围单独或组合筛选（组合取交集，
  时间区间左闭右开 ``[created_from, created_to)`` 按 UTC 时刻比较），筛选发生在异常
  隔离之后、排序分页之前；列表按创建时间降序、同时间按运行标识升序返回有效结果摘要，
  沿用统一 ``Page`` 分页；损坏、schema 版本不支持与运行标识冲突的结果被隔离并在服务
  日志按请求标识记录原因，不计入总数、不泄露路径；
- 按运行标识精确匹配 ``manifest.json`` 的 ``run_id``，找不到返回 404；同一标识命中
  多个可见结果包时返回 409 并拒绝任意选取；
- 已定位但包内文件符号链接、越界、缺失、损坏、版本不一致返回可区分的 409 原因；
  不支持的 schema 版本返回独立的 409 错误码；
- 详情只返回运行身份、策略与生效参数、请求与实际区间、交易规格及来源、假设、
  数据快照、归属摘要、指标值与单位 / 无定义原因 / 短样本标记；旧 v1 / v2 结果包
  未记录的字段保持未知并在原因字段或 ``unrecorded_fields`` 中说明；
- 逐日明细按会话时间升序分页返回 ``daily.jsonl`` 原记录字段，保留两条曲线各自的
  峰值 / 回撤金额 / 回撤幅度与无定义原因，十进制原样返回、不重算收益或调整精度；
- 持仓明细按会话时间升序、同一会话内保留 ``positions.jsonl`` 原始批次顺序分页返回
  原记录字段，逐个在场批次保留不合并，空仓日不生成记录；十进制原样返回、不重算；
- 执行事件明细按 ``seq`` 严格升序分页返回 ``executions.jsonl`` 原记录字段，保留同
  会话内执行次序与整批拒绝、跳过、过期、结束、调止损等非成交事件，缺省成交字段
  保持 ``null``；十进制原样返回、不重算；
- 平仓交易明细按原始平仓顺序分页返回 ``trades.jsonl`` 原记录字段，同一批次多次部分
  平仓逐笔返回、不合并，保留分摊开仓费、平仓费、净盈亏、结果分类与持仓跨度；
  十进制原样返回、不重算；
- 离线对比按基准 A、候选 B 的次序定位并校验两个已发布结果包，复用
  :func:`compare_result_views` 返回两侧身份、输入条件差异、策略变化、可比性及
  逐项原因、六项指标原值 / 差值与单位、短样本标记与首次执行差异，不返回本机路径；
- 不访问行情库或数据库，不重建策略，不重算指标，也不写入任何结果文件。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from app.core.exceptions import ConflictError, NotFoundError, ServiceUnavailableError
from app.core.logging import get_request_id
from app.domain.enums import Direction
from app.schemas.backtest import (
    BacktestActualSessionsRead,
    BacktestAssumptionsRead,
    BacktestAttributionRead,
    BacktestComparisonExecutionEventRead,
    BacktestComparisonExecutionFieldDifferenceRead,
    BacktestComparisonExecutionsRead,
    BacktestComparisonFieldRead,
    BacktestComparisonFirstExecutionDifferenceRead,
    BacktestComparisonIdentityRead,
    BacktestComparisonMetricRead,
    BacktestComparisonMetricSideRead,
    BacktestComparisonMetricsRead,
    BacktestComparisonParameterChangeRead,
    BacktestComparisonRead,
    BacktestComparisonShortSampleRead,
    BacktestComparisonStrategyRead,
    BacktestDailyRecordRead,
    BacktestEngineRead,
    BacktestExecutionRecordRead,
    BacktestInstrumentSpecRead,
    BacktestInstrumentSpecSourcesRead,
    BacktestMarketDataRead,
    BacktestMetricsRead,
    BacktestPositionRecordRead,
    BacktestPriceAdjustmentRead,
    BacktestRequestedDateRangeRead,
    BacktestResultDetailRead,
    BacktestResultListItemRead,
    BacktestResultSummaryRead,
    BacktestRiskConstantsRead,
    BacktestRoundingRead,
    BacktestShortSampleRead,
    BacktestStrategyIdentityRead,
    BacktestStrategyRead,
    BacktestTradabilityRead,
    BacktestTradeRecordRead,
)
from app.schemas.common import Page
from app.services.backtest.compare import (
    BacktestComparison,
    ComparisonIdentity,
    ExecutionEventRecord,
    FieldComparison,
    FirstExecutionDifference,
    MetricSide,
    ShortSampleInfo,
    compare_result_views,
)
from app.services.backtest.metrics import (
    DRAWDOWN_DETAILS_KEY,
    METRIC_UNITS,
    MONTHLY_RETURN_UNITS,
    MONTHLY_RETURN_UNITS_KEY,
    MONTHLY_RETURNS_KEY,
    SHORT_SAMPLE_KEY,
)
from app.services.backtest.package import (
    ARTIFACT_FILENAMES,
    DAILY_FILENAME,
    EXECUTION_FILENAME,
    MANIFEST_FILENAME,
    POSITION_FILENAME,
    TRADE_FILENAME,
)
from app.services.backtest.view import (
    SUPPORTED_RESULT_SCHEMA_VERSIONS,
    ResultView,
    UnsupportedResultSchemaVersionError,
    load_result_view,
)

__all__ = [
    "BACKTEST_RESULT_CORRUPT",
    "BACKTEST_RESULT_DUPLICATE",
    "BACKTEST_RESULT_NOT_FOUND",
    "BACKTEST_RESULT_ROOT_NOT_CONFIGURED",
    "BACKTEST_RESULT_ROOT_UNAVAILABLE",
    "BACKTEST_RESULT_SCHEMA_UNSUPPORTED",
    "BacktestResultQueryService",
    "validate_result_for_publication",
]

BACKTEST_RESULT_ROOT_NOT_CONFIGURED = "BACKTEST_RESULT_ROOT_NOT_CONFIGURED"
BACKTEST_RESULT_ROOT_UNAVAILABLE = "BACKTEST_RESULT_ROOT_UNAVAILABLE"
BACKTEST_RESULT_NOT_FOUND = "BACKTEST_RESULT_NOT_FOUND"
BACKTEST_RESULT_DUPLICATE = "BACKTEST_RESULT_DUPLICATE"
BACKTEST_RESULT_CORRUPT = "BACKTEST_RESULT_CORRUPT"
BACKTEST_RESULT_SCHEMA_UNSUPPORTED = "BACKTEST_RESULT_SCHEMA_UNSUPPORTED"

_SLUG_PATTERN = re.compile(r"[^A-Za-z0-9._-]+")

#: 计入成交笔数的执行事件类型（与 CLI 摘要口径一致）。
_FILL_KINDS = frozenset({"open", "close", "stop_loss"})

#: 结果包记录的完整执行事件类型集合（成交与非成交事件）。
_EXECUTION_KINDS = frozenset(
    {
        "open",
        "close",
        "stop_loss",
        "stop_update",
        "skipped",
        "expired",
        "ended",
        "rejected",
    }
)

#: 平仓交易记录的净盈亏结果分类（trades.jsonl 的 ``outcome`` 字段）。
_TRADE_OUTCOMES = frozenset({"WIN", "LOSS", "BREAKEVEN"})

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class _LocatedCandidate:
    """发现阶段命中的一个可见结果目录。"""

    directory: Path
    manifest: Mapping[str, Any] | None


def _reject_json_constant(token: str) -> Any:
    raise ValueError(f"不允许的 JSON 常量：{token}")


def _redact_paths(text: str, *paths: Path) -> str:
    """从错误原因中移除结果根目录 / 结果目录的绝对路径。"""
    redacted = text
    for value in sorted(
        {str(path) for path in paths if path is not None},
        key=len,
        reverse=True,
    ):
        if value:
            redacted = redacted.replace(value, "<result-path>")
    return redacted


def _corrupt_error(
    reason: str,
    *,
    root: Path,
    directory: Path | None = None,
    extra_directories: tuple[Path, ...] = (),
) -> ConflictError:
    directories: list[Path] = []
    if directory is not None:
        directories.append(directory)
    directories.extend(extra_directories)
    paths = (root, *directories)
    safe_reason = _redact_paths(reason.strip() or "未知原因", *paths)
    return ConflictError(
        f"已定位到结果包，但结果包损坏或无法读取：{safe_reason}",
        code=BACKTEST_RESULT_CORRUPT,
        details={"reason": safe_reason},
    )


def _unsupported_error(schema_version: int | None) -> ConflictError:
    supported = ", ".join(str(item) for item in SUPPORTED_RESULT_SCHEMA_VERSIONS)
    message = (
        "结果包 schema 版本不受支持"
        if schema_version is None
        else f"结果包 schema 版本 {schema_version} 不受支持"
    )
    details: dict[str, Any] = {
        "supported_schema_versions": list(SUPPORTED_RESULT_SCHEMA_VERSIONS),
    }
    if schema_version is not None:
        details["schema_version"] = schema_version
    return ConflictError(
        f"{message}（当前仅支持 {supported}）",
        code=BACKTEST_RESULT_SCHEMA_UNSUPPORTED,
        details=details,
    )


def _log_skipped_result(root: Path, directory: Path, reason: str) -> None:
    """记录被列表隔离的结果目录；日志带请求标识，原因中的路径已脱敏。"""
    safe_reason = _redact_paths(reason.strip() or "未知原因", root, directory)
    logger.warning(
        "跳过不可用的回测结果目录 %s：%s",
        directory.name,
        safe_reason,
        extra={"request_id": get_request_id()},
    )


def _log_duplicate_run_id(run_id: str, directories: list[Path]) -> None:
    """记录运行标识冲突；不选取其中任意一份，也不在日志写绝对路径。"""
    names = ", ".join(sorted(directory.name for directory in directories))
    logger.warning(
        "跳过运行标识冲突的回测结果 run_id=%s：%d 个可见结果目录（%s）",
        run_id,
        len(directories),
        names,
        extra={"request_id": get_request_id()},
    )


def _directory_name_matches_run_id(name: str, run_id: str) -> bool:
    """仅用于 manifest 损坏时的目录名兜底定位，规则与 ``publish`` 的命名一致。

    正常发现始终以 manifest 中的 ``run_id`` 为准；manifest 无法解析时，只有目录名
    精确匹配发布命名中的 slug 与短哈希（含可选碰撞序号）才视为“已定位但损坏”，
    避免把一个未知的损坏目录误报给其他运行标识。
    """
    slug = _SLUG_PATTERN.sub("-", run_id).strip("-._")[:40] or "run"
    digest = hashlib.sha256(run_id.encode("utf-8")).hexdigest()[:8]
    pattern = (
        rf"^\d{{8}}T\d{{6}}Z-{re.escape(slug)}-{re.escape(digest)}"
        r"(?:-\d+)?$"
    )
    return re.match(pattern, name) is not None


def _peek_manifest(directory: Path) -> Mapping[str, Any] | None:
    """安全读取 manifest 供发现使用；任何读取 / 解析失败都返回 ``None``。"""
    path = directory / MANIFEST_FILENAME
    try:
        if path.is_symlink() or not path.is_file():
            return None
        resolved = path.resolve(strict=True)
        resolved.relative_to(directory)
        text = resolved.read_text(encoding="utf-8")
        payload = json.loads(text, parse_constant=_reject_json_constant)
    except (OSError, RuntimeError, UnicodeDecodeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    return payload


def _validate_safe_package_directory(directory: Path, root: Path) -> None:
    """确认结果目录及其六个产物都是根目录内的普通文件，拒绝链接与越界。"""
    try:
        if directory.is_symlink():
            raise ValueError("结果目录不允许符号链接")
        resolved_directory = directory.resolve(strict=True)
    except FileNotFoundError as exc:
        raise ValueError("结果目录不存在") from exc
    except OSError as exc:
        raise ValueError("结果目录无法访问") from exc
    try:
        resolved_directory.relative_to(root)
    except ValueError as exc:
        raise ValueError("结果目录越出结果根目录") from exc
    if resolved_directory != directory:
        # 发现阶段已解析并校验过；这里再确认目录没有被替换为链接。
        raise ValueError("结果目录不允许符号链接")

    for filename in ARTIFACT_FILENAMES:
        path = directory / filename
        try:
            if path.is_symlink():
                raise ValueError(f"结果文件 {filename} 不允许符号链接")
            if not path.exists():
                # 缺失文件由 load_result_view 统一报告，保证错误原因一致。
                continue
            if not path.is_file():
                raise ValueError(f"结果文件 {filename} 不是普通文件")
            resolved_file = path.resolve(strict=True)
        except OSError as exc:
            raise ValueError(f"结果文件 {filename} 无法访问") from exc
        try:
            resolved_file.relative_to(resolved_directory)
        except ValueError as exc:
            raise ValueError(f"结果文件 {filename} 越出结果目录") from exc


def _require_str(payload: Mapping[str, Any], key: str, *, name: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} 缺少非空字符串字段 {key!r}")
    return value


def _require_direction(
    payload: Mapping[str, Any],
    key: str,
    *,
    name: str,
) -> Direction:
    value = _require_str(payload, key, name=name)
    if value not in (Direction.LONG.value, Direction.SHORT.value):
        raise ValueError(f"{name}.{key} 必须是 LONG 或 SHORT：{value!r}")
    return Direction(value)


def _optional_str(
    payload: Mapping[str, Any],
    key: str,
    *,
    name: str,
) -> str | None:
    if key not in payload or payload[key] is None:
        return None
    value = payload[key]
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name}.{key} 必须是非空字符串或 null")
    return value


def _optional_text(
    payload: Mapping[str, Any],
    key: str,
    *,
    name: str,
) -> str | None:
    if key not in payload or payload[key] is None:
        return None
    value = payload[key]
    if not isinstance(value, str):
        raise ValueError(f"{name}.{key} 必须是字符串或 null")
    return value


def _require_int(
    payload: Mapping[str, Any],
    key: str,
    *,
    name: str,
    minimum: int | None = None,
) -> int:
    value = payload.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} 缺少整数字段 {key!r}")
    if minimum is not None and value < minimum:
        raise ValueError(f"{name}.{key} 不能小于 {minimum}：{value}")
    return value


def _optional_int(
    payload: Mapping[str, Any],
    key: str,
    *,
    name: str,
    minimum: int | None = None,
) -> int | None:
    if key not in payload or payload[key] is None:
        return None
    value = payload[key]
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name}.{key} 必须是整数或 null：{value!r}")
    if minimum is not None and value < minimum:
        raise ValueError(f"{name}.{key} 不能小于 {minimum}：{value}")
    return value


def _require_mapping(
    payload: Mapping[str, Any],
    key: str,
    *,
    name: str,
) -> Mapping[str, Any]:
    value = payload.get(key)
    if not isinstance(value, Mapping):
        raise ValueError(f"{name} 缺少对象字段 {key!r}")
    return value


def _optional_mapping(
    payload: Mapping[str, Any],
    key: str,
    *,
    name: str,
) -> Mapping[str, Any] | None:
    if key not in payload or payload[key] is None:
        return None
    value = payload[key]
    if not isinstance(value, Mapping):
        raise ValueError(f"{name}.{key} 必须是对象或 null")
    return value


def _decimal_text(value: str, *, name: str) -> str:
    try:
        parsed = Decimal(value)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{name} 不是合法十进制字符串：{value!r}") from exc
    if not parsed.is_finite():
        raise ValueError(f"{name} 必须是有限十进制字符串：{value!r}")
    return value


def _require_decimal(
    payload: Mapping[str, Any],
    key: str,
    *,
    name: str,
) -> str:
    return _decimal_text(
        _require_str(payload, key, name=name),
        name=f"{name}.{key}",
    )


def _optional_decimal(
    payload: Mapping[str, Any],
    key: str,
    *,
    name: str,
) -> str | None:
    value = _optional_str(payload, key, name=name)
    if value is None:
        return None
    return _decimal_text(value, name=f"{name}.{key}")


def _date_text(payload: Mapping[str, Any], key: str, *, name: str) -> str:
    value = _require_str(payload, key, name=name)
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(
            f"{name}.{key} 必须是 YYYY-MM-DD 日期：{value!r}"
        ) from exc
    return parsed.isoformat()


def _parse_utc_datetime(value: str, *, name: str) -> datetime:
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"{name} 不是合法 ISO 时间：{value!r}") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{name} 必须带时区：{value!r}")
    return parsed.astimezone(UTC)


def _optional_str_list(
    payload: Mapping[str, Any],
    key: str,
    *,
    name: str,
) -> list[str] | None:
    if key not in payload or payload[key] is None:
        return None
    value = payload[key]
    if not isinstance(value, list):
        raise ValueError(f"{name}.{key} 必须是列表或 null")
    result: list[str] = []
    for index, item in enumerate(value):
        if not isinstance(item, str) or not item.strip():
            raise ValueError(
                f"{name}.{key}[{index}] 必须是非空字符串"
            )
        result.append(item)
    return result


def _optional_str_mapping(
    payload: Mapping[str, Any],
    key: str,
    *,
    name: str,
) -> dict[str, str] | None:
    if key not in payload or payload[key] is None:
        return None
    value = payload[key]
    if not isinstance(value, Mapping):
        raise ValueError(f"{name}.{key} 必须是对象或 null")
    result: dict[str, str] = {}
    for map_key, map_value in value.items():
        if not isinstance(map_key, str) or not map_key.strip():
            raise ValueError(f"{name}.{key} 的键必须是非空字符串")
        if not isinstance(map_value, str) or not map_value.strip():
            raise ValueError(
                f"{name}.{key}.{map_key} 必须是非空字符串"
            )
        result[map_key] = map_value
    return result


def _build_strategy(
    manifest: Mapping[str, Any],
    *,
    schema_version: int,
) -> BacktestStrategyRead:
    strategy = _require_mapping(manifest, "strategy", name="manifest")
    strategy_id = _require_str(strategy, "id", name="manifest.strategy")
    strategy_version = _require_str(
        strategy, "version", name="manifest.strategy"
    )
    if schema_version >= 3:
        raw_parameters = strategy.get("parameters")
        if not isinstance(raw_parameters, Mapping):
            raise ValueError("manifest.strategy.parameters 必须是对象")
        parameters = dict(sorted(raw_parameters.items()))
        return BacktestStrategyRead(
            id=strategy_id,
            version=strategy_version,
            parameters=parameters,
            parameters_unavailable_reason=None,
        )
    return BacktestStrategyRead(
        id=strategy_id,
        version=strategy_version,
        parameters=None,
        parameters_unavailable_reason=(
            f"schema v{schema_version} 结果包当时未记录生效策略参数"
        ),
    )


def _build_instrument_spec(
    manifest: Mapping[str, Any],
) -> BacktestInstrumentSpecRead | None:
    raw = _optional_mapping(manifest, "instrument_spec", name="manifest")
    if raw is None:
        return None
    name = "manifest.instrument_spec"
    sources_raw = _optional_mapping(raw, "sources", name=name)
    sources: BacktestInstrumentSpecSourcesRead | None = None
    if sources_raw is not None:
        sources_name = f"{name}.sources"
        sources = BacktestInstrumentSpecSourcesRead(
            price_tick=_optional_str(
                sources_raw, "price_tick", name=sources_name
            ),
            min_trade_unit=_optional_str(
                sources_raw, "min_trade_unit", name=sources_name
            ),
            slippage=_optional_str(
                sources_raw, "slippage", name=sources_name
            ),
            fee_per_unit=_optional_str(
                sources_raw, "fee_per_unit", name=sources_name
            ),
        )
    return BacktestInstrumentSpecRead(
        instrument_key=_optional_str(raw, "instrument_key", name=name),
        price_tick=_optional_decimal(raw, "price_tick", name=name),
        min_trade_unit=_optional_int(
            raw, "min_trade_unit", name=name, minimum=1
        ),
        slippage=_optional_decimal(raw, "slippage", name=name),
        fee_per_unit=_optional_decimal(raw, "fee_per_unit", name=name),
        sources=sources,
    )


def _build_assumptions(manifest: Mapping[str, Any]) -> BacktestAssumptionsRead:
    tradability_raw = _optional_mapping(
        manifest, "tradability", name="manifest"
    )
    tradability: BacktestTradabilityRead | None = None
    if tradability_raw is not None:
        name = "manifest.tradability"
        tradability = BacktestTradabilityRead(
            name=_optional_str(tradability_raw, "name", name=name),
            version=_optional_str(tradability_raw, "version", name=name),
            note=_optional_text(tradability_raw, "note", name=name),
        )

    price_adjustment_raw = _optional_mapping(
        manifest, "price_adjustment", name="manifest"
    )
    price_adjustment: BacktestPriceAdjustmentRead | None = None
    if price_adjustment_raw is not None:
        name = "manifest.price_adjustment"
        price_adjustment = BacktestPriceAdjustmentRead(
            mode=_optional_str(price_adjustment_raw, "mode", name=name),
            description=_optional_text(
                price_adjustment_raw, "description", name=name
            ),
        )

    unexecuted_raw = _optional_mapping(
        manifest, "unexecuted_validations", name="manifest"
    )
    unexecuted: dict[str, Any] | None = None
    if unexecuted_raw is not None:
        unexecuted = {}
        for key, value in unexecuted_raw.items():
            if not isinstance(key, str) or not key.strip():
                raise ValueError(
                    "manifest.unexecuted_validations 的键必须是非空字符串"
                )
            if not isinstance(value, Mapping):
                raise ValueError(
                    f"manifest.unexecuted_validations.{key} 必须是对象"
                )
            unexecuted[key] = dict(value)

    return BacktestAssumptionsRead(
        tradability=tradability,
        price_adjustment=price_adjustment,
        unexecuted_validations=unexecuted,
    )


def _build_risk_constants(
    manifest: Mapping[str, Any],
) -> BacktestRiskConstantsRead | None:
    raw = _optional_mapping(manifest, "risk_constants", name="manifest")
    if raw is None:
        return None
    name = "manifest.risk_constants"
    return BacktestRiskConstantsRead(
        per_trade_risk_ratio=_optional_decimal(
            raw, "per_trade_risk_ratio", name=name
        ),
        monthly_risk_limit_ratio=_optional_decimal(
            raw, "monthly_risk_limit_ratio", name=name
        ),
    )


def _build_market_data(
    manifest: Mapping[str, Any],
) -> BacktestMarketDataRead | None:
    raw = _optional_mapping(manifest, "market_data", name="manifest")
    if raw is None:
        return None
    name = "manifest.market_data"
    return BacktestMarketDataRead(
        schema_version=_optional_int(
            raw, "schema_version", name=name, minimum=1
        ),
        snapshot_id=_optional_str(raw, "snapshot_id", name=name),
        snapshot_id_algorithm=_optional_str(
            raw, "snapshot_id_algorithm", name=name
        ),
        snapshot_id_basis=_optional_str(raw, "snapshot_id_basis", name=name),
    )


def _build_attribution(
    manifest: Mapping[str, Any],
    *,
    schema_version: int,
) -> BacktestAttributionRead:
    if "validation" not in manifest or manifest["validation"] is None:
        reason = (
            f"schema v{schema_version} 结果包当时未记录归属校验摘要"
            if schema_version < 2
            else "manifest 未记录归属校验摘要"
        )
        return BacktestAttributionRead(
            recorded=False,
            unavailable_reason=reason,
        )
    raw = manifest["validation"]
    if not isinstance(raw, Mapping):
        raise ValueError("manifest.validation 必须是对象")
    name = "manifest.validation"
    rule_version = _require_str(raw, "rule_version", name=name)
    checked_rows = _require_int(raw, "checked_rows", name=name, minimum=0)
    batches_raw = raw.get("batches")
    if not isinstance(batches_raw, list):
        raise ValueError(f"{name}.batches 必须是列表")
    batches: list[dict[str, Any]] = []
    for index, batch in enumerate(batches_raw):
        label = f"{name}.batches[{index}]"
        if not isinstance(batch, Mapping):
            raise ValueError(f"{label} 必须是对象")
        for key in ("batch_id", "source", "evidence_type"):
            _require_str(batch, key, name=label)
        batches.append(dict(batch))
    sources = _optional_str_list(raw, "sources", name=name)
    evidence_types = _optional_str_list(raw, "evidence_types", name=name)
    return BacktestAttributionRead(
        recorded=True,
        rule_version=rule_version,
        checked_rows=checked_rows,
        sources=sources,
        evidence_types=evidence_types,
        batch_count=len(batches),
        batches=batches,
        unavailable_reason=None,
    )


def _build_rounding(
    metrics: Mapping[str, Any],
) -> BacktestRoundingRead | None:
    raw = _optional_mapping(metrics, "rounding", name="metrics.json")
    if raw is None:
        return None
    name = "metrics.json.rounding"
    return BacktestRoundingRead(
        mode=_require_str(raw, "mode", name=name),
        decimal_places=_require_int(
            raw, "decimal_places", name=name, minimum=0
        ),
        note=_optional_text(raw, "note", name=name),
    )


def _build_short_sample(
    metrics: Mapping[str, Any],
) -> BacktestShortSampleRead | None:
    if SHORT_SAMPLE_KEY not in metrics or metrics[SHORT_SAMPLE_KEY] is None:
        return None
    raw = metrics[SHORT_SAMPLE_KEY]
    if not isinstance(raw, Mapping):
        raise ValueError(f"metrics.json.{SHORT_SAMPLE_KEY} 必须是对象")
    name = f"metrics.json.{SHORT_SAMPLE_KEY}"
    is_short_sample = raw.get("is_short_sample")
    if not isinstance(is_short_sample, bool):
        raise ValueError(f"{name}.is_short_sample 必须是布尔值")
    return BacktestShortSampleRead(
        is_short_sample=is_short_sample,
        elapsed_days=_require_str(raw, "elapsed_days", name=name),
        threshold_days=_require_int(
            raw, "threshold_days", name=name, minimum=1
        ),
        reason=_require_str(raw, "reason", name=name),
    )


def _validate_metric_values(
    values: Mapping[str, Any], units: Mapping[str, str], *, name: str
) -> None:
    """按写入端的指标定义核对已记录的原值，不信任包内可修改的单位表。"""
    for key, value in values.items():
        unit = units.get(key)
        if value is None or unit is None:
            # 无定义原因已由 load_result_view 核对。保留未识别的扩展指标。
            continue
        if unit in {"count", "sessions_count", "sigma"}:
            _require_int(values, key, name=name, minimum=0)
        elif unit == "session":
            _parse_utc_datetime(_require_str(values, key, name=name), name=f"{name}.{key}")
        else:
            _require_decimal(values, key, name=name)


def _build_metrics(
    view: ResultView,
    *,
    manifest_formula_version: str,
) -> BacktestMetricsRead:
    metrics = view.metrics
    name = "metrics.json"
    formula_version = _require_str(metrics, "formula_version", name=name)
    if formula_version != manifest_formula_version:
        raise ValueError(
            "口径/公式版本不一致："
            f"manifest 为 {manifest_formula_version!r}，"
            f"metrics.json 为 {formula_version!r}"
        )
    values = _require_mapping(metrics, "metrics", name=name)
    unavailable = _optional_str_mapping(metrics, "unavailable", name=name)
    if unavailable is None:
        # load_result_view 已要求 unavailable 必为对象；这里防御性确认。
        raise ValueError("metrics.json 缺少对象字段 'unavailable'")
    inapplicable = metrics.get("inapplicable")
    if not isinstance(inapplicable, list):
        raise ValueError("metrics.json 缺少列表字段 'inapplicable'")
    metric_units = _optional_str_mapping(metrics, "metric_units", name=name)
    if view.manifest["schema_version"] >= 3:
        if metric_units:
            missing = metric_units.keys() - values.keys() - unavailable.keys()
            if missing:
                raise ValueError(f"metrics.json 缺少已声明的指标 {sorted(missing)}")
        _validate_metric_values(values, METRIC_UNITS, name="metrics.json.metrics")
        for index, month in enumerate(metrics.get(MONTHLY_RETURNS_KEY) or []):
            _validate_metric_values(
                month, MONTHLY_RETURN_UNITS, name=f"metrics.json.monthly_returns[{index}]"
            )

    return BacktestMetricsRead(
        formula_version=formula_version,
        values=dict(values),
        drawdown_details=metrics.get(DRAWDOWN_DETAILS_KEY),
        monthly_returns=metrics.get(MONTHLY_RETURNS_KEY),
        monthly_return_units=_optional_str_mapping(
            metrics, MONTHLY_RETURN_UNITS_KEY, name=name
        ),
        unavailable=dict(unavailable),
        inapplicable=list(inapplicable),
        units=_optional_str_mapping(metrics, "units", name=name),
        metric_units=metric_units,
        notes=_optional_str_mapping(metrics, "notes", name=name),
        rounding=_build_rounding(metrics),
        short_sample=_build_short_sample(metrics),
        note=_optional_text(metrics, "note", name=name),
    )


def _collect_unrecorded_fields(
    result: BacktestResultDetailRead,
) -> list[str]:
    fields: list[str] = []
    if result.strategy.parameters is None:
        fields.append("strategy.parameters")
    if result.requested_date_range.timezone is None:
        fields.append("requested_date_range.timezone")
    if result.lookback_bars is None:
        fields.append("lookback_bars")
    if result.risk_free_rate_annual is None:
        fields.append("risk_free_rate_annual")
    if result.instrument_spec is None:
        fields.append("instrument_spec")
    elif result.instrument_spec.sources is None:
        fields.append("instrument_spec.sources")
    if result.assumptions.tradability is None:
        fields.append("tradability")
    if result.risk_constants is None:
        fields.append("risk_constants")
    if result.market_data is None:
        fields.append("market_data")
    if result.currency is None:
        fields.append("currency")
    if result.assumptions.price_adjustment is None:
        fields.append("price_adjustment")
    if not result.attribution.recorded:
        fields.append("validation")
    if result.assumptions.unexecuted_validations is None:
        fields.append("unexecuted_validations")
    for key, built in (
        ("units", result.metrics.units),
        ("metric_units", result.metrics.metric_units),
        ("notes", result.metrics.notes),
        ("rounding", result.metrics.rounding),
        (MONTHLY_RETURNS_KEY, result.metrics.monthly_returns),
        (MONTHLY_RETURN_UNITS_KEY, result.metrics.monthly_return_units),
        (SHORT_SAMPLE_KEY, result.metrics.short_sample),
    ):
        if built is None:
            fields.append(f"metrics.{key}")
    return fields


def _build_detail(
    view: ResultView,
    *,
    expected_run_id: str,
) -> BacktestResultDetailRead:
    manifest = view.manifest

    schema_version = _require_int(
        manifest, "schema_version", name="manifest"
    )
    if schema_version not in SUPPORTED_RESULT_SCHEMA_VERSIONS:
        raise UnsupportedResultSchemaVersionError(
            f"不支持的结果 schema 版本：{schema_version}",
            schema_version=schema_version,
        )
    run_id = _require_str(manifest, "run_id", name="manifest")
    if run_id != expected_run_id:
        raise ValueError("manifest.run_id 与查询标识不一致")
    formula_version = _require_str(manifest, "formula_version", name="manifest")
    created_at = _parse_utc_datetime(
        _require_str(manifest, "created_at", name="manifest"),
        name="manifest.created_at",
    )

    engine_raw = _require_mapping(manifest, "engine", name="manifest")
    engine = BacktestEngineRead(
        id=_require_str(engine_raw, "id", name="manifest.engine"),
        version=_require_str(engine_raw, "version", name="manifest.engine"),
    )
    strategy = _build_strategy(manifest, schema_version=schema_version)
    instrument_key = _require_str(manifest, "instrument_key", name="manifest")

    requested_raw = _require_mapping(
        manifest, "requested_date_range", name="manifest"
    )
    requested = BacktestRequestedDateRangeRead(
        start_date=_date_text(
            requested_raw, "start_date", name="manifest.requested_date_range"
        ),
        end_date=_date_text(
            requested_raw, "end_date", name="manifest.requested_date_range"
        ),
        timezone=_optional_str(
            requested_raw, "timezone", name="manifest.requested_date_range"
        ),
    )

    actual_raw = _require_mapping(
        manifest, "actual_sessions", name="manifest"
    )
    actual_sessions = BacktestActualSessionsRead(
        first_session=_parse_utc_datetime(
            _require_str(
                actual_raw, "first_session", name="manifest.actual_sessions"
            ),
            name="manifest.actual_sessions.first_session",
        ),
        last_session=_parse_utc_datetime(
            _require_str(
                actual_raw, "last_session", name="manifest.actual_sessions"
            ),
            name="manifest.actual_sessions.last_session",
        ),
        session_count=_require_int(
            actual_raw, "session_count", name="manifest.actual_sessions"
        ),
    )
    initial_capital = _require_decimal(
        manifest, "initial_capital", name="manifest"
    )
    instrument_spec = _build_instrument_spec(manifest)
    assumptions = _build_assumptions(manifest)
    risk_constants = _build_risk_constants(manifest)
    market_data = _build_market_data(manifest)
    attribution = _build_attribution(
        manifest, schema_version=schema_version
    )
    metrics = _build_metrics(
        view, manifest_formula_version=formula_version
    )

    result = BacktestResultDetailRead(
        run_id=run_id,
        created_at=created_at,
        schema_version=schema_version,
        formula_version=formula_version,
        engine=engine,
        strategy=strategy,
        instrument_key=instrument_key,
        requested_date_range=requested,
        actual_sessions=actual_sessions,
        initial_capital=initial_capital,
        lookback_bars=_optional_int(
            manifest, "lookback_bars", name="manifest", minimum=1
        ),
        risk_free_rate_annual=_optional_decimal(
            manifest, "risk_free_rate_annual", name="manifest"
        ),
        currency=_optional_str(manifest, "currency", name="manifest"),
        currency_unavailable_reason=_optional_str(
            manifest, "currency_unavailable_reason", name="manifest"
        ),
        instrument_spec=instrument_spec,
        assumptions=assumptions,
        risk_constants=risk_constants,
        market_data=market_data,
        attribution=attribution,
        unrecorded_fields=[],
        metrics=metrics,
    )
    result.unrecorded_fields = _collect_unrecorded_fields(result)
    return result


def _build_list_item(
    view: ResultView,
    *,
    detail: BacktestResultDetailRead,
) -> BacktestResultListItemRead:
    """从已校验结果视图与详情投影出列表项；摘要只读落盘记录，不重算。"""
    if not view.daily:
        raise ValueError("结果文件 daily.jsonl 为空，无法给出期末净值摘要")
    final_nav = _require_decimal(
        view.daily[-1],
        "nav",
        name=f"{DAILY_FILENAME} 最后一行",
    )
    fill_count = sum(
        1 for event in view.executions if event.get("kind") in _FILL_KINDS
    )
    return BacktestResultListItemRead(
        run_id=detail.run_id,
        created_at=detail.created_at,
        schema_version=detail.schema_version,
        formula_version=detail.formula_version,
        strategy=BacktestStrategyIdentityRead(
            id=detail.strategy.id,
            version=detail.strategy.version,
        ),
        instrument_key=detail.instrument_key,
        requested_date_range=detail.requested_date_range,
        actual_sessions=detail.actual_sessions,
        summary=BacktestResultSummaryRead(
            initial_capital=detail.initial_capital,
            final_nav=final_nav,
            closed_trade_count=len(view.trades),
            fill_count=fill_count,
        ),
    )


def _build_daily_record(
    row: Mapping[str, Any],
    *,
    name: str,
) -> BacktestDailyRecordRead:
    """把一行已校验的 ``daily.jsonl`` 记录投影为只读响应行（原样保留精度）。"""
    for key in ("daily_return", "nav_drawdown_pct", "realized_equity_drawdown_pct"):
        reason = f"{key}_unavailable_reason"
        if key not in row or reason not in row:
            raise ValueError(f"{name} 缺少 {key} 或 {reason} 字段")
        if (row[key] is None) == (row[reason] is None):
            raise ValueError(f"{name} 的 {key} 与无定义原因必须恰有一项为 null")
    return BacktestDailyRecordRead(
        as_of=_parse_utc_datetime(
            _require_str(row, "as_of", name=name),
            name=f"{name}.as_of",
        ),
        initial_capital=_require_decimal(
            row, "initial_capital", name=name
        ),
        realized_equity=_require_decimal(
            row, "realized_equity", name=name
        ),
        available_funds=_require_decimal(
            row, "available_funds", name=name
        ),
        month_start_equity=_require_decimal(
            row, "month_start_equity", name=name
        ),
        monthly_limit=_require_decimal(
            row, "monthly_limit", name=name
        ),
        month_realized_loss=_require_decimal(
            row, "month_realized_loss", name=name
        ),
        month_reserved_risk=_require_decimal(
            row, "month_reserved_risk", name=name
        ),
        unrealized_pnl=_require_decimal(
            row, "unrealized_pnl", name=name
        ),
        unamortized_open_fee=_require_decimal(
            row, "unamortized_open_fee", name=name
        ),
        nav=_require_decimal(row, "nav", name=name),
        daily_pnl=_require_decimal(row, "daily_pnl", name=name),
        daily_return=_optional_decimal(row, "daily_return", name=name),
        daily_return_unavailable_reason=_optional_str(
            row, "daily_return_unavailable_reason", name=name
        ),
        position_qty=_require_int(
            row, "position_qty", name=name, minimum=0
        ),
        market_value=_require_decimal(row, "market_value", name=name),
        gross_exposure=_require_decimal(
            row, "gross_exposure", name=name
        ),
        net_exposure=_require_decimal(row, "net_exposure", name=name),
        nav_peak=_require_decimal(row, "nav_peak", name=name),
        nav_drawdown_amount=_require_decimal(
            row, "nav_drawdown_amount", name=name
        ),
        nav_drawdown_pct=_optional_decimal(
            row, "nav_drawdown_pct", name=name
        ),
        nav_drawdown_pct_unavailable_reason=_optional_str(
            row, "nav_drawdown_pct_unavailable_reason", name=name
        ),
        realized_equity_peak=_require_decimal(
            row, "realized_equity_peak", name=name
        ),
        realized_equity_drawdown_amount=_require_decimal(
            row, "realized_equity_drawdown_amount", name=name
        ),
        realized_equity_drawdown_pct=_optional_decimal(
            row, "realized_equity_drawdown_pct", name=name
        ),
        realized_equity_drawdown_pct_unavailable_reason=_optional_str(
            row,
            "realized_equity_drawdown_pct_unavailable_reason",
            name=name,
        ),
    )


def _build_daily_records(
    view: ResultView,
) -> list[BacktestDailyRecordRead]:
    """按会话时间升序投影全部逐日记录，不重算收益或调整十进制精度。"""
    records: list[BacktestDailyRecordRead] = []
    previous: datetime | None = None
    for index, row in enumerate(view.daily, start=1):
        label = f"{DAILY_FILENAME} 第 {index} 条记录"
        record = _build_daily_record(row, name=label)
        if previous is not None and record.as_of <= previous:
            raise ValueError(
                f"{label} 的 as_of 必须严格递增："
                f"{record.as_of.isoformat()} <= {previous.isoformat()}"
            )
        previous = record.as_of
        records.append(record)
    return records


def _build_position_record(
    row: Mapping[str, Any],
    *,
    name: str,
) -> BacktestPositionRecordRead:
    """把一行已校验的 ``positions.jsonl`` 记录投影为只读响应行（原样保留精度）。"""
    return BacktestPositionRecordRead(
        as_of=_parse_utc_datetime(
            _require_str(row, "as_of", name=name),
            name=f"{name}.as_of",
        ),
        lot_id=_require_int(row, "lot_id", name=name, minimum=1),
        instrument_key=_require_str(row, "instrument_key", name=name),
        direction=_require_direction(row, "direction", name=name),
        entry_time=_parse_utc_datetime(
            _require_str(row, "entry_time", name=name),
            name=f"{name}.entry_time",
        ),
        entry_price=_require_decimal(
            row, "entry_price", name=name
        ),
        remaining_qty=_require_int(
            row, "remaining_qty", name=name, minimum=1
        ),
        initial_stop=_require_decimal(
            row, "initial_stop", name=name
        ),
        current_stop=_require_decimal(
            row, "current_stop", name=name
        ),
        favorable_extreme=_require_decimal(
            row, "favorable_extreme", name=name
        ),
        mark_price=_require_decimal(row, "mark_price", name=name),
        unrealized_pnl=_require_decimal(
            row, "unrealized_pnl", name=name
        ),
        unamortized_open_fee=_require_decimal(
            row, "unamortized_open_fee", name=name
        ),
    )


def _build_position_records(
    view: ResultView,
) -> list[BacktestPositionRecordRead]:
    """按文件顺序投影逐日持仓记录：会话时间升序，同一会话保留原始批次顺序。

    不重算盈亏、不合并同标的批次、不调整十进制精度，也不对同日批次重排。
    """
    records: list[BacktestPositionRecordRead] = []
    previous_as_of: datetime | None = None
    for index, row in enumerate(view.positions, start=1):
        label = f"{POSITION_FILENAME} 第 {index} 条记录"
        record = _build_position_record(row, name=label)
        if record.instrument_key != view.manifest["instrument_key"]:
            raise ValueError(f"{label} 的标的与清单不一致")
        if previous_as_of is not None and record.as_of < previous_as_of:
            raise ValueError(
                f"{label} 的 as_of 必须按会话时间升序："
                f"{record.as_of.isoformat()} < {previous_as_of.isoformat()}"
            )
        previous_as_of = record.as_of
        records.append(record)
    return records


def _build_execution_record(
    row: Mapping[str, Any],
    *,
    name: str,
) -> BacktestExecutionRecordRead:
    """把一行已校验的 ``executions.jsonl`` 记录投影为只读响应行（原样保留精度）。"""
    # 账本与响应字段一一对应，非成交事件也必须显式记录不适用字段为 null。
    missing = BacktestExecutionRecordRead.model_fields.keys() - row.keys()
    if missing:
        raise ValueError(f"{name} 缺少执行事件字段 {sorted(missing)}")
    kind = _require_str(row, "kind", name=name)
    if kind not in _EXECUTION_KINDS:
        raise ValueError(f"{name}.kind 不是受支持的执行事件类型：{kind!r}")
    if kind in _FILL_KINDS:
        for key in ("instrument_key", "lot_id", "price", "qty", "fee"):
            if row[key] is None:
                raise ValueError(f"{name} 成交事件的 {key} 不能为 null")
        if kind != "open" and row["realized_pnl"] is None:
            raise ValueError(f"{name} 平仓事件的 realized_pnl 不能为 null")
    return BacktestExecutionRecordRead(
        seq=_require_int(row, "seq", name=name, minimum=1),
        session_ts=_parse_utc_datetime(
            _require_str(row, "session_ts", name=name),
            name=f"{name}.session_ts",
        ),
        kind=kind,
        reason=_optional_str(row, "reason", name=name),
        instrument_key=_optional_str(row, "instrument_key", name=name),
        lot_id=_optional_int(row, "lot_id", name=name, minimum=1),
        price=_optional_decimal(row, "price", name=name),
        qty=_optional_int(row, "qty", name=name, minimum=1),
        fee=_optional_decimal(row, "fee", name=name),
        realized_pnl=_optional_decimal(row, "realized_pnl", name=name),
    )


def _build_execution_records(
    view: ResultView,
) -> list[BacktestExecutionRecordRead]:
    """按文件顺序投影执行事件账本：``seq`` 严格递增、``session_ts`` 不倒退。

    保留同一会话内的原始执行次序，不重排、不从记录推断未保存的信号，也不调整
    十进制精度；非成交事件缺失的成交字段保持 ``None``。
    """
    records: list[BacktestExecutionRecordRead] = []
    previous_session_ts: datetime | None = None
    for index, row in enumerate(view.executions, start=1):
        label = f"{EXECUTION_FILENAME} 第 {index} 条记录"
        record = _build_execution_record(row, name=label)
        if record.seq != index:
            raise ValueError(f"{label} 的 seq 必须从 1 连续递增")
        if (
            record.kind in _FILL_KINDS
            and record.instrument_key != view.manifest["instrument_key"]
        ):
            raise ValueError(f"{label} 的成交标的与清单不一致")
        if (
            previous_session_ts is not None
            and record.session_ts < previous_session_ts
        ):
            raise ValueError(
                f"{label} 的 session_ts 必须按会话时间非递减："
                f"{record.session_ts.isoformat()} < "
                f"{previous_session_ts.isoformat()}"
            )
        previous_session_ts = record.session_ts
        records.append(record)
    return records


def _build_trade_record(
    row: Mapping[str, Any],
    *,
    name: str,
) -> BacktestTradeRecordRead:
    """把一行已校验的 ``trades.jsonl`` 记录投影为只读响应行（原样保留精度）。"""
    outcome = _require_str(row, "outcome", name=name)
    if outcome not in _TRADE_OUTCOMES:
        raise ValueError(
            f"{name}.outcome 必须是 WIN / LOSS / BREAKEVEN：{outcome!r}"
        )
    record = BacktestTradeRecordRead(
        lot_id=_require_int(row, "lot_id", name=name, minimum=1),
        instrument_key=_require_str(row, "instrument_key", name=name),
        direction=_require_direction(row, "direction", name=name),
        entry_time=_parse_utc_datetime(
            _require_str(row, "entry_time", name=name),
            name=f"{name}.entry_time",
        ),
        entry_price=_require_decimal(row, "entry_price", name=name),
        exit_time=_parse_utc_datetime(
            _require_str(row, "exit_time", name=name),
            name=f"{name}.exit_time",
        ),
        exit_price=_require_decimal(row, "exit_price", name=name),
        qty=_require_int(row, "qty", name=name, minimum=1),
        allocated_open_fee=_require_decimal(
            row, "allocated_open_fee", name=name
        ),
        close_fee=_require_decimal(row, "close_fee", name=name),
        realized_pnl=_require_decimal(row, "realized_pnl", name=name),
        outcome=outcome,
        holding_sessions=_require_int(
            row, "holding_sessions", name=name, minimum=0
        ),
        holding_calendar_days=_require_int(
            row, "holding_calendar_days", name=name, minimum=0
        ),
    )
    if record.exit_time < record.entry_time:
        raise ValueError(
            f"{name}.exit_time 不能早于 entry_time："
            f"{record.exit_time.isoformat()} < {record.entry_time.isoformat()}"
        )
    return record


def _build_trade_records(
    view: ResultView,
) -> list[BacktestTradeRecordRead]:
    """按文件顺序投影平仓交易：保持原始平仓顺序，``exit_time`` 非递减。

    同一批次多次部分平仓各占一行并共享 ``lot_id``，不按批次合并、不重排同会话
    成交、不把开仓计作平仓，也不调整十进制精度；保本（``BREAKEVEN``）与真实零值
    原样保留。
    """
    records: list[BacktestTradeRecordRead] = []
    previous_exit: datetime | None = None
    for index, row in enumerate(view.trades, start=1):
        label = f"{TRADE_FILENAME} 第 {index} 条记录"
        record = _build_trade_record(row, name=label)
        if record.instrument_key != view.manifest["instrument_key"]:
            raise ValueError(f"{label} 的标的与清单不一致")
        if previous_exit is not None and record.exit_time < previous_exit:
            raise ValueError(
                f"{label} 的 exit_time 必须按平仓顺序非递减："
                f"{record.exit_time.isoformat()} < "
                f"{previous_exit.isoformat()}"
            )
        previous_exit = record.exit_time
        records.append(record)
    return records


def validate_result_for_publication(view: ResultView, *, expected_run_id: str) -> None:
    """确认同一次加载的结果能通过详情与四类账本的完整查询校验。"""
    detail = _build_detail(view, expected_run_id=expected_run_id)
    # 确认本次发布还须跨文件核对计数，离线查询仍可独立查看历史账本。
    for key, rows in (("trade_count", view.trades), ("total_sessions", view.daily)):
        if detail.metrics.values.get(key) != len(rows):
            raise ValueError(f"metrics.json 的 {key} 与账本记录数不一致")
    _build_daily_records(view)
    _build_position_records(view)
    _build_execution_records(view)
    _build_trade_records(view)


def _comparison_field(
    item: FieldComparison,
) -> BacktestComparisonFieldRead:
    """投影单个输入条件或策略字段的两侧原值与比较结论。"""
    return BacktestComparisonFieldRead(
        field=item.field,
        label=item.label,
        a_value=item.a_value,
        b_value=item.b_value,
        a_missing=item.a_missing,
        b_missing=item.b_missing,
        status=item.status,
        reason=item.reason,
    )


def _comparison_identity(
    identity: ComparisonIdentity,
) -> BacktestComparisonIdentityRead:
    """投影一侧运行身份；只返回身份字段，不返回本机结果目录。"""
    parameters = identity.strategy_parameters
    return BacktestComparisonIdentityRead(
        side=identity.side,
        run_id=identity.run_id,
        created_at=_parse_utc_datetime(
            identity.created_at,
            name="manifest.created_at",
        ),
        schema_version=identity.schema_version,
        formula_version=identity.formula_version,
        strategy_id=identity.strategy_id,
        strategy_version=identity.strategy_version,
        strategy_parameters=None if parameters is None else dict(parameters),
    )


def _comparison_metric_side(
    side: MetricSide,
) -> BacktestComparisonMetricSideRead:
    """投影单侧指标原值状态、无定义原因与真实零值。"""
    return BacktestComparisonMetricSideRead(
        side=side.side,
        status=side.status,
        value=side.value,
        reason=side.reason,
    )


def _comparison_short_sample(
    info: ShortSampleInfo,
) -> BacktestComparisonShortSampleRead:
    """投影单侧短样本标记；未记录时保持 null 与 recorded=false。"""
    return BacktestComparisonShortSampleRead(
        side=info.side,
        recorded=info.recorded,
        is_short_sample=info.is_short_sample,
        elapsed_days=info.elapsed_days,
        threshold_days=info.threshold_days,
        reason=info.reason,
    )


def _comparison_execution_event(
    event: ExecutionEventRecord,
) -> BacktestComparisonExecutionEventRead:
    """投影一侧执行事件，沿用执行事件账本明细的类型与校验规则。"""
    record = _build_execution_record(
        {
            "seq": event.seq,
            "session_ts": event.session_ts,
            "kind": event.kind,
            "reason": event.reason,
            "instrument_key": event.instrument_key,
            "lot_id": event.lot_id,
            "price": event.price,
            "qty": event.qty,
            "fee": event.fee,
            "realized_pnl": event.realized_pnl,
        },
        name=f"执行事件（seq={event.seq}）",
    )
    return BacktestComparisonExecutionEventRead(
        side=event.side,
        **record.model_dump(),
    )


def _comparison_first_difference(
    difference: FirstExecutionDifference,
) -> BacktestComparisonFirstExecutionDifferenceRead:
    """投影首次执行差异的会话、差异类型与两侧原始事件。"""
    return BacktestComparisonFirstExecutionDifferenceRead(
        session_ts=_parse_utc_datetime(
            difference.session_ts,
            name="executions.session_ts",
        ),
        difference_kind=difference.difference_kind,
        a_event=(
            None
            if difference.a_event is None
            else _comparison_execution_event(difference.a_event)
        ),
        b_event=(
            None
            if difference.b_event is None
            else _comparison_execution_event(difference.b_event)
        ),
        field_differences=[
            BacktestComparisonExecutionFieldDifferenceRead(
                field=item.field,
                label=item.label,
                a_value=item.a_value,
                b_value=item.b_value,
            )
            for item in difference.field_differences
        ],
    )


def _build_comparison_read(
    comparison: BacktestComparison,
) -> BacktestComparisonRead:
    """把 CLI 共用的离线对比结果投影为 HTTP 只读响应契约。"""
    strategy = comparison.strategy
    metrics = comparison.metrics
    executions = comparison.executions
    return BacktestComparisonRead(
        base=_comparison_identity(comparison.base_identity),
        candidate=_comparison_identity(comparison.candidate_identity),
        conditions=[
            _comparison_field(item) for item in comparison.conditions
        ],
        strategy=BacktestComparisonStrategyRead(
            strategy_id=_comparison_field(strategy.strategy_id),
            strategy_version=_comparison_field(strategy.strategy_version),
            parameters=_comparison_field(strategy.parameters),
            parameter_changes=[
                BacktestComparisonParameterChangeRead(
                    name=change.name,
                    a_value=change.a_value,
                    b_value=change.b_value,
                    a_present=change.a_present,
                    b_present=change.b_present,
                    status=change.status,
                )
                for change in strategy.parameter_changes
            ],
            single_parameter_control=strategy.single_parameter_control,
        ),
        status=comparison.status,
        reasons=list(comparison.reasons),
        metrics=BacktestComparisonMetricsRead(
            items=[
                BacktestComparisonMetricRead(
                    metric=item.metric,
                    label=item.label,
                    value_unit=item.value_unit,
                    difference_unit=item.difference_unit,
                    a=_comparison_metric_side(item.a),
                    b=_comparison_metric_side(item.b),
                    difference=item.difference,
                    difference_status=item.difference_status,
                    difference_reason=item.difference_reason,
                )
                for item in metrics.items
            ],
            base_short_sample=_comparison_short_sample(
                metrics.base_short_sample
            ),
            candidate_short_sample=_comparison_short_sample(
                metrics.candidate_short_sample
            ),
        ),
        executions=BacktestComparisonExecutionsRead(
            status=executions.status,
            first_difference=(
                None
                if executions.first_difference is None
                else _comparison_first_difference(
                    executions.first_difference
                )
            ),
            base_event_count=executions.base_event_count,
            candidate_event_count=executions.candidate_event_count,
        ),
    )


def _matches_list_filters(
    item: BacktestResultListItemRead,
    *,
    strategy_id: str | None,
    strategy_version: str | None,
    instrument_key: str | None,
    created_from: datetime | None,
    created_to: datetime | None,
) -> bool:
    """按可选条件匹配列表项；未指定的条件不限制结果，组合条件取交集。

    创建时间区间为左闭右开 ``[created_from, created_to)``，按带时区时刻比较。
    """
    if strategy_id is not None and item.strategy.id != strategy_id:
        return False
    if (
        strategy_version is not None
        and item.strategy.version != strategy_version
    ):
        return False
    if instrument_key is not None and item.instrument_key != instrument_key:
        return False
    if created_from is not None and item.created_at < created_from:
        return False
    return created_to is None or item.created_at < created_to


class BacktestResultQueryService:
    """结果根目录上的只读发现与单次详情查询服务。"""

    def __init__(self, result_root: Path | str | None) -> None:
        self._result_root = result_root

    def _available_root(self) -> Path:
        raw = self._result_root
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
            path = Path(raw)
        elif isinstance(raw, Path):
            path = raw
        else:
            raise ServiceUnavailableError(
                "回测结果根目录配置非法",
                code=BACKTEST_RESULT_ROOT_UNAVAILABLE,
            )
        try:
            resolved = path.resolve(strict=True)
        except (OSError, RuntimeError, ValueError) as exc:
            raise ServiceUnavailableError(
                "回测结果根目录不可用：目录不存在或无法访问",
                code=BACKTEST_RESULT_ROOT_UNAVAILABLE,
            ) from exc
        try:
            if not resolved.is_dir():
                raise ServiceUnavailableError(
                    "回测结果根目录不可用：路径不是目录",
                    code=BACKTEST_RESULT_ROOT_UNAVAILABLE,
                )
            if not os.access(resolved, os.R_OK | os.X_OK):
                raise ServiceUnavailableError(
                    "回测结果根目录不可用：目录不可读取",
                    code=BACKTEST_RESULT_ROOT_UNAVAILABLE,
                )
        except OSError as exc:
            raise ServiceUnavailableError(
                "回测结果根目录不可用：目录无法访问",
                code=BACKTEST_RESULT_ROOT_UNAVAILABLE,
            ) from exc
        return resolved

    def _visible_directories(self, root: Path) -> list[Path]:
        try:
            entries = sorted(root.iterdir(), key=lambda path: path.name)
        except OSError as exc:
            raise ServiceUnavailableError(
                "回测结果根目录不可用：无法读取目录",
                code=BACKTEST_RESULT_ROOT_UNAVAILABLE,
            ) from exc
        visible: list[Path] = []
        for entry in entries:
            # 隐藏临时 / 隐藏目录不参与发现；符号链接与越界目录一律忽略。
            if entry.name.startswith("."):
                continue
            try:
                if entry.is_symlink() or not entry.is_dir():
                    continue
                resolved = entry.resolve(strict=True)
                resolved.relative_to(root)
                if resolved.parent != root:
                    continue
            except (OSError, RuntimeError, ValueError):
                continue
            visible.append(resolved)
        return visible

    def _discover(
        self, root: Path, *run_ids: str
    ) -> dict[str, list[_LocatedCandidate]]:
        """一次扫描收集本次请求的全部匹配项，保留重复标识与损坏目录的判定。"""
        candidates: dict[str, list[_LocatedCandidate]] = {
            run_id: [] for run_id in run_ids
        }
        for directory in self._visible_directories(root):
            payload = _peek_manifest(directory)
            if payload is not None:
                manifest_run_id = payload.get("run_id")
                if isinstance(manifest_run_id, str) and manifest_run_id.strip():
                    if manifest_run_id in candidates:
                        candidates[manifest_run_id].append(
                            _LocatedCandidate(
                                directory=directory,
                                manifest=payload,
                            )
                        )
                    continue
            for run_id, matches in candidates.items():
                if _directory_name_matches_run_id(directory.name, run_id):
                    matches.append(_LocatedCandidate(directory=directory, manifest=None))
        return candidates

    @staticmethod
    def _locate(candidates: list[_LocatedCandidate]) -> _LocatedCandidate:
        if not candidates:
            raise NotFoundError(
                "未找到指定运行标识的已发布回测结果",
                code=BACKTEST_RESULT_NOT_FOUND,
            )
        if len(candidates) > 1:
            raise ConflictError(
                f"同一运行标识对应 {len(candidates)} 个已发布结果包，"
                "拒绝任意选取",
                code=BACKTEST_RESULT_DUPLICATE,
                details={"candidate_count": len(candidates)},
            )
        return candidates[0]

    def list_results(
        self,
        *,
        page: int,
        page_size: int,
        strategy_id: str | None = None,
        strategy_version: str | None = None,
        instrument_key: str | None = None,
        created_from: datetime | None = None,
        created_to: datetime | None = None,
    ) -> Page[BacktestResultListItemRead]:
        """筛选后分页返回有效已发布结果摘要，按创建时间降序 / 运行标识升序。

        筛选条件全部可选，组合取交集；创建时间区间为 ``[created_from, created_to)``，
        按带时区 UTC 时刻比较。先隔离异常条目，再筛选、稳定排序并分页，``total`` 为
        筛选后的有效条目总数。
        """
        root = self._available_root()
        entries = [
            item
            for item in self._valid_list_items(root)
            if _matches_list_filters(
                item,
                strategy_id=strategy_id,
                strategy_version=strategy_version,
                instrument_key=instrument_key,
                created_from=created_from,
                created_to=created_to,
            )
        ]
        # 两次稳定排序：先按运行标识升序，再按创建时间降序，确保同时间按标识升序。
        entries.sort(key=lambda item: item.run_id)
        entries.sort(key=lambda item: item.created_at, reverse=True)
        total = len(entries)
        offset = (page - 1) * page_size
        items = (
            entries[offset : offset + page_size] if offset < total else []
        )
        return Page[BacktestResultListItemRead].create(
            items=items,
            total=total,
            page=page,
            page_size=page_size,
        )

    def _valid_list_items(
        self, root: Path
    ) -> list[BacktestResultListItemRead]:
        """收集有效结果；隔离损坏、未知版本与标识冲突的目录并记录日志。"""
        grouped: dict[str, list[tuple[Path, Mapping[str, Any]]]] = {}
        unidentified: list[Path] = []
        for directory in self._visible_directories(root):
            payload = _peek_manifest(directory)
            if payload is not None:
                manifest_run_id = payload.get("run_id")
                if isinstance(manifest_run_id, str) and manifest_run_id.strip():
                    grouped.setdefault(manifest_run_id, []).append(
                        (directory, payload)
                    )
                    continue
            unidentified.append(directory)

        conflicts: dict[str, list[Path]] = {}
        matched_unidentified: set[Path] = set()
        for run_id, group in grouped.items():
            directories = [directory for directory, _ in group]
            if len(directories) > 1:
                conflicts[run_id] = list(directories)
            for directory in unidentified:
                if _directory_name_matches_run_id(directory.name, run_id):
                    conflicts.setdefault(run_id, list(directories)).append(
                        directory
                    )
                    matched_unidentified.add(directory)
        for run_id in sorted(conflicts):
            _log_duplicate_run_id(run_id, conflicts[run_id])
        for directory in unidentified:
            if directory in matched_unidentified:
                continue
            _log_skipped_result(
                root,
                directory,
                "manifest.json 无法读取或缺少有效运行标识",
            )

        items: list[BacktestResultListItemRead] = []
        for run_id in sorted(grouped):
            if run_id in conflicts:
                continue
            directory, manifest = grouped[run_id][0]
            item = self._load_list_item(
                root,
                run_id=run_id,
                directory=directory,
                manifest=manifest,
            )
            if item is not None:
                items.append(item)
        return items

    def _load_list_item(
        self,
        root: Path,
        *,
        run_id: str,
        directory: Path,
        manifest: Mapping[str, Any],
    ) -> BacktestResultListItemRead | None:
        schema_version = manifest.get("schema_version")
        if isinstance(schema_version, bool) or not isinstance(
            schema_version, int
        ):
            _log_skipped_result(
                root, directory, "manifest.json 的 schema_version 非法"
            )
            return None
        if schema_version not in SUPPORTED_RESULT_SCHEMA_VERSIONS:
            _log_skipped_result(
                root,
                directory,
                f"结果包 schema 版本 {schema_version} 不受支持",
            )
            return None
        try:
            _validate_safe_package_directory(directory, root)
            view = load_result_view(directory)
            detail = _build_detail(view, expected_run_id=run_id)
            return _build_list_item(view, detail=detail)
        except UnsupportedResultSchemaVersionError as exc:
            _log_skipped_result(
                root,
                directory,
                f"结果包 schema 版本 {exc.schema_version} 不受支持",
            )
            return None
        except (
            FileNotFoundError,
            NotADirectoryError,
            OSError,
            ValueError,
        ) as exc:
            _log_skipped_result(root, directory, str(exc))
            return None

    def _load_view(
        self, root: Path, run_id: str, candidates: Mapping[str, list[_LocatedCandidate]]
    ) -> tuple[Path, ResultView]:
        """加载唯一匹配包，逐包复核安全路径、内容与运行身份。"""
        candidate = self._locate(candidates[run_id])
        directory = candidate.directory
        if candidate.manifest is None:
            raise _corrupt_error(
                "manifest.json 无法读取或缺少有效运行标识",
                root=root,
                directory=directory,
            )
        manifest = candidate.manifest
        schema_version = manifest.get("schema_version")
        if isinstance(schema_version, bool) or not isinstance(schema_version, int):
            raise _corrupt_error(
                "manifest.json 的 schema_version 非法",
                root=root,
                directory=directory,
            )
        if schema_version not in SUPPORTED_RESULT_SCHEMA_VERSIONS:
            raise _unsupported_error(schema_version)
        try:
            _validate_safe_package_directory(directory, root)
            view = load_result_view(directory)
            if view.manifest.get("run_id") != run_id:
                raise ValueError("manifest.run_id 与查询标识不一致")
        except UnsupportedResultSchemaVersionError as exc:
            raise _unsupported_error(exc.schema_version) from exc
        except (
            FileNotFoundError,
            NotADirectoryError,
            OSError,
            ValueError,
        ) as exc:
            raise _corrupt_error(
                str(exc),
                root=root,
                directory=directory,
            ) from exc
        return directory, view

    def _load_located_package(
        self, run_id: str
    ) -> tuple[
        Path,
        Path,
        ResultView,
        BacktestResultDetailRead,
    ]:
        """定位并校验结果包，并投影单次详情（错误映射与详情接口一致）。"""
        root = self._available_root()
        candidates = self._discover(root, run_id)
        directory, view = self._load_view(root, run_id, candidates)
        try:
            detail = _build_detail(view, expected_run_id=run_id)
        except (
            FileNotFoundError,
            NotADirectoryError,
            OSError,
            ValueError,
        ) as exc:
            raise _corrupt_error(
                str(exc),
                root=root,
                directory=directory,
            ) from exc
        return root, directory, view, detail

    def get_result_detail(self, run_id: str) -> BacktestResultDetailRead:
        """按运行标识只读返回一个已发布回测结果包的详情。"""
        _, _, _, detail = self._load_located_package(run_id)
        return detail

    def compare_results(
        self,
        *,
        base_run_id: str,
        candidate_run_id: str,
    ) -> BacktestComparisonRead:
        """按基准 A、候选 B 次序只读对比两个已发布结果包。

        复用 CLI ``compare`` 的发现、契约校验与对比计算；两侧按参数顺序依次
        定位，任一标识未知、重复、损坏或不支持 schema 时沿用详情接口错误约定。
        不访问行情库或数据库、不重跑策略、不重算指标，也不修改结果包。
        """
        # 两侧共享本次发现结果，按 A、B 顺序分别加载，保留错误优先级。
        root = self._available_root()
        candidates = self._discover(root, base_run_id, candidate_run_id)
        base_directory, base_view = self._load_view(root, base_run_id, candidates)
        candidate_directory, candidate_view = self._load_view(
            root, candidate_run_id, candidates
        )
        try:
            comparison = compare_result_views(base_view, candidate_view)
            return _build_comparison_read(comparison)
        except (TypeError, ValueError) as exc:
            raise _corrupt_error(
                str(exc),
                root=root,
                directory=base_directory,
                extra_directories=(candidate_directory,),
            ) from exc

    def list_daily_records(
        self,
        run_id: str,
        *,
        page: int,
        page_size: int,
    ) -> Page[BacktestDailyRecordRead]:
        """按运行标识分页返回逐日账户表现与双曲线回撤（会话时间升序）。

        逐行内容直接取自结果包 ``daily.jsonl`` 并校验时间严格递增，不重算收益、
        不调整十进制精度，也不修改任何结果文件。
        """
        root, directory, view, _ = self._load_located_package(run_id)
        try:
            records = _build_daily_records(view)
        except (TypeError, ValueError) as exc:
            raise _corrupt_error(
                str(exc),
                root=root,
                directory=directory,
            ) from exc
        total = len(records)
        offset = (page - 1) * page_size
        items = (
            records[offset : offset + page_size] if offset < total else []
        )
        return Page[BacktestDailyRecordRead].create(
            items=items,
            total=total,
            page=page,
            page_size=page_size,
        )

    def list_position_records(
        self,
        run_id: str,
        *,
        page: int,
        page_size: int,
    ) -> Page[BacktestPositionRecordRead]:
        """按运行标识分页返回逐日持仓明细（会话升序、同会话保留原始批次顺序）。

        逐行内容直接取自结果包 ``positions.jsonl`` 并校验会话时间不倒退，不合并
        同标的多批次、不重算盈亏、不调整十进制精度，也不修改任何结果文件。
        """
        root, directory, view, _ = self._load_located_package(run_id)
        try:
            records = _build_position_records(view)
        except (TypeError, ValueError) as exc:
            raise _corrupt_error(
                str(exc),
                root=root,
                directory=directory,
            ) from exc
        total = len(records)
        offset = (page - 1) * page_size
        items = (
            records[offset : offset + page_size] if offset < total else []
        )
        return Page[BacktestPositionRecordRead].create(
            items=items,
            total=total,
            page=page,
            page_size=page_size,
        )

    def list_execution_records(
        self,
        run_id: str,
        *,
        page: int,
        page_size: int,
    ) -> Page[BacktestExecutionRecordRead]:
        """按运行标识分页返回执行事件账本（``seq`` 升序、同会话保留执行次序）。

        逐行内容直接取自结果包 ``executions.jsonl`` 并校验 ``seq`` 严格递增与
        会话时间不倒退，不重排、不推断未保存信号、不重算或调整十进制精度，也
        不修改任何结果文件。
        """
        root, directory, view, _ = self._load_located_package(run_id)
        try:
            records = _build_execution_records(view)
        except (TypeError, ValueError) as exc:
            raise _corrupt_error(
                str(exc),
                root=root,
                directory=directory,
            ) from exc
        total = len(records)
        offset = (page - 1) * page_size
        items = (
            records[offset : offset + page_size] if offset < total else []
        )
        return Page[BacktestExecutionRecordRead].create(
            items=items,
            total=total,
            page=page,
            page_size=page_size,
        )

    def list_trade_records(
        self,
        run_id: str,
        *,
        page: int,
        page_size: int,
    ) -> Page[BacktestTradeRecordRead]:
        """按运行标识分页返回平仓交易明细（保持原始平仓顺序）。

        逐行内容直接取自结果包 ``trades.jsonl``，同一批次多次部分平仓各占一行、
        不合并，保留结果分类与持仓交易会话数 / 自然日数，不重算费用或盈亏、不重排、
        不调整十进制精度，也不修改任何结果文件。
        """
        root, directory, view, _ = self._load_located_package(run_id)
        try:
            records = _build_trade_records(view)
        except (TypeError, ValueError) as exc:
            raise _corrupt_error(
                str(exc),
                root=root,
                directory=directory,
            ) from exc
        total = len(records)
        offset = (page - 1) * page_size
        items = (
            records[offset : offset + page_size] if offset < total else []
        )
        return Page[BacktestTradeRecordRead].create(
            items=items,
            total=total,
            page=page,
            page_size=page_size,
        )
