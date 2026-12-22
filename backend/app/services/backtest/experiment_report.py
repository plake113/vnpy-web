"""样本内与样本外分段报告（issue #95）。

报告只读关联一份已发布冻结记录、其引用的样本内运行记录与结果包，以及所有引用
该冻结记录的样本外验证尝试；不访问行情库、数据库，不构建或执行策略，也不改写
任何已有实验记录或结果包：

- 样本内段保留冻结所依据的显式选择（组合序号、名次、选择依据）、参数、区间、
  运行标识、行情快照与完整指标；同时保留该批运行中其他组合的失败 / 未执行状态与
  原因，不把它们混同为成功结果；
- 样本外段逐次列出引用该冻结记录的全部不可变尝试记录；区分未运行、失败、成功但
  零交易与有交易结果，成功尝试只结合唯一已发布结果包展示原指标与单位，失败或
  未运行时不编造指标；
- 每段独立展示请求与实际区间、首末会话、会话数与参数；不计算跨区间同条件差值、
  不拼接连续资金曲线，也不作通过或淘汰判断；
- 指标值、单位、真实零值、无定义原因与短样本标记均取自记录和结果包原样；
  来源缺失、重复、损坏或不一致时明确拒绝，不静默删除或修正。
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

from app.services.backtest.experiment import (
    ExperimentCombinationIssue,
    ExperimentConditions,
    ExperimentInterval,
    serialize_parameter_value,
)
from app.services.backtest.experiment_freeze import (
    ExperimentFreezeRecord,
    parse_experiment_freeze_payload,
)
from app.services.backtest.experiment_out_of_sample import (
    ExperimentOutOfSampleRunRecord,
    parse_experiment_out_of_sample_run_payload,
)
from app.services.backtest.experiment_rank import (
    _MISSING,
    _diff_paths,
    _directory_name_matches_run_id,
    _extract_target_metric,
    _json_equal,
    _metrics_diff_summary,
    _normalize_output_root,
    _peek_manifest,
    _render_value,
    _strict_equal,
    _validate_safe_package_directory,
    _visible_result_directories,
    rank_experiment_run,
)
from app.services.backtest.experiment_run import (
    RUN_STATUS_COMPLETED,
    RUN_STATUS_FAILED,
    RUN_STATUS_NOT_EXECUTED,
    ExperimentRunCombination,
    ExperimentRunRecord,
    parse_experiment_run_payload,
)
from app.services.backtest.experiment_store import (
    EXPERIMENT_OUT_OF_SAMPLE_RUN_FILENAME,
    find_experiment_freeze,
    find_experiment_run,
)
from app.services.backtest.metrics import METRIC_UNITS, SHORT_SAMPLE_KEY
from app.services.backtest.package import RESULT_SCHEMA_VERSION
from app.services.backtest.view import ResultView, load_result_view

__all__ = [
    "REPORT_STATUS_COMPLETED_NO_TRADES",
    "REPORT_STATUS_COMPLETED_WITH_TRADES",
    "REPORT_STATUS_FAILED",
    "REPORT_STATUS_NOT_EXECUTED",
    "REPORT_STATUS_NOT_RUN",
    "ExperimentReport",
    "InSampleCombinationReport",
    "InSampleSegmentReport",
    "OutOfSampleAttemptReport",
    "OutOfSampleSegmentReport",
    "ReportMetric",
    "ReportResult",
    "ReportShortSample",
    "build_experiment_report",
    "load_experiment_report",
]

#: 已完成且产生至少一笔平仓交易。
REPORT_STATUS_COMPLETED_WITH_TRADES = "completed_with_trades"
#: 已完成且平仓交易数为 0（仍是成功运行，不是失败或未执行）。
REPORT_STATUS_COMPLETED_NO_TRADES = "completed_no_trades"
#: 运行期失败，只保留失败原因，不保留结果引用或指标。
REPORT_STATUS_FAILED = "failed"
#: 预览判定无效而未执行，只保留字段原因。
REPORT_STATUS_NOT_EXECUTED = "not_executed"
#: 尚无样本外验证尝试记录。
REPORT_STATUS_NOT_RUN = "not_run"


@dataclass(frozen=True, slots=True)
class ReportMetric:
    """一项指标的原始值或 null、单位与无定义原因。"""

    name: str
    value: object
    unit: str | None
    unavailable_reason: str | None = None

    @property
    def defined(self) -> bool:
        return self.value is not None


@dataclass(frozen=True, slots=True)
class ReportShortSample:
    """结果包记录的短样本标记；缺失时明确标为未记录。"""

    recorded: bool
    is_short_sample: bool | None
    elapsed_days: str | None
    threshold_days: int | None
    reason: str | None


@dataclass(frozen=True, slots=True)
class ReportResult:
    """一份已完成结果包的分段展示内容。"""

    status: str
    run_id: str
    data_snapshot_id: str
    package_directory: Path
    trade_count: int
    short_sample: ReportShortSample
    metrics: tuple[ReportMetric, ...]
    target_metric: ReportMetric


@dataclass(frozen=True, slots=True)
class InSampleCombinationReport:
    """样本内批量执行中一个组合的状态摘要。"""

    ordinal: int
    parameters: Mapping[str, int | Decimal]
    status: str
    selected: bool
    run_id: str | None = None
    data_snapshot_id: str | None = None
    trade_count: int | None = None
    failure_reason: str | None = None
    issues: tuple[ExperimentCombinationIssue, ...] = ()


@dataclass(frozen=True, slots=True)
class InSampleSegmentReport:
    """样本内段：冻结选择及其来源运行记录。"""

    experiment_run_id: str
    preview_experiment_id: str
    created_at: datetime
    strategy_id: str
    strategy_version: str
    parameters: Mapping[str, int | Decimal]
    interval: ExperimentInterval
    target_metric: str
    target_metric_unit: str
    sort_direction: str
    selected_ordinal: int
    selected_rank: int
    result: ReportResult
    combinations: tuple[InSampleCombinationReport, ...]


@dataclass(frozen=True, slots=True)
class OutOfSampleAttemptReport:
    """一次样本外验证尝试的分段展示内容。"""

    out_of_sample_run_id: str
    created_at: datetime
    status: str
    parameters: Mapping[str, int | Decimal]
    interval: ExperimentInterval
    result: ReportResult | None = None
    failure_reason: str | None = None


@dataclass(frozen=True, slots=True)
class OutOfSampleSegmentReport:
    """样本外验证段：全部引用同一冻结记录的不可变尝试。"""

    freeze_id: str
    interval: ExperimentInterval
    target_metric: str
    target_metric_unit: str
    sort_direction: str
    attempts: tuple[OutOfSampleAttemptReport, ...]


@dataclass(frozen=True, slots=True)
class ExperimentReport:
    """一份冻结实验的只读分段报告。"""

    freeze_id: str
    freeze_created_at: datetime
    strategy_id: str
    strategy_version: str
    parameters: Mapping[str, int | Decimal]
    conditions: ExperimentConditions
    target_metric: str
    target_metric_unit: str
    sort_direction: str
    selection_rationale: str
    in_sample: InSampleSegmentReport
    out_of_sample: OutOfSampleSegmentReport


def _experiment_root_path(experiment_root: Path | str) -> Path:
    if isinstance(experiment_root, str):
        if not experiment_root.strip():
            raise ValueError("experiment_root 不能为空")
        return Path(experiment_root)
    if isinstance(experiment_root, Path):
        return experiment_root
    raise ValueError(
        f"experiment_root 必须是 Path 或字符串：{experiment_root!r}"
    )


def _serialized_parameters(
    parameters: Mapping[str, int | Decimal],
) -> dict[str, int | str]:
    return {
        name: serialize_parameter_value(parameters[name])
        for name in sorted(parameters)
    }


def _require_trade_count(
    metrics_payload: Mapping[str, Any], label: str
) -> int:
    values = metrics_payload.get("metrics")
    if not isinstance(values, Mapping):
        raise ValueError(f"{label} 的结果包缺少 metrics 对象，无法展示指标")
    value = values.get("trade_count")
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(
            f"{label} 缺少有效的平仓交易数 trade_count 整数，"
            "无法区分零交易与有交易结果"
        )
    return value


def _short_sample_info(
    metrics_payload: Mapping[str, Any],
) -> ReportShortSample:
    info = metrics_payload.get(SHORT_SAMPLE_KEY)
    if info is None:
        return ReportShortSample(
            recorded=False,
            is_short_sample=None,
            elapsed_days=None,
            threshold_days=None,
            reason=None,
        )
    if not isinstance(info, Mapping):
        raise ValueError(f"metrics.json 的 {SHORT_SAMPLE_KEY!r} 必须是对象")
    is_short = info.get("is_short_sample")
    elapsed_days = info.get("elapsed_days")
    threshold_days = info.get("threshold_days")
    reason = info.get("reason")
    if (
        not isinstance(is_short, bool)
        or not isinstance(elapsed_days, str)
        or isinstance(threshold_days, bool)
        or not isinstance(threshold_days, int)
        or threshold_days <= 0
        or not isinstance(reason, str)
        or not reason.strip()
    ):
        raise ValueError(
            f"metrics.json 的 {SHORT_SAMPLE_KEY!r} 结构不合法"
        )
    return ReportShortSample(
        recorded=True,
        is_short_sample=is_short,
        elapsed_days=elapsed_days,
        threshold_days=threshold_days,
        reason=reason,
    )


def _metric_entries(
    metrics_payload: Mapping[str, Any],
    *,
    target_metric: str,
    target_undefined_reason: str | None,
) -> tuple[ReportMetric, ...]:
    values = metrics_payload.get("metrics")
    unavailable = metrics_payload.get("unavailable")
    if not isinstance(values, Mapping) or not isinstance(
        unavailable, Mapping
    ):
        raise ValueError("metrics.json 缺少 metrics 或 unavailable 对象")
    raw_units = metrics_payload.get("metric_units")
    recorded_units = raw_units if isinstance(raw_units, Mapping) else {}
    names = sorted(set(values) | set(unavailable) | {target_metric})
    entries: list[ReportMetric] = []
    for name in names:
        raw_value = values.get(name)
        if name in values:
            value = raw_value
            reason: str | None = None
            if value is None:
                raw_reason = unavailable.get(name)
                reason = (
                    str(raw_reason)
                    if isinstance(raw_reason, str) and raw_reason.strip()
                    else "未记录原因"
                )
        else:
            value = None
            raw_reason = unavailable.get(name)
            reason = (
                str(raw_reason)
                if isinstance(raw_reason, str) and raw_reason.strip()
                else "未记录原因"
            )
        if name == target_metric and value is None and target_undefined_reason:
            reason = target_undefined_reason
        recorded_unit = recorded_units.get(name)
        unit = (
            recorded_unit
            if isinstance(recorded_unit, str) and recorded_unit.strip()
            else METRIC_UNITS.get(name)
        )
        entries.append(
            ReportMetric(
                name=name,
                value=value,
                unit=unit,
                unavailable_reason=reason,
            )
        )
    return tuple(entries)


def _completed_status(trade_count: int) -> str:
    if trade_count > 0:
        return REPORT_STATUS_COMPLETED_WITH_TRADES
    return REPORT_STATUS_COMPLETED_NO_TRADES


def _build_result_report(
    view: ResultView,
    *,
    run_id: str,
    data_snapshot_id: str,
    target_metric: str,
    label: str,
    require_target_defined: bool,
) -> ReportResult:
    target_unit = METRIC_UNITS.get(target_metric)
    if target_unit is None:
        raise ValueError(f"目标指标不在当前指标口径中：{target_metric!r}")
    findings, defined, target_reason, _raw, _numeric = _extract_target_metric(
        target_metric=target_metric,
        target_unit=target_unit,
        metrics_payload=view.metrics,
    )
    if findings:
        details = "；".join(message for _kind, message in findings)
        raise ValueError(f"{label} 的目标指标记录非法：{details}")
    if require_target_defined and not defined:
        raise ValueError(
            f"{label} 的目标指标 {target_metric} 无定义：{target_reason}"
        )
    trade_count = _require_trade_count(view.metrics, label)
    entries = _metric_entries(
        view.metrics,
        target_metric=target_metric,
        target_undefined_reason=(
            None if defined else target_reason
        ),
    )
    target_entry = next(
        entry for entry in entries if entry.name == target_metric
    )
    return ReportResult(
        status=_completed_status(trade_count),
        run_id=run_id,
        data_snapshot_id=data_snapshot_id,
        package_directory=view.directory,
        trade_count=trade_count,
        short_sample=_short_sample_info(view.metrics),
        metrics=entries,
        target_metric=target_entry,
    )


def _resolve_result_view(
    output_root: Path | str, run_id: str
) -> ResultView:
    root_path = _normalize_output_root(output_root)
    if not root_path.exists():
        raise ValueError(
            f"结果根目录不存在，无法发现运行标识 {run_id} 的已发布结果包："
            f"{root_path}"
        )
    resolved_root = root_path.resolve(strict=True)
    try:
        visible = _visible_result_directories(resolved_root)
    except OSError as exc:
        raise ValueError(f"结果根目录无法读取：{exc}") from exc
    candidates: list[tuple[Path, Mapping[str, Any] | None]] = []
    for directory in visible:
        manifest = _peek_manifest(directory)
        if manifest is not None:
            manifest_run_id = manifest.get("run_id")
            if (
                isinstance(manifest_run_id, str)
                and manifest_run_id.strip()
            ):
                if manifest_run_id == run_id:
                    candidates.append((directory, manifest))
                continue
        if _directory_name_matches_run_id(directory.name, run_id):
            candidates.append((directory, manifest))
    if not candidates:
        raise ValueError(
            f"未找到运行标识 {run_id} 的已发布结果包：结果根 {resolved_root}"
        )
    if len(candidates) > 1:
        names = "、".join(directory.name for directory, _ in candidates)
        raise ValueError(
            f"运行标识 {run_id} 对应 {len(candidates)} 个可见结果包"
            f"（{names}），拒绝任意选取"
        )
    directory, manifest = candidates[0]
    if manifest is None:
        raise ValueError(
            f"结果包目录 {directory.name} 的 manifest.json 无法读取或"
            "缺少有效运行标识"
        )
    try:
        _validate_safe_package_directory(directory, resolved_root)
        view = load_result_view(directory)
    except (OSError, ValueError) as exc:
        raise ValueError(
            f"结果包 {directory.name} 无法读取或校验失败："
            f"{str(exc).strip() or type(exc).__name__}"
        ) from exc
    if view.manifest.get("run_id") != run_id:
        raise ValueError(
            f"结果包 {directory.name} 的运行标识与请求不一致："
            f"{view.manifest.get('run_id')!r} != {run_id!r}"
        )
    return view


def _verify_freeze_matches_run(
    freeze: ExperimentFreezeRecord,
    run_record: ExperimentRunRecord,
) -> None:
    if freeze.experiment_run_id != run_record.experiment_run_id:
        raise ValueError(
            "冻结记录引用的样本内运行记录标识不一致："
            f"{freeze.experiment_run_id!r} != "
            f"{run_record.experiment_run_id!r}"
        )
    if freeze.preview_experiment_id != run_record.preview_experiment_id:
        raise ValueError(
            "冻结记录引用的预览实验标识与运行记录不一致："
            f"{freeze.preview_experiment_id!r} != "
            f"{run_record.preview_experiment_id!r}"
        )
    if (
        freeze.strategy_id != run_record.strategy_id
        or freeze.strategy_version != run_record.strategy_version
    ):
        raise ValueError(
            "冻结记录策略身份与样本内运行记录不一致："
            f"{freeze.strategy_id}@{freeze.strategy_version} != "
            f"{run_record.strategy_id}@{run_record.strategy_version}"
        )
    if freeze.conditions.to_payload() != run_record.conditions.to_payload():
        raise ValueError("冻结记录固定运行条件与样本内运行记录不一致")
    if freeze.in_sample.to_payload() != run_record.interval.to_payload():
        raise ValueError("冻结记录样本内区间与样本内运行记录不一致")
    if (
        freeze.target_metric != run_record.target_metric
        or freeze.sort_direction != run_record.sort_direction
    ):
        raise ValueError(
            "冻结记录目标指标或排序方向与样本内运行记录不一致"
        )


def _verify_freeze_selection(
    freeze: ExperimentFreezeRecord,
    run_record: ExperimentRunRecord,
    ranking: Any,
) -> tuple[ExperimentRunCombination, str]:
    if ranking.anomalies:
        details = "；".join(
            (
                "全局"
                if anomaly.ordinal is None
                else f"组合序号 {anomaly.ordinal}"
            )
            + f"（{anomaly.kind}）：{anomaly.message}"
            for anomaly in ranking.anomalies
        )
        raise ValueError(
            f"样本内来源存在 {len(ranking.anomalies)} 项异常，"
            f"停止生成报告：{details}"
        )
    ordinal = freeze.in_sample_result.ordinal
    combination = next(
        (
            item
            for item in run_record.combinations
            if item.ordinal == ordinal
        ),
        None,
    )
    if combination is None:
        raise ValueError(
            f"冻结记录所选组合序号 {ordinal} 不属于当前样本内运行记录"
        )
    if combination.status != RUN_STATUS_COMPLETED:
        raise ValueError(
            f"冻结记录所选组合序号 {ordinal} 状态为 {combination.status}，"
            "不是已完成的样本内结果"
        )
    if _serialized_parameters(
        freeze.parameters
    ) != _serialized_parameters(combination.parameters):
        raise ValueError("冻结记录参数与样本内运行记录所选组合不一致")
    ranked = next(
        (
            item
            for item in ranking.ranked
            if item.ordinal == ordinal
        ),
        None,
    )
    if ranked is None:
        exclusion = next(
            (
                item
                for item in ranking.excluded
                if item.ordinal == ordinal
            ),
            None,
        )
        if exclusion is not None:
            raise ValueError(
                f"冻结记录所选组合序号 {ordinal} 未参与样本内排序："
                f"{exclusion.reason}"
            )
        raise ValueError(
            f"冻结记录所选组合序号 {ordinal} 不是当前样本内排序的合格候选"
        )
    result = freeze.in_sample_result
    if (
        result.run_id != ranked.run_id
        or result.run_id != combination.run_id
    ):
        raise ValueError(
            "冻结记录样本内结果运行标识与运行记录或排序结果不一致"
        )
    if (
        result.data_snapshot_id != ranked.data_snapshot_id
        or result.data_snapshot_id != combination.data_snapshot_id
    ):
        raise ValueError(
            "冻结记录样本内结果行情快照与运行记录或排序结果不一致"
        )
    if result.ordinal != ranked.ordinal:
        raise ValueError("冻结记录样本内组合序号与排序结果不一致")
    if result.rank != ranked.rank:
        raise ValueError("冻结记录样本内名次与排序结果不一致")
    target_unit = METRIC_UNITS.get(freeze.target_metric)
    if (
        target_unit is None
        or result.target_metric_unit != target_unit
        or ranking.target_metric_unit != target_unit
    ):
        raise ValueError("冻结记录目标指标单位与当前指标口径不一致")
    if not _strict_equal(result.target_metric_value, ranked.value):
        raise ValueError("冻结记录目标指标数值与排序结果不一致")
    return combination, ranked.run_id


def _verify_oos_record_against_freeze(
    record: ExperimentOutOfSampleRunRecord,
    freeze: ExperimentFreezeRecord,
) -> None:
    if record.freeze_id != freeze.freeze_id:
        raise ValueError(
            "样本外运行记录引用的冻结标识不一致："
            f"{record.freeze_id!r} != {freeze.freeze_id!r}"
        )
    if record.experiment_run_id != freeze.experiment_run_id:
        raise ValueError(
            "样本外运行记录引用的样本内运行记录标识与冻结记录不一致"
        )
    if record.preview_experiment_id != freeze.preview_experiment_id:
        raise ValueError(
            "样本外运行记录引用的预览实验标识与冻结记录不一致"
        )
    if (
        record.strategy_id != freeze.strategy_id
        or record.strategy_version != freeze.strategy_version
    ):
        raise ValueError("样本外运行记录策略身份与冻结记录不一致")
    if _serialized_parameters(
        record.parameters
    ) != _serialized_parameters(freeze.parameters):
        raise ValueError("样本外运行记录参数与冻结记录不一致")
    if record.conditions.to_payload() != freeze.conditions.to_payload():
        raise ValueError("样本外运行记录固定运行条件与冻结记录不一致")
    if record.interval.to_payload() != freeze.out_of_sample.to_payload():
        raise ValueError("样本外运行记录区间与冻结记录样本外区间不一致")
    if (
        record.target_metric != freeze.target_metric
        or record.sort_direction != freeze.sort_direction
    ):
        raise ValueError(
            "样本外运行记录目标指标或排序方向与冻结记录不一致"
        )


def _verify_oos_manifest_against_record(
    record: ExperimentOutOfSampleRunRecord,
    freeze: ExperimentFreezeRecord,
    view: ResultView,
) -> None:
    manifest = view.manifest
    findings: list[str] = []
    if not _strict_equal(
        manifest.get("schema_version", _MISSING),
        RESULT_SCHEMA_VERSION,
    ):
        findings.append(
            "结果包 schema 版本 "
            f"{_render_value(manifest.get('schema_version', _MISSING))} "
            f"不受报告核对支持（需要 {RESULT_SCHEMA_VERSION}）"
        )
    conditions_payload = freeze.conditions.to_payload()
    expected_conditions = {
        key: value
        for key, value in conditions_payload.items()
        if key != "market_data"
    }
    actual_conditions = {
        key: manifest.get(key, _MISSING)
        for key in expected_conditions
    }
    for diff in _diff_paths(expected_conditions, actual_conditions, ""):
        findings.append(f"固定运行条件不一致：{diff}")
    expected_market = cast(
        Mapping[str, Any], conditions_payload["market_data"]
    )
    actual_market = manifest.get("market_data", _MISSING)
    if not isinstance(actual_market, Mapping):
        findings.append(
            "固定运行条件不一致：market_data：结果包缺失或不是对象"
        )
    else:
        expected_schema = expected_market["schema_version"]
        actual_schema = actual_market.get("schema_version", _MISSING)
        if not _strict_equal(expected_schema, actual_schema):
            findings.append(
                "固定运行条件不一致：market_data.schema_version："
                f"冻结记录={_render_value(expected_schema)}，"
                f"结果包={_render_value(actual_schema)}"
            )
        actual_snapshot = actual_market.get("snapshot_id", _MISSING)
        if not isinstance(actual_snapshot, str) or not actual_snapshot.strip():
            findings.append(
                "结果包缺少行情快照标识："
                f"运行记录={record.data_snapshot_id}，"
                f"结果包={_render_value(actual_snapshot)}"
            )
        elif actual_snapshot != record.data_snapshot_id:
            findings.append(
                f"结果包行情快照 {actual_snapshot} 与样本外运行记录快照 "
                f"{record.data_snapshot_id} 不一致"
            )
    expected_strategy = {
        "id": record.strategy_id,
        "version": record.strategy_version,
        "parameters": _serialized_parameters(record.parameters),
    }
    actual_strategy = manifest.get("strategy", _MISSING)
    if not isinstance(actual_strategy, Mapping):
        findings.append(
            "策略与样本外运行记录不一致：strategy：结果包缺失或不是对象"
        )
    else:
        actual_strategy_fields = {
            "id": actual_strategy.get("id", _MISSING),
            "version": actual_strategy.get("version", _MISSING),
            "parameters": actual_strategy.get("parameters", _MISSING),
        }
        for diff in _diff_paths(
            expected_strategy, actual_strategy_fields, "strategy"
        ):
            findings.append(
                f"策略与样本外运行记录不一致：{diff}"
            )
    interval_payload = record.interval.to_payload()
    expected_requested = {
        "start_date": interval_payload["start_date"],
        "end_date": interval_payload["end_date"],
        "timezone": interval_payload["timezone"],
    }
    actual_requested = manifest.get("requested_date_range", _MISSING)
    if not isinstance(actual_requested, Mapping):
        findings.append(
            "样本外请求区间与运行记录不一致："
            "requested_date_range：结果包缺失或不是对象"
        )
    else:
        for diff in _diff_paths(
            expected_requested, dict(actual_requested), "requested_date_range"
        ):
            findings.append(f"样本外请求区间与运行记录不一致：{diff}")
    expected_sessions = {
        "first_session": interval_payload["first_session"],
        "last_session": interval_payload["last_session"],
        "session_count": interval_payload["session_count"],
    }
    actual_sessions = manifest.get("actual_sessions", _MISSING)
    if not isinstance(actual_sessions, Mapping):
        findings.append(
            "样本外实际会话与运行记录不一致："
            "actual_sessions：结果包缺失或不是对象"
        )
    else:
        for diff in _diff_paths(
            expected_sessions, dict(actual_sessions), "actual_sessions"
        ):
            findings.append(f"样本外实际会话与运行记录不一致：{diff}")
    expected_run_id = cast(str, record.run_id)
    actual_run_id = manifest.get("run_id", _MISSING)
    if actual_run_id != expected_run_id:
        findings.append(
            "结果包运行标识与样本外运行记录不一致："
            f"运行记录={expected_run_id}，"
            f"结果包={_render_value(actual_run_id)}"
        )
    if findings:
        raise ValueError(
            f"样本外尝试 {record.out_of_sample_run_id} 的结果包与记录"
            f"不一致：{'；'.join(findings)}"
        )


def _discover_out_of_sample_records(
    experiment_root: Path, freeze_id: str
) -> tuple[ExperimentOutOfSampleRunRecord, ...]:
    if not experiment_root.exists():
        raise ValueError(f"实验根目录不存在：{experiment_root}")
    if not experiment_root.is_dir():
        raise NotADirectoryError(
            f"实验根路径不是目录：{experiment_root}"
        )
    matched: list[tuple[Path, ExperimentOutOfSampleRunRecord]] = []
    seen: dict[str, Path] = {}
    for entry in sorted(experiment_root.iterdir(), key=lambda item: item.name):
        if entry.name.startswith(".") or not entry.is_dir():
            continue
        record_path = entry / EXPERIMENT_OUT_OF_SAMPLE_RUN_FILENAME
        if not record_path.is_file():
            continue
        try:
            payload = json.loads(record_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            continue
        if not isinstance(payload, dict):
            continue
        if payload.get("freeze_id") != freeze_id:
            continue
        record = parse_experiment_out_of_sample_run_payload(payload)
        if record.freeze_id != freeze_id:
            continue
        existing = seen.get(record.out_of_sample_run_id)
        if existing is not None:
            raise ValueError(
                "样本外运行记录标识冲突："
                f"{record.out_of_sample_run_id} 同时出现在目录 "
                f"{existing.name} 与 {entry.name}，已停止"
            )
        seen[record.out_of_sample_run_id] = entry
        matched.append((entry, record))
    matched.sort(
        key=lambda item: (
            item[1].created_at,
            item[1].out_of_sample_run_id,
        )
    )
    return tuple(record for _entry, record in matched)


def _build_in_sample_combinations(
    run_record: ExperimentRunRecord,
    *,
    selected_ordinal: int,
) -> tuple[InSampleCombinationReport, ...]:
    reports: list[InSampleCombinationReport] = []
    for combination in run_record.combinations:
        selected = combination.ordinal == selected_ordinal
        if combination.status == RUN_STATUS_COMPLETED:
            metrics_payload = combination.metrics
            if not isinstance(metrics_payload, Mapping):
                raise ValueError(
                    f"样本内运行组合 {combination.ordinal} 缺少完整指标记录"
                )
            trade_count = _require_trade_count(
                metrics_payload,
                f"样本内运行组合 {combination.ordinal}",
            )
            reports.append(
                InSampleCombinationReport(
                    ordinal=combination.ordinal,
                    parameters=combination.parameters,
                    status=_completed_status(trade_count),
                    selected=selected,
                    run_id=combination.run_id,
                    data_snapshot_id=combination.data_snapshot_id,
                    trade_count=trade_count,
                )
            )
        elif combination.status == RUN_STATUS_FAILED:
            reports.append(
                InSampleCombinationReport(
                    ordinal=combination.ordinal,
                    parameters=combination.parameters,
                    status=REPORT_STATUS_FAILED,
                    selected=selected,
                    failure_reason=combination.failure_reason,
                )
            )
        elif combination.status == RUN_STATUS_NOT_EXECUTED:
            reports.append(
                InSampleCombinationReport(
                    ordinal=combination.ordinal,
                    parameters=combination.parameters,
                    status=REPORT_STATUS_NOT_EXECUTED,
                    selected=selected,
                    issues=combination.issues,
                )
            )
        else:
            raise ValueError(
                f"样本内运行组合 {combination.ordinal} 状态异常："
                f"{combination.status!r}"
            )
    return tuple(reports)


def build_experiment_report(
    *,
    freeze: ExperimentFreezeRecord,
    run_record: ExperimentRunRecord,
    out_of_sample_records: Sequence[ExperimentOutOfSampleRunRecord],
    output_root: Path | str,
) -> ExperimentReport:
    """校验来源一致性并组装一份只读分段报告，不写文件系统。"""
    if not isinstance(freeze, ExperimentFreezeRecord):
        raise ValueError(
            f"freeze 必须是 ExperimentFreezeRecord：{freeze!r}"
        )
    if not isinstance(run_record, ExperimentRunRecord):
        raise ValueError(
            f"run_record 必须是 ExperimentRunRecord：{run_record!r}"
        )
    if not isinstance(out_of_sample_records, Sequence) or isinstance(
        out_of_sample_records, (str, bytes, bytearray)
    ):
        raise ValueError("out_of_sample_records 必须是记录序列")
    target_unit = METRIC_UNITS.get(freeze.target_metric)
    if target_unit is None:
        raise ValueError(
            f"目标指标不在当前指标口径中：{freeze.target_metric!r}"
        )
    if freeze.in_sample_result.target_metric_unit != target_unit:
        raise ValueError("冻结记录目标指标单位与当前指标口径不一致")
    _verify_freeze_matches_run(freeze, run_record)
    ranking = rank_experiment_run(run_record, output_root)
    _combination, selected_run_id = _verify_freeze_selection(
        freeze, run_record, ranking
    )
    selected_view = _resolve_result_view(output_root, selected_run_id)
    selected_result = _build_result_report(
        selected_view,
        run_id=freeze.in_sample_result.run_id,
        data_snapshot_id=freeze.in_sample_result.data_snapshot_id,
        target_metric=freeze.target_metric,
        label="样本内冻结结果",
        require_target_defined=True,
    )
    combinations = _build_in_sample_combinations(
        run_record,
        selected_ordinal=freeze.in_sample_result.ordinal,
    )

    ordered_records = sorted(
        out_of_sample_records,
        key=lambda item: (
            item.created_at,
            item.out_of_sample_run_id,
        )
        if isinstance(item, ExperimentOutOfSampleRunRecord)
        else (datetime.max.replace(tzinfo=UTC), ""),
    )
    seen_ids: set[str] = set()
    attempts: list[OutOfSampleAttemptReport] = []
    for record in ordered_records:
        if not isinstance(record, ExperimentOutOfSampleRunRecord):
            raise ValueError(
                "out_of_sample_records 必须全部是 "
                f"ExperimentOutOfSampleRunRecord：{record!r}"
            )
        if record.out_of_sample_run_id in seen_ids:
            raise ValueError(
                "样本外运行记录标识重复："
                f"{record.out_of_sample_run_id}"
            )
        seen_ids.add(record.out_of_sample_run_id)
        _verify_oos_record_against_freeze(record, freeze)
        if record.status == RUN_STATUS_COMPLETED:
            if record.run_id is None or record.data_snapshot_id is None:
                raise ValueError(
                    f"样本外尝试 {record.out_of_sample_run_id} 缺少结果引用"
                )
            view = _resolve_result_view(output_root, record.run_id)
            _verify_oos_manifest_against_record(record, freeze, view)
            if record.metrics is None or not _json_equal(
                record.metrics, view.metrics
            ):
                diff = _metrics_diff_summary(
                    record.metrics or {}, view.metrics
                )
                raise ValueError(
                    f"样本外尝试 {record.out_of_sample_run_id} 的结果包 "
                    f"metrics.json 与运行记录指标不一致（差异：{diff}）"
                )
            result = _build_result_report(
                view,
                run_id=record.run_id,
                data_snapshot_id=record.data_snapshot_id,
                target_metric=freeze.target_metric,
                label=f"样本外尝试 {record.out_of_sample_run_id}",
                require_target_defined=False,
            )
            attempts.append(
                OutOfSampleAttemptReport(
                    out_of_sample_run_id=record.out_of_sample_run_id,
                    created_at=record.created_at,
                    status=result.status,
                    parameters=record.parameters,
                    interval=record.interval,
                    result=result,
                )
            )
        elif record.status == RUN_STATUS_FAILED:
            attempts.append(
                OutOfSampleAttemptReport(
                    out_of_sample_run_id=record.out_of_sample_run_id,
                    created_at=record.created_at,
                    status=REPORT_STATUS_FAILED,
                    parameters=record.parameters,
                    interval=record.interval,
                    failure_reason=record.failure_reason,
                )
            )
        else:
            raise ValueError(
                f"样本外尝试 {record.out_of_sample_run_id} 状态异常："
                f"{record.status!r}"
            )

    in_sample_segment = InSampleSegmentReport(
        experiment_run_id=run_record.experiment_run_id,
        preview_experiment_id=run_record.preview_experiment_id,
        created_at=run_record.created_at,
        strategy_id=run_record.strategy_id,
        strategy_version=run_record.strategy_version,
        parameters=freeze.parameters,
        interval=freeze.in_sample,
        target_metric=freeze.target_metric,
        target_metric_unit=target_unit,
        sort_direction=freeze.sort_direction,
        selected_ordinal=freeze.in_sample_result.ordinal,
        selected_rank=freeze.in_sample_result.rank,
        result=selected_result,
        combinations=combinations,
    )
    out_of_sample_segment = OutOfSampleSegmentReport(
        freeze_id=freeze.freeze_id,
        interval=freeze.out_of_sample,
        target_metric=freeze.target_metric,
        target_metric_unit=target_unit,
        sort_direction=freeze.sort_direction,
        attempts=tuple(attempts),
    )
    return ExperimentReport(
        freeze_id=freeze.freeze_id,
        freeze_created_at=freeze.created_at,
        strategy_id=freeze.strategy_id,
        strategy_version=freeze.strategy_version,
        parameters=freeze.parameters,
        conditions=freeze.conditions,
        target_metric=freeze.target_metric,
        target_metric_unit=target_unit,
        sort_direction=freeze.sort_direction,
        selection_rationale=freeze.selection_rationale,
        in_sample=in_sample_segment,
        out_of_sample=out_of_sample_segment,
    )


def load_experiment_report(
    experiment_root: Path | str,
    freeze_id: str,
    output_root: Path | str,
) -> ExperimentReport:
    """按冻结标识只读发现并组装分段报告。"""
    root = _experiment_root_path(experiment_root)
    _freeze_directory, freeze_payload = find_experiment_freeze(
        root, freeze_id
    )
    freeze = parse_experiment_freeze_payload(freeze_payload)
    if freeze.freeze_id != freeze_id:
        raise ValueError(
            "冻结记录标识与请求不一致："
            f"{freeze.freeze_id!r} != {freeze_id!r}"
        )
    _run_directory, run_payload = find_experiment_run(
        root, freeze.experiment_run_id
    )
    run_record = parse_experiment_run_payload(run_payload)
    if run_record.experiment_run_id != freeze.experiment_run_id:
        raise ValueError(
            "样本内运行记录标识与冻结记录引用不一致："
            f"{run_record.experiment_run_id!r} != "
            f"{freeze.experiment_run_id!r}"
        )
    records = _discover_out_of_sample_records(root, freeze.freeze_id)
    return build_experiment_report(
        freeze=freeze,
        run_record=run_record,
        out_of_sample_records=records,
        output_root=output_root,
    )
