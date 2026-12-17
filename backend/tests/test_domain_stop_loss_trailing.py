"""跟踪止损纯函数 helper 测试（issue #30）。

只通过公开函数 ``trailing_stop_price`` 验值：初始风险由实际入场价与不可变
``initial_stop`` 决定、1R 判定看有利极值、达到 1R 且未到成本价时只返回成本价
而不叠加当次新分形、止损已在成本价或更有利一侧时不重复建议成本价、未达到 1R
不产生更新，以及部分平仓不重置入场价 / R / 有利极值与多空镜像确定性。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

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
    initial_stop: str,
    current_stop: str,
    favorable_extreme: str,
    remaining_qty: int = 10,
) -> LotView:
    return LotView(
        lot_id=1,
        instrument_key="rb2410.XSGE",
        direction=direction,
        entry_time=BASE_TS,
        entry_price=Decimal(entry_price),
        remaining_qty=remaining_qty,
        initial_stop=Decimal(initial_stop),
        current_stop=Decimal(current_stop),
        favorable_extreme=Decimal(favorable_extreme),
    )


def test_long_reaching_1r_only_moves_stop_to_break_even() -> None:
    # 1R = 100 - 96 = 4；有利极值 104 达到 1R，当前止损 96 尚未到成本价。
    # 当次窗口恰有更紧的底分形（100.5 - 0.25 = 100.25 > 100），本次不叠加。
    window = make_window(
        highs=["103", "102.5", "103"],
        lows=["101", "100.5", "101"],
        atr14="1",
    )
    lot = make_lot(
        direction=Direction.LONG,
        entry_price="100",
        initial_stop="96",
        current_stop="96",
        favorable_extreme="104",
    )

    stop = trailing_stop_price(lot, window, price_tick=Decimal("0.25"))

    assert stop == Decimal("100")


def test_short_reaching_1r_only_moves_stop_to_break_even() -> None:
    # 空头镜像：1R = 104 - 100 = 4；有利极值 96 达到 1R，当前止损 104。
    # 当次窗口有更紧的顶分形（99.5 + 0.25 = 99.75 < 100），本次不叠加。
    window = make_window(
        highs=["99", "99.5", "99"],
        lows=["97", "97.5", "97"],
        atr14="1",
    )
    lot = make_lot(
        direction=Direction.SHORT,
        entry_price="100",
        initial_stop="104",
        current_stop="104",
        favorable_extreme="96",
    )

    stop = trailing_stop_price(lot, window, price_tick=Decimal("0.25"))

    assert stop == Decimal("100")


def test_initial_risk_comes_from_entry_and_immutable_initial_stop() -> None:
    window = make_window(highs=["101", "101", "101"], lows=["99", "99", "99"])

    # 多头：R = |100 - 96| = 4，1R 门限 104；即使 current_stop 已收紧到 98，
    # 有利极值 103.99 仍未达到 1R（若误用 current_stop 计算 R 会提前触发）。
    not_reached = make_lot(
        direction=Direction.LONG,
        entry_price="100",
        initial_stop="96",
        current_stop="98",
        favorable_extreme="103.99",
    )
    assert trailing_stop_price(not_reached, window, price_tick=Decimal("0.5")) is None

    # 有利极值恰好等于门限也算曾达到 1R，返回成本价（严格高于当前止损 98）。
    reached = make_lot(
        direction=Direction.LONG,
        entry_price="100",
        initial_stop="96",
        current_stop="98",
        favorable_extreme="104",
    )
    assert (
        trailing_stop_price(reached, window, price_tick=Decimal("0.5"))
        == Decimal("100")
    )

    # 空头镜像：R = |104 - 100| = 4，门限 96；current_stop 102 不影响 R。
    short_not_reached = make_lot(
        direction=Direction.SHORT,
        entry_price="100",
        initial_stop="104",
        current_stop="102",
        favorable_extreme="96.01",
    )
    assert (
        trailing_stop_price(short_not_reached, window, price_tick=Decimal("0.5"))
        is None
    )

    short_reached = make_lot(
        direction=Direction.SHORT,
        entry_price="100",
        initial_stop="104",
        current_stop="102",
        favorable_extreme="96",
    )
    assert (
        trailing_stop_price(short_reached, window, price_tick=Decimal("0.5"))
        == Decimal("100")
    )


def test_partial_close_does_not_reset_entry_risk_or_favorable_extreme() -> None:
    window = make_window(highs=["101", "101", "101"], lows=["99", "99", "99"])
    full_lot = make_lot(
        direction=Direction.LONG,
        entry_price="100",
        initial_stop="96",
        current_stop="96",
        favorable_extreme="104",
        remaining_qty=10,
    )
    partially_closed = make_lot(
        direction=Direction.LONG,
        entry_price="100",
        initial_stop="96",
        current_stop="96",
        favorable_extreme="104",
        remaining_qty=3,
    )

    full_stop = trailing_stop_price(full_lot, window, price_tick=Decimal("0.5"))
    partial_stop = trailing_stop_price(
        partially_closed, window, price_tick=Decimal("0.5")
    )

    assert full_stop == partial_stop == Decimal("100")


def test_not_reached_1r_produces_no_update() -> None:
    window = make_window(
        highs=["103", "102.5", "103"],
        lows=["101", "100.5", "101"],
    )
    lot = make_lot(
        direction=Direction.LONG,
        entry_price="100",
        initial_stop="96",
        current_stop="96",
        favorable_extreme="103.99",
    )

    assert trailing_stop_price(lot, window, price_tick=Decimal("0.25")) is None


def test_stop_already_at_or_better_than_cost_does_not_repeat_break_even() -> None:
    # 无当次新确认分形（三根等高）时，已在成本价/更有利一侧不重复建议移到成本价。
    window = make_window(
        highs=["102", "102", "102"],
        lows=["100", "100", "100"],
    )
    at_cost = make_lot(
        direction=Direction.LONG,
        entry_price="100",
        initial_stop="96",
        current_stop="100",
        favorable_extreme="104",
    )
    better_than_cost = make_lot(
        direction=Direction.LONG,
        entry_price="100",
        initial_stop="96",
        current_stop="101",
        favorable_extreme="104",
    )

    assert trailing_stop_price(at_cost, window, price_tick=Decimal("0.5")) is None
    assert (
        trailing_stop_price(better_than_cost, window, price_tick=Decimal("0.5"))
        is None
    )

    short_at_cost = make_lot(
        direction=Direction.SHORT,
        entry_price="100",
        initial_stop="104",
        current_stop="100",
        favorable_extreme="96",
    )
    short_better = make_lot(
        direction=Direction.SHORT,
        entry_price="100",
        initial_stop="104",
        current_stop="99",
        favorable_extreme="96",
    )
    assert (
        trailing_stop_price(short_at_cost, window, price_tick=Decimal("0.5"))
        is None
    )
    assert (
        trailing_stop_price(short_better, window, price_tick=Decimal("0.5")) is None
    )


def test_atr_unavailable_produces_no_update() -> None:
    lot = make_lot(
        direction=Direction.LONG,
        entry_price="100",
        initial_stop="96",
        current_stop="96",
        favorable_extreme="104",
    )
    for atr in (None, Decimal("NaN"), Decimal("-1")):
        window = FeatureWindow(
            bars=tuple(
                make_bar(index, high="102", low="100") for index in range(3)
            ),
            atr14=atr,
        )
        assert trailing_stop_price(lot, window, price_tick=Decimal("0.5")) is None


def test_helper_is_deterministic_and_validates_inputs() -> None:
    window = make_window(highs=["102", "102", "102"], lows=["100", "100", "100"])
    lot = make_lot(
        direction=Direction.LONG,
        entry_price="100",
        initial_stop="96",
        current_stop="96",
        favorable_extreme="104",
    )
    first = trailing_stop_price(lot, window, price_tick=Decimal("0.25"))
    second = trailing_stop_price(lot, window, price_tick=Decimal("0.25"))
    assert first == second == Decimal("100")
    assert first is not None and first % Decimal("0.25") == 0

    with pytest.raises(ValueError, match="LONG 或 SHORT"):
        trailing_stop_price(
            make_lot(
                direction=Direction.NET,
                entry_price="100",
                initial_stop="96",
                current_stop="96",
                favorable_extreme="104",
            ),
            window,
            price_tick=Decimal("1"),
        )
    with pytest.raises(ValueError, match="price_tick"):
        trailing_stop_price(lot, window, price_tick=Decimal("0"))
    with pytest.raises(ValueError, match="不能相等"):
        trailing_stop_price(
            make_lot(
                direction=Direction.LONG,
                entry_price="100",
                initial_stop="100",
                current_stop="100",
                favorable_extreme="104",
            ),
            window,
            price_tick=Decimal("1"),
        )
