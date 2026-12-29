"""同一份已发布行情上的覆盖、来源和日线回测输入核对。"""

import re
from collections import Counter, defaultdict
from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
from math import isfinite
from struct import Struct
from zlib import adler32
from zoneinfo import ZoneInfo

import duckdb

from app.core.exceptions import ServiceUnavailableError, ValidationFailedError
from app.domain.enums import Interval
from app.domain.market import validate_ohlc_prices
from app.domain.symbols import parse_instrument_key
from app.schemas.common import Page
from app.schemas.market_inspection import (
    BatchOperation,
    BatchRead,
    DayRead,
    DayStatus,
    InspectionRead,
)
from app.services.backtest.attribution import validate_candidate_attribution
from app.services.backtest.daily import (
    REFERENCE_CALENDAR_INSTRUMENT_KEY,
    adapt_daily_bars,
    reference_calendar_from_bars,
)
from app.services.backtest.daily_range import (
    local_date_query_bounds,
    resolve_date_range,
    validate_candidate_bars,
)
from app.services.backtest.rejections import BacktestInputRejection
from app.services.market_ledger import IngestBatchRecord
from app.services.market_store import AttributedBar, MarketStore

ZONE = ZoneInfo("Asia/Shanghai")
REFERENCE = REFERENCE_CALENDAR_INSTRUMENT_KEY
# 仅用于核对图上实际分页读取的量价序列与来源查询是否相同。
_BAR = Struct(">7d")
# 账本入口允许自由文本，只输出已知操作，不能按供应商推测入口或暴露原文。
_OPERATIONS: dict[str, BatchOperation] = {
    "cli.market_history.import_csv": "import_csv",
    "history.sync_bars": "sync",
    "history.ingest_bars": "ingest",
}


def batch_summary(record: IngestBatchRecord, count: int | None) -> BatchRead:
    return BatchRead(
        batch_id=record.batch_id
        if re.fullmatch(r"ib-[0-9a-f]{32}", record.batch_id)
        else "非标准标识",
        instrument_key=record.instrument_key,
        interval=record.interval,
        source=record.source if record.source in {"XT", "TUSHARE", "CSV", "TEST"} else "其他来源",
        evidence_type=record.evidence_type.value,
        adjustment_mode=record.adjustment_mode.value,
        recorded_at=record.recorded_at,
        operation=_OPERATIONS.get(record.entry_point, "unknown"),
        actual_start=record.actual_start,
        actual_end=record.actual_end,
        written_rows=record.written_rows,
        matched_rows=count,
    )


def list_maintenance(store: MarketStore, page: int, page_size: int) -> Page[BatchRead]:
    try:
        records = sorted(
            store.ledger.iter_records(), key=lambda r: (r.recorded_at, r.batch_id), reverse=True
        )
    except (OSError, ValueError) as exc:
        raise ServiceUnavailableError(
            "无法读取已提交批次", code="MARKET_LEDGER_UNAVAILABLE"
        ) from exc
    offset = (page - 1) * page_size
    return Page[BatchRead].create(
        items=[batch_summary(r, None) for r in records[offset : offset + page_size]],
        total=len(records),
        page=page,
        page_size=page_size,
    )


def _minute_reference(store: MarketStore, key: str, start: date, end: date) -> dict[date, set[int]]:
    # 仅沪深普通股与参考指数，且当日指数分钟实际收盘集合必须完整吻合两段交易时间。
    # 不将集合竞价、午休或其他品种套入该口径。
    if key != REFERENCE and not re.fullmatch(r"(?:6[0-9]{5}\.XSHG|[03][0-9]{5}\.XSHE)", key):
        return {}
    left, right = local_date_query_bounds(start, end)
    minutes: dict[date, list[int]] = defaultdict(list)
    try:
        for bar in store.bars(REFERENCE, Interval.MINUTE, left, right):
            ts = bar.datetime.astimezone(ZONE)
            minutes[ts.date()].append(
                ts.hour * 60 + ts.minute if not ts.second and not ts.microsecond else -1
            )
    except (OSError, ValueError, duckdb.Error):
        return {}
    clock = {*range(9 * 60 + 31, 11 * 60 + 31), *range(13 * 60 + 1, 15 * 60 + 1)}
    return {
        day: clock
        for day, values in minutes.items()
        if len(values) == len(clock) and set(values) == clock
    }


