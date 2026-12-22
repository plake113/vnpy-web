"""策略研究实验的规范化预览、区间校验与不可变记录构建（issue #90）。

执行前预览只处理显式配置与参考交易日历，不执行策略，也不读取候选品种或样本外价格：

- 策略版本必须显式选择；每个声明参数都需给出有限候选值，按声明类型解析并规范化后
  按参数名与数值升序去重，稳定展开笛卡尔积；重复候选保留出现次数；
- 每个组合分别校验参数范围、关联约束与固定 ``lookback_bars`` 对应的最小滚动观察
  窗口，无效组合保留字段原因；没有有效组合时立即停止，不生成记录；
- 样本内与样本外区间按 Asia/Shanghai 本地交易日解释，端点必须是参考日历
  （``000300.XSHG`` 日线）的会话，样本内末日必须严格早于样本外首日；拒绝重叠、
  同日交界、逆序与非法边界，不自动移动或截断；
- 固定运行条件沿用与 ``run`` 相同的交易规格组装与币种解析，只读取
  ``instruments`` 元数据；目标指标限定为可比较的数值指标，排序方向仅接受
  ``asc`` / ``desc``。

本模块只构建记录内容，不写文件系统；原子发布见
:mod:`app.services.backtest.experiment_store`。
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from itertools import product
from types import MappingProxyType
from typing import Any
from zoneinfo import ZoneInfo

from app.domain.strategy import MONTHLY_RISK_LIMIT_RATIO, PER_TRADE_RISK_RATIO
from app.domain.strategy_registry import (
    StrategyDescriptor,
    StrategyParameterSpec,
    StrategyParameterType,
    validate_strategy_parameters,
)
from app.domain.symbols import parse_instrument_key
from app.services.backtest.daily import (
    REFERENCE_CALENDAR_INSTRUMENT_KEY,
    load_reference_calendar,
)
from app.services.backtest.daily_range import (
    RUN_TIMEZONE_NAME,
    local_date_query_bounds,
    resolve_date_range,
)
from app.services.backtest.encoding import canonical_decimal, format_utc_datetime
from app.services.backtest.metrics import METRIC_UNITS
from app.services.backtest.package import resolve_currency
from app.services.backtest.run import ALWAYS_TRADABLE_NAME, ALWAYS_TRADABLE_VERSION
from app.services.backtest.spec import (
    InstrumentMetadata,
    InstrumentSpecPreset,
    ResolvedInstrumentSpec,
    assemble_instrument_spec,
)
from app.services.market_store import MARKET_SCHEMA_VERSION, MarketStore

__all__ = [
    "EXPERIMENT_SCHEMA",
    "EXPERIMENT_SCHEMA_VERSION",
    "RANKING_METRICS",
    "SORT_DIRECTION_ASC",
    "SORT_DIRECTION_DESC",
    "SORT_DIRECTIONS",
    "ExperimentCombination",
    "ExperimentCombinationIssue",
    "ExperimentConditions",
    "ExperimentDuplicateCandidate",
    "ExperimentInterval",
    "ExperimentParameterPreview",
    "ExperimentRecord",
    "build_experiment_record",
    "build_parameter_preview",
    "resolve_experiment_intervals",
    "serialize_parameter_value",
    "validate_experiment_interval_dates",
    "validate_experiment_intervals",
    "validate_experiment_ranking",
]

#: 实验记录顶层 schema 标识与版本；字段契约变化时递增版本，未知版本拒绝。
EXPERIMENT_SCHEMA = "backtest.experiment"
EXPERIMENT_SCHEMA_VERSION = 1

SORT_DIRECTION_ASC = "asc"
SORT_DIRECTION_DESC = "desc"
SORT_DIRECTIONS: tuple[str, ...] = (SORT_DIRECTION_ASC, SORT_DIRECTION_DESC)

#: 可排序的数值指标单位；非数值的 ``session`` 单位不能作为排序目标。
_RANKABLE_METRIC_UNITS: frozenset[str] = frozenset(
    {
        "amount",
        "count",
        "ratio",
        "return",
        "sessions",
        "calendar_days",
        "sessions_count",
        "sigma",
    }
)

#: 可作为预览目标指标的稳定排序指标标识列表。
RANKING_METRICS: tuple[str, ...] = tuple(
    sorted(
        name
        for name, unit in METRIC_UNITS.items()
        if unit in _RANKABLE_METRIC_UNITS
    )
)

_RUN_TIMEZONE = ZoneInfo(RUN_TIMEZONE_NAME)
_INTEGER_TEXT_PATTERN = re.compile(r"[+-]?\d+")
_EXPERIMENT_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")

#: 与结果包 manifest 一致的显式全可交易 overlay 说明。
_TRADABILITY_NOTE = "显式全可交易 overlay：真实停牌、涨跌停、T+1 等规则未验证"


def _require_date(value: object, name: str) -> date:
    if isinstance(value, datetime) or not isinstance(value, date):
        raise ValueError(f"{name} 必须是 date 日期：{value!r}")
    return value


def _require_positive_int(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} 必须是整数：{value!r}")
    if value <= 0:
        raise ValueError(f"{name} 必须为正整数：{value!r}")
    return value


def _require_decimal(
    value: object,
    name: str,
    *,
    strictly_positive: bool = False,
    non_negative: bool = False,
) -> Decimal:
    if not isinstance(value, Decimal):
        raise ValueError(f"{name} 必须是 Decimal：{value!r}")
    if not value.is_finite():
        raise ValueError(f"{name} 必须是有限数值：{value!r}")
    if strictly_positive and value <= 0:
        raise ValueError(f"{name} 必须为正数：{value!r}")
    if non_negative and value < 0:
        raise ValueError(f"{name} 不能为负数：{value!r}")
    return value


def _require_aware_datetime(value: object, name: str) -> datetime:
    if (
        not isinstance(value, datetime)
        or value.tzinfo is None
        or value.utcoffset() is None
    ):
        raise ValueError(f"{name} 必须是带时区的 datetime：{value!r}")
    return value


def _require_parameter_value(value: object, name: str) -> int | Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, Decimal)):
        raise ValueError(f"{name} 必须是整数或有限 Decimal：{value!r}")
    if isinstance(value, Decimal) and not value.is_finite():
        raise ValueError(f"{name} 必须是有限 Decimal：{value!r}")
    return value


def _format_parameter_value(value: int | Decimal) -> str:
    if isinstance(value, Decimal):
        return canonical_decimal(value, name="parameter_value")
    return str(value)


def serialize_parameter_value(value: int | Decimal) -> int | str:
    """把参数值编码为 JSON：整数保持整数，Decimal 用规范十进制字符串。"""
    checked = _require_parameter_value(value, "parameter_value")
    if isinstance(checked, Decimal):
        return canonical_decimal(checked, name="parameter_value")
    return checked


def _serialize_parameters(
    parameters: Mapping[str, int | Decimal],
) -> dict[str, int | str]:
    serialized: dict[str, int | str] = {}
    for name in sorted(parameters):
        serialized[name] = serialize_parameter_value(parameters[name])
    return serialized


@dataclass(frozen=True, slots=True)
class ExperimentCombinationIssue:
    """一个参数组合的字段级无效原因。"""

    field: str
    reason: str

    def __post_init__(self) -> None:
        if not isinstance(self.field, str) or not self.field.strip():
            raise ValueError(f"字段名必须是非空字符串：{self.field!r}")
        if not isinstance(self.reason, str) or not self.reason.strip():
            raise ValueError(f"无效原因必须是非空字符串：{self.reason!r}")

    def to_payload(self) -> dict[str, str]:
        return {"field": self.field, "reason": self.reason}


@dataclass(frozen=True, slots=True)
class ExperimentDuplicateCandidate:
    """同一参数下经规范化后重复出现的候选值统计。"""

    parameter: str
    value: int | Decimal
    occurrences: int

    def __post_init__(self) -> None:
        if not isinstance(self.parameter, str) or not self.parameter.strip():
            raise ValueError(f"参数名必须是非空字符串：{self.parameter!r}")
        _require_parameter_value(self.value, f"duplicate.{self.parameter}")
        if (
            isinstance(self.occurrences, bool)
            or not isinstance(self.occurrences, int)
            or self.occurrences < 2
        ):
            raise ValueError(
                f"重复候选出现次数必须是至少为 2 的整数：{self.occurrences!r}"
            )

    def to_payload(self) -> dict[str, Any]:
        return {
            "parameter": self.parameter,
            "value": serialize_parameter_value(self.value),
            "occurrences": self.occurrences,
        }


@dataclass(frozen=True, slots=True)
class ExperimentCombination:
    """按规范化候选值稳定展开的一个参数组合（可能有效或无效）。"""

    ordinal: int
    parameters: Mapping[str, int | Decimal]
    issues: tuple[ExperimentCombinationIssue, ...] = ()

    def __post_init__(self) -> None:
        _require_positive_int(self.ordinal, "ordinal")
        if not isinstance(self.parameters, Mapping):
            raise ValueError(f"parameters 必须是映射：{self.parameters!r}")
        checked: dict[str, int | Decimal] = {}
        for name in sorted(self.parameters):
            if not isinstance(name, str) or not name.strip():
                raise ValueError(f"参数名必须是非空字符串：{name!r}")
            checked[name] = _require_parameter_value(
                self.parameters[name], f"parameters.{name}"
            )
        issues = tuple(self.issues)
        for issue in issues:
            if not isinstance(issue, ExperimentCombinationIssue):
                raise ValueError(
                    f"issues 必须全部是 ExperimentCombinationIssue：{issue!r}"
                )
        object.__setattr__(self, "parameters", MappingProxyType(checked))
        object.__setattr__(self, "issues", issues)

    @property
    def is_valid(self) -> bool:
        return not self.issues


@dataclass(frozen=True, slots=True)
class ExperimentParameterPreview:
    """参数候选规范化、重复统计与稳定展开后的组合校验结果。"""

    candidate_values: Mapping[str, tuple[int | Decimal, ...]]
    duplicate_candidates: tuple[ExperimentDuplicateCandidate, ...]
    combinations: tuple[ExperimentCombination, ...]
    total_combinations_before_dedup: int

    def __post_init__(self) -> None:
        if not isinstance(self.candidate_values, Mapping):
            raise ValueError(
                f"candidate_values 必须是映射：{self.candidate_values!r}"
            )
        normalized_candidates: dict[str, tuple[int | Decimal, ...]] = {}
        for name in sorted(self.candidate_values):
            if not isinstance(name, str) or not name.strip():
                raise ValueError(f"参数名必须是非空字符串：{name!r}")
            values = tuple(self.candidate_values[name])
            normalized_values: list[int | Decimal] = []
            for value in values:
                checked = _require_parameter_value(value, f"candidates.{name}")
                normalized_values.append(checked)
            normalized_candidates[name] = tuple(normalized_values)
        duplicates = tuple(self.duplicate_candidates)
        for duplicate in duplicates:
            if not isinstance(duplicate, ExperimentDuplicateCandidate):
                raise ValueError(
                    "duplicate_candidates 必须全部是 ExperimentDuplicateCandidate："
                    f"{duplicate!r}"
                )
        combinations = tuple(self.combinations)
        for combination in combinations:
            if not isinstance(combination, ExperimentCombination):
                raise ValueError(
                    f"combinations 必须全部是 ExperimentCombination：{combination!r}"
                )
        _require_positive_int(
            self.total_combinations_before_dedup,
            "total_combinations_before_dedup",
        )
        object.__setattr__(
            self, "candidate_values", MappingProxyType(normalized_candidates)
        )
        object.__setattr__(self, "duplicate_candidates", duplicates)
        object.__setattr__(self, "combinations", combinations)

    @property
    def total_combinations(self) -> int:
        return len(self.combinations)

    @property
    def valid_combinations(self) -> tuple[ExperimentCombination, ...]:
        return tuple(item for item in self.combinations if item.is_valid)

    @property
    def invalid_combinations(self) -> tuple[ExperimentCombination, ...]:
        return tuple(item for item in self.combinations if not item.is_valid)


def _parse_parameter_candidate(
    descriptor: StrategyDescriptor,
    spec: StrategyParameterSpec,
    text: object,
) -> int | Decimal:
    prefix = (
        f"策略 {descriptor.strategy_id} 版本 {descriptor.version} "
        f"参数 {spec.name} 候选值"
    )
    if not isinstance(text, str):
        raise ValueError(f"{prefix} 必须是字符串：{text!r}")
    stripped = text.strip()
    if not stripped:
        raise ValueError(f"{prefix} 不能为空")
    if spec.value_type is StrategyParameterType.INTEGER:
        if _INTEGER_TEXT_PATTERN.fullmatch(stripped) is None:
            raise ValueError(f"{prefix} 必须是整数：{text!r}")
        return int(stripped)
    try:
        value = Decimal(stripped)
    except InvalidOperation as exc:
        raise ValueError(f"{prefix} 不是合法十进制数：{text!r}") from exc
    if not value.is_finite():
        raise ValueError(f"{prefix} 必须是有限十进制数：{text!r}")
    canonical = canonical_decimal(value, name=f"{spec.name}.candidate")
    return Decimal(canonical)


def _normalized_candidate_key(value: int | Decimal) -> str:
    if isinstance(value, Decimal):
        return f"decimal:{canonical_decimal(value)}"
    return f"integer:{value}"


def _evaluate_combination(
    descriptor: StrategyDescriptor,
    parameters: Mapping[str, int | Decimal],
    lookback_bars: int,
) -> tuple[ExperimentCombinationIssue, ...]:
    """按范围、关联约束与最小观察窗口逐字段评估一个参数组合。"""
    issues: list[ExperimentCombinationIssue] = []
    declared = {spec.name: spec for spec in descriptor.parameters}
    for name in sorted(parameters):
        spec = declared[name]
        value = parameters[name]
        if spec.minimum is not None and value < spec.minimum:
            issues.append(
                ExperimentCombinationIssue(
                    field=name,
                    reason=(
                        f"值 {_format_parameter_value(value)} 小于下限 "
                        f"{_format_parameter_value(spec.minimum)}"
                    ),
                )
            )
        if spec.maximum is not None and value > spec.maximum:
            issues.append(
                ExperimentCombinationIssue(
                    field=name,
                    reason=(
                        f"值 {_format_parameter_value(value)} 大于上限 "
                        f"{_format_parameter_value(spec.maximum)}"
                    ),
                )
            )
    for constraint in descriptor.constraints:
        if constraint.check is None:
            issues.append(
                ExperimentCombinationIssue(
                    field=constraint.code,
                    reason=(
                        f"关联约束 {constraint.code} 未绑定校验函数，无法校验"
                    ),
                )
            )
            continue
        try:
            satisfied = bool(
                constraint.check(MappingProxyType(dict(parameters)))
            )
        except (KeyError, TypeError, ValueError) as exc:
            issues.append(
                ExperimentCombinationIssue(
                    field=constraint.code,
                    reason=f"关联约束 {constraint.code} 校验失败：{exc}",
                )
            )
            continue
        if not satisfied:
            rendered = "，".join(
                f"{name}={_format_parameter_value(parameters[name])}"
                for name in constraint.parameters
                if name in parameters
            )
            issues.append(
                ExperimentCombinationIssue(
                    field=constraint.code,
                    reason=(
                        f"违反关联约束 {constraint.code}"
                        f"（{'、'.join(constraint.parameters)}）："
                        f"{constraint.description}；当前值：{rendered or '无'}"
                    ),
                )
            )
    if issues:
        return tuple(issues)
    try:
        validated = validate_strategy_parameters(descriptor, parameters)
    except ValueError as exc:
        return (
            ExperimentCombinationIssue(
                field="parameters",
                reason=str(exc),
            ),
        )
    try:
        minimum_lookback = descriptor.minimum_lookback_bars_for(validated)
    except ValueError as exc:
        return (
            ExperimentCombinationIssue(
                field="lookback_bars",
                reason=str(exc),
            ),
        )
    if lookback_bars < minimum_lookback:
        return (
            ExperimentCombinationIssue(
                field="lookback_bars",
                reason=(
                    f"固定 lookback_bars={lookback_bars} 小于该参数组合要求的"
                    f"最小滚动观察窗口 {minimum_lookback} 根："
                    "属于配置错误，不是运行初期的正常预热"
                ),
            ),
        )
    return ()


def build_parameter_preview(
    descriptor: StrategyDescriptor,
    raw_candidates: Mapping[str, Sequence[str]],
    *,
    lookback_bars: int,
) -> ExperimentParameterPreview:
    """规范化候选值、统计重复并稳定校验全部参数组合。

    ``raw_candidates`` 须为每个已声明参数给出非空候选值列表（无参数策略为空映射）；
    未知参数、缺少参数、空列表或非法候选值都在展开前拒绝。

    :raises ValueError: 描述符、观察窗口或候选声明非法
    """
    if not isinstance(descriptor, StrategyDescriptor):
        raise ValueError(f"descriptor 必须是 StrategyDescriptor：{descriptor!r}")
    _require_positive_int(lookback_bars, "lookback_bars")
    if not isinstance(raw_candidates, Mapping):
        raise ValueError(f"raw_candidates 必须是映射：{raw_candidates!r}")
    normalized_raw: dict[str, Sequence[str]] = {}
    for name, values in raw_candidates.items():
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"策略参数名必须是非空字符串：{name!r}")
        if name != name.strip():
            raise ValueError(f"策略参数名不能包含首尾空白：{name!r}")
        if isinstance(values, (str, bytes, bytearray)) or not isinstance(
            values, Sequence
        ):
            raise ValueError(
                f"策略参数 {name} 的候选值必须是字符串序列：{values!r}"
            )
        normalized_raw[name] = values

    declared = {spec.name: spec for spec in descriptor.parameters}
    unknown = sorted(set(normalized_raw) - set(declared))
    if unknown:
        raise ValueError(
            f"策略 {descriptor.strategy_id} 版本 {descriptor.version} "
            f"未声明参数候选：{', '.join(unknown)}"
        )
    missing = sorted(set(declared) - set(normalized_raw))
    if missing:
        raise ValueError(
            f"策略 {descriptor.strategy_id} 版本 {descriptor.version} "
            f"缺少参数候选值：{', '.join(missing)}"
        )

    unique_values: dict[str, list[int | Decimal]] = {}
    duplicate_candidates: list[ExperimentDuplicateCandidate] = []
    total_before = 1
    for name in sorted(declared):
        spec = declared[name]
        raw_values = normalized_raw[name]
        if not raw_values:
            raise ValueError(
                f"策略 {descriptor.strategy_id} 版本 {descriptor.version} "
                f"参数 {name} 的候选值不能为空"
            )
        total_before *= len(raw_values)
        seen: dict[str, int | Decimal] = {}
        occurrences: dict[str, int] = {}
        for text in raw_values:
            value = _parse_parameter_candidate(descriptor, spec, text)
            key = _normalized_candidate_key(value)
            occurrences[key] = occurrences.get(key, 0) + 1
            if key not in seen:
                seen[key] = value
        for key in sorted(seen, key=lambda item: seen[item]):
            count = occurrences[key]
            if count > 1:
                duplicate_candidates.append(
                    ExperimentDuplicateCandidate(
                        parameter=name,
                        value=seen[key],
                        occurrences=count,
                    )
                )
        unique_values[name] = sorted(seen.values())

    duplicate_candidates.sort(key=lambda item: item.parameter)
    parameter_names = tuple(sorted(unique_values))
    value_lists = tuple(unique_values[name] for name in parameter_names)
    combinations: list[ExperimentCombination] = []
    for ordinal, combo_values in enumerate(product(*value_lists), start=1):
        parameters: dict[str, int | Decimal] = {
            name: value
            for name, value in zip(parameter_names, combo_values, strict=True)
        }
        issues = _evaluate_combination(descriptor, parameters, lookback_bars)
        combinations.append(
            ExperimentCombination(
                ordinal=ordinal,
                parameters=parameters,
                issues=issues,
            )
        )

    candidate_values = MappingProxyType(
        {
            name: tuple(unique_values[name])
            for name in parameter_names
        }
    )
    return ExperimentParameterPreview(
        candidate_values=candidate_values,
        duplicate_candidates=tuple(duplicate_candidates),
        combinations=tuple(combinations),
        total_combinations_before_dedup=total_before,
    )


def validate_experiment_ranking(
    target_metric: str,
    sort_direction: str,
) -> tuple[str, str]:
    """校验目标指标与排序方向，返回原样值；不接受隐式默认或非法值。"""
    if not isinstance(target_metric, str):
        raise ValueError(f"目标指标必须是字符串：{target_metric!r}")
    if target_metric not in RANKING_METRICS:
        raise ValueError(
            f"未知或不可排序的目标指标：{target_metric!r}；"
            f"可选指标：{', '.join(RANKING_METRICS)}"
        )
    if not isinstance(sort_direction, str) or sort_direction not in SORT_DIRECTIONS:
        raise ValueError(
            f"非法排序方向：{sort_direction!r}；仅支持 "
            f"{SORT_DIRECTION_ASC} / {SORT_DIRECTION_DESC}"
        )
    return target_metric, sort_direction


@dataclass(frozen=True, slots=True)
class ExperimentInterval:
    """一个已按参考交易日历解析的样本区间。"""

    start_date: date
    end_date: date
    first_session: datetime
    last_session: datetime
    session_count: int

    def __post_init__(self) -> None:
        start = _require_date(self.start_date, "start_date")
        end = _require_date(self.end_date, "end_date")
        if start > end:
            raise ValueError(
                f"区间起止逆序：{start.isoformat()} 晚于 {end.isoformat()}"
            )
        first = _require_aware_datetime(self.first_session, "first_session")
        last = _require_aware_datetime(self.last_session, "last_session")
        if first > last:
            raise ValueError(
                f"首会话 {first.isoformat()} 不能晚于末会话 {last.isoformat()}"
            )
        count = _require_positive_int(self.session_count, "session_count")
        if (
            first.astimezone(_RUN_TIMEZONE).date() != start
            or last.astimezone(_RUN_TIMEZONE).date() != end
        ):
            raise ValueError(
                "实际首末会话的 Asia/Shanghai 本地日期与请求区间端点不一致："
                f"{first.isoformat()}..{last.isoformat()} 对 "
                f"{start.isoformat()}..{end.isoformat()}"
            )
        if count < 1:
            raise ValueError(f"会话数必须为正整数：{count!r}")

    def to_payload(self) -> dict[str, Any]:
        return {
            "start_date": self.start_date.isoformat(),
            "end_date": self.end_date.isoformat(),
            "timezone": RUN_TIMEZONE_NAME,
            "first_session": format_utc_datetime(
                self.first_session, name="first_session"
            ),
            "last_session": format_utc_datetime(
                self.last_session, name="last_session"
            ),
            "session_count": self.session_count,
        }


def validate_experiment_interval_dates(
    in_sample_start: date,
    in_sample_end: date,
    out_of_sample_start: date,
    out_of_sample_end: date,
) -> tuple[date, date, date, date]:
    """校验两个区间的日期结构与严格先后关系；不访问行情库或日历。

    样本内末日必须严格早于样本外首日：拒绝同日交界、重叠与逆序，不自动移动或截断。
    """
    in_start = _require_date(in_sample_start, "in_sample_start")
    in_end = _require_date(in_sample_end, "in_sample_end")
    out_start = _require_date(out_of_sample_start, "out_of_sample_start")
    out_end = _require_date(out_of_sample_end, "out_of_sample_end")
    if in_start > in_end:
        raise ValueError(
            f"样本内区间起止逆序：{in_start.isoformat()} 不能晚于 "
            f"{in_end.isoformat()}"
        )
    if out_start > out_end:
        raise ValueError(
            f"样本外区间起止逆序：{out_start.isoformat()} 不能晚于 "
            f"{out_end.isoformat()}"
        )
    if in_end == out_start:
        raise ValueError(
            f"样本内末日 {in_end.isoformat()} 必须严格早于样本外首日 "
            f"{out_start.isoformat()}：拒绝同日交界（区间重叠）"
        )
    if in_end > out_start:
        raise ValueError(
            f"样本内末日 {in_end.isoformat()} 不能晚于样本外首日 "
            f"{out_start.isoformat()}：拒绝重叠或逆序区间"
        )
    return in_start, in_end, out_start, out_end


def validate_experiment_intervals(
    store: MarketStore,
    in_sample_start: date,
    in_sample_end: date,
    out_of_sample_start: date,
    out_of_sample_end: date,
) -> tuple[ExperimentInterval, ExperimentInterval]:
    """只按参考日历校验两个区间端点与先后关系，不读取候选行情。

    :raises ValueError: 日期结构非法、参考日历读取失败、端点非交易日或区间顺序非法
    """
    in_start, in_end, out_start, out_end = validate_experiment_interval_dates(
        in_sample_start,
        in_sample_end,
        out_of_sample_start,
        out_of_sample_end,
    )
    if not isinstance(store, MarketStore):
        raise ValueError(f"store 必须是 MarketStore：{store!r}")
    query_start, query_end = local_date_query_bounds(in_start, out_end)
    try:
        calendar = load_reference_calendar(store, query_start, query_end)
    except ValueError as exc:
        raise ValueError(
            f"参考日历 {REFERENCE_CALENDAR_INSTRUMENT_KEY} 日期范围 "
            f"{in_start.isoformat()}..{out_end.isoformat()} 读取失败：{exc}"
        ) from exc
    try:
        in_range = resolve_date_range(calendar, in_start, in_end)
    except ValueError as exc:
        raise ValueError(f"样本内区间校验失败：{exc}") from exc
    try:
        out_range = resolve_date_range(calendar, out_start, out_end)
    except ValueError as exc:
        raise ValueError(f"样本外区间校验失败：{exc}") from exc
    if in_range.sessions[-1] >= out_range.sessions[0]:
        raise ValueError(
            "样本内末会话必须严格早于样本外首会话："
            f"{in_range.sessions[-1].isoformat()} >= "
            f"{out_range.sessions[0].isoformat()}"
        )
    in_interval = ExperimentInterval(
        start_date=in_start,
        end_date=in_end,
        first_session=in_range.sessions[0],
        last_session=in_range.sessions[-1],
        session_count=len(in_range.sessions),
    )
    out_interval = ExperimentInterval(
        start_date=out_start,
        end_date=out_end,
        first_session=out_range.sessions[0],
        last_session=out_range.sessions[-1],
        session_count=len(out_range.sessions),
    )
    return in_interval, out_interval


def resolve_experiment_intervals(
    store: MarketStore,
    in_sample_start: date,
    in_sample_end: date,
    out_of_sample_start: date,
    out_of_sample_end: date,
) -> tuple[ExperimentInterval, ExperimentInterval]:
    """校验两个区间并返回含首末会话与会话数的已解析对象。"""
    return validate_experiment_intervals(
        store,
        in_sample_start,
        in_sample_end,
        out_of_sample_start,
        out_of_sample_end,
    )


@dataclass(frozen=True, slots=True)
class ExperimentConditions:
    """固定运行条件：与 ``run`` 一致的输入与交易规格组装，不读取候选行情。"""

    instrument_key: str
    initial_capital: Decimal
    lookback_bars: int
    risk_free_rate_annual: Decimal
    spec_preset: InstrumentSpecPreset
    metadata: InstrumentMetadata | None = None
    resolved_spec: ResolvedInstrumentSpec = field(init=False)
    currency: str | None = field(init=False)
    currency_unavailable_reason: str | None = field(init=False)

    def __post_init__(self) -> None:
        if not isinstance(self.instrument_key, str):
            raise ValueError(
                f"instrument_key 必须是字符串：{self.instrument_key!r}"
            )
        parse_instrument_key(self.instrument_key)
        initial_capital = _require_decimal(
            self.initial_capital, "initial_capital", strictly_positive=True
        )
        lookback_bars = _require_positive_int(
            self.lookback_bars, "lookback_bars"
        )
        risk_free_rate_annual = _require_decimal(
            self.risk_free_rate_annual,
            "risk_free_rate_annual",
            non_negative=True,
        )
        if not isinstance(self.spec_preset, InstrumentSpecPreset):
            raise ValueError(
                f"spec_preset 必须是 InstrumentSpecPreset：{self.spec_preset!r}"
            )
        if self.metadata is not None and not isinstance(
            self.metadata, InstrumentMetadata
        ):
            raise ValueError(
                f"metadata 必须是 InstrumentMetadata 或 None：{self.metadata!r}"
            )
        resolved = assemble_instrument_spec(
            self.instrument_key,
            self.spec_preset,
            metadata=self.metadata,
        )
        currency, reason = resolve_currency(self.instrument_key, self.metadata)
        object.__setattr__(self, "initial_capital", initial_capital)
        object.__setattr__(self, "lookback_bars", lookback_bars)
        object.__setattr__(
            self, "risk_free_rate_annual", risk_free_rate_annual
        )
        object.__setattr__(self, "resolved_spec", resolved)
        object.__setattr__(self, "currency", currency)
        object.__setattr__(self, "currency_unavailable_reason", reason)

    def to_payload(self) -> dict[str, Any]:
        spec = self.resolved_spec.spec
        return {
            "instrument_key": self.instrument_key,
            "initial_capital": canonical_decimal(
                self.initial_capital, name="initial_capital"
            ),
            "lookback_bars": self.lookback_bars,
            "risk_free_rate_annual": canonical_decimal(
                self.risk_free_rate_annual, name="risk_free_rate_annual"
            ),
            "instrument_spec": {
                "instrument_key": spec.instrument_key,
                "price_tick": canonical_decimal(
                    spec.price_tick, name="instrument_spec.price_tick"
                ),
                "min_trade_unit": spec.min_trade_unit,
                "slippage": canonical_decimal(
                    spec.slippage, name="instrument_spec.slippage"
                ),
                "fee_per_unit": canonical_decimal(
                    spec.fee_per_unit, name="instrument_spec.fee_per_unit"
                ),
                "sources": self.resolved_spec.sources.as_dict(),
            },
            "tradability": {
                "name": ALWAYS_TRADABLE_NAME,
                "version": ALWAYS_TRADABLE_VERSION,
                "note": _TRADABILITY_NOTE,
            },
            "risk_constants": {
                "per_trade_risk_ratio": canonical_decimal(
                    PER_TRADE_RISK_RATIO, name="per_trade_risk_ratio"
                ),
                "monthly_risk_limit_ratio": canonical_decimal(
                    MONTHLY_RISK_LIMIT_RATIO,
                    name="monthly_risk_limit_ratio",
                ),
            },
            "market_data": {"schema_version": MARKET_SCHEMA_VERSION},
            "currency": self.currency,
            "currency_unavailable_reason": self.currency_unavailable_reason,
            "price_adjustment": {"mode": "none", "description": "无复权"},
        }


@dataclass(frozen=True, slots=True)
class ExperimentRecord:
    """一个不可变实验记录的完整内容（当前仅执行前预览）。"""

    experiment_id: str
    created_at: datetime
    strategy_id: str
    strategy_version: str
    preview: ExperimentParameterPreview
    conditions: ExperimentConditions
    in_sample: ExperimentInterval
    out_of_sample: ExperimentInterval
    target_metric: str
    sort_direction: str
    schema_version: int = EXPERIMENT_SCHEMA_VERSION

    def __post_init__(self) -> None:
        if (
            not isinstance(self.experiment_id, str)
            or _EXPERIMENT_ID_PATTERN.fullmatch(self.experiment_id) is None
        ):
            raise ValueError(
                f"experiment_id 必须是 32 位小写十六进制 UUID："
                f"{self.experiment_id!r}"
            )
        _require_aware_datetime(self.created_at, "created_at")
        if not isinstance(self.strategy_id, str) or not self.strategy_id.strip():
            raise ValueError(
                f"strategy_id 必须是非空字符串：{self.strategy_id!r}"
            )
        if (
            not isinstance(self.strategy_version, str)
            or not self.strategy_version.strip()
        ):
            raise ValueError(
                "strategy_version 必须是非空字符串："
                f"{self.strategy_version!r}"
            )
        if not isinstance(self.preview, ExperimentParameterPreview):
            raise ValueError(
                f"preview 必须是 ExperimentParameterPreview：{self.preview!r}"
            )
        if not self.preview.valid_combinations:
            raise ValueError(
                "没有有效参数组合，不能生成实验记录"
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
        validate_experiment_ranking(self.target_metric, self.sort_direction)
        if (
            isinstance(self.schema_version, bool)
            or not isinstance(self.schema_version, int)
            or self.schema_version != EXPERIMENT_SCHEMA_VERSION
        ):
            raise ValueError(
                "schema_version 必须是当前预览记录版本 "
                f"{EXPERIMENT_SCHEMA_VERSION}：{self.schema_version!r}"
            )

    def to_payload(self) -> dict[str, Any]:
        candidate_values: dict[str, list[int | str]] = {
            name: [
                serialize_parameter_value(value)
                for value in self.preview.candidate_values[name]
            ]
            for name in sorted(self.preview.candidate_values)
        }
        valid_combinations = [
            {
                "ordinal": item.ordinal,
                "parameters": _serialize_parameters(item.parameters),
            }
            for item in self.preview.valid_combinations
        ]
        invalid_combinations = [
            {
                "ordinal": item.ordinal,
                "parameters": _serialize_parameters(item.parameters),
                "issues": [issue.to_payload() for issue in item.issues],
            }
            for item in self.preview.invalid_combinations
        ]
        return {
            "schema": EXPERIMENT_SCHEMA,
            "schema_version": self.schema_version,
            "experiment_id": self.experiment_id,
            "created_at": format_utc_datetime(
                self.created_at, name="created_at"
            ),
            "strategy": {
                "id": self.strategy_id,
                "version": self.strategy_version,
            },
            "parameter_candidates": candidate_values,
            "duplicate_candidates": [
                item.to_payload()
                for item in self.preview.duplicate_candidates
            ],
            "preview": {
                "total_combinations_before_dedup": (
                    self.preview.total_combinations_before_dedup
                ),
                "total_combinations": self.preview.total_combinations,
                "valid_count": len(valid_combinations),
                "invalid_count": len(invalid_combinations),
                "valid_combinations": valid_combinations,
                "invalid_combinations": invalid_combinations,
            },
            "conditions": self.conditions.to_payload(),
            "intervals": {
                "in_sample": self.in_sample.to_payload(),
                "out_of_sample": self.out_of_sample.to_payload(),
            },
            "ranking": {
                "target_metric": self.target_metric,
                "sort_direction": self.sort_direction,
            },
        }


def build_experiment_record(
    *,
    strategy_id: str,
    strategy_version: str,
    preview: ExperimentParameterPreview,
    conditions: ExperimentConditions,
    in_sample: ExperimentInterval,
    out_of_sample: ExperimentInterval,
    target_metric: str,
    sort_direction: str,
    experiment_id: str | None = None,
    created_at: datetime | None = None,
) -> ExperimentRecord:
    """组装一个待发布的实验预览记录；没有有效组合时拒绝。"""
    resolved_id = uuid.uuid4().hex if experiment_id is None else experiment_id
    resolved_at = datetime.now(UTC) if created_at is None else created_at
    return ExperimentRecord(
        experiment_id=resolved_id,
        created_at=resolved_at,
        strategy_id=strategy_id,
        strategy_version=strategy_version,
        preview=preview,
        conditions=conditions,
        in_sample=in_sample,
        out_of_sample=out_of_sample,
        target_metric=target_metric,
        sort_direction=sort_direction,
    )
