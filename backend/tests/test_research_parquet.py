"""研究侧数据层的端到端测试：.lc1 → Parquet → 日线 → DuckDB 查询。

依赖 ``[research]`` extra（``duckdb``）；没装时整组跳过，不影响主测试套件。
"""

from __future__ import annotations

import struct
import sys
from datetime import date
from pathlib import Path

import pytest

pytest.importorskip("duckdb")

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from research import catalog, queries  # noqa: E402
from scripts import export_parquet  # noqa: E402
from scripts.build_daily_bars import build_daily  # noqa: E402

RECORD = struct.Struct("<HHfffffII")
TZ = "Asia/Shanghai"


def encode_date(year: int, month: int, day: int) -> int:
    return (year - 2004) * 2048 + month * 100 + day


def record(
    *,
    year: int = 2024,
    month: int = 1,
    day: int = 2,
    minute: int = 571,
    open_price: float = 10.0,
    high: float = 10.5,
    low: float = 9.5,
    close: float = 10.2,
    amount: float = 1000.0,
    volume: int = 100,
) -> bytes:
    return RECORD.pack(
        encode_date(year, month, day),
        minute,
        open_price,
        high,
        low,
        close,
        amount,
        volume,
        0,
    )


def write_lc1(path: Path, base: float) -> None:
    """两天 ×（09:30 竞价 + 09:31 + 09:32），价格逐根递增便于断言。"""
    payload = bytearray()
    for day in (2, 3):
        payload += record(
            day=day, minute=570, open_price=base, high=base + 0.5, low=base - 0.5,
            close=base, amount=500.0, volume=10,
        )
        for index, minute in enumerate((571, 572)):
            price = base + 0.1 * (index + 1)
            payload += record(
                day=day, minute=minute, open_price=price, high=price + 0.1,
                low=price - 0.1, close=price, amount=1000.0, volume=100,
            )
    path.write_bytes(bytes(payload))


@pytest.fixture()
def dataset(tmp_path: Path) -> Path:
    """两个标的、两天：跑完整的 raw → pack → daily 流水线，返回数据集根目录。"""
    root = tmp_path / "src"
    for prefix, symbol, base in (("sh", "600000", 10.0), ("sz", "000001", 20.0)):
        directory = root / prefix / "minline"
        directory.mkdir(parents=True)
        write_lc1(directory / f"{prefix}{symbol}.lc1", base)

    work = tmp_path / "work"
    raw = work / "_raw"
    for symbol, exchange, prefix in (("600000", "SSE", "sh"), ("000001", "SZSE", "sz")):
        export_parquet.export_symbol(
            root / prefix / "minline" / f"{prefix}{symbol}.lc1",
            symbol,
            exchange,
            raw / f"{symbol}.{exchange}.parquet",
            TZ,
        )

    counts = export_parquet.pack_months(
        raw,
        work / "parquet_v2",
        [(2024, 1)],
        threads=2,
        memory_limit="1GB",
        temp_dir=tmp_path / "tmp",
    )
    assert counts == {"2024-01": 8}  # 2 标的 × 2 天 × 2 根（竞价已并入第一根）

    build_daily(
        (work / "parquet_v2" / "**" / "*.parquet").as_posix(),
        (work / "daily" / "daily.parquet").as_posix(),
        threads=2,
        memory_limit="1GB",
    )
    return work


def test_export_symbol_merges_auction_and_sorts(tmp_path: Path) -> None:
    import duckdb

    path = tmp_path / "sh600000.lc1"
    write_lc1(path, 10.0)
    dest = tmp_path / "out.parquet"

    stats = export_parquet.export_symbol(path, "600000", "SSE", dest, TZ)

    assert stats["rows"] == 4  # 两天各 2 根（09:30 竞价并入 09:31）
    assert stats["non_monotonic"] == 0

    conn = duckdb.connect()
    conn.execute("SET TimeZone='UTC'")
    rows = conn.execute(
        f"SELECT ts, open, volume FROM read_parquet('{dest.as_posix()}') ORDER BY ts"
    ).fetchall()
    conn.close()

    assert len(rows) == 4
    assert str(rows[0][0]) == "2024-01-02 01:30:00"  # 09:30 上海 = 01:30 UTC
    assert rows[0][1] == 10.0  # 开盘价取竞价价
    assert rows[0][2] == 110  # 竞价量 10 并入首根


def test_pipeline_views_and_queries(dataset: Path) -> None:
    conn = catalog.connect(dataset, memory_limit="1GB", threads=2, temp_dir=dataset / "tmp")

    section = queries.cross_section(conn, date(2024, 1, 2))
    assert len(section) == 2
    assert {row["symbol"] for row in section} == {"600000", "000001"}

    history = queries.symbol_history(conn, "600000", exchange="SSE")
    assert len(history) == 2
    assert [row["bars"] for row in history] == [2, 2]

    minute = queries.minute_cross_section(conn, "2024-01-02 01:30:00")
    assert len(minute) == 2

    assert queries.trading_days(conn) == [date(2024, 1, 2), date(2024, 1, 3)]


def test_views_accept_relative_root(tmp_path: Path) -> None:
    """``VNPY_PARQUET_ROOT`` 之外，显式传 root 也要生效（视图重建）。"""
    conn = catalog.connect(tmp_path, memory_limit="1GB", threads=2)
    conn.close()