def inspect_market(
    store: MarketStore, key: str, interval: Interval, start: date, end: date
) -> InspectionRead:
    try:
        parse_instrument_key(key)
        if start > end or (end - start).days > 36600:
            raise ValueError
        left, right = local_date_query_bounds(start, end)
    except (ValueError, OverflowError) as exc:
        raise ValidationFailedError("请核对完整标的键和起止日期，单次最多查询 36601 天") from exc
    try:
        rows = store.bars_with_attribution(key, interval, left, right)
        return _evaluate(store, key, interval, start, end, rows)
    except (ValueError, OSError, duckdb.Error, TypeError, OverflowError) as exc:
        raise ServiceUnavailableError(
            "区间行情暂不可读，请重试", code="MARKET_INSPECTION_UNAVAILABLE"
        ) from exc


def _coverage(
    start: date,
    end: date,
    grouped: dict[date, list[datetime]],
    problems: dict[date, set[str]],
    sessions: dict[date, datetime],
    clocks: dict[date, set[int]] | None,
) -> list[DayRead]:
    first, last = min(sessions, default=date.max), max(sessions, default=date.min)
    days: list[DayRead] = []
    started = False
    for i in range((end - start).days + 1):
        day = start + timedelta(days=i)
        actual = grouped[day]
        issues = problems[day]
        expected: int | None = None
        status: DayStatus
        if len(set(actual)) < len(actual):
            issues.add("收盘时刻重复")
        if not first <= day <= last:
            status = "unknown"
        elif day not in sessions:
            expected = 0
            status = "closed"
            if actual:
                status = "incomplete"
                issues.add("非交易日存在记录")
        elif clocks is not None:
            clock = clocks.get(day)
            status = "unknown"
            if clock:
                expected = len(clock)
                found = {
                    ts.astimezone(ZONE).hour * 60 + ts.astimezone(ZONE).minute for ts in actual
                }
                if not actual:
                    status = "missing" if started else "uncovered"
                    if started:
                        issues.add("首个有效会话后缺失")
                else:
                    started |= bool(found & clock)
                    status = (
                        "complete"
                        if found == clock
                        and len(actual) == expected
                        and not any(t.second or t.microsecond for t in actual)
                        else "incomplete"
                    )
                    if clock - found:
                        issues.add(f"分钟缺口 {len(clock - found)} 根，原因待核实")
                    if found - clock:
                        issues.add("收盘时刻不在参考时段")
        else:
            expected = 1
            if not actual:
                status = "missing" if started else "uncovered"
                if started:
                    issues.add("首个有效会话后缺失")
            else:
                started |= sessions[day] in actual
                status = "complete" if actual == [sessions[day]] else "incomplete"
        days.append(
            DayRead(
                day=day,
                status=status,
                expected=expected,
                actual=len(actual),
                problems=sorted(issues),
            )
        )
    return days


