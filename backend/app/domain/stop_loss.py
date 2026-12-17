"""公开的止损纯函数 helper：策略显式调用，环境不推导止损。

初始止损（:func:`initial_stop_price`）只读取传入的 :class:`FeatureWindow`：
在窗口内已确认的严格三根分形中寻找决策参考价保护侧最近的一个，按显式参数
叠加 ATR14 缓冲并用保守方向对齐 ``price_tick``；窗口内没有合格分形时按
显式倍数用 ATR14 兜底。参考价上的等值分形与缺少左/右邻（含最后一根右侧尚未
确认）的边界根都不合格；ATR14 不可用（空、非有限或负值）或取整后不为正时返回
``None``，绝不从截断窗口重算 ATR 或用其他默认值替代。函数只依赖传入输入，
不读取环境状态、墙钟或随机数。
"""

from __future__ import annotations

from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from app.domain.enums import Direction
from app.domain.strategy import FeatureWindow

__all__ = [
    "DEFAULT_ATR_BUFFER_MULTIPLE",
    "DEFAULT_FALLBACK_ATR_MULTIPLE",
    "initial_stop_price",
]

#: 分形止损相对 ATR14 的默认缓冲倍数（已确认规则参数）。
DEFAULT_ATR_BUFFER_MULTIPLE = Decimal("0.25")

#: 无合格分形时相对 ATR14 的默认兜底倍数（已确认规则参数）。
DEFAULT_FALLBACK_ATR_MULTIPLE = Decimal("2")


def _require_decimal(
    value: object,
    name: str,
    *,
    strictly_positive: bool = False,
    non_negative: bool = False,
) -> Decimal:
    """校验 helper 显式数值参数：必须是有限的 Decimal。"""
    if not isinstance(value, Decimal):
        raise ValueError(f"{name} 必须是 Decimal：{value!r}")
    if not value.is_finite():
        raise ValueError(f"{name} 必须是有限数值：{value!r}")
    if strictly_positive and value <= 0:
        raise ValueError(f"{name} 必须为正数：{value!r}")
    if non_negative and value < 0:
        raise ValueError(f"{name} 不能为负数：{value!r}")
    return value


def _align_stop(raw_stop: Decimal, price_tick: Decimal, direction: Direction) -> Decimal:
    """把原始止损按保守方向对齐 tick：多头向下、空头向上。"""
    rounding = ROUND_FLOOR if direction is Direction.LONG else ROUND_CEILING
    return (raw_stop / price_tick).to_integral_value(rounding=rounding) * price_tick


def initial_stop_price(
    window: FeatureWindow,
    *,
    direction: Direction,
    reference_price: Decimal,
    price_tick: Decimal,
    atr_buffer_multiple: Decimal = DEFAULT_ATR_BUFFER_MULTIPLE,
    fallback_atr_multiple: Decimal = DEFAULT_FALLBACK_ATR_MULTIPLE,
) -> Decimal | None:
    """按已确认分形或 ATR14 兜底计算对齐 tick 的初始止损价。

    只检查 ``window.bars`` 内的可见 bar：中间根 ``i`` 需要左右两根 ``i-1`` / ``i+1``
    都在窗口内，因此最后一根只能作为右侧确认根，不能自己充当中间根。
    底分形要求中间根最低价严格低于左右两根最低价，顶分形对称比较最高价；
    包含 K 线不剔除、不合并，直接使用原始高低价。

    多头取严格低于 ``reference_price`` 的已确认底分形中低点最高的一个，
    原始止损为 ``低点 - buffer * atr14``；空头镜像取严格高于参考价的已确认
    顶分形中最高价最低的一个，原始止损为 ``高点 + buffer * atr14``。
    没有合格分形时，多头兜底为 ``reference_price - fallback * atr14``，
    空头镜像为 ``reference_price + fallback * atr14``。

    :return: 对齐 tick 且为正的止损价；``atr14`` 不可用或结果不为正时返回 ``None``
    """
    if not isinstance(window, FeatureWindow):
        raise ValueError(f"window 必须是 FeatureWindow：{window!r}")
    if not isinstance(direction, Direction) or direction not in (
        Direction.LONG,
        Direction.SHORT,
    ):
        raise ValueError(f"direction 必须是 LONG 或 SHORT：{direction!r}")
    reference_price = _require_decimal(
        reference_price, "reference_price", strictly_positive=True
    )
    price_tick = _require_decimal(price_tick, "price_tick", strictly_positive=True)
    atr_buffer_multiple = _require_decimal(
        atr_buffer_multiple, "atr_buffer_multiple", non_negative=True
    )
    fallback_atr_multiple = _require_decimal(
        fallback_atr_multiple, "fallback_atr_multiple", non_negative=True
    )

    atr14 = window.atr14
    if atr14 is None:
        return None
    if not isinstance(atr14, Decimal):
        raise ValueError(f"window.atr14 必须是 Decimal：{atr14!r}")
    if not atr14.is_finite() or atr14 < 0:
        return None

    bars = window.bars
    if direction is Direction.LONG:
        bottom_lows = [
            bars[index].low
            for index in range(1, len(bars) - 1)
            if bars[index].low < bars[index - 1].low
            and bars[index].low < bars[index + 1].low
        ]
        qualifying = [low for low in bottom_lows if low < reference_price]
        if qualifying:
            raw_stop = max(qualifying) - atr_buffer_multiple * atr14
        else:
            raw_stop = reference_price - fallback_atr_multiple * atr14
    else:
        top_highs = [
            bars[index].high
            for index in range(1, len(bars) - 1)
            if bars[index].high > bars[index - 1].high
            and bars[index].high > bars[index + 1].high
        ]
        qualifying = [high for high in top_highs if high > reference_price]
        if qualifying:
            raw_stop = min(qualifying) + atr_buffer_multiple * atr14
        else:
            raw_stop = reference_price + fallback_atr_multiple * atr14

    aligned = _align_stop(raw_stop, price_tick, direction)
    if aligned <= 0:
        return None
    return aligned
