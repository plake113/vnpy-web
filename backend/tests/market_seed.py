"""测试用的微型行情库（Parquet + ``_meta``）构造器。

测试不依赖 ``D:/data/market`` 的真实数据集，也不依赖 PostgreSQL：
两个测试文件（``test_market_store`` / ``test_market_api``）都先在这里造一个小数据集。

写盘用 DuckDB 的 ``COPY ... TO``（与生产同一套 Parquet 方言），列与
``app.services.market_store`` 的布局约定保持一致。
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

import duckdb

__all__ = [
    "minute_row",
    "write_daily",
    "write_minute_month",
    "write_month_meta",
]

#: 分钟线列（与 ``MarketStore`` 的 ``_MINUTE_COLUMNS`` 一致）。
MINUTE_COLUMNS: tuple[str, ...] = (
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

#: 日线多一列 ``bar_count``。
DAILY_COLUMNS: tuple[str, ...] = (*MINUTE_COLUMNS, "bar_count")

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
}


def minute_row(
    mic: str,
    symbol: str,
    moment: datetime,
    close: float,
    *,
    volume: int = 100,
    amount: float | None = None,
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
    )


def write_minute_month(root: Path, month: str, rows: Sequence[Sequence[Any]]) -> Path:
    """写一个月的分钟线到 ``1m/ts_major/year=/month=/data.parquet``。"""
    year, mm = month.split("-")
    dest = root / "1m" / "ts_major" / f"year={year}" / f"month={mm}" / "data.parquet"
    _write(dest, MINUTE_COLUMNS, rows, order="ts, symbol")
    return dest


def write_daily(root: Path, rows: Sequence[Sequence[Any]]) -> Path:
    """写日线单文件 ``d/ts_major/data.parquet``（行里要带 ``bar_count``）。"""
    dest = root / "d" / "ts_major" / "data.parquet"
    _write(dest, DAILY_COLUMNS, rows, order="ts, symbol")
    return dest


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
