"""离线策略目录查询服务（issue #116，BT03）。

从本地显式登记表读取已登记日线策略并投影为只读 API 契约：

- 只返回适用日线的策略，按策略标识与版本字符串升序稳定排列后分页；
- 只暴露离线声明（用途、周期、静态窗口下限、参数类型 / 必填性 / 上下界 /
  说明、关联约束代码 / 涉及参数 / 说明），不返回实例工厂、校验回调、最小窗口
  计算回调或本机路径；
- 不访问数据库、行情库、结果根或写入开关，不写任何文件。
"""

from __future__ import annotations

from decimal import Decimal

from app.domain.enums import Interval
from app.domain.strategy_catalog import builtin_strategy_registry
from app.domain.strategy_registry import (
    StrategyDescriptor,
    StrategyParameterSpec,
    StrategyRegistry,
)
from app.schemas.backtest_workflow import (
    BacktestStrategyCatalogItemRead,
    BacktestStrategyConstraintRead,
    BacktestStrategyParameterRead,
)
from app.schemas.common import Page
from app.services.backtest.encoding import canonical_decimal

__all__ = ["list_backtest_strategies"]


def _serialize_bound(
    bound: int | Decimal | None,
    *,
    name: str,
) -> int | str | None:
    """整数上下界保持整数，十进制上下界输出规范十进制字符串。"""
    if bound is None or isinstance(bound, int):
        return bound
    return canonical_decimal(bound, name=name)


def _serialize_parameter(
    parameter: StrategyParameterSpec,
) -> BacktestStrategyParameterRead:
    return BacktestStrategyParameterRead(
        name=parameter.name,
        value_type=parameter.value_type.value,
        required=parameter.required,
        description=parameter.description,
        minimum=_serialize_bound(
            parameter.minimum, name=f"参数 {parameter.name} 的 minimum"
        ),
        maximum=_serialize_bound(
            parameter.maximum, name=f"参数 {parameter.name} 的 maximum"
        ),
    )


def _serialize_descriptor(
    descriptor: StrategyDescriptor,
) -> BacktestStrategyCatalogItemRead:
    return BacktestStrategyCatalogItemRead(
        strategy_id=descriptor.strategy_id,
        strategy_version=descriptor.version,
        purpose=descriptor.purpose,
        interval=descriptor.interval.value,
        minimum_lookback_bars=descriptor.minimum_lookback_bars,
        parameters=[
            _serialize_parameter(parameter) for parameter in descriptor.parameters
        ],
        constraints=[
            BacktestStrategyConstraintRead(
                code=constraint.code,
                parameters=list(constraint.parameters),
                description=constraint.description,
            )
            for constraint in descriptor.constraints
        ],
    )


def list_backtest_strategies(
    *,
    page: int,
    page_size: int,
    registry: StrategyRegistry | None = None,
) -> Page[BacktestStrategyCatalogItemRead]:
    """分页返回已登记日线策略的离线声明，按策略标识与版本升序稳定排列。"""
    if isinstance(page, bool) or not isinstance(page, int) or page < 1:
        raise ValueError(f"page 必须是正整数：{page!r}")
    if isinstance(page_size, bool) or not isinstance(page_size, int) or page_size < 1:
        raise ValueError(f"page_size 必须是正整数：{page_size!r}")

    active = builtin_strategy_registry() if registry is None else registry
    descriptors = sorted(
        (
            descriptor
            for descriptor in active.descriptors()
            if descriptor.interval is Interval.DAILY
        ),
        key=lambda descriptor: (descriptor.strategy_id, descriptor.version),
    )
    total = len(descriptors)
    offset = (page - 1) * page_size
    visible = descriptors[offset : offset + page_size] if offset < total else []
    return Page[BacktestStrategyCatalogItemRead].create(
        items=[_serialize_descriptor(descriptor) for descriptor in visible],
        total=total,
        page=page,
        page_size=page_size,
    )
