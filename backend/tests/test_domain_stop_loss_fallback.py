"""初始止损 2×ATR 兜底与无值边界测试（issue #29）。

只通过公开函数 ``initial_stop_price`` 验值：窗口内没有严格位于参考价保护侧的
已确认分形时多头按参考价减 2 倍 ATR14、空头镜像加 2 倍并保守对齐 tick；
ATR14 不可用时直接返回无值而不从截断窗口重算或套用默认值；对齐后不为正的
结果不产生可开仓建议；参考价上的等值与窗口边界的未确认分形都只能走兜底。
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
) -> Bar:
    high_d = dec(high)
    low_d = dec(low)
    close_d = (high_d + low_d) / Decimal("2")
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


def test_fallback_uses_two_atr_multiple_for_both_directions() -> None:
    # 单调序列没有已确认分形；该序列的底/顶分形均不在参考价保护侧：
    # 底分形 98 不低于多头参考价 97.5，顶分形 102 不高于空头参考价 103。
    monotonic = make_window(
        highs=["99", "100", "101"],
        lows=["97", "98", "99"],
        atr14="1.3",
    )
    wrong_side = make_window(
        highs=["101", "102", "101"],
        lows=["99", "98", "99"],
        atr14="1.3",
    )

    for window, long_ref, short_ref, expected_long, expected_short in (
        # 100 - 2.6 = 97.4 → 向下对齐 0.5 得 97.0；100 + 2.6 = 102.6 → 103.0。
        (monotonic, "100", "100", "97.0", "103.0"),
        # 97.5 - 2.6 = 94.9 → 94.5；103 + 2.6 = 105.6 → 106.0。
        (wrong_side, "97.5", "103", "94.5", "106.0"),
    ):
        long_stop = initial_stop_price(
            window,
            direction=Direction.LONG,
            reference_price=Decimal(long_ref),
            price_tick=Decimal("0.5"),
        )
        short_stop = initial_stop_price(
            window,
            direction=Direction.SHORT,
            reference_price=Decimal(short_ref),
            price_tick=Decimal("0.5"),
        )
        assert long_stop == Decimal(expected_long)
        assert short_stop == Decimal(expected_short)


def test_fallback_rounds_conservatively_on_tick() -> None:
    # 多头 100 - 2 * 0.9 = 98.2 → 向下 98；空头 100 + 1.8 = 101.8 → 向上 102。
    window = make_window(highs=["101", "102", "103"], lows=["99", "100", "101"], atr14="0.9")

    long_stop = initial_stop_price(
        window,
        direction=Direction.LONG,
        reference_price=Decimal("100"),
        price_tick=Decimal("1"),
    )
    short_stop = initial_stop_price(
        window,
        direction=Direction.SHORT,
        reference_price=Decimal("100"),
        price_tick=Decimal("1"),
    )

    assert long_stop == Decimal("98")
    assert short_stop == Decimal("102")


def test_fallback_result_still_must_be_positive() -> None:
    # 多头兜底 1 - 2 * 2 = -3 → 向下对齐仍为负，不产生可开仓建议。
    window = make_window(highs=["2", "3", "4"], lows=["1", "2", "3"], atr14="2")
    assert (
        initial_stop_price(
            window,
            direction=Direction.LONG,
            reference_price=Decimal("1"),
            price_tick=Decimal("1"),
        )
        is None
    )
    # 正数但不足一个 tick：0.8 - 2 * 0.3 = 0.2 → 向下对齐 tick 1 得 0。
    small = make_window(highs=["1.2", "1.3", "1.4"], lows=["0.8", "0.9", "1.0"], atr14="0.3")
    assert (
        initial_stop_price(
            small,
            direction=Direction.LONG,
            reference_price=Decimal("0.8"),
            price_tick=Decimal("1"),
        )
        is None
    )
    # 分形分支同样校验非正：0.5 - 0.25 * 2 = 0 → 对齐 tick 1 得 0。
    fractal = make_window(
        highs=["0.9", "0.6", "0.9"],
        lows=["0.8", "0.5", "0.8"],
        atr14="2",
    )
    assert (
        initial_stop_price(
            fractal,
            direction=Direction.LONG,
            reference_price=Decimal("0.7"),
            price_tick=Decimal("1"),
        )
        is None
    )


def test_short_mirror_never_produces_non_positive_stop() -> None:
    # 空头兜底与分形原始价均为正数；负 ATR 视为不可用，返回无值而不是非正止损。
    fallback = make_window(highs=["101", "102", "103"], lows=["99", "100", "101"])
    fractal = make_window(highs=["101", "102.5", "101"], lows=["99", "100", "99"])
    for window in (fallback, fractal):
        assert (
            initial_stop_price(
                window,
                direction=Direction.SHORT,
                reference_price=Decimal("100"),
                price_tick=Decimal("1"),
            )
            is not None
        )
        negative_atr = FeatureWindow(bars=window.bars, atr14=Decimal("-1"))
        assert (
            initial_stop_price(
                negative_atr,
                direction=Direction.SHORT,
                reference_price=Decimal("100"),
                price_tick=Decimal("1"),
            )
            is None
        )


def test_atr_unavailable_returns_none_without_recomputing_from_bars() -> None:
    # 即使可见窗口足够长、原始高低价可算出某种波动，也不得在 atr14 为空时替代重算。
    many_bars = make_window(
        highs=[str(100 + index) for index in range(20)],
        lows=[str(98 + index) for index in range(20)],
        atr14=None,
    )
    for direction in (Direction.LONG, Direction.SHORT):
        assert (
            initial_stop_price(
                many_bars,
                direction=direction,
                reference_price=Decimal("118"),
                price_tick=Decimal("1"),
            )
            is None
        )

    non_finite = FeatureWindow(bars=many_bars.bars, atr14=Decimal("Infinity"))
    assert (
        initial_stop_price(
            non_finite,
            direction=Direction.LONG,
            reference_price=Decimal("118"),
            price_tick=Decimal("1"),
        )
        is None
    )


def test_helper_uses_passed_atr_scalar_not_a_default() -> None:
    # 同一窗口、不同显式 atr14 得到各自对应的兜底结果，证明只消费传入标量。
    bars = make_window(highs=["99", "100", "101"], lows=["97", "98", "99"]).bars
    low_atr = FeatureWindow(bars=bars, atr14=Decimal("0.5"))
    high_atr = FeatureWindow(bars=bars, atr14=Decimal("3"))

    low_stop = initial_stop_price(
        low_atr,
        direction=Direction.LONG,
        reference_price=Decimal("100"),
        price_tick=Decimal("1"),
    )
    high_stop = initial_stop_price(
        high_atr,
        direction=Direction.LONG,
        reference_price=Decimal("100"),
        price_tick=Decimal("1"),
    )

    assert low_stop == Decimal("99")
    assert high_stop == Decimal("94")


def test_boundary_fractals_are_ineligible_and_fall_back_to_atr() -> None:
    reference = Decimal("100.5")
    tick = Decimal("1")

    # 最后一根看似最低但没有右侧确认，不合格；兜底 100.5 - 2 = 98.5 → 98。
    no_right = make_window(lows=["99", "100", "97"], atr14="1")
    assert (
        initial_stop_price(
            no_right,
            direction=Direction.LONG,
            reference_price=reference,
            price_tick=tick,
        )
        == Decimal("98")
    )

    # 第一根缺少左邻，不合格；同样兜底。
    no_left = make_window(lows=["97", "100", "99"], atr14="1")
    assert (
        initial_stop_price(
            no_left,
            direction=Direction.LONG,
            reference_price=reference,
            price_tick=tick,
        )
        == Decimal("98")
    )

    # 只有两根时任何中间根都不存在；空窗口也只能走兜底。
    two_bars = make_window(lows=["100", "97"], atr14="1")
    empty = FeatureWindow(bars=(), atr14=Decimal("1"))
    for window in (two_bars, empty):
        assert (
            initial_stop_price(
                window,
                direction=Direction.LONG,
                reference_price=reference,
                price_tick=tick,
            )
            == Decimal("98")
        )

    # 三根窗口中中间根同时有左邻与右邻，是已确认分形：97 - 0.25 = 96.75 → 96。
    confirmed = make_window(lows=["99", "97", "100"], atr14="1")
    assert (
        initial_stop_price(
            confirmed,
            direction=Direction.LONG,
            reference_price=reference,
            price_tick=tick,
        )
        == Decimal("96")
    )

    # 边界分形不合格且 ATR 为空时返回无值。
    assert (
        initial_stop_price(
            FeatureWindow(bars=no_right.bars, atr14=None),
            direction=Direction.LONG,
            reference_price=reference,
            price_tick=tick,
        )
        is None
    )


@pytest.mark.parametrize(
    ("direction", "reference", "lows", "highs"),
    [
        (Direction.LONG, "98", ["99", "98", "99"], None),
        (Direction.SHORT, "102", None, ["101", "102", "101"]),
    ],
)
def test_fractal_equal_to_reference_falls_back(
    direction: Direction,
    reference: str,
    lows: list[str] | None,
    highs: list[str] | None,
) -> None:
    window = make_window(lows=lows, highs=highs, atr14="1")
    stop = initial_stop_price(
        window,
        direction=direction,
        reference_price=Decimal(reference),
        price_tick=Decimal("1"),
    )
    if direction is Direction.LONG:
        assert stop == Decimal("96")
    else:
        assert stop == Decimal("104")
