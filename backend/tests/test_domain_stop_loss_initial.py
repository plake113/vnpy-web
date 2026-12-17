"""初始止损纯函数 helper 测试（issue #28）。

只通过公开函数 ``initial_stop_price`` 验值：确认的严格三根分形、保护侧最近分形、
保守 tick 取整、空头镜像、ATR 兜底与无值边界；不依赖环境状态或私有实现。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.domain.enums import Direction
from app.domain.stop_loss import initial_stop_price
from app.domain.strategy import Bar, FeatureWindow

TZ = timezone(timedelta(hours=8))
BASE_TS = datetime(2026, 1, 5, 9, 0, tzinfo=TZ)


def dec(value: str | Decimal) -> Decimal:
    return value if isinstance(value, Decimal) else Decimal(value)


def make_bar(
    index: int,
    *,
    high: str | Decimal,
    low: str | Decimal,
    close: str | Decimal | None = None,
) -> Bar:
    high_d = dec(high)
    low_d = dec(low)
    close_d = dec(close) if close is not None else (high_d + low_d) / Decimal("2")
    return Bar(
        ts=BASE_TS + timedelta(minutes=index),
        open=close_d,
        high=high_d,
        low=low_d,
        close=close_d,
        volume=Decimal("1000"),
        buyable=True,
        sellable=True,
    )


def make_window(
    *,
    highs: list[str] | None = None,
    lows: list[str] | None = None,
    atr14: str | Decimal | None = "1",
) -> FeatureWindow:
    if highs is None and lows is None:
        lows = ["100"]
    if highs is None:
        assert lows is not None
        highs = [str(dec(low) + Decimal("2")) for low in lows]
    if lows is None:
        lows = [str(dec(high) - Decimal("2")) for high in highs]
    assert len(highs) == len(lows)
    bars = tuple(
        make_bar(index, high=high, low=low)
        for index, (high, low) in enumerate(zip(highs, lows, strict=True))
    )
    atr = None if atr14 is None else dec(atr14)
    return FeatureWindow(bars=bars, atr14=atr)


def test_long_uses_nearest_confirmed_bottom_fractal_and_rounds_down() -> None:
    # 两个已确认底分形：98.1 与 97；参考价 99.5 上方均严格低于参考价，
    # 取离参考价最近的 98.1 → 98.1 - 0.25 * 2 = 97.6，tick 0.5 向下取整 97.5。
    window = make_window(lows=["100", "98.1", "100.2", "97", "99.4"], atr14="2")

    stop = initial_stop_price(
        window,
        direction=Direction.LONG,
        reference_price=Decimal("99.5"),
        price_tick=Decimal("0.5"),
    )

    assert stop == Decimal("97.5")


def test_short_uses_nearest_confirmed_top_fractal_and_rounds_up() -> None:
    # 两个已确认顶分形：101.8 与 103；参考价 100.5 上方均严格高于参考价，
    # 取离参考价最近的 101.8 → 101.8 + 0.25 * 2 = 102.3，tick 0.5 向上取整 102.5。
    window = make_window(
        highs=["100", "101.8", "100.2", "103", "101"],
        atr14="2",
    )

    stop = initial_stop_price(
        window,
        direction=Direction.SHORT,
        reference_price=Decimal("100.5"),
        price_tick=Decimal("0.5"),
    )

    assert stop == Decimal("102.5")


def test_fractal_requires_strict_inequality_for_low_and_high() -> None:
    # 中间根最低价等于左邻或右邻时不是底分形；只有 95 的严格底分形可选。
    long_window = make_window(
        highs=["101", "100", "100", "101", "102", "97", "102"],
        lows=["99", "98", "98", "99", "100", "95", "100"],
        atr14="1",
    )
    long_stop = initial_stop_price(
        long_window,
        direction=Direction.LONG,
        reference_price=Decimal("100"),
        price_tick=Decimal("1"),
    )
    # 95 - 0.25 = 94.75 → 向下对齐 94；若错误接受同价 98 会得到 97。
    assert long_stop == Decimal("94")

    # 顶分形镜像：中间根最高价必须严格高于左右两根；只有 105 可选。
    short_window = make_window(
        highs=["101", "102", "102", "101", "100", "105", "100"],
        lows=["99", "100", "100", "99", "98", "103", "98"],
        atr14="1",
    )
    short_stop = initial_stop_price(
        short_window,
        direction=Direction.SHORT,
        reference_price=Decimal("100"),
        price_tick=Decimal("1"),
    )
    # 105 + 0.25 = 105.25 → 向上对齐 106；若错误接受同价 102 会得到 103。
    assert short_stop == Decimal("106")


def test_inclusive_candles_are_not_filtered_and_use_raw_high_low() -> None:
    # 中间根同时包含左右邻的部分区间，但原始最低价 97 严格低于 98 / 99，
    # 仍是有效底分形，不因包含关系被剔除或合并。
    window = make_window(
        highs=["102", "104", "103"],
        lows=["98", "97", "99"],
        atr14="1",
    )

    stop = initial_stop_price(
        window,
        direction=Direction.LONG,
        reference_price=Decimal("100"),
        price_tick=Decimal("1"),
    )

    # 97 - 0.25 = 96.75 → 向下对齐 96。
    assert stop == Decimal("96")


def test_fractal_confirmation_uses_visible_window_boundaries() -> None:
    # 中间根为倒数第二根，由最后一根右侧确认，合格。
    confirmed = make_window(lows=["99", "97", "100"], atr14="1")
    stop = initial_stop_price(
        confirmed,
        direction=Direction.LONG,
        reference_price=Decimal("100.5"),
        price_tick=Decimal("1"),
    )
    assert stop == Decimal("96")

    # 最后一根最低 97 看似最低，但没有右侧 bar，不能作为分形；
    # 无合格分形走兜底 100.5 - 2 * 1 = 98.5 → 向下对齐 98。
    last_bar_candidate = make_window(lows=["99", "100", "97"], atr14="1")
    stop_last = initial_stop_price(
        last_bar_candidate,
        direction=Direction.LONG,
        reference_price=Decimal("100.5"),
        price_tick=Decimal("1"),
    )
    assert stop_last == Decimal("98")

    # 第一根缺少左邻，不能作为分形；无合格分形走同一兜底。
    first_bar_candidate = make_window(lows=["97", "100", "99"], atr14="1")
    stop_first = initial_stop_price(
        first_bar_candidate,
        direction=Direction.LONG,
        reference_price=Decimal("100.5"),
        price_tick=Decimal("1"),
    )
    assert stop_first == Decimal("98")

    # 只有两根时任何一根都无法同时具备左右邻，同样兜底。
    two_bars = make_window(lows=["100", "97"], atr14="1")
    stop_two = initial_stop_price(
        two_bars,
        direction=Direction.LONG,
        reference_price=Decimal("100.5"),
        price_tick=Decimal("1"),
    )
    assert stop_two == Decimal("98")


def test_fractal_must_be_strictly_on_protective_side_of_reference() -> None:
    # 底分形低点正好等于参考价不满足“严格低于”，走兜底 98 - 2 = 96。
    long_window = make_window(lows=["99", "98", "99", "97"], atr14="1")
    long_stop = initial_stop_price(
        long_window,
        direction=Direction.LONG,
        reference_price=Decimal("98"),
        price_tick=Decimal("1"),
    )
    assert long_stop == Decimal("96")

    # 顶分形高点正好等于参考价不满足“严格高于”，走兜底 102 + 2 = 104。
    short_window = make_window(
        highs=["101", "102", "101", "103"],
        atr14="1",
    )
    short_stop = initial_stop_price(
        short_window,
        direction=Direction.SHORT,
        reference_price=Decimal("102"),
        price_tick=Decimal("1"),
    )
    assert short_stop == Decimal("104")


def test_rounding_never_narrows_buffer() -> None:
    # 多头原始 97.45 向下取到 97（不会抬到 98）；空头原始 102.55 向上取到 103。
    long_window = make_window(lows=["99", "97.7", "99"], atr14="1")
    long_stop = initial_stop_price(
        long_window,
        direction=Direction.LONG,
        reference_price=Decimal("100"),
        price_tick=Decimal("1"),
    )
    assert long_stop == Decimal("97")

    short_window = make_window(highs=["101", "102.3", "101"], atr14="1")
    short_stop = initial_stop_price(
        short_window,
        direction=Direction.SHORT,
        reference_price=Decimal("100"),
        price_tick=Decimal("1"),
    )
    assert short_stop == Decimal("103")


def test_fallback_uses_atr_multiple_when_no_qualifying_fractal() -> None:
    # 单调序列没有已确认分形；多空各自用参考价 ± 2 * ATR 并保守取整。
    window = make_window(
        highs=["99", "100", "101"],
        lows=["97", "98", "99"],
        atr14="1.3",
    )

    long_stop = initial_stop_price(
        window,
        direction=Direction.LONG,
        reference_price=Decimal("100"),
        price_tick=Decimal("0.5"),
    )
    short_stop = initial_stop_price(
        window,
        direction=Direction.SHORT,
        reference_price=Decimal("100"),
        price_tick=Decimal("0.5"),
    )

    # 100 - 2.6 = 97.4 → 97.0；100 + 2.6 = 102.6 → 103.0。
    assert long_stop == Decimal("97.0")
    assert short_stop == Decimal("103.0")


def test_explicit_rule_parameters_override_defaults() -> None:
    window = make_window(lows=["99", "98", "99"], atr14="2")

    default_stop = initial_stop_price(
        window,
        direction=Direction.LONG,
        reference_price=Decimal("100"),
        price_tick=Decimal("1"),
    )
    custom_stop = initial_stop_price(
        window,
        direction=Direction.LONG,
        reference_price=Decimal("100"),
        price_tick=Decimal("1"),
        atr_buffer_multiple=Decimal("1"),
    )
    custom_fallback_stop = initial_stop_price(
        make_window(lows=["97", "98", "99"], atr14="2"),
        direction=Direction.LONG,
        reference_price=Decimal("100"),
        price_tick=Decimal("1"),
        fallback_atr_multiple=Decimal("3"),
    )

    # 默认 98 - 0.25 * 2 = 97.5 → 97；缓冲 1 倍 → 98 - 2 = 96。
    assert default_stop == Decimal("97")
    assert custom_stop == Decimal("96")
    # 无分形兜底 100 - 3 * 2 = 94。
    assert custom_fallback_stop == Decimal("94")


def test_atr_unavailable_returns_none() -> None:
    window = make_window(lows=["99", "98", "99"], atr14=None)

    assert (
        initial_stop_price(
            window,
            direction=Direction.LONG,
            reference_price=Decimal("100"),
            price_tick=Decimal("1"),
        )
        is None
    )

    non_finite = FeatureWindow(bars=window.bars, atr14=Decimal("NaN"))
    assert (
        initial_stop_price(
            non_finite,
            direction=Direction.SHORT,
            reference_price=Decimal("100"),
            price_tick=Decimal("1"),
        )
        is None
    )


def test_non_positive_aligned_stop_returns_none() -> None:
    # 分形低点 0.5，原始 0.5 - 0.25 * 0.5 = 0.375，向下对齐 tick 1 得 0。
    window = make_window(
        highs=["0.9", "0.6", "0.9"],
        lows=["0.8", "0.5", "0.8"],
        atr14="0.5",
    )

    assert (
        initial_stop_price(
            window,
            direction=Direction.LONG,
            reference_price=Decimal("0.7"),
            price_tick=Decimal("1"),
        )
        is None
    )


def test_helper_is_deterministic_and_validates_inputs() -> None:
    window = make_window(lows=["99", "98", "99"], atr14="1")
    first = initial_stop_price(
        window,
        direction=Direction.LONG,
        reference_price=Decimal("100"),
        price_tick=Decimal("0.25"),
    )
    second = initial_stop_price(
        window,
        direction=Direction.LONG,
        reference_price=Decimal("100"),
        price_tick=Decimal("0.25"),
    )
    assert first == second == Decimal("97.75")
    assert first is not None
    assert first % Decimal("0.25") == 0

    with pytest.raises(ValueError, match="LONG 或 SHORT"):
        initial_stop_price(
            window,
            direction=Direction.NET,
            reference_price=Decimal("100"),
            price_tick=Decimal("1"),
        )
    with pytest.raises(ValueError, match="price_tick"):
        initial_stop_price(
            window,
            direction=Direction.LONG,
            reference_price=Decimal("100"),
            price_tick=Decimal("0"),
        )
    with pytest.raises(ValueError, match="reference_price"):
        initial_stop_price(
            window,
            direction=Direction.LONG,
            reference_price=0,  # type: ignore[arg-type]
            price_tick=Decimal("1"),
        )
