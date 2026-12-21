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
from app.services.backtest.daily_range import (
    RUN_TIMEZONE_NAME,
    DailyDateRange,
    ValidatedDailyInput,
    load_validated_daily_input,
    resolve_date_range,
    validate_candidate_bars,
)
from app.services.backtest.report import (
    DailyPositionReport,
    DailyReport,
    DailyReportRow,
    build_daily_report,
)
from app.services.backtest.run import (
    ALWAYS_TRADABLE_NAME,
    ALWAYS_TRADABLE_VERSION,
    RunContext,
    RunInput,
    RunResult,
    run_daily_backtest,
)
from app.services.backtest.spec import (
    InstrumentMetadata,
    InstrumentSpecPreset,
    InstrumentSpecSources,
    ResolvedInstrumentSpec,
    SpecFieldSource,
    assemble_instrument_spec,
    load_instrument_spec,
)

__all__ = [
    "ALWAYS_TRADABLE_NAME",
    "ALWAYS_TRADABLE_VERSION",
    "REFERENCE_CALENDAR_INSTRUMENT_KEY",
    "RUN_TIMEZONE_NAME",
    "DailyDateRange",
    "DailyPositionReport",
    "DailyReport",
    "DailyReportRow",
    "InstrumentMetadata",
    "InstrumentSpecPreset",
    "InstrumentSpecSources",
    "ResolvedInstrumentSpec",
    "RunContext",
    "RunInput",
    "RunResult",
    "SpecFieldSource",
    "ValidatedDailyInput",
    "adapt_daily_bar",
    "adapt_daily_bars",
    "assemble_instrument_spec",
    "build_daily_report",
    "load_daily_bars",
    "load_instrument_spec",
    "load_reference_calendar",
    "load_validated_daily_input",
    "reference_calendar_from_bars",
    "resolve_date_range",
    "run_daily_backtest",
    "validate_candidate_bars",
]
