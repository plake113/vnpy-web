"""v1 → v2 行情库时间迁移：备份对账、五类文件、断点续跑、校验与边界拒绝。"""

from __future__ import annotations

import json
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import duckdb
import pytest

from app.domain.enums import Interval
from app.services.market_store import MARKET_SCHEMA_VERSION, MarketStore
from scripts.migrate_market_attribution import migrate_market_attribution
from scripts.migrate_market_time import (
    MigrationReport,
    apply_migration,
    build_manifest,
    finalize_migration,
    verify_migration,
)
from tests.market_seed import write_month_meta


def _write_raw(root: Path, rel: str, columns: str, values_sql: str) -> Path:
    dest = root / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    conn = duckdb.connect()
    try:
        conn.execute(f"CREATE TEMP TABLE rows_out ({columns})")
        conn.execute(f"INSERT INTO rows_out VALUES {values_sql}")
        conn.execute(
            f"COPY rows_out TO '{dest.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)"
        )
    finally:
        conn.close()
    return dest


def seed_v1(root: Path) -> None:
    """只有 v1 旧口径的小库：1m 两份布局 + 日线 + 两类 delta + _meta/symbols。"""
    _write_raw(
        root,
        "1m/ts_major/year=2024/month=01/data.parquet",
        "mic VARCHAR, symbol VARCHAR, ts TIMESTAMP, open DOUBLE, high DOUBLE, low DOUBLE,"
        " close DOUBLE, volume BIGINT, amount DOUBLE",
        "('XSHG','600000',TIMESTAMP '2024-01-02 01:30',10,10,10,10,1,10),"
        "('XSHG','600000',TIMESTAMP '2024-01-02 01:31',10.1,10.1,10.1,10.1,1,10.1)",
    )
    _write_raw(
        root,
        "1m/symbol_year/year=2024/bucket=60/data.parquet",
        "mic VARCHAR, symbol VARCHAR, ts TIMESTAMP, open DOUBLE, high DOUBLE, low DOUBLE,"
        " close DOUBLE, volume BIGINT, amount DOUBLE",
        "('XSHG','600000',TIMESTAMP '2024-01-02 01:30',10,10,10,10,1,10),"
        "('XSHG','600000',TIMESTAMP '2024-01-02 01:31',10.1,10.1,10.1,10.1,1,10.1)",
    )
    _write_raw(
        root,
        "d/ts_major/data.parquet",
        "mic VARCHAR, symbol VARCHAR, ts TIMESTAMP, open DOUBLE, high DOUBLE, low DOUBLE,"
        " close DOUBLE, volume BIGINT, amount DOUBLE, bar_count INTEGER",
        "('XSHG','600000',TIMESTAMP '2024-01-02 00:00',10,10.2,9.8,10.1,10,100,1),"
        "('XSHE','000001',TIMESTAMP '2024-01-02 00:00',20,20.2,19.8,20.1,20,400,1)",
    )
    _write_raw(
        root,
        "1m/_delta/date=2024-01-03/part-old.parquet",
        "mic VARCHAR, symbol VARCHAR, ts TIMESTAMP, open DOUBLE, high DOUBLE, low DOUBLE,"
        " close DOUBLE, volume BIGINT, amount DOUBLE",
        "('XSHG','600000',TIMESTAMP '2024-01-03 01:30',11,11,11,11,1,11)",
    )
    _write_raw(
        root,
        "d/_delta/date=2024-01-03/part-daily-old.parquet",
        "mic VARCHAR, symbol VARCHAR, ts TIMESTAMP, open DOUBLE, high DOUBLE, low DOUBLE,"
        " close DOUBLE, volume BIGINT, amount DOUBLE, bar_count INTEGER",
        "('XSHG','600000',TIMESTAMP '2024-01-03 00:00',11,11,11,11,1,11,NULL)",
    )
    write_month_meta(
        root,
        "2024-01",
        rows=2,
        first_ts=datetime(2024, 1, 2, 1, 30),
        last_ts=datetime(2024, 1, 2, 1, 31),
    )
    meta = root / "_meta"
    (meta / "symbols.json").write_text(
        json.dumps(
            [
                {
                    "instrument_key": "XSHG.600000",
                    "mic": "XSHG",
                    "symbol": "600000",
                    "rows": 2,
                    "first_ts": "2024-01-02 01:30:00",
                    "last_ts": "2024-01-02 01:31:00",
                }
            ]
        ),
        encoding="utf-8",
    )
    (meta / "schema.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "time": {"timezone": "UTC", "daily_ts": "trade_date 00:00 UTC"},
            }
        ),
        encoding="utf-8",
    )


