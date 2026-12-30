"""实验失败重试的定位、链校验、准备、执行与只读历史（issue #96）。

重试是追加式不可变留痕，绝不覆盖原实验预览、样本内运行、冻结、样本外运行或更早
的重试尝试：

- 按阶段、原实验尝试与目标组合定位失败项；样本内按运行记录与组合序号定位，样本外
  按样本外运行记录或重试标识定位；原尝试已有后续重试或当前状态非失败时拒绝再次重试；
- 每次重试都重新核对原记录、同链前次尝试与固定配置一致：策略版本、规范化参数、
  固定运行条件、区间、目标指标与排序方向不可临时覆盖；样本外重试还必须复核有效
  冻结记录及其样本内来源、排序与结果包完全一致，缺少冻结或被更改即停止，不自动
  切换候选或区间；
- 样本内重试复用已完成组合的行情快照基准，执行前核对排序/结果包无异常，执行后
  新快照必须与基准一致才发布结果包；
- 成功重试产生独立运行标识、结果包与快照；运行期失败或快照不一致只追加失败尝试
  记录及其原因，不留下半成品结果包；
- 历史读取只检查已发布实验记录之间的引用、配置、状态与失败原因链，不访问行情库、
  数据库或当前策略声明，也不改写任何文件。
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.domain.enums import Interval
from app.domain.strategy_registry import StrategySelection
from app.services.backtest.experiment import (
    ExperimentCombination,
    ExperimentCombinationIssue,
    ExperimentConditions,
    ExperimentInterval,
)
from app.services.backtest.experiment_freeze import (
    ExperimentFreezeRecord,
    _validate_ranking_matches_run,
    _validate_run_matches_preview,
    parse_experiment_freeze_payload,
    validate_experiment_freeze_descriptor,
    verify_experiment_freeze_against_sources,
)
from app.services.backtest.experiment_out_of_sample import (
    STAGE_OUT_OF_SAMPLE,
    ExperimentOutOfSampleRunRecord,
    execute_out_of_sample_run,
    parse_experiment_out_of_sample_run_payload,
)
from app.services.backtest.experiment_rank import rank_experiment_run
from app.services.backtest.experiment_retry import (
    PREVIOUS_ATTEMPT_KIND_EXPERIMENT_RETRY,
    PREVIOUS_ATTEMPT_KIND_IN_SAMPLE_COMBINATION,
    PREVIOUS_ATTEMPT_KIND_OUT_OF_SAMPLE_RUN,
    ExperimentRetryRecord,
    parse_experiment_retry_payload,
)
from app.services.backtest.experiment_run import (
    RUN_STATUS_FAILED,
    STAGE_IN_SAMPLE,
    ExperimentRunCombination,
    ExperimentRunRecord,
    LoadedExperimentPreview,
    _execute_combination,
    _normalize_output_root,
    _serialize_parameters,
    parse_experiment_preview_payload,
    parse_experiment_run_payload,
)
from app.services.backtest.experiment_store import (
    EXPERIMENT_RUN_FILENAME,
    discover_experiment_retry_records,
    find_experiment_freeze,
    find_experiment_out_of_sample_run,
    find_experiment_preview,
    find_experiment_run,
)
from app.services.market_store import MarketStore
from app.utils.file_lock import try_lock_file, unlock_file

__all__ = [
    "InSampleRetryPlan",
    "OutOfSampleRetryPlan",
    "ResolvedRetryTarget",
    "RetryHistory",
    "RetryHistoryAttempt",
    "execute_in_sample_retry",
    "execute_out_of_sample_retry",
    "load_in_sample_results",
    "load_retry_history",
    "locked_retry_target",
    "prepare_in_sample_retry",
    "prepare_out_of_sample_retry",
    "require_retryable_target",
    "resolve_retry_target",
]

# 尝试节点键：(阶段, 尝试类型, 标识, 组合序号)；重试与样本外运行序号位固定为 0。
type _AttemptNodeKey = tuple[str, str, str, int]


def _is_record_id(value: object) -> bool:
    if not isinstance(value, str) or len(value) != 32:
        return False
    return all(character in "0123456789abcdef" for character in value)


def _retry_node_key(record: ExperimentRetryRecord) -> _AttemptNodeKey:
    return (
        record.stage,
        PREVIOUS_ATTEMPT_KIND_EXPERIMENT_RETRY,
        record.retry_id,
        0,
    )


def _parent_node_key(record: ExperimentRetryRecord) -> _AttemptNodeKey:
    if (
        record.previous_attempt_kind
        == PREVIOUS_ATTEMPT_KIND_EXPERIMENT_RETRY
    ):
        return (
            record.stage,
            PREVIOUS_ATTEMPT_KIND_EXPERIMENT_RETRY,
            record.previous_attempt_id,
            0,
        )
    if (
        record.previous_attempt_kind
        == PREVIOUS_ATTEMPT_KIND_IN_SAMPLE_COMBINATION
    ):
        return (
            record.stage,
            PREVIOUS_ATTEMPT_KIND_IN_SAMPLE_COMBINATION,
            record.previous_attempt_id,
            record.combination_ordinal,
        )
    return (
        record.stage,
        PREVIOUS_ATTEMPT_KIND_OUT_OF_SAMPLE_RUN,
        record.previous_attempt_id,
        0,
    )


def _original_root_key(
    *,
    stage: str,
    experiment_run_id: str,
    combination_ordinal: int | None,
    out_of_sample_run_id: str | None,
) -> _AttemptNodeKey:
    if stage == STAGE_IN_SAMPLE:
        assert combination_ordinal is not None
        return (
            stage,
            PREVIOUS_ATTEMPT_KIND_IN_SAMPLE_COMBINATION,
            experiment_run_id,
            combination_ordinal,
        )
    assert out_of_sample_run_id is not None
    return (
        stage,
        PREVIOUS_ATTEMPT_KIND_OUT_OF_SAMPLE_RUN,
        out_of_sample_run_id,
        0,
    )


def _retry_config_identity(
    record: ExperimentRetryRecord,
) -> tuple[Any, ...]:
    return (
        record.stage,
        record.freeze_id,
        record.experiment_run_id,
        record.preview_experiment_id,
        record.combination_ordinal,
        record.strategy_id,
        record.strategy_version,
        tuple(_serialize_parameters(record.parameters).items()),
        record.conditions.to_payload(),
        record.interval.to_payload(),
        record.target_metric,
        record.sort_direction,
    )


@dataclass(frozen=True, slots=True)
class _RetryGraph:
    records: tuple[tuple[Path, ExperimentRetryRecord], ...]
    by_id: Mapping[str, ExperimentRetryRecord]
    paths: Mapping[str, Path]
    children: Mapping[_AttemptNodeKey, ExperimentRetryRecord]
    root_by_retry: Mapping[str, _AttemptNodeKey]

    def chain_for_root(
        self, root_key: _AttemptNodeKey
    ) -> tuple[ExperimentRetryRecord, ...]:
        chain: list[ExperimentRetryRecord] = []
        node = root_key
        while node in self.children:
            child = self.children[node]
            chain.append(child)
            node = _retry_node_key(child)
        return tuple(chain)

    def has_child(self, node: _AttemptNodeKey) -> bool:
        return node in self.children


def _load_retry_graph(experiment_root: Path | str) -> _RetryGraph:
    """读取并严格校验全部已发布重试记录之间的追加链。

    校验：记录严格 schema / 往返一致、标识唯一；重试到重试的父子配置一致、父尝试
    必须失败且失败原因与声明一致；每个节点最多一个后续重试（禁止分叉）；沿前次
    引用必须终止于原尝试且无环，并核对根节点与记录自身阶段 / 运行 / 组合一致。
    """
    entries = discover_experiment_retry_records(experiment_root)
    parsed: list[tuple[Path, ExperimentRetryRecord]] = []
    by_id: dict[str, ExperimentRetryRecord] = {}
    paths: dict[str, Path] = {}
    for directory, payload in entries:
        try:
            record = parse_experiment_retry_payload(payload)
        except ValueError as exc:
            raise ValueError(
                f"实验重试记录 {directory.name} 校验失败：{exc}"
            ) from exc
        existing = by_id.get(record.retry_id)
        if existing is not None:
            raise ValueError(
                "实验重试记录标识冲突："
                f"{record.retry_id} 对应多个已发布重试记录目录"
                f"（{paths[record.retry_id].name}、{directory.name}），已停止"
            )
        by_id[record.retry_id] = record
        paths[record.retry_id] = directory
        parsed.append((directory, record))

    parent_by_retry: dict[str, _AttemptNodeKey] = {}
    children: dict[_AttemptNodeKey, ExperimentRetryRecord] = {}
    for _, record in parsed:
        parent_key = _parent_node_key(record)
        if (
            record.previous_attempt_kind
            == PREVIOUS_ATTEMPT_KIND_EXPERIMENT_RETRY
        ):
            parent = by_id.get(record.previous_attempt_id)
            if parent is None:
                raise ValueError(
                    f"重试记录 {record.retry_id} 引用了未知的前一次重试尝试："
                    f"{record.previous_attempt_id}"
                )
            if parent.stage != record.stage:
                raise ValueError(
                    f"重试记录 {record.retry_id} 与前一次重试阶段不一致："
                    f"{record.stage} != {parent.stage}"
                )
            if _retry_config_identity(parent) != _retry_config_identity(
                record
            ):
                raise ValueError(
                    f"重试记录 {record.retry_id} 固定配置与前一次重试 "
                    f"{parent.retry_id} 不一致或记录已损坏"
                )
            if parent.status != RUN_STATUS_FAILED:
                raise ValueError(
                    f"重试记录 {record.retry_id} 的前一次重试 "
                    f"{parent.retry_id} 状态不是失败，不能作为重试来源"
                )
            if parent.failure_reason != record.previous_failure_reason:
                raise ValueError(
                    f"重试记录 {record.retry_id} 保留的前次失败原因与前一"
                    f"次重试 {parent.retry_id} 不一致或记录已损坏"
                )
        if (
            record.previous_attempt_kind
            == PREVIOUS_ATTEMPT_KIND_IN_SAMPLE_COMBINATION
            and record.previous_attempt_id != record.experiment_run_id
        ):
            raise ValueError(
                f"重试记录 {record.retry_id} 的样本内组合前次尝试标识"
                "与 experiment_run_id 不一致"
            )
        existing_child = children.get(parent_key)
        if existing_child is not None:
            raise ValueError(
                "实验重试链分叉：同一前次尝试 "
                f"{record.previous_attempt_id} 对应多个后续重试记录"
                f"（{existing_child.retry_id}、{record.retry_id}），已停止"
            )
        children[parent_key] = record
        parent_by_retry[record.retry_id] = parent_key

    root_by_retry: dict[str, _AttemptNodeKey] = {}
    for _, record in parsed:
        seen: set[_AttemptNodeKey] = set()
        node = parent_by_retry[record.retry_id]
        while True:
            if node in seen:
                raise ValueError(
                    f"实验重试链存在环：{record.retry_id} 的前次引用循环"
                )
            seen.add(node)
            if node[1] != PREVIOUS_ATTEMPT_KIND_EXPERIMENT_RETRY:
                root = node
                break
            parent = by_id.get(node[2])
            if parent is None:
                raise ValueError(
                    f"重试记录 {record.retry_id} 的前次引用链断裂："
                    f"缺少重试记录 {node[2]}"
                )
            node = parent_by_retry[parent.retry_id]
        if record.stage == STAGE_IN_SAMPLE:
            expected_root = _original_root_key(
                stage=STAGE_IN_SAMPLE,
                experiment_run_id=record.experiment_run_id,
                combination_ordinal=record.combination_ordinal,
                out_of_sample_run_id=None,
            )
            if root != expected_root:
                raise ValueError(
                    f"重试记录 {record.retry_id} 的前次引用根节点与自身"
                    "运行 / 组合不一致或记录已损坏"
                )
        else:
            if root[0] != STAGE_OUT_OF_SAMPLE or root[1] != (
                PREVIOUS_ATTEMPT_KIND_OUT_OF_SAMPLE_RUN
            ):
                raise ValueError(
                    f"重试记录 {record.retry_id} 的前次引用根节点不是"
                    "样本外运行记录或已损坏"
                )
        root_by_retry[record.retry_id] = root

    return _RetryGraph(
        records=tuple(parsed),
        by_id=by_id,
        paths=paths,
        children=children,
        root_by_retry=root_by_retry,
    )


@dataclass(frozen=True, slots=True)
class ResolvedRetryTarget:
    """按阶段与原尝试定位到的最新重试目标及其完整尝试链。"""

    experiment_root: Path
    stage: str
    experiment_run_id: str
    preview_experiment_id: str
    combination_ordinal: int | None
    strategy_id: str
    strategy_version: str
    freeze_id: str | None
    root_key: _AttemptNodeKey
    target_node_key: _AttemptNodeKey
    target_is_retry: bool
    target_retry: ExperimentRetryRecord | None
    chain: tuple[ExperimentRetryRecord, ...]
    is_latest: bool
    target_status: str
    target_failure_reason: str | None
    run_record: ExperimentRunRecord | None
    original_combination: ExperimentRunCombination | None
    original_out_of_sample: ExperimentOutOfSampleRunRecord | None


def _validate_retry_against_in_sample(
    record: ExperimentRetryRecord,
    run_record: ExperimentRunRecord,
    combination: ExperimentRunCombination,
) -> None:
    if record.stage != STAGE_IN_SAMPLE:
        raise ValueError(
            f"重试记录 {record.retry_id} 阶段与样本内运行不一致："
            f"{record.stage!r}"
        )
    if record.freeze_id is not None:
        raise ValueError(
            f"样本内重试记录 {record.retry_id} 不能引用冻结记录"
        )
    if (
        record.experiment_run_id != run_record.experiment_run_id
        or record.preview_experiment_id != run_record.preview_experiment_id
    ):
        raise ValueError(
            f"重试记录 {record.retry_id} 引用的实验运行或预览标识与"
            "原运行记录不一致"
        )
    if record.combination_ordinal != combination.ordinal:
        raise ValueError(
            f"重试记录 {record.retry_id} 组合序号与目标组合不一致："
            f"{record.combination_ordinal} != {combination.ordinal}"
        )
    if (
        record.strategy_id != run_record.strategy_id
        or record.strategy_version != run_record.strategy_version
    ):
        raise ValueError(
            f"重试记录 {record.retry_id} 策略身份与原运行记录不一致"
        )
    if _serialize_parameters(record.parameters) != _serialize_parameters(
        combination.parameters
    ):
        raise ValueError(
            f"重试记录 {record.retry_id} 参数与目标组合不一致或被更改"
        )
    if record.conditions.to_payload() != run_record.conditions.to_payload():
        raise ValueError(
            f"重试记录 {record.retry_id} 固定运行条件与原运行记录不一致"
        )
    if record.interval.to_payload() != run_record.interval.to_payload():
        raise ValueError(
            f"重试记录 {record.retry_id} 区间与原运行记录不一致"
        )
    if (
        record.target_metric != run_record.target_metric
        or record.sort_direction != run_record.sort_direction
    ):
        raise ValueError(
            f"重试记录 {record.retry_id} 目标指标或排序方向与原运行记录"
            "不一致"
        )


def _validate_retry_against_out_of_sample(
    record: ExperimentRetryRecord,
    original: ExperimentOutOfSampleRunRecord,
) -> None:
    if record.stage != STAGE_OUT_OF_SAMPLE:
        raise ValueError(
            f"重试记录 {record.retry_id} 阶段与样本外运行不一致："
            f"{record.stage!r}"
        )
    if record.freeze_id != original.freeze_id:
        raise ValueError(
            f"重试记录 {record.retry_id} 冻结标识与原样本外运行记录不一致"
        )
    if (
        record.experiment_run_id != original.experiment_run_id
        or record.preview_experiment_id
        != original.preview_experiment_id
    ):
        raise ValueError(
            f"重试记录 {record.retry_id} 引用的实验运行或预览标识与"
            "原样本外运行记录不一致"
        )
    if (
        record.strategy_id != original.strategy_id
        or record.strategy_version != original.strategy_version
    ):
        raise ValueError(
            f"重试记录 {record.retry_id} 策略身份与原样本外运行记录不一致"
        )
    if _serialize_parameters(record.parameters) != _serialize_parameters(
        original.parameters
    ):
        raise ValueError(
            f"重试记录 {record.retry_id} 参数与原样本外运行记录不一致"
        )
    if record.conditions.to_payload() != original.conditions.to_payload():
        raise ValueError(
            f"重试记录 {record.retry_id} 固定运行条件与原样本外运行记录"
            "不一致"
        )
    if record.interval.to_payload() != original.interval.to_payload():
        raise ValueError(
            f"重试记录 {record.retry_id} 区间与原样本外运行记录不一致"
        )
    if (
        record.target_metric != original.target_metric
        or record.sort_direction != original.sort_direction
    ):
        raise ValueError(
            f"重试记录 {record.retry_id} 目标指标或排序方向与原样本外运行"
            "记录不一致"
        )


def _validate_retry_against_freeze(
    record: ExperimentRetryRecord,
    freeze: ExperimentFreezeRecord,
) -> None:
    if record.stage != STAGE_OUT_OF_SAMPLE:
        raise ValueError(
            f"重试记录 {record.retry_id} 不是样本外重试，不能引用冻结记录"
        )
    if record.freeze_id != freeze.freeze_id:
        raise ValueError(
            f"重试记录 {record.retry_id} 冻结标识与冻结记录不一致"
        )
    if (
        record.experiment_run_id != freeze.experiment_run_id
        or record.preview_experiment_id != freeze.preview_experiment_id
    ):
        raise ValueError(
            f"重试记录 {record.retry_id} 引用的运行或预览标识与冻结记录"
            "不一致"
        )
    if record.combination_ordinal != freeze.in_sample_result.ordinal:
        raise ValueError(
            f"重试记录 {record.retry_id} 组合序号与冻结所选候选不一致："
            f"{record.combination_ordinal} != "
            f"{freeze.in_sample_result.ordinal}"
        )
    if (
        record.strategy_id != freeze.strategy_id
        or record.strategy_version != freeze.strategy_version
    ):
        raise ValueError(
            f"重试记录 {record.retry_id} 策略身份与冻结记录不一致"
        )
    if _serialize_parameters(record.parameters) != _serialize_parameters(
        freeze.parameters
    ):
        raise ValueError(
            f"重试记录 {record.retry_id} 参数与冻结记录不一致或被替换"
        )
    if record.conditions.to_payload() != freeze.conditions.to_payload():
        raise ValueError(
            f"重试记录 {record.retry_id} 固定运行条件与冻结记录不一致"
        )
    if (
        record.interval.to_payload()
        != freeze.out_of_sample.to_payload()
    ):
        raise ValueError(
            f"重试记录 {record.retry_id} 区间与冻结样本外区间不一致"
        )
    if (
        record.target_metric != freeze.target_metric
        or record.sort_direction != freeze.sort_direction
    ):
        raise ValueError(
            f"重试记录 {record.retry_id} 目标指标或排序方向与冻结记录"
            "不一致"
        )


def _verify_out_of_sample_matches_freeze(
    record: ExperimentOutOfSampleRunRecord,
    freeze: ExperimentFreezeRecord,
) -> None:
    if record.freeze_id != freeze.freeze_id:
        raise ValueError("原样本外运行记录引用的冻结标识与冻结记录不一致")
    if (
        record.experiment_run_id != freeze.experiment_run_id
        or record.preview_experiment_id != freeze.preview_experiment_id
    ):
        raise ValueError(
            "原样本外运行记录引用的样本内运行或预览标识与冻结记录不一致"
        )
    if (
        record.strategy_id != freeze.strategy_id
        or record.strategy_version != freeze.strategy_version
    ):
        raise ValueError("原样本外运行记录策略身份与冻结记录不一致")
    if _serialize_parameters(record.parameters) != _serialize_parameters(
        freeze.parameters
    ):
        raise ValueError(
            "原样本外运行记录参数与冻结记录不一致或被替换"
        )
    if record.conditions.to_payload() != freeze.conditions.to_payload():
        raise ValueError("原样本外运行记录固定运行条件与冻结记录不一致")
    if (
        record.interval.to_payload()
        != freeze.out_of_sample.to_payload()
    ):
        raise ValueError(
            "原样本外运行记录区间与冻结样本外区间不一致或被替换"
        )
    if (
        record.target_metric != freeze.target_metric
        or record.sort_direction != freeze.sort_direction
    ):
        raise ValueError(
            "原样本外运行记录目标指标或排序方向与冻结记录不一致"
        )


def _validate_in_sample_chain(
    run_record: ExperimentRunRecord,
    combination: ExperimentRunCombination,
    chain: tuple[ExperimentRetryRecord, ...],
) -> None:
    if not chain:
        return
    if combination.status != RUN_STATUS_FAILED:
        raise ValueError(
            f"原样本内组合序号 {combination.ordinal} 状态为 {combination.status}，"
            "不是失败尝试，不能存在重试记录"
        )
    if chain[0].previous_failure_reason != combination.failure_reason:
        raise ValueError("首个样本内重试记录保留的前次失败原因与原组合不一致或记录已损坏")
    for record in chain:
        _validate_retry_against_in_sample(record, run_record, combination)


def _in_sample_results(
    run_record: ExperimentRunRecord,
    graph: _RetryGraph,
    *,
    as_of: datetime | None = None,
) -> ExperimentRunRecord:
    """每个组合只取一次有效尝试。复核冻结时只计入当时已有的重试。"""
    combinations = list(run_record.combinations)
    for root in graph.children:
        stage, kind, run_id, ordinal = root
        if (
            stage != STAGE_IN_SAMPLE
            or kind != PREVIOUS_ATTEMPT_KIND_IN_SAMPLE_COMBINATION
            or run_id != run_record.experiment_run_id
        ):
            continue
        if not 1 <= ordinal <= len(combinations):
            raise ValueError(f"重试组合序号 {ordinal} 不属于当前实验运行记录 {run_id}")
        original = combinations[ordinal - 1]
        chain = graph.chain_for_root(root)
        _validate_in_sample_chain(run_record, original, chain)
        latest = next(
            (item for item in reversed(chain) if as_of is None or item.created_at <= as_of),
            None,
        )
        if latest is not None:
            combinations[ordinal - 1] = replace(
                original,
                status=latest.status,
                run_id=latest.run_id,
                data_snapshot_id=latest.data_snapshot_id,
                metrics=latest.metrics,
                failure_reason=latest.failure_reason,
            )
    return replace(run_record, combinations=tuple(combinations))


def load_in_sample_results(
    experiment_root: Path | str,
    experiment_run_id: str,
    *,
    as_of: datetime | None = None,
) -> ExperimentRunRecord:
    """只读合并原始批量运行与已校验的重试链，供排序、冻结及其来源复核使用。"""
    _, payload = find_experiment_run(experiment_root, experiment_run_id)
    record = parse_experiment_run_payload(payload)
    if record.experiment_run_id != experiment_run_id:
        raise ValueError("实验运行记录标识与请求不一致")
    return _in_sample_results(record, _load_retry_graph(experiment_root), as_of=as_of)


def _resolve_in_sample_root(
    experiment_root: Path,
    *,
    run_id: str,
    ordinal: int,
) -> tuple[
    ExperimentRunRecord,
    ExperimentRunCombination,
    _AttemptNodeKey,
    tuple[ExperimentRetryRecord, ...],
    _RetryGraph,
]:
    _, payload = find_experiment_run(experiment_root, run_id)
    run_record = parse_experiment_run_payload(payload)
    if run_record.experiment_run_id != run_id:
        raise ValueError(
            "实验运行记录标识与请求不一致："
            f"{run_record.experiment_run_id!r} != {run_id!r}"
        )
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
            f"组合序号 {ordinal} 不属于当前实验运行记录 {run_id}"
            f"（可选序号 1..{len(run_record.combinations)}）"
        )
    graph = _load_retry_graph(experiment_root)
    root_key = _original_root_key(
        stage=STAGE_IN_SAMPLE,
        experiment_run_id=run_id,
        combination_ordinal=ordinal,
        out_of_sample_run_id=None,
    )
    chain = graph.chain_for_root(root_key)
    _validate_in_sample_chain(run_record, combination, chain)
    return run_record, combination, root_key, chain, graph


def _validate_out_of_sample_chain(
    original: ExperimentOutOfSampleRunRecord,
    chain: tuple[ExperimentRetryRecord, ...],
) -> None:
    original_id = original.out_of_sample_run_id
    if chain:
        if original.status != RUN_STATUS_FAILED:
            raise ValueError(
                f"原样本外运行 {original_id} 状态为 {original.status}，"
                "不是失败尝试，不能存在重试记录"
            )
        first = chain[0]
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
        for record in chain:
            _validate_retry_against_out_of_sample(record, original)


def _out_of_sample_chains(
    graph: _RetryGraph,
    originals: Mapping[str, ExperimentOutOfSampleRunRecord],
    freezes: Mapping[str, ExperimentFreezeRecord],
    *,
    only_freeze: str | None = None,
) -> dict[str, tuple[ExperimentRetryRecord, ...]]:
    """区间历史与分段报告共用原尝试、冻结选择和重试链校验。"""
    chains: dict[str, tuple[ExperimentRetryRecord, ...]] = {}
    for root, first in graph.children.items():
        stage, kind, original_id, _ = root
        if stage != STAGE_OUT_OF_SAMPLE or kind != PREVIOUS_ATTEMPT_KIND_OUT_OF_SAMPLE_RUN:
            continue
        original = originals.get(original_id)
        # 两端任一方指向本次冻结，都必须核对，防止错挂重试被静默丢弃。
        if (
            only_freeze is not None
            and first.freeze_id != only_freeze
            and (original is None or original.freeze_id != only_freeze)
        ):
            continue
        if original is None:
            raise ValueError(
                f"样本外重试记录 {first.retry_id} 引用了未知的样本外运行记录：{original_id}"
            )
        chain = graph.chain_for_root(root)
        _validate_out_of_sample_chain(original, chain)
        for retry in chain:
            _validate_retry_against_freeze(retry, freezes[original.freeze_id])
        chains[original_id] = chain
    return chains


def _resolve_out_of_sample_root(
    experiment_root: Path,
    *,
    original_id: str,
) -> tuple[
    ExperimentOutOfSampleRunRecord,
    _AttemptNodeKey,
    tuple[ExperimentRetryRecord, ...],
    _RetryGraph,
]:
    _, payload = find_experiment_out_of_sample_run(
        experiment_root, original_id
    )
    original = parse_experiment_out_of_sample_run_payload(payload)
    if original.out_of_sample_run_id != original_id:
        raise ValueError(
            "样本外运行记录标识与请求不一致："
            f"{original.out_of_sample_run_id!r} != {original_id!r}"
        )
    graph = _load_retry_graph(experiment_root)
    root_key = _original_root_key(
        stage=STAGE_OUT_OF_SAMPLE,
        experiment_run_id=original.experiment_run_id,
        combination_ordinal=None,
        out_of_sample_run_id=original_id,
    )
    chain = graph.chain_for_root(root_key)
    _validate_out_of_sample_chain(original, chain)
    return original, root_key, chain, graph


def resolve_retry_target(
    experiment_root: Path | str,
    *,
    stage: str,
    attempt_id: str,
    combination_ordinal: int | None = None,
) -> ResolvedRetryTarget:
    """按阶段与原尝试标识定位失败重试目标并校验完整尝试链。

    只读取已发布实验记录及其内部引用，不访问行情库、数据库或当前策略声明。
    样本内必须显式提供组合序号；样本外不接受组合序号，由冻结记录固定候选。
    """
    if isinstance(experiment_root, str):
        if not experiment_root.strip():
            raise ValueError("experiment_root 不能为空")
        root_path = Path(experiment_root)
    elif isinstance(experiment_root, Path):
        root_path = experiment_root
    else:
        raise ValueError(
            f"experiment_root 必须是 Path 或字符串：{experiment_root!r}"
        )
    if not root_path.exists():
        raise ValueError(f"实验根目录不存在：{root_path}")
    if not root_path.is_dir():
        raise NotADirectoryError(f"实验根路径不是目录：{root_path}")
    if stage not in (STAGE_IN_SAMPLE, STAGE_OUT_OF_SAMPLE):
        raise ValueError(
            f"stage 必须是 {STAGE_IN_SAMPLE} 或 {STAGE_OUT_OF_SAMPLE}："
            f"{stage!r}"
        )
    if not isinstance(attempt_id, str) or not _is_record_id(attempt_id):
        raise ValueError(
            "attempt_id 必须是 32 位小写十六进制 UUID："
            f"{attempt_id!r}"
        )
    if stage == STAGE_IN_SAMPLE:
        if combination_ordinal is None:
            raise ValueError(
                "样本内重试必须显式提供 --combination-ordinal 以定位失败组合"
            )
        if (
            isinstance(combination_ordinal, bool)
            or not isinstance(combination_ordinal, int)
            or combination_ordinal <= 0
        ):
            raise ValueError(
                "combination_ordinal 必须是正整数："
                f"{combination_ordinal!r}"
            )
    elif combination_ordinal is not None:
        raise ValueError(
            "样本外重试不接受 --combination-ordinal：候选与区间由冻结记录固定"
        )

    graph = _load_retry_graph(root_path)
    retry_target = graph.by_id.get(attempt_id)
    if retry_target is not None:
        if retry_target.stage != stage:
            raise ValueError(
                f"尝试标识 {attempt_id} 属于阶段 {retry_target.stage}，"
                f"与请求阶段 {stage} 不一致"
            )
        root_key = graph.root_by_retry[retry_target.retry_id]
        if root_key[0] != stage:
            raise ValueError(
                f"重试记录 {attempt_id} 的根尝试阶段与请求阶段不一致"
            )
        if stage == STAGE_IN_SAMPLE:
            assert combination_ordinal is not None
            if retry_target.combination_ordinal != combination_ordinal:
                raise ValueError(
                    f"重试记录 {attempt_id} 的组合序号 "
                    f"{retry_target.combination_ordinal} 与请求 "
                    f"{combination_ordinal} 不一致"
                )
            run_record, combo, loaded_root_key, chain, graph = (
                _resolve_in_sample_root(
                    root_path,
                    run_id=root_key[2],
                    ordinal=root_key[3],
                )
            )
            if loaded_root_key != root_key:
                raise ValueError("重试记录根节点与样本内运行来源不一致")
            if retry_target not in chain:
                raise ValueError(
                    f"重试记录 {attempt_id} 不在对应样本内重试链中"
                )
            is_latest = not graph.has_child(
                _retry_node_key(retry_target)
            )
            target_node_key = _retry_node_key(retry_target)
            return ResolvedRetryTarget(
                experiment_root=root_path,
                stage=stage,
                experiment_run_id=run_record.experiment_run_id,
                preview_experiment_id=run_record.preview_experiment_id,
                combination_ordinal=combo.ordinal,
                strategy_id=run_record.strategy_id,
                strategy_version=run_record.strategy_version,
                freeze_id=None,
                root_key=root_key,
                target_node_key=target_node_key,
                target_is_retry=True,
                target_retry=retry_target,
                chain=chain,
                is_latest=is_latest,
                target_status=retry_target.status,
                target_failure_reason=retry_target.failure_reason,
                run_record=run_record,
                original_combination=combo,
                original_out_of_sample=None,
            )
        original, root_key, chain, graph = _resolve_out_of_sample_root(
            root_path, original_id=root_key[2]
        )
        if retry_target not in chain:
            raise ValueError(
                f"重试记录 {attempt_id} 不在对应样本外重试链中"
            )
        return ResolvedRetryTarget(
            experiment_root=root_path,
            stage=stage,
            experiment_run_id=original.experiment_run_id,
            preview_experiment_id=original.preview_experiment_id,
            combination_ordinal=retry_target.combination_ordinal,
            strategy_id=original.strategy_id,
            strategy_version=original.strategy_version,
            freeze_id=original.freeze_id,
            root_key=root_key,
            target_node_key=_retry_node_key(retry_target),
            target_is_retry=True,
            target_retry=retry_target,
            chain=chain,
            is_latest=not graph.has_child(_retry_node_key(retry_target)),
            target_status=retry_target.status,
            target_failure_reason=retry_target.failure_reason,
            run_record=None,
            original_combination=None,
            original_out_of_sample=original,
        )

    # 目标不是重试记录：按原尝试标识定位。
    if stage == STAGE_IN_SAMPLE:
        assert combination_ordinal is not None
        run_record, combo, root_key, chain, graph = (
            _resolve_in_sample_root(
                root_path,
                run_id=attempt_id,
                ordinal=combination_ordinal,
            )
        )
        is_latest = not graph.has_child(root_key)
        target_status = combo.status
        target_failure_reason = combo.failure_reason
        return ResolvedRetryTarget(
            experiment_root=root_path,
            stage=stage,
            experiment_run_id=run_record.experiment_run_id,
            preview_experiment_id=run_record.preview_experiment_id,
            combination_ordinal=combo.ordinal,
            strategy_id=run_record.strategy_id,
            strategy_version=run_record.strategy_version,
            freeze_id=None,
            root_key=root_key,
            target_node_key=root_key,
            target_is_retry=False,
            target_retry=None,
            chain=chain,
            is_latest=is_latest,
            target_status=target_status,
            target_failure_reason=target_failure_reason,
            run_record=run_record,
            original_combination=combo,
            original_out_of_sample=None,
        )
    original, root_key, chain, graph = _resolve_out_of_sample_root(
        root_path, original_id=attempt_id
    )
    return ResolvedRetryTarget(
        experiment_root=root_path,
        stage=stage,
        experiment_run_id=original.experiment_run_id,
        preview_experiment_id=original.preview_experiment_id,
        combination_ordinal=None,
        strategy_id=original.strategy_id,
        strategy_version=original.strategy_version,
        freeze_id=original.freeze_id,
        root_key=root_key,
        target_node_key=root_key,
        target_is_retry=False,
        target_retry=None,
        chain=chain,
        is_latest=not graph.has_child(root_key),
        target_status=original.status,
        target_failure_reason=original.failure_reason,
        run_record=None,
        original_combination=None,
        original_out_of_sample=original,
    )


def require_retryable_target(target: ResolvedRetryTarget) -> None:
    """确认仅重试链最新一次且状态为失败的尝试；否则拒绝且不自动换参。"""
    if not isinstance(target, ResolvedRetryTarget):
        raise ValueError(
            f"target 必须是 ResolvedRetryTarget：{target!r}"
        )
    if not target.is_latest:
        raise ValueError(
            "只能重试该实验 / 阶段的最新一次尝试：所选尝试已有后续重试记录，"
            "请按最新失败尝试继续，不会回溯旧尝试或覆盖已有记录"
        )
    if target.target_status != RUN_STATUS_FAILED:
        raise ValueError(
            "只能重试状态为失败的尝试："
            f"当前状态 {target.target_status!r}"
        )
    if target.target_failure_reason is None:
        raise ValueError(
            f"失败尝试 {target.target_node_key[2]} 缺少可读失败原因"
        )


@contextmanager
def locked_retry_target(
    experiment_root: Path | str,
    *,
    stage: str,
    attempt_id: str,
    combination_ordinal: int | None = None,
) -> Iterator[ResolvedRetryTarget]:
    """按原实验运行互斥，持锁到结果包和后继记录均已发布。"""
    def resolve() -> ResolvedRetryTarget:
        target = resolve_retry_target(
            experiment_root,
            stage=stage,
            attempt_id=attempt_id,
            combination_ordinal=combination_ordinal,
        )
        require_retryable_target(target)
        return target

    # 同次样本内运行的不同组合还共享快照基准，不能各自并发选出首份快照。
    initial = resolve()
    run_id = initial.experiment_run_id
    directory, _ = find_experiment_run(initial.experiment_root, run_id)
    path = directory / EXPERIMENT_RUN_FILENAME
    if directory.is_symlink() or path.is_symlink() or not path.is_file():
        raise ValueError("实验运行记录不是普通文件")
    # 以不可变原记录为锁，拒绝重试也不创建文件。Windows 的字节锁会阻止重叠读取，
    # 把锁放到数据和缓冲预读范围之外，不扩展文件。POSIX 的 flock 是整文件协作锁。
    lock_offset = 1 << 40
    with path.open("rb") as handle:
        if not try_lock_file(handle, offset=lock_offset):
            raise ValueError("同一实验运行正在重试，请稍后查询重试历史")
        try:
            # 首次定位与取得锁之间，其他进程可能已发布后继。
            current = resolve()
            if current.experiment_run_id != run_id or current.root_key != initial.root_key:
                raise ValueError("实验重试来源已变化，拒绝执行")
            yield current
        finally:
            unlock_file(handle, offset=lock_offset)


@dataclass(frozen=True, slots=True)
class InSampleRetryPlan:
    """通过一致性核对后的样本内单组合重试计划。"""

    target: ResolvedRetryTarget
    preview: LoadedExperimentPreview
    combination: ExperimentCombination
    expected_snapshot_id: str | None
    previous_attempt_kind: str
    previous_attempt_id: str
    previous_failure_reason: str
    output_root: Path


def prepare_in_sample_retry(
    target: ResolvedRetryTarget,
    selection: StrategySelection,
    output_root: Path | str,
) -> InSampleRetryPlan:
    """核对原运行、预览、排序与结果包后准备样本内重试计划。"""
    if not isinstance(target, ResolvedRetryTarget):
        raise ValueError(
            f"target 必须是 ResolvedRetryTarget：{target!r}"
        )
    if target.stage != STAGE_IN_SAMPLE:
        raise ValueError(
            f"样本内重试计划要求阶段 {STAGE_IN_SAMPLE}：{target.stage!r}"
        )
    require_retryable_target(target)
    run_record = target.run_record
    combination_run = target.original_combination
    if run_record is None or combination_run is None:
        raise ValueError("样本内重试目标缺少原实验运行记录或组合")
    if not isinstance(selection, StrategySelection):
        raise ValueError(f"selection 必须是 StrategySelection：{selection!r}")
    if (
        selection.strategy_id != run_record.strategy_id
        or selection.version != run_record.strategy_version
    ):
        raise ValueError(
            "策略选择与原运行记录不一致："
            f"{selection.strategy_id}@{selection.version} != "
            f"{run_record.strategy_id}@{run_record.strategy_version}"
        )
    if selection.descriptor.interval is not Interval.DAILY:
        raise ValueError(
            f"策略 {selection.strategy_id} 版本 {selection.version} 的适用周期是 "
            f"{selection.descriptor.interval.value}，实验重试仅支持 "
            f"{Interval.DAILY.value}"
        )
    root = _normalize_output_root(output_root)
    _, preview_payload = find_experiment_preview(
        target.experiment_root, run_record.preview_experiment_id
    )
    preview = parse_experiment_preview_payload(
        preview_payload, descriptor=selection.descriptor
    )
    if preview.experiment_id != run_record.preview_experiment_id:
        raise ValueError(
            "运行记录引用的预览实验标识与预览记录不一致："
            f"{run_record.preview_experiment_id!r} != "
            f"{preview.experiment_id!r}"
        )
    _validate_run_matches_preview(run_record, preview)
    # 计入其他组合已完成的重试；原组合仍用于核对本次重试的失败来源。
    run_record = _in_sample_results(run_record, _load_retry_graph(target.experiment_root))
    ranking = rank_experiment_run(run_record, root)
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
            f"样本内排序存在 {len(ranking.anomalies)} 项异常，停止重试，"
            f"不追加尝试记录：{details}"
        )
    combination = next(
        (
            item
            for item in preview.valid_combinations
            if item.ordinal == target.combination_ordinal
        ),
        None,
    )
    if combination is None:
        raise ValueError(
            f"组合序号 {target.combination_ordinal} 在预览中不是有效组合，"
            "不能重试"
        )
    for record in target.chain:
        _validate_retry_against_in_sample(
            record, run_record, combination_run
        )
    if target.target_retry is None:
        if combination_run.failure_reason is None:
            raise ValueError("原失败组合缺少可读失败原因，拒绝重试")
        previous_kind = PREVIOUS_ATTEMPT_KIND_IN_SAMPLE_COMBINATION
        previous_id = run_record.experiment_run_id
        previous_reason = combination_run.failure_reason
    else:
        previous_kind = PREVIOUS_ATTEMPT_KIND_EXPERIMENT_RETRY
        previous_id = target.target_retry.retry_id
        previous_reason = target.target_retry.failure_reason or ""
        if not previous_reason:
            raise ValueError("前一次重试失败原因缺失")
    return InSampleRetryPlan(
        target=target,
        preview=preview,
        combination=combination,
        expected_snapshot_id=ranking.expected_snapshot_id,
        previous_attempt_kind=previous_kind,
        previous_attempt_id=previous_id,
        previous_failure_reason=previous_reason,
        output_root=root,
    )


def execute_in_sample_retry(
    store: MarketStore,
    selection: StrategySelection,
    plan: InSampleRetryPlan,
    *,
    retry_id: str | None = None,
    created_at: datetime | None = None,
) -> ExperimentRetryRecord:
    """执行样本内单组合重试并返回新的不可变重试尝试记录。

    成功结果包独立原子发布；策略、归属、快照一致性或发布失败只记录该次重试失败
    原因且不引用运行标识 / 快照 / 指标。调用前已将目标尝试核对为最新失败尝试。
    """
    if not isinstance(store, MarketStore):
        raise ValueError(f"store 必须是 MarketStore：{store!r}")
    if not isinstance(selection, StrategySelection):
        raise ValueError(f"selection 必须是 StrategySelection：{selection!r}")
    if not isinstance(plan, InSampleRetryPlan):
        raise ValueError(f"plan 必须是 InSampleRetryPlan：{plan!r}")
    target = plan.target
    run_record = target.run_record
    if run_record is None or target.original_combination is None:
        raise ValueError("样本内重试计划缺少原运行记录或目标组合")
    result = _execute_combination(
        store,
        selection,
        plan.preview,
        plan.combination,
        plan.output_root,
        expected_snapshot_id=plan.expected_snapshot_id,
    )
    resolved_id = uuid.uuid4().hex if retry_id is None else retry_id
    resolved_at = datetime.now(UTC) if created_at is None else created_at
    return ExperimentRetryRecord(
        retry_id=resolved_id,
        created_at=resolved_at,
        stage=STAGE_IN_SAMPLE,
        freeze_id=None,
        experiment_run_id=run_record.experiment_run_id,
        preview_experiment_id=run_record.preview_experiment_id,
        combination_ordinal=plan.combination.ordinal,
        strategy_id=run_record.strategy_id,
        strategy_version=run_record.strategy_version,
        parameters=plan.combination.parameters,
        conditions=run_record.conditions,
        interval=run_record.interval,
        target_metric=run_record.target_metric,
        sort_direction=run_record.sort_direction,
        previous_attempt_kind=plan.previous_attempt_kind,
        previous_attempt_id=plan.previous_attempt_id,
        previous_failure_reason=plan.previous_failure_reason,
        status=result.status,
        run_id=result.run_id,
        data_snapshot_id=result.data_snapshot_id,
        metrics=result.metrics,
        failure_reason=result.failure_reason,
    )


@dataclass(frozen=True, slots=True)
class OutOfSampleRetryPlan:
    """通过冻结来源复核后的样本外失败重试计划。"""

    target: ResolvedRetryTarget
    freeze: ExperimentFreezeRecord
    previous_attempt_kind: str
    previous_attempt_id: str
    previous_failure_reason: str
    output_root: Path


def prepare_out_of_sample_retry(
    target: ResolvedRetryTarget,
    selection: StrategySelection,
    output_root: Path | str,
) -> OutOfSampleRetryPlan:
    """复核冻结候选、来源记录、排序与结果包后准备样本外重试计划。"""
    if not isinstance(target, ResolvedRetryTarget):
        raise ValueError(
            f"target 必须是 ResolvedRetryTarget：{target!r}"
        )
    if target.stage != STAGE_OUT_OF_SAMPLE:
        raise ValueError(
            f"样本外重试计划要求阶段 {STAGE_OUT_OF_SAMPLE}："
            f"{target.stage!r}"
        )
    require_retryable_target(target)
    original = target.original_out_of_sample
    if original is None:
        raise ValueError("样本外重试目标缺少原样本外运行记录")
    if not isinstance(selection, StrategySelection):
        raise ValueError(f"selection 必须是 StrategySelection：{selection!r}")
    if target.freeze_id is None:
        raise ValueError("样本外重试目标缺少冻结标识，缺少有效冻结记录时拒绝")
    if target.freeze_id != original.freeze_id:
        raise ValueError("样本外重试目标冻结标识与原样本外运行记录不一致")
    root = _normalize_output_root(output_root)
    try:
        _, freeze_payload = find_experiment_freeze(
            target.experiment_root, target.freeze_id
        )
        freeze = parse_experiment_freeze_payload(
            freeze_payload, descriptor=selection.descriptor
        )
    except ValueError as exc:
        raise ValueError(
            f"样本外重试缺少有效冻结记录或冻结记录校验失败：{exc}"
        ) from exc
    if freeze.freeze_id != target.freeze_id:
        raise ValueError("冻结记录标识与请求不一致")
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
            f"{selection.descriptor.interval.value}，实验重试仅支持 "
            f"{Interval.DAILY.value}"
        )
    try:
        validate_experiment_freeze_descriptor(
            freeze, selection.descriptor
        )
        run_record = load_in_sample_results(
            target.experiment_root, freeze.experiment_run_id, as_of=freeze.created_at
        )
        _, preview_payload = find_experiment_preview(
            target.experiment_root, freeze.preview_experiment_id
        )
        preview = parse_experiment_preview_payload(
            preview_payload, descriptor=selection.descriptor
        )
        if preview.experiment_id != freeze.preview_experiment_id:
            raise ValueError(
                "冻结记录引用的预览实验标识不一致："
                f"{preview.experiment_id!r} != "
                f"{freeze.preview_experiment_id!r}"
            )
        ranking = rank_experiment_run(run_record, root)
        verify_experiment_freeze_against_sources(
            freeze,
            run_record=run_record,
            preview=preview,
            ranking=ranking,
            descriptor=selection.descriptor,
        )
    except ValueError as exc:
        raise ValueError(
            f"冻结记录来源复核失败，拒绝作为同一次验证重试：{exc}"
        ) from exc
    _verify_out_of_sample_matches_freeze(original, freeze)
    for record in target.chain:
        _validate_retry_against_freeze(record, freeze)
    if target.target_retry is None:
        assert original.failure_reason is not None
        previous_kind = PREVIOUS_ATTEMPT_KIND_OUT_OF_SAMPLE_RUN
        previous_id = original.out_of_sample_run_id
        previous_reason = original.failure_reason
    else:
        previous_kind = PREVIOUS_ATTEMPT_KIND_EXPERIMENT_RETRY
        previous_id = target.target_retry.retry_id
        previous_reason = target.target_retry.failure_reason or ""
        if not previous_reason:
            raise ValueError("前一次重试失败原因缺失")
    return OutOfSampleRetryPlan(
        target=target,
        freeze=freeze,
        previous_attempt_kind=previous_kind,
        previous_attempt_id=previous_id,
        previous_failure_reason=previous_reason,
        output_root=root,
    )


def execute_out_of_sample_retry(
    store: MarketStore,
    selection: StrategySelection,
    plan: OutOfSampleRetryPlan,
    *,
    retry_id: str | None = None,
    created_at: datetime | None = None,
) -> ExperimentRetryRecord:
    """按冻结候选与原样本外区间执行一次重试并返回不可变重试记录。"""
    if not isinstance(store, MarketStore):
        raise ValueError(f"store 必须是 MarketStore：{store!r}")
    if not isinstance(selection, StrategySelection):
        raise ValueError(f"selection 必须是 StrategySelection：{selection!r}")
    if not isinstance(plan, OutOfSampleRetryPlan):
        raise ValueError(
            f"plan 必须是 OutOfSampleRetryPlan：{plan!r}"
        )
    freeze = plan.freeze
    result = execute_out_of_sample_run(
        store, selection, freeze, plan.output_root
    )
    resolved_id = uuid.uuid4().hex if retry_id is None else retry_id
    resolved_at = datetime.now(UTC) if created_at is None else created_at
    return ExperimentRetryRecord(
        retry_id=resolved_id,
        created_at=resolved_at,
        stage=STAGE_OUT_OF_SAMPLE,
        freeze_id=freeze.freeze_id,
        experiment_run_id=freeze.experiment_run_id,
        preview_experiment_id=freeze.preview_experiment_id,
        combination_ordinal=freeze.in_sample_result.ordinal,
        strategy_id=freeze.strategy_id,
        strategy_version=freeze.strategy_version,
        parameters=dict(freeze.parameters),
        conditions=freeze.conditions,
        interval=freeze.out_of_sample,
        target_metric=freeze.target_metric,
        sort_direction=freeze.sort_direction,
        previous_attempt_kind=plan.previous_attempt_kind,
        previous_attempt_id=plan.previous_attempt_id,
        previous_failure_reason=plan.previous_failure_reason,
        status=result.status,
        run_id=result.run_id,
        data_snapshot_id=result.data_snapshot_id,
        metrics=result.metrics,
        failure_reason=result.failure_reason,
    )


@dataclass(frozen=True, slots=True)
class RetryHistoryAttempt:
    """只读重试历史中的一次尝试（原尝试或重试）。"""

    attempt_kind: str
    attempt_id: str
    combination_ordinal: int | None
    created_at: datetime
    status: str
    parameters: Mapping[str, int | Decimal]
    run_id: str | None
    data_snapshot_id: str | None
    metrics: Mapping[str, Any] | None
    failure_reason: str | None
    issues: tuple[ExperimentCombinationIssue, ...]
    previous_attempt_kind: str | None
    previous_attempt_id: str | None
    previous_failure_reason: str | None


@dataclass(frozen=True, slots=True)
class RetryHistory:
    """一次实验尝试的只读完整重试历史。"""

    stage: str
    strategy_id: str
    strategy_version: str
    experiment_run_id: str
    preview_experiment_id: str
    freeze_id: str | None
    combination_ordinal: int | None
    conditions: ExperimentConditions
    interval: ExperimentInterval
    target_metric: str
    sort_direction: str
    attempts: tuple[RetryHistoryAttempt, ...]


def load_retry_history(
    experiment_root: Path | str,
    *,
    stage: str,
    attempt_id: str,
    combination_ordinal: int | None = None,
) -> RetryHistory:
    """只读加载一次原尝试及其后续全部重试尝试，校验链与失败原因一致。

    不访问行情库、数据库、结果包或当前策略声明，不改写任何文件。
    """
    target = resolve_retry_target(
        experiment_root,
        stage=stage,
        attempt_id=attempt_id,
        combination_ordinal=combination_ordinal,
    )
    attempts: list[RetryHistoryAttempt] = []
    if stage == STAGE_IN_SAMPLE:
        assert target.run_record is not None
        assert target.original_combination is not None
        run_record = target.run_record
        combo = target.original_combination
        attempts.append(
            RetryHistoryAttempt(
                attempt_kind=PREVIOUS_ATTEMPT_KIND_IN_SAMPLE_COMBINATION,
                attempt_id=run_record.experiment_run_id,
                combination_ordinal=combo.ordinal,
                created_at=run_record.created_at,
                status=combo.status,
                parameters=combo.parameters,
                run_id=combo.run_id,
                data_snapshot_id=combo.data_snapshot_id,
                metrics=combo.metrics,
                failure_reason=combo.failure_reason,
                issues=combo.issues,
                previous_attempt_kind=None,
                previous_attempt_id=None,
                previous_failure_reason=None,
            )
        )
        conditions = run_record.conditions
        interval = run_record.interval
        target_metric = run_record.target_metric
        sort_direction = run_record.sort_direction
        freeze_id = None
    else:
        assert target.original_out_of_sample is not None
        original = target.original_out_of_sample
        attempts.append(
            RetryHistoryAttempt(
                attempt_kind=PREVIOUS_ATTEMPT_KIND_OUT_OF_SAMPLE_RUN,
                attempt_id=original.out_of_sample_run_id,
                combination_ordinal=None,
                created_at=original.created_at,
                status=original.status,
                parameters=original.parameters,
                run_id=original.run_id,
                data_snapshot_id=original.data_snapshot_id,
                metrics=original.metrics,
                failure_reason=original.failure_reason,
                issues=(),
                previous_attempt_kind=None,
                previous_attempt_id=None,
                previous_failure_reason=None,
            )
        )
        conditions = original.conditions
        interval = original.interval
        target_metric = original.target_metric
        sort_direction = original.sort_direction
        freeze_id = original.freeze_id
    for record in target.chain:
        attempts.append(
            RetryHistoryAttempt(
                attempt_kind=PREVIOUS_ATTEMPT_KIND_EXPERIMENT_RETRY,
                attempt_id=record.retry_id,
                combination_ordinal=record.combination_ordinal,
                created_at=record.created_at,
                status=record.status,
                parameters=record.parameters,
                run_id=record.run_id,
                data_snapshot_id=record.data_snapshot_id,
                metrics=record.metrics,
                failure_reason=record.failure_reason,
                issues=(),
                previous_attempt_kind=record.previous_attempt_kind,
                previous_attempt_id=record.previous_attempt_id,
                previous_failure_reason=record.previous_failure_reason,
            )
        )
    return RetryHistory(
        stage=stage,
        strategy_id=target.strategy_id,
        strategy_version=target.strategy_version,
        experiment_run_id=target.experiment_run_id,
        preview_experiment_id=target.preview_experiment_id,
        freeze_id=freeze_id,
        combination_ordinal=target.combination_ordinal,
        conditions=conditions,
        interval=interval,
        target_metric=target_metric,
        sort_direction=sort_direction,
        attempts=tuple(attempts),
    )
