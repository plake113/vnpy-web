"""候选参数显式选择与冻结记录（issue #93）。

研究者只能依据已发布的样本内批量运行记录与对应结果包，显式选择本轮合格候选中的
一组并保存选择依据，再把本次验证的全部条件固定为独立不可变冻结记录：

- 选择必须显式给出组合序号与非空选择依据；组合不在当前运行记录、状态为失败、
  预览判定无效（未执行）或目标指标无定义均明确拒绝，不自动回退到排名首位；
- 冻结前只读核对运行记录、预览记录与结果包（复用样本内排序的快照与一致性校验），
  不访问行情库或数据库，也不读取样本外参考日历或样本外价格；
- 冻结记录固定策略标识与版本、规范化参数、固定运行条件、样本内 / 样本外两个区间、
  样本内结果运行标识与行情快照、目标指标及单位、排序方向与选择依据；
- 冻结记录发布由 :mod:`app.services.backtest.experiment_store` 以隐藏临时目录 +
  不覆盖原子改名完成，失败不留下半成品，已有记录与结果包保持不变。
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from app.domain.strategy_registry import (
    StrategyDescriptor,
    validate_strategy_lookback_bars,
    validate_strategy_parameters,
)
from app.services.backtest.encoding import canonical_decimal, format_utc_datetime
from app.services.backtest.experiment import (
    ExperimentCombination,
    ExperimentConditions,
    ExperimentInterval,
    serialize_parameter_value,
    validate_experiment_ranking,
)
from app.services.backtest.experiment_rank import (
    ExperimentRanking,
    RankedCombination,
)
from app.services.backtest.experiment_run import (
    RUN_STATUS_COMPLETED,
    RUN_STATUS_FAILED,
    RUN_STATUS_NOT_EXECUTED,
    ExperimentRunCombination,
    ExperimentRunRecord,
    LoadedExperimentPreview,
    _parse_conditions,
    _parse_int,
    _parse_interval,
    _parse_serialized_parameters,
    _parse_utc_datetime,
    _require_keys,
    _require_mapping,
    _require_non_empty_str,
)
from app.services.backtest.metrics import METRIC_UNITS

__all__ = [
    "EXPERIMENT_FREEZE_SCHEMA",
    "EXPERIMENT_FREEZE_SCHEMA_VERSION",
    "FrozenInSampleResult",
    "ExperimentFreezeRecord",
    "build_experiment_freeze_record",
    "parse_experiment_freeze_payload",
    "validate_experiment_freeze_descriptor",
    "verify_experiment_freeze_against_sources",
]

#: 冻结记录的 schema 标识与版本；字段契约变化时递增版本，未知版本拒绝。
EXPERIMENT_FREEZE_SCHEMA = "backtest.experiment_freeze"
EXPERIMENT_FREEZE_SCHEMA_VERSION = 1

_RECORD_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")

#: 以 JSON 整数编码的指标单位（与指标口径约定一致）。
_INTEGER_METRIC_UNITS = frozenset({"count", "sessions_count", "sigma"})

_FREEZE_RECORD_KEYS = (
    "schema",
    "schema_version",
    "freeze_id",
    "created_at",
    "experiment_run_id",
    "preview_experiment_id",
    "strategy",
    "parameters",
    "conditions",
    "intervals",
    "ranking",
    "in_sample_result",
    "selection_rationale",
)

_RESULT_KEYS = (
    "run_id",
    "data_snapshot_id",
    "ordinal",
    "rank",
    "target_metric_value",
    "target_metric_unit",
)

_STRATEGY_KEYS = ("id", "version")
_RANKING_KEYS = ("target_metric", "sort_direction")
_INTERVAL_KEYS = ("in_sample", "out_of_sample")


def _require_positive_int(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} 必须是整数：{value!r}")
    if value <= 0:
        raise ValueError(f"{name} 必须为正整数：{value!r}")
    return value


def _serialize_parameters(
    parameters: Mapping[str, int | Decimal],
) -> dict[str, int | str]:
    return {
        name: serialize_parameter_value(parameters[name])
        for name in sorted(parameters)
    }


def _validate_metric_value(
    target_metric: str,
    value: object,
    name: str,
) -> tuple[str, int | str]:
    unit = METRIC_UNITS.get(target_metric)
    if unit is None:
        raise ValueError(
            f"目标指标不在当前指标口径中：{target_metric!r}"
        )
    if unit in _INTEGER_METRIC_UNITS:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(
                f"{name} 必须是 JSON 整数（指标 {target_metric} 单位 {unit}）："
                f"{value!r}"
            )
        return unit, value
    if not isinstance(value, str):
        raise ValueError(
            f"{name} 必须是规范十进制字符串（指标 {target_metric} 单位 {unit}）："
            f"{value!r}"
        )
    try:
        parsed = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError(
            f"{name} 不是合法十进制字符串：{value!r}"
        ) from exc
    if not parsed.is_finite():
        raise ValueError(f"{name} 必须是有限数值：{value!r}")
    if canonical_decimal(parsed, name=name) != value:
        raise ValueError(
            f"{name} 必须是规范十进制字符串：{value!r}"
        )
    return unit, value


@dataclass(frozen=True, slots=True)
class FrozenInSampleResult:
    """冻结选择所依据的样本内结果标识、快照与目标指标值。"""

    run_id: str
    data_snapshot_id: str
    ordinal: int
    rank: int
    target_metric_value: int | str
    target_metric_unit: str

    def __post_init__(self) -> None:
        _require_non_empty_str(self.run_id, "in_sample_result.run_id")
        _require_non_empty_str(
            self.data_snapshot_id, "in_sample_result.data_snapshot_id"
        )
        _require_positive_int(self.ordinal, "in_sample_result.ordinal")
        _require_positive_int(self.rank, "in_sample_result.rank")
        _require_non_empty_str(
            self.target_metric_unit, "in_sample_result.target_metric_unit"
        )
        if isinstance(self.target_metric_value, bool) or not isinstance(
            self.target_metric_value, (int, str)
        ):
            raise ValueError(
                "in_sample_result.target_metric_value 必须是整数或"
                f"规范十进制字符串：{self.target_metric_value!r}"
            )

    def to_payload(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "data_snapshot_id": self.data_snapshot_id,
            "ordinal": self.ordinal,
            "rank": self.rank,
            "target_metric_value": self.target_metric_value,
            "target_metric_unit": self.target_metric_unit,
        }


@dataclass(frozen=True, slots=True)
class ExperimentFreezeRecord:
    """一份不可变的候选参数选择与冻结记录。"""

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
    in_sample_result: FrozenInSampleResult
    selection_rationale: str
    schema_version: int = EXPERIMENT_FREEZE_SCHEMA_VERSION

    def __post_init__(self) -> None:
        if (
            not isinstance(self.freeze_id, str)
            or _RECORD_ID_PATTERN.fullmatch(self.freeze_id) is None
        ):
            raise ValueError(
                "freeze_id 必须是 32 位小写十六进制 UUID："
                f"{self.freeze_id!r}"
            )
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
        _require_non_empty_str(self.strategy_id, "strategy_id")
        _require_non_empty_str(self.strategy_version, "strategy_version")
        combination = ExperimentCombination(
            ordinal=1, parameters=self.parameters
        )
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
        target_metric, sort_direction = validate_experiment_ranking(
            self.target_metric, self.sort_direction
        )
        if not isinstance(self.in_sample_result, FrozenInSampleResult):
            raise ValueError(
                "in_sample_result 必须是 FrozenInSampleResult："
                f"{self.in_sample_result!r}"
            )
        expected_unit, _ = _validate_metric_value(
            target_metric,
            self.in_sample_result.target_metric_value,
            "in_sample_result.target_metric_value",
        )
        if self.in_sample_result.target_metric_unit != expected_unit:
            raise ValueError(
                "in_sample_result.target_metric_unit 与当前指标口径不一致："
                f"{self.in_sample_result.target_metric_unit!r} != "
                f"{expected_unit!r}"
            )
        _require_non_empty_str(
            self.selection_rationale, "selection_rationale"
        )
        if (
            isinstance(self.schema_version, bool)
            or not isinstance(self.schema_version, int)
            or self.schema_version != EXPERIMENT_FREEZE_SCHEMA_VERSION
        ):
            raise ValueError(
                "schema_version 必须是当前冻结记录版本 "
                f"{EXPERIMENT_FREEZE_SCHEMA_VERSION}：{self.schema_version!r}"
            )
        object.__setattr__(self, "parameters", combination.parameters)
        object.__setattr__(self, "target_metric", target_metric)
        object.__setattr__(self, "sort_direction", sort_direction)
        object.__setattr__(
            self, "created_at", self.created_at.astimezone(UTC)
        )

    def to_payload(self) -> dict[str, Any]:
        return {
            "schema": EXPERIMENT_FREEZE_SCHEMA,
            "schema_version": self.schema_version,
            "freeze_id": self.freeze_id,
            "created_at": format_utc_datetime(
                self.created_at, name="created_at"
            ),
            "experiment_run_id": self.experiment_run_id,
            "preview_experiment_id": self.preview_experiment_id,
            "strategy": {
                "id": self.strategy_id,
                "version": self.strategy_version,
            },
            "parameters": _serialize_parameters(self.parameters),
            "conditions": self.conditions.to_payload(),
            "intervals": {
                "in_sample": self.in_sample.to_payload(),
                "out_of_sample": self.out_of_sample.to_payload(),
            },
            "ranking": {
                "target_metric": self.target_metric,
                "sort_direction": self.sort_direction,
            },
            "in_sample_result": self.in_sample_result.to_payload(),
            "selection_rationale": self.selection_rationale,
        }


def _validate_parameters_against_descriptor(
    descriptor: StrategyDescriptor,
    parameters: Mapping[str, int | Decimal],
    lookback_bars: int,
) -> dict[str, int | Decimal]:
    if not isinstance(descriptor, StrategyDescriptor):
        raise ValueError(f"descriptor 必须是 StrategyDescriptor：{descriptor!r}")
    declared = {spec.name for spec in descriptor.parameters}
    actual = set(parameters)
    missing = sorted(declared - actual)
    extra = sorted(actual - declared)
    if missing or extra:
        parts: list[str] = []
        if missing:
            parts.append(f"缺少 {', '.join(missing)}")
        if extra:
            parts.append(f"多余 {', '.join(extra)}")
        raise ValueError(
            f"冻结参数与策略 {descriptor.strategy_id} 版本 "
            f"{descriptor.version} 声明不一致（{'；'.join(parts)}）："
            "策略定义可能已变更，已停止"
        )
    try:
        validated = validate_strategy_parameters(descriptor, dict(parameters))
    except ValueError as exc:
        raise ValueError(
            f"冻结参数未通过策略 {descriptor.strategy_id} 版本 "
            f"{descriptor.version} 校验：{exc}"
        ) from exc
    if _serialize_parameters(validated) != _serialize_parameters(parameters):
        raise ValueError(
            "冻结参数类型或数值与策略声明规范化结果不一致或已损坏"
        )
    try:
        validate_strategy_lookback_bars(
            descriptor, lookback_bars, parameters=validated
        )
    except ValueError as exc:
        raise ValueError(f"冻结参数对应最小滚动观察窗口校验失败：{exc}") from exc
    return validated


def validate_experiment_freeze_descriptor(
    record: ExperimentFreezeRecord,
    descriptor: StrategyDescriptor,
) -> None:
    """按当前策略声明只读校验冻结记录的参数集合、类型与观察窗口。"""
    if not isinstance(record, ExperimentFreezeRecord):
        raise ValueError(
            f"record 必须是 ExperimentFreezeRecord：{record!r}"
        )
    if not isinstance(descriptor, StrategyDescriptor):
        raise ValueError(f"descriptor 必须是 StrategyDescriptor：{descriptor!r}")
    if (
        record.strategy_id != descriptor.strategy_id
        or record.strategy_version != descriptor.version
    ):
        raise ValueError(
            "冻结记录策略身份与所选策略版本不一致："
            f"{record.strategy_id}@{record.strategy_version} != "
            f"{descriptor.strategy_id}@{descriptor.version}"
        )
    _validate_parameters_against_descriptor(
        descriptor,
        record.parameters,
        record.conditions.lookback_bars,
    )


def _validate_run_matches_preview(
    run_record: ExperimentRunRecord,
    preview: LoadedExperimentPreview,
) -> None:
    if preview.experiment_id != run_record.preview_experiment_id:
        raise ValueError(
            "运行记录引用的预览实验标识与预览记录不一致："
            f"{run_record.preview_experiment_id!r} != {preview.experiment_id!r}"
        )
    if (
        run_record.strategy_id != preview.strategy_id
        or run_record.strategy_version != preview.strategy_version
    ):
        raise ValueError(
            "运行记录策略身份与预览记录不一致："
            f"{run_record.strategy_id}@{run_record.strategy_version} != "
            f"{preview.strategy_id}@{preview.strategy_version}"
        )
    if run_record.conditions.to_payload() != preview.conditions.to_payload():
        raise ValueError("运行记录固定运行条件与预览记录不一致或记录已损坏")
    if run_record.interval.to_payload() != preview.in_sample.to_payload():
        raise ValueError("运行记录样本内区间与预览记录不一致或记录已损坏")
    if (
        run_record.target_metric != preview.target_metric
        or run_record.sort_direction != preview.sort_direction
    ):
        raise ValueError("运行记录目标指标或排序方向与预览记录不一致或记录已损坏")
    planned = preview.all_combinations
    supplied = run_record.combinations
    if len(planned) != len(supplied):
        raise ValueError(
            "运行记录组合数量与预览记录不一致："
            f"{len(supplied)} != {len(planned)}"
        )
    for expected, item in zip(planned, supplied, strict=True):
        if expected.ordinal != item.ordinal:
            raise ValueError(
                "运行记录组合序号与预览记录不一致："
                f"{item.ordinal} != {expected.ordinal}"
            )
        if _serialize_parameters(
            expected.parameters
        ) != _serialize_parameters(item.parameters):
            raise ValueError(
                f"运行记录第 {item.ordinal} 组参数与预览记录不一致或记录已损坏"
            )
        if not expected.is_valid:
            if (
                item.status != RUN_STATUS_NOT_EXECUTED
                or item.issues != expected.issues
            ):
                raise ValueError(
                    f"预览无效组合 {item.ordinal} 在运行记录中必须保留原因并"
                    f"标记为 {RUN_STATUS_NOT_EXECUTED}"
                )
        elif item.status == RUN_STATUS_NOT_EXECUTED:
            raise ValueError(
                f"预览有效组合 {item.ordinal} 在运行记录中不得标记为未执行"
            )


def _validate_ranking_matches_run(
    ranking: ExperimentRanking,
    run_record: ExperimentRunRecord,
) -> None:
    if not isinstance(ranking, ExperimentRanking):
        raise ValueError(f"ranking 必须是 ExperimentRanking：{ranking!r}")
    if ranking.experiment_run_id != run_record.experiment_run_id:
        raise ValueError("样本内排序结果与运行记录标识不一致")
    if ranking.preview_experiment_id != run_record.preview_experiment_id:
        raise ValueError("样本内排序结果与运行记录引用的预览标识不一致")
    if (
        ranking.strategy_id != run_record.strategy_id
        or ranking.strategy_version != run_record.strategy_version
    ):
        raise ValueError("样本内排序结果与运行记录策略身份不一致")
    if ranking.conditions.to_payload() != run_record.conditions.to_payload():
        raise ValueError("样本内排序结果与运行记录固定运行条件不一致")
    if ranking.interval.to_payload() != run_record.interval.to_payload():
        raise ValueError("样本内排序结果与运行记录样本内区间不一致")
    if (
        ranking.target_metric != run_record.target_metric
        or ranking.sort_direction != run_record.sort_direction
    ):
        raise ValueError("样本内排序结果与运行记录目标指标或排序方向不一致")
    expected_unit = METRIC_UNITS.get(run_record.target_metric)
    if ranking.target_metric_unit != expected_unit:
        raise ValueError(
            "样本内排序结果的目标指标单位与当前指标口径不一致："
            f"{ranking.target_metric_unit!r} != {expected_unit!r}"
        )


def _format_issues(combination: ExperimentRunCombination) -> str:
    issues = tuple(combination.issues)
    if not issues:
        return "未记录无效原因"
    return "；".join(
        f"字段 {issue.field}：{issue.reason}" for issue in issues
    )


def _select_ranked_candidate(
    *,
    run_record: ExperimentRunRecord,
    ranking: ExperimentRanking,
    combination_ordinal: int,
) -> tuple[ExperimentRunCombination, RankedCombination]:
    combination = next(
        (
            item
            for item in run_record.combinations
            if item.ordinal == combination_ordinal
        ),
        None,
    )
    if combination is None:
        raise ValueError(
            f"组合序号 {combination_ordinal} 不属于当前实验运行记录 "
            f"{run_record.experiment_run_id}（可选序号 1..{len(run_record.combinations)}）："
            "已拒绝，不会自动选择排名首位或备用参数"
        )
    if combination.status == RUN_STATUS_FAILED:
        raise ValueError(
            f"组合序号 {combination_ordinal} 状态为 {RUN_STATUS_FAILED}，"
            f"不能选择：{combination.failure_reason or '未记录失败原因'}"
        )
    if combination.status == RUN_STATUS_NOT_EXECUTED:
        raise ValueError(
            f"组合序号 {combination_ordinal} 在预览中判定无效并标记为 "
            f"{RUN_STATUS_NOT_EXECUTED}，不能选择：{_format_issues(combination)}"
        )
    if combination.status != RUN_STATUS_COMPLETED:
        raise ValueError(
            f"组合序号 {combination_ordinal} 状态异常（{combination.status}），不能选择"
        )
    ranked = next(
        (item for item in ranking.ranked if item.ordinal == combination_ordinal),
        None,
    )
    if ranked is None:
        exclusion = next(
            (
                item
                for item in ranking.excluded
                if item.ordinal == combination_ordinal
            ),
            None,
        )
        if exclusion is not None:
            raise ValueError(
                f"没有合格候选可选：组合序号 {combination_ordinal}"
                f"（状态 {exclusion.status}）未参与排序：{exclusion.reason}；"
                "不会自动选择备用参数"
            )
        raise ValueError(
            f"组合序号 {combination_ordinal} 不是当前运行记录的合格候选"
            "（目标指标无定义或结果不完整）：已拒绝，不会自动选择备用参数"
        )
    if _serialize_parameters(
        ranked.parameters
    ) != _serialize_parameters(combination.parameters):
        raise ValueError(
            f"组合序号 {combination_ordinal} 在排序结果与运行记录中的参数不一致"
        )
    if ranked.run_id != combination.run_id:
        raise ValueError(
            f"组合序号 {combination_ordinal} 在排序结果与运行记录中的运行标识不一致"
        )
    if ranked.data_snapshot_id != combination.data_snapshot_id:
        raise ValueError(
            f"组合序号 {combination_ordinal} 在排序结果与运行记录中的行情快照不一致"
        )
    return combination, ranked


def build_experiment_freeze_record(
    *,
    run_record: ExperimentRunRecord,
    preview: LoadedExperimentPreview,
    ranking: ExperimentRanking,
    descriptor: StrategyDescriptor,
    combination_ordinal: int,
    selection_rationale: str,
    freeze_id: str | None = None,
    created_at: datetime | None = None,
) -> ExperimentFreezeRecord:
    """校验显式选择并组装一份不可变冻结记录；任何异常都拒绝生成记录。"""
    if not isinstance(run_record, ExperimentRunRecord):
        raise ValueError(
            f"run_record 必须是 ExperimentRunRecord：{run_record!r}"
        )
    if not isinstance(preview, LoadedExperimentPreview):
        raise ValueError(
            f"preview 必须是 LoadedExperimentPreview：{preview!r}"
        )
    if not isinstance(descriptor, StrategyDescriptor):
        raise ValueError(f"descriptor 必须是 StrategyDescriptor：{descriptor!r}")
    if not isinstance(selection_rationale, str) or not selection_rationale.strip():
        raise ValueError("缺少选择依据：selection_rationale 必须是非空字符串")
    ordinal = _require_positive_int(
        combination_ordinal, "combination_ordinal"
    )
    if (
        descriptor.strategy_id != run_record.strategy_id
        or descriptor.version != run_record.strategy_version
    ):
        raise ValueError(
            "所选策略版本与运行记录策略身份不一致："
            f"{descriptor.strategy_id}@{descriptor.version} != "
            f"{run_record.strategy_id}@{run_record.strategy_version}"
        )
    _validate_run_matches_preview(run_record, preview)
    _validate_ranking_matches_run(ranking, run_record)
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
            f"样本内排序存在 {len(ranking.anomalies)} 项异常，停止冻结，"
            f"不生成选择记录：{details}"
        )
    combination, ranked = _select_ranked_candidate(
        run_record=run_record,
        ranking=ranking,
        combination_ordinal=ordinal,
    )
    _validate_parameters_against_descriptor(
        descriptor,
        combination.parameters,
        run_record.conditions.lookback_bars,
    )
    unit, value = _validate_metric_value(
        run_record.target_metric,
        ranked.value,
        "in_sample_result.target_metric_value",
    )
    result = FrozenInSampleResult(
        run_id=ranked.run_id,
        data_snapshot_id=ranked.data_snapshot_id,
        ordinal=ranked.ordinal,
        rank=ranked.rank,
        target_metric_value=value,
        target_metric_unit=unit,
    )
    resolved_id = uuid.uuid4().hex if freeze_id is None else freeze_id
    resolved_at = datetime.now(UTC) if created_at is None else created_at
    return ExperimentFreezeRecord(
        freeze_id=resolved_id,
        created_at=resolved_at,
        experiment_run_id=run_record.experiment_run_id,
        preview_experiment_id=run_record.preview_experiment_id,
        strategy_id=run_record.strategy_id,
        strategy_version=run_record.strategy_version,
        parameters=dict(combination.parameters),
        conditions=run_record.conditions,
        in_sample=run_record.interval,
        out_of_sample=preview.out_of_sample,
        target_metric=run_record.target_metric,
        sort_direction=run_record.sort_direction,
        in_sample_result=result,
        selection_rationale=selection_rationale,
    )


def parse_experiment_freeze_payload(
    payload_value: object,
    *,
    descriptor: StrategyDescriptor | None = None,
) -> ExperimentFreezeRecord:
    """严格解析一份已发布 ``experiment-freeze.json`` 内容。

    只校验记录自身 schema / 版本、字段集合、标识格式、规范参数 / 条件 / 区间 /
    指标编码并核对往返规范化后与原文一致；提供 ``descriptor`` 时额外按当前策略
    声明校验策略身份、参数集合 / 类型 / 范围 / 关联约束与最小观察窗口。
    """
    if descriptor is not None and not isinstance(
        descriptor, StrategyDescriptor
    ):
        raise ValueError(f"descriptor 必须是 StrategyDescriptor：{descriptor!r}")
    payload = _require_mapping(payload_value, "冻结记录")
    schema = payload.get("schema")
    if schema != EXPERIMENT_FREEZE_SCHEMA:
        raise ValueError(f"不支持的冻结记录 schema：{schema!r}")
    schema_version = payload.get("schema_version")
    if isinstance(schema_version, bool) or not isinstance(schema_version, int):
        raise ValueError(
            f"冻结记录 schema_version 必须是整数：{schema_version!r}"
        )
    if schema_version != EXPERIMENT_FREEZE_SCHEMA_VERSION:
        raise ValueError(
            f"不支持的冻结记录 schema_version：{schema_version!r}"
            f"（当前仅支持 {EXPERIMENT_FREEZE_SCHEMA_VERSION}）"
        )
    _require_keys(payload, _FREEZE_RECORD_KEYS, "冻结记录")
    freeze_id = _require_non_empty_str(payload["freeze_id"], "freeze_id")
    if _RECORD_ID_PATTERN.fullmatch(freeze_id) is None:
        raise ValueError(
            f"freeze_id 必须是 32 位小写十六进制 UUID：{freeze_id!r}"
        )
    created_at = _parse_utc_datetime(payload["created_at"], "created_at")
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
    strategy = _require_mapping(payload["strategy"], "strategy")
    _require_keys(strategy, _STRATEGY_KEYS, "strategy")
    strategy_id = _require_non_empty_str(strategy["id"], "strategy.id")
    strategy_version = _require_non_empty_str(
        strategy["version"], "strategy.version"
    )
    if descriptor is not None and (
        strategy_id != descriptor.strategy_id
        or strategy_version != descriptor.version
    ):
        raise ValueError(
            "冻结记录策略身份与所选策略版本不一致："
            f"{strategy_id}@{strategy_version} != "
            f"{descriptor.strategy_id}@{descriptor.version}"
        )
    parameters_raw = _require_mapping(payload["parameters"], "parameters")
    parameters = _parse_serialized_parameters(
        parameters_raw, "parameters"
    )
    if _serialize_parameters(parameters) != dict(parameters_raw):
        raise ValueError("冻结记录 parameters 与规范编码不一致或已损坏")
    conditions = _parse_conditions(payload["conditions"])
    intervals = _require_mapping(payload["intervals"], "intervals")
    _require_keys(intervals, _INTERVAL_KEYS, "intervals")
    in_sample = _parse_interval(intervals["in_sample"], "intervals.in_sample")
    out_of_sample = _parse_interval(
        intervals["out_of_sample"], "intervals.out_of_sample"
    )
    if in_sample.last_session >= out_of_sample.first_session:
        raise ValueError(
            "冻结记录样本内末会话必须严格早于样本外首会话："
            f"{in_sample.last_session.isoformat()} >= "
            f"{out_of_sample.first_session.isoformat()}"
        )
    ranking = _require_mapping(payload["ranking"], "ranking")
    _require_keys(ranking, _RANKING_KEYS, "ranking")
    target_metric = _require_non_empty_str(
        ranking["target_metric"], "ranking.target_metric"
    )
    sort_direction = _require_non_empty_str(
        ranking["sort_direction"], "ranking.sort_direction"
    )
    target_metric, sort_direction = validate_experiment_ranking(
        target_metric, sort_direction
    )
    result_payload = _require_mapping(
        payload["in_sample_result"], "in_sample_result"
    )
    _require_keys(result_payload, _RESULT_KEYS, "in_sample_result")
    run_id = _require_non_empty_str(
        result_payload["run_id"], "in_sample_result.run_id"
    )
    data_snapshot_id = _require_non_empty_str(
        result_payload["data_snapshot_id"],
        "in_sample_result.data_snapshot_id",
    )
    result_ordinal = _parse_int(
        result_payload["ordinal"], "in_sample_result.ordinal", minimum=1
    )
    result_rank = _parse_int(
        result_payload["rank"], "in_sample_result.rank", minimum=1
    )
    metric_unit, metric_value = _validate_metric_value(
        target_metric,
        result_payload["target_metric_value"],
        "in_sample_result.target_metric_value",
    )
    recorded_unit = _require_non_empty_str(
        result_payload["target_metric_unit"],
        "in_sample_result.target_metric_unit",
    )
    if recorded_unit != metric_unit:
        raise ValueError(
            "in_sample_result.target_metric_unit 与当前指标口径不一致："
            f"{recorded_unit!r} != {metric_unit!r}"
        )
    result = FrozenInSampleResult(
        run_id=run_id,
        data_snapshot_id=data_snapshot_id,
        ordinal=result_ordinal,
        rank=result_rank,
        target_metric_value=metric_value,
        target_metric_unit=metric_unit,
    )
    rationale = _require_non_empty_str(
        payload["selection_rationale"], "selection_rationale"
    )
    try:
        record = ExperimentFreezeRecord(
            freeze_id=freeze_id,
            created_at=created_at,
            experiment_run_id=experiment_run_id,
            preview_experiment_id=preview_experiment_id,
            strategy_id=strategy_id,
            strategy_version=strategy_version,
            parameters=parameters,
            conditions=conditions,
            in_sample=in_sample,
            out_of_sample=out_of_sample,
            target_metric=target_metric,
            sort_direction=sort_direction,
            in_sample_result=result,
            selection_rationale=rationale,
            schema_version=schema_version,
        )
    except ValueError as exc:
        raise ValueError(f"冻结记录非法：{exc}") from exc
    if record.to_payload() != dict(payload):
        raise ValueError("冻结记录与规范格式不一致或已损坏")
    if descriptor is not None:
        validate_experiment_freeze_descriptor(record, descriptor)
    return record


def verify_experiment_freeze_against_sources(
    record: ExperimentFreezeRecord,
    *,
    run_record: ExperimentRunRecord,
    preview: LoadedExperimentPreview,
    ranking: ExperimentRanking,
    descriptor: StrategyDescriptor,
) -> None:
    """只读核对冻结记录与当前运行记录、预览、排序结果完全一致。

    供后续样本外验证启动前复核使用；任何参数、策略版本、区间、条件、运行标识、
    快照或指标值被替换或来源变化都明确拒绝。
    """
    if not isinstance(record, ExperimentFreezeRecord):
        raise ValueError(
            f"record 必须是 ExperimentFreezeRecord：{record!r}"
        )
    if not isinstance(run_record, ExperimentRunRecord):
        raise ValueError(
            f"run_record 必须是 ExperimentRunRecord：{run_record!r}"
        )
    if not isinstance(preview, LoadedExperimentPreview):
        raise ValueError(
            f"preview 必须是 LoadedExperimentPreview：{preview!r}"
        )
    if not isinstance(descriptor, StrategyDescriptor):
        raise ValueError(f"descriptor 必须是 StrategyDescriptor：{descriptor!r}")
    validate_experiment_freeze_descriptor(record, descriptor)
    if (
        descriptor.strategy_id != run_record.strategy_id
        or descriptor.version != run_record.strategy_version
    ):
        raise ValueError(
            "所选策略版本与运行记录策略身份不一致："
            f"{descriptor.strategy_id}@{descriptor.version} != "
            f"{run_record.strategy_id}@{run_record.strategy_version}"
        )
    _validate_run_matches_preview(run_record, preview)
    _validate_ranking_matches_run(ranking, run_record)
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
            f"样本内排序存在 {len(ranking.anomalies)} 项异常，停止使用冻结记录："
            f"{details}"
        )
    if (
        record.experiment_run_id != run_record.experiment_run_id
        or record.preview_experiment_id != run_record.preview_experiment_id
    ):
        raise ValueError("冻结记录引用的运行记录或预览标识与来源不一致")
    if (
        record.strategy_id != run_record.strategy_id
        or record.strategy_version != run_record.strategy_version
    ):
        raise ValueError("冻结记录策略身份与运行记录不一致")
    if record.conditions.to_payload() != run_record.conditions.to_payload():
        raise ValueError("冻结记录固定运行条件与运行记录不一致")
    if record.in_sample.to_payload() != preview.in_sample.to_payload():
        raise ValueError("冻结记录样本内区间与预览记录不一致")
    if record.out_of_sample.to_payload() != preview.out_of_sample.to_payload():
        raise ValueError("冻结记录样本外区间与预览记录不一致")
    if (
        record.target_metric != run_record.target_metric
        or record.sort_direction != run_record.sort_direction
    ):
        raise ValueError("冻结记录目标指标或排序方向与运行记录不一致")
    combination, ranked = _select_ranked_candidate(
        run_record=run_record,
        ranking=ranking,
        combination_ordinal=record.in_sample_result.ordinal,
    )
    if _serialize_parameters(
        record.parameters
    ) != _serialize_parameters(combination.parameters):
        raise ValueError("冻结记录参数与运行记录所选组合不一致或被替换")
    result = record.in_sample_result
    if (
        result.run_id != ranked.run_id
        or result.data_snapshot_id != ranked.data_snapshot_id
        or result.ordinal != ranked.ordinal
        or result.rank != ranked.rank
    ):
        raise ValueError("冻结记录样本内结果标识、排名或行情快照与排序结果不一致")
    unit, value = _validate_metric_value(
        record.target_metric,
        ranked.value,
        "ranking.target_metric_value",
    )
    if result.target_metric_unit != unit or result.target_metric_value != value:
        raise ValueError("冻结记录目标指标值与排序结果不一致或被替换")
