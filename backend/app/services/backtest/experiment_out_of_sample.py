"""独立样本外回测记录与执行（issue #94）。

研究者只能从一份有效的冻结记录启动样本外验证，不能临时覆盖策略版本、参数或
环境条件：

- 启动前核对冻结记录、当前策略声明及其引用的样本内运行记录、预览记录与排序
  结果一致性；来源校验失败、缺少对应策略版本或策略定义变化时停止，不自动换参；
- 每次验证都新建独立运行上下文，从相同初始资金与空仓开始，只加载冻结的样本外
  区间日线并重新预热观察窗口，不继承样本内 ATR14、仓位、账户或执行反馈；
- 复用单标的日线运行、逐行行情归属校验、六文件结果包构建与原子发布规则，独立
  生成样本外快照及结果包；不修改样本内结果包、预览、运行或冻结记录；
- 成功或运行期失败都在独立实验根目录追加不可变样本外运行记录，引用冻结候选与
  来源记录；成功记录运行标识、行情快照与完整指标，失败记录可读失败原因且不留下
  半成品或结果包引用。
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.domain.enums import Interval
from app.domain.strategy_registry import StrategySelection
from app.services.backtest.daily import load_reference_calendar
from app.services.backtest.daily_range import (
    local_date_query_bounds,
    resolve_date_range,
)
from app.services.backtest.encoding import format_utc_datetime
from app.services.backtest.experiment import (
    ExperimentCombination,
    ExperimentConditions,
    ExperimentInterval,
    validate_experiment_ranking,
)
from app.services.backtest.experiment_freeze import (
    ExperimentFreezeRecord,
    validate_experiment_freeze_descriptor,
)
from app.services.backtest.experiment_run import (
    RUN_STATUS_COMPLETED,
    RUN_STATUS_FAILED,
    _failure_reason,
    _normalize_metrics,
    _normalize_output_root,
    _parse_conditions,
    _parse_interval,
    _parse_metrics_payload,
    _parse_serialized_parameters,
    _parse_utc_datetime,
    _require_keys,
    _require_mapping,
    _require_non_empty_str,
    _serialize_parameters,
)
from app.services.backtest.package import METRICS_FILENAME, build_result_package
from app.services.backtest.publish import publish_result_package
from app.services.backtest.run import RunContext, RunInput, run_daily_backtest
from app.services.market_store import MarketStore

__all__ = [
    "EXPERIMENT_OUT_OF_SAMPLE_RUN_SCHEMA",
    "EXPERIMENT_OUT_OF_SAMPLE_RUN_SCHEMA_VERSION",
    "STAGE_OUT_OF_SAMPLE",
    "ExperimentOutOfSampleRunRecord",
    "execute_out_of_sample_run",
    "parse_experiment_out_of_sample_run_payload",
]

#: 样本外运行记录的 schema 标识与版本；字段契约变化时递增版本，未知版本拒绝。
EXPERIMENT_OUT_OF_SAMPLE_RUN_SCHEMA = "backtest.experiment_out_of_sample_run"
EXPERIMENT_OUT_OF_SAMPLE_RUN_SCHEMA_VERSION = 1

#: 样本外运行记录的阶段标识。
STAGE_OUT_OF_SAMPLE = "out_of_sample"

_RECORD_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")
_OUT_OF_SAMPLE_RUN_STATUSES = frozenset(
    {RUN_STATUS_COMPLETED, RUN_STATUS_FAILED}
)

_OUT_OF_SAMPLE_RUN_KEYS = (
    "schema",
    "schema_version",
    "out_of_sample_run_id",
    "created_at",
    "stage",
    "freeze_id",
    "experiment_run_id",
    "preview_experiment_id",
    "strategy",
    "parameters",
    "conditions",
    "interval",
    "ranking",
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
class ExperimentOutOfSampleRunRecord:
    """一次独立样本外回测尝试的不可变记录。"""

    out_of_sample_run_id: str
    created_at: datetime
    freeze_id: str
    experiment_run_id: str
    preview_experiment_id: str
    strategy_id: str
    strategy_version: str
    parameters: Mapping[str, int | Decimal]
    conditions: ExperimentConditions
    interval: ExperimentInterval
    target_metric: str
    sort_direction: str
    status: str
    run_id: str | None = None
    data_snapshot_id: str | None = None
    metrics: Mapping[str, Any] | None = None
    failure_reason: str | None = None
    schema_version: int = EXPERIMENT_OUT_OF_SAMPLE_RUN_SCHEMA_VERSION

    def __post_init__(self) -> None:
        _require_record_id(self.out_of_sample_run_id, "out_of_sample_run_id")
        _require_record_id(self.freeze_id, "freeze_id")
        _require_record_id(self.experiment_run_id, "experiment_run_id")
        _require_record_id(self.preview_experiment_id, "preview_experiment_id")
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
        if not isinstance(self.interval, ExperimentInterval):
            raise ValueError(
                f"interval 必须是 ExperimentInterval：{self.interval!r}"
            )
        target_metric, sort_direction = validate_experiment_ranking(
            self.target_metric, self.sort_direction
        )
        if self.status not in _OUT_OF_SAMPLE_RUN_STATUSES:
            raise ValueError(
                "status 必须是 "
                f"{', '.join(sorted(_OUT_OF_SAMPLE_RUN_STATUSES))}："
                f"{self.status!r}"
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
            if run_id is None or snapshot_id is None or metrics is None:
                raise ValueError(
                    "已完成样本外运行必须提供 run_id、data_snapshot_id 与 metrics"
                )
            if failure_reason is not None:
                raise ValueError("已完成样本外运行不能包含 failure_reason")
        else:
            if failure_reason is None:
                raise ValueError("失败样本外运行必须提供 failure_reason")
            if run_id is not None or snapshot_id is not None or metrics is not None:
                raise ValueError(
                    "失败样本外运行不应包含 run_id、data_snapshot_id 或 metrics"
                )
        if (
            isinstance(self.schema_version, bool)
            or not isinstance(self.schema_version, int)
            or self.schema_version != EXPERIMENT_OUT_OF_SAMPLE_RUN_SCHEMA_VERSION
        ):
            raise ValueError(
                "schema_version 必须是当前样本外运行记录版本 "
                f"{EXPERIMENT_OUT_OF_SAMPLE_RUN_SCHEMA_VERSION}："
                f"{self.schema_version!r}"
            )
        object.__setattr__(self, "parameters", combination.parameters)
        object.__setattr__(self, "target_metric", target_metric)
        object.__setattr__(self, "sort_direction", sort_direction)
        object.__setattr__(self, "run_id", run_id)
        object.__setattr__(self, "data_snapshot_id", snapshot_id)
        object.__setattr__(self, "failure_reason", failure_reason)
        object.__setattr__(self, "metrics", metrics)
        object.__setattr__(
            self, "created_at", self.created_at.astimezone(UTC)
        )

    def to_payload(self) -> dict[str, Any]:
        return {
            "schema": EXPERIMENT_OUT_OF_SAMPLE_RUN_SCHEMA,
            "schema_version": self.schema_version,
            "out_of_sample_run_id": self.out_of_sample_run_id,
            "created_at": format_utc_datetime(
                self.created_at, name="created_at"
            ),
            "stage": STAGE_OUT_OF_SAMPLE,
            "freeze_id": self.freeze_id,
            "experiment_run_id": self.experiment_run_id,
            "preview_experiment_id": self.preview_experiment_id,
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
            "status": self.status,
            "run_id": self.run_id,
            "data_snapshot_id": self.data_snapshot_id,
            "metrics": None if self.metrics is None else dict(self.metrics),
            "failure_reason": self.failure_reason,
        }


def parse_experiment_out_of_sample_run_payload(
    payload_value: object,
) -> ExperimentOutOfSampleRunRecord:
    """解析并严格校验一份已发布 ``experiment-out-of-sample-run.json`` 内容。"""
    payload = _require_mapping(payload_value, "样本外运行记录")
    schema = payload.get("schema")
    if schema != EXPERIMENT_OUT_OF_SAMPLE_RUN_SCHEMA:
        raise ValueError(f"不支持的样本外运行记录 schema：{schema!r}")
    schema_version = payload.get("schema_version")
    if isinstance(schema_version, bool) or not isinstance(schema_version, int):
        raise ValueError(
            f"样本外运行记录 schema_version 必须是整数：{schema_version!r}"
        )
    if schema_version != EXPERIMENT_OUT_OF_SAMPLE_RUN_SCHEMA_VERSION:
        raise ValueError(
            f"不支持的样本外运行记录 schema_version：{schema_version!r}"
            f"（当前仅支持 {EXPERIMENT_OUT_OF_SAMPLE_RUN_SCHEMA_VERSION}）"
        )
    _require_keys(payload, _OUT_OF_SAMPLE_RUN_KEYS, "样本外运行记录")
    out_of_sample_run_id = _require_record_id(
        payload["out_of_sample_run_id"], "out_of_sample_run_id"
    )
    created_at = _parse_utc_datetime(payload["created_at"], "created_at")
    stage = _require_non_empty_str(payload["stage"], "stage")
    if stage != STAGE_OUT_OF_SAMPLE:
        raise ValueError(
            f"样本外运行记录 stage 必须是 {STAGE_OUT_OF_SAMPLE}：{stage!r}"
        )
    freeze_id = _require_record_id(payload["freeze_id"], "freeze_id")
    experiment_run_id = _require_record_id(
        payload["experiment_run_id"], "experiment_run_id"
    )
    preview_experiment_id = _require_record_id(
        payload["preview_experiment_id"], "preview_experiment_id"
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
        raise ValueError("样本外运行记录 parameters 与规范编码不一致或已损坏")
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
        raise ValueError(f"样本外运行记录排序配置非法：{exc}") from exc
    status = _require_non_empty_str(payload["status"], "status")
    if status not in _OUT_OF_SAMPLE_RUN_STATUSES:
        raise ValueError(
            "样本外运行记录 status 必须是 "
            f"{', '.join(sorted(_OUT_OF_SAMPLE_RUN_STATUSES))}：{status!r}"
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
        record = ExperimentOutOfSampleRunRecord(
            out_of_sample_run_id=out_of_sample_run_id,
            created_at=created_at,
            freeze_id=freeze_id,
            experiment_run_id=experiment_run_id,
            preview_experiment_id=preview_experiment_id,
            strategy_id=strategy_id,
            strategy_version=strategy_version,
            parameters=parameters,
            conditions=conditions,
            interval=interval,
            target_metric=target_metric,
            sort_direction=sort_direction,
            status=status,
            run_id=run_id,
            data_snapshot_id=data_snapshot_id,
            metrics=metrics,
            failure_reason=failure_reason,
            schema_version=schema_version,
        )
    except ValueError as exc:
        raise ValueError(f"样本外运行记录非法：{exc}") from exc
    if record.to_payload() != dict(payload):
        raise ValueError("样本外运行记录与规范格式不一致或已损坏")
    return record


def _validate_out_of_sample_reference_calendar(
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
        raise ValueError(f"样本外参考交易日历校验失败：{exc}") from exc
    actual = ExperimentInterval(
        start_date=interval.start_date,
        end_date=interval.end_date,
        first_session=resolved.sessions[0],
        last_session=resolved.sessions[-1],
        session_count=len(resolved.sessions),
    )
    if actual != interval:
        raise ValueError(
            "样本外参考交易日历与冻结记录不一致或行情已变化："
            f"实际 {actual.session_count} 个会话，"
            f"{actual.first_session.isoformat()}.."
            f"{actual.last_session.isoformat()}"
        )


def _verify_out_of_sample_context(
    context: RunContext, interval: ExperimentInterval
) -> None:
    if not isinstance(context, RunContext):
        raise ValueError(f"运行上下文类型非法：{context!r}")
    if (
        context.start_date != interval.start_date
        or context.end_date != interval.end_date
    ):
        raise ValueError(
            "运行上下文请求区间与冻结记录样本外区间不一致："
            f"{context.start_date.isoformat()}..{context.end_date.isoformat()} != "
            f"{interval.start_date.isoformat()}..{interval.end_date.isoformat()}"
        )
    if (
        context.session_count != interval.session_count
        or context.first_session != interval.first_session
        or context.last_session != interval.last_session
    ):
        raise ValueError(
            "运行上下文实际会话与冻结记录样本外区间不一致："
            f"{context.session_count} 个会话，"
            f"{context.first_session.isoformat()}..{context.last_session.isoformat()}"
        )


def _build_out_of_sample_run_record(
    *,
    run_id: str,
    created_at: datetime,
    freeze: ExperimentFreezeRecord,
    status: str,
    result_run_id: str | None = None,
    data_snapshot_id: str | None = None,
    metrics: Mapping[str, Any] | None = None,
    failure_reason: str | None = None,
) -> ExperimentOutOfSampleRunRecord:
    return ExperimentOutOfSampleRunRecord(
        out_of_sample_run_id=run_id,
        created_at=created_at,
        freeze_id=freeze.freeze_id,
        experiment_run_id=freeze.experiment_run_id,
        preview_experiment_id=freeze.preview_experiment_id,
        strategy_id=freeze.strategy_id,
        strategy_version=freeze.strategy_version,
        parameters=dict(freeze.parameters),
        conditions=freeze.conditions,
        interval=freeze.out_of_sample,
        target_metric=freeze.target_metric,
        sort_direction=freeze.sort_direction,
        status=status,
        run_id=result_run_id,
        data_snapshot_id=data_snapshot_id,
        metrics=metrics,
        failure_reason=failure_reason,
    )


def execute_out_of_sample_run(
    store: MarketStore,
    selection: StrategySelection,
    freeze: ExperimentFreezeRecord,
    output_root: Path | str,
) -> ExperimentOutOfSampleRunRecord:
    """按有效冻结记录执行一次独立样本外回测并返回不可变记录。

    调用前应已核对冻结记录与来源记录一致性；本函数自身仍校验策略身份、当前
    策略声明、样本外区间日历与输出根目录。运行期只加载冻结样本外区间日线并
    新建账户 / 策略实例 / 观察窗口；策略、行情归属、校验或发布失败只记录该次
    尝试失败与原因，不发布半成品结果包。

    :raises ValueError: 输入类型、策略身份 / 版本 / 区间或输出根非法
    :raises NotADirectoryError: 结果根路径存在但不是目录
    """
    if not isinstance(store, MarketStore):
        raise ValueError(f"store 必须是 MarketStore：{store!r}")
    if not isinstance(selection, StrategySelection):
        raise ValueError(f"selection 必须是 StrategySelection：{selection!r}")
    if not isinstance(freeze, ExperimentFreezeRecord):
        raise ValueError(f"freeze 必须是 ExperimentFreezeRecord：{freeze!r}")
    if (
        selection.strategy_id != freeze.strategy_id
        or selection.version != freeze.strategy_version
    ):
        raise ValueError(
            "策略选择与冻结记录不一致："
            f"{selection.strategy_id}@{selection.version} != "
            f"{freeze.strategy_id}@{freeze.strategy_version}"
        )
    if selection.descriptor.interval is not Interval.DAILY:
        raise ValueError(
            f"策略 {selection.strategy_id} 版本 {selection.version} 的适用周期是 "
            f"{selection.descriptor.interval.value}，样本外运行仅支持 "
            f"{Interval.DAILY.value}"
        )
    validate_experiment_freeze_descriptor(freeze, selection.descriptor)
    root = _normalize_output_root(output_root)

    attempt_id = uuid.uuid4().hex
    created_at = datetime.now(UTC)
    try:
        _validate_out_of_sample_reference_calendar(store, freeze.out_of_sample)
        conditions = freeze.conditions
        resolved_strategy = selection.build(
            instrument_key=conditions.instrument_key,
            price_tick=conditions.resolved_spec.spec.price_tick,
            parameters=dict(freeze.parameters),
        )
        if _serialize_parameters(
            resolved_strategy.parameters
        ) != _serialize_parameters(freeze.parameters):
            raise ValueError("策略构建后的生效参数与冻结参数不一致")
        run_input = RunInput(
            instrument_key=conditions.instrument_key,
            start_date=freeze.out_of_sample.start_date,
            end_date=freeze.out_of_sample.end_date,
            initial_capital=conditions.initial_capital,
            lookback_bars=conditions.lookback_bars,
            risk_free_rate_annual=conditions.risk_free_rate_annual,
            spec_preset=conditions.spec_preset,
            policy=resolved_strategy.policy,
            strategy_id=freeze.strategy_id,
            strategy_version=freeze.strategy_version,
            strategy_parameters=resolved_strategy.parameters,
            metadata=conditions.metadata,
        )
        result = run_daily_backtest(store, run_input)
        _verify_out_of_sample_context(result.context, freeze.out_of_sample)
        package = build_result_package(result)
        metrics_payload = _parse_metrics_payload(
            package.files[METRICS_FILENAME]
        )
        publish_result_package(package, root)
    except Exception as exc:  # 运行期失败隔离：保留原因，不留下半成品
        return _build_out_of_sample_run_record(
            run_id=attempt_id,
            created_at=created_at,
            freeze=freeze,
            status=RUN_STATUS_FAILED,
            failure_reason=_failure_reason(exc),
        )
    return _build_out_of_sample_run_record(
        run_id=attempt_id,
        created_at=created_at,
        freeze=freeze,
        status=RUN_STATUS_COMPLETED,
        result_run_id=package.run_id,
        data_snapshot_id=result.context.data_snapshot_id,
        metrics=metrics_payload,
    )
