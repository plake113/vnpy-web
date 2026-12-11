"""交易 HTTP 契约：委托、成交、持仓、账户、合约、报价。

响应由领域对象转换（``from_attributes``）；业务键（``order_key`` 等）与派生字段
（``available``）直接读领域对象的只读属性。枚举以稳定机器码序列化，时间输出 UTC ISO。
"""

from __future__ import annotations

from datetime import datetime as Datetime

from pydantic import BaseModel, ConfigDict, Field

from app.domain.enums import (
    Direction,
    Exchange,
    Offset,
    OptionType,
    OrderType,
    Product,
    Status,
)
from app.domain.orders import OrderRequest

__all__ = [
    "AccountRead",
    "ContractRead",
    "OrderCreate",
    "OrderCreateResult",
    "OrderRead",
    "PositionRead",
    "QuoteRead",
    "TradeRead",
]


class OrderCreate(BaseModel):
    """下单指令。

    与 ``OrderRequest`` 的唯一区别是多了 ``gateway_name``：领域请求刻意不带网关名
    （网关在收单时确定来源），而 HTTP 调用方必须显式指定路由目标，不做「猜默认网关」。
    """

    gateway_name: str = Field(
        min_length=1,
        max_length=32,
        pattern=r"^[^.\s]+$",
        description="目标网关名；不能含点号（复合键分隔符）",
    )
    symbol: str = Field(min_length=1, max_length=64, description="合约代码（交易所本地格式）")
    exchange: Exchange
    direction: Direction
    type: OrderType = Field(default=OrderType.LIMIT, description="委托类型，默认限价")
    volume: float = Field(gt=0, description="委托数量")
    price: float = Field(default=0, ge=0, description="委托价；市价单可为 0")
    offset: Offset = Field(default=Offset.NONE, description="开平方向")
    reference: str = Field(default="", max_length=64, description="自定义关联字段，随委托回传")

    def to_request(self) -> OrderRequest:
        """转换为领域下单指令（去掉 ``gateway_name``）。"""
        return OrderRequest(
            symbol=self.symbol,
            exchange=self.exchange,
            direction=self.direction,
            type=self.type,
            volume=self.volume,
            price=self.price,
            offset=self.offset,
            reference=self.reference,
        )


class OrderCreateResult(BaseModel):
    """下单结果。

    ``order_keys`` 是列表：开平转换可能把一条请求拆成多条（平今 / 平昨、锁仓、净仓），
    前端按返回的键逐条跟踪状态即可。
    """

    gateway_name: str
    order_keys: list[str] = Field(description="按转换结果展开的跨网关委托键，至少一条")


class OrderRead(BaseModel):
    """一笔委托的最新状态。"""

    model_config = ConfigDict(from_attributes=True)

    gateway_name: str
    instrument_key: str
    symbol: str
    exchange: Exchange
    order_key: str = Field(description="跨网关委托键，例如 CTP.12345")
    order_id: str
    type: OrderType
    direction: Direction | None
    offset: Offset
    price: float
    volume: float
    traded: float
    status: Status
    datetime: Datetime | None = Field(default=None, description="委托时间（UTC）")
    reference: str


class TradeRead(BaseModel):
    """一笔成交。"""

    model_config = ConfigDict(from_attributes=True)

    gateway_name: str
    instrument_key: str
    symbol: str
    exchange: Exchange
    order_key: str
    trade_key: str
    order_id: str
    trade_id: str
    direction: Direction | None
    offset: Offset
    price: float
    volume: float
    datetime: Datetime | None = Field(default=None, description="成交时间（UTC）")


class PositionRead(BaseModel):
    """单方向持仓快照。"""

    model_config = ConfigDict(from_attributes=True)

    gateway_name: str
    instrument_key: str
    position_key: str
    symbol: str
    exchange: Exchange
    direction: Direction
    volume: float
    frozen: float
    price: float
    pnl: float
    yd_volume: float


class AccountRead(BaseModel):
    """资金账户快照。"""

    model_config = ConfigDict(from_attributes=True)

    gateway_name: str
    account_key: str
    account_id: str
    balance: float
    frozen: float
    available: float = Field(description="可用资金 = balance - frozen")


class ContractRead(BaseModel):
    """合约静态信息。"""

    model_config = ConfigDict(from_attributes=True)

    gateway_name: str
    instrument_key: str
    symbol: str
    exchange: Exchange
    name: str
    product: Product
    size: float
    pricetick: float
    min_volume: float
    max_volume: float | None
    stop_supported: bool
    net_position: bool
    history_data: bool
    option_strike: float | None
    option_underlying_key: str | None
    option_type: OptionType | None
    option_listed: Datetime | None
    option_expiry: Datetime | None
    option_portfolio: str | None
    option_index: str | None


class QuoteRead(BaseModel):
    """双边报价的最新状态。"""

    model_config = ConfigDict(from_attributes=True)

    gateway_name: str
    instrument_key: str
    quote_key: str
    symbol: str
    exchange: Exchange
    quote_id: str
    bid_price: float
    bid_volume: int
    ask_price: float
    ask_volume: int
    bid_offset: Offset
    ask_offset: Offset
    status: Status
    datetime: Datetime | None = Field(default=None, description="报价时间（UTC）")
    reference: str
