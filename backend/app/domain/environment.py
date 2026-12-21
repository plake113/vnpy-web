"""回测环境侧值对象与可交易性接口。

策略可见契约（:mod:`app.domain.strategy`）只暴露 OHLCVA、账户与批次视图，不包含交易
规格或可交易性判定。交易规格与可交易性属于环境输入：调用方必须显式提供
:class:`InstrumentSpec` 与 :class:`Tradability`，引擎不把 :class:`AlwaysTradable` 当作
缺省回退。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Protocol, runtime_checkable

__all__ = [
    "AlwaysTradable",
    "InstrumentSpec",
    "Tradability",
]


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


@runtime_checkable
class Tradability(Protocol):
    """环境可交易性协议：按品种与决策时刻回答能否买入／卖出。

    ``as_of`` 是引擎正在处理的成交 bar 的收盘时刻；不可交易时的过期、等待与报告
    语义与既有回测规则一致。
    """

    def can_buy(self, instrument_key: str, as_of: datetime) -> bool:
        """该品种在该决策时刻是否允许买入。"""
        ...

    def can_sell(self, instrument_key: str, as_of: datetime) -> bool:
        """该品种在该决策时刻是否允许卖出。"""
        ...


@dataclass(frozen=True, slots=True)
class AlwaysTradable:
    """显式选择的全可交易 overlay，只作首版运行期假设，不是引擎缺省值。"""

    def can_buy(self, instrument_key: str, as_of: datetime) -> bool:
        return True

    def can_sell(self, instrument_key: str, as_of: datetime) -> bool:
        return True
