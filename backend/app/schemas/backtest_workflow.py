"""P0 回测工作流 API 契约（issue #116，BT03）。

首版只包含离线策略目录的只读响应模型：策略身份、用途、适用周期、静态最小滚动
观察窗口下限、专属参数声明（类型、必填性、上下界与说明）和跨参数关联约束。
响应只暴露离线声明，不包含策略实例工厂、校验回调、窗口计算回调或本机路径。
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class BacktestStrategyParameterRead(BaseModel):
    """一个策略专属参数的离线声明。"""

    name: str = Field(description="参数名（snake_case）")
    value_type: str = Field(description="取值类型（integer / decimal）")
    required: bool = Field(description="是否必填")
    description: str = Field(description="参数用途与含义说明")
    minimum: int | str | None = Field(
        default=None,
        description=(
            "闭区间下限；整数参数为整数，十进制参数为规范十进制字符串，"
            "未限定为 null"
        ),
    )
    maximum: int | str | None = Field(
        default=None,
        description=(
            "闭区间上限；整数参数为整数，十进制参数为规范十进制字符串，"
            "未限定为 null"
        ),
    )


class BacktestStrategyConstraintRead(BaseModel):
    """策略参数之间的一个跨字段关联约束声明。"""

    code: str = Field(description="稳定约束代码（snake_case）")
    parameters: list[str] = Field(description="约束涉及的全部参数名")
    description: str = Field(description="约束内容说明")


class BacktestStrategyCatalogItemRead(BaseModel):
    """离线策略目录中的一条已登记日线策略版本。"""

    strategy_id: str = Field(description="策略标识")
    strategy_version: str = Field(description="策略版本")
    purpose: str = Field(description="策略用途说明")
    interval: str = Field(description="适用 K 线周期（日线为 d）")
    minimum_lookback_bars: int = Field(
        description=(
            "静态最小滚动观察窗口下限（正整数）；依赖参数的实际窗口由配置预检计算"
        )
    )
    parameters: list[BacktestStrategyParameterRead] = Field(
        description="专属参数声明；无专属参数时为空列表"
    )
    constraints: list[BacktestStrategyConstraintRead] = Field(
        description="跨参数关联约束声明；无约束时为空列表"
    )
