"""公开的止损纯函数 helper：策略显式调用，环境不推导止损。

初始止损（:func:`initial_stop_price`）只读取传入的 :class:`FeatureWindow`：
在窗口内已确认的严格三根分形中寻找决策参考价保护侧最近的一个，按显式参数
叠加 ATR14 缓冲并用保守方向对齐 ``price_tick``；窗口内没有合格分形时按
显式倍数用 ATR14 兜底。参考价上的等值分形与缺少左/右邻（含最后一根右侧尚未
确认）的边界根都不合格；ATR14 不可用（空、非有限或负值）或取整后不为正时返回
``None``，绝不从截断窗口重算 ATR 或用其他默认值替代。函数只依赖传入输入，
不读取环境状态、墙钟或随机数。

跟踪止损（:func:`trailing_stop_price`）消费批次视图（有利极值、实际入场价、
不可变初始止损与当前止损）、最新特征窗口及显式参数：初始风险 ``R`` 按
``|entry_price - initial_stop|`` 计算；有利极值曾达到 1R 且当前止损尚未达到
按保守方向对齐 tick 的成本价时，本次只建议把止损移到该对齐成本价，不叠加
当次新确认分形；当前止损已在同一对齐成本价或更有利一侧时，只检查最新一根
已收盘 bar 确认的中间根分形（可见窗口至少三根）并按当次 ATR14 计算候选价，
取整后必须严格收紧且为正才返回，旧分形不回头补用。候选价一律向扩大止损缓冲的
方向对齐 tick（多头向下、空头向上），取整后等于或弱于当前止损即返回 ``None``，
绝不返回未对齐、非正或放宽的价格。ATR14 不可用或未达到 1R 时返回 ``None``。
"""

from __future__ import annotations

from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from app.domain.enums import Direction
from app.domain.strategy import FeatureWindow, LotView

__all__ = [
    "DEFAULT_ATR_BUFFER_MULTIPLE",
    "DEFAULT_FALLBACK_ATR_MULTIPLE",
    "initial_stop_price",
    "trailing_stop_price",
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


def trailing_stop_price(
    lot: LotView,
    window: FeatureWindow,
    *,
    price_tick: Decimal,
    atr_buffer_multiple: Decimal = DEFAULT_ATR_BUFFER_MULTIPLE,
) -> Decimal | None:
    """按批次视图与最新特征窗口计算跟踪止损建议价。

    初始风险 ``R = |entry_price - initial_stop|``，只由不可变初始止损决定，
    部分平仓（``remaining_qty`` 变化）不改变入场价、``R`` 或 ``favorable_extreme``。

    - 多头 ``favorable_extreme >= entry_price + R``、空头
      ``favorable_extreme <= entry_price - R`` 视为曾达到 1R；未达到 1R 不产生更新。
    - 达到 1R 且当前止损尚未达到按保守方向对齐 tick 的成本价（多头低于 / 空头
      高于该价）时，本次只返回该对齐成本价，不叠加当次新确认分形。
    - 当前止损已在同一对齐成本价或更有利一侧时，只检查当前决策刚确认的分形
      （窗口最后三根，中间根为倒数第二根）：多头底分形低点减缓冲、空头顶分形
      高点加缓冲，用当次 ``window.atr14`` 计算并保守对齐 tick（多头向下、空头
      向上），仅严格收紧且为正才返回；取整后等于或弱于当前止损同样无更新。

    :return: 对齐 tick 且严格收紧的止损建议价；无更新或 ATR14 不可用时返回 ``None``
    """
    if not isinstance(lot, LotView):
        raise ValueError(f"lot 必须是 LotView：{lot!r}")
    if not isinstance(window, FeatureWindow):
        raise ValueError(f"window 必须是 FeatureWindow：{window!r}")
    direction = lot.direction
    if not isinstance(direction, Direction) or direction not in (
        Direction.LONG,
        Direction.SHORT,
    ):
        raise ValueError(f"direction 必须是 LONG 或 SHORT：{direction!r}")
    price_tick = _require_decimal(price_tick, "price_tick", strictly_positive=True)
    atr_buffer_multiple = _require_decimal(
        atr_buffer_multiple, "atr_buffer_multiple", non_negative=True
    )
    entry_price = _require_decimal(
        lot.entry_price, "entry_price", strictly_positive=True
    )
    initial_stop = _require_decimal(
        lot.initial_stop, "initial_stop", strictly_positive=True
    )
    current_stop = _require_decimal(
        lot.current_stop, "current_stop", strictly_positive=True
    )
    favorable_extreme = _require_decimal(
        lot.favorable_extreme, "favorable_extreme", strictly_positive=True
    )

    atr14 = window.atr14
    if atr14 is None:
        return None
    if not isinstance(atr14, Decimal):
        raise ValueError(f"window.atr14 必须是 Decimal：{atr14!r}")
    if not atr14.is_finite() or atr14 < 0:
        return None

    initial_risk = abs(entry_price - initial_stop)
    if initial_risk <= 0:
        raise ValueError(
            f"entry_price 与 initial_stop 不能相等：{entry_price!r} / {initial_stop!r}"
        )

    if direction is Direction.LONG:
        reached_1r = favorable_extreme >= entry_price + initial_risk
    else:
        reached_1r = favorable_extreme <= entry_price - initial_risk

    if not reached_1r:
        return None

    # 阶段边界必须与实际发回环境的止损价使用同一个对齐值。否则入场价不是 tick
    # 整数倍时，保存对齐成本价后仍会被判为“未到成本”，永久卡在保本分支。
    break_even_stop = _align_stop(entry_price, price_tick, direction)
    if break_even_stop <= 0:
        return None
    if direction is Direction.LONG:
        at_or_better_cost = current_stop >= break_even_stop
    else:
        at_or_better_cost = current_stop <= break_even_stop

    if not at_or_better_cost:
        if _is_strictly_tighter(break_even_stop, current_stop, direction):
            return break_even_stop
        return None

    bars = window.bars
    if len(bars) < 3:
        return None
    left, middle, right = bars[-3], bars[-2], bars[-1]
    if direction is Direction.LONG:
        if not (middle.low < left.low and middle.low < right.low):
            return None
        raw_stop = middle.low - atr_buffer_multiple * atr14
    else:
        if not (middle.high > left.high and middle.high > right.high):
            return None
        raw_stop = middle.high + atr_buffer_multiple * atr14

    candidate = _align_stop(raw_stop, price_tick, direction)
    if candidate <= 0:
        return None
    if not _is_strictly_tighter(candidate, current_stop, direction):
        return None
    return candidate


def _is_strictly_tighter(
    candidate: Decimal, current_stop: Decimal, direction: Direction
) -> bool:
    """候选止损是否严格收紧：多头更高、空头更低。"""
    if direction is Direction.LONG:
        return candidate > current_stop
    return candidate < current_stop
