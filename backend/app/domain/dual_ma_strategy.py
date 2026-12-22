"""内置双均线多头策略（issue #76、#77）：开仓、下穿平仓与初始止损。

策略只使用决策时刻可见的已收盘日线，按收盘价计算简单移动平均（SMA），
不按显示精度提前取整：

- 快线与慢线周期均为正整数且快周期严格小于慢周期；
- 上穿定义为：前一根快线不高于慢线，且当根快线严格高于慢线（等号本身不触发）；
- 下穿定义为：前一根快线不低于慢线，且当根快线严格低于慢线（等号本身不触发）；
- 仅空仓时在上穿当根申请一次多头 ``Open``，持仓时不加仓、不主动调止损；
  下穿当根对策略标的全部在场批次申请全量 ``Close``，空仓下穿不卖空；
- 初始止损复用 :func:`app.domain.stop_loss.initial_stop_price` 的分形与 ATR14 规则，
  必须为正、按 ``price_tick`` 对齐且严格低于决策收盘价；否则该次信号作废并等待；
- 收盘作出决策，最早在下一根执行；不在末根强制平仓；
- 窗口不足 ``slow_period + 1`` 根或可见数据预热不足时只等待，不读取未来数据。

本模块声明离线描述符与参数约束，由 ``app.domain.strategy_catalog`` 显式登记；
不进入 ``app.domain.strategy`` 的公共契约导出。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import ClassVar

from app.domain.enums import Direction, Interval
from app.domain.stop_loss import initial_stop_price
from app.domain.strategy import Action, Bar, Close, Observation, Open
from app.domain.strategy_registry import (
    StrategyConstraint,
    StrategyDescriptor,
    StrategyParameterSpec,
    StrategyParameterType,
    validate_strategy_parameters,
)
from app.domain.symbols import parse_instrument_key

__all__ = [
    "DUAL_MA_LONG_DESCRIPTOR",
    "DUAL_MA_LONG_STRATEGY_ID",
    "DUAL_MA_LONG_STRATEGY_VERSION",
    "DualMALongStrategy",
    "DualMovingAverageLongStrategy",
]

#: 双均线多头策略标识与版本。
DUAL_MA_LONG_STRATEGY_ID = "dual-ma-long"
DUAL_MA_LONG_STRATEGY_VERSION = "1"


def _fast_lt_slow(parameters: Mapping[str, int | Decimal]) -> bool:
    """跨参数约束：快线周期必须严格小于慢线周期。"""
    fast = parameters["fast_period"]
    slow = parameters["slow_period"]
    return isinstance(fast, int) and isinstance(slow, int) and fast < slow


def _minimum_lookback_bars(parameters: Mapping[str, int | Decimal]) -> int:
    """参数相关最小滚动观察窗口：至少需要 ``slow_period + 1`` 根已收盘日线。"""
    slow = parameters["slow_period"]
    if isinstance(slow, bool) or not isinstance(slow, int) or slow <= 0:
        raise ValueError(f"slow_period 必须是正整数：{slow!r}")
    return slow + 1


#: 双均线多头策略离线描述：日线、两条必填整数周期、快线严格小于慢线。
DUAL_MA_LONG_DESCRIPTOR = StrategyDescriptor(
    strategy_id=DUAL_MA_LONG_STRATEGY_ID,
    version=DUAL_MA_LONG_STRATEGY_VERSION,
    purpose=(
        "双均线多头研究示例：收盘快线上穿慢线时申请开多、"
        "下穿时申请全量平仓，沿用分形与 ATR14 初始止损规则"
    ),
    interval=Interval.DAILY,
    minimum_lookback_bars=3,
    parameters=(
        StrategyParameterSpec(
            name="fast_period",
            value_type=StrategyParameterType.INTEGER,
            required=True,
            description="快线简单移动平均周期",
            minimum=1,
        ),
        StrategyParameterSpec(
            name="slow_period",
            value_type=StrategyParameterType.INTEGER,
            required=True,
            description="慢线简单移动平均周期",
            minimum=2,
        ),
    ),
    constraints=(
        StrategyConstraint(
            code="fast_lt_slow",
            parameters=("fast_period", "slow_period"),
            description="fast_period 必须严格小于 slow_period",
            check=_fast_lt_slow,
        ),
    ),
    minimum_lookback_bars_resolver=_minimum_lookback_bars,
)


def _crossed_up(
    bars: tuple[Bar, ...],
    fast_period: int,
    slow_period: int,
) -> bool:
    """仅用可见收盘价判断：前一根快线 <= 慢线，且当根快线 > 慢线。

    用 ``sum_fast * slow_period`` 与 ``sum_slow * fast_period`` 交叉相乘比较，
    等价于精确比较两条 SMA 且不做任何取整。
    """
    if len(bars) < slow_period + 1:
        return False
    previous_closes = [bar.close for bar in bars[-(slow_period + 1) : -1]]
    current_closes = [bar.close for bar in bars[-slow_period:]]

    previous_slow_sum = sum(previous_closes, Decimal("0"))
    previous_fast_sum = sum(previous_closes[-fast_period:], Decimal("0"))
    current_slow_sum = sum(current_closes, Decimal("0"))
    current_fast_sum = sum(current_closes[-fast_period:], Decimal("0"))

    previous_not_above = (
        previous_fast_sum * slow_period
        <= previous_slow_sum * fast_period
    )
    current_above = current_fast_sum * slow_period > current_slow_sum * fast_period
    return previous_not_above and current_above


def _crossed_down(
    bars: tuple[Bar, ...],
    fast_period: int,
    slow_period: int,
) -> bool:
    """仅用可见收盘价判断：前一根快线 >= 慢线，且当根快线 < 慢线。

    同样用交叉相乘精确比较两条 SMA；等号属于“不低于”，当根相等不算下穿。
    """
    if len(bars) < slow_period + 1:
        return False
    previous_closes = [bar.close for bar in bars[-(slow_period + 1) : -1]]
    current_closes = [bar.close for bar in bars[-slow_period:]]

    previous_slow_sum = sum(previous_closes, Decimal("0"))
    previous_fast_sum = sum(previous_closes[-fast_period:], Decimal("0"))
    current_slow_sum = sum(current_closes, Decimal("0"))
    current_fast_sum = sum(current_closes[-fast_period:], Decimal("0"))

    previous_not_below = (
        previous_fast_sum * slow_period
        >= previous_slow_sum * fast_period
    )
    current_below = current_fast_sum * slow_period < current_slow_sum * fast_period
    return previous_not_below and current_below


@dataclass(frozen=True, slots=True)
class DualMALongStrategy:
    """双均线多头策略：空仓上穿时申请开仓，持仓下穿时申请全量平仓。

    :param instrument_key: 运行期显式指定的单一标的
    :param price_tick: 运行期显式交易规格中的最小价格变动
    :param fast_period: 快线周期（正整数）
    :param slow_period: 慢线周期（正整数且严格大于 ``fast_period``）
    """

    instrument_key: str
    price_tick: Decimal
    fast_period: int
    slow_period: int

    strategy_id: ClassVar[str] = DUAL_MA_LONG_STRATEGY_ID
    strategy_version: ClassVar[str] = DUAL_MA_LONG_STRATEGY_VERSION

    def __post_init__(self) -> None:
        if not isinstance(self.instrument_key, str):
            raise ValueError(f"instrument_key 必须是字符串：{self.instrument_key!r}")
        parse_instrument_key(self.instrument_key)
        if not isinstance(self.price_tick, Decimal):
            raise ValueError(f"price_tick 必须是 Decimal：{self.price_tick!r}")
        if not self.price_tick.is_finite() or self.price_tick <= 0:
            raise ValueError(f"price_tick 必须为正的有限数值：{self.price_tick!r}")
        # 复用统一参数校验，保证类型、范围与关联约束错误的字段定位一致。
        validate_strategy_parameters(
            DUAL_MA_LONG_DESCRIPTOR,
            {
                "fast_period": self.fast_period,
                "slow_period": self.slow_period,
            },
        )

    @property
    def required_lookback_bars(self) -> int:
        """该参数组合要求的最小滚动观察窗口（``slow_period + 1``）。"""
        return self.slow_period + 1

    def __call__(self, observation: Observation) -> Action:
        if not isinstance(observation, Observation):
            raise ValueError(f"observation 必须是 Observation：{observation!r}")

        window = observation.features.get(self.instrument_key)
        if window is None or len(window.bars) < self.slow_period + 1:
            return Action()

        # 有在场批次时只在下穿当根申请全量平仓该标的全部批次，不加仓也不调止损。
        if observation.positions:
            if not _crossed_down(
                window.bars,
                self.fast_period,
                self.slow_period,
            ):
                return Action()
            return Action(
                closes=tuple(
                    Close(lot_id=lot.lot_id)
                    for lot in observation.positions
                    if lot.instrument_key == self.instrument_key
                )
            )

        if not _crossed_up(
            window.bars,
            self.fast_period,
            self.slow_period,
        ):
            return Action()

        current_bar = window.bars[-1]
        stop_price = initial_stop_price(
            window,
            direction=Direction.LONG,
            reference_price=current_bar.close,
            price_tick=self.price_tick,
        )
        # 无效止损使本次信号作废，只等待；不在下一根延续本次意图。
        if stop_price is None or not (Decimal("0") < stop_price < current_bar.close):
            return Action()
        return Action(opens=(Open(self.instrument_key, stop_price),))


#: 类名别名，便于按完整英文表述引用同一策略实现。
DualMovingAverageLongStrategy = DualMALongStrategy
