"""已发布结果包的离线对比：输入差异与可比性判定（issue #78）。

本模块只读加载并校验两个已发布结果目录，复用 :func:`load_result_view` 的契约校验，
不重跑策略、不访问行情库或数据库，也不修改结果包。当前只负责对比前置判定：

- 逐项核对运行输入条件：标的、请求区间与实际会话、行情快照、复权模式、初始资金与
  币种、滚动观察窗口、无风险利率、交易规格、风险常量、可交易性、引擎与指标口径；
- 单列策略标识、版本与生效参数的变化（研究变量，允许不同）；
- 仅在全部输入条件一致、策略标识与版本一致且恰好一个既有参数取值变化时标为
  单参数对照（参数新增或移除不算）；
- 条件不同或关键信息缺失时保留两侧原值并逐项给出原因，状态分别标为
  ``conditions_differ`` / ``insufficient_information``；运行标识、创建时间与目录名
  不同不影响可比性；
- 旧 v1 / v2 结果包保持可读，缺失的生效策略参数等字段明确标为“当时未记录”并归入
  信息不足，不推断、不回填。

指标差值（#79）与首次执行事件差异（#80）在后续模块中基于同一对比结果扩展。
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.services.backtest.view import ResultView, load_result_view

__all__ = [
    "COMPARISON_STATUS_COMPARABLE",
    "COMPARISON_STATUS_CONDITIONS_DIFFER",
    "COMPARISON_STATUS_INSUFFICIENT_INFORMATION",
    "CONDITION_FIELDS",
    "BacktestComparison",
    "ComparisonIdentity",
    "ConditionFieldSpec",
    "FieldComparison",
    "ParameterChange",
    "StrategyComparison",
    "compare_result_packages",
    "compare_result_views",
]

#: 两个结果包的全部输入条件一致且关键信息完整，可继续计算绩效差值。
COMPARISON_STATUS_COMPARABLE = "comparable"
#: 至少一项运行输入条件不同；保留两侧原值但不计算差值或优劣判断。
COMPARISON_STATUS_CONDITIONS_DIFFER = "conditions_differ"
#: 至少一项关键信息缺失（如旧包未记录生效参数）；保留已记录原值并抑制差值。
COMPARISON_STATUS_INSUFFICIENT_INFORMATION = "insufficient_information"

#: 字段比较结果取值。
FIELD_STATUS_SAME = "same"
FIELD_STATUS_DIFFERENT = "different"
FIELD_STATUS_MISSING = "missing"

#: 参数变化类型。
PARAMETER_STATUS_ADDED = "added"
PARAMETER_STATUS_REMOVED = "removed"
PARAMETER_STATUS_CHANGED = "changed"

_MISSING = object()


@dataclass(frozen=True, slots=True)
class ConditionFieldSpec:
    """一个需要核对的运行输入条件在 manifest 中的位置与展示名。"""

    field: str
    label: str
    path: tuple[str, ...]


#: 判断“同条件比较”时必须逐项核对的 manifest 字段（顺序稳定）。
#: 策略标识、版本与生效参数不在此列，它们是允许变化的研究变量。
CONDITION_FIELDS: tuple[ConditionFieldSpec, ...] = (
    ConditionFieldSpec("instrument_key", "标的", ("instrument_key",)),
    ConditionFieldSpec(
        "requested_date_range.start_date",
        "请求起始日",
        ("requested_date_range", "start_date"),
    ),
    ConditionFieldSpec(
        "requested_date_range.end_date",
        "请求结束日",
        ("requested_date_range", "end_date"),
    ),
    ConditionFieldSpec(
        "requested_date_range.timezone",
        "请求区间时区",
        ("requested_date_range", "timezone"),
    ),
    ConditionFieldSpec(
        "actual_sessions.first_session",
        "实际首会话",
        ("actual_sessions", "first_session"),
    ),
    ConditionFieldSpec(
        "actual_sessions.last_session",
        "实际末会话",
        ("actual_sessions", "last_session"),
    ),
    ConditionFieldSpec(
        "actual_sessions.session_count",
        "实际会话数",
        ("actual_sessions", "session_count"),
    ),
    ConditionFieldSpec(
        "market_data.snapshot_id",
        "行情快照",
        ("market_data", "snapshot_id"),
    ),
    ConditionFieldSpec(
        "price_adjustment.mode",
        "复权模式",
        ("price_adjustment", "mode"),
    ),
    ConditionFieldSpec("initial_capital", "初始资金", ("initial_capital",)),
    ConditionFieldSpec("currency", "币种", ("currency",)),
    ConditionFieldSpec("lookback_bars", "滚动观察窗口", ("lookback_bars",)),
    ConditionFieldSpec(
        "risk_free_rate_annual",
        "无风险年利率",
        ("risk_free_rate_annual",),
    ),
    ConditionFieldSpec(
        "instrument_spec.price_tick",
        "最小价格变动",
        ("instrument_spec", "price_tick"),
    ),
    ConditionFieldSpec(
        "instrument_spec.min_trade_unit",
        "最小交易单位",
        ("instrument_spec", "min_trade_unit"),
    ),
    ConditionFieldSpec(
        "instrument_spec.slippage",
        "滑点",
        ("instrument_spec", "slippage"),
    ),
    ConditionFieldSpec(
        "instrument_spec.fee_per_unit",
        "每单位费用",
        ("instrument_spec", "fee_per_unit"),
    ),
    ConditionFieldSpec(
        "risk_constants.per_trade_risk_ratio",
        "单笔风险预算",
        ("risk_constants", "per_trade_risk_ratio"),
    ),
    ConditionFieldSpec(
        "risk_constants.monthly_risk_limit_ratio",
        "月度风险额度",
        ("risk_constants", "monthly_risk_limit_ratio"),
    ),
    ConditionFieldSpec(
        "tradability.name",
        "可交易性叠加名称",
        ("tradability", "name"),
    ),
    ConditionFieldSpec(
        "tradability.version",
        "可交易性叠加版本",
        ("tradability", "version"),
    ),
    ConditionFieldSpec("engine.id", "引擎标识", ("engine", "id")),
    ConditionFieldSpec("engine.version", "引擎版本", ("engine", "version")),
    ConditionFieldSpec(
        "formula_version",
        "指标口径版本",
        ("formula_version",),
    ),
)


@dataclass(frozen=True, slots=True)
class FieldComparison:
    """单个字段的两侧原值与比较结论。"""

    field: str
    label: str
    a_value: Any
    b_value: Any
    a_missing: bool
    b_missing: bool
    status: str
    reason: str | None


@dataclass(frozen=True, slots=True)
class ParameterChange:
    """策略专属参数在两份结果包之间的单项变化。"""

    name: str
    a_value: Any
    b_value: Any
    a_present: bool
    b_present: bool
    status: str


@dataclass(frozen=True, slots=True)
class StrategyComparison:
    """策略标识、版本与生效参数的单列对比结果。"""

    strategy_id: FieldComparison
    strategy_version: FieldComparison
    parameters: FieldComparison
    parameter_changes: tuple[ParameterChange, ...]
    single_parameter_control: bool


@dataclass(frozen=True, slots=True)
class ComparisonIdentity:
    """一侧结果包的运行身份摘要（只读）。"""

    side: str
    directory: Path
    run_id: str
    created_at: str
    schema_version: int
    formula_version: str
    strategy_id: str
    strategy_version: str
    strategy_parameters: Mapping[str, Any] | None


@dataclass(frozen=True, slots=True)
class BacktestComparison:
    """两份已发布结果包的离线对比结果（输入差异与可比性）。"""

    base: ResultView
    candidate: ResultView
    base_identity: ComparisonIdentity
    candidate_identity: ComparisonIdentity
    conditions: tuple[FieldComparison, ...]
    strategy: StrategyComparison
    status: str
    reasons: tuple[str, ...]


def _lookup(manifest: Mapping[str, Any], path: Sequence[str]) -> Any:
    current: Any = manifest
    for key in path:
        if not isinstance(current, Mapping) or key not in current:
            return _MISSING
        current = current[key]
    return current


def _value_key(value: Any) -> str:
    """按 JSON 规范形式比较原值，保留类型（如整数与字符串、布尔与整数）差异。"""
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        allow_nan=False,
    )


def _missing_field_reason(side: str, view: ResultView, field: str) -> str:
    schema_version = view.manifest.get("schema_version")
    if isinstance(schema_version, int) and not isinstance(schema_version, bool):
        package = f"{side} 结果包（schema v{schema_version}）"
    else:
        package = f"{side} 结果包"
    if field == "strategy.parameters":
        return f"{package}当时未记录生效策略参数，信息不足"
    return f"{package}未记录字段 {field}，信息不足"


def _compare_field(
    field: str,
    label: str,
    path: Sequence[str],
    base: ResultView,
    candidate: ResultView,
    *,
    condition: bool = True,
) -> FieldComparison:
    a_value = _lookup(base.manifest, path)
    b_value = _lookup(candidate.manifest, path)
    a_missing = a_value is _MISSING
    b_missing = b_value is _MISSING
    if a_missing or b_missing:
        reasons: list[str] = []
        if a_missing:
            reasons.append(_missing_field_reason("A", base, field))
        if b_missing:
            reasons.append(_missing_field_reason("B", candidate, field))
        return FieldComparison(
            field=field,
            label=label,
            a_value=None if a_missing else a_value,
            b_value=None if b_missing else b_value,
            a_missing=a_missing,
            b_missing=b_missing,
            status=FIELD_STATUS_MISSING,
            reason="；".join(reasons),
        )
    if _value_key(a_value) == _value_key(b_value):
        return FieldComparison(
            field=field,
            label=label,
            a_value=a_value,
            b_value=b_value,
            a_missing=False,
            b_missing=False,
            status=FIELD_STATUS_SAME,
            reason=None,
        )
    reason = (
        f"{label}（{field}）不同：运行条件不一致"
        if condition
        else None
    )
    return FieldComparison(
        field=field,
        label=label,
        a_value=a_value,
        b_value=b_value,
        a_missing=False,
        b_missing=False,
        status=FIELD_STATUS_DIFFERENT,
        reason=reason,
    )


def _recorded_strategy_parameters(view: ResultView) -> dict[str, Any] | None:
    """返回已记录的生效策略参数；v1 / v2 旧包视为当时未记录。"""
    manifest = view.manifest
    schema_version = manifest.get("schema_version")
    if (
        isinstance(schema_version, bool)
        or not isinstance(schema_version, int)
        or schema_version < 3
    ):
        return None
    strategy = manifest.get("strategy")
    if not isinstance(strategy, Mapping):
        return None
    parameters = strategy.get("parameters")
    if not isinstance(parameters, dict):
        return None
    return dict(parameters)


def _parameter_changes(
    a_parameters: Mapping[str, Any],
    b_parameters: Mapping[str, Any],
) -> tuple[ParameterChange, ...]:
    changes: list[ParameterChange] = []
    for name in sorted(set(a_parameters) | set(b_parameters)):
        a_present = name in a_parameters
        b_present = name in b_parameters
        a_value = a_parameters.get(name)
        b_value = b_parameters.get(name)
        if not a_present:
            changes.append(
                ParameterChange(
                    name=name,
                    a_value=None,
                    b_value=b_value,
                    a_present=False,
                    b_present=True,
                    status=PARAMETER_STATUS_ADDED,
                )
            )
            continue
        if not b_present:
            changes.append(
                ParameterChange(
                    name=name,
                    a_value=a_value,
                    b_value=None,
                    a_present=True,
                    b_present=False,
                    status=PARAMETER_STATUS_REMOVED,
                )
            )
            continue
        if _value_key(a_value) != _value_key(b_value):
            changes.append(
                ParameterChange(
                    name=name,
                    a_value=a_value,
                    b_value=b_value,
                    a_present=True,
                    b_present=True,
                    status=PARAMETER_STATUS_CHANGED,
                )
            )
    return tuple(changes)


def _identity(side: str, view: ResultView) -> ComparisonIdentity:
    manifest = view.manifest
    strategy = manifest.get("strategy")
    if not isinstance(strategy, Mapping):
        strategy = {}
    schema_version = manifest.get("schema_version")
    # load_result_view 已保证 schema_version 为受支持的整数。
    checked_schema_version = (
        schema_version
        if isinstance(schema_version, int) and not isinstance(schema_version, bool)
        else 0
    )
    return ComparisonIdentity(
        side=side,
        directory=view.directory,
        run_id=str(manifest.get("run_id", "")),
        created_at=str(manifest.get("created_at", "")),
        schema_version=checked_schema_version,
        formula_version=str(manifest.get("formula_version", "")),
        strategy_id=str(strategy.get("id", "")),
        strategy_version=str(strategy.get("version", "")),
        strategy_parameters=_recorded_strategy_parameters(view),
    )


def compare_result_views(
    base: ResultView,
    candidate: ResultView,
) -> BacktestComparison:
    """对比两个已通过只读契约校验的结果视图，判定输入差异与可比性。"""
    if not isinstance(base, ResultView):
        raise ValueError(f"base 必须是 ResultView：{base!r}")
    if not isinstance(candidate, ResultView):
        raise ValueError(f"candidate 必须是 ResultView：{candidate!r}")

    conditions = tuple(
        _compare_field(
            spec.field,
            spec.label,
            spec.path,
            base,
            candidate,
        )
        for spec in CONDITION_FIELDS
    )
    strategy_id = _compare_field(
        "strategy.id",
        "策略标识",
        ("strategy", "id"),
        base,
        candidate,
        condition=False,
    )
    strategy_version = _compare_field(
        "strategy.version",
        "策略版本",
        ("strategy", "version"),
        base,
        candidate,
        condition=False,
    )

    a_parameters = _recorded_strategy_parameters(base)
    b_parameters = _recorded_strategy_parameters(candidate)
    a_missing = a_parameters is None
    b_missing = b_parameters is None
    if a_missing or b_missing:
        missing_reasons: list[str] = []
        if a_missing:
            missing_reasons.append(
                _missing_field_reason("A", base, "strategy.parameters")
            )
        if b_missing:
            missing_reasons.append(
                _missing_field_reason("B", candidate, "strategy.parameters")
            )
        parameter_changes: tuple[ParameterChange, ...] = ()
        parameters_comparison = FieldComparison(
            field="strategy.parameters",
            label="生效策略参数",
            a_value=a_parameters,
            b_value=b_parameters,
            a_missing=a_missing,
            b_missing=b_missing,
            status=FIELD_STATUS_MISSING,
            reason="；".join(missing_reasons),
        )
    else:
        assert a_parameters is not None
        assert b_parameters is not None
        parameter_changes = _parameter_changes(a_parameters, b_parameters)
        if parameter_changes:
            names = "、".join(change.name for change in parameter_changes)
            parameters_comparison = FieldComparison(
                field="strategy.parameters",
                label="生效策略参数",
                a_value=a_parameters,
                b_value=b_parameters,
                a_missing=False,
                b_missing=False,
                status=FIELD_STATUS_DIFFERENT,
                reason=f"生效策略参数有 {len(parameter_changes)} 项变化：{names}",
            )
        else:
            parameters_comparison = FieldComparison(
                field="strategy.parameters",
                label="生效策略参数",
                a_value=a_parameters,
                b_value=b_parameters,
                a_missing=False,
                b_missing=False,
                status=FIELD_STATUS_SAME,
                reason=None,
            )

    conditions_all_same = all(
        item.status == FIELD_STATUS_SAME for item in conditions
    )
    strategy_identity_same = (
        strategy_id.status == FIELD_STATUS_SAME
        and strategy_version.status == FIELD_STATUS_SAME
    )
    parameters_recorded = not a_missing and not b_missing
    single_parameter_control = (
        conditions_all_same
        and strategy_identity_same
        and parameters_recorded
        and len(parameter_changes) == 1
        and parameter_changes[0].status == PARAMETER_STATUS_CHANGED
    )
    strategy_comparison = StrategyComparison(
        strategy_id=strategy_id,
        strategy_version=strategy_version,
        parameters=parameters_comparison,
        parameter_changes=parameter_changes,
        single_parameter_control=single_parameter_control,
    )

    condition_differences = [
        item for item in conditions if item.status == FIELD_STATUS_DIFFERENT
    ]
    condition_missing = [
        item for item in conditions if item.status == FIELD_STATUS_MISSING
    ]
    identity_missing = [
        item
        for item in (strategy_id, strategy_version)
        if item.status == FIELD_STATUS_MISSING
    ]
    if condition_differences:
        status = COMPARISON_STATUS_CONDITIONS_DIFFER
    elif condition_missing or identity_missing or not parameters_recorded:
        status = COMPARISON_STATUS_INSUFFICIENT_INFORMATION
    else:
        status = COMPARISON_STATUS_COMPARABLE

    reasons: list[str] = []
    for item in conditions:
        if item.status != FIELD_STATUS_SAME and item.reason is not None:
            reasons.append(item.reason)
    for item in (*identity_missing, parameters_comparison):
        if (
            item.status == FIELD_STATUS_MISSING
            and item.reason is not None
        ):
            reasons.append(item.reason)

    return BacktestComparison(
        base=base,
        candidate=candidate,
        base_identity=_identity("A", base),
        candidate_identity=_identity("B", candidate),
        conditions=conditions,
        strategy=strategy_comparison,
        status=status,
        reasons=tuple(reasons),
    )


def compare_result_packages(
    base_directory: Path | str,
    candidate_directory: Path | str,
) -> BacktestComparison:
    """只读加载并校验两个已发布结果目录，返回输入差异与可比性判定。

    :raises FileNotFoundError: 目录或六类必需文件缺失
    :raises NotADirectoryError: 给定路径不是目录
    :raises ValueError: 任一结果包损坏、schema 或版本不支持、清单与文件不一致
    """
    base = load_result_view(base_directory)
    candidate = load_result_view(candidate_directory)
    return compare_result_views(base, candidate)
