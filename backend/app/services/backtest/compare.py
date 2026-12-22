"""已发布结果包的离线对比：输入差异、可比性判定、指标差值与执行事件差异（issue #78、#79、#80）。

本模块只读加载并校验两个已发布结果目录，复用 :func:`load_result_view` 的契约校验，
不重跑策略、不访问行情库或数据库，也不修改结果包：

- 逐项核对运行输入条件：标的、请求区间与实际会话、行情快照、复权模式、初始资金与
  币种、滚动观察窗口、无风险利率、交易规格、风险常量、可交易性、引擎与指标口径；
- 单列策略标识、版本与生效参数的变化（研究变量，允许不同）；
- 仅在全部输入条件一致、策略标识与版本一致且恰好一个既有参数取值变化时标为
  单参数对照（参数新增或移除不算）；
- 条件不同或关键信息缺失时保留两侧原值并逐项给出原因，状态分别标为
  ``conditions_differ`` / ``insufficient_information``；运行标识、创建时间与目录名
  不同不影响可比性；
- 并列保留并展示六项核心指标（总收益率、最大资产回撤率、平仓交易数、胜率、盈亏比、
  夏普比率）的两侧原值与单位；仅在 ``comparable`` 且两侧均有定义时计算 B 减 A：
  总收益率 / 最大资产回撤率 / 胜率的差用百分点，平仓交易数用笔，盈亏比与夏普比率
  用数值差，使用 :class:`~decimal.Decimal` 保持十进制精度；任一侧无定义或未记录时
  差值留空并保留原因，真实零值正常参与计算；短样本标记按侧保留并展示；
- 旧 v1 / v2 结果包保持可读，缺失的生效策略参数、指标或短样本标记等明确标为
  “当时未记录”并归入信息不足，不推断、不回填；
- 按会话时间与会话内执行顺序核对两侧执行事件账本的事件类型、仓位批次、价格、数量、
  费用与原因（覆盖成交与非成交事件），用最长公共子序列对齐避免单侧缺失导致后续事件
  错位，定位并展示首次差异的会话、两侧原始记录与差异字段；完全一致时明确报告未发现
  执行差异，不以成交时刻反推未记录信号，也不作优劣判断。
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation, localcontext
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from app.services.backtest.encoding import canonical_decimal
from app.services.backtest.metrics import SHORT_SAMPLE_KEY
from app.services.backtest.view import ResultView, load_result_view

__all__ = [
    "COMPARED_METRICS",
    "COMPARISON_STATUS_COMPARABLE",
    "COMPARISON_STATUS_CONDITIONS_DIFFER",
    "COMPARISON_STATUS_INSUFFICIENT_INFORMATION",
    "CONDITION_FIELDS",
    "DIFFERENCE_STATUS_COMPUTED",
    "DIFFERENCE_STATUS_NOT_COMPARABLE",
    "DIFFERENCE_STATUS_UNAVAILABLE",
    "DIFFERENCE_UNIT_COUNT",
    "DIFFERENCE_UNIT_NUMERIC",
    "DIFFERENCE_UNIT_PERCENTAGE_POINT",
    "EXECUTION_COMPARED_FIELDS",
    "EXECUTION_DIFF_KIND_A_MISSING",
    "EXECUTION_DIFF_KIND_B_MISSING",
    "EXECUTION_DIFF_KIND_FIELD_CHANGE",
    "EXECUTION_DIFF_STATUS_DIFFERENT",
    "EXECUTION_DIFF_STATUS_IDENTICAL",
    "METRIC_STATUS_DEFINED",
    "METRIC_STATUS_MISSING",
    "METRIC_STATUS_UNDEFINED",
    "BacktestComparison",
    "ComparisonIdentity",
    "ConditionFieldSpec",
    "ExecutionComparison",
    "ExecutionEventFieldDifference",
    "ExecutionEventFieldSpec",
    "ExecutionEventRecord",
    "FieldComparison",
    "FirstExecutionDifference",
    "MetricComparison",
    "MetricFieldSpec",
    "MetricSide",
    "MetricsComparison",
    "ParameterChange",
    "ShortSampleInfo",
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

#: 单侧指标状态。
METRIC_STATUS_DEFINED = "defined"
METRIC_STATUS_UNDEFINED = "undefined"
#: 结果包既没有该指标的值，也没有 unavailable 原因（旧包或手写包未记录）。
METRIC_STATUS_MISSING = "missing"

#: 差值状态。
DIFFERENCE_STATUS_COMPUTED = "computed"
#: 对比状态不是 comparable，按规则不计算差值。
DIFFERENCE_STATUS_NOT_COMPARABLE = "not_comparable"
#: 可比较但任一侧指标无定义或未记录，差值留空并保留原因。
DIFFERENCE_STATUS_UNAVAILABLE = "unavailable"

#: 差值单位：比例/收益率类指标换算为百分点，计数用笔，其余用原数值差。
DIFFERENCE_UNIT_PERCENTAGE_POINT = "percentage_point"
DIFFERENCE_UNIT_COUNT = "count"
DIFFERENCE_UNIT_NUMERIC = "numeric"

#: 执行事件序列对比状态：完全一致或存在首次差异。
EXECUTION_DIFF_STATUS_IDENTICAL = "identical"
EXECUTION_DIFF_STATUS_DIFFERENT = "different"

#: 首次执行差异类型：两侧事件字段不同，或单侧缺少该事件。
EXECUTION_DIFF_KIND_FIELD_CHANGE = "field_change"
EXECUTION_DIFF_KIND_A_MISSING = "a_missing"
EXECUTION_DIFF_KIND_B_MISSING = "b_missing"

_ONE_HUNDRED = Decimal(100)
_HIGH_PRECISION = 50

_MISSING = object()


@dataclass(frozen=True, slots=True)
class MetricFieldSpec:
    """一项核心对比指标在 ``metrics.json`` 中的键名、展示名与单位约定。"""

    metric: str
    label: str
    value_unit: str
    difference_unit: str


#: 离线对比固定并列展示的六项核心指标（顺序稳定）。
COMPARED_METRICS: tuple[MetricFieldSpec, ...] = (
    MetricFieldSpec(
        "nav_total_return",
        "总收益率",
        "return",
        DIFFERENCE_UNIT_PERCENTAGE_POINT,
    ),
    MetricFieldSpec(
        "max_asset_drawdown_pct",
        "最大资产回撤率",
        "ratio",
        DIFFERENCE_UNIT_PERCENTAGE_POINT,
    ),
    MetricFieldSpec(
        "trade_count",
        "平仓交易数",
        "count",
        DIFFERENCE_UNIT_COUNT,
    ),
    MetricFieldSpec(
        "win_rate",
        "胜率",
        "ratio",
        DIFFERENCE_UNIT_PERCENTAGE_POINT,
    ),
    MetricFieldSpec(
        "payoff_ratio",
        "盈亏比",
        "ratio",
        DIFFERENCE_UNIT_NUMERIC,
    ),
    MetricFieldSpec(
        "sharpe",
        "夏普比率",
        "ratio",
        DIFFERENCE_UNIT_NUMERIC,
    ),
)


@dataclass(frozen=True, slots=True)
class MetricSide:
    """单侧结果包中某项指标的原值状态与原因。"""

    side: str
    status: str
    value: Any
    reason: str | None


@dataclass(frozen=True, slots=True)
class MetricComparison:
    """一项核心指标在 A、B 两侧的原值、差值与原因。"""

    metric: str
    label: str
    value_unit: str
    difference_unit: str
    a: MetricSide
    b: MetricSide
    difference: str | int | None
    difference_status: str
    difference_reason: str | None


@dataclass(frozen=True, slots=True)
class ShortSampleInfo:
    """单侧结果包的短样本标记（只读展示，不推断缺失内容）。"""

    side: str
    recorded: bool
    is_short_sample: bool | None
    elapsed_days: str | None
    threshold_days: int | None
    reason: str | None


@dataclass(frozen=True, slots=True)
class MetricsComparison:
    """六项核心指标的并列对比结果与两侧短样本标记。"""

    items: tuple[MetricComparison, ...]
    base_short_sample: ShortSampleInfo
    candidate_short_sample: ShortSampleInfo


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
class ExecutionEventFieldSpec:
    """执行事件对比时逐项核对的字段与展示名。"""

    field: str
    label: str


#: 执行事件核对字段（顺序稳定）：不比较账本全局序号，只按会话内顺序对齐。
EXECUTION_COMPARED_FIELDS: tuple[ExecutionEventFieldSpec, ...] = (
    ExecutionEventFieldSpec("kind", "事件类型"),
    ExecutionEventFieldSpec("lot_id", "仓位批次"),
    ExecutionEventFieldSpec("price", "价格"),
    ExecutionEventFieldSpec("qty", "数量"),
    ExecutionEventFieldSpec("fee", "费用"),
    ExecutionEventFieldSpec("reason", "原因"),
)


@dataclass(frozen=True, slots=True)
class ExecutionEventRecord:
    """一侧结果包执行账本中的一条原始事件记录（只读保留原值）。"""

    side: str
    seq: int
    session_ts: str
    kind: str
    reason: Any
    instrument_key: Any
    lot_id: Any
    price: Any
    qty: Any
    fee: Any
    realized_pnl: Any


@dataclass(frozen=True, slots=True)
class ExecutionEventFieldDifference:
    """首次差异事件中一个被核对字段的两侧原值。"""

    field: str
    label: str
    a_value: Any
    b_value: Any


@dataclass(frozen=True, slots=True)
class FirstExecutionDifference:
    """两次运行最早不同的执行事件：会话、差异类型与两侧记录。

    ``difference_kind`` 为 ``field_change`` 时两侧均有事件并列出字段差异；
    为 ``a_missing`` / ``b_missing`` 时对应侧无该会话事件，另一侧保留原记录。
    """

    session_ts: str
    difference_kind: str
    a_event: ExecutionEventRecord | None
    b_event: ExecutionEventRecord | None
    field_differences: tuple[ExecutionEventFieldDifference, ...]


@dataclass(frozen=True, slots=True)
class ExecutionComparison:
    """两侧执行事件账本的只读对比结论。"""

    status: str
    first_difference: FirstExecutionDifference | None
    base_event_count: int
    candidate_event_count: int


@dataclass(frozen=True, slots=True)
class BacktestComparison:
    """两份已发布结果包的离线对比结果（输入差异、可比性、指标差值与执行事件差异）。"""

    base: ResultView
    candidate: ResultView
    base_identity: ComparisonIdentity
    candidate_identity: ComparisonIdentity
    conditions: tuple[FieldComparison, ...]
    strategy: StrategyComparison
    status: str
    reasons: tuple[str, ...]
    metrics: MetricsComparison
    executions: ExecutionComparison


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


def _missing_metric_reason(view: ResultView, metric: str) -> str:
    schema_version = view.manifest.get("schema_version")
    if isinstance(schema_version, int) and not isinstance(schema_version, bool):
        package = f"结果包（schema v{schema_version}）"
    else:
        package = "结果包"
    return f"{package}未记录指标 {metric}，信息不足"


def _parse_metric_decimal(metric: str, value: Any) -> Decimal:
    if not isinstance(value, str):
        raise ValueError(
            f"metrics.json 指标 {metric!r} 必须是规范十进制字符串：{value!r}"
        )
    try:
        parsed = Decimal(value)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(
            f"metrics.json 指标 {metric!r} 不是合法十进制数：{value!r}"
        ) from exc
    if not parsed.is_finite():
        raise ValueError(
            f"metrics.json 指标 {metric!r} 必须是有限十进制数：{value!r}"
        )
    return parsed


def _validate_metric_value(spec: MetricFieldSpec, value: Any) -> None:
    if spec.value_unit == "count":
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(
                f"metrics.json 指标 {spec.metric!r} 必须是整数：{value!r}"
            )
        if value < 0:
            raise ValueError(
                f"metrics.json 指标 {spec.metric!r} 不能为负数：{value!r}"
            )
        return
    _parse_metric_decimal(spec.metric, value)


def _metric_side(
    side: str,
    view: ResultView,
    spec: MetricFieldSpec,
) -> MetricSide:
    values = view.metrics.get("metrics")
    unavailable = view.metrics.get("unavailable")
    if not isinstance(values, Mapping) or not isinstance(unavailable, Mapping):
        raise ValueError("metrics.json 缺少 metrics 或 unavailable 对象")
    if spec.metric in values:
        raw_value = values[spec.metric]
        if raw_value is not None:
            _validate_metric_value(spec, raw_value)
            return MetricSide(
                side=side,
                status=METRIC_STATUS_DEFINED,
                value=raw_value,
                reason=None,
            )
        reason = unavailable.get(spec.metric)
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError(
                f"metrics.json 指标 {spec.metric!r} 值为 null 但缺少无定义原因"
            )
        return MetricSide(
            side=side,
            status=METRIC_STATUS_UNDEFINED,
            value=None,
            reason=reason,
        )
    if spec.metric in unavailable:
        reason = unavailable[spec.metric]
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError(
                f"metrics.json 指标 {spec.metric!r} 的无定义原因不能为空"
            )
        return MetricSide(
            side=side,
            status=METRIC_STATUS_UNDEFINED,
            value=None,
            reason=reason,
        )
    return MetricSide(
        side=side,
        status=METRIC_STATUS_MISSING,
        value=None,
        reason=_missing_metric_reason(view, spec.metric),
    )


def _metric_difference(
    spec: MetricFieldSpec,
    a: MetricSide,
    b: MetricSide,
    comparison_status: str,
) -> tuple[str | int | None, str, str | None]:
    if comparison_status != COMPARISON_STATUS_COMPARABLE:
        if comparison_status == COMPARISON_STATUS_CONDITIONS_DIFFER:
            reason = "运行条件不同，不计算 B−A 差值（见输入差异与可比性）"
        else:
            reason = "关键信息不足，不计算 B−A 差值（见输入差异与可比性）"
        return None, DIFFERENCE_STATUS_NOT_COMPARABLE, reason
    if (
        a.status != METRIC_STATUS_DEFINED
        or b.status != METRIC_STATUS_DEFINED
    ):
        reasons: list[str] = []
        for side in (a, b):
            if side.status == METRIC_STATUS_UNDEFINED:
                reasons.append(f"{side.side} 无定义：{side.reason}")
            elif side.status == METRIC_STATUS_MISSING:
                reasons.append(f"{side.side} 当时未记录：{side.reason}")
        return None, DIFFERENCE_STATUS_UNAVAILABLE, "；".join(reasons)
    if spec.value_unit == "count":
        a_count = a.value
        b_count = b.value
        assert isinstance(a_count, int) and isinstance(b_count, int)
        return b_count - a_count, DIFFERENCE_STATUS_COMPUTED, None
    a_decimal = _parse_metric_decimal(spec.metric, a.value)
    b_decimal = _parse_metric_decimal(spec.metric, b.value)
    with localcontext() as context:
        context.prec = _HIGH_PRECISION
        difference = b_decimal - a_decimal
        if spec.difference_unit == DIFFERENCE_UNIT_PERCENTAGE_POINT:
            difference *= _ONE_HUNDRED
        difference_text = canonical_decimal(
            difference, name="metric difference"
        )
    return (
        difference_text,
        DIFFERENCE_STATUS_COMPUTED,
        None,
    )


def _short_sample_info(side: str, view: ResultView) -> ShortSampleInfo:
    payload = view.metrics.get(SHORT_SAMPLE_KEY)
    if payload is None:
        return ShortSampleInfo(
            side=side,
            recorded=False,
            is_short_sample=None,
            elapsed_days=None,
            threshold_days=None,
            reason=None,
        )
    if not isinstance(payload, Mapping):
        raise ValueError(f"metrics.json 的 {SHORT_SAMPLE_KEY!r} 必须是对象")
    is_short_sample = payload.get("is_short_sample")
    elapsed_days = payload.get("elapsed_days")
    threshold_days = payload.get("threshold_days")
    reason = payload.get("reason")
    if (
        not isinstance(is_short_sample, bool)
        or not isinstance(elapsed_days, str)
        or isinstance(threshold_days, bool)
        or not isinstance(threshold_days, int)
        or not isinstance(reason, str)
    ):
        raise ValueError(f"metrics.json 的 {SHORT_SAMPLE_KEY!r} 结构不合法")
    return ShortSampleInfo(
        side=side,
        recorded=True,
        is_short_sample=is_short_sample,
        elapsed_days=elapsed_days,
        threshold_days=threshold_days,
        reason=reason,
    )


def _compare_metrics(
    base: ResultView,
    candidate: ResultView,
    comparison_status: str,
) -> MetricsComparison:
    items: list[MetricComparison] = []
    for spec in COMPARED_METRICS:
        a = _metric_side("A", base, spec)
        b = _metric_side("B", candidate, spec)
        difference, difference_status, difference_reason = _metric_difference(
            spec, a, b, comparison_status
        )
        items.append(
            MetricComparison(
                metric=spec.metric,
                label=spec.label,
                value_unit=spec.value_unit,
                difference_unit=spec.difference_unit,
                a=a,
                b=b,
                difference=difference,
                difference_status=difference_status,
                difference_reason=difference_reason,
            )
        )
    return MetricsComparison(
        items=tuple(items),
        base_short_sample=_short_sample_info("A", base),
        candidate_short_sample=_short_sample_info("B", candidate),
    )


def _parse_execution_session_ts(
    value: Any,
    *,
    label: str,
) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} 缺少非空字符串字段 'session_ts'")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(
            f"{label} 的 session_ts 不是合法 ISO 8601 时间：{value!r}"
        ) from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(
            f"{label} 的 session_ts 必须带时区：{value!r}"
        )
    return parsed.astimezone(UTC)


def _index_execution_events(
    view: ResultView,
    side: str,
) -> tuple[tuple[ExecutionEventRecord, datetime], ...]:
    indexed: list[tuple[ExecutionEventRecord, datetime]] = []
    for index, raw in enumerate(view.executions, start=1):
        label = f"{side} 结果包 executions.jsonl 第 {index} 条记录"
        seq = raw.get("seq")
        if isinstance(seq, bool) or not isinstance(seq, int) or seq <= 0:
            raise ValueError(f"{label} 的 seq 必须是正整数：{seq!r}")
        session_ts = raw.get("session_ts")
        session_dt = _parse_execution_session_ts(session_ts, label=label)
        kind = raw.get("kind")
        if not isinstance(kind, str) or not kind.strip():
            raise ValueError(f"{label} 缺少非空字符串字段 'kind'")
        assert isinstance(session_ts, str)
        record = ExecutionEventRecord(
            side=side,
            seq=seq,
            session_ts=session_ts,
            kind=kind,
            reason=raw.get("reason"),
            instrument_key=raw.get("instrument_key"),
            lot_id=raw.get("lot_id"),
            price=raw.get("price"),
            qty=raw.get("qty"),
            fee=raw.get("fee"),
            realized_pnl=raw.get("realized_pnl"),
        )
        indexed.append((record, session_dt))
    return tuple(indexed)


def _group_execution_events(
    indexed: Sequence[tuple[ExecutionEventRecord, datetime]],
) -> dict[datetime, list[ExecutionEventRecord]]:
    groups: dict[datetime, list[ExecutionEventRecord]] = {}
    for record, session_dt in indexed:
        groups.setdefault(session_dt, []).append(record)
    for records in groups.values():
        records.sort(key=lambda item: item.seq)
    return groups


def _execution_key(record: ExecutionEventRecord) -> tuple[str, ...]:
    return tuple(
        _value_key(getattr(record, spec.field))
        for spec in EXECUTION_COMPARED_FIELDS
    )


def _event_field_differences(
    a_event: ExecutionEventRecord,
    b_event: ExecutionEventRecord,
) -> tuple[ExecutionEventFieldDifference, ...]:
    differences: list[ExecutionEventFieldDifference] = []
    for spec in EXECUTION_COMPARED_FIELDS:
        a_value = getattr(a_event, spec.field)
        b_value = getattr(b_event, spec.field)
        if _value_key(a_value) != _value_key(b_value):
            differences.append(
                ExecutionEventFieldDifference(
                    field=spec.field,
                    label=spec.label,
                    a_value=a_value,
                    b_value=b_value,
                )
            )
    return tuple(differences)


def _missing_event_difference(
    session_ts: str,
    *,
    difference_kind: str,
    a_event: ExecutionEventRecord | None,
    b_event: ExecutionEventRecord | None,
) -> FirstExecutionDifference:
    return FirstExecutionDifference(
        session_ts=session_ts,
        difference_kind=difference_kind,
        a_event=a_event,
        b_event=b_event,
        field_differences=(),
    )


def _first_session_difference(
    session_dt: datetime,
    a_events: Sequence[ExecutionEventRecord],
    b_events: Sequence[ExecutionEventRecord],
) -> FirstExecutionDifference:
    session_ts = session_dt.isoformat()
    a_keys = [_execution_key(event) for event in a_events]
    b_keys = [_execution_key(event) for event in b_events]
    matcher = SequenceMatcher(None, a_keys, b_keys, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        if tag == "delete":
            return _missing_event_difference(
                session_ts,
                difference_kind=EXECUTION_DIFF_KIND_B_MISSING,
                a_event=a_events[i1],
                b_event=None,
            )
        if tag == "insert":
            return _missing_event_difference(
                session_ts,
                difference_kind=EXECUTION_DIFF_KIND_A_MISSING,
                a_event=None,
                b_event=b_events[j1],
            )
        a_region = a_events[i1:i2]
        b_region = b_events[j1:j2]
        paired = min(len(a_region), len(b_region))
        for offset in range(paired):
            a_event = a_region[offset]
            b_event = b_region[offset]
            field_differences = _event_field_differences(a_event, b_event)
            if field_differences:
                return FirstExecutionDifference(
                    session_ts=session_ts,
                    difference_kind=EXECUTION_DIFF_KIND_FIELD_CHANGE,
                    a_event=a_event,
                    b_event=b_event,
                    field_differences=field_differences,
                )
        if len(a_region) > paired:
            return _missing_event_difference(
                session_ts,
                difference_kind=EXECUTION_DIFF_KIND_B_MISSING,
                a_event=a_region[paired],
                b_event=None,
            )
        if len(b_region) > paired:
            return _missing_event_difference(
                session_ts,
                difference_kind=EXECUTION_DIFF_KIND_A_MISSING,
                a_event=None,
                b_event=b_region[paired],
            )
    # 键序列不同时上面的分支必会返回；此处仅防御性兜底。
    if a_events and b_events:
        return FirstExecutionDifference(
            session_ts=session_ts,
            difference_kind=EXECUTION_DIFF_KIND_FIELD_CHANGE,
            a_event=a_events[0],
            b_event=b_events[0],
            field_differences=_event_field_differences(a_events[0], b_events[0]),
        )
    if a_events:
        return _missing_event_difference(
            session_ts,
            difference_kind=EXECUTION_DIFF_KIND_B_MISSING,
            a_event=a_events[0],
            b_event=None,
        )
    return _missing_event_difference(
        session_ts,
        difference_kind=EXECUTION_DIFF_KIND_A_MISSING,
        a_event=None,
        b_event=b_events[0],
    )


def _compare_execution_events(
    base: ResultView,
    candidate: ResultView,
) -> ExecutionComparison:
    a_groups = _group_execution_events(_index_execution_events(base, "A"))
    b_groups = _group_execution_events(_index_execution_events(candidate, "B"))
    base_count = len(base.executions)
    candidate_count = len(candidate.executions)
    for session_dt in sorted(set(a_groups) | set(b_groups)):
        a_events = a_groups.get(session_dt, [])
        b_events = b_groups.get(session_dt, [])
        if [_execution_key(event) for event in a_events] == [
            _execution_key(event) for event in b_events
        ]:
            continue
        if not a_events:
            difference = _missing_event_difference(
                session_dt.isoformat(),
                difference_kind=EXECUTION_DIFF_KIND_A_MISSING,
                a_event=None,
                b_event=b_events[0],
            )
        elif not b_events:
            difference = _missing_event_difference(
                session_dt.isoformat(),
                difference_kind=EXECUTION_DIFF_KIND_B_MISSING,
                a_event=a_events[0],
                b_event=None,
            )
        else:
            difference = _first_session_difference(
                session_dt, a_events, b_events
            )
        return ExecutionComparison(
            status=EXECUTION_DIFF_STATUS_DIFFERENT,
            first_difference=difference,
            base_event_count=base_count,
            candidate_event_count=candidate_count,
        )
    return ExecutionComparison(
        status=EXECUTION_DIFF_STATUS_IDENTICAL,
        first_difference=None,
        base_event_count=base_count,
        candidate_event_count=candidate_count,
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

    metrics = _compare_metrics(base, candidate, status)
    executions = _compare_execution_events(base, candidate)

    return BacktestComparison(
        base=base,
        candidate=candidate,
        base_identity=_identity("A", base),
        candidate_identity=_identity("B", candidate),
        conditions=conditions,
        strategy=strategy_comparison,
        status=status,
        reasons=tuple(reasons),
        metrics=metrics,
        executions=executions,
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
