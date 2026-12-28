"""行情 HTTP 契约：K 线、行情库概览与订阅请求。

响应直接由领域对象 / 行情库概览（``app.services.market_store.BarOverview``）转换
（``from_attributes``），字段保持 snake_case；时间统一为 **UTC** ISO，序列化带 ``+00:00``。

时间语义：K 线的 ``datetime`` / 行情库的 ``ts`` 都是**收盘时刻**（UTC aware 输出）。
区间语义：``/market/bars`` 的 ``[start, end)`` 是**左闭右开**，按收盘时刻筛选，
右开才能让「按天 / 按月切片」不重不漏（见 README）。
"""

from __future__ import annotations

from datetime import datetime as Datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.domain.enums import Exchange, Interval
from app.domain.market import SubscribeRequest
from app.schemas.common import Page

__all__ = [
    "BarOverviewRead",
    "BarRead",
    "InstrumentCoverage",
    "MarketInstrumentPage",
    "MarketInstrumentRead",
    "MarketOverviewRead",
    "SubscriptionCreate",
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
    """一根 K 线。

    ``symbol`` / ``exchange`` / ``instrument_key`` 由合约键拆出（Parquet 的行自带 ``mic``
    与 ``symbol``）；``gateway_name`` / ``open_interest`` 不在行情库里，因此不在契约里。
    """

    model_config = ConfigDict(from_attributes=True)

    instrument_key: str = Field(description="合约键，例如 rb2410.XSGE")
    symbol: str
    exchange: Exchange
    interval: Interval
    datetime: Datetime = Field(description="K 线收盘时刻（UTC）")

    open_price: float
    high_price: float
    low_price: float
    close_price: float
    volume: float
    turnover: float


class InstrumentCoverage(BaseModel):
    interval: Interval
    rows: int
    first_ts: Datetime
    last_ts: Datetime


class MarketInstrumentRead(BaseModel):
    instrument_key: str
    symbol: str
    exchange: Exchange
    name: str | None
    asset_class: str | None
    instrument_type: str | None
    tick_size: Decimal | None
    lot_size: int | None
    source: str | None
    coverage: list[InstrumentCoverage]


class MarketInstrumentPage(Page[MarketInstrumentRead]):
    scope: Literal["published_ts_major"] = "published_ts_major"
    metadata_available: bool


class BarOverviewRead(BaseModel):
    """行情库的月份级概览；日线只有一条，``month`` 为 ``"d"``。"""

    model_config = ConfigDict(from_attributes=True)

    month: str = Field(description="月份 YYYY-MM；日线固定为 'd'")
    rows: int
    first_ts: Datetime = Field(description="该范围内第一条 K 线的收盘时刻（UTC）")
    last_ts: Datetime = Field(description="该范围内最后一条 K 线的收盘时刻（UTC）")


class MarketOverviewRead(BaseModel):
    """行情库概览：按月汇总的分钟线 + 单独一条日线。"""

    bars: list[BarOverviewRead] = Field(default_factory=list, description="分钟线的月份级概览")
    daily: BarOverviewRead | None = Field(default=None, description="日线概览；没有日线时为 null")
