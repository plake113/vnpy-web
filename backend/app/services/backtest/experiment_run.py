"""样本内批量回测执行与独立留痕（issue #91）。

读取已发布的不可变实验预览记录，按预览稳定顺序逐个执行有效参数组合并原子
发布每组结果包，最后把整批运行状态原子发布为独立的 ``experiment-run.json``：

- 每组复用同一策略版本、样本内区间与固定环境条件；每组独立构建策略实例与运行
  上下文，不共享账户或策略观察状态；无效组合保留字段原因并标记为未执行；
- 执行前只校验样本内参考日历，不读取样本外参考日历或样本外价格；
- 单个组合的策略、归属校验、打包或发布失败只记录该组合失败原因，不影响其他
  组合继续执行，也不留下半成品结果包；
- 运行记录逐组合保存参数、阶段、状态、成功运行标识、行情快照、指标与失败原因，
  未执行（预览判定无效）与失败可区分。
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, cast

from app.domain.enums import Interval
from app.domain.strategy_registry import (
    StrategyDescriptor,
    StrategyParameterSpec,
    StrategyParameterType,
    StrategySelection,
)
from app.services.backtest.daily import load_reference_calendar
from app.services.backtest.daily_range import (
    RUN_TIMEZONE_NAME,
    local_date_query_bounds,
    resolve_date_range,
)
from app.services.backtest.encoding import canonical_decimal, format_utc_datetime
from app.services.backtest.experiment import (
    EXPERIMENT_SCHEMA,
    EXPERIMENT_SCHEMA_VERSION,
    ExperimentCombination,
    ExperimentCombinationIssue,
    ExperimentConditions,
    ExperimentDuplicateCandidate,
    ExperimentInterval,
    ExperimentParameterPreview,
    build_parameter_preview,
    serialize_parameter_value,
    validate_experiment_ranking,
)
from app.services.backtest.package import METRICS_FILENAME, build_result_package
from app.services.backtest.publish import publish_result_package
from app.services.backtest.run import RunContext, RunInput, run_daily_backtest
from app.services.backtest.spec import InstrumentMetadata, InstrumentSpecPreset
from app.services.market_store import MarketStore

__all__ = [
    "EXPERIMENT_RUN_SCHEMA",
    "EXPERIMENT_RUN_SCHEMA_VERSION",
    "RUN_STATUSES",
    "RUN_STATUS_COMPLETED",
    "RUN_STATUS_FAILED",
    "RUN_STATUS_NOT_EXECUTED",
    "STAGE_IN_SAMPLE",
    "ExperimentRunCombination",
    "ExperimentRunRecord",
    "LoadedExperimentPreview",
    "build_experiment_run_record",
    "execute_in_sample_combinations",
    "parse_experiment_preview_payload",
    "parse_experiment_run_payload",
]

#: 样本内批量运行记录的 schema 标识与版本。
EXPERIMENT_RUN_SCHEMA = "backtest.experiment_run"
EXPERIMENT_RUN_SCHEMA_VERSION = 1

#: 当前阶段仅样本内批量执行。
STAGE_IN_SAMPLE = "in_sample"

#: 单个组合在本次批量执行中的状态。
RUN_STATUS_COMPLETED = "completed"
RUN_STATUS_FAILED = "failed"
RUN_STATUS_NOT_EXECUTED = "not_executed"
RUN_STATUSES = frozenset(
    {RUN_STATUS_COMPLETED, RUN_STATUS_FAILED, RUN_STATUS_NOT_EXECUTED}
)

_RECORD_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")

_PREVIEW_RECORD_KEYS = (
    "schema",
    "schema_version",
    "experiment_id",
    "created_at",
    "strategy",
    "parameter_candidates",
    "duplicate_candidates",
    "preview",
    "conditions",
    "intervals",
    "ranking",
)

_CONDITION_KEYS = (
    "instrument_key",
    "initial_capital",
    "lookback_bars",
    "risk_free_rate_annual",
    "instrument_spec",
    "tradability",
    "risk_constants",
    "market_data",
    "currency",
    "currency_unavailable_reason",
    "price_adjustment",
)

_INTERVAL_KEYS = (
    "start_date",
    "end_date",
    "timezone",
    "first_session",
    "last_session",
    "session_count",
)

_RUN_RECORD_KEYS = (
    "schema",
    "schema_version",
    "experiment_run_id",
    "created_at",
    "stage",
    "preview_experiment_id",
    "strategy",
    "conditions",
    "interval",
    "ranking",
    "combinations",
    "summary",
)

_RUN_COMBINATION_KEYS = (
    "ordinal",
    "stage",
    "parameters",
    "status",
    "issues",
    "run_id",
    "data_snapshot_id",
    "metrics",
    "failure_reason",
)

_RUN_SUMMARY_KEYS = (
    "total_combinations",
    "completed_count",
    "failed_count",
    "not_executed_count",
)


def _require_mapping(value: object, name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{name} 必须是对象：{value!r}")
    return cast(Mapping[str, Any], value)


def _require_list(value: object, name: str) -> Sequence[Any]:
    if isinstance(value, (str, bytes, bytearray)) or not isinstance(
        value, Sequence
    ):
        raise ValueError(f"{name} 必须是数组：{value!r}")
    return cast(Sequence[Any], value)


def _require_non_empty_str(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} 必须是非空字符串：{value!r}")
    return value


def _require_keys(
    payload: Mapping[str, Any], expected: Sequence[str], name: str
) -> None:
    actual = set(payload)
    expected_set = set(expected)
    if actual == expected_set:
        return
    parts: list[str] = []
    missing = sorted(expected_set - actual)
    extra = sorted(actual - expected_set)
    if missing:
        parts.append(f"缺少 {', '.join(missing)}")
    if extra:
        parts.append(f"多余 {', '.join(extra)}")
    raise ValueError(f"{name} 字段不符合约定：{'；'.join(parts)}")


def _parse_int(value: object, name: str, *, minimum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} 必须是整数：{value!r}")
    if minimum is not None and value < minimum:
        raise ValueError(f"{name} 必须是不小于 {minimum} 的整数：{value!r}")
    return value


def _parse_decimal_text(
    value: object,
    name: str,
    *,
    strictly_positive: bool = False,
    non_negative: bool = False,
) -> Decimal:
    if not isinstance(value, str):
        raise ValueError(f"{name} 必须是规范十进制字符串：{value!r}")
    try:
        parsed = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError(f"{name} 不是合法十进制数：{value!r}") from exc
    if not parsed.is_finite():
        raise ValueError(f"{name} 必须是有限十进制数：{value!r}")
    canonical = canonical_decimal(parsed, name=name)
    if canonical != value:
        raise ValueError(
            f"{name} 必须是规范十进制字符串（实际规范值 {canonical!r}）：{value!r}"
        )
    if strictly_positive and parsed <= 0:
        raise ValueError(f"{name} 必须为正数：{value!r}")
    if non_negative and parsed < 0:
        raise ValueError(f"{name} 不能为负数：{value!r}")
    return parsed


def _parse_date_text(value: object, name: str) -> date:
    if not isinstance(value, str):
        raise ValueError(f"{name} 必须是 YYYY-MM-DD 日期字符串：{value!r}")
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{name} 不是合法日期：{value!r}") from exc
    if parsed.isoformat() != value:
        raise ValueError(f"{name} 必须是 YYYY-MM-DD 格式：{value!r}")
    return parsed


def _parse_utc_datetime(value: object, name: str) -> datetime:
    if not isinstance(value, str):
        raise ValueError(f"{name} 必须是 UTC ISO 时间字符串：{value!r}")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{name} 不是合法时间：{value!r}") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{name} 必须带时区：{value!r}")
    normalized = parsed.astimezone(UTC)
    if format_utc_datetime(normalized, name=name) != value:
        raise ValueError(f"{name} 必须是规范化 UTC 时间字符串：{value!r}")
    return normalized


def _parse_parameter_value(
    spec: StrategyParameterSpec,
    value: object,
    name: str,
) -> int | Decimal:
    if spec.value_type is StrategyParameterType.INTEGER:
        return _parse_int(value, name)
    return _parse_decimal_text(value, name)


def _parameter_text(spec: StrategyParameterSpec, value: int | Decimal) -> str:
    if spec.value_type is StrategyParameterType.INTEGER:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"策略参数 {spec.name} 必须是整数：{value!r}")
        return str(value)
    if not isinstance(value, Decimal):
        raise ValueError(f"策略参数 {spec.name} 必须是十进制数：{value!r}")
    return canonical_decimal(value, name=spec.name)


def _serialize_parameters(
    parameters: Mapping[str, int | Decimal],
) -> dict[str, int | str]:
    return {
        name: serialize_parameter_value(parameters[name])
        for name in sorted(parameters)
    }


def _parse_combined_parameters(
    value: object,
    descriptor: StrategyDescriptor,
    name: str,
) -> dict[str, int | Decimal]:
    payload = _require_mapping(value, name)
    declared = {spec.name: spec for spec in descriptor.parameters}
    _require_keys(payload, tuple(sorted(declared)), name)
    return {
        parameter_name: _parse_parameter_value(
            declared[parameter_name],
            payload[parameter_name],
            f"{name}.{parameter_name}",
        )
        for parameter_name in sorted(declared)
    }


def _parse_conditions(payload_value: object) -> ExperimentConditions:
    payload = _require_mapping(payload_value, "conditions")
    _require_keys(payload, _CONDITION_KEYS, "conditions")
    instrument_key = _require_non_empty_str(
        payload["instrument_key"], "conditions.instrument_key"
    )
    initial_capital = _parse_decimal_text(
        payload["initial_capital"],
        "conditions.initial_capital",
        strictly_positive=True,
    )
    lookback_bars = _parse_int(
        payload["lookback_bars"], "conditions.lookback_bars", minimum=1
    )
    risk_free_rate_annual = _parse_decimal_text(
        payload["risk_free_rate_annual"],
        "conditions.risk_free_rate_annual",
        non_negative=True,
    )
    spec_payload = _require_mapping(
        payload["instrument_spec"], "conditions.instrument_spec"
    )
    _require_keys(
        spec_payload,
        (
            "instrument_key",
            "price_tick",
            "min_trade_unit",
            "slippage",
            "fee_per_unit",
            "sources",
        ),
        "conditions.instrument_spec",
    )
    spec_key = _require_non_empty_str(
        spec_payload["instrument_key"],
        "conditions.instrument_spec.instrument_key",
    )
    if spec_key != instrument_key:
        raise ValueError(
            "conditions.instrument_spec.instrument_key 与 conditions.instrument_key "
            f"不一致：{spec_key!r} != {instrument_key!r}"
        )
    price_tick = _parse_decimal_text(
        spec_payload["price_tick"],
        "conditions.instrument_spec.price_tick",
        strictly_positive=True,
    )
    min_trade_unit = _parse_int(
        spec_payload["min_trade_unit"],
        "conditions.instrument_spec.min_trade_unit",
        minimum=1,
    )
    slippage = _parse_decimal_text(
        spec_payload["slippage"],
        "conditions.instrument_spec.slippage",
        non_negative=True,
    )
    fee_per_unit = _parse_decimal_text(
        spec_payload["fee_per_unit"],
        "conditions.instrument_spec.fee_per_unit",
        non_negative=True,
    )
    sources = _require_mapping(
        spec_payload["sources"], "conditions.instrument_spec.sources"
    )
    _require_keys(
        sources,
        ("price_tick", "min_trade_unit", "slippage", "fee_per_unit"),
        "conditions.instrument_spec.sources",
    )

    def source_of(field_name: str) -> str:
        text = _require_non_empty_str(
            sources[field_name],
            f"conditions.instrument_spec.sources.{field_name}",
        )
        if text not in ("metadata", "preset"):
            raise ValueError(
                f"conditions.instrument_spec.sources.{field_name} 必须是 metadata "
                f"或 preset：{text!r}"
            )
        return text

    price_source = source_of("price_tick")
    lot_source = source_of("min_trade_unit")
    if source_of("slippage") != "preset" or source_of("fee_per_unit") != "preset":
        raise ValueError(
            "conditions.instrument_spec.sources 的 slippage / fee_per_unit 必须为 preset"
        )
    currency_value = payload["currency"]
    currency = (
        None
        if currency_value is None
        else _require_non_empty_str(currency_value, "conditions.currency")
    )
    metadata_tick = price_tick if price_source == "metadata" else None
    metadata_lot = min_trade_unit if lot_source == "metadata" else None
    metadata = (
        InstrumentMetadata(
            tick_size=metadata_tick,
            lot_size=metadata_lot,
            currency=currency,
        )
        if (
            metadata_tick is not None
            or metadata_lot is not None
            or currency is not None
        )
        else None
    )
    preset = InstrumentSpecPreset(
        price_tick=None if metadata_tick is not None else price_tick,
        min_trade_unit=None if metadata_lot is not None else min_trade_unit,
        slippage=slippage,
        fee_per_unit=fee_per_unit,
    )
    try:
        conditions = ExperimentConditions(
            instrument_key=instrument_key,
            initial_capital=initial_capital,
            lookback_bars=lookback_bars,
            risk_free_rate_annual=risk_free_rate_annual,
            spec_preset=preset,
            metadata=metadata,
        )
        rebuilt = conditions.to_payload()
    except ValueError as exc:
        raise ValueError(f"实验记录固定运行条件非法：{exc}") from exc
    if rebuilt != dict(payload):
        mismatched = sorted(
            key for key in rebuilt if rebuilt.get(key) != payload.get(key)
        )
        label = "、".join(mismatched) if mismatched else "字段"
        raise ValueError(
            "实验记录固定运行条件校验失败："
            f"{label} 与当前运行口径不一致或记录已损坏"
        )
    return conditions


def _parse_interval(payload_value: object, name: str) -> ExperimentInterval:
    payload = _require_mapping(payload_value, name)
    _require_keys(payload, _INTERVAL_KEYS, name)
    start_date = _parse_date_text(payload["start_date"], f"{name}.start_date")
    end_date = _parse_date_text(payload["end_date"], f"{name}.end_date")
    timezone = _require_non_empty_str(payload["timezone"], f"{name}.timezone")
    if timezone != RUN_TIMEZONE_NAME:
        raise ValueError(
            f"{name}.timezone 必须是 {RUN_TIMEZONE_NAME}：{timezone!r}"
        )
    first_session = _parse_utc_datetime(
        payload["first_session"], f"{name}.first_session"
    )
    last_session = _parse_utc_datetime(
        payload["last_session"], f"{name}.last_session"
    )
    session_count = _parse_int(
        payload["session_count"], f"{name}.session_count", minimum=1
    )
    try:
        interval = ExperimentInterval(
            start_date=start_date,
            end_date=end_date,
            first_session=first_session,
            last_session=last_session,
            session_count=session_count,
        )
    except ValueError as exc:
        raise ValueError(f"{name} 非法：{exc}") from exc
    if interval.to_payload() != dict(payload):
        raise ValueError(f"{name} 与规范格式不一致或已损坏")
    return interval


def _parse_serialized_parameter_value(
    value: object, name: str
) -> int | Decimal:
    if isinstance(value, bool):
        raise ValueError(
            f"{name} 必须是整数或规范十进制字符串：{value!r}"
        )
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        return _parse_decimal_text(value, name)
    raise ValueError(
        f"{name} 必须是整数或规范十进制字符串：{value!r}"
    )


def _parse_serialized_parameters(
    value: object, name: str
) -> dict[str, int | Decimal]:
    payload = _require_mapping(value, name)
    parsed: dict[str, int | Decimal] = {}
    for key in sorted(payload):
        if not isinstance(key, str) or not key.strip():
            raise ValueError(f"{name} 的参数名必须是非空字符串：{key!r}")
        parsed[key] = _parse_serialized_parameter_value(
            payload[key], f"{name}.{key}"
        )
    return parsed


def _parse_combination_issues(
    value: object, name: str
) -> tuple[ExperimentCombinationIssue, ...]:
    issues_payload = _require_list(value, name)
    issues: list[ExperimentCombinationIssue] = []
    for index, issue_value in enumerate(issues_payload):
        issue_name = f"{name}[{index}]"
        issue_payload = _require_mapping(issue_value, issue_name)
        _require_keys(issue_payload, ("field", "reason"), issue_name)
        issues.append(
            ExperimentCombinationIssue(
                field=_require_non_empty_str(
                    issue_payload["field"], f"{issue_name}.field"
                ),
                reason=_require_non_empty_str(
                    issue_payload["reason"], f"{issue_name}.reason"
                ),
            )
        )
    return tuple(issues)


def _parse_run_combination(
    payload_value: object, name: str
) -> ExperimentRunCombination:
    payload = _require_mapping(payload_value, name)
    _require_keys(payload, _RUN_COMBINATION_KEYS, name)
    ordinal = _parse_int(payload["ordinal"], f"{name}.ordinal", minimum=1)
    stage = _require_non_empty_str(payload["stage"], f"{name}.stage")
    if stage != STAGE_IN_SAMPLE:
        raise ValueError(f"{name}.stage 必须是 {STAGE_IN_SAMPLE}：{stage!r}")
    parameters = _parse_serialized_parameters(
        payload["parameters"], f"{name}.parameters"
    )
    status = _require_non_empty_str(payload["status"], f"{name}.status")
    if status not in RUN_STATUSES:
        raise ValueError(
            f"{name}.status 必须是 {', '.join(sorted(RUN_STATUSES))}："
            f"{status!r}"
        )
    issues = _parse_combination_issues(
        payload["issues"], f"{name}.issues"
    )
    run_id_value = payload["run_id"]
    run_id = (
        None
        if run_id_value is None
        else _require_non_empty_str(run_id_value, f"{name}.run_id")
    )
    snapshot_value = payload["data_snapshot_id"]
    snapshot_id = (
        None
        if snapshot_value is None
        else _require_non_empty_str(
            snapshot_value, f"{name}.data_snapshot_id"
        )
    )
    try:
        metrics = _normalize_metrics(payload["metrics"])
    except ValueError as exc:
        raise ValueError(f"{name}.metrics 非法：{exc}") from exc
    failure_value = payload["failure_reason"]
    failure_reason = (
        None
        if failure_value is None
        else _require_non_empty_str(
            failure_value, f"{name}.failure_reason"
        )
    )
    try:
        return ExperimentRunCombination(
            ordinal=ordinal,
            stage=stage,
            parameters=parameters,
            status=status,
            issues=issues,
            run_id=run_id,
            data_snapshot_id=snapshot_id,
            metrics=metrics,
            failure_reason=failure_reason,
        )
    except ValueError as exc:
        raise ValueError(f"{name} 非法：{exc}") from exc


def _parse_combination(
    payload_value: object,
    descriptor: StrategyDescriptor,
    *,
    valid: bool,
    name: str,
) -> ExperimentCombination:
    payload = _require_mapping(payload_value, name)
    expected = ("ordinal", "parameters") if valid else (
        "ordinal",
        "parameters",
        "issues",
    )
    _require_keys(payload, expected, name)
    ordinal = _parse_int(payload["ordinal"], f"{name}.ordinal", minimum=1)
    parameters = _parse_combined_parameters(
        payload["parameters"], descriptor, f"{name}.parameters"
    )
    issues: list[ExperimentCombinationIssue] = []
    if not valid:
        issues_payload = _require_list(payload["issues"], f"{name}.issues")
        if not issues_payload:
            raise ValueError(f"{name}.issues 必须至少包含一个无效原因")
        for index, issue_value in enumerate(issues_payload):
            issue_name = f"{name}.issues[{index}]"
            issue_payload = _require_mapping(issue_value, issue_name)
            _require_keys(issue_payload, ("field", "reason"), issue_name)
            issues.append(
                ExperimentCombinationIssue(
                    field=_require_non_empty_str(
                        issue_payload["field"], f"{issue_name}.field"
                    ),
                    reason=_require_non_empty_str(
                        issue_payload["reason"], f"{issue_name}.reason"
                    ),
                )
            )
    try:
        return ExperimentCombination(
            ordinal=ordinal,
            parameters=parameters,
            issues=tuple(issues),
        )
    except ValueError as exc:
        raise ValueError(f"{name} 非法：{exc}") from exc


def _combination_signature(
    combination: ExperimentCombination,
) -> tuple[int, dict[str, int | str], tuple[tuple[str, str], ...]]:
    return (
        combination.ordinal,
        _serialize_parameters(combination.parameters),
        tuple((issue.field, issue.reason) for issue in combination.issues),
    )


def _parse_duplicate_candidates(
    payload_value: object,
    descriptor: StrategyDescriptor,
    preview: ExperimentParameterPreview,
) -> tuple[ExperimentDuplicateCandidate, ...]:
    payload = _require_list(payload_value, "duplicate_candidates")
    declared = {spec.name: spec for spec in descriptor.parameters}
    duplicates: list[ExperimentDuplicateCandidate] = []
    seen: set[tuple[str, int | str]] = set()
    for index, item_value in enumerate(payload):
        item_name = f"duplicate_candidates[{index}]"
        item = _require_mapping(item_value, item_name)
        _require_keys(item, ("parameter", "value", "occurrences"), item_name)
        parameter = _require_non_empty_str(
            item["parameter"], f"{item_name}.parameter"
        )
        spec = declared.get(parameter)
        if spec is None:
            raise ValueError(
                f"{item_name}.parameter 引用了未声明参数：{parameter!r}"
            )
        value = _parse_parameter_value(spec, item["value"], f"{item_name}.value")
        occurrences = _parse_int(
            item["occurrences"], f"{item_name}.occurrences", minimum=2
        )
        key = (parameter, serialize_parameter_value(value))
        if key in seen:
            raise ValueError(f"{item_name} 与已有重复候选统计重复")
        seen.add(key)
        if value not in preview.candidate_values.get(parameter, ()):
            raise ValueError(
                f"{item_name} 的候选值不在规范化候选列表中："
                f"{parameter}={serialize_parameter_value(value)}"
            )
        duplicates.append(
            ExperimentDuplicateCandidate(
                parameter=parameter,
                value=value,
                occurrences=occurrences,
            )
        )
    return tuple(duplicates)


@dataclass(frozen=True, slots=True)
class LoadedExperimentPreview:
    """已通过一致性重算校验的不可变实验预览内容。"""

    experiment_id: str
    created_at: datetime
    strategy_id: str
    strategy_version: str
    conditions: ExperimentConditions
    in_sample: ExperimentInterval
    out_of_sample: ExperimentInterval
    target_metric: str
    sort_direction: str
    valid_combinations: tuple[ExperimentCombination, ...]
    invalid_combinations: tuple[ExperimentCombination, ...]

    def __post_init__(self) -> None:
        if (
            not isinstance(self.experiment_id, str)
            or _RECORD_ID_PATTERN.fullmatch(self.experiment_id) is None
        ):
            raise ValueError(
                "experiment_id 必须是 32 位小写十六进制 UUID："
                f"{self.experiment_id!r}"
            )
        _parse_utc_datetime(
            format_utc_datetime(self.created_at, name="created_at"),
            "created_at",
        )
        _require_non_empty_str(self.strategy_id, "strategy_id")
        _require_non_empty_str(self.strategy_version, "strategy_version")
        if not isinstance(self.conditions, ExperimentConditions):
            raise ValueError(
                f"conditions 必须是 ExperimentConditions：{self.conditions!r}"
            )
        if not isinstance(self.in_sample, ExperimentInterval):
            raise ValueError(
                f"in_sample 必须是 ExperimentInterval：{self.in_sample!r}"
            )
        if not isinstance(self.out_of_sample, ExperimentInterval):
            raise ValueError(
                f"out_of_sample 必须是 ExperimentInterval：{self.out_of_sample!r}"
            )
        if self.in_sample.last_session >= self.out_of_sample.first_session:
            raise ValueError(
                "样本内末会话必须严格早于样本外首会话："
                f"{self.in_sample.last_session.isoformat()} >= "
                f"{self.out_of_sample.first_session.isoformat()}"
            )
        validate_experiment_ranking(self.target_metric, self.sort_direction)
        valid = tuple(self.valid_combinations)
        invalid = tuple(self.invalid_combinations)
        for combination in valid:
            if not isinstance(combination, ExperimentCombination):
                raise ValueError(
                    "valid_combinations 必须全部是 ExperimentCombination："
                    f"{combination!r}"
                )
            if not combination.is_valid:
                raise ValueError("valid_combinations 不能包含无效组合")
        for combination in invalid:
            if not isinstance(combination, ExperimentCombination):
                raise ValueError(
                    "invalid_combinations 必须全部是 ExperimentCombination："
                    f"{combination!r}"
                )
            if combination.is_valid:
                raise ValueError("invalid_combinations 不能包含有效组合")
        if not valid:
            raise ValueError("实验预览记录没有有效组合，不能执行")
        all_combinations = (*valid, *invalid)
        ordinals = sorted(item.ordinal for item in all_combinations)
        if ordinals != list(range(1, len(all_combinations) + 1)):
            raise ValueError("实验预览组合序号必须连续覆盖 1..N 且不重复")
        object.__setattr__(self, "valid_combinations", valid)
        object.__setattr__(self, "invalid_combinations", invalid)

    @property
    def all_combinations(self) -> tuple[ExperimentCombination, ...]:
        """按预览序号升序返回全部有效与无效组合。"""
        return tuple(
            sorted(
                (*self.valid_combinations, *self.invalid_combinations),
                key=lambda item: item.ordinal,
            )
        )


def parse_experiment_preview_payload(
    payload_value: object,
    *,
    descriptor: StrategyDescriptor,
) -> LoadedExperimentPreview:
    """解析并重算校验一份已发布 ``experiment.json`` 内容。

    校验包含 schema / 版本、策略身份、固定运行条件、两个区间、排序配置，并用当前
    策略声明与固定回看窗口重新展开候选、核对组合序号、有效/无效划分与字段原因。
    不访问行情库或数据库，也不执行策略。
    """
    if not isinstance(descriptor, StrategyDescriptor):
        raise ValueError(f"descriptor 必须是 StrategyDescriptor：{descriptor!r}")
    payload = _require_mapping(payload_value, "实验预览记录")
    schema = payload.get("schema")
    if schema != EXPERIMENT_SCHEMA:
        raise ValueError(f"不支持的实验记录 schema：{schema!r}")
    schema_version = payload.get("schema_version")
    if isinstance(schema_version, bool) or not isinstance(schema_version, int):
        raise ValueError(
            f"实验记录 schema_version 必须是整数：{schema_version!r}"
        )
    if schema_version != EXPERIMENT_SCHEMA_VERSION:
        raise ValueError(
            f"不支持的实验记录 schema_version：{schema_version!r}"
            f"（当前仅支持 {EXPERIMENT_SCHEMA_VERSION}）"
        )
    _require_keys(payload, _PREVIEW_RECORD_KEYS, "实验预览记录")
    experiment_id = _require_non_empty_str(
        payload["experiment_id"], "experiment_id"
    )
    if _RECORD_ID_PATTERN.fullmatch(experiment_id) is None:
        raise ValueError(
            "experiment_id 必须是 32 位小写十六进制 UUID："
            f"{experiment_id!r}"
        )
    created_at = _parse_utc_datetime(payload["created_at"], "created_at")
    strategy = _require_mapping(payload["strategy"], "strategy")
    _require_keys(strategy, ("id", "version"), "strategy")
    strategy_id = _require_non_empty_str(strategy["id"], "strategy.id")
    strategy_version = _require_non_empty_str(
        strategy["version"], "strategy.version"
    )
    if (
        strategy_id != descriptor.strategy_id
        or strategy_version != descriptor.version
    ):
        raise ValueError(
            "实验记录策略身份与所选策略版本不一致："
            f"{strategy_id}@{strategy_version} != "
            f"{descriptor.strategy_id}@{descriptor.version}"
        )
    conditions = _parse_conditions(payload["conditions"])
    intervals = _require_mapping(payload["intervals"], "intervals")
    _require_keys(intervals, ("in_sample", "out_of_sample"), "intervals")
    in_sample = _parse_interval(intervals["in_sample"], "intervals.in_sample")
    out_of_sample = _parse_interval(
        intervals["out_of_sample"], "intervals.out_of_sample"
    )
    if in_sample.last_session >= out_of_sample.first_session:
        raise ValueError(
            "实验记录样本内末会话必须严格早于样本外首会话："
            f"{in_sample.last_session.isoformat()} >= "
            f"{out_of_sample.first_session.isoformat()}"
        )
    ranking = _require_mapping(payload["ranking"], "ranking")
    _require_keys(ranking, ("target_metric", "sort_direction"), "ranking")
    target_metric = _require_non_empty_str(
        ranking["target_metric"], "ranking.target_metric"
    )
    sort_direction = _require_non_empty_str(
        ranking["sort_direction"], "ranking.sort_direction"
    )
    target_metric, sort_direction = validate_experiment_ranking(
        target_metric, sort_direction
    )

    declared = {spec.name: spec for spec in descriptor.parameters}
    candidates_payload = _require_mapping(
        payload["parameter_candidates"], "parameter_candidates"
    )
    _require_keys(
        candidates_payload, tuple(sorted(declared)), "parameter_candidates"
    )
    raw_candidates: dict[str, list[str]] = {}
    for name in sorted(declared):
        spec = declared[name]
        values_payload = _require_list(
            candidates_payload[name], f"parameter_candidates.{name}"
        )
        if not values_payload:
            raise ValueError(f"parameter_candidates.{name} 不能为空")
        texts: list[str] = []
        for index, item in enumerate(values_payload):
            value = _parse_parameter_value(
                spec, item, f"parameter_candidates.{name}[{index}]"
            )
            texts.append(_parameter_text(spec, value))
        raw_candidates[name] = texts
    try:
        recomputed = build_parameter_preview(
            descriptor,
            raw_candidates,
            lookback_bars=conditions.lookback_bars,
        )
    except ValueError as exc:
        raise ValueError(f"实验记录参数候选校验失败：{exc}") from exc
    expected_candidates = {
        name: [
            serialize_parameter_value(value)
            for value in recomputed.candidate_values[name]
        ]
        for name in sorted(recomputed.candidate_values)
    }
    actual_candidates = {
        name: list(candidates_payload[name]) for name in sorted(candidates_payload)
    }
    if actual_candidates != expected_candidates:
        raise ValueError(
            "实验记录参数候选与规范化排序/去重结果不一致或已损坏"
        )
    duplicates = _parse_duplicate_candidates(
        payload["duplicate_candidates"], descriptor, recomputed
    )

    preview_payload = _require_mapping(payload["preview"], "preview")
    _require_keys(
        preview_payload,
        (
            "total_combinations_before_dedup",
            "total_combinations",
            "valid_count",
            "invalid_count",
            "valid_combinations",
            "invalid_combinations",
        ),
        "preview",
    )
    total_before = _parse_int(
        preview_payload["total_combinations_before_dedup"],
        "preview.total_combinations_before_dedup",
        minimum=1,
    )
    total_combinations = _parse_int(
        preview_payload["total_combinations"],
        "preview.total_combinations",
        minimum=1,
    )
    valid_count = _parse_int(
        preview_payload["valid_count"], "preview.valid_count", minimum=0
    )
    invalid_count = _parse_int(
        preview_payload["invalid_count"], "preview.invalid_count", minimum=0
    )
    valid_payload = _require_list(
        preview_payload["valid_combinations"], "preview.valid_combinations"
    )
    invalid_payload = _require_list(
        preview_payload["invalid_combinations"], "preview.invalid_combinations"
    )
    if valid_count != len(valid_payload) or invalid_count != len(invalid_payload):
        raise ValueError("实验预览有效/无效组合计数与明细数量不一致")
    if total_combinations != valid_count + invalid_count:
        raise ValueError("实验预览组合总数与有效/无效数量不一致")
    if valid_count < 1:
        raise ValueError("实验预览记录没有有效组合，不能执行")
    valid_combinations = tuple(
        _parse_combination(
            item,
            descriptor,
            valid=True,
            name=f"preview.valid_combinations[{index}]",
        )
        for index, item in enumerate(valid_payload)
    )
    invalid_combinations = tuple(
        _parse_combination(
            item,
            descriptor,
            valid=False,
            name=f"preview.invalid_combinations[{index}]",
        )
        for index, item in enumerate(invalid_payload)
    )
    raw_counts = {
        name: len(values)
        for name, values in recomputed.candidate_values.items()
    }
    for duplicate in duplicates:
        raw_counts[duplicate.parameter] += duplicate.occurrences - 1
    expected_before = 1
    for count in raw_counts.values():
        expected_before *= count
    if total_before != expected_before:
        raise ValueError(
            "实验预览去重前组合总数与候选/重复统计不一致或已损坏："
            f"{total_before} != {expected_before}"
        )
    if tuple(
        _combination_signature(item) for item in valid_combinations
    ) != tuple(_combination_signature(item) for item in recomputed.valid_combinations):
        raise ValueError(
            "实验记录有效组合与策略声明、约束或固定回看窗口重算结果不一致或已损坏"
        )
    if tuple(
        _combination_signature(item) for item in invalid_combinations
    ) != tuple(
        _combination_signature(item) for item in recomputed.invalid_combinations
    ):
        raise ValueError(
            "实验记录无效组合与策略声明、约束或固定回看窗口重算结果不一致或已损坏"
        )
    all_ordinals = sorted(
        item.ordinal for item in (*valid_combinations, *invalid_combinations)
    )
    if all_ordinals != list(range(1, total_combinations + 1)):
        raise ValueError("实验预览组合序号必须连续覆盖 1..N 且不重复")
    return LoadedExperimentPreview(
        experiment_id=experiment_id,
        created_at=created_at,
        strategy_id=strategy_id,
        strategy_version=strategy_version,
        conditions=conditions,
        in_sample=in_sample,
        out_of_sample=out_of_sample,
        target_metric=target_metric,
        sort_direction=sort_direction,
        valid_combinations=valid_combinations,
        invalid_combinations=invalid_combinations,
    )


def _normalize_metrics(value: object) -> dict[str, Any] | None:
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise ValueError(f"metrics 必须是映射或 None：{value!r}")
    plain: dict[str, Any] = {}
    for key, item in value.items():
        if not isinstance(key, str):
            raise ValueError(f"metrics 键必须是字符串：{key!r}")
        plain[key] = item
    try:
        json.dumps(plain, ensure_ascii=False, sort_keys=True, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"metrics 必须可序列化为 JSON 且不能包含非有限数：{exc}"
        ) from exc
    return plain


@dataclass(frozen=True, slots=True)
class ExperimentRunCombination:
    """批量执行清单中的一个组合及其阶段状态。"""

    ordinal: int
    stage: str
    parameters: Mapping[str, int | Decimal]
    status: str
    issues: tuple[ExperimentCombinationIssue, ...] = ()
    run_id: str | None = None
    data_snapshot_id: str | None = None
    metrics: Mapping[str, Any] | None = None
    failure_reason: str | None = None

    def __post_init__(self) -> None:
        if self.stage != STAGE_IN_SAMPLE:
            raise ValueError(
                f"stage 必须是 {STAGE_IN_SAMPLE}：{self.stage!r}"
            )
        raw_issues = tuple(self.issues)
        validated = ExperimentCombination(
            ordinal=self.ordinal,
            parameters=self.parameters,
            issues=raw_issues,
        )
        object.__setattr__(self, "parameters", validated.parameters)
        object.__setattr__(self, "issues", validated.issues)
        if self.status not in RUN_STATUSES:
            raise ValueError(
                f"status 必须是 {', '.join(sorted(RUN_STATUSES))}：{self.status!r}"
            )
        run_id = (
            None
            if self.run_id is None
            else _require_non_empty_str(self.run_id, "run_id")
        )
        snapshot_id = (
            None
            if self.data_snapshot_id is None
            else _require_non_empty_str(
                self.data_snapshot_id, "data_snapshot_id"
            )
        )
        failure_reason = (
            None
            if self.failure_reason is None
            else _require_non_empty_str(self.failure_reason, "failure_reason")
        )
        metrics = _normalize_metrics(self.metrics)
        if self.status == RUN_STATUS_COMPLETED:
            if validated.issues:
                raise ValueError("已完成组合不能包含无效原因 issues")
            if run_id is None or snapshot_id is None or metrics is None:
                raise ValueError(
                    "已完成组合必须提供 run_id、data_snapshot_id 与 metrics"
                )
            if failure_reason is not None:
                raise ValueError("已完成组合不能包含 failure_reason")
        elif self.status == RUN_STATUS_FAILED:
            if validated.issues:
                raise ValueError("失败组合不能包含无效原因 issues")
            if failure_reason is None:
                raise ValueError("失败组合必须提供 failure_reason")
            if run_id is not None or snapshot_id is not None or metrics is not None:
                raise ValueError(
                    "失败组合不应包含 run_id、data_snapshot_id 或 metrics"
                )
        else:
            if not validated.issues:
                raise ValueError("未执行组合必须保留预览无效原因 issues")
            if (
                run_id is not None
                or snapshot_id is not None
                or metrics is not None
                or failure_reason is not None
            ):
                raise ValueError(
                    "未执行组合不应包含运行标识、快照、指标或失败原因"
                )
        object.__setattr__(self, "run_id", run_id)
        object.__setattr__(self, "data_snapshot_id", snapshot_id)
        object.__setattr__(self, "failure_reason", failure_reason)
        object.__setattr__(self, "metrics", metrics)

    def to_payload(self) -> dict[str, Any]:
        return {
            "ordinal": self.ordinal,
            "stage": self.stage,
            "parameters": _serialize_parameters(self.parameters),
            "status": self.status,
            "issues": [issue.to_payload() for issue in self.issues],
            "run_id": self.run_id,
            "data_snapshot_id": self.data_snapshot_id,
            "metrics": None if self.metrics is None else dict(self.metrics),
            "failure_reason": self.failure_reason,
        }


@dataclass(frozen=True, slots=True)
class ExperimentRunRecord:
    """一次样本内批量执行的不可变独立记录。"""

    experiment_run_id: str
    created_at: datetime
    preview_experiment_id: str
    stage: str
    strategy_id: str
    strategy_version: str
    conditions: ExperimentConditions
    interval: ExperimentInterval
    target_metric: str
    sort_direction: str
    combinations: tuple[ExperimentRunCombination, ...]
    schema_version: int = EXPERIMENT_RUN_SCHEMA_VERSION

    def __post_init__(self) -> None:
        if (
            not isinstance(self.experiment_run_id, str)
            or _RECORD_ID_PATTERN.fullmatch(self.experiment_run_id) is None
        ):
            raise ValueError(
                "experiment_run_id 必须是 32 位小写十六进制 UUID："
                f"{self.experiment_run_id!r}"
            )
        if (
            not isinstance(self.preview_experiment_id, str)
            or _RECORD_ID_PATTERN.fullmatch(self.preview_experiment_id) is None
        ):
            raise ValueError(
                "preview_experiment_id 必须是 32 位小写十六进制 UUID："
                f"{self.preview_experiment_id!r}"
            )
        if (
            not isinstance(self.created_at, datetime)
            or self.created_at.tzinfo is None
            or self.created_at.utcoffset() is None
        ):
            raise ValueError(
                f"created_at 必须是带时区的 datetime：{self.created_at!r}"
            )
        if self.stage != STAGE_IN_SAMPLE:
            raise ValueError(
                f"stage 必须是 {STAGE_IN_SAMPLE}：{self.stage!r}"
            )
        _require_non_empty_str(self.strategy_id, "strategy_id")
        _require_non_empty_str(self.strategy_version, "strategy_version")
        if not isinstance(self.conditions, ExperimentConditions):
            raise ValueError(
                f"conditions 必须是 ExperimentConditions：{self.conditions!r}"
            )
        if not isinstance(self.interval, ExperimentInterval):
            raise ValueError(
                f"interval 必须是 ExperimentInterval：{self.interval!r}"
            )
        validate_experiment_ranking(self.target_metric, self.sort_direction)
        combinations = tuple(self.combinations)
        if not combinations:
            raise ValueError("combinations 不能为空")
        for combination in combinations:
            if not isinstance(combination, ExperimentRunCombination):
                raise ValueError(
                    "combinations 必须全部是 ExperimentRunCombination："
                    f"{combination!r}"
                )
            if combination.stage != self.stage:
                raise ValueError(
                    "组合 stage 必须与运行记录 stage 一致："
                    f"{combination.stage!r} != {self.stage!r}"
                )
        ordinals = [combination.ordinal for combination in combinations]
        if ordinals != list(range(1, len(combinations) + 1)):
            raise ValueError("运行记录组合必须按序号 1..N 升序且连续不重复")
        if (
            isinstance(self.schema_version, bool)
            or not isinstance(self.schema_version, int)
            or self.schema_version != EXPERIMENT_RUN_SCHEMA_VERSION
        ):
            raise ValueError(
                "schema_version 必须是当前运行记录版本 "
                f"{EXPERIMENT_RUN_SCHEMA_VERSION}：{self.schema_version!r}"
            )
        object.__setattr__(self, "combinations", combinations)
        object.__setattr__(
            self, "created_at", self.created_at.astimezone(UTC)
        )

    def to_payload(self) -> dict[str, Any]:
        completed = sum(
            1
            for item in self.combinations
            if item.status == RUN_STATUS_COMPLETED
        )
        failed = sum(
            1 for item in self.combinations if item.status == RUN_STATUS_FAILED
        )
        not_executed = sum(
            1
            for item in self.combinations
            if item.status == RUN_STATUS_NOT_EXECUTED
        )
        return {
            "schema": EXPERIMENT_RUN_SCHEMA,
            "schema_version": self.schema_version,
            "experiment_run_id": self.experiment_run_id,
            "created_at": format_utc_datetime(
                self.created_at, name="created_at"
            ),
            "stage": self.stage,
            "preview_experiment_id": self.preview_experiment_id,
            "strategy": {
                "id": self.strategy_id,
                "version": self.strategy_version,
            },
            "conditions": self.conditions.to_payload(),
            "interval": self.interval.to_payload(),
            "ranking": {
                "target_metric": self.target_metric,
                "sort_direction": self.sort_direction,
            },
            "combinations": [item.to_payload() for item in self.combinations],
            "summary": {
                "total_combinations": len(self.combinations),
                "completed_count": completed,
                "failed_count": failed,
                "not_executed_count": not_executed,
            },
        }


def parse_experiment_run_payload(
    payload_value: object,
) -> ExperimentRunRecord:
    """解析并严格校验一份已发布 ``experiment-run.json`` 内容。

    只校验记录自身的 schema / 版本、字段完整性、标识格式、组合状态互斥约束与汇总
    计数，并核对往返规范化后与原文一致；不读取结果包、不访问行情库或数据库。
    """
    payload = _require_mapping(payload_value, "实验运行记录")
    schema = payload.get("schema")
    if schema != EXPERIMENT_RUN_SCHEMA:
        raise ValueError(f"不支持的实验运行记录 schema：{schema!r}")
    schema_version = payload.get("schema_version")
    if isinstance(schema_version, bool) or not isinstance(schema_version, int):
        raise ValueError(
            f"实验运行记录 schema_version 必须是整数：{schema_version!r}"
        )
    if schema_version != EXPERIMENT_RUN_SCHEMA_VERSION:
        raise ValueError(
            f"不支持的实验运行记录 schema_version：{schema_version!r}"
            f"（当前仅支持 {EXPERIMENT_RUN_SCHEMA_VERSION}）"
        )
    _require_keys(payload, _RUN_RECORD_KEYS, "实验运行记录")
    experiment_run_id = _require_non_empty_str(
        payload["experiment_run_id"], "experiment_run_id"
    )
    if _RECORD_ID_PATTERN.fullmatch(experiment_run_id) is None:
        raise ValueError(
            "experiment_run_id 必须是 32 位小写十六进制 UUID："
            f"{experiment_run_id!r}"
        )
    preview_experiment_id = _require_non_empty_str(
        payload["preview_experiment_id"], "preview_experiment_id"
    )
    if _RECORD_ID_PATTERN.fullmatch(preview_experiment_id) is None:
        raise ValueError(
            "preview_experiment_id 必须是 32 位小写十六进制 UUID："
            f"{preview_experiment_id!r}"
        )
    created_at = _parse_utc_datetime(payload["created_at"], "created_at")
    stage = _require_non_empty_str(payload["stage"], "stage")
    if stage != STAGE_IN_SAMPLE:
        raise ValueError(f"stage 必须是 {STAGE_IN_SAMPLE}：{stage!r}")
    strategy = _require_mapping(payload["strategy"], "strategy")
    _require_keys(strategy, ("id", "version"), "strategy")
    strategy_id = _require_non_empty_str(strategy["id"], "strategy.id")
    strategy_version = _require_non_empty_str(
        strategy["version"], "strategy.version"
    )
    conditions = _parse_conditions(payload["conditions"])
    interval = _parse_interval(payload["interval"], "interval")
    ranking = _require_mapping(payload["ranking"], "ranking")
    _require_keys(
        ranking, ("target_metric", "sort_direction"), "ranking"
    )
    target_metric = _require_non_empty_str(
        ranking["target_metric"], "ranking.target_metric"
    )
    sort_direction = _require_non_empty_str(
        ranking["sort_direction"], "ranking.sort_direction"
    )
    try:
        target_metric, sort_direction = validate_experiment_ranking(
            target_metric, sort_direction
        )
    except ValueError as exc:
        raise ValueError(f"实验运行记录排序配置非法：{exc}") from exc
    combinations_payload = _require_list(
        payload["combinations"], "combinations"
    )
    if not combinations_payload:
        raise ValueError("实验运行记录 combinations 不能为空")
    combinations = tuple(
        _parse_run_combination(item, f"combinations[{index}]")
        for index, item in enumerate(combinations_payload)
    )
    parameter_name_sets = {
        tuple(sorted(item.parameters)) for item in combinations
    }
    if len(parameter_name_sets) != 1:
        raise ValueError(
            "实验运行记录各组合的参数集合必须一致或已损坏"
        )
    summary = _require_mapping(payload["summary"], "summary")
    _require_keys(summary, _RUN_SUMMARY_KEYS, "summary")
    expected_counts = {
        "total_combinations": len(combinations),
        "completed_count": sum(
            1
            for item in combinations
            if item.status == RUN_STATUS_COMPLETED
        ),
        "failed_count": sum(
            1
            for item in combinations
            if item.status == RUN_STATUS_FAILED
        ),
        "not_executed_count": sum(
            1
            for item in combinations
            if item.status == RUN_STATUS_NOT_EXECUTED
        ),
    }
    for key in _RUN_SUMMARY_KEYS:
        actual = _parse_int(
            summary[key], f"summary.{key}", minimum=0
        )
        if actual != expected_counts[key]:
            raise ValueError(
                f"实验运行记录 summary.{key} 与组合状态计数不一致："
                f"{actual} != {expected_counts[key]}"
            )
    try:
        record = ExperimentRunRecord(
            experiment_run_id=experiment_run_id,
            created_at=created_at,
            preview_experiment_id=preview_experiment_id,
            stage=stage,
            strategy_id=strategy_id,
            strategy_version=strategy_version,
            conditions=conditions,
            interval=interval,
            target_metric=target_metric,
            sort_direction=sort_direction,
            combinations=combinations,
            schema_version=schema_version,
        )
    except ValueError as exc:
        raise ValueError(f"实验运行记录非法：{exc}") from exc
    if record.to_payload() != dict(payload):
        raise ValueError("实验运行记录与规范格式不一致或已损坏")
    return record


def build_experiment_run_record(
    *,
    preview: LoadedExperimentPreview,
    combinations: Sequence[ExperimentRunCombination],
    experiment_run_id: str | None = None,
    created_at: datetime | None = None,
) -> ExperimentRunRecord:
    """核对实际运行清单与预览组合完全一致后组装不可变运行记录。"""
    if not isinstance(preview, LoadedExperimentPreview):
        raise ValueError(
            f"preview 必须是 LoadedExperimentPreview：{preview!r}"
        )
    supplied = tuple(combinations)
    planned = preview.all_combinations
    if len(supplied) != len(planned):
        raise ValueError(
            "实际运行清单数量与预览组合不一致："
            f"{len(supplied)} != {len(planned)}"
        )
    for item, expected in zip(supplied, planned, strict=True):
        if not isinstance(item, ExperimentRunCombination):
            raise ValueError(
                "实际运行清单必须全部是 ExperimentRunCombination："
                f"{item!r}"
            )
        if item.ordinal != expected.ordinal:
            raise ValueError(
                "实际运行清单序号与预览顺序不一致："
                f"{item.ordinal} != {expected.ordinal}"
            )
        if _serialize_parameters(item.parameters) != _serialize_parameters(
            expected.parameters
        ):
            raise ValueError(
                f"实际运行清单第 {item.ordinal} 组参数与预览记录不一致"
            )
        if not expected.is_valid:
            if (
                item.status != RUN_STATUS_NOT_EXECUTED
                or item.issues != expected.issues
            ):
                raise ValueError(
                    f"预览无效组合 {item.ordinal} 必须原样保留原因并标记为"
                    f" {RUN_STATUS_NOT_EXECUTED}"
                )
        elif item.status == RUN_STATUS_NOT_EXECUTED:
            raise ValueError(
                f"预览有效组合 {item.ordinal} 不得标记为未执行"
            )
    resolved_id = (
        uuid.uuid4().hex if experiment_run_id is None else experiment_run_id
    )
    resolved_at = datetime.now(UTC) if created_at is None else created_at
    return ExperimentRunRecord(
        experiment_run_id=resolved_id,
        created_at=resolved_at,
        preview_experiment_id=preview.experiment_id,
        stage=STAGE_IN_SAMPLE,
        strategy_id=preview.strategy_id,
        strategy_version=preview.strategy_version,
        conditions=preview.conditions,
        interval=preview.in_sample,
        target_metric=preview.target_metric,
        sort_direction=preview.sort_direction,
        combinations=supplied,
    )


def _normalize_output_root(output_root: Path | str) -> Path:
    if isinstance(output_root, str):
        if not output_root.strip():
            raise ValueError("output_root 不能为空")
        root = Path(output_root)
    elif isinstance(output_root, Path):
        root = output_root
    else:
        raise ValueError(
            f"output_root 必须是 Path 或字符串：{output_root!r}"
        )
    if root.exists() and not root.is_dir():
        raise NotADirectoryError(f"结果根路径不是目录：{root}")
    return root


def _validate_in_sample_reference_calendar(
    store: MarketStore, interval: ExperimentInterval
) -> None:
    query_start, query_end = local_date_query_bounds(
        interval.start_date, interval.end_date
    )
    try:
        calendar = load_reference_calendar(store, query_start, query_end)
        resolved = resolve_date_range(
            calendar, interval.start_date, interval.end_date
        )
    except ValueError as exc:
        raise ValueError(f"样本内参考交易日历校验失败：{exc}") from exc
    actual = ExperimentInterval(
        start_date=interval.start_date,
        end_date=interval.end_date,
        first_session=resolved.sessions[0],
        last_session=resolved.sessions[-1],
        session_count=len(resolved.sessions),
    )
    if actual != interval:
        raise ValueError(
            "样本内参考交易日历与实验预览记录不一致或行情已变化："
            f"实际 {actual.session_count} 个会话，"
            f"{actual.first_session.isoformat()}..{actual.last_session.isoformat()}"
        )


def _verify_run_context(
    context: RunContext, interval: ExperimentInterval
) -> None:
    if not isinstance(context, RunContext):
        raise ValueError(f"运行上下文类型非法：{context!r}")
    if context.start_date != interval.start_date or context.end_date != interval.end_date:
        raise ValueError(
            "运行上下文请求区间与预览样本内区间不一致："
            f"{context.start_date.isoformat()}..{context.end_date.isoformat()} != "
            f"{interval.start_date.isoformat()}..{interval.end_date.isoformat()}"
        )
    if (
        context.session_count != interval.session_count
        or context.first_session != interval.first_session
        or context.last_session != interval.last_session
    ):
        raise ValueError(
            "运行上下文实际会话与预览样本内区间不一致："
            f"{context.session_count} 个会话，"
            f"{context.first_session.isoformat()}..{context.last_session.isoformat()}"
        )


def _parse_metrics_payload(value: object) -> dict[str, Any]:
    if not isinstance(value, str):
        raise ValueError("结果包 metrics.json 内容必须是字符串")
    try:
        payload = json.loads(value)
    except ValueError as exc:
        raise ValueError(f"结果包 metrics.json 不是合法 JSON：{exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError("结果包 metrics.json 顶层必须是对象")
    return cast(dict[str, Any], payload)


def _failure_reason(exc: Exception) -> str:
    message = str(exc).strip()
    return message or type(exc).__name__


def _execute_combination(
    store: MarketStore,
    selection: StrategySelection,
    preview: LoadedExperimentPreview,
    combination: ExperimentCombination,
    output_root: Path,
    *,
    expected_snapshot_id: str | None = None,
) -> ExperimentRunCombination:
    try:
        conditions = preview.conditions
        resolved_strategy = selection.build(
            instrument_key=conditions.instrument_key,
            price_tick=conditions.resolved_spec.spec.price_tick,
            parameters=dict(combination.parameters),
        )
        run_input = RunInput(
            instrument_key=conditions.instrument_key,
            start_date=preview.in_sample.start_date,
            end_date=preview.in_sample.end_date,
            initial_capital=conditions.initial_capital,
            lookback_bars=conditions.lookback_bars,
            risk_free_rate_annual=conditions.risk_free_rate_annual,
            spec_preset=conditions.spec_preset,
            policy=resolved_strategy.policy,
            strategy_id=preview.strategy_id,
            strategy_version=preview.strategy_version,
            strategy_parameters=resolved_strategy.parameters,
            metadata=conditions.metadata,
        )
        result = run_daily_backtest(store, run_input)
        _verify_run_context(result.context, preview.in_sample)
        if (
            expected_snapshot_id is not None
            and result.context.data_snapshot_id != expected_snapshot_id
        ):
            raise ValueError(
                "重试行情快照与已完成组合不一致："
                f"{result.context.data_snapshot_id} != "
                f"{expected_snapshot_id}；已停止，不发布结果包"
            )
        package = build_result_package(result)
        metrics_payload = _parse_metrics_payload(
            package.files[METRICS_FILENAME]
        )
        publish_result_package(package, output_root)
    except Exception as exc:  # 单组失败隔离：保留原因并继续其他组合
        return ExperimentRunCombination(
            ordinal=combination.ordinal,
            stage=STAGE_IN_SAMPLE,
            parameters=combination.parameters,
            status=RUN_STATUS_FAILED,
            failure_reason=_failure_reason(exc),
        )
    return ExperimentRunCombination(
        ordinal=combination.ordinal,
        stage=STAGE_IN_SAMPLE,
        parameters=combination.parameters,
        status=RUN_STATUS_COMPLETED,
        run_id=package.run_id,
        data_snapshot_id=result.context.data_snapshot_id,
        metrics=metrics_payload,
    )


def execute_in_sample_combinations(
    store: MarketStore,
    selection: StrategySelection,
    preview: LoadedExperimentPreview,
    output_root: Path | str,
) -> tuple[ExperimentRunCombination, ...]:
    """按预览顺序执行样本内有效组合；无效组合保留原因且不运行。

    每个有效组合独立构建策略实例、运行上下文与结果包，并复用单标的日线运行、
    归属校验与原子发布规则；单组失败只记录原因，不覆盖或丢弃其他组合结果。
    执行前仅校验样本内参考日历，不读取样本外参考日历或价格。

    :raises ValueError: 输入类型/策略版本/区间或样本内参考日历非法
    :raises OSError: 结果根目录非法
    """
    if not isinstance(store, MarketStore):
        raise ValueError(f"store 必须是 MarketStore：{store!r}")
    if not isinstance(selection, StrategySelection):
        raise ValueError(f"selection 必须是 StrategySelection：{selection!r}")
    if not isinstance(preview, LoadedExperimentPreview):
        raise ValueError(
            f"preview 必须是 LoadedExperimentPreview：{preview!r}"
        )
    if (
        selection.strategy_id != preview.strategy_id
        or selection.version != preview.strategy_version
    ):
        raise ValueError(
            "策略选择与实验预览记录不一致："
            f"{selection.strategy_id}@{selection.version} != "
            f"{preview.strategy_id}@{preview.strategy_version}"
        )
    if selection.descriptor.interval is not Interval.DAILY:
        raise ValueError(
            f"策略 {selection.strategy_id} 版本 {selection.version} 的适用周期是 "
            f"{selection.descriptor.interval.value}，样本内批量执行仅支持日线"
        )
    root = _normalize_output_root(output_root)
    _validate_in_sample_reference_calendar(store, preview.in_sample)
    combinations: list[ExperimentRunCombination] = []
    for planned in preview.all_combinations:
        if not planned.is_valid:
            combinations.append(
                ExperimentRunCombination(
                    ordinal=planned.ordinal,
                    stage=STAGE_IN_SAMPLE,
                    parameters=planned.parameters,
                    status=RUN_STATUS_NOT_EXECUTED,
                    issues=planned.issues,
                )
            )
            continue
        combinations.append(
            _execute_combination(store, selection, preview, planned, root)
        )
    return tuple(combinations)