@pytest.fixture
def copy_root(tmp_path: Path) -> tuple[Path, Path, Path]:
    root = tmp_path / "market"
    seed_v1(root)
    backup = tmp_path / "market-v1-backup"
    shutil.copytree(root, backup)
    manifest = tmp_path / "migration-manifest.json"
    return root, backup, manifest


def migrate(root: Path, backup: Path, manifest: Path) -> MigrationReport:
    payload = build_manifest(root, backup, workers=2)
    manifest.write_text(json.dumps(payload), encoding="utf-8")
    apply_migration(root, backup, manifest, jobs=2, threads=1, memory_limit="1GB")
    finalize_migration(root, backup, manifest)
    return verify_migration(root, backup, manifest, jobs=2, threads=1, memory_limit="1GB")


def _dates(root: Path) -> dict[str, list[Any]]:
    conn = duckdb.connect()
    try:
        return {
            "ts_major": [
                row[0]
                for row in conn.execute(
                    "SELECT ts FROM read_parquet(?) ORDER BY ts",
                    [(root / "1m/ts_major/year=2024/month=01/data.parquet").as_posix()],
                ).fetchall()
            ],
            "daily": [
                row[0]
                for row in conn.execute(
                    "SELECT ts FROM read_parquet(?) ORDER BY ts, symbol",
                    [(root / "d/ts_major/data.parquet").as_posix()],
                ).fetchall()
            ],
        }
    finally:
        conn.close()


def test_migration_rewrites_all_layouts_and_is_verifiable(
    copy_root: tuple[Path, Path, Path],
) -> None:
    root, backup, manifest = copy_root

    report = migrate(root, backup, manifest)

    assert report.failed == 0
    assert _dates(root)["ts_major"] == [
        datetime(2024, 1, 2, 1, 31),
        datetime(2024, 1, 2, 1, 32),
    ]
    assert _dates(root)["daily"] == [
        datetime(2024, 1, 2, 7, 0),
        datetime(2024, 1, 2, 7, 0),
    ]
    conn = duckdb.connect()
    try:
        assert conn.execute(
            "SELECT ts FROM read_parquet(?)",
            [(root / "1m/symbol_year/year=2024/bucket=60/data.parquet").as_posix()],
        ).fetchall() == [
            (datetime(2024, 1, 2, 1, 31),),
            (datetime(2024, 1, 2, 1, 32),),
        ]
        assert conn.execute(
            "SELECT ts FROM read_parquet(?)",
            [(root / "1m/_delta/date=2024-01-03/part-old.parquet").as_posix()],
        ).fetchall() == [(datetime(2024, 1, 3, 1, 31),)]
        assert conn.execute(
            "SELECT ts FROM read_parquet(?)",
            [(root / "d/_delta/date=2024-01-03/part-daily-old.parquet").as_posix()],
        ).fetchall() == [(datetime(2024, 1, 3, 7, 0),)]
    finally:
        conn.close()

    meta = json.loads((root / "_meta/schema.json").read_text(encoding="utf-8"))
    assert MARKET_SCHEMA_VERSION == 3
    assert meta["schema_version"] == 2
    assert meta["time"]["bar_ts"] == "close"
    symbols = json.loads((root / "_meta/symbols.json").read_text(encoding="utf-8"))
    assert symbols[0]["first_ts"] == "2024-01-02 01:31:00"
    assert symbols[0]["last_ts"] == "2024-01-02 01:32:00"
    assert json.loads((root / "_meta/month=2024-01.json").read_text())["first_ts"] == (
        "2024-01-02 01:31:00"
    )
    # 备份保持 v1 原样（用于回退），没有被原地写坏
    assert json.loads((backup / "_meta/schema.json").read_text())["schema_version"] == 1
    assert _dates(backup)["ts_major"][0] == datetime(2024, 1, 2, 1, 30)


