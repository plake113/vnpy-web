"""实验失败重试尝试的不可变记录（issue #96）。

失败重试不覆盖原实验预览、样本内运行、冻结或样本外运行记录，而是每次追加一条
独立的 ``experiment-retry.json``：

- 按阶段（样本内 / 样本外）、原实验运行与目标组合定位前一次失败尝试；
- 保留策略版本、规范化参数、固定运行条件、区间、目标指标与排序方向，并显式
  关联前一次尝试及其失败原因；
- 成功重试记录独立运行标识、行情快照与完整指标；失败重试保留可读失败原因且
  不记录运行标识、快照或指标，确保失败不会被标为已验证成功。

本模块只定义记录契约与严格解析，不访问实验根目录、行情库或数据库。
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from app.services.backtest.encoding import format_utc_datetime
from app.services.backtest.experiment import (
    ExperimentCombination,
    ExperimentConditions,
    ExperimentInterval,
    validate_experiment_ranking,
)
from app.services.backtest.experiment_out_of_sample import STAGE_OUT_OF_SAMPLE
from app.services.backtest.experiment_run import (
    RUN_STATUS_COMPLETED,
    RUN_STATUS_FAILED,
    STAGE_IN_SAMPLE,
    _normalize_metrics,
    _parse_conditions,
    _parse_int,
    _parse_interval,
    _parse_serialized_parameters,
    _parse_utc_datetime,
    _require_keys,
    _require_mapping,
    _require_non_empty_str,
    _serialize_parameters,
)

__all__ = [
    "EXPERIMENT_RETRY_SCHEMA",
    "EXPERIMENT_RETRY_SCHEMA_VERSION",
    "PREVIOUS_ATTEMPT_KIND_EXPERIMENT_RETRY",
    "PREVIOUS_ATTEMPT_KIND_IN_SAMPLE_COMBINATION",
    "PREVIOUS_ATTEMPT_KIND_OUT_OF_SAMPLE_RUN",
    "RETRY_STATUSES",
    "STAGE_OUT_OF_SAMPLE",
    "STAGE_IN_SAMPLE",
    "ExperimentRetryRecord",
    "parse_experiment_retry_payload",
]

#: 重试尝试记录 schema 标识与版本；契约变化时递增版本，未知版本拒绝。
EXPERIMENT_RETRY_SCHEMA = "backtest.experiment_retry"
EXPERIMENT_RETRY_SCHEMA_VERSION = 1

#: 前一次尝试的类型：样本内批量运行组合、样本外运行或更早的重试尝试。
PREVIOUS_ATTEMPT_KIND_IN_SAMPLE_COMBINATION = "experiment_run_combination"
PREVIOUS_ATTEMPT_KIND_OUT_OF_SAMPLE_RUN = "out_of_sample_run"
PREVIOUS_ATTEMPT_KIND_EXPERIMENT_RETRY = "experiment_retry"

RETRY_STATUSES = frozenset({RUN_STATUS_COMPLETED, RUN_STATUS_FAILED})

_PREVIOUS_ATTEMPT_KINDS = frozenset(
    {
        PREVIOUS_ATTEMPT_KIND_IN_SAMPLE_COMBINATION,
        PREVIOUS_ATTEMPT_KIND_OUT_OF_SAMPLE_RUN,
        PREVIOUS_ATTEMPT_KIND_EXPERIMENT_RETRY,
    }
)

_RECORD_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")

_RETRY_RECORD_KEYS = (
    "schema",
    "schema_version",
    "retry_id",
    "created_at",
    "stage",
    "freeze_id",
    "experiment_run_id",
    "preview_experiment_id",
    "combination_ordinal",
    "strategy",
    "parameters",
    "conditions",
    "interval",
    "ranking",
    "previous_attempt_kind",
    "previous_attempt_id",
    "previous_failure_reason",
    "status",
    "run_id",
    "data_snapshot_id",
    "metrics",
    "failure_reason",
)

_STRATEGY_KEYS = ("id", "version")
_RANKING_KEYS = ("target_metric", "sort_direction")


def _require_record_id(value: object, name: str) -> str:
    text = _require_non_empty_str(value, name)
    if _RECORD_ID_PATTERN.fullmatch(text) is None:
        raise ValueError(
            f"{name} 必须是 32 位小写十六进制 UUID：{text!r}"
        )
    return text


@dataclass(frozen=True, slots=True)
class ExperimentRetryRecord:
    """一次实验失败重试尝试的不可变记录。"""

    retry_id: str
    created_at: datetime
    stage: str
    experiment_run_id: str
    preview_experiment_id: str
    combination_ordinal: int
    strategy_id: str
    strategy_version: str
    parameters: Mapping[str, int | Decimal]
    conditions: ExperimentConditions
    interval: ExperimentInterval
    target_metric: str
    sort_direction: str
    previous_attempt_kind: str
    previous_attempt_id: str
    previous_failure_reason: str
    status: str
    freeze_id: str | None = None
    run_id: str | None = None
    data_snapshot_id: str | None = None
    metrics: Mapping[str, Any] | None = None
    failure_reason: str | None = None
    schema_version: int = EXPERIMENT_RETRY_SCHEMA_VERSION

    def __post_init__(self) -> None:
        _require_record_id(self.retry_id, "retry_id")
        _require_record_id(self.experiment_run_id, "experiment_run_id")
        _require_record_id(
            self.preview_experiment_id, "preview_experiment_id"
        )
        if (
            not isinstance(self.created_at, datetime)
            or self.created_at.tzinfo is None
            or self.created_at.utcoffset() is None
        ):
            raise ValueError(
                f"created_at 必须是带时区的 datetime：{self.created_at!r}"
            )
        if self.stage not in (STAGE_IN_SAMPLE, STAGE_OUT_OF_SAMPLE):
            raise ValueError(
                f"stage 必须是 {STAGE_IN_SAMPLE} 或 {STAGE_OUT_OF_SAMPLE}："
                f"{self.stage!r}"
            )
        freeze_id = (
            None
            if self.freeze_id is None
            else _require_record_id(self.freeze_id, "freeze_id")
        )
        if self.stage == STAGE_IN_SAMPLE and freeze_id is not None:
            raise ValueError("样本内重试记录不能包含 freeze_id")
        if self.stage == STAGE_OUT_OF_SAMPLE and freeze_id is None:
            raise ValueError("样本外重试记录必须提供 freeze_id")
        _parse_int(
            self.combination_ordinal,
            "combination_ordinal",
            minimum=1,
        )
        _require_non_empty_str(self.strategy_id, "strategy_id")
        _require_non_empty_str(self.strategy_version, "strategy_version")
        combination = ExperimentCombination(
            ordinal=self.combination_ordinal,
            parameters=self.parameters,
        )
        if not isinstance(self.conditions, ExperimentConditions):
            raise ValueError(
                f"conditions 必须是 ExperimentConditions：{self.conditions!r}"
            )
        if not isinstance(self.interval, ExperimentInterval):
            raise ValueError(
                f"interval 必须是 ExperimentInterval：{self.interval!r}"
            )
        target_metric, sort_direction = validate_experiment_ranking(
            self.target_metric, self.sort_direction
        )
        if self.previous_attempt_kind not in _PREVIOUS_ATTEMPT_KINDS:
            raise ValueError(
                "previous_attempt_kind 必须是 "
                f"{', '.join(sorted(_PREVIOUS_ATTEMPT_KINDS))}："
                f"{self.previous_attempt_kind!r}"
            )
        previous_attempt_id = _require_record_id(
            self.previous_attempt_id, "previous_attempt_id"
        )
        previous_failure_reason = _require_non_empty_str(
            self.previous_failure_reason, "previous_failure_reason"
        )
        if (
            self.previous_attempt_kind
            == PREVIOUS_ATTEMPT_KIND_IN_SAMPLE_COMBINATION
        ):
            if self.stage != STAGE_IN_SAMPLE:
                raise ValueError(
                    "experiment_run_combination 只能用于样本内重试记录"
                )
            if previous_attempt_id != self.experiment_run_id:
                raise ValueError(
                    "样本内组合重试的前一次尝试标识必须等于 "
                    "experiment_run_id"
                )
        if (
            self.previous_attempt_kind
            == PREVIOUS_ATTEMPT_KIND_OUT_OF_SAMPLE_RUN
            and self.stage != STAGE_OUT_OF_SAMPLE
        ):
            raise ValueError(
                "out_of_sample_run 只能用于样本外重试记录"
            )
        if self.status not in RETRY_STATUSES:
            raise ValueError(
                "status 必须是 "
                f"{', '.join(sorted(RETRY_STATUSES))}：{self.status!r}"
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
            else _require_non_empty_str(
                self.failure_reason, "failure_reason"
            )
        )
        metrics = _normalize_metrics(self.metrics)
        if self.status == RUN_STATUS_COMPLETED:
            if run_id is None or snapshot_id is None or metrics is None:
                raise ValueError(
                    "已完成重试必须提供 run_id、data_snapshot_id 与 metrics"
                )
            if failure_reason is not None:
                raise ValueError("已完成重试不能包含 failure_reason")
        else:
            if failure_reason is None:
                raise ValueError("失败重试必须提供 failure_reason")
            if (
                run_id is not None
                or snapshot_id is not None
                or metrics is not None
            ):
                raise ValueError(
                    "失败重试不应包含 run_id、data_snapshot_id 或 metrics"
                )
        if (
            isinstance(self.schema_version, bool)
            or not isinstance(self.schema_version, int)
            or self.schema_version != EXPERIMENT_RETRY_SCHEMA_VERSION
        ):
            raise ValueError(
                "schema_version 必须是当前重试记录版本 "
                f"{EXPERIMENT_RETRY_SCHEMA_VERSION}：{self.schema_version!r}"
            )
        object.__setattr__(self, "freeze_id", freeze_id)
        object.__setattr__(self, "parameters", combination.parameters)
        object.__setattr__(self, "target_metric", target_metric)
        object.__setattr__(self, "sort_direction", sort_direction)
        object.__setattr__(
            self, "previous_attempt_id", previous_attempt_id
        )
        object.__setattr__(
            self, "previous_failure_reason", previous_failure_reason
        )
        object.__setattr__(self, "run_id", run_id)
        object.__setattr__(self, "data_snapshot_id", snapshot_id)
        object.__setattr__(self, "failure_reason", failure_reason)
        object.__setattr__(self, "metrics", metrics)
        object.__setattr__(
            self, "created_at", self.created_at.astimezone(UTC)
        )

    def to_payload(self) -> dict[str, Any]:
        return {
            "schema": EXPERIMENT_RETRY_SCHEMA,
            "schema_version": self.schema_version,
            "retry_id": self.retry_id,
            "created_at": format_utc_datetime(
                self.created_at, name="created_at"
            ),
            "stage": self.stage,
            "freeze_id": self.freeze_id,
            "experiment_run_id": self.experiment_run_id,
            "preview_experiment_id": self.preview_experiment_id,
            "combination_ordinal": self.combination_ordinal,
            "strategy": {
                "id": self.strategy_id,
                "version": self.strategy_version,
            },
            "parameters": _serialize_parameters(self.parameters),
            "conditions": self.conditions.to_payload(),
            "interval": self.interval.to_payload(),
            "ranking": {
                "target_metric": self.target_metric,
                "sort_direction": self.sort_direction,
            },
            "previous_attempt_kind": self.previous_attempt_kind,
            "previous_attempt_id": self.previous_attempt_id,
            "previous_failure_reason": self.previous_failure_reason,
            "status": self.status,
            "run_id": self.run_id,
            "data_snapshot_id": self.data_snapshot_id,
            "metrics": None if self.metrics is None else dict(self.metrics),
            "failure_reason": self.failure_reason,
        }


def parse_experiment_retry_payload(
    payload_value: object,
) -> ExperimentRetryRecord:
    """解析并严格校验一份已发布 ``experiment-retry.json`` 内容。"""
    payload = _require_mapping(payload_value, "重试记录")
    schema = payload.get("schema")
    if schema != EXPERIMENT_RETRY_SCHEMA:
        raise ValueError(f"不支持的重试记录 schema：{schema!r}")
    schema_version = payload.get("schema_version")
    if isinstance(schema_version, bool) or not isinstance(schema_version, int):
        raise ValueError(
            f"重试记录 schema_version 必须是整数：{schema_version!r}"
        )
    if schema_version != EXPERIMENT_RETRY_SCHEMA_VERSION:
        raise ValueError(
            f"不支持的重试记录 schema_version：{schema_version!r}"
            f"（当前仅支持 {EXPERIMENT_RETRY_SCHEMA_VERSION}）"
        )
    _require_keys(payload, _RETRY_RECORD_KEYS, "重试记录")
    retry_id = _require_record_id(payload["retry_id"], "retry_id")
    created_at = _parse_utc_datetime(payload["created_at"], "created_at")
    stage = _require_non_empty_str(payload["stage"], "stage")
    if stage not in (STAGE_IN_SAMPLE, STAGE_OUT_OF_SAMPLE):
        raise ValueError(
            f"重试记录 stage 必须是 {STAGE_IN_SAMPLE} 或 "
            f"{STAGE_OUT_OF_SAMPLE}：{stage!r}"
        )
    freeze_id = (
        None
        if payload["freeze_id"] is None
        else _require_record_id(payload["freeze_id"], "freeze_id")
    )
    experiment_run_id = _require_record_id(
        payload["experiment_run_id"], "experiment_run_id"
    )
    preview_experiment_id = _require_record_id(
        payload["preview_experiment_id"], "preview_experiment_id"
    )
    combination_ordinal = _parse_int(
        payload["combination_ordinal"],
        "combination_ordinal",
        minimum=1,
    )
    strategy = _require_mapping(payload["strategy"], "strategy")
    _require_keys(strategy, _STRATEGY_KEYS, "strategy")
    strategy_id = _require_non_empty_str(strategy["id"], "strategy.id")
    strategy_version = _require_non_empty_str(
        strategy["version"], "strategy.version"
    )
    parameters_raw = _require_mapping(payload["parameters"], "parameters")
    parameters = _parse_serialized_parameters(parameters_raw, "parameters")
    if _serialize_parameters(parameters) != dict(parameters_raw):
        raise ValueError("重试记录 parameters 与规范编码不一致或已损坏")
    conditions = _parse_conditions(payload["conditions"])
    interval = _parse_interval(payload["interval"], "interval")
    ranking = _require_mapping(payload["ranking"], "ranking")
    _require_keys(ranking, _RANKING_KEYS, "ranking")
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
        raise ValueError(f"重试记录排序配置非法：{exc}") from exc
    previous_attempt_kind = _require_non_empty_str(
        payload["previous_attempt_kind"], "previous_attempt_kind"
    )
    previous_attempt_id = _require_record_id(
        payload["previous_attempt_id"], "previous_attempt_id"
    )
    previous_failure_reason = _require_non_empty_str(
        payload["previous_failure_reason"], "previous_failure_reason"
    )
    status = _require_non_empty_str(payload["status"], "status")
    if status not in RETRY_STATUSES:
        raise ValueError(
            "重试记录 status 必须是 "
            f"{', '.join(sorted(RETRY_STATUSES))}：{status!r}"
        )
    run_id = (
        None
        if payload["run_id"] is None
        else _require_non_empty_str(payload["run_id"], "run_id")
    )
    data_snapshot_id = (
        None
        if payload["data_snapshot_id"] is None
        else _require_non_empty_str(
            payload["data_snapshot_id"], "data_snapshot_id"
        )
    )
    metrics = _normalize_metrics(payload["metrics"])
    failure_reason = (
        None
        if payload["failure_reason"] is None
        else _require_non_empty_str(
            payload["failure_reason"], "failure_reason"
        )
    )
    try:
        record = ExperimentRetryRecord(
            retry_id=retry_id,
            created_at=created_at,
            stage=stage,
            freeze_id=freeze_id,
            experiment_run_id=experiment_run_id,
            preview_experiment_id=preview_experiment_id,
            combination_ordinal=combination_ordinal,
            strategy_id=strategy_id,
            strategy_version=strategy_version,
            parameters=parameters,
            conditions=conditions,
            interval=interval,
            target_metric=target_metric,
            sort_direction=sort_direction,
            previous_attempt_kind=previous_attempt_kind,
            previous_attempt_id=previous_attempt_id,
            previous_failure_reason=previous_failure_reason,
            status=status,
            run_id=run_id,
            data_snapshot_id=data_snapshot_id,
            metrics=metrics,
            failure_reason=failure_reason,
            schema_version=schema_version,
        )
    except ValueError as exc:
        raise ValueError(f"重试记录非法：{exc}") from exc
    if record.to_payload() != dict(payload):
        raise ValueError("重试记录与规范格式不一致或已损坏")
    return record
