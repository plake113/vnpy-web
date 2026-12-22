"""本地策略显式登记表与策略元数据声明（issue #72）。

只允许显式登记的本地策略：这里只保存策略描述符（标识、版本、用途、适用周期、
参数声明、关联约束与最小滚动观察窗口），不扫描模块、不动态导入路径，也不接受
调用方提交的代码。登记表按 ``(strategy_id, version)`` 唯一，重复登记同一标识和
版本时明确失败；列表按标识、版本字符串升序稳定返回。本模块属于纯领域层，不依赖
数据库、行情库或框架。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from app.domain.enums import Interval

__all__ = [
    "StrategyConstraint",
    "StrategyDescriptor",
    "StrategyParameterSpec",
    "StrategyParameterType",
    "StrategyRegistry",
]

_STRATEGY_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_-]*$")
_PARAMETER_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]*$")
_CONSTRAINT_CODE_PATTERN = re.compile(r"^[a-z][a-z0-9_]*$")


class StrategyParameterType(StrEnum):
    """策略专属参数的取值类型。"""

    INTEGER = "integer"
    DECIMAL = "decimal"


def _require_text(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} 必须是非空字符串：{value!r}")
    if value != value.strip():
        raise ValueError(f"{name} 不能包含首尾空白：{value!r}")
    return value


def _require_identifier(value: object, name: str, pattern: re.Pattern[str]) -> str:
    _require_text(value, name)
    assert isinstance(value, str)
    if not pattern.fullmatch(value):
        raise ValueError(f"{name} 格式非法：{value!r}")
    return value


@dataclass(frozen=True, slots=True)
class StrategyParameterSpec:
    """策略专属参数的声明（不含隐式默认值）。

    :param name: snake_case 参数名
    :param value_type: 取值类型（整数或十进制数）
    :param required: 是否必填（只声明要求，不在此层做参数校验）
    :param description: 参数用途与含义说明
    :param minimum: 闭区间下限；``None`` 表示不设下限
    :param maximum: 闭区间上限；``None`` 表示不设上限
    """

    name: str
    value_type: StrategyParameterType
    required: bool
    description: str
    minimum: int | Decimal | None = None
    maximum: int | Decimal | None = None

    def __post_init__(self) -> None:
        _require_identifier(self.name, "参数名", _PARAMETER_NAME_PATTERN)
        if not isinstance(self.value_type, StrategyParameterType):
            raise ValueError(
                f"参数 {self.name} 的类型必须是 StrategyParameterType："
                f"{self.value_type!r}"
            )
        if not isinstance(self.required, bool):
            raise ValueError(
                f"参数 {self.name} 的 required 必须是布尔值：{self.required!r}"
            )
        _require_text(self.description, f"参数 {self.name} 的说明")
        self._validate_bound(self.minimum, "minimum")
        self._validate_bound(self.maximum, "maximum")
        if (
            self.minimum is not None
            and self.maximum is not None
            and self.minimum > self.maximum
        ):
            raise ValueError(
                f"参数 {self.name} 的取值范围下限 {self.minimum!r} "
                f"不能大于上限 {self.maximum!r}"
            )

    def _validate_bound(self, bound: object, label: str) -> None:
        if bound is None:
            return
        if self.value_type is StrategyParameterType.INTEGER:
            if isinstance(bound, bool) or not isinstance(bound, int):
                raise ValueError(
                    f"参数 {self.name} 的 {label} 必须是整数：{bound!r}"
                )
            return
        if not isinstance(bound, Decimal) or not bound.is_finite():
            raise ValueError(
                f"参数 {self.name} 的 {label} 必须是有限 Decimal：{bound!r}"
            )


@dataclass(frozen=True, slots=True)
class StrategyConstraint:
    """策略参数之间的关联约束声明。

    :param code: 稳定约束代码（snake_case）
    :param parameters: 约束涉及的全部参数名，必须已在策略描述符中声明
    :param description: 约束内容说明
    """

    code: str
    parameters: tuple[str, ...]
    description: str

    def __post_init__(self) -> None:
        _require_identifier(self.code, "约束代码", _CONSTRAINT_CODE_PATTERN)
        parameters = tuple(self.parameters)
        if not parameters:
            raise ValueError(f"约束 {self.code} 必须至少引用一个参数")
        for parameter in parameters:
            _require_identifier(parameter, f"约束 {self.code} 的参数名", _PARAMETER_NAME_PATTERN)
        if len(set(parameters)) != len(parameters):
            raise ValueError(f"约束 {self.code} 的参数列表存在重复：{parameters!r}")
        _require_text(self.description, f"约束 {self.code} 的说明")
        object.__setattr__(self, "parameters", parameters)


@dataclass(frozen=True, slots=True)
class StrategyDescriptor:
    """一个已登记策略版本的完整离线描述。

    :param strategy_id: 策略标识（小写字母、数字、``_`` 或 ``-``）
    :param version: 策略版本字符串
    :param purpose: 用途说明；链路验证策略须明确标注“链路验证”
    :param interval: 适用 K 线周期
    :param minimum_lookback_bars: 策略要求的最小滚动观察窗口（正整数）
    :param parameters: 专属参数声明；无专属参数时为空元组
    :param constraints: 跨参数关联约束声明；无约束时为空元组
    """

    strategy_id: str
    version: str
    purpose: str
    interval: Interval
    minimum_lookback_bars: int
    parameters: tuple[StrategyParameterSpec, ...] = ()
    constraints: tuple[StrategyConstraint, ...] = ()

    def __post_init__(self) -> None:
        _require_identifier(self.strategy_id, "策略标识", _STRATEGY_ID_PATTERN)
        _require_text(self.version, "策略版本")
        _require_text(self.purpose, "策略用途")
        if not isinstance(self.interval, Interval):
            raise ValueError(
                f"策略 {self.strategy_id} 的适用周期必须是 Interval："
                f"{self.interval!r}"
            )
        if (
            isinstance(self.minimum_lookback_bars, bool)
            or not isinstance(self.minimum_lookback_bars, int)
            or self.minimum_lookback_bars <= 0
        ):
            raise ValueError(
                f"策略 {self.strategy_id} 的最小滚动观察窗口必须是正整数："
                f"{self.minimum_lookback_bars!r}"
            )

        parameters = tuple(self.parameters)
        seen_parameters: set[str] = set()
        for parameter in parameters:
            if not isinstance(parameter, StrategyParameterSpec):
                raise ValueError(
                    f"策略 {self.strategy_id} 的参数声明必须是 "
                    f"StrategyParameterSpec：{parameter!r}"
                )
            if parameter.name in seen_parameters:
                raise ValueError(
                    f"策略 {self.strategy_id} 重复声明参数：{parameter.name}"
                )
            seen_parameters.add(parameter.name)

        constraints = tuple(self.constraints)
        seen_constraints: set[str] = set()
        for constraint in constraints:
            if not isinstance(constraint, StrategyConstraint):
                raise ValueError(
                    f"策略 {self.strategy_id} 的关联约束必须是 "
                    f"StrategyConstraint：{constraint!r}"
                )
            if constraint.code in seen_constraints:
                raise ValueError(
                    f"策略 {self.strategy_id} 重复声明约束：{constraint.code}"
                )
            seen_constraints.add(constraint.code)
            unknown = [
                name
                for name in constraint.parameters
                if name not in seen_parameters
            ]
            if unknown:
                raise ValueError(
                    f"策略 {self.strategy_id} 的约束 {constraint.code} "
                    f"引用了未声明参数：{', '.join(unknown)}"
                )

        object.__setattr__(self, "parameters", parameters)
        object.__setattr__(self, "constraints", constraints)

    @property
    def key(self) -> tuple[str, str]:
        """登记唯一键 ``(strategy_id, version)``。"""
        return (self.strategy_id, self.version)


class StrategyRegistry:
    """本地策略显式注册表；不自动发现模块或执行外部提交的代码。"""

    def __init__(self) -> None:
        self._entries: dict[tuple[str, str], StrategyDescriptor] = {}

    def register(self, descriptor: StrategyDescriptor) -> None:
        """显式登记一个策略版本；同一标识与版本重复登记时明确失败。"""
        if not isinstance(descriptor, StrategyDescriptor):
            raise ValueError(
                f"descriptor 必须是 StrategyDescriptor：{descriptor!r}"
            )
        if descriptor.key in self._entries:
            raise ValueError(
                f"重复登记策略：{descriptor.strategy_id} "
                f"版本 {descriptor.version}"
            )
        self._entries[descriptor.key] = descriptor

    def get(self, strategy_id: str, version: str) -> StrategyDescriptor | None:
        """按标识与版本取已登记描述符；未登记返回 ``None``。"""
        return self._entries.get((strategy_id, version))

    def descriptors(self) -> tuple[StrategyDescriptor, ...]:
        """按标识、版本字符串升序返回全部已登记描述符。"""
        return tuple(
            self._entries[key] for key in sorted(self._entries)
        )

    def __len__(self) -> int:
        return len(self._entries)
