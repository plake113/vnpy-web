"""v1 策略契约：只读观察、批次级意图与 ``Policy`` 协议。

这一层只包含纯领域值对象，不依赖 FastAPI、SQLAlchemy、异步事件总线或交易 OMS：

- 策略（:class:`Policy`）是无状态可调用对象，只接收截至决策时刻的只读
  :class:`Observation`，返回一次 :class:`Action`；
- 环境持有全部运行状态；契约里没有数量、目标权重、止盈或 ``risk_ratio`` 字段，
  仓位大小只能由环境按已确认的风险规则计算；
- 金额、价格、费用、权益与风险额统一为 :class:`~decimal.Decimal`，时间戳是带时区的
  时刻；Observation 的容器全部只读，策略修改收到的对象不会改变环境状态。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from types import MappingProxyType
from typing import Protocol, runtime_checkable

from app.domain.enums import Direction

__all__ = [
    "AccountSnapshot",
    "Action",
    "Bar",
    "Close",
    "ExecutionRecord",
    "FeatureWindow",
    "InstrumentSpec",
    "LotView",
    "MONTHLY_RISK_LIMIT_RATIO",
    "Observation",
    "Open",
    "PER_TRADE_RISK_RATIO",
    "Policy",
    "StopUpdate",
]

#: 单笔风险预算：决策时已实现权益的 2%（v1 固定规则，不提供按策略覆盖入口）。
PER_TRADE_RISK_RATIO = Decimal("0.02")

#: 月度风险额度：月初固定已实现权益基准的 6%（v1 固定规则）。
MONTHLY_RISK_LIMIT_RATIO = Decimal("0.06")


@dataclass(frozen=True, slots=True)
class InstrumentSpec:
    """回测用的品种交易规格（显式提供，不设隐藏默认值）。

    :param instrument_key: 跨交易所合约键，如 ``rb2410.XSGE``
    :param price_tick: 最小价格变动，正数
    :param min_trade_unit: 最小交易单位（数量取整粒度），正整数
    :param slippage: 每次成交的方向不利滑点（每单位价格），非负
    :param fee_per_unit: 每单位成交数量收取的费用，非负
    """

    instrument_key: str
    price_tick: Decimal
    min_trade_unit: int
    slippage: Decimal
    fee_per_unit: Decimal


@dataclass(frozen=True, slots=True)
class Bar:
    """已收盘 K 线；``ts`` 是该 bar 的收盘时刻（带时区）。

    ``buyable`` / ``sellable`` 必须由数据显式给出，环境不从 OHLC 或成交量推断。
    """

    ts: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    buyable: bool
    sellable: bool


@dataclass(frozen=True, slots=True)
class FeatureWindow:
    """某个标的在决策时刻可见的特征窗口。

    :param bars: 时间升序的已收盘 bar，最后一项是当根 ``as_of`` bar
    :param atr14: 按完整可见历史算出的 Wilder ATR(14) 标量；预热不足或不可得时为空
    """

    bars: tuple[Bar, ...]
    atr14: Decimal | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "bars", tuple(self.bars))


@dataclass(frozen=True, slots=True)
class LotView:
    """策略可见的在场仓位批次快照。"""

    lot_id: int
    instrument_key: str
    direction: Direction
    entry_time: datetime
    entry_price: Decimal
    remaining_qty: int
    initial_stop: Decimal
    current_stop: Decimal
    favorable_extreme: Decimal


@dataclass(frozen=True, slots=True)
class AccountSnapshot:
    """账户快照：策略据此判断下一批动作的资金与风险额度。"""

    initial_capital: Decimal
    realized_equity: Decimal
    available_funds: Decimal
    month_start_equity: Decimal
    monthly_limit: Decimal
    month_realized_loss: Decimal
    month_reserved_risk: Decimal


@dataclass(frozen=True, slots=True)
class ExecutionRecord:
    """执行报告的一条记录。

    ``kind`` 标识结果类别（如 ``open`` 开仓成交、``skipped`` 跳过、``expired`` 过期、
    ``ended`` 批次已结束、``rejected`` 整批拒绝），``reason`` 在未成交或需要说明时给出
    明确原因；成交记录携带品种、批次、成交价、数量、费用与已实现盈亏。
    """

    kind: str
    reason: str | None = None
    instrument_key: str | None = None
    lot_id: int | None = None
    price: Decimal | None = None
    qty: int | None = None
    fee: Decimal | None = None
    realized_pnl: Decimal | None = None

    @property
    def quantity(self) -> int | None:
        """成交数量的别名（与 ``qty`` 等价）。"""
        return self.qty


@dataclass(frozen=True, slots=True)
class Observation:
    """策略在某个决策时刻收到的只读快照。

    :param as_of: 决策截止时刻，即当前已收盘 bar 的收盘时刻
    :param known_at: 所包含全部输入各自可用时间的最大值，不晚于 ``as_of``
    :param features: 按 ``instrument_key`` 索引的可见特征窗口
    :param account: 账户快照
    :param positions: 按创建顺序排列的在场批次
    :param last_execution: 上一批 Action 的执行报告；初始为空
    """

    as_of: datetime
    known_at: datetime
    features: Mapping[str, FeatureWindow]
    account: AccountSnapshot
    positions: tuple[LotView, ...] = ()
    last_execution: tuple[ExecutionRecord, ...] | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "features", MappingProxyType(dict(self.features)))
        object.__setattr__(self, "positions", tuple(self.positions))
        if self.last_execution is not None:
            object.__setattr__(self, "last_execution", tuple(self.last_execution))


@dataclass(frozen=True, slots=True)
class Close:
    """按比例平掉一个批次；``close_fraction`` 相对指令执行前的剩余数量。"""

    lot_id: int
    close_fraction: Decimal = Decimal("1")


@dataclass(frozen=True, slots=True)
class StopUpdate:
    """收紧某个批次的当前止损价。"""

    lot_id: int
    stop_price: Decimal


@dataclass(frozen=True, slots=True)
class Open:
    """对某个标的发起一次新开仓意图；方向与数量由环境按止损与风险规则决定。"""

    instrument_key: str
    stop_price: Decimal


@dataclass(frozen=True, slots=True)
class Action:
    """一次决策产出的批次级意图；三组顺序均保留。"""

    closes: tuple[Close, ...] = field(default_factory=tuple)
    stop_updates: tuple[StopUpdate, ...] = field(default_factory=tuple)
    opens: tuple[Open, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        object.__setattr__(self, "closes", tuple(self.closes))
        object.__setattr__(self, "stop_updates", tuple(self.stop_updates))
        object.__setattr__(self, "opens", tuple(self.opens))


@runtime_checkable
class Policy(Protocol):
    """无状态策略协议：只读 Observation 入，Action 出。"""

    def __call__(self, observation: Observation) -> Action:
        """根据决策时刻的只读快照生成下一批批次级意图。"""
        ...