def test_apply_is_resumable_and_does_not_double_shift(
    copy_root: tuple[Path, Path, Path],
) -> None:
    root, backup, manifest = copy_root
    payload = build_manifest(root, backup, workers=2)
    manifest.write_text(json.dumps(payload), encoding="utf-8")
    first = apply_migration(root, backup, manifest, jobs=1, threads=1, memory_limit="1GB")

    second = apply_migration(root, backup, manifest, jobs=1, threads=1, memory_limit="1GB")

    assert first.rewritten == 5
    assert second.rewritten == 0
    assert second.already_done == 5
    assert _dates(root)["ts_major"][0] == datetime(2024, 1, 2, 1, 31)


def test_prepare_rejects_backup_that_differs(copy_root: tuple[Path, Path, Path]) -> None:
    root, backup, _ = copy_root
    target = backup / "1m" / "ts_major" / "year=2024" / "month=01" / "data.parquet"
    target.write_bytes(target.read_bytes() + b"tampered")

    with pytest.raises(RuntimeError, match="备份校验失败"):
        build_manifest(root, backup, workers=2)


def test_preflight_rejects_partition_crossing_before_writing(
    tmp_path: Path,
) -> None:
    root = tmp_path / "market"
    seed_v1(root)
    # 在 1 月月文件的统计中塞入 23:59；+1 分钟后会落到 2 月，脚本必须拒绝。
    _write_raw(
        root,
        "1m/_delta/date=2024-01-31/part-boundary.parquet",
        "mic VARCHAR, symbol VARCHAR, ts TIMESTAMP, open DOUBLE, high DOUBLE, low DOUBLE,"
        " close DOUBLE, volume BIGINT, amount DOUBLE",
        "('XSHG','600000',TIMESTAMP '2024-01-31 23:59',11,11,11,11,1,11)",
    )
    backup = tmp_path / "backup"
    shutil.copytree(root, backup)
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps(build_manifest(root, backup, workers=2)))
    before = (root / "1m/ts_major/year=2024/month=01/data.parquet").read_bytes()

    with pytest.raises(RuntimeError, match="需要重新分区"):
        apply_migration(root, backup, manifest, jobs=1, threads=1, memory_limit="1GB")

    assert (root / "1m/ts_major/year=2024/month=01/data.parquet").read_bytes() == before
    assert not (root / "1m/ts_major/year=2024/month=01/data.parquet.v2.tmp").exists()


def test_preflight_rejects_non_midnight_v1_daily(tmp_path: Path) -> None:
    root = tmp_path / "market"
    seed_v1(root)
    daily = root / "d/ts_major/data.parquet"
    conn = duckdb.connect()
    try:
        query = (
            "COPY (SELECT * REPLACE (TIMESTAMP '2024-01-02 00:01' AS ts)"
            f" FROM read_parquet('{daily.as_posix()}'))"
            f" TO '{daily.with_suffix('.tmp').as_posix()}' (FORMAT PARQUET)"
        )
        conn.execute(query)
    finally:
        conn.close()
    daily.with_suffix(".tmp").replace(daily)
    backup = tmp_path / "backup"
    shutil.copytree(root, backup)
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps(build_manifest(root, backup, workers=2)))

    with pytest.raises(RuntimeError, match="非 00:00 UTC"):
        apply_migration(root, backup, manifest, jobs=1, threads=1, memory_limit="1GB")


def test_new_market_store_rejects_old_schema_and_accepts_migrated(
    copy_root: tuple[Path, Path, Path],
) -> None:
    root, backup, manifest = copy_root
    with pytest.raises(ValueError, match="schema_version=1"):
        MarketStore(root)

    assert migrate(root, backup, manifest).failed == 0
    with pytest.raises(ValueError, match="schema_version=2"):
        MarketStore(root)

    v3_root = root.parent / "market-v3"
    migrated = migrate_market_attribution(root, v3_root)
    assert migrated["status"] == "migrated"
    store = MarketStore(v3_root)
    try:
        bars = store.bars(
            "600000.XSHG",
            Interval.MINUTE,
            datetime(2024, 1, 2, 1, 0, tzinfo=UTC),
            datetime(2024, 1, 2, 2, 0, tzinfo=UTC),
        )
        assert [bar.datetime.hour * 60 + bar.datetime.minute for bar in bars] == [91, 92]
    finally:
        store.close()
