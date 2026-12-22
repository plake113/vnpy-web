"""内置策略的显式登记清单（issue #72、#73、#76）。

新增内置策略必须把描述符与其显式实例构建器加入 ``_BUILTIN_STRATEGY_FACTORIES``；
这里不做模块扫描、按名称反射或动态导入。每次调用
:func:`builtin_strategy_registry` 返回独立注册表，避免调用方修改共享实例影响
后续查询。
"""

from __future__ import annotations

from app.domain.dual_ma_strategy import (
    DUAL_MA_LONG_DESCRIPTOR,
    DualMALongStrategy,
)
from app.domain.smoke_strategy import (
    SMOKE_LONG_DESCRIPTOR,
    SMOKE_LONG_STRATEGY_ID,
    SMOKE_LONG_STRATEGY_VERSION,
    SmokeLongStrategy,
)
from app.domain.strategy import Policy
from app.domain.strategy_registry import (
    StrategyBuildContext,
    StrategyDescriptor,
    StrategyFactory,
    StrategyRegistry,
)

__all__ = [
    "BUILTIN_STRATEGY_DESCRIPTORS",
    "DEFAULT_STRATEGY_ID",
    "DEFAULT_STRATEGY_VERSION",
    "builtin_strategy_registry",
]

#: 完全省略策略选择与专属参数时的默认策略（smoke-long 版本 1，链路验证）。
DEFAULT_STRATEGY_ID = SMOKE_LONG_STRATEGY_ID
DEFAULT_STRATEGY_VERSION = SMOKE_LONG_STRATEGY_VERSION


def _build_smoke_long(context: StrategyBuildContext) -> Policy:
    return SmokeLongStrategy(context.instrument_key, context.price_tick)


def _build_dual_ma_long(context: StrategyBuildContext) -> Policy:
    fast_period = context.parameters.get("fast_period")
    slow_period = context.parameters.get("slow_period")
    if (
        isinstance(fast_period, bool)
        or not isinstance(fast_period, int)
        or isinstance(slow_period, bool)
        or not isinstance(slow_period, int)
    ):
        raise ValueError(
            "双均线策略需要整数参数 fast_period 与 slow_period："
            f"{dict(context.parameters)!r}"
        )
    return DualMALongStrategy(
        instrument_key=context.instrument_key,
        price_tick=context.price_tick,
        fast_period=fast_period,
        slow_period=slow_period,
    )


#: 内置策略描述符与其显式实例构建器（按标识、版本唯一）。
_BUILTIN_STRATEGY_FACTORIES: tuple[
    tuple[StrategyDescriptor, StrategyFactory], ...
] = (
    (DUAL_MA_LONG_DESCRIPTOR, _build_dual_ma_long),
    (SMOKE_LONG_DESCRIPTOR, _build_smoke_long),
)

#: 本地内置策略的显式登记列表。
BUILTIN_STRATEGY_DESCRIPTORS: tuple[StrategyDescriptor, ...] = tuple(
    descriptor for descriptor, _factory in _BUILTIN_STRATEGY_FACTORIES
)


def builtin_strategy_registry() -> StrategyRegistry:
    """构造只含显式登记内置策略（含实例构建器）的新注册表。"""
    registry = StrategyRegistry()
    for descriptor, factory in _BUILTIN_STRATEGY_FACTORIES:
        registry.register(descriptor, factory=factory)
    return registry
