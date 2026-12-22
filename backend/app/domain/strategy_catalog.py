"""内置策略的显式登记清单（issue #72）。

新增内置策略必须把描述符显式加入 :data:`BUILTIN_STRATEGY_DESCRIPTORS`；这里不做
模块扫描、按名称反射或动态导入。每次调用 :func:`builtin_strategy_registry` 返回
独立注册表，避免调用方修改共享实例影响后续查询。
"""

from __future__ import annotations

from app.domain.smoke_strategy import SMOKE_LONG_DESCRIPTOR
from app.domain.strategy_registry import StrategyDescriptor, StrategyRegistry

__all__ = [
    "BUILTIN_STRATEGY_DESCRIPTORS",
    "builtin_strategy_registry",
]

#: 本地内置策略的显式登记列表。
BUILTIN_STRATEGY_DESCRIPTORS: tuple[StrategyDescriptor, ...] = (
    SMOKE_LONG_DESCRIPTOR,
)


def builtin_strategy_registry() -> StrategyRegistry:
    """构造只含显式登记内置策略的新注册表。"""
    registry = StrategyRegistry()
    for descriptor in BUILTIN_STRATEGY_DESCRIPTORS:
        registry.register(descriptor)
    return registry
