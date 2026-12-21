"""回测 V2 服务层：真实日线适配、运行编排、结果包与指标（按 issue 逐步落地）。"""

from __future__ import annotations

from app.services.backtest.daily import (
    REFERENCE_CALENDAR_INSTRUMENT_KEY,
    adapt_daily_bar,
    adapt_daily_bars,
    load_daily_bars,
    load_reference_calendar,
    reference_calendar_from_bars,
)

__all__ = [
    "REFERENCE_CALENDAR_INSTRUMENT_KEY",
    "adapt_daily_bar",
    "adapt_daily_bars",
    "load_daily_bars",
    "load_reference_calendar",
    "reference_calendar_from_bars",
]
