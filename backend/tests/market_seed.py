"""测试用的微型行情库（Parquet + ``_meta``）构造器。

测试不依赖 ``D:/data/market`` 的真实数据集，也不依赖 PostgreSQL：
两个测试文件（``test_market_store`` / ``test_market_api``）都先在这里造一个小数据集。

写盘用 DuckDB 的 ``COPY ... TO``（与生产同一套 Parquet 方言），列与
``app.services.market_store`` 的布局约定保持一致。
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import duckdb

from app.domain.enums import Interval
from app.domain.market import (
    AdjustmentEvidenceType,
    AdjustmentMode,
    BarHistoryEvidence,
)
from app.services.market_ledger import (
    IngestAttribution,
    MarketLedger,
    make_batch_id,
    make_batch_record,
)

__all__ = [
    "minute_row",
    "write_daily",
    "write_daily_attributed",
    "write_minute_month",
    "write_month_meta",
]

#: 分钟线列（与 ``MarketStore`` 的 ``_MINUTE_COLUMNS`` 一致）。
MINUTE_BASE_COLUMNS: tuple[str, ...] = (
    "mic",
    "symbol",
    "ts",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "amount",
)
MINUTE_COLUMNS: tuple[str, ...] = (*MINUTE_BASE_COLUMNS, "ingest_batch_id")

#: 日线多一列 ``bar_count`` 与 ``ingest_batch_id``。
DAILY_COLUMNS: tuple[str, ...] = (
    *MINUTE_BASE_COLUMNS,
    "bar_count",
    "ingest_batch_id",
)

_TYPES: dict[str, str] = {
    "mic": "VARCHAR",
    "symbol": "VARCHAR",
    "ts": "TIMESTAMP",
    "open": "DOUBLE",
    "high": "DOUBLE",
    "low": "DOUBLE",
    "close": "DOUBLE",
    "volume": "BIGINT",
    "amount": "DOUBLE",
    "bar_count": "INTEGER",
    "ingest_batch_id": "VARCHAR",
}


def minute_row(
    mic: str,
    symbol: str,
    moment: datetime,
    close: float,
    *,
    volume: int = 100,
    amount: float | None = None,
    ingest_batch_id: str | None = None,
) -> tuple[Any, ...]:
    """一根分钟线的行；开高低都取 ``close``（只验证排序 / 裁剪的测试不需要真形状）。"""
    return (
        mic,
        symbol,
        moment,
        close,
        close,
        close,
        close,
        volume,
        float(volume) * close if amount is None else amount,
        ingest_batch_id,
    )


def write_minute_month(root: Path, month: str, rows: Sequence[Sequence[Any]]) -> Path:
    """写一个月的分钟线到 ``1m/ts_major/year=/month=/data.parquet``。

    允许旧测试传 9 列行（自动补 ``ingest_batch_id = NULL``）。
    """
    year, mm = month.split("-")
    dest = root / "1m" / "ts_major" / f"year={year}" / f"month={mm}" / "data.parquet"
    normalized = [row if len(row) == len(MINUTE_COLUMNS) else (*row, None) for row in rows]
    _write(dest, MINUTE_COLUMNS, normalized, order="ts, symbol")
    return dest


def write_daily(root: Path, rows: Sequence[Sequence[Any]]) -> Path:
    """写日线单文件 ``d/ts_major/data.parquet``。

    行首 10 列与 v2 相同（含 ``bar_count``）；旧测试不传第 11 列时补 NULL 归属。
    """
    dest = root / "d" / "ts_major" / "data.parquet"
    normalized = [row if len(row) == len(DAILY_COLUMNS) else (*row, None) for row in rows]
    _write(dest, DAILY_COLUMNS, normalized, order="ts, symbol")
    return dest


def write_daily_attributed(
    root: Path,
    rows: Sequence[Sequence[Any]],
    *,
    source: str = "TEST",
    source_label: str | None = None,
    evidence_type: AdjustmentEvidenceType = AdjustmentEvidenceType.PROVIDER_PARAMETER,
    parameters: dict[str, Any] | None = None,
) -> Path:
    """把日线行按标的分别生成真实批次记录并为行补上 ``ingest_batch_id``。

    仅测试夹具使用：每根行必须有有效批次，回测归属校验才会通过。
    """
    grouped: dict[tuple[str, str], list[tuple[int, tuple[Any, ...]]]] = {}
    for index, row in enumerate(rows):
        if len(row) not in (10, 11):
            raise ValueError(f"日线测试行必须为 10 或 11 列：{row!r}")
        grouped.setdefault((str(row[1]), str(row[0])), []).append((index, tuple(row)))
    ledger = MarketLedger(root)
    batch_for_row: dict[int, str] = {}
    for (symbol, mic), items in sorted(grouped.items()):
        instrument_key = f"{symbol}.{mic}"
        moments = [
            (
                row[2].replace(tzinfo=UTC)
                if isinstance(row[2], datetime) and row[2].tzinfo is None
                else (row[2].astimezone(UTC) if isinstance(row[2], datetime) else row[2])
            )
            for _index, row in items
        ]
        actual_start = min(moments)
        actual_end = max(moments)
        unique_keys = {(mic, symbol, moment) for moment in moments}
        batch_id = make_batch_id()
        evidence = BarHistoryEvidence(
            source=source,
            adjustment_mode=AdjustmentMode.NONE,
            evidence_type=evidence_type,
            parameters=(
                {"adj": None}
                if parameters is None
                and evidence_type is AdjustmentEvidenceType.PROVIDER_PARAMETER
                else ({"declaration": "none"} if parameters is None else parameters)
            ),
            source_label=source_label,
        )
        attribution = IngestAttribution(
            evidence=evidence,
            entry_point="tests.market_seed",
            request_start=actual_start,
            request_end=actual_end + timedelta(days=1),
        )
        record = make_batch_record(
            attribution=attribution,
            interval=Interval.DAILY,
            instrument_key=instrument_key,
            actual_start=actual_start,
            actual_end=actual_end,
            input_rows=len(items),
            written_rows=len(unique_keys),
            daily_keys=tuple(sorted({t.isoformat() for t in moments})),
            batch_id=batch_id,
        )
        ledger.append_committed(record)
        for index, _row in items:
            batch_for_row[index] = batch_id
    normalized: list[tuple[Any, ...]] = []
    for index, row in enumerate(rows):
        if len(row) == 10:
            normalized.append((*row, batch_for_row[index]))
        else:
            normalized.append((*row[:10], batch_for_row[index]))
    return write_daily(root, normalized)


def write_month_meta(
    root: Path,
    month: str,
    *,
    rows: int,
    first_ts: datetime | str,
    last_ts: datetime | str,
    size_bytes: int = 0,
) -> Path:
    """写 ``_meta/month=YYYY-MM.json``（与真实数据集的字段一致）。"""
    meta_dir = root / "_meta"
    meta_dir.mkdir(parents=True, exist_ok=True)
    dest = meta_dir / f"month={month}.json"
    payload = {
        "month": month,
        "rows": rows,
        "first_ts": _plain(first_ts),
        "last_ts": _plain(last_ts),
        "bytes": size_bytes,
    }
    dest.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return dest


def _plain(value: datetime | str) -> str:
    """与生产 ``_meta`` 一致：naive UTC 墙钟的 ``YYYY-MM-DD HH:MM:SS``。"""
    return value.isoformat(sep=" ") if isinstance(value, datetime) else value


def _write(
    dest: Path,
    columns: Sequence[str],
    rows: Sequence[Sequence[Any]],
    *,
    order: str,
) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    conn = duckdb.connect()
    try:
        definition = ", ".join(f"{name} {_TYPES[name]}" for name in columns)
        conn.execute(f"CREATE TEMP TABLE rows_out ({definition})")
        if rows:
            placeholders = ", ".join("?" for _ in columns)
            conn.executemany(
                f"INSERT INTO rows_out ({', '.join(columns)}) VALUES ({placeholders})",
                [list(row) for row in rows],
            )
        conn.execute(
            f"COPY (SELECT {', '.join(columns)} FROM rows_out ORDER BY {order})"
            f" TO '{dest.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)"
        )
    finally:
        conn.close()
