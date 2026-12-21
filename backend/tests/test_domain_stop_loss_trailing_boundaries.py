"""跟踪止损保守取整、严格收紧与不更新边界测试（issue #32）。

只通过公开函数 ``trailing_stop_price`` 验值：候选止损一律朝缓冲变宽方向对齐
tick（多头向下、空头向上），取整不会缩窄止损缓冲；建议价始终满足正数、tick
对齐与严格收紧不变量，取整后等于或弱于当前止损即返回无更新；ATR14 为空、
当次没有新确认合格分形、未达到 1R 以及到成本后取整非正或不再严格收紧时均
不产生更新，不把无效情况伪装成有效止损价。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import ROUND_FLOOR, Decimal

from app.domain.enums import Direction
from app.domain.stop_loss import trailing_stop_price
from app.domain.strategy import Bar, FeatureWindow, LotView

TZ = timezone(timedelta(hours=8))
BASE_TS = datetime(2026, 1, 5, 9, 0, tzinfo=TZ)


def make_bar(
    index: int,
    *,
    high: str | Decimal,
    low: str | Decimal,
) -> Bar:
    high_d = Decimal(high)
    low_d = Decimal(low)
    close = (high_d + low_d) / Decimal("2")
    return Bar(
        ts=BASE_TS + timedelta(minutes=index),
        open=close,
        high=high_d,
        low=low_d,
        close=close,
        volume=Decimal("1000"),
        buyable=True,
        sellable=True,
    )


def make_window(
    *,
    highs: list[str],
    lows: list[str],
    atr14: str | Decimal | None = "1",
) -> FeatureWindow:
    assert len(highs) == len(lows)
    bars = tuple(
        make_bar(index, high=high, low=low)
        for index, (high, low) in enumerate(zip(highs, lows, strict=True))
    )
    atr = None if atr14 is None else Decimal(atr14)
    return FeatureWindow(bars=bars, atr14=atr)


def make_lot(
    *,
    direction: Direction,
    entry_price: str = "100",
    initial_stop: str = "96",
    current_stop: str,
    favorable_extreme: str = "104",
) -> LotView:
    return LotView(
        lot_id=1,
        instrument_key="rb2410.XSGE",
        direction=direction,
        entry_time=BASE_TS,
        entry_price=Decimal(entry_price),
        remaining_qty=10,
        initial_stop=Decimal(initial_stop),
        current_stop=Decimal(current_stop),
        favorable_extreme=Decimal(favorable_extreme),
    )


def assert_valid_update(
    result: Decimal | None,
    *,
    current_stop: str,
    direction: Direction,
    price_tick: Decimal,
) -> None:
    """建议价要么无更新，要么为正、对齐 tick 且严格收紧当前止损。"""
    if result is None:
        return
    current = Decimal(current_stop)
    assert result > 0
    assert (result / price_tick) == (result / price_tick).to_integral_value()
    assert result % price_tick == 0
    if direction is Direction.LONG:
        assert result > current
    else:
        assert result < current


def test_long_candidates_round_down_and_never_narrow_buffer() -> None:
    # 多头底分形低点 151.5、ATR 1 + 缓冲 0.25 => 原始候选 151.25。
    window = make_window(
        highs=["200", "180", "190"],
        lows=["160", "151.5", "160"],
        atr14="1",
    )
    lot = make_lot(
        direction=Direction.LONG,
        current_stop="100",
        favorable_extreme="104",
    )
    raw = Decimal("151.25")
    for tick in ("0.1", "0.5", "1", "3", "7"):
        price_tick = Decimal(tick)
        stop = trailing_stop_price(lot, window, price_tick=price_tick)
        assert stop is not None
        # 向下取整：不低于原始候选到不了，取整只扩大缓冲、不缩窄。
        assert stop <= raw
        assert raw - stop < price_tick
        assert stop % price_tick == 0
        expected = (
            raw / price_tick
        ).to_integral_value(rounding=ROUND_FLOOR) * price_tick
        assert stop == expected
        assert_valid_update(
            stop, current_stop="100", direction=Direction.LONG, price_tick=price_tick
        )


def test_short_candidates_round_up_and_never_narrow_buffer() -> None:
    # 空头顶分形高点 98.5、ATR 1 + 缓冲 0.25 => 原始候选 98.75。
    window = make_window(
        highs=["98", "98.5", "97"],
        lows=["96", "97", "95"],
        atr14="1",
    )
    lot = make_lot(
        direction=Direction.SHORT,
        initial_stop="104",
        current_stop="100",
        favorable_extreme="96",
    )
    raw = Decimal("98.75")
    for tick in ("0.1", "0.5", "1", "3"):
        price_tick = Decimal(tick)
        stop = trailing_stop_price(lot, window, price_tick=price_tick)
        assert stop is not None
        # 向上取整：不会低于原始候选，取整只扩大缓冲、不缩窄。
        assert stop >= raw
        assert stop - raw < price_tick
        assert stop % price_tick == 0
        assert_valid_update(
            stop, current_stop="100", direction=Direction.SHORT, price_tick=price_tick
        )


def test_break_even_alignment_uses_conservative_direction() -> None:
    window = make_window(
        highs=["110", "110", "110"],
        lows=["108", "108", "108"],
        atr14="1",
    )
    # 多头入场价 100.3 不是 tick 0.5 的整数倍：成本价向下对齐为 100.0。
    long_lot = make_lot(
        direction=Direction.LONG,
        entry_price="100.3",
        initial_stop="96",
        current_stop="98",
        favorable_extreme="104.6",
    )
    long_stop = trailing_stop_price(long_lot, window, price_tick=Decimal("0.5"))
    assert long_stop == Decimal("100.0")
    assert long_stop is not None and long_stop <= Decimal("100.3")
    assert_valid_update(
        long_stop, current_stop="98", direction=Direction.LONG, price_tick=Decimal("0.5")
    )

    # 空头镜像：入场价 100.3 向上对齐为 100.5，缓冲只会变宽。
    short_lot = make_lot(
        direction=Direction.SHORT,
        entry_price="100.3",
        initial_stop="104",
        current_stop="103",
        favorable_extreme="96.6",
    )
    short_stop = trailing_stop_price(short_lot, window, price_tick=Decimal("0.5"))
    assert short_stop == Decimal("100.5")
    assert short_stop is not None and short_stop >= Decimal("100.3")
    assert_valid_update(
        short_stop,
        current_stop="103",
        direction=Direction.SHORT,
        price_tick=Decimal("0.5"),
    )


def test_aligned_break_even_unlocks_new_fractal_on_next_decision() -> None:
    tick = Decimal("0.5")

    # 多头入场 100.3 不是 tick 0.5 的整数倍：第一次只能把止损移到向下对齐的
    # 成本价 100.0，不能同时采用当次已确认的更紧分形候选 101.0；环境保存 100.0
    # 后，下一次决策必须以这个已对齐的成本价为阶段边界，继续接受新分形。
    long_window = make_window(
        highs=["110", "108", "109"],
        lows=["102", "101.5", "103"],
        atr14="1",
    )
    long_before_cost = make_lot(
        direction=Direction.LONG,
        entry_price="100.3",
        initial_stop="96",
        current_stop="98",
        favorable_extreme="104.6",
    )
    long_cost = trailing_stop_price(long_before_cost, long_window, price_tick=tick)
    assert long_cost == Decimal("100.0")
    assert long_cost is not None
    assert_valid_update(
        long_cost, current_stop="98", direction=Direction.LONG, price_tick=tick
    )

    long_after_cost = make_lot(
        direction=Direction.LONG,
        entry_price="100.3",
        initial_stop="96",
        current_stop="100.0",
        favorable_extreme="104.6",
    )
    long_trailed = trailing_stop_price(long_after_cost, long_window, price_tick=tick)
    assert long_trailed == Decimal("101.0")
    assert long_trailed is not None
    assert_valid_update(
        long_trailed,
        current_stop="100.0",
        direction=Direction.LONG,
        price_tick=tick,
    )

    # 空头镜像：成本价向上对齐为 100.5；下一轮新确认顶分形候选为 99.0。
    short_window = make_window(
        highs=["98", "98.5", "97"],
        lows=["96", "97", "95"],
        atr14="1",
    )
    short_before_cost = make_lot(
        direction=Direction.SHORT,
        entry_price="100.3",
        initial_stop="104",
        current_stop="103",
        favorable_extreme="96.6",
    )
    short_cost = trailing_stop_price(short_before_cost, short_window, price_tick=tick)
    assert short_cost == Decimal("100.5")
    assert short_cost is not None
    assert_valid_update(
        short_cost, current_stop="103", direction=Direction.SHORT, price_tick=tick
    )

    short_after_cost = make_lot(
        direction=Direction.SHORT,
        entry_price="100.3",
        initial_stop="104",
        current_stop="100.5",
        favorable_extreme="96.6",
    )
    short_trailed = trailing_stop_price(
        short_after_cost, short_window, price_tick=tick
    )
    assert short_trailed == Decimal("99.0")
    assert short_trailed is not None
    assert_valid_update(
        short_trailed,
        current_stop="100.5",
        direction=Direction.SHORT,
        price_tick=tick,
    )


def test_equal_or_weaker_candidate_after_rounding_returns_no_update() -> None:
    long_window = make_window(
        highs=["110", "108", "109"],
        lows=["102", "101.5", "103"],
        atr14="1",
    )
    # 多头候选 101.25 向下对齐 tick 0.5 为 101.0。
    for current_stop, expected in (
        ("100.5", Decimal("101.0")),
        ("101", None),
        ("101.5", None),
        ("102", None),
    ):
        lot = make_lot(
            direction=Direction.LONG,
            current_stop=current_stop,
            favorable_extreme="104",
        )
        result = trailing_stop_price(lot, long_window, price_tick=Decimal("0.5"))
        assert result == expected
        assert_valid_update(
            result,
            current_stop=current_stop,
            direction=Direction.LONG,
            price_tick=Decimal("0.5"),
        )

    short_window = make_window(
        highs=["98", "98.5", "97"],
        lows=["96", "97", "95"],
        atr14="1",
    )
    # 空头候选 98.75 向上对齐 tick 0.5 为 99.0。
    for current_stop, expected in (
        ("99.5", Decimal("99.0")),
        ("99", None),
        ("98.5", None),
    ):
        lot = make_lot(
            direction=Direction.SHORT,
            initial_stop="104",
            current_stop=current_stop,
            favorable_extreme="96",
        )
        result = trailing_stop_price(lot, short_window, price_tick=Decimal("0.5"))
        assert result == expected
        assert_valid_update(
            result,
            current_stop=current_stop,
            direction=Direction.SHORT,
            price_tick=Decimal("0.5"),
        )


def test_break_even_branch_returns_no_update_when_aligned_cost_not_tighter() -> None:
    window = make_window(
        highs=["110", "110", "110"],
        lows=["108", "108", "108"],
        atr14="1",
    )
    # 多头入场 100.4、tick 0.5：对齐成本价 100.0。当前止损 100.0 相等、
    # 100.2 更接近入场价（已是更有利一侧）：均不满足严格收紧。
    for current_stop, expected in (
        ("99.5", Decimal("100.0")),
        ("100.0", None),
        ("100.2", None),
    ):
        lot = make_lot(
            direction=Direction.LONG,
            entry_price="100.4",
            initial_stop="96",
            current_stop=current_stop,
            favorable_extreme="105",
        )
        result = trailing_stop_price(lot, window, price_tick=Decimal("0.5"))
        assert result == expected
        assert_valid_update(
            result,
            current_stop=current_stop,
            direction=Direction.LONG,
            price_tick=Decimal("0.5"),
        )

    # 空头入场 100.4、tick 0.5：对齐成本价 100.5。当前止损 100.5 相等、
    # 100.45 更接近入场价（更有利一侧）：均不满足严格收紧。
    for current_stop, expected in (
        ("100.6", Decimal("100.5")),
        ("100.5", None),
        ("100.45", None),
    ):
        lot = make_lot(
            direction=Direction.SHORT,
            entry_price="100.4",
            initial_stop="104",
            current_stop=current_stop,
            favorable_extreme="96.8",
        )
        result = trailing_stop_price(lot, window, price_tick=Decimal("0.5"))
        assert result == expected
        assert_valid_update(
            result,
            current_stop=current_stop,
            direction=Direction.SHORT,
            price_tick=Decimal("0.5"),
        )


def test_suggested_prices_always_satisfy_invariants_across_inputs() -> None:
    long_window = make_window(
        highs=["110", "108", "109"],
        lows=["102", "101.5", "103"],
        atr14="1",
    )
    short_window = make_window(
        highs=["98", "98.5", "97"],
        lows=["96", "97", "95"],
        atr14="1",
    )
    for current_stop in ("100", "100.25", "100.5", "101", "101.25", "101.5", "102"):
        for tick in ("0.25", "0.5", "1"):
            price_tick = Decimal(tick)
            long_lot = make_lot(
                direction=Direction.LONG,
                current_stop=current_stop,
                favorable_extreme="104",
            )
            assert_valid_update(
                trailing_stop_price(long_lot, long_window, price_tick=price_tick),
                current_stop=current_stop,
                direction=Direction.LONG,
                price_tick=price_tick,
            )

    for current_stop in ("98.5", "98.75", "99", "99.25", "99.5", "100"):
        for tick in ("0.25", "0.5", "1"):
            price_tick = Decimal(tick)
            short_lot = make_lot(
                direction=Direction.SHORT,
                initial_stop="104",
                current_stop=current_stop,
                favorable_extreme="96",
            )
            assert_valid_update(
                trailing_stop_price(short_lot, short_window, price_tick=price_tick),
                current_stop=current_stop,
                direction=Direction.SHORT,
                price_tick=price_tick,
            )


def test_unavailable_atr_returns_no_update_in_every_branch() -> None:
    window_args = {
        "highs": ["110", "108", "109"],
        "lows": ["102", "101.5", "103"],
    }
    lots = (
        # 多头：刚达到 1R 未到成本价的分支。
        make_lot(
            direction=Direction.LONG,
            initial_stop="96",
            current_stop="96",
            favorable_extreme="104",
        ),
        # 多头：已在成本价后的新分形分支。
        make_lot(
            direction=Direction.LONG,
            initial_stop="96",
            current_stop="100",
            favorable_extreme="104",
        ),
        # 空头：刚达到 1R 未到成本价的分支。
        make_lot(
            direction=Direction.SHORT,
            initial_stop="104",
            current_stop="104",
            favorable_extreme="96",
        ),
        # 空头：已在成本价后的新分形分支。
        make_lot(
            direction=Direction.SHORT,
            initial_stop="104",
            current_stop="100",
            favorable_extreme="96",
        ),
    )
    for atr in (None, "NaN", "Infinity", "-1", "-0.01"):
        window = make_window(**window_args, atr14=atr)
        for lot in lots:
            assert (
                trailing_stop_price(lot, window, price_tick=Decimal("0.25")) is None
            )


def test_no_newly_confirmed_fractal_returns_no_update() -> None:
    long_lot = make_lot(
        direction=Direction.LONG,
        current_stop="100",
        favorable_extreme="104",
    )
    short_lot = make_lot(
        direction=Direction.SHORT,
        initial_stop="104",
        current_stop="100",
        favorable_extreme="96",
    )

    # 可见窗口不足三根。
    for highs, lows in (([], []), (["103"], ["101"]), (["104", "103"], ["102", "101"])):
        window = make_window(highs=highs, lows=lows, atr14="1")
        assert trailing_stop_price(long_lot, window, price_tick=Decimal("1")) is None
        assert trailing_stop_price(short_lot, window, price_tick=Decimal("1")) is None

    # 多头：中间根不是严格最低；最后一根最低不能充当中间根。
    for highs, lows in (
        (["104", "103", "104"], ["100", "100", "100"]),
        (["104", "103", "104"], ["101", "102", "101"]),
        (["104", "103", "102"], ["101", "100", "95"]),
    ):
        window = make_window(highs=highs, lows=lows, atr14="1")
        assert trailing_stop_price(long_lot, window, price_tick=Decimal("1")) is None

    # 空头镜像：中间根不是严格最高；最后一根最高不能充当中间根。
    for highs, lows in (
        (["98", "98", "98"], ["96", "96", "96"]),
        (["97", "96", "97"], ["95", "94", "95"]),
        (["97", "98", "102"], ["95", "96", "99"]),
    ):
        window = make_window(highs=highs, lows=lows, atr14="1")
        assert trailing_stop_price(short_lot, window, price_tick=Decimal("1")) is None


def test_below_1r_returns_no_update_even_with_tight_new_fractal() -> None:
    long_window = make_window(
        highs=["110", "108", "109"],
        lows=["102", "101.5", "103"],
        atr14="1",
    )
    # 多头 1R 门限 = 100 + 4 = 104；103.99 未达到，即使当前止损未到成本价
    # 且当次新底分形候选 101.0 可严格收紧，也不产生更新。
    for current_stop in ("96", "100"):
        lot = make_lot(
            direction=Direction.LONG,
            initial_stop="96",
            current_stop=current_stop,
            favorable_extreme="103.99",
        )
        assert trailing_stop_price(lot, long_window, price_tick=Decimal("0.5")) is None

    short_window = make_window(
        highs=["98", "98.5", "97"],
        lows=["96", "97", "95"],
        atr14="1",
    )
    # 空头 1R 门限 = 100 - 4 = 96；96.01 未达到。
    for current_stop in ("104", "100"):
        lot = make_lot(
            direction=Direction.SHORT,
            initial_stop="104",
            current_stop=current_stop,
            favorable_extreme="96.01",
        )
        assert (
            trailing_stop_price(lot, short_window, price_tick=Decimal("0.5")) is None
        )


def test_after_cost_non_positive_rounded_candidate_returns_no_update() -> None:
    # 多头底分形低点 1、ATR 10、缓冲 0.25 => 原始候选 -1.5，非正。
    negative_raw_window = make_window(
        highs=["20", "15", "18"],
        lows=["12", "1", "12"],
        atr14="10",
    )
    long_lot = make_lot(
        direction=Direction.LONG,
        entry_price="10",
        initial_stop="9",
        current_stop="10",
        favorable_extreme="11",
    )
    assert (
        trailing_stop_price(long_lot, negative_raw_window, price_tick=Decimal("0.5"))
        is None
    )

    # 多头原始候选 0.5 为正，但向下对齐 tick 1 后为 0，同样不返回。
    zero_after_rounding_window = make_window(
        highs=["3", "2.5", "2.8"],
        lows=["2", "0.75", "2"],
        atr14="1",
    )
    low_price_lot = make_lot(
        direction=Direction.LONG,
        entry_price="1",
        initial_stop="0.8",
        current_stop="1",
        favorable_extreme="1.3",
    )
    assert (
        trailing_stop_price(
            low_price_lot, zero_after_rounding_window, price_tick=Decimal("1")
        )
        is None
    )


def test_after_cost_non_tightening_after_rounding_returns_no_update() -> None:
    # 多头原始候选 101.275 严格高于当前止损 101，但向下对齐 tick 1 后
    # 等于当前止损：不收紧即无更新。
    long_window = make_window(
        highs=["110", "108", "109"],
        lows=["103", "101.4", "104"],
        atr14="0.5",
    )
    long_lot = make_lot(
        direction=Direction.LONG,
        current_stop="101",
        favorable_extreme="104",
    )
    assert trailing_stop_price(long_lot, long_window, price_tick=Decimal("1")) is None

    # 空头原始候选 98.7 严格低于当前止损 99，但向上对齐 tick 1 后
    # 等于当前止损：不收紧即无更新。
    short_equal_window = make_window(
        highs=["98", "98.5", "97"],
        lows=["96", "97", "95"],
        atr14="0.8",
    )
    short_lot = make_lot(
        direction=Direction.SHORT,
        initial_stop="104",
        current_stop="99",
        favorable_extreme="96",
    )
    assert (
        trailing_stop_price(short_lot, short_equal_window, price_tick=Decimal("1"))
        is None
    )

    # 空头原始候选 98.75 严格低于当前止损 100，但向上对齐 tick 7 后为
    # 105，反而弱于当前止损：无更新而不是放宽。
    short_weaker_window = make_window(
        highs=["98", "98.5", "97"],
        lows=["96", "97", "95"],
        atr14="1",
    )
    short_at_cost = make_lot(
        direction=Direction.SHORT,
        initial_stop="104",
        current_stop="100",
        favorable_extreme="96",
    )
    assert (
        trailing_stop_price(short_at_cost, short_weaker_window, price_tick=Decimal("7"))
        is None
    )
