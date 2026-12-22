"""本地策略显式登记表、策略元数据声明与统一解析（issue #72、#73）。

只允许显式登记的本地策略：这里保存策略描述符（标识、版本、用途、适用周期、
参数声明、关联约束与最小滚动观察窗口）及可选的显式实例构建器，不扫描模块、
不动态导入路径，也不接受调用方提交的代码。登记表按 ``(strategy_id, version)``
唯一，重复登记同一标识和版本时明确失败；列表按标识、版本字符串升序稳定返回。
``select`` / ``resolve`` 从同一登记项统一产生策略实例、标识与版本，未知标识或
版本明确失败且不回退。本模块属于纯领域层，不依赖数据库、行情库或框架。
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from types import MappingProxyType

from app.domain.enums import Interval
from app.domain.strategy import Policy
from app.domain.symbols import parse_instrument_key

__all__ = [
    "ResolvedStrategy",
    "StrategyBuildContext",
    "StrategyConstraint",
    "StrategyDescriptor",
    "StrategyFactory",
    "StrategyParameterSpec",
    "StrategyParameterType",
    "StrategyRegistry",
    "StrategySelection",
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


@dataclass(frozen=True, slots=True)
class StrategyBuildContext:
    """策略实例解析时的运行期上下文；只含策略允许接收的标的规格。"""

    instrument_key: str
    price_tick: Decimal
    parameters: Mapping[str, int | Decimal] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.instrument_key, str):
            raise ValueError(f"instrument_key 必须是字符串：{self.instrument_key!r}")
        parse_instrument_key(self.instrument_key)
        if not isinstance(self.price_tick, Decimal):
            raise ValueError(f"price_tick 必须是 Decimal：{self.price_tick!r}")
        if not self.price_tick.is_finite() or self.price_tick <= 0:
            raise ValueError(
                f"price_tick 必须为正的有限数值：{self.price_tick!r}"
            )
        parameters = dict(self.parameters)
        for name, value in parameters.items():
            if not isinstance(name, str) or not name.strip():
                raise ValueError(f"参数名必须是非空字符串：{name!r}")
            if isinstance(value, bool) or not isinstance(value, (int, Decimal)):
                raise ValueError(
                    f"参数 {name} 必须是整数或 Decimal：{value!r}"
                )
            if isinstance(value, Decimal) and not value.is_finite():
                raise ValueError(f"参数 {name} 必须是有限数值：{value!r}")
        object.__setattr__(self, "parameters", MappingProxyType(parameters))


#: 由运行期上下文显式构造策略实例的可调用构建器（不允许模块扫描或动态导入）。
StrategyFactory = Callable[[StrategyBuildContext], Policy]


@dataclass(frozen=True, slots=True)
class ResolvedStrategy:
    """一次策略解析结果：策略实例、标识与版本来自同一登记项。"""

    descriptor: StrategyDescriptor
    policy: Policy
    parameters: Mapping[str, int | Decimal] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.descriptor, StrategyDescriptor):
            raise ValueError(
                f"descriptor 必须是 StrategyDescriptor：{self.descriptor!r}"
            )
        if not callable(self.policy):
            raise ValueError(f"policy 必须可调用：{self.policy!r}")
        policy_id = getattr(self.policy, "strategy_id", None)
        if policy_id is not None and policy_id != self.descriptor.strategy_id:
            raise ValueError(
                f"策略实例标识 {policy_id!r} 与登记标识 "
                f"{self.descriptor.strategy_id!r} 不一致"
            )
        policy_version = getattr(self.policy, "strategy_version", None)
        if policy_version is not None and policy_version != self.descriptor.version:
            raise ValueError(
                f"策略实例版本 {policy_version!r} 与登记版本 "
                f"{self.descriptor.version!r} 不一致"
            )
        parameters = dict(self.parameters)
        object.__setattr__(self, "parameters", MappingProxyType(parameters))

    @property
    def strategy_id(self) -> str:
        """登记的策略标识。"""
        return self.descriptor.strategy_id

    @property
    def version(self) -> str:
        """登记的版本字符串。"""
        return self.descriptor.version

    @property
    def purpose(self) -> str:
        """策略用途说明。"""
        return self.descriptor.purpose


@dataclass(frozen=True, slots=True)
class StrategySelection:
    """已按标识与版本定位的登记项，可在获得运行期规格后构建策略实例。"""

    descriptor: StrategyDescriptor
    factory: StrategyFactory

    def __post_init__(self) -> None:
        if not isinstance(self.descriptor, StrategyDescriptor):
            raise ValueError(
                f"descriptor 必须是 StrategyDescriptor：{self.descriptor!r}"
            )
        if not callable(self.factory):
            raise ValueError(f"factory 必须可调用：{self.factory!r}")

    @property
    def strategy_id(self) -> str:
        """登记的策略标识。"""
        return self.descriptor.strategy_id

    @property
    def version(self) -> str:
        """登记的版本字符串。"""
        return self.descriptor.version

    def build(
        self,
        *,
        instrument_key: str,
        price_tick: Decimal,
        parameters: Mapping[str, int | Decimal] | None = None,
    ) -> ResolvedStrategy:
        """用已定位的登记项构建策略实例，并沿用其标识与版本。"""
        values = dict(parameters or {})
        declared = {spec.name: spec for spec in self.descriptor.parameters}
        unknown = sorted(set(values) - set(declared))
        if unknown:
            raise ValueError(
                f"策略 {self.strategy_id} 版本 {self.version} 未声明参数："
                f"{', '.join(unknown)}"
            )
        missing = sorted(
            name
            for name, spec in declared.items()
            if spec.required and name not in values
        )
        if missing:
            raise ValueError(
                f"策略 {self.strategy_id} 版本 {self.version} 缺少必填参数："
                f"{', '.join(missing)}"
            )
        context = StrategyBuildContext(
            instrument_key=instrument_key,
            price_tick=price_tick,
            parameters=values,
        )
        policy = self.factory(context)
        return ResolvedStrategy(
            descriptor=self.descriptor,
            policy=policy,
            parameters=values,
        )


class StrategyRegistry:
    """本地策略显式注册表；不自动发现模块或执行外部提交的代码。"""

    def __init__(self) -> None:
        self._entries: dict[tuple[str, str], StrategyDescriptor] = {}
        self._factories: dict[tuple[str, str], StrategyFactory] = {}

    def register(
        self,
        descriptor: StrategyDescriptor,
        *,
        factory: StrategyFactory | None = None,
    ) -> None:
        """显式登记一个策略版本；可同时绑定显式实例构建器。

        同一标识与版本重复登记时明确失败，后登记的构建器不会覆盖已有登记。
        """
        if not isinstance(descriptor, StrategyDescriptor):
            raise ValueError(
                f"descriptor 必须是 StrategyDescriptor：{descriptor!r}"
            )
        if descriptor.key in self._entries:
            raise ValueError(
                f"重复登记策略：{descriptor.strategy_id} "
                f"版本 {descriptor.version}"
            )
        if factory is not None and not callable(factory):
            raise ValueError(
                f"策略 {descriptor.strategy_id} 版本 {descriptor.version} 的"
                f"实例构建器必须可调用：{factory!r}"
            )
        self._entries[descriptor.key] = descriptor
        if factory is not None:
            self._factories[descriptor.key] = factory

    def get(self, strategy_id: str, version: str) -> StrategyDescriptor | None:
        """按标识与版本取已登记描述符；未登记返回 ``None``。"""
        return self._entries.get((strategy_id, version))

    def select(self, strategy_id: str, version: str) -> StrategySelection:
        """按标识与版本定位登记项；未知标识/版本或未绑定构建器时明确失败。"""
        if not isinstance(strategy_id, str) or not strategy_id.strip():
            raise ValueError(f"strategy_id 必须是非空字符串：{strategy_id!r}")
        if not isinstance(version, str) or not version.strip():
            raise ValueError(f"strategy_version 必须是非空字符串：{version!r}")
        known_versions = sorted(
            descriptor.version
            for descriptor in self._entries.values()
            if descriptor.strategy_id == strategy_id
        )
        if not known_versions:
            raise ValueError(f"未知策略：{strategy_id!r}（未在本地显式登记）")
        descriptor = self.get(strategy_id, version)
        if descriptor is None:
            raise ValueError(
                f"未知策略版本：{strategy_id} 版本 {version!r}"
                f"（已登记版本：{', '.join(known_versions)}）；不回退到其他版本"
            )
        factory = self._factories.get(descriptor.key)
        if factory is None:
            raise ValueError(
                f"策略 {strategy_id} 版本 {version} 未绑定实例构建器，无法运行"
            )
        return StrategySelection(descriptor=descriptor, factory=factory)

    def resolve(
        self,
        strategy_id: str,
        version: str,
        *,
        instrument_key: str,
        price_tick: Decimal,
        parameters: Mapping[str, int | Decimal] | None = None,
    ) -> ResolvedStrategy:
        """一次解析并构建策略实例，标识、版本与实例来自同一登记项。"""
        return self.select(strategy_id, version).build(
            instrument_key=instrument_key,
            price_tick=price_tick,
            parameters=parameters,
        )

    def descriptors(self) -> tuple[StrategyDescriptor, ...]:
        """按标识、版本字符串升序返回全部已登记描述符。"""
        return tuple(
            self._entries[key] for key in sorted(self._entries)
        )

    def __len__(self) -> int:
        return len(self._entries)
