"""内置冒烟多头策略（issue #45）。

只用于打通“真实日线 → Observation → Policy → Action → 成交/结果”的链路，
明确不是可盈利策略，不做参数寻优；本模块同时声明其离线描述符，登记由
``app.domain.strategy_catalog`` 显式完成，不做动态发现：

- 无在场批次时：目标品种在决策时刻有可见特征窗口，且基于该窗口、``atr14``、
  当根收盘价与显式 ``price_tick`` 能算出严格低于收盘价的正数多头初始止损，
  则发出一次 ``Open``；否则返回空 ``Action`` 等待；
- 有在场批次时：只对入场之后已跨过至少一个交易会话的批次发出全量 ``Close``；
  刚在本会话成交的批次等待，同一批次不会重复开仓；
- 策略无状态、确定性，只实现 :class:`~app.domain.strategy.Policy` 协议，
  不进入 ``app.domain.strategy`` 的公共契约导出。
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import ClassVar

from app.domain.enums import Direction, Interval
from app.domain.stop_loss import initial_stop_price
from app.domain.strategy import Action, Close, Observation, Open
from app.domain.strategy_registry import StrategyDescriptor
from app.domain.symbols import parse_instrument_key

__all__ = [
    "SMOKE_LONG_DESCRIPTOR",
    "SMOKE_LONG_STRATEGY_ID",
    "SMOKE_LONG_STRATEGY_VERSION",
    "SmokeLongStrategy",
]

#: 冒烟策略标识与版本（写入运行上下文与后续 manifest）。
SMOKE_LONG_STRATEGY_ID = "smoke-long"
SMOKE_LONG_STRATEGY_VERSION = "1"

#: 冒烟策略离线描述：链路验证、日线、无专属参数与关联约束。
SMOKE_LONG_DESCRIPTOR = StrategyDescriptor(
    strategy_id=SMOKE_LONG_STRATEGY_ID,
    version=SMOKE_LONG_STRATEGY_VERSION,
    purpose="链路验证：内置冒烟多头策略，仅用于打通数据到结果的链路，不是可盈利策略",
    interval=Interval.DAILY,
    minimum_lookback_bars=1,
    parameters=(),
    constraints=(),
)


@dataclass(frozen=True, slots=True)
class SmokeLongStrategy:
    """仅用于链路验证的简单多头冒烟策略。

    :param instrument_key: 运行期显式指定的单一标的，策略不自行选标的
    :param price_tick: 运行期显式交易规格中的最小价格变动；没有默认值
    """

    instrument_key: str
    price_tick: Decimal

    strategy_id: ClassVar[str] = SMOKE_LONG_STRATEGY_ID
    strategy_version: ClassVar[str] = SMOKE_LONG_STRATEGY_VERSION

    def __post_init__(self) -> None:
        if not isinstance(self.instrument_key, str):
            raise ValueError(f"instrument_key 必须是字符串：{self.instrument_key!r}")
        parse_instrument_key(self.instrument_key)
        if not isinstance(self.price_tick, Decimal):
            raise ValueError(f"price_tick 必须是 Decimal：{self.price_tick!r}")
        if not self.price_tick.is_finite() or self.price_tick <= 0:
            raise ValueError(f"price_tick 必须为正的有限数值：{self.price_tick!r}")

    def __call__(self, observation: Observation) -> Action:
        if not isinstance(observation, Observation):
            raise ValueError(f"observation 必须是 Observation：{observation!r}")

        # 有在场批次时只等待跨过至少一个会话的批次并全量平仓，不再开新仓。
        if observation.positions:
            elapsed = tuple(
                Close(lot_id=lot.lot_id)
                for lot in observation.positions
                if lot.entry_time < observation.as_of
            )
            return Action(closes=elapsed)

        window = observation.features.get(self.instrument_key)
        if window is None or not window.bars:
            return Action()

        current_bar = window.bars[-1]
        stop_price = initial_stop_price(
            window,
            direction=Direction.LONG,
            reference_price=current_bar.close,
            price_tick=self.price_tick,
        )
        # 合法多头止损必须为正且严格低于决策收盘价，否则只等待。
        if stop_price is None or not (Decimal("0") < stop_price < current_bar.close):
            return Action()
        return Action(opens=(Open(self.instrument_key, stop_price),))