def _evaluate(
    store: MarketStore,
    key: str,
    interval: Interval,
    start: date,
    end: date,
    rows: list[AttributedBar],
) -> InspectionRead:
    daily = interval == Interval.DAILY
    # 只在已观测的参考日历边界内判断非交易日。范围外保留每个申请日。
    try:
        reference = store.bars(
            REFERENCE,
            Interval.DAILY,
            datetime(1900, 1, 1, tzinfo=UTC),
            datetime(9999, 1, 1, tzinfo=UTC),
        )
        calendar = reference_calendar_from_bars(reference)
        sessions = {ts.astimezone(ZONE).date(): ts for ts in calendar.sessions}
        if not sessions or any(ts.time().isoformat() != "07:00:00" for ts in sessions.values()):
            raise ValueError
    except (ValueError, OSError, duckdb.Error):
        calendar = None
        sessions = {}
    version = sha256(repr((key, interval, start, end, sessions)).encode())
    clocks = {} if daily else _minute_reference(store, key, start, end)
    version.update(repr(sorted(clocks)).encode())
    grouped: dict[date, list[datetime]] = defaultdict(list)
    problems: dict[date, set[str]] = defaultdict(set)
    counts = Counter(row.ingest_batch_id for row in rows if row.ingest_batch_id)
    try:
        records = store.ledger.lookup(counts)
        ledger_error = False
    except (ValueError, OSError):
        records = {}
        ledger_error = True
    keys = {bid: set(rec.daily_keys) for bid, rec in records.items()}
    matched: Counter[str] = Counter()
    checksum = 1
    rejected = False
    for row in rows:
        bar, bid = row.bar, row.ingest_batch_id
        ts = bar.datetime
        day = ts.astimezone(ZONE).date()
        grouped[day].append(ts)
        issues = problems[day]
        prices = (bar.open_price, bar.high_price, bar.low_price, bar.close_price)
        packed = _BAR.pack(round(ts.timestamp() * 1000), *prices, bar.volume, bar.turnover)
        checksum = adler32(packed, checksum)
        version.update(packed)
        version.update(repr((ts.microsecond, bid)).encode())
        try:
            validate_ohlc_prices(*prices)
        except ValueError:
            issues.add("价格或高低关系异常")
        if any(not isfinite(x) or x < 0 for x in (bar.volume, bar.turnover)):
            issues.add("成交量或成交额异常")
        if ts.second or ts.microsecond or (daily and (ts.hour, ts.minute) != (7, 0)):
            issues.add("收盘时刻异常")
        record = records.get(bid or "")
        if not record:
            issues.add("批次账本读取失败" if ledger_error else "缺少已提交的批次归属")
        elif (
            record.instrument_key != key
            or record.interval != interval.value
            or not record.actual_start <= ts <= record.actual_end
            or counts[record.batch_id] > record.written_rows
            or (
                daily
                and ts not in (record.actual_start, record.actual_end)
                and ts.isoformat() not in keys[record.batch_id]
            )
        ):
            rejected = True
            issues.add("批次归属不匹配")
        elif record.adjustment_mode.value == "unknown":
            issues.add("复权证据未知")
        elif record.adjustment_mode.value != "none":
            rejected = True
            issues.add("批次不符合不复权要求")
        else:
            matched[record.batch_id] += 1
    batches = [batch_summary(records[k], matched[k]) for k in sorted(matched)]
    version.update(repr(sorted((k, r.content_digest) for k, r in records.items())).encode())
    unverified = len(rows) - sum(matched.values())
    days = _coverage(start, end, grouped, problems, sessions, None if daily else clocks)
    result = InspectionRead(
        instrument_key=key,
        interval=interval.value,
        start_date=start,
        end_date=end,
        checked_at=datetime.now(UTC),
        version=None if ledger_error else version.hexdigest(),
        basis=(f"{REFERENCE} 参考日历" if sessions else "参考日历不可用，预期未知")
        + ("" if daily else " · 仅按有完整分钟依据的沪深时段核对，午休不计，缺少依据时预期未知"),
        rows=len(rows),
        bars_checksum=checksum,
        last_ts=rows[-1].bar.datetime if rows else None,
        days=days,
        batches=batches,
        unverified_rows=unverified,
        evidence="error"
        if ledger_error
        else "rejected"
        if rejected
        else "unknown"
        if not rows or unverified
        else "verified",
        quality="unknown",
        backtest="not_applicable",
        reason="分钟检查不判断日线回测条件",
    )
    if rejected or any(
        d.status in ("incomplete", "missing") or any("异常" in p or "重复" in p for p in d.problems)
        for d in days
    ):
        result.quality = "abnormal"
    elif result.evidence == "verified" and all(d.status != "unknown" for d in days):
        result.quality = "passed"
    if daily:
        result.backtest = "unknown"
        result.reason = "参考日历或批次账本不可用"
        if calendar and not ledger_error:
            try:
                window = resolve_date_range(calendar, start, end)
                bars = validate_candidate_bars(
                    key, adapt_daily_bars([r.bar for r in rows]), window.calendar
                )
                validate_candidate_attribution(
                    store.ledger,
                    instrument_key=key,
                    start_date=start,
                    end_date=end,
                    bars=bars,
                    ingest_batch_ids=[r.ingest_batch_id for r in rows],
                )
                result.backtest = "available"
                result.reason = "自首个有效会话起连续，日线归属校验通过。执行时仍需重验。"
            except BacktestInputRejection as exc:
                result.backtest = "unavailable"
                result.reason = exc.public_message()
            except ValueError:
                result.backtest = "unavailable"
                result.reason = "日线记录为空、重复或量价异常"
    return result
