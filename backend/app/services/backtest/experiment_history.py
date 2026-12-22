"""验证区间复用与调参追溯（issue #97）。

本模块只读扫描实验根下全部已发布冻结记录、样本外运行记录与失败重试记录，
按样本外验证区间（请求起止交易日）归组，给出可追溯的复用标记、相关实验与
验证记录，并区分首次验证、原配置失败重试、看过样本外结果后的改参复验与
同配置重复验证：

- 同一验证区间的多次冻结、换参后的新实验或同一冻结下的多次独立样本外验证
  都会被保留为区间使用事实；更换候选或新建实验不会抹掉或覆盖已有记录；
- 原配置失败重试是同一冻结候选的追加尝试，不计为区间复用；看过已有已完成
  样本外结果后的改参复验明确标为复用并列出相对前一验证的参数变化；
- 冻结、样本外运行与重试记录之间逐项核对标识、配置、区间、排名条件与状态，
  缺失引用、重复标识、损坏记录、链分叉 / 断链或实际会话不一致时拒绝且不写文件；
- 不访问行情库、数据库、结果包或当前策略声明，不执行策略，不修改任何文件；
  复用与改参标记仅作研究提示，不自动禁止实验、调整排序或替研究者作出取舍。
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.services.backtest.experiment import (
    ExperimentConditions,
    ExperimentInterval,
    serialize_parameter_value,
)
from app.services.backtest.experiment_freeze import (
    ExperimentFreezeRecord,
    parse_experiment_freeze_payload,
)
from app.services.backtest.experiment_out_of_sample import (
    STAGE_OUT_OF_SAMPLE,
    ExperimentOutOfSampleRunRecord,
    parse_experiment_out_of_sample_run_payload,
)
from app.services.backtest.experiment_retry import (
    PREVIOUS_ATTEMPT_KIND_EXPERIMENT_RETRY,
    PREVIOUS_ATTEMPT_KIND_OUT_OF_SAMPLE_RUN,
    ExperimentRetryRecord,
)
from app.services.backtest.experiment_retry_flow import (
    _load_retry_graph,
    _validate_retry_against_freeze,
    _validate_retry_against_out_of_sample,
    _verify_out_of_sample_matches_freeze,
)
from app.services.backtest.experiment_run import (
    RUN_STATUS_COMPLETED,
    RUN_STATUS_FAILED,
)
from app.services.backtest.experiment_store import (
    EXPERIMENT_FREEZE_FILENAME,
    discover_experiment_freeze_records,
    discover_experiment_out_of_sample_run_records,
)

__all__ = [
    "HISTORY_ATTEMPT_FAILURE_RETRY",
    "HISTORY_ATTEMPT_FIRST_VALIDATION",
    "HISTORY_ATTEMPT_PARAMETER_CHANGE_REVALIDATION",
    "HISTORY_ATTEMPT_SAME_CONFIG_REVALIDATION",
    "HISTORY_RESEARCH_HINT",
    "HistoryParameterChange",
    "IntervalHistoryAttempt",
    "IntervalHistoryFreeze",
    "ValidationIntervalHistory",
    "ValidationIntervalHistoryReport",
    "load_validation_interval_history",
]

#: 同一验证区间内首次出现的冻结与独立样本外验证。
HISTORY_ATTEMPT_FIRST_VALIDATION = "first_validation"
#: 对失败原尝试追加的原配置重试，不改变参数或冻结候选。
HISTORY_ATTEMPT_FAILURE_RETRY = "failure_retry"
#: 相对前一验证改变策略或参数后的复验（可能看过或未看过已完成结果）。
HISTORY_ATTEMPT_PARAMETER_CHANGE_REVALIDATION = (
    "parameter_change_revalidation"
)
#: 相对前一验证策略与参数完全相同的重复验证。
HISTORY_ATTEMPT_SAME_CONFIG_REVALIDATION = "same_config_revalidation"

#: 复用与改参标记的固定研究提示。
HISTORY_RESEARCH_HINT = (
    "复用与改参标记仅基于已发布实验记录作研究提示，"
    "不自动禁止实验、不调整排序、不替研究者作出取舍。"
)

_RECORD_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")


@dataclass(frozen=True, slots=True)
class HistoryParameterChange:
    """一次改参复验相对前一验证的策略或参数字段变化。"""

    field: str
    previous: int | str | None
    current: int | str | None

    def __post_init__(self) -> None:
        if not isinstance(self.field, str) or not self.field.strip():
            raise ValueError(
                f"变化字段名必须是非空字符串：{self.field!r}"
            )
        for label, value in (
            ("previous", self.previous),
            ("current", self.current),
        ):
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, (int, str))
            ):
                raise ValueError(
                    f"{label} 必须是整数、字符串或 null：{value!r}"
                )
        if self.previous == self.current:
            raise ValueError(
                f"参数变化字段 {self.field} 的前后值相同：{self.previous!r}"
            )


@dataclass(frozen=True, slots=True)
class IntervalHistoryFreeze:
    """同一验证区间内一份已发布冻结记录及其复验分类。"""

    freeze_id: str
    created_at: datetime
    experiment_run_id: str
    preview_experiment_id: str
    strategy_id: str
    strategy_version: str
    parameters: Mapping[str, int | Decimal]
    conditions: ExperimentConditions
    in_sample: ExperimentInterval
    out_of_sample: ExperimentInterval
    target_metric: str
    sort_direction: str
    selection_rationale: str
    classification: str
    reviewed_prior_result: bool
    parameter_changes: tuple[HistoryParameterChange, ...]
    original_attempt_count: int
    retry_count: int


@dataclass(frozen=True, slots=True)
class IntervalHistoryAttempt:
    """同一验证区间内一次样本外原尝试或原配置失败重试。"""

    attempt_id: str
    record_kind: str
    classification: str
    created_at: datetime
    freeze_id: str
    preview_experiment_id: str
    experiment_run_id: str
    strategy_id: str
    strategy_version: str
    parameters: Mapping[str, int | Decimal]
    target_metric: str
    sort_direction: str
    status: str
    run_id: str | None
    data_snapshot_id: str | None
    metrics: Mapping[str, Any] | None
    failure_reason: str | None
    previous_attempt_kind: str | None
    previous_attempt_id: str | None
    previous_failure_reason: str | None
    parameter_changes: tuple[HistoryParameterChange, ...]
    reviewed_prior_result: bool


@dataclass(frozen=True, slots=True)
class ValidationIntervalHistory:
    """一个样本外验证区间的完整复用与调参追溯历史。"""

    start_date: date
    end_date: date
    first_session: datetime
    last_session: datetime
    session_count: int
    reused: bool
    reuse_reason: str
    freeze_count: int
    original_attempt_count: int
    retry_count: int
    related_experiment_ids: tuple[str, ...]
    related_experiment_run_ids: tuple[str, ...]
    freezes: tuple[IntervalHistoryFreeze, ...]
    attempts: tuple[IntervalHistoryAttempt, ...]


@dataclass(frozen=True, slots=True)
class ValidationIntervalHistoryReport:
    """只读验证区间复用查询结果；可包含全部区间或按标识 / 区间筛选后的结果。"""

    experiment_root: Path
    freeze_id_filter: str | None
    out_of_sample_start_filter: date | None
    out_of_sample_end_filter: date | None
    intervals: tuple[ValidationIntervalHistory, ...]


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


def _require_filter_date(value: object, name: str) -> date:
    if isinstance(value, datetime) or not isinstance(value, date):
        raise ValueError(f"{name} 必须是 date：{value!r}")
    return value


def _serialized_parameters(
    parameters: Mapping[str, int | Decimal],
) -> dict[str, int | str]:
    return {
        name: serialize_parameter_value(parameters[name])
        for name in sorted(parameters)
    }


def _configuration_changes(
    previous: ExperimentFreezeRecord,
    current: ExperimentFreezeRecord,
) -> tuple[HistoryParameterChange, ...]:
    changes: list[HistoryParameterChange] = []
    if previous.strategy_id != current.strategy_id:
        changes.append(
            HistoryParameterChange(
                field="strategy_id",
                previous=previous.strategy_id,
                current=current.strategy_id,
            )
        )
    if previous.strategy_version != current.strategy_version:
        changes.append(
            HistoryParameterChange(
                field="strategy_version",
                previous=previous.strategy_version,
                current=current.strategy_version,
            )
        )
    previous_parameters = _serialized_parameters(previous.parameters)
    current_parameters = _serialized_parameters(current.parameters)
    for name in sorted(set(previous_parameters) | set(current_parameters)):
        old = previous_parameters.get(name)
        new = current_parameters.get(name)
        if old != new:
            changes.append(
                HistoryParameterChange(
                    field=f"parameters.{name}",
                    previous=old,
                    current=new,
                )
            )
    return tuple(changes)


def _parse_freeze_records(
    root: Path,
) -> tuple[ExperimentFreezeRecord, ...]:
    records: list[ExperimentFreezeRecord] = []
    paths: dict[str, Path] = {}
    for directory, payload in discover_experiment_freeze_records(root):
        try:
            record = parse_experiment_freeze_payload(payload)
        except ValueError as exc:
            raise ValueError(
                f"冻结记录 {directory.name} 校验失败：{exc}"
            ) from exc
        existing = paths.get(record.freeze_id)
        if existing is not None:
            raise ValueError(
                "冻结记录标识冲突："
                f"{record.freeze_id} 对应多个已发布冻结记录目录"
                f"（{existing.name}、{directory.name}），已停止"
            )
        paths[record.freeze_id] = directory
        records.append(record)
    records.sort(key=lambda item: (item.created_at, item.freeze_id))
    return tuple(records)


def _parse_out_of_sample_records(
    root: Path,
) -> tuple[ExperimentOutOfSampleRunRecord, ...]:
    records: list[ExperimentOutOfSampleRunRecord] = []
    paths: dict[str, Path] = {}
    for directory, payload in discover_experiment_out_of_sample_run_records(
        root
    ):
        try:
            record = parse_experiment_out_of_sample_run_payload(payload)
        except ValueError as exc:
            raise ValueError(
                f"样本外运行记录 {directory.name} 校验失败：{exc}"
            ) from exc
        existing = paths.get(record.out_of_sample_run_id)
        if existing is not None:
            raise ValueError(
                "样本外运行记录标识冲突："
                f"{record.out_of_sample_run_id} 对应多个已发布样本外运行记录"
                f"目录（{existing.name}、{directory.name}），已停止"
            )
        paths[record.out_of_sample_run_id] = directory
        records.append(record)
    records.sort(
        key=lambda item: (
            item.created_at,
            item.out_of_sample_run_id,
        )
    )
    return tuple(records)


def _validate_relationships(
    root: Path,
    freezes: tuple[ExperimentFreezeRecord, ...],
    oos_records: tuple[ExperimentOutOfSampleRunRecord, ...],
) -> tuple[
    dict[str, tuple[ExperimentOutOfSampleRunRecord, ...]],
    dict[str, tuple[ExperimentRetryRecord, ...]],
]:
    """核对所有冻结、样本外运行与重试记录的引用和固定配置一致性。"""
    freeze_by_id = {record.freeze_id: record for record in freezes}
    oos_by_id = {
        record.out_of_sample_run_id: record for record in oos_records
    }
    for record in oos_records:
        freeze = freeze_by_id.get(record.freeze_id)
        if freeze is None:
            raise ValueError(
                f"样本外运行记录 {record.out_of_sample_run_id} 引用了未知冻结"
                f"记录：{record.freeze_id}；实验根 {root} 下未找到匹配的 "
                f"{EXPERIMENT_FREEZE_FILENAME}"
            )
        try:
            _verify_out_of_sample_matches_freeze(record, freeze)
        except ValueError as exc:
            raise ValueError(
                f"样本外运行记录 {record.out_of_sample_run_id} 与冻结记录 "
                f"{freeze.freeze_id} 不一致：{exc}"
            ) from exc

    graph = _load_retry_graph(root)
    retries_by_freeze: dict[str, list[ExperimentRetryRecord]] = defaultdict(
        list
    )
    for _directory, retry in graph.records:
        if retry.stage != STAGE_OUT_OF_SAMPLE:
            continue
        root_key = graph.root_by_retry[retry.retry_id]
        if (
            root_key[0] != STAGE_OUT_OF_SAMPLE
            or root_key[1] != PREVIOUS_ATTEMPT_KIND_OUT_OF_SAMPLE_RUN
        ):
            raise ValueError(
                f"样本外重试记录 {retry.retry_id} 的前次引用根节点不是"
                "样本外运行记录或已损坏"
            )
        original_id = root_key[2]
        original = oos_by_id.get(original_id)
        if original is None:
            raise ValueError(
                f"样本外重试记录 {retry.retry_id} 引用了未知的样本外运行"
                f"记录：{original_id}"
            )
        chain = graph.chain_for_root(root_key)
        if chain:
            first = chain[0]
            if original.status != RUN_STATUS_FAILED:
                raise ValueError(
                    f"原样本外运行 {original_id} 状态为 {original.status}，"
                    "不是失败尝试，不能存在重试记录"
                )
            if (
                first.previous_attempt_kind
                != PREVIOUS_ATTEMPT_KIND_OUT_OF_SAMPLE_RUN
                or first.previous_attempt_id != original_id
            ):
                raise ValueError(
                    "首个样本外重试记录未正确关联原样本外运行或被损坏"
                )
            if first.previous_failure_reason != original.failure_reason:
                raise ValueError(
                    "首个样本外重试记录保留的前次失败原因与原样本外运行"
                    "不一致或记录已损坏"
                )
        _validate_retry_against_out_of_sample(retry, original)
        freeze = freeze_by_id.get(original.freeze_id)
        assert freeze is not None
        _validate_retry_against_freeze(retry, freeze)
        retries_by_freeze[freeze.freeze_id].append(retry)

    oos_by_freeze: dict[str, list[ExperimentOutOfSampleRunRecord]] = (
        defaultdict(list)
    )
    for record in oos_records:
        oos_by_freeze[record.freeze_id].append(record)
    return (
        {
            freeze_id: tuple(
                sorted(
                    records,
                    key=lambda item: (
                        item.created_at,
                        item.out_of_sample_run_id,
                    ),
                )
            )
            for freeze_id, records in oos_by_freeze.items()
        },
        {
            freeze_id: tuple(
                sorted(
                    records,
                    key=lambda item: (item.created_at, item.retry_id),
                )
            )
            for freeze_id, records in retries_by_freeze.items()
        },
    )


def _build_interval_history(
    freezes: tuple[ExperimentFreezeRecord, ...],
    oos_by_freeze: Mapping[
        str, tuple[ExperimentOutOfSampleRunRecord, ...]
    ],
    retries_by_freeze: Mapping[str, tuple[ExperimentRetryRecord, ...]],
) -> ValidationIntervalHistory:
    ordered = sorted(
        freezes, key=lambda item: (item.created_at, item.freeze_id)
    )
    reference_interval = ordered[0].out_of_sample
    for freeze in ordered[1:]:
        if freeze.out_of_sample.to_payload() != (
            reference_interval.to_payload()
        ):
            raise ValueError(
                "同一验证区间请求 "
                f"{reference_interval.start_date.isoformat()} → "
                f"{reference_interval.end_date.isoformat()} 的冻结记录实际"
                "会话不一致："
                f"{ordered[0].freeze_id} 与 {freeze.freeze_id}，已停止"
            )

    attempt_meta: list[tuple[str, str, datetime, str]] = []
    seen_attempt_ids: dict[str, str] = {}
    for freeze in ordered:
        for record in oos_by_freeze.get(freeze.freeze_id, ()):
            existing = seen_attempt_ids.get(record.out_of_sample_run_id)
            if existing is not None:
                raise ValueError(
                    "验证区间内样本外尝试标识冲突："
                    f"{record.out_of_sample_run_id} 同时出现在 {existing} 与 "
                    f"样本外运行记录，已停止"
                )
            seen_attempt_ids[record.out_of_sample_run_id] = "样本外运行记录"
            attempt_meta.append(
                (
                    record.out_of_sample_run_id,
                    record.status,
                    record.created_at,
                    freeze.freeze_id,
                )
            )
        for retry in retries_by_freeze.get(freeze.freeze_id, ()):
            existing = seen_attempt_ids.get(retry.retry_id)
            if existing is not None:
                raise ValueError(
                    "验证区间内样本外尝试标识冲突："
                    f"{retry.retry_id} 同时出现在 {existing} 与重试记录，"
                    "已停止"
                )
            seen_attempt_ids[retry.retry_id] = "重试记录"
            attempt_meta.append(
                (
                    retry.retry_id,
                    retry.status,
                    retry.created_at,
                    freeze.freeze_id,
                )
            )

    def has_prior_completed_attempt(
        attempt_id: str, created_at: datetime
    ) -> bool:
        return any(
            meta_id != attempt_id
            and status == RUN_STATUS_COMPLETED
            and meta_created_at <= created_at
            for meta_id, status, meta_created_at, _freeze_id in attempt_meta
        )

    def has_prior_result_for_freeze(
        freeze: ExperimentFreezeRecord,
    ) -> bool:
        return any(
            status == RUN_STATUS_COMPLETED
            and meta_created_at <= freeze.created_at
            for _meta_id, status, meta_created_at, meta_freeze_id in attempt_meta
            if meta_freeze_id != freeze.freeze_id
        )

    freeze_entries: list[IntervalHistoryFreeze] = []
    attempts: list[IntervalHistoryAttempt] = []
    previous: ExperimentFreezeRecord | None = None
    for freeze in ordered:
        if previous is None:
            classification = HISTORY_ATTEMPT_FIRST_VALIDATION
            changes: tuple[HistoryParameterChange, ...] = ()
        else:
            changes = _configuration_changes(previous, freeze)
            classification = (
                HISTORY_ATTEMPT_PARAMETER_CHANGE_REVALIDATION
                if changes
                else HISTORY_ATTEMPT_SAME_CONFIG_REVALIDATION
            )
        reviewed_prior_result = has_prior_result_for_freeze(freeze)
        originals = oos_by_freeze.get(freeze.freeze_id, ())
        retries = retries_by_freeze.get(freeze.freeze_id, ())
        freeze_entries.append(
            IntervalHistoryFreeze(
                freeze_id=freeze.freeze_id,
                created_at=freeze.created_at,
                experiment_run_id=freeze.experiment_run_id,
                preview_experiment_id=freeze.preview_experiment_id,
                strategy_id=freeze.strategy_id,
                strategy_version=freeze.strategy_version,
                parameters=freeze.parameters,
                conditions=freeze.conditions,
                in_sample=freeze.in_sample,
                out_of_sample=freeze.out_of_sample,
                target_metric=freeze.target_metric,
                sort_direction=freeze.sort_direction,
                selection_rationale=freeze.selection_rationale,
                classification=classification,
                reviewed_prior_result=reviewed_prior_result,
                parameter_changes=changes,
                original_attempt_count=len(originals),
                retry_count=len(retries),
            )
        )
        for index, record in enumerate(originals):
            if index == 0:
                attempt_classification = classification
                attempt_changes = (
                    changes
                    if classification
                    == HISTORY_ATTEMPT_PARAMETER_CHANGE_REVALIDATION
                    else ()
                )
                if (
                    attempt_classification
                    == HISTORY_ATTEMPT_PARAMETER_CHANGE_REVALIDATION
                ):
                    attempt_reviewed = reviewed_prior_result
                else:
                    attempt_reviewed = has_prior_completed_attempt(
                        record.out_of_sample_run_id, record.created_at
                    )
            else:
                attempt_classification = (
                    HISTORY_ATTEMPT_SAME_CONFIG_REVALIDATION
                )
                attempt_changes = ()
                attempt_reviewed = has_prior_completed_attempt(
                    record.out_of_sample_run_id, record.created_at
                )
            attempts.append(
                IntervalHistoryAttempt(
                    attempt_id=record.out_of_sample_run_id,
                    record_kind=PREVIOUS_ATTEMPT_KIND_OUT_OF_SAMPLE_RUN,
                    classification=attempt_classification,
                    created_at=record.created_at,
                    freeze_id=freeze.freeze_id,
                    preview_experiment_id=record.preview_experiment_id,
                    experiment_run_id=record.experiment_run_id,
                    strategy_id=record.strategy_id,
                    strategy_version=record.strategy_version,
                    parameters=record.parameters,
                    target_metric=record.target_metric,
                    sort_direction=record.sort_direction,
                    status=record.status,
                    run_id=record.run_id,
                    data_snapshot_id=record.data_snapshot_id,
                    metrics=record.metrics,
                    failure_reason=record.failure_reason,
                    previous_attempt_kind=None,
                    previous_attempt_id=None,
                    previous_failure_reason=None,
                    parameter_changes=attempt_changes,
                    reviewed_prior_result=attempt_reviewed,
                )
            )
        for retry in retries:
            attempts.append(
                IntervalHistoryAttempt(
                    attempt_id=retry.retry_id,
                    record_kind=PREVIOUS_ATTEMPT_KIND_EXPERIMENT_RETRY,
                    classification=HISTORY_ATTEMPT_FAILURE_RETRY,
                    created_at=retry.created_at,
                    freeze_id=freeze.freeze_id,
                    preview_experiment_id=retry.preview_experiment_id,
                    experiment_run_id=retry.experiment_run_id,
                    strategy_id=retry.strategy_id,
                    strategy_version=retry.strategy_version,
                    parameters=retry.parameters,
                    target_metric=retry.target_metric,
                    sort_direction=retry.sort_direction,
                    status=retry.status,
                    run_id=retry.run_id,
                    data_snapshot_id=retry.data_snapshot_id,
                    metrics=retry.metrics,
                    failure_reason=retry.failure_reason,
                    previous_attempt_kind=retry.previous_attempt_kind,
                    previous_attempt_id=retry.previous_attempt_id,
                    previous_failure_reason=retry.previous_failure_reason,
                    parameter_changes=(),
                    reviewed_prior_result=has_prior_completed_attempt(
                        retry.retry_id, retry.created_at
                    ),
                )
            )
        previous = freeze

    attempts.sort(
        key=lambda item: (
            item.created_at,
            0
            if item.record_kind == PREVIOUS_ATTEMPT_KIND_OUT_OF_SAMPLE_RUN
            else 1,
            item.attempt_id,
        )
    )
    original_attempt_count = sum(
        len(oos_by_freeze.get(freeze.freeze_id, ()))
        for freeze in ordered
    )
    retry_count = sum(
        len(retries_by_freeze.get(freeze.freeze_id, ()))
        for freeze in ordered
    )
    freeze_count = len(ordered)
    max_originals_per_freeze = max(
        (
            len(oos_by_freeze.get(freeze.freeze_id, ()))
            for freeze in ordered
        ),
        default=0,
    )
    total_attempt_count = original_attempt_count + retry_count
    reused = freeze_count > 1 or total_attempt_count > 1
    related_experiment_ids = tuple(
        dict.fromkeys(freeze.preview_experiment_id for freeze in ordered)
    )
    related_experiment_run_ids = tuple(
        dict.fromkeys(freeze.experiment_run_id for freeze in ordered)
    )
    if freeze_count > 1:
        parts: list[str] = [
            "同一验证区间存在 "
            f"{freeze_count} 个冻结记录（涉及 "
            f"{len(related_experiment_ids)} 个实验）"
        ]
        if max_originals_per_freeze > 1:
            parts.append("同一冻结记录下存在多次独立样本外验证尝试")
        parts.append(
            f"共 {original_attempt_count} 次独立样本外验证、"
            f"{retry_count} 次原配置失败重试"
        )
        reuse_reason = "；".join(parts) + "；标记为已复用"
    elif total_attempt_count > 1 and original_attempt_count > 1:
        reuse_reason = (
            "同一冻结记录下存在多次独立样本外验证尝试："
            f"共 {original_attempt_count} 次独立样本外验证、"
            f"{retry_count} 次原配置失败重试；标记为已复用"
        )
    elif retry_count > 0:
        reuse_reason = (
            "该验证区间已进行 "
            f"{original_attempt_count} 次独立样本外验证，并追加 "
            f"{retry_count} 次原配置失败重试（同一冻结候选续试，"
            "不改变参数；复验分类中与原配置重试及改参复验区分）；"
            "标记为已复用"
        )
    elif original_attempt_count == 0:
        reuse_reason = (
            "该验证区间仅有 1 个冻结记录，尚无独立样本外验证尝试；"
            "标记为未复用"
        )
    else:
        reuse_reason = (
            "该验证区间仅有 1 个冻结记录与 "
            f"{original_attempt_count} 次独立样本外验证；"
            "标记为未复用"
        )
    return ValidationIntervalHistory(
        start_date=reference_interval.start_date,
        end_date=reference_interval.end_date,
        first_session=reference_interval.first_session,
        last_session=reference_interval.last_session,
        session_count=reference_interval.session_count,
        reused=reused,
        reuse_reason=reuse_reason,
        freeze_count=freeze_count,
        original_attempt_count=original_attempt_count,
        retry_count=retry_count,
        related_experiment_ids=related_experiment_ids,
        related_experiment_run_ids=related_experiment_run_ids,
        freezes=tuple(freeze_entries),
        attempts=tuple(attempts),
    )


def load_validation_interval_history(
    experiment_root: Path | str,
    *,
    freeze_id: str | None = None,
    out_of_sample_start: date | None = None,
    out_of_sample_end: date | None = None,
) -> ValidationIntervalHistoryReport:
    """只读加载验证区间复用与调参追溯历史。

    可按冻结标识定位该冻结所在验证区间并查回同区间全部记录，或按显式样本外
    起止交易日筛选；两者不能同时使用，起止必须成对给出。未提供筛选时返回全部
    已发布验证区间。只读扫描已发布的冻结、样本外运行与失败重试记录并逐项核对
    引用与固定配置，不访问行情库、数据库、结果包或当前策略声明，不改写文件。

    :raises ValueError: 筛选参数非法、实验记录损坏 / 冲突 / 断链、实际会话
        不一致或显式筛选未找到匹配区间
    :raises NotADirectoryError: 实验根路径存在但不是目录
    """
    if freeze_id is not None:
        if out_of_sample_start is not None or out_of_sample_end is not None:
            raise ValueError(
                "不能同时按冻结标识与样本外区间筛选验证历史；"
                "请只提供其中一种条件"
            )
        if (
            not isinstance(freeze_id, str)
            or _RECORD_ID_PATTERN.fullmatch(freeze_id) is None
        ):
            raise ValueError(
                "freeze_id 必须是 32 位小写十六进制 UUID："
                f"{freeze_id!r}"
            )
    if (out_of_sample_start is None) != (out_of_sample_end is None):
        raise ValueError(
            "按验证区间筛选时必须同时提供 out_of_sample_start 与 "
            "out_of_sample_end"
        )
    start_date = (
        None
        if out_of_sample_start is None
        else _require_filter_date(
            out_of_sample_start, "out_of_sample_start"
        )
    )
    end_date = (
        None
        if out_of_sample_end is None
        else _require_filter_date(out_of_sample_end, "out_of_sample_end")
    )
    if (
        start_date is not None
        and end_date is not None
        and start_date > end_date
    ):
        raise ValueError(
            f"验证区间起止逆序：{start_date.isoformat()} 不能晚于 "
            f"{end_date.isoformat()}"
        )

    root = _experiment_root_path(experiment_root)
    if not root.exists():
        raise ValueError(f"实验根目录不存在：{root}")
    if not root.is_dir():
        raise NotADirectoryError(f"实验根路径不是目录：{root}")
    freezes = _parse_freeze_records(root)
    oos_records = _parse_out_of_sample_records(root)
    oos_by_freeze, retries_by_freeze = _validate_relationships(
        root, freezes, oos_records
    )

    grouped: dict[
        tuple[date, date], list[ExperimentFreezeRecord]
    ] = defaultdict(list)
    for freeze in freezes:
        key = (
            freeze.out_of_sample.start_date,
            freeze.out_of_sample.end_date,
        )
        grouped[key].append(freeze)
    histories = {
        key: _build_interval_history(
            tuple(grouped[key]), oos_by_freeze, retries_by_freeze
        )
        for key in sorted(grouped)
    }

    selected: list[ValidationIntervalHistory]
    if freeze_id is not None:
        matching = next(
            (record for record in freezes if record.freeze_id == freeze_id),
            None,
        )
        if matching is None:
            raise ValueError(
                f"未知冻结标识：{freeze_id}；实验根 {root} 下未找到匹配的 "
                f"{EXPERIMENT_FREEZE_FILENAME}"
            )
        key = (
            matching.out_of_sample.start_date,
            matching.out_of_sample.end_date,
        )
        selected = [histories[key]]
    elif start_date is not None and end_date is not None:
        key = (start_date, end_date)
        if key not in histories:
            raise ValueError(
                "未找到验证区间 "
                f"{start_date.isoformat()} → {end_date.isoformat()} 的"
                f"已发布实验记录；实验根 {root}"
            )
        selected = [histories[key]]
    else:
        selected = [histories[key] for key in sorted(histories)]
    return ValidationIntervalHistoryReport(
        experiment_root=root,
        freeze_id_filter=freeze_id,
        out_of_sample_start_filter=start_date,
        out_of_sample_end_filter=end_date,
        intervals=tuple(selected),
    )
