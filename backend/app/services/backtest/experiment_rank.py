"""样本内指标排序与快照一致性核对（issue #92）。

只读读取已发布的 ``experiment-run.json`` 与其中已完成组合引用的结果包，先核对
每个结果包的实际行情快照、固定运行条件、策略身份 / 参数与样本内区间，并检查所有
已完成结果包之间的行情快照、运行环境与指标记录是否一致：

- 任何快照变化、条件不一致、结果包缺失 / 损坏 / 冲突或指标记录不一致都列为异常，
  停止跨条件排序，不静默删除不匹配项；
- 仅已完成且目标指标有定义的组合参与排序；失败、未执行（预览判定无效）与目标
  指标无定义的组合保留原状态与排除原因；真实零值正常参与；
- 排序使用原始数值精度（十进制精确比较），不四舍五入；方向为 ``asc`` / ``desc``；
  同值按规范化参数顺序稳定展示；没有可选组合时明确说明，不自动选择备用参数；
- 不访问行情库或数据库，不执行策略，不重算指标，不写入或修改任何已发布文件。
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, cast

from app.services.backtest.encoding import canonical_decimal
from app.services.backtest.experiment import (
    SORT_DIRECTION_ASC,
    ExperimentCombinationIssue,
    ExperimentConditions,
    ExperimentInterval,
    serialize_parameter_value,
)
from app.services.backtest.experiment_run import (
    RUN_STATUS_COMPLETED,
    RUN_STATUS_FAILED,
    RUN_STATUS_NOT_EXECUTED,
    ExperimentRunCombination,
    ExperimentRunRecord,
)
from app.services.backtest.metrics import METRIC_UNITS
from app.services.backtest.package import (
    ARTIFACT_FILENAMES,
    MANIFEST_FILENAME,
    RESULT_SCHEMA_VERSION,
)
from app.services.backtest.view import ResultView, load_result_view

__all__ = [
    "ExperimentRanking",
    "RankedCombination",
    "RankingAnomaly",
    "RankingExclusion",
    "rank_experiment_run",
]

#: 以 JSON 整数编码的指标单位（与 ``METRIC_UNIT_CONVENTIONS`` 一致）。
_INTEGER_METRIC_UNITS = frozenset({"count", "sessions_count", "sigma"})

_SLUG_PATTERN = re.compile(r"[^A-Za-z0-9._-]+")

_MISSING = object()


@dataclass(frozen=True, slots=True)
class RankingAnomaly:
    """阻断跨条件排序的一条异常；``ordinal`` 为空表示跨组合异常。"""

    ordinal: int | None
    kind: str
    message: str


@dataclass(frozen=True, slots=True)
class RankingExclusion:
    """未参与排序的组合，保留原状态与排除原因。"""

    ordinal: int
    parameters: Mapping[str, int | Decimal]
    status: str
    reason: str
    issues: tuple[ExperimentCombinationIssue, ...] = ()


@dataclass(frozen=True, slots=True)
class RankedCombination:
    """排序输出中的一组已完成且目标指标有定义的组合。"""

    rank: int
    ordinal: int
    parameters: Mapping[str, int | Decimal]
    run_id: str
    data_snapshot_id: str
    value: int | str
    numeric_value: Decimal


@dataclass(frozen=True, slots=True)
class ExperimentRanking:
    """一次样本内排序的只读结果。"""

    experiment_run_id: str
    preview_experiment_id: str
    strategy_id: str
    strategy_version: str
    conditions: ExperimentConditions
    interval: ExperimentInterval
    target_metric: str
    target_metric_unit: str
    sort_direction: str
    completed_count: int
    expected_snapshot_id: str | None
    anomalies: tuple[RankingAnomaly, ...]
    ranked: tuple[RankedCombination, ...]
    excluded: tuple[RankingExclusion, ...]


@dataclass(frozen=True, slots=True)
class _CandidatePackage:
    directory: Path
    manifest: Mapping[str, Any] | None


@dataclass(frozen=True, slots=True)
class _EligibleCandidate:
    ordinal: int
    parameters: Mapping[str, int | Decimal]
    run_id: str
    data_snapshot_id: str
    value: int | str
    numeric_value: Decimal


def _reject_json_constant(token: str) -> Any:
    raise ValueError(f"不允许的 JSON 常量：{token}")


def _render_value(value: object) -> str:
    if value is _MISSING:
        return "缺失"
    if isinstance(value, str):
        return value
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            allow_nan=False,
        )
    except (TypeError, ValueError):
        return repr(value)


def _strict_equal(left: object, right: object) -> bool:
    """按 JSON 语义严格比较，区分 ``1`` 与 ``1.0`` / ``true`` 等类型差异。"""
    if type(left) is not type(right):
        return False
    if isinstance(left, Mapping):
        right_map = cast(Mapping[object, object], right)
        return set(left.keys()) == set(right_map.keys()) and all(
            _strict_equal(left[key], right_map[key]) for key in left
        )
    if isinstance(left, list):
        right_list = cast(list[object], right)
        return len(left) == len(right_list) and all(
            _strict_equal(a, b)
            for a, b in zip(left, right_list, strict=True)
        )
    return bool(left == right)


def _canonical_json(value: object) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        allow_nan=False,
        separators=(",", ":"),
    )


def _json_equal(left: object, right: object) -> bool:
    try:
        return _canonical_json(left) == _canonical_json(right)
    except (TypeError, ValueError):
        return False


def _diff_paths(
    expected: object,
    actual: object,
    prefix: str,
) -> list[str]:
    """递归列出期望值与实际值的字段路径差异；缺失与多余字段均明确说明。"""
    if expected is _MISSING and actual is _MISSING:
        return []
    if expected is _MISSING:
        return [f"{prefix}：运行记录缺失，结果包={_render_value(actual)}"]
    if actual is _MISSING:
        return [f"{prefix}：运行记录={_render_value(expected)}，结果包缺失"]
    if isinstance(expected, Mapping):
        if not isinstance(actual, Mapping):
            return [
                f"{prefix}：运行记录={_render_value(expected)}，"
                f"结果包={_render_value(actual)}"
            ]
        expected_map = cast(Mapping[str, object], expected)
        actual_map = cast(Mapping[str, object], actual)
        diffs: list[str] = []
        for key in sorted(set(expected_map) | set(actual_map)):
            path = f"{prefix}.{key}" if prefix else key
            expected_value = expected_map.get(key, _MISSING)
            actual_value = actual_map.get(key, _MISSING)
            diffs.extend(
                _diff_paths(expected_value, actual_value, path)
            )
        return diffs
    if not _strict_equal(expected, actual):
        return [
            f"{prefix}：运行记录={_render_value(expected)}，"
            f"结果包={_render_value(actual)}"
        ]
    return []


def _normalize_output_root(output_root: Path | str) -> Path:
    if isinstance(output_root, str):
        if not output_root.strip():
            raise ValueError("output_root 不能为空")
        path = Path(output_root)
    elif isinstance(output_root, Path):
        path = output_root
    else:
        raise ValueError(
            f"output_root 必须是 Path 或字符串：{output_root!r}"
        )
    if (
        path.exists() or path.is_symlink()
    ) and (path.is_symlink() or not path.is_dir()):
        raise NotADirectoryError(f"结果根路径不是目录：{path}")
    return path


def _directory_name_matches_run_id(name: str, run_id: str) -> bool:
    slug = _SLUG_PATTERN.sub("-", run_id).strip("-._")[:40] or "run"
    digest = hashlib.sha256(run_id.encode("utf-8")).hexdigest()[:8]
    pattern = (
        rf"^\d{{8}}T\d{{6}}Z-{re.escape(slug)}-{re.escape(digest)}"
        r"(?:-\d+)?$"
    )
    return re.match(pattern, name) is not None


def _visible_result_directories(root: Path) -> list[Path]:
    entries = sorted(root.iterdir(), key=lambda item: item.name)
    visible: list[Path] = []
    for entry in entries:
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


def _peek_manifest(directory: Path) -> Mapping[str, Any] | None:
    path = directory / MANIFEST_FILENAME
    try:
        if path.is_symlink() or not path.is_file():
            return None
        resolved = path.resolve(strict=True)
        resolved.relative_to(directory)
        text = resolved.read_text(encoding="utf-8")
        payload = json.loads(
            text, parse_constant=_reject_json_constant
        )
    except (
        OSError,
        RuntimeError,
        UnicodeDecodeError,
        ValueError,
    ):
        return None
    if not isinstance(payload, dict):
        return None
    return cast(Mapping[str, Any], payload)


def _validate_safe_package_directory(
    directory: Path, root: Path
) -> None:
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
        raise ValueError("结果目录不允许符号链接")
    for filename in ARTIFACT_FILENAMES:
        path = directory / filename
        try:
            if path.is_symlink():
                raise ValueError(f"结果文件 {filename} 不允许符号链接")
            if not path.exists():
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


def _environment_of(
    manifest: Mapping[str, Any],
) -> dict[str, object]:
    validation = manifest.get("validation")
    rule_version: object = _MISSING
    if isinstance(validation, Mapping):
        rule_version = validation.get("rule_version", _MISSING)
    return {
        "schema_version": manifest.get("schema_version", _MISSING),
        "engine": manifest.get("engine", _MISSING),
        "formula_version": manifest.get(
            "formula_version", _MISSING
        ),
        "validation_rule_version": rule_version,
    }


def _verify_manifest_against_record(
    record: ExperimentRunRecord,
    combination: ExperimentRunCombination,
    view: ResultView,
) -> list[tuple[str, str]]:
    """核对结果包 manifest 与运行记录组合的固定运行条件、策略与区间。

    返回 ``(kind, message)`` 列表；只比较运行记录中记录过的字段，忽略 manifest
    中仅属于结果包的字段（验证、产物引用等）。
    """
    manifest = view.manifest
    findings: list[tuple[str, str]] = []
    conditions_payload = record.conditions.to_payload()
    expected_conditions = {
        key: value
        for key, value in conditions_payload.items()
        if key != "market_data"
    }
    actual_conditions = {
        key: manifest.get(key, _MISSING)
        for key in expected_conditions
    }
    for diff in _diff_paths(
        expected_conditions, actual_conditions, ""
    ):
        findings.append(
            ("condition_mismatch", f"固定运行条件不一致：{diff}")
        )
    expected_market = cast(
        Mapping[str, Any], conditions_payload["market_data"]
    )
    actual_market = manifest.get("market_data", _MISSING)
    if not isinstance(actual_market, Mapping):
        findings.append(
            (
                "condition_mismatch",
                "固定运行条件不一致：market_data：结果包缺失或不是对象",
            )
        )
    else:
        expected_schema = expected_market["schema_version"]
        actual_schema = actual_market.get(
            "schema_version", _MISSING
        )
        if not _strict_equal(expected_schema, actual_schema):
            findings.append(
                (
                    "condition_mismatch",
                    "固定运行条件不一致：market_data.schema_version："
                    f"运行记录={_render_value(expected_schema)}，"
                    f"结果包={_render_value(actual_schema)}",
                )
            )

    expected_strategy = {
        "id": record.strategy_id,
        "version": record.strategy_version,
        "parameters": {
            name: serialize_parameter_value(
                combination.parameters[name]
            )
            for name in sorted(combination.parameters)
        },
    }
    actual_strategy = manifest.get("strategy", _MISSING)
    if not isinstance(actual_strategy, Mapping):
        findings.append(
            (
                "condition_mismatch",
                "策略与运行记录不一致：strategy：结果包缺失或不是对象",
            )
        )
    else:
        actual_strategy_fields = {
            "id": actual_strategy.get("id", _MISSING),
            "version": actual_strategy.get(
                "version", _MISSING
            ),
            "parameters": actual_strategy.get(
                "parameters", _MISSING
            ),
        }
        for diff in _diff_paths(
            expected_strategy, actual_strategy_fields, "strategy"
        ):
            findings.append(
                (
                    "condition_mismatch",
                    f"策略与运行记录不一致：{diff}",
                )
            )

    interval_payload = record.interval.to_payload()
    expected_requested = {
        "start_date": interval_payload["start_date"],
        "end_date": interval_payload["end_date"],
        "timezone": interval_payload["timezone"],
    }
    actual_requested = manifest.get(
        "requested_date_range", _MISSING
    )
    if not isinstance(actual_requested, Mapping):
        findings.append(
            (
                "condition_mismatch",
                "样本内请求区间与运行记录不一致："
                "requested_date_range：结果包缺失或不是对象",
            )
        )
    else:
        for diff in _diff_paths(
            expected_requested,
            dict(actual_requested),
            "requested_date_range",
        ):
            findings.append(
                (
                    "condition_mismatch",
                    f"样本内请求区间与运行记录不一致：{diff}",
                )
            )
    expected_sessions = {
        "first_session": interval_payload["first_session"],
        "last_session": interval_payload["last_session"],
        "session_count": interval_payload["session_count"],
    }
    actual_sessions = manifest.get("actual_sessions", _MISSING)
    if not isinstance(actual_sessions, Mapping):
        findings.append(
            (
                "condition_mismatch",
                "样本内实际会话与运行记录不一致："
                "actual_sessions：结果包缺失或不是对象",
            )
        )
    else:
        for diff in _diff_paths(
            expected_sessions,
            dict(actual_sessions),
            "actual_sessions",
        ):
            findings.append(
                (
                    "condition_mismatch",
                    f"样本内实际会话与运行记录不一致：{diff}",
                )
            )

    expected_snapshot = cast(str, combination.data_snapshot_id)
    actual_snapshot: object = _MISSING
    if isinstance(actual_market, Mapping):
        actual_snapshot = actual_market.get(
            "snapshot_id", _MISSING
        )
    if (
        not isinstance(actual_snapshot, str)
        or not actual_snapshot.strip()
    ):
        findings.append(
            (
                "snapshot_mismatch",
                "结果包缺少行情快照标识："
                f"运行记录={expected_snapshot}，"
                f"结果包={_render_value(actual_snapshot)}",
            )
        )
    elif actual_snapshot != expected_snapshot:
        findings.append(
            (
                "snapshot_mismatch",
                f"结果包行情快照 {actual_snapshot} 与运行记录快照 "
                f"{expected_snapshot} 不一致",
            )
        )
    return findings


def _metrics_diff_summary(
    record_metrics: Mapping[str, Any],
    package_metrics: Mapping[str, Any],
) -> str:
    parts: list[str] = []
    for key in sorted(set(record_metrics) | set(package_metrics)):
        if key not in record_metrics:
            parts.append(f"{key}（仅结果包）")
            continue
        if key not in package_metrics:
            parts.append(f"{key}（仅运行记录）")
            continue
        left = record_metrics[key]
        right = package_metrics[key]
        if _json_equal(left, right):
            continue
        if key in ("metrics", "unavailable") and isinstance(
            left, Mapping
        ) and isinstance(right, Mapping):
            changed = sorted(
                name
                for name in set(left) | set(right)
                if name not in left
                or name not in right
                or not _json_equal(left[name], right[name])
            )
            rendered = ",".join(str(name) for name in changed)
            parts.append(
                f"{key}.{rendered}" if rendered else key
            )
        else:
            parts.append(key)
    return "，".join(parts) if parts else "内容不同"


def _extract_target_metric(
    *,
    target_metric: str,
    target_unit: str,
    metrics_payload: Mapping[str, Any],
) -> tuple[
    list[tuple[str, str]], bool, str, int | str | None, Decimal | None
]:
    """校验目标指标单位与数值约定，返回异常、是否有定义、原因与数值。"""
    findings: list[tuple[str, str]] = []
    metric_units = metrics_payload.get("metric_units", _MISSING)
    if not isinstance(metric_units, Mapping):
        findings.append(
            (
                "metric_invalid",
                "metrics.json 缺少 metric_units 对象，无法核对目标指标单位",
            )
        )
    else:
        actual_unit = metric_units.get(target_metric, _MISSING)
        if actual_unit is _MISSING:
            findings.append(
                (
                    "metric_invalid",
                    f"metrics.json 的 metric_units 未记录目标指标 "
                    f"{target_metric} 的单位（当前口径 {target_unit}）",
                )
            )
        elif actual_unit != target_unit:
            findings.append(
                (
                    "metric_invalid",
                    f"目标指标 {target_metric} 的单位与当前口径不一致："
                    f"当前口径={target_unit}，结果包="
                    f"{_render_value(actual_unit)}",
                )
            )
    values = metrics_payload.get("metrics", _MISSING)
    unavailable = metrics_payload.get("unavailable", _MISSING)
    if not isinstance(values, Mapping) or not isinstance(
        unavailable, Mapping
    ):
        findings.append(
            (
                "metric_invalid",
                "metrics.json 缺少 metrics 或 unavailable 对象",
            )
        )
    if findings:
        return findings, False, "", None, None
    assert isinstance(values, Mapping)
    assert isinstance(unavailable, Mapping)
    if target_metric not in values:
        raw_reason = unavailable.get(target_metric)
        reason = (
            raw_reason
            if isinstance(raw_reason, str) and raw_reason.strip()
            else "metrics.json 未记录该指标与无定义原因"
        )
        return findings, False, reason, None, None
    value = values[target_metric]
    if value is None:
        raw_reason = unavailable.get(target_metric)
        reason = (
            raw_reason
            if isinstance(raw_reason, str) and raw_reason.strip()
            else "未记录无定义原因"
        )
        return findings, False, reason, None, None
    if target_metric in unavailable:
        findings.append(
            (
                "metric_invalid",
                f"目标指标 {target_metric} 同时存在数值与无定义原因",
            )
        )
        return findings, False, "", None, None
    if target_unit in _INTEGER_METRIC_UNITS:
        if isinstance(value, bool) or not isinstance(value, int):
            findings.append(
                (
                    "metric_invalid",
                    f"目标指标 {target_metric}（单位 {target_unit}）"
                    f"必须是 JSON 整数：{value!r}",
                )
            )
            return findings, False, "", None, None
        return findings, True, "", value, Decimal(value)
    if not isinstance(value, str):
        findings.append(
            (
                "metric_invalid",
                f"目标指标 {target_metric}（单位 {target_unit}）"
                f"必须是规范十进制字符串：{value!r}",
            )
        )
        return findings, False, "", None, None
    try:
        parsed = Decimal(value)
    except InvalidOperation:
        findings.append(
            (
                "metric_invalid",
                f"目标指标 {target_metric} 不是合法十进制字符串："
                f"{value!r}",
            )
        )
        return findings, False, "", None, None
    if not parsed.is_finite():
        findings.append(
            (
                "metric_invalid",
                f"目标指标 {target_metric} 必须是有限数值：{value!r}",
            )
        )
        return findings, False, "", None, None
    if canonical_decimal(parsed, name=target_metric) != value:
        findings.append(
            (
                "metric_invalid",
                f"目标指标 {target_metric} 必须是规范十进制字符串："
                f"{value!r}",
            )
        )
        return findings, False, "", None, None
    return findings, True, "", value, parsed


def _parameter_sort_key(
    parameters: Mapping[str, int | Decimal],
) -> tuple[tuple[str, Decimal], ...]:
    key: list[tuple[str, Decimal]] = []
    for name in sorted(parameters):
        value = parameters[name]
        key.append(
            (
                name,
                value if isinstance(value, Decimal) else Decimal(value),
            )
        )
    return tuple(key)


def _sort_eligible(
    candidates: Sequence[_EligibleCandidate],
    sort_direction: str,
) -> tuple[RankedCombination, ...]:
    if sort_direction == SORT_DIRECTION_ASC:
        ordered = sorted(
            candidates,
            key=lambda item: (
                item.numeric_value,
                _parameter_sort_key(item.parameters),
                item.ordinal,
            ),
        )
    else:
        ordered = sorted(
            candidates,
            key=lambda item: (
                -item.numeric_value,
                _parameter_sort_key(item.parameters),
                item.ordinal,
            ),
        )
    return tuple(
        RankedCombination(
            rank=index,
            ordinal=item.ordinal,
            parameters=item.parameters,
            run_id=item.run_id,
            data_snapshot_id=item.data_snapshot_id,
            value=item.value,
            numeric_value=item.numeric_value,
        )
        for index, item in enumerate(ordered, start=1)
    )


def _excluded_failed(
    combination: ExperimentRunCombination,
) -> RankingExclusion:
    return RankingExclusion(
        ordinal=combination.ordinal,
        parameters=combination.parameters,
        status=RUN_STATUS_FAILED,
        reason=combination.failure_reason or "未记录失败原因",
    )


def _excluded_not_executed(
    combination: ExperimentRunCombination,
) -> RankingExclusion:
    reason = "；".join(
        f"字段 {issue.field}：{issue.reason}"
        for issue in combination.issues
    )
    return RankingExclusion(
        ordinal=combination.ordinal,
        parameters=combination.parameters,
        status=RUN_STATUS_NOT_EXECUTED,
        reason=reason or "未记录无效原因",
        issues=combination.issues,
    )


def _excluded_undefined(
    combination: ExperimentRunCombination,
    reason: str,
) -> RankingExclusion:
    return RankingExclusion(
        ordinal=combination.ordinal,
        parameters=combination.parameters,
        status=RUN_STATUS_COMPLETED,
        reason=reason,
    )


def rank_experiment_run(
    record: ExperimentRunRecord,
    output_root: Path | str,
) -> ExperimentRanking:
    """核对快照 / 固定条件并按目标指标与方向排序已发布样本内运行记录。

    返回结果不写文件系统；存在异常时不输出排名，仅保留异常与未参与排序状态。
    """
    if not isinstance(record, ExperimentRunRecord):
        raise ValueError(
            f"record 必须是 ExperimentRunRecord：{record!r}"
        )
    target_unit = METRIC_UNITS.get(record.target_metric)
    if target_unit is None:
        raise ValueError(
            f"目标指标不在当前指标口径中：{record.target_metric!r}"
        )
    root_path = _normalize_output_root(output_root)
    root_exists = root_path.exists()
    resolved_root = (
        root_path.resolve(strict=True) if root_exists else root_path
    )
    anomalies: list[RankingAnomaly] = []
    completed = [
        item
        for item in record.combinations
        if item.status == RUN_STATUS_COMPLETED
    ]
    snapshot_ids = sorted(
        {
            cast(str, item.data_snapshot_id)
            for item in completed
        }
    )
    if len(snapshot_ids) > 1:
        mapping = "；".join(
            f"序号 {item.ordinal}={item.data_snapshot_id}"
            for item in completed
        )
        anomalies.append(
            RankingAnomaly(
                ordinal=None,
                kind="snapshot_conflict",
                message=(
                    "已完成组合记录的行情快照不一致："
                    f"{mapping}；已停止跨条件排序"
                ),
            )
        )
    expected_snapshot = (
        snapshot_ids[0] if len(snapshot_ids) == 1 else None
    )
    groups: dict[str, list[_CandidatePackage]] = {}
    if completed and not root_exists:
        for item in completed:
            run_id = cast(str, item.run_id)
            anomalies.append(
                RankingAnomaly(
                    ordinal=item.ordinal,
                    kind="package_missing",
                    message=(
                        f"未找到运行标识 {run_id} 的已发布结果包："
                        "结果根目录不存在"
                    ),
                )
            )
    elif completed:
        needed = sorted(
            {cast(str, item.run_id) for item in completed}
        )
        groups = {run_id: [] for run_id in needed}
        try:
            visible = _visible_result_directories(resolved_root)
        except OSError as exc:
            raise OSError(
                f"结果根目录无法读取：{exc}"
            ) from exc
        for directory in visible:
            manifest = _peek_manifest(directory)
            if manifest is not None:
                manifest_run_id = manifest.get("run_id")
                if (
                    isinstance(manifest_run_id, str)
                    and manifest_run_id.strip()
                ):
                    if manifest_run_id in groups:
                        groups[manifest_run_id].append(
                            _CandidatePackage(directory, manifest)
                        )
                    continue
            for run_id in needed:
                if _directory_name_matches_run_id(
                    directory.name, run_id
                ):
                    groups[run_id].append(
                        _CandidatePackage(directory, None)
                    )

    exclusions: list[RankingExclusion] = []
    eligible: list[_EligibleCandidate] = []
    baseline_environment: tuple[int, dict[str, object]] | None = None

    for combination in record.combinations:
        if combination.status == RUN_STATUS_FAILED:
            exclusions.append(_excluded_failed(combination))
            continue
        if combination.status == RUN_STATUS_NOT_EXECUTED:
            exclusions.append(_excluded_not_executed(combination))
            continue
        if not root_exists:
            continue
        run_id = cast(str, combination.run_id)
        snapshot_id = cast(str, combination.data_snapshot_id)
        candidates = groups.get(run_id, [])
        if not candidates:
            anomalies.append(
                RankingAnomaly(
                    ordinal=combination.ordinal,
                    kind="package_missing",
                    message=(
                        f"未找到运行标识 {run_id} 的已发布结果包"
                    ),
                )
            )
            continue
        if len(candidates) > 1:
            names = "、".join(
                item.directory.name for item in candidates
            )
            anomalies.append(
                RankingAnomaly(
                    ordinal=combination.ordinal,
                    kind="package_duplicate",
                    message=(
                        f"运行标识 {run_id} 对应 {len(candidates)} 个"
                        f"可见结果包（{names}），拒绝任意选取"
                    ),
                )
            )
            continue
        candidate = candidates[0]
        if candidate.manifest is None:
            anomalies.append(
                RankingAnomaly(
                    ordinal=combination.ordinal,
                    kind="package_corrupt",
                    message=(
                        "结果包目录 "
                        f"{candidate.directory.name} 的 "
                        "manifest.json 无法读取或缺少有效运行标识"
                    ),
                )
            )
            continue
        try:
            _validate_safe_package_directory(
                candidate.directory, resolved_root
            )
            view = load_result_view(candidate.directory)
        except (
            FileNotFoundError,
            NotADirectoryError,
            OSError,
            ValueError,
        ) as exc:
            anomalies.append(
                RankingAnomaly(
                    ordinal=combination.ordinal,
                    kind="package_corrupt",
                    message=(
                        "结果包无法读取或校验失败："
                        f"{str(exc).strip() or type(exc).__name__}"
                    ),
                )
            )
            continue

        combo_anomalies: list[RankingAnomaly] = []

        def append_findings(
            findings: Sequence[tuple[str, str]],
            *,
            ordinal: int = combination.ordinal,
            target: list[RankingAnomaly] = combo_anomalies,
        ) -> None:
            for kind, message in findings:
                target.append(
                    RankingAnomaly(
                        ordinal=ordinal,
                        kind=kind,
                        message=message,
                    )
                )

        append_findings(
            _verify_manifest_against_record(
                record, combination, view
            )
        )
        manifest_schema = view.manifest.get(
            "schema_version", _MISSING
        )
        if not _strict_equal(
            manifest_schema, RESULT_SCHEMA_VERSION
        ):
            combo_anomalies.append(
                RankingAnomaly(
                    ordinal=combination.ordinal,
                    kind="environment_mismatch",
                    message=(
                        "结果包 schema 版本 "
                        f"{_render_value(manifest_schema)} "
                        "不受样本内排序核对支持（需要 "
                        f"{RESULT_SCHEMA_VERSION}）"
                    ),
                )
            )
        environment = _environment_of(view.manifest)
        if baseline_environment is None:
            baseline_environment = (
                combination.ordinal,
                environment,
            )
        else:
            baseline_ordinal, baseline = baseline_environment
            for diff in _diff_paths(
                baseline, environment, ""
            ):
                combo_anomalies.append(
                    RankingAnomaly(
                        ordinal=combination.ordinal,
                        kind="environment_mismatch",
                        message=(
                            "结果包运行环境与序号 "
                            f"{baseline_ordinal} 不一致：{diff}"
                        ),
                    )
                )

        record_metrics = combination.metrics
        if record_metrics is None:
            combo_anomalies.append(
                RankingAnomaly(
                    ordinal=combination.ordinal,
                    kind="metrics_mismatch",
                    message="运行记录已完成组合缺少 metrics",
                )
            )
        elif not _json_equal(record_metrics, view.metrics):
            diff = _metrics_diff_summary(
                record_metrics, view.metrics
            )
            combo_anomalies.append(
                RankingAnomaly(
                    ordinal=combination.ordinal,
                    kind="metrics_mismatch",
                    message=(
                        "结果包 metrics.json 内容与运行记录保存的"
                        f"指标不一致（差异：{diff}）"
                    ),
                )
            )
        if combo_anomalies:
            anomalies.extend(combo_anomalies)
            continue

        findings, defined, reason, raw_value, numeric = (
            _extract_target_metric(
                target_metric=record.target_metric,
                target_unit=target_unit,
                metrics_payload=view.metrics,
            )
        )
        if findings:
            append_findings(findings)
            anomalies.extend(combo_anomalies)
            continue
        if not defined:
            exclusions.append(
                _excluded_undefined(combination, reason)
            )
            continue
        assert raw_value is not None
        assert numeric is not None
        eligible.append(
            _EligibleCandidate(
                ordinal=combination.ordinal,
                parameters=combination.parameters,
                run_id=run_id,
                data_snapshot_id=snapshot_id,
                value=raw_value,
                numeric_value=numeric,
            )
        )

    exclusions.sort(key=lambda item: item.ordinal)
    ranked = (
        _sort_eligible(eligible, record.sort_direction)
        if not anomalies and eligible
        else ()
    )
    return ExperimentRanking(
        experiment_run_id=record.experiment_run_id,
        preview_experiment_id=record.preview_experiment_id,
        strategy_id=record.strategy_id,
        strategy_version=record.strategy_version,
        conditions=record.conditions,
        interval=record.interval,
        target_metric=record.target_metric,
        target_metric_unit=target_unit,
        sort_direction=record.sort_direction,
        completed_count=len(completed),
        expected_snapshot_id=expected_snapshot,
        anomalies=tuple(anomalies),
        ranked=ranked,
        excluded=tuple(exclusions),
    )
