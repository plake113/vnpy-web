"""仅核验本次返回的日线，不执行策略、不恢复未决行情事务。"""

import re
from contextlib import closing
from datetime import date
from pathlib import Path

import duckdb

from app.domain.strategy import Bar
from app.schemas.backtest import BacktestReplayRead, BacktestResultDetailRead, ReplayBarRead
from app.services.backtest.daily import load_daily_bars
from app.services.backtest.daily_range import (
    RUN_TIMEZONE_NAME,
    load_validated_daily_input,
    local_date_query_bounds,
)
from app.services.backtest.encoding import canonical_decimal
from app.services.backtest.run import SNAPSHOT_ALGORITHM, SNAPSHOT_BASIS, compute_data_snapshot_id
from app.services.market_store import MARKET_SCHEMA_VERSION, MarketStore


def _bar(bar: Bar) -> ReplayBarRead:
    return ReplayBarRead(
        ts=bar.ts,
        open=canonical_decimal(bar.open, name="open"),
        high=canonical_decimal(bar.high, name="high"),
        low=canonical_decimal(bar.low, name="low"),
        close=canonical_decimal(bar.close, name="close"),
        volume=canonical_decimal(bar.volume, name="volume"),
        amount=canonical_decimal(bar.amount, name="amount"),
    )


def _missing_evidence(report: BacktestResultDetailRead, rule_version: str) -> str | None:
    market = report.market_data
    if not market or not market.snapshot_id:
        return "结果包未记录行情快照"
    if market.snapshot_id_algorithm != SNAPSHOT_ALGORITHM:
        return "快照算法缺失或不支持"
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", market.snapshot_id):
        return "快照标识格式不支持"
    if market.snapshot_id_basis != SNAPSHOT_BASIS or market.schema_version != MARKET_SCHEMA_VERSION:
        return "行情结构或快照依据缺失或不支持"
    adjustment = report.assumptions.price_adjustment
    if (
        report.requested_date_range.timezone != RUN_TIMEZONE_NAME
        or not adjustment or adjustment.mode != "none"
    ):
        return "历史区间时区或复权依据不足"
    if (
        report.attribution.rule_version != rule_version
        or report.attribution.checked_rows != report.actual_sessions.session_count
    ):
        return "历史归属校验版本或行数无法核实"
    return None


def read_replay(report: BacktestResultDetailRead, root: Path) -> BacktestReplayRead:
    result = BacktestReplayRead(
        run_id=report.run_id,
        instrument_key=report.instrument_key,
        recorded_snapshot_id=report.market_data.snapshot_id if report.market_data else None,
        snapshot_id=None,
        bars=[],
        status="unavailable",
        reason="当前行情库或区间日线不可用",
    )
    try:
        start = date.fromisoformat(report.requested_date_range.start_date)
        end = date.fromisoformat(report.requested_date_range.end_date)
        with closing(MarketStore(root, recover=False)) as store:
            try:
                data = load_validated_daily_input(store, report.instrument_key, start, end)
            except ValueError:
                # 日历或归属不全时只提供可读日线，不能给这次独立读取附上摘要。
                bounds = local_date_query_bounds(start, end)
                bars = load_daily_bars(store, report.instrument_key, *bounds)
                result.bars = [_bar(bar) for bar in bars]
                result.status = "unverified"
                result.reason = "当前参考日历、日线完整性或归属证据不足"
                return result
    except (ValueError, OSError, OverflowError, duckdb.Error):
        return result

    result.bars = [_bar(bar) for bar in data.bars]
    if data.validation is None:
        result.status, result.reason = "unverified", "日线缺少归属证据"
        return result
    result.snapshot_id = compute_data_snapshot_id(data)
    sessions = report.actual_sessions
    if reason := _missing_evidence(report, data.validation.rule_version):
        result.status, result.reason = "unverified", reason
    elif result.snapshot_id != result.recorded_snapshot_id:
        result.status, result.reason = "different", "当前日线快照与历史运行不同"
    elif [
        (row.get("batch_id"), row.get("evidence_digest"), row.get("content_digest"))
        for row in report.attribution.batches or []
    ] != [(b.batch_id, b.evidence_digest, b.content_digest) for b in data.validation.batches]:
        result.status, result.reason = "unverified", "历史批次证据与快照不符"
    elif (sessions.first_session, sessions.last_session, sessions.session_count) != (
        data.sessions[0], data.sessions[-1], len(data.sessions)
    ):
        result.status, result.reason = "unverified", "历史会话范围与快照不符"
    else:
        result.status, result.reason = "matched", "本次日线与运行快照一致"
    return result
