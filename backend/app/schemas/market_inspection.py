"""行情区间核查结果。"""

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel

BatchOperation = Literal["import_csv", "sync", "ingest", "unknown"]


class BatchRead(BaseModel):
    batch_id: str
    instrument_key: str
    interval: str
    source: str
    recorded_at: datetime
    operation: BatchOperation
    actual_start: datetime
    actual_end: datetime
    evidence_type: str
    adjustment_mode: str
    written_rows: int
    matched_rows: int | None


DayStatus = Literal["complete", "incomplete", "missing", "closed", "unknown", "uncovered"]


class DayRead(BaseModel):
    day: date
    status: DayStatus
    expected: int | None
    actual: int
    problems: list[str]


class InspectionRead(BaseModel):
    instrument_key: str
    interval: str
    start_date: date
    end_date: date
    checked_at: datetime
    version: str | None
    basis: str
    rows: int
    bars_checksum: int
    last_ts: datetime | None
    days: list[DayRead]
    batches: list[BatchRead]
    unverified_rows: int
    evidence: Literal["verified", "unknown", "rejected", "error"]
    quality: Literal["passed", "abnormal", "unknown"]
    backtest: Literal["available", "unavailable", "unknown", "not_applicable"]
    reason: str
