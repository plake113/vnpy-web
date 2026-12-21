"""测试用的回测环境构造 helper：从 bar 时间戳推导交易日历并组装环境。"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any

from app.domain.environment import (
    BacktestEnvironment,
    InstrumentSpec,
    Tradability,
    TradingCalendar,
)

__all__ = ["calendar_for_bars", "environment_for_bars"]


def calendar_for_bars(bars: Any) -> TradingCalendar:
    """按全部 bar 时间戳的升序去重序列构造交易日历。"""
    if isinstance(bars, Mapping):
        series_list: list[Any] = list(bars.values())
    else:
        series_list = [bars]
    moments: list[datetime] = []
    for series in series_list:
        if isinstance(series, (str, bytes, bytearray)) or not isinstance(series, Iterable):
            raise ValueError(f"bars 序列必须是可迭代对象：{series!r}")
        for bar in series:
            ts = getattr(bar, "ts", None)
            if not isinstance(ts, datetime):
                raise ValueError(f"bars 元素缺少 datetime 时间戳 ts：{bar!r}")
            moments.append(ts)
    try:
        ordered = sorted(set(moments))
    except TypeError as exc:
        raise ValueError("bar 时间戳缺少时区或无法排序") from exc
    return TradingCalendar(tuple(ordered))


def environment_for_bars(
    bars: Any,
    *,
    instrument_specs: Any,
    tradability: Tradability,
) -> BacktestEnvironment:
    """构造显式环境：日历来自 bars 时间戳，规格与可交易性由调用方给出。"""
    if isinstance(instrument_specs, InstrumentSpec):
        instrument_specs = {instrument_specs.instrument_key: instrument_specs}
    return BacktestEnvironment(
        calendar=calendar_for_bars(bars),
        instrument_specs=instrument_specs,
        tradability=tradability,
    )
