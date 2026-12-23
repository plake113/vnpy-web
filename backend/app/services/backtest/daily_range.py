"""运行区间与日线完整性（issue #42）。

把运行期传入的 ``instrument_key`` 与 Asia/Shanghai 本地起止交易日变成经过校验的真实
输入：

- 起止交易日按交易所本地日期（``Asia/Shanghai``）解释、两端包含，且必须是参考交易日
  历（``000300.XSHG`` 日线）中的会话；反向区间、非交易日端点、未知代码、区间内无数据
  都在推进任何状态前明确失败；
- 候选品种日线自其首个有效会话起直至运行结束，必须与所选参考日历逐会话一一对齐：
  缺行、重复、逆序、非会话日 bar 或多余时刻一律拒绝；首个有效会话之前允许没有 bar；
- 不补行、不缩区间、不换标的，也不施加上市年限、流动性、ETF、ST 等任何筛选标准。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from app.domain.environment import TradingCalendar
from app.domain.strategy import Bar
from app.domain.symbols import parse_instrument_key
from app.services.backtest.attribution import (
    AttributionValidation,
    BarAttribution,
    validate_candidate_attribution,
)
from app.services.backtest.daily import (
    REFERENCE_CALENDAR_INSTRUMENT_KEY,
    load_daily_bars_with_attribution,
    load_reference_calendar,
)
from app.services.backtest.rejections import (
    CANDIDATE_BARS_EMPTY,
    CANDIDATE_BARS_INVALID,
    CANDIDATE_BARS_LOAD_FAILED,
    CANDIDATE_BARS_MISALIGNED,
    CANDIDATE_BARS_MISSING,
    INVALID_DATE_RANGE,
    REFERENCE_CALENDAR_MISMATCH,
    REFERENCE_CALENDAR_UNAVAILABLE,
    BacktestInputRejection,
)
from app.services.market_store import MarketStore

__all__ = [
    "RUN_TIMEZONE_NAME",
    "DailyDateRange",
    "ValidatedDailyInput",
    "load_validated_daily_input",
    "local_date_query_bounds",
    "resolve_date_range",
    "validate_candidate_bars",
]

#: 起止交易日的本地解释时区：交易所所在地的日历日。
RUN_TIMEZONE_NAME = "Asia/Shanghai"
_RUN_TIMEZONE = ZoneInfo(RUN_TIMEZONE_NAME)


def _is_aware(value: object) -> bool:
    return (
        isinstance(value, datetime)
        and value.tzinfo is not None
        and value.utcoffset() is not None
    )


def _require_date(value: object, name: str) -> date:
    if isinstance(value, datetime) or not isinstance(value, date):
        raise ValueError(f"{name} 必须是 date 日期：{value!r}")
    return value


def _local_date(moment: datetime) -> date:
    """把带时区的收盘时刻换算成交易所本地日历日。"""
    return moment.astimezone(_RUN_TIMEZONE).date()


def local_date_query_bounds(
    start_date: date, end_date: date
) -> tuple[datetime, datetime]:
    """把本地起止日期（两端包含）换成行情库半开查询区间 ``[start, end)``（UTC）。"""
    start_local = datetime.combine(start_date, time.min, tzinfo=_RUN_TIMEZONE)
    end_local = datetime.combine(
        end_date + timedelta(days=1), time.min, tzinfo=_RUN_TIMEZONE
    )
    return start_local.astimezone(UTC), end_local.astimezone(UTC)


#: 兼容旧私有名称；新代码使用公开的 :func:`local_date_query_bounds`。
_local_date_query_bounds = local_date_query_bounds


@dataclass(frozen=True, slots=True)
class DailyDateRange:
    """已校验的本地起止交易日与对应参考日历会话（两端包含）。"""

    start_date: date
    end_date: date
    calendar: TradingCalendar

    @property
    def sessions(self) -> tuple[datetime, ...]:
        return self.calendar.sessions


@dataclass(frozen=True, slots=True)
class ValidatedDailyInput:
    """一次日线运行所需的已校验真实输入：区间、参考日历与对齐后的候选日线。"""

    instrument_key: str
    start_date: date
    end_date: date
    calendar: TradingCalendar
    bars: tuple[Bar, ...]
    attribution: tuple[BarAttribution, ...] = ()
    validation: AttributionValidation | None = None

    @property
    def sessions(self) -> tuple[datetime, ...]:
        return self.calendar.sessions


def resolve_date_range(
    calendar: TradingCalendar,
    start_date: date,
    end_date: date,
) -> DailyDateRange:
    """从参考交易日历中选出本地起止交易日（两端包含）。

    交易日按 ``Asia/Shanghai`` 本地日期识别；区间内部允许非交易日（由日历跳过），
    但两端都必须属于参考日历。

    :raises ValueError: 非交易日历、非法日期、反向区间或端点不是交易日
    """
    if not isinstance(calendar, TradingCalendar):
        raise ValueError(f"calendar 必须是 TradingCalendar：{calendar!r}")
    checked_start = _require_date(start_date, "start_date")
    checked_end = _require_date(end_date, "end_date")
    if checked_start > checked_end:
        raise BacktestInputRejection(
            f"起始交易日 {checked_start.isoformat()} 不能晚于结束交易日 "
            f"{checked_end.isoformat()}",
            reason=INVALID_DATE_RANGE,
            fields=("start_date", "end_date"),
            start_date=checked_start,
            end_date=checked_end,
        )

    local_dates = tuple(_local_date(moment) for moment in calendar.sessions)
    if checked_start not in local_dates:
        raise BacktestInputRejection(
            f"起始交易日 {checked_start.isoformat()} 不是参考交易日历的交易日",
            reason=REFERENCE_CALENDAR_MISMATCH,
            fields=("start_date",),
            start_date=checked_start,
            end_date=checked_end,
        )
    if checked_end not in local_dates:
        raise BacktestInputRejection(
            f"结束交易日 {checked_end.isoformat()} 不是参考交易日历的交易日",
            reason=REFERENCE_CALENDAR_MISMATCH,
            fields=("end_date",),
            start_date=checked_start,
            end_date=checked_end,
        )

    selected = tuple(
        moment
        for moment, local in zip(calendar.sessions, local_dates, strict=True)
        if checked_start <= local <= checked_end
    )
    if not selected:
        raise BacktestInputRejection(
            f"区间 [{checked_start.isoformat()}, {checked_end.isoformat()}] 内没有参考交易日",
            reason=REFERENCE_CALENDAR_MISMATCH,
            fields=("start_date", "end_date"),
            start_date=checked_start,
            end_date=checked_end,
        )
    return DailyDateRange(
        start_date=checked_start,
        end_date=checked_end,
        calendar=TradingCalendar(selected),
    )


def validate_candidate_bars(
    instrument_key: str,
    bars: Iterable[Bar],
    calendar: TradingCalendar,
) -> tuple[Bar, ...]:
    """校验候选品种日线与所选参考交易日历的完整性对齐。

    候选品种可自其首个有效会话起有数据（之前允许没有 bar），但从该会话到日历结束，
    每个会话必须有且仅有一根 bar；重复、逆序、非会话日 bar 或多余时刻全部拒绝。

    :raises ValueError: 合约键非法、序列为空或非法、时间不在日历或缺少会话
    """
    if not isinstance(instrument_key, str):
        raise ValueError(f"instrument_key 必须是字符串：{instrument_key!r}")
    parse_instrument_key(instrument_key)
    if not isinstance(calendar, TradingCalendar):
        raise ValueError(f"calendar 必须是 TradingCalendar：{calendar!r}")
    if isinstance(bars, (str, bytes, bytearray, Mapping)) or not isinstance(bars, Iterable):
        raise ValueError(f"bars 必须是可迭代的 Bar 序列：{bars!r}")

    bar_list = list(bars)
    if not bar_list:
        raise BacktestInputRejection(
            f"标的 {instrument_key!r} 在所选区间没有真实日线",
            reason=CANDIDATE_BARS_EMPTY,
            instrument_key=instrument_key,
        )

    previous: datetime | None = None
    for index, bar in enumerate(bar_list):
        label = f"bars[{index}]"
        if not isinstance(bar, Bar):
            raise BacktestInputRejection(
                f"{label} 必须是 Bar：{bar!r}",
                reason=CANDIDATE_BARS_INVALID,
                instrument_key=instrument_key,
            )
        if not _is_aware(bar.ts):
            raise BacktestInputRejection(
                f"{label}.ts 必须是带时区的 datetime：{bar.ts!r}",
                reason=CANDIDATE_BARS_INVALID,
                instrument_key=instrument_key,
            )
        if previous is not None:
            if bar.ts == previous:
                raise BacktestInputRejection(
                    f"标的 {instrument_key!r} 的 bar 时间重复：{bar.ts.isoformat()}",
                    reason=CANDIDATE_BARS_MISALIGNED,
                    instrument_key=instrument_key,
                )
            if bar.ts < previous:
                raise BacktestInputRejection(
                    f"标的 {instrument_key!r} 的 bars 必须严格递增："
                    f"{bar.ts.isoformat()} < {previous.isoformat()}",
                    reason=CANDIDATE_BARS_MISALIGNED,
                    instrument_key=instrument_key,
                )
        previous = bar.ts

    sessions = calendar.sessions
    index_by_ts = {moment: index for index, moment in enumerate(sessions)}
    for bar in bar_list:
        if bar.ts not in index_by_ts:
            raise BacktestInputRejection(
                f"标的 {instrument_key!r} 的 bar 时间 {bar.ts.isoformat()} "
                "不在所选参考交易日历中（非会话日或多余时刻）",
                reason=CANDIDATE_BARS_MISALIGNED,
                instrument_key=instrument_key,
            )

    first_index = index_by_ts[bar_list[0].ts]
    expected = sessions[first_index:]
    actual = tuple(bar.ts for bar in bar_list)
    if len(actual) < len(expected):
        actual_set = set(actual)
        missing = [moment for moment in expected if moment not in actual_set]
        missing_dates = ", ".join(_local_date(moment).isoformat() for moment in missing)
        raise BacktestInputRejection(
            f"标的 {instrument_key!r} 自首个有效会话起缺少交易日 bar：{missing_dates}",
            reason=CANDIDATE_BARS_MISSING,
            instrument_key=instrument_key,
        )
    if len(actual) > len(expected):
        raise BacktestInputRejection(
            f"标的 {instrument_key!r} 自首个有效会话起的 bar 数量与交易日历不一致："
            f"期望 {len(expected)} 根，实际 {len(actual)} 根",
            reason=CANDIDATE_BARS_MISALIGNED,
            instrument_key=instrument_key,
        )
    for expected_ts, actual_ts in zip(expected, actual, strict=True):
        if expected_ts != actual_ts:
            raise BacktestInputRejection(
                f"标的 {instrument_key!r} 的 bar 未与交易日历对齐："
                f"期望 {expected_ts.isoformat()}，实际 {actual_ts.isoformat()}",
                reason=CANDIDATE_BARS_MISALIGNED,
                instrument_key=instrument_key,
            )
    return tuple(bar_list)


def load_validated_daily_input(
    store: MarketStore,
    instrument_key: str,
    start_date: date,
    end_date: date,
) -> ValidatedDailyInput:
    """加载并校验单标的日线运行输入：参考日历 → 区间 → 候选日线 → 对齐。

    查询按本地日期覆盖的 UTC 区间进行，因此区间内任何非会话日 bar 也会被读出并由
    对齐校验拒绝；不会自动补行、缩区间或替换标的。

    :raises ValueError: 合约键/日期/区间非法、无参考日历或候选日线、对齐失败
    """
    if not isinstance(instrument_key, str):
        raise ValueError(f"instrument_key 必须是字符串：{instrument_key!r}")
    parse_instrument_key(instrument_key)
    checked_start = _require_date(start_date, "start_date")
    checked_end = _require_date(end_date, "end_date")
    if checked_start > checked_end:
        raise BacktestInputRejection(
            f"起始交易日 {checked_start.isoformat()} 不能晚于结束交易日 "
            f"{checked_end.isoformat()}",
            reason=INVALID_DATE_RANGE,
            fields=("start_date", "end_date"),
            instrument_key=instrument_key,
            start_date=checked_start,
            end_date=checked_end,
        )

    query_start, query_end = local_date_query_bounds(checked_start, checked_end)
    try:
        reference_calendar = load_reference_calendar(store, query_start, query_end)
    except ValueError as exc:
        reason = (
            exc.reason
            if isinstance(exc, BacktestInputRejection)
            else REFERENCE_CALENDAR_UNAVAILABLE
        )
        fields = exc.fields if isinstance(exc, BacktestInputRejection) else ()
        raise BacktestInputRejection(
            f"参考日历 {REFERENCE_CALENDAR_INSTRUMENT_KEY} 日期范围 "
            f"{checked_start.isoformat()}..{checked_end.isoformat()} 读取失败：{exc}",
            reason=reason,
            fields=fields,
            instrument_key=instrument_key,
            start_date=checked_start,
            end_date=checked_end,
        ) from exc
    try:
        date_range = resolve_date_range(
            reference_calendar, checked_start, checked_end
        )
    except BacktestInputRejection as exc:
        raise exc.with_context(
            instrument_key=instrument_key,
            start_date=checked_start,
            end_date=checked_end,
        ) from exc
    try:
        attributed = load_daily_bars_with_attribution(
            store, instrument_key, query_start, query_end
        )
    except ValueError as exc:
        reason = (
            exc.reason
            if isinstance(exc, BacktestInputRejection)
            else CANDIDATE_BARS_LOAD_FAILED
        )
        fields = exc.fields if isinstance(exc, BacktestInputRejection) else ()
        raise BacktestInputRejection(
            f"标的 {instrument_key} 日期范围 {checked_start.isoformat()}.."
            f"{checked_end.isoformat()} 候选日线读取或归属列校验失败：{exc}",
            reason=reason,
            fields=fields,
            instrument_key=instrument_key,
            start_date=checked_start,
            end_date=checked_end,
        ) from exc
    try:
        validated_bars = validate_candidate_bars(
            instrument_key, attributed.bars, date_range.calendar
        )
    except BacktestInputRejection as exc:
        raise exc.with_context(
            instrument_key=instrument_key,
            start_date=checked_start,
            end_date=checked_end,
        ) from exc
    id_by_ts = {
        bar.ts: batch_id
        for bar, batch_id in zip(
            attributed.bars, attributed.ingest_batch_ids, strict=True
        )
    }
    aligned_ids = tuple(id_by_ts[bar.ts] for bar in validated_bars)
    validation = validate_candidate_attribution(
        store.ledger,
        instrument_key=instrument_key,
        start_date=checked_start,
        end_date=checked_end,
        bars=validated_bars,
        ingest_batch_ids=aligned_ids,
    )
    return ValidatedDailyInput(
        instrument_key=instrument_key,
        start_date=checked_start,
        end_date=checked_end,
        calendar=date_range.calendar,
        bars=validated_bars,
        attribution=validation.bar_attribution,
        validation=validation,
    )
