"""行情 HTTP 契约：K 线、Tick 概览、订阅请求。

响应直接由领域对象 / 仓储概览转换（``from_attributes``），字段保持 snake_case；
``datetime`` 统一为 UTC ISO（数据库读取时已补 UTC，序列化带 ``+00:00``）。
"""

from __future__ import annotations

from datetime import datetime as Datetime

from pydantic import BaseModel, ConfigDict, Field

from app.domain.enums import Exchange, Interval
from app.domain.market import SubscribeRequest

__all__ = [
    "BarOverviewRead",
    "BarRead",
    "MarketOverviewRead",
    "SubscriptionCreate",
    "TickOverviewRead",
]


class SubscriptionCreate(BaseModel):
    """行情订阅 / 退订请求。

    与 ``SubscribeRequest`` 的区别是多了 ``gateway_name``：领域订阅请求不含网关名，
    HTTP 调用方必须显式指定数据来源，不做「猜默认网关」。
    """

    gateway_name: str = Field(
        min_length=1,
        max_length=32,
        pattern=r"^[^.\s]+$",
        description="目标网关名；不能含点号（复合键分隔符）",
    )
    symbol: str = Field(min_length=1, max_length=64, description="合约代码（交易所本地格式）")
    exchange: Exchange

    def to_request(self) -> SubscribeRequest:
        """转换为领域订阅请求（去掉 ``gateway_name``）。"""
        return SubscribeRequest(symbol=self.symbol, exchange=self.exchange)


class BarRead(BaseModel):
    """一根 K 线。"""

    model_config = ConfigDict(from_attributes=True)

    gateway_name: str = Field(description="数据来源网关")
    instrument_key: str = Field(description="合约键，例如 rb2410.SHFE")
    symbol: str
    exchange: Exchange
    interval: Interval
    datetime: Datetime = Field(description="K 线时间（UTC）")

    open_price: float
    high_price: float
    low_price: float
    close_price: float
    volume: float
    turnover: float
    open_interest: float


class BarOverviewRead(BaseModel):
    """某个合约 + 周期的 K 线概览。"""

    model_config = ConfigDict(from_attributes=True)

    instrument_key: str
    interval: Interval
    count: int
    start: Datetime
    end: Datetime


class TickOverviewRead(BaseModel):
    """某个合约的 Tick 概览。"""

    model_config = ConfigDict(from_attributes=True)

    instrument_key: str
    count: int
    start: Datetime
    end: Datetime


class MarketOverviewRead(BaseModel):
    """行情数据概览：数据库里已有的 K 线 / Tick 范围。"""

    bars: list[BarOverviewRead] = Field(default_factory=list)
    ticks: list[TickOverviewRead] = Field(default_factory=list)
