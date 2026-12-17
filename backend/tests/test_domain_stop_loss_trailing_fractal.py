"""跟踪止损到成本后只取当次新确认分形测试（issue #31）。

只通过公开函数 ``trailing_stop_price`` 验值：当前止损已在成本价或更有利一侧后，
只检查最新一根已收盘 bar 确认的中间根分形（倒数第二根）且需要左右三根可见；
多头取底分形低点减 0.25 倍当次 ATR14 向下对齐 tick，空头镜像取顶分形高点加
缓冲向上对齐 tick；候选价必须严格收紧当前止损才更新，旧分形不回头补用，
同次仍处于刚达到 1R 分支时不叠加当次新确认分形。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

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


def test_long_after_cost_uses_newly_confirmed_bottom_fractal_and_rounds_down() -> None:
    # 中间根（倒数第二根）低点 101.5 严格低于左右 102 / 103，是当次新确认底分形。
    # 原始止损 = 101.5 - 0.25 * 1 = 101.25，tick 0.5 向下取整为 101.0。
    # 高点互相包含（108 低于左邻 110）不影响按原始最低价判定底分形。
    window = make_window(
        highs=["110", "108", "109"],
        lows=["102", "101.5", "103"],
        atr14="1",
    )
    lot = make_lot(
        direction=Direction.LONG,
        current_stop="100",
        favorable_extreme="104",
    )

    assert (
        trailing_stop_price(lot, window, price_tick=Decimal("0.5"))
        == Decimal("101.0")
    )


def test_short_after_cost_uses_newly_confirmed_top_fractal_and_rounds_up() -> None:
    # 空头镜像：中间根高点 98.5 严格高于左右 98 / 97，是当次新确认顶分形。
    # 原始止损 = 98.5 + 0.25 * 1 = 98.75，tick 0.5 向上取整为 99.0。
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

    assert (
        trailing_stop_price(lot, window, price_tick=Decimal("0.5"))
        == Decimal("99.0")
    )


def test_after_cost_uses_current_decision_atr_not_entry_frozen_atr() -> None:
    # 同一窗口与批次，只改变当次 atr14：多头候选价随当次 ATR14 变化。
    # 中间底分形低点 101：atr 1 -> 100.75；atr 2 -> 100.5；atr 4 -> 100.0 不收紧。
    long_lot = make_lot(
        direction=Direction.LONG,
        current_stop="100",
        favorable_extreme="104",
    )
    long_window_args = {
        "highs": ["107", "106", "108"],
        "lows": ["103", "101", "104"],
    }
    assert (
        trailing_stop_price(
            long_lot,
            make_window(**long_window_args, atr14="1"),
            price_tick=Decimal("0.25"),
        )
        == Decimal("100.75")
    )
    assert (
        trailing_stop_price(
            long_lot,
            make_window(**long_window_args, atr14="2"),
            price_tick=Decimal("0.25"),
        )
        == Decimal("100.5")
    )
    assert (
        trailing_stop_price(
            long_lot,
            make_window(**long_window_args, atr14="4"),
            price_tick=Decimal("0.25"),
        )
        is None
    )

    # 空头镜像：中间顶分形高点 99：atr 1 -> 99.25；atr 4 -> 100.0 不收紧。
    short_lot = make_lot(
        direction=Direction.SHORT,
        initial_stop="104",
        current_stop="100",
        favorable_extreme="96",
    )
    short_window_args = {
        "highs": ["97", "99", "96"],
        "lows": ["95", "97", "94"],
    }
    assert (
        trailing_stop_price(
            short_lot,
            make_window(**short_window_args, atr14="1"),
            price_tick=Decimal("0.25"),
        )
        == Decimal("99.25")
    )
    assert (
        trailing_stop_price(
            short_lot,
            make_window(**short_window_args, atr14="4"),
            price_tick=Decimal("0.25"),
        )
        is None
    )


def test_new_fractal_requires_three_visible_bars_and_strict_inequality() -> None:
    lot = make_lot(
        direction=Direction.LONG,
        current_stop="100",
        favorable_extreme="104",
    )
    tick = Decimal("0.5")

    # 可见窗口不足三根时无法形成左右三根的已确认分形。
    for highs, lows in (
        ([], []),
        (["103"], ["101"]),
        (["104", "103"], ["102", "101"]),
    ):
        window = make_window(highs=highs, lows=lows, atr14="1")
        assert trailing_stop_price(lot, window, price_tick=tick) is None

    # 最后一根是最低点也不能充当中间根：它缺少右侧确认。
    last_bar_cannot_confirm = make_window(
        highs=["104", "103", "102"],
        lows=["101", "100", "95"],
        atr14="1",
    )
    assert trailing_stop_price(lot, last_bar_cannot_confirm, price_tick=tick) is None

    # 中间根最低价等于左邻或右邻都不满足严格不等式。
    equal_left = make_window(
        highs=["104", "103", "104"],
        lows=["100", "100", "101"],
        atr14="1",
    )
    equal_right = make_window(
        highs=["104", "103", "104"],
        lows=["101", "100", "100"],
        atr14="1",
    )
    assert trailing_stop_price(lot, equal_left, price_tick=tick) is None
    assert trailing_stop_price(lot, equal_right, price_tick=tick) is None

    # 三根完整且中间根严格最低时成立；中间根高点不高于左邻也照常按最低价识别。
    confirmed = make_window(
        highs=["110", "108", "109"],
        lows=["102", "101.5", "103"],
        atr14="1",
    )
    assert trailing_stop_price(lot, confirmed, price_tick=tick) == Decimal("101.0")


def test_older_fractal_is_never_reclaimed() -> None:
    lot = make_lot(
        direction=Direction.LONG,
        current_stop="100",
        favorable_extreme="104",
    )

    # 五根窗口：index 1 是以前确认的旧底分形（低点 105，若回收将给出 104.5），
    # index 3 是当次新确认底分形（低点 103 -> 102.75 -> 向下对齐 102.5）。
    # 只能采用当次新确认的 102.5，不能回头补用更“高”的旧分形。
    window = make_window(
        highs=["107", "106", "107", "105", "106"],
        lows=["106", "105", "106", "103", "104"],
        atr14="1",
    )
    assert (
        trailing_stop_price(lot, window, price_tick=Decimal("0.5"))
        == Decimal("102.5")
    )

    # 四根窗口里只有上一决策已确认的旧分形（index 1），当次没有新确认分形，
    # 即使旧分形候选 104.5 严格高于当前止损 100 也必须返回无更新。
    only_old = make_window(
        highs=["107", "106", "107", "108"],
        lows=["106", "105", "106", "107"],
        atr14="1",
    )
    assert trailing_stop_price(lot, only_old, price_tick=Decimal("0.5")) is None


def test_fractal_candidate_must_strictly_tighten_current_stop() -> None:
    # 多头当次新确认底分形候选 101.0：只有严格高于当前止损才更新。
    long_window = make_window(
        highs=["110", "108", "109"],
        lows=["102", "101.5", "103"],
        atr14="1",
    )
    long_tick = Decimal("0.5")
    for current_stop, expected in (
        ("100", Decimal("101.0")),
        ("100.5", Decimal("101.0")),
        ("101", None),
        ("101.5", None),
    ):
        lot = make_lot(
            direction=Direction.LONG,
            current_stop=current_stop,
            favorable_extreme="104",
        )
        assert (
            trailing_stop_price(lot, long_window, price_tick=long_tick) == expected
        )

    # 空头当次新确认顶分形候选 99.0：只有严格低于当前止损才更新。
    short_window = make_window(
        highs=["98", "98.5", "97"],
        lows=["96", "97", "95"],
        atr14="1",
    )
    for current_stop, expected in (
        ("100", Decimal("99.0")),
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
        assert (
            trailing_stop_price(lot, short_window, price_tick=long_tick) == expected
        )


def test_break_even_branch_does_not_stack_fractal_and_later_decisions_do() -> None:
    tick = Decimal("0.5")

    # 决策 t：bars 0..2 确认中间根 index 1 的底分形低点 105，候选 104.5。
    # 批次刚达到 1R 且当前止损 96 尚未到成本价，本次只返回成本价 100，不叠加 104.5。
    window_t = make_window(
        highs=["107", "106", "107"],
        lows=["106", "105", "106"],
        atr14="1",
    )
    before_cost = make_lot(
        direction=Direction.LONG,
        current_stop="96",
        favorable_extreme="104",
    )
    assert (
        trailing_stop_price(before_cost, window_t, price_tick=tick) == Decimal("100")
    )

    # 决策 t+1：环境已保存成本价 100；新加入 bar 3 后当次只确认中间根 index 2，
    # 它不是底分形，旧分形 index 1 的 104.5 不能回捞，因此无更新。
    at_cost = make_lot(
        direction=Direction.LONG,
        current_stop="100",
        favorable_extreme="104",
    )
    window_t1 = make_window(
        highs=["107", "106", "107", "108"],
        lows=["106", "105", "106", "107"],
        atr14="1",
    )
    assert trailing_stop_price(at_cost, window_t1, price_tick=tick) is None

    # 决策 t+2：新加入 bar 4 后确认中间根 index 3 的新底分形低点 103，
    # 用当次 atr14 = 2 计算 103 - 0.25 * 2 = 102.5，严格收紧到 102.5。
    window_t2 = make_window(
        highs=["107", "106", "107", "105", "106"],
        lows=["106", "105", "106", "103", "104"],
        atr14="2",
    )
    assert (
        trailing_stop_price(at_cost, window_t2, price_tick=tick)
        == Decimal("102.5")
    )

    # 空头镜像：未到成本时只给成本价 100，不叠加同次新确认顶分形候选 99.0。
    short_window = make_window(
        highs=["98", "98.5", "98"],
        lows=["96", "97", "96"],
        atr14="1",
    )
    short_before_cost = make_lot(
        direction=Direction.SHORT,
        initial_stop="104",
        current_stop="104",
        favorable_extreme="96",
    )
    short_at_cost = make_lot(
        direction=Direction.SHORT,
        initial_stop="104",
        current_stop="100",
        favorable_extreme="96",
    )
    assert (
        trailing_stop_price(short_before_cost, short_window, price_tick=tick)
        == Decimal("100")
    )
    assert (
        trailing_stop_price(short_at_cost, short_window, price_tick=tick)
        == Decimal("99.0")
    )
