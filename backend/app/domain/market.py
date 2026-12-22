"""行情领域对象：Tick、Bar 与订阅 / 历史查询请求。

来源：vnpy 4.5.0 ``vnpy/trader/object.py`` 中的 ``TickData``、``BarData``、
``SubscribeRequest``、``HistoryRequest``（MIT License，© Xiaoyou Chen）。

与原实现的差异：

- ``vt_symbol`` 改为 :attr:`~app.domain.base.InstrumentKeyMixin.instrument_key` 只读派生属性
  （键名统一为 ``*_key``）；
- 去掉 ``__post_init__`` 里的动态属性赋值，字段全部由 dataclass 声明，便于静态检查；
- 时间字段的形状与原版一致：网关给出交易所本地墙钟时间（naive）。补时区不在领域层做，
  由 :class:`~app.services.trading.runtime.TradingRuntime` 在 sink 入口补成 UTC aware
  （MIGRATION §4.5「出网关时转换」），领域对象因此不依赖配置；历史 K 线的
  ``datetime`` 统一表示**收盘时刻**（策略契约的 ``Bar.ts``），Tick 则是快照时刻；
- 字段名、默认值、精度（``float``）保持不变，网关适配层不需要额外映射。

``TickData`` 的 5 档买卖盘用平铺字段表达（与 vnpy 一致）；如后续需要统一遍历，
再以属性视图补充，不改变存储结构。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime as Datetime
from decimal import Decimal
from enum import StrEnum
from math import isfinite
from types import MappingProxyType

from app.domain.base import BaseData, InstrumentKeyMixin
from app.domain.enums import Exchange, Interval

__all__ = [
    "AdjustmentEvidenceType",
    "AdjustmentMode",
    "BarData",
    "BarHistoryEvidence",
    "HistoryRequest",
    "SubscribeRequest",
    "TickData",
    "validate_ohlc_prices",
]


class AdjustmentMode(StrEnum):
    """K 线复权状态；只有 ``NONE`` 允许作为新写入的提交证据。"""

    NONE = "none"
    ADJUSTED = "adjusted"
    UNKNOWN = "unknown"
    MIXED = "mixed"


class AdjustmentEvidenceType(StrEnum):
    """无复权证据的来源类型。"""

    PROVIDER_PARAMETER = "provider_parameter"
    OPERATOR_ASSERTION = "operator_assertion"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class BarHistoryEvidence:
    """一次 K 线查询返回的结构化来源与复权证据。

    ``parameters`` 必须记录本次调用实际传给数据源 SDK 的参数（或 CSV 导入时操作者
    的声明），不得根据数据源名称反推。仅需 K 线行的调用方可直接读取
    :attr:`app.integrations.datafeed.BarHistoryResult.bars`；入库链路消费完整证据。
    """

    source: str
    adjustment_mode: AdjustmentMode
    evidence_type: AdjustmentEvidenceType
    parameters: Mapping[str, object] = field(default_factory=dict)
    source_label: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "parameters", MappingProxyType(dict(self.parameters))
        )


def validate_ohlc_prices(
    open_price: object,
    high_price: object,
    low_price: object,
    close_price: object,
    *,
    label: str = "OHLC",
) -> None:
    """校验一根 K 线的 OHLC 数值与价格关系。

    先检查四个价格都是有限、为正的数值，再要求
    ``low <= min(open, close) <= max(open, close) <= high``；允许等号
    （一字板、十字星）。比较使用传入数值的原类型与原精度，不做浮点转换、
    取整、夹取或高低价交换；各入口先沿用各自的类型 / 有限 / 正值检查再调用本函数。

    :param label: 错误消息前缀；调用方补上标的、周期、时间与行位置上下文
    :raises ValueError: 非数值 / 非有限 / 非正，或违反 OHLC 价格关系
    """
    checked = {
        "open": open_price,
        "high": high_price,
        "low": low_price,
        "close": close_price,
    }
    for name, value in checked.items():
        if isinstance(value, bool) or not isinstance(value, (Decimal, int, float)):
            raise ValueError(f"{label}.{name} 必须是数值：{value!r}")
        if isinstance(value, Decimal):
            finite = value.is_finite()
        elif isinstance(value, float):
            finite = isfinite(value)
        else:
            finite = True
        if not finite:
            raise ValueError(f"{label}.{name} 必须是有限数值：{value!r}")
        if value <= 0:
            raise ValueError(f"{label}.{name} 必须为正数：{value!r}")

    open_ok = open_price
    high_ok = high_price
    low_ok = low_price
    close_ok = close_price
    assert isinstance(open_ok, (Decimal, int, float))
    assert isinstance(high_ok, (Decimal, int, float))
    assert isinstance(low_ok, (Decimal, int, float))
    assert isinstance(close_ok, (Decimal, int, float))
    if high_ok < low_ok:
        violation = f"high({high_ok!r}) < low({low_ok!r})"
    elif open_ok < low_ok:
        violation = f"open({open_ok!r}) < low({low_ok!r})"
    elif open_ok > high_ok:
        violation = f"open({open_ok!r}) > high({high_ok!r})"
    elif close_ok < low_ok:
        violation = f"close({close_ok!r}) < low({low_ok!r})"
    elif close_ok > high_ok:
        violation = f"close({close_ok!r}) > high({high_ok!r})"
    else:
        return
    raise ValueError(
        f"{label} OHLC 价格关系非法"
        "（要求 low <= min(open, close) <= max(open, close) <= high；"
        f"{violation}）："
        f"open={open_ok!r}, high={high_ok!r}, low={low_ok!r}, "
        f"close={close_ok!r}"
    )


@dataclass
class TickData(InstrumentKeyMixin, BaseData):
    """行情快照：最新成交、盘口与当日统计。

    :param gateway_name: 数据来源网关
    :param symbol: 合约代码（交易所本地格式）
    :param exchange: 交易所
    :param datetime: 交易所时间；网关给 naive，进入运行时后为 UTC aware（见模块说明）
    :param localtime: 网关补充的本地时间，核心不写入；保留以兼容原字段
    """

    symbol: str
    exchange: Exchange
    datetime: Datetime

    name: str = ""
    volume: float = 0
    turnover: float = 0
    open_interest: float = 0
    last_price: float = 0
    last_volume: float = 0
    limit_up: float = 0
    limit_down: float = 0

    open_price: float = 0
    high_price: float = 0
    low_price: float = 0
    pre_close: float = 0

    bid_price_1: float = 0
    bid_price_2: float = 0
    bid_price_3: float = 0
    bid_price_4: float = 0
    bid_price_5: float = 0

    ask_price_1: float = 0
    ask_price_2: float = 0
    ask_price_3: float = 0
    ask_price_4: float = 0
    ask_price_5: float = 0

    bid_volume_1: float = 0
    bid_volume_2: float = 0
    bid_volume_3: float = 0
    bid_volume_4: float = 0
    bid_volume_5: float = 0

    ask_volume_1: float = 0
    ask_volume_2: float = 0
    ask_volume_3: float = 0
    ask_volume_4: float = 0
    ask_volume_5: float = 0

    localtime: Datetime | None = None


@dataclass
class BarData(InstrumentKeyMixin, BaseData):
    """某个周期的 K 线（烛台）数据。

    :param interval: K 线周期；历史查询结果里通常由请求带入，聚合场景下可留空
    :param datetime: K 线**收盘时刻**；历史数据源返回时必须带时区
    """

    symbol: str
    exchange: Exchange
    datetime: Datetime

    interval: Interval | None = None
    volume: float = 0
    turnover: float = 0
    open_interest: float = 0
    open_price: float = 0
    high_price: float = 0
    low_price: float = 0
    close_price: float = 0


@dataclass
class SubscribeRequest(InstrumentKeyMixin):
    """向网关发起行情订阅的请求。"""

    symbol: str
    exchange: Exchange


@dataclass
class HistoryRequest(InstrumentKeyMixin):
    """向网关 / 数据源查询历史 K 线的请求。

    :param start: 起始时间（含）
    :param end: 结束时间；为空表示取到最新
    :param interval: K 线周期；为空表示由数据源决定或查询 tick
    """

    symbol: str
    exchange: Exchange
    start: Datetime
    end: Datetime | None = None
    interval: Interval | None = None
