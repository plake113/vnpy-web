"""离线 v2→v3 归属迁移工具测试（只在 tmp 临时库演练，不触碰真实行情库）。"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import duckdb
import pytest

from app.domain.enums import Interval
from app.services.market_store import MarketStore
from scripts import migrate_market_attribution as migration_module
from scripts.build_meta import write_meta
from scripts.migrate_market_attribution import (
    MARKER_FILENAME,
    MigrationError,
    inventory_migration,
    migrate_market_attribution,
    verify_migration,
)
from scripts.migrate_market_attribution import main as migration_main

V2_MINUTE = (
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
V2_DAILY = (*V2_MINUTE, "bar_count")
V3_MINUTE = (*V2_MINUTE, "ingest_batch_id")
V3_DAILY = (*V2_DAILY, "ingest_batch_id")

TYPES = {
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


def _write_parquet(
    dest: Path,
    columns: tuple[str, ...],
    rows: list[tuple[Any, ...]],
    *,
    extra_columns: tuple[tuple[str, str], ...] = (),
) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    conn = duckdb.connect()
    try:
        definition = ", ".join(
            [f"{name} {TYPES[name]}" for name in columns]
            + [f"{name} {kind}" for name, kind in extra_columns]
        )
        conn.execute(f"CREATE TEMP TABLE rows_out ({definition})")
        all_columns = (*columns, *(name for name, _kind in extra_columns))
        placeholders = ", ".join("?" for _ in all_columns)
        if rows:
            conn.executemany(
                f"INSERT INTO rows_out ({', '.join(all_columns)}) VALUES ({placeholders})",
                [list(row) for row in rows],
            )
        conn.execute(
            f"COPY (SELECT * FROM rows_out ORDER BY ts, symbol)"
            f" TO '{dest.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)"
        )
    finally:
        conn.close()
    return dest


def _minute_row(mic: str, symbol: str, day: int, minute: int, close: float) -> tuple[Any, ...]:
    moment = datetime(2024, 1, day, 1, minute)
    return (
        mic,
        symbol,
        moment,
        close,
        close + 0.1,
        close - 0.1,
        close,
        100 + minute,
        1000.0 + minute,
    )


def _daily_row(
    mic: str,
    symbol: str,
    day: int,
    close: float,
    bar_count: int = 3,
) -> tuple[Any, ...]:
    moment = datetime(2024, 1, day, 7, 0)
    return (
        mic,
        symbol,
        moment,
        close,
        close + 0.2,
        close - 0.2,
        close,
        300,
        3000.0,
        bar_count,
    )


def _seed_v2(root: Path) -> dict[str, Any]:
    """造一个跨标的 / 跨日 / 跨月、含未合并 delta 与旧式 part 的 v2 源库。"""
    root.mkdir(parents=True, exist_ok=True)
    # 2024-01：两个标的、跨两天；2024-02：跨月。
    jan_rows = [
        _minute_row("XSHG", "600000", 2, 31, 10.0),
        _minute_row("XSHG", "600000", 2, 32, 10.1),
        _minute_row("XSHG", "600001", 2, 31, 20.0),
        _minute_row("XSHG", "600000", 3, 31, 10.2),
    ]
    feb_rows = [_minute_row("XSHE", "000001", 2, 31, 30.0)]
    _write_parquet(
        root / "1m" / "ts_major" / "year=2024" / "month=01" / "data.parquet",
        V2_MINUTE,
        jan_rows,
    )
    _write_parquet(
        root / "1m" / "ts_major" / "year=2024" / "month=02" / "data.parquet",
        V2_MINUTE,
        feb_rows,
    )
    # 未合并 delta：一个规范文件 + 一个旧式 part 文件（默认读取只认规范文件）
    delta_rows = [
        _minute_row("XSHG", "600000", 4, 31, 11.0),
        _minute_row("XSHG", "600000", 4, 32, 11.1),
    ]
    _write_parquet(
        root / "1m" / "_delta" / "date=2024-01-04" / "data.parquet",
        V2_MINUTE,
        delta_rows,
    )
    legacy_rows = [_minute_row("XSHG", "600001", 4, 31, 21.0)]
    _write_parquet(
        root / "1m" / "_delta" / "date=2024-01-04" / "part-legacy.parquet",
        V2_MINUTE,
        legacy_rows,
    )
    # 日线跨两天 + 日增量，含 bar_count 与 NULL 以外无归属列
    daily_rows = [
        _daily_row("XSHG", "600000", 2, 10.0, 3),
        _daily_row("XSHG", "600000", 3, 10.5, 4),
        _daily_row("XSHG", "600001", 2, 20.0, 1),
    ]
    _write_parquet(root / "d" / "ts_major" / "data.parquet", V2_DAILY, daily_rows)
    daily_delta = [_daily_row("XSHG", "600000", 4, 11.0, 2)]
    _write_parquet(
        root / "d" / "_delta" / "date=2024-01-04" / "data.parquet",
        V2_DAILY,
        daily_delta,
    )
    # 旧 symbol_year 分桶（迁移时丢弃并从主布局重建）
    _write_parquet(
        root / "1m" / "symbol_year" / "year=2024" / "bucket=60" / "data.parquet",
        V2_MINUTE,
        [jan_rows[0]],
    )
    write_meta(market_root=root, with_symbols=True, schema_version=2)
    return {
        "jan_rows": jan_rows,
        "feb_rows": feb_rows,
        "delta_rows": delta_rows,
        "legacy_rows": legacy_rows,
        "daily_rows": daily_rows,
        "daily_delta": daily_delta,
    }


def _snapshot_bytes(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _query(paths: list[Path], sql_projection: str) -> list[tuple[Any, ...]]:
    conn = duckdb.connect()
    try:
        return conn.execute(
            f"SELECT {sql_projection} FROM read_parquet(?, hive_partitioning=false)",
            [[path.as_posix() for path in paths]],
        ).fetchall()
    finally:
        conn.close()


def _columns(path: Path) -> tuple[str, ...]:
    conn = duckdb.connect()
    try:
        return tuple(
            row[0]
            for row in conn.execute(
                "DESCRIBE SELECT * FROM read_parquet(?, hive_partitioning=false)",
                [path.as_posix()],
            ).fetchall()
        )
    finally:
        conn.close()


def test_inventory_checks_capacity_and_never_modifies_target(tmp_path: Path) -> None:
    source = tmp_path / "v2"
    target = tmp_path / "v3"
    _seed_v2(source)
    before = _snapshot_bytes(source)

    report = inventory_migration(source, target)

    assert report["source_schema_version"] == 2
    assert report["target_state"] == "absent"
    assert report["source_files"] == 6
    assert report["source_rows"] == 12
    assert report["enough_capacity"] is True
    assert report["backup_and_recovery"]["source_is_read_only_recovery_point"] is True
    assert report["backup_and_recovery"]["in_place_overwrite"] is False
    assert not target.exists()
    assert _snapshot_bytes(source) == before

    with pytest.raises(MigrationError, match="原地"):
        inventory_migration(source, source)
    with pytest.raises(MigrationError, match="嵌套"):
        inventory_migration(source, source / "child")
    with pytest.raises(MigrationError, match="嵌套"):
        inventory_migration(source, tmp_path)


def test_inventory_rejects_nonempty_target_without_marker(tmp_path: Path) -> None:
    source = tmp_path / "v2"
    target = tmp_path / "v3"
    _seed_v2(source)
    target.mkdir()
    (target / "stray.txt").write_text("x", encoding="utf-8")

    with pytest.raises(MigrationError, match="非空"):
        migrate_market_attribution(source, target)
    assert (target / "stray.txt").read_text(encoding="utf-8") == "x"


def test_migration_converts_all_layouts_and_preserves_source(tmp_path: Path) -> None:
    source = tmp_path / "v2"
    target = tmp_path / "v3"
    seeded = _seed_v2(source)
    source_before = _snapshot_bytes(source)

    report = migrate_market_attribution(source, target)

    assert report["status"] == "migrated"
    assert report["files"] == 6
    assert report["rows"] == 12
    assert report["symbol_layout"] == {"months": 2, "years": 1}
    assert _snapshot_bytes(source) == source_before, "源目录必须逐字节保持不变"

    marker = json.loads((target / "_meta" / MARKER_FILENAME).read_text(encoding="utf-8"))
    assert marker["status"] == "complete"
    assert marker["schema_version"] == 3
    assert marker["legacy_rows_attribution"].startswith("NULL")
    assert json.loads((target / "_meta" / "schema.json").read_text(encoding="utf-8"))[
        "schema_version"
    ] == 3
    assert (target / "_meta" / "symbols.json").is_file()

    # 四个输入布局全部转换，列精确为 v3 并全部 NULL
    for rel, columns in (
        ("1m/ts_major/year=2024/month=01/data.parquet", V3_MINUTE),
        ("1m/ts_major/year=2024/month=02/data.parquet", V3_MINUTE),
        ("1m/_delta/date=2024-01-04/data.parquet", V3_MINUTE),
        ("1m/_delta/date=2024-01-04/part-legacy.parquet", V3_MINUTE),
        ("d/ts_major/data.parquet", V3_DAILY),
        ("d/_delta/date=2024-01-04/data.parquet", V3_DAILY),
    ):
        path = target / rel
        assert path.is_file(), rel
        assert _columns(path) == columns
        rows = _query([path], '*')
        assert all(row[-1] is None for row in rows)

    # 键集合、时间、OHLCVA 与日线 bar_count 逐行等值（双向 EXCEPT ALL 在工具内校验）
    jan = _query(
        [target / "1m" / "ts_major" / "year=2024" / "month=01" / "data.parquet"],
        "mic, symbol, ts, open, high, low, close, volume, amount",
    )
    assert jan == sorted(seeded["jan_rows"], key=lambda row: (row[2], row[1]))
    daily = _query(
        [target / "d" / "ts_major" / "data.parquet"],
        "mic, symbol, ts, open, high, low, close, volume, amount, bar_count",
    )
    assert daily == sorted(seeded["daily_rows"], key=lambda row: (row[2], row[1]))
    # 未合并 delta 原样保留（包括旧 part）
    assert len(
        _query(
            [target / "1m" / "_delta" / "date=2024-01-04" / "data.parquet"],
            "close",
        )
    ) == 2
    assert len(
        _query(
            [target / "1m" / "_delta" / "date=2024-01-04" / "part-legacy.parquet"],
            "close",
        )
    ) == 1

    # 分钟分桶由主布局重建：3 个桶文件（60/00/000? 按实现分桶字符数），内容与主布局一致
    bucket_files = sorted(
        (target / "1m" / "symbol_year").glob("year=*/bucket=*/data.parquet")
    )
    assert bucket_files, "迁移必须重建 symbol_year"
    assert all(_columns(path) == V3_MINUTE for path in bucket_files)
    layout_rows = _query(
        bucket_files,
        "mic, symbol, ts, open, high, low, close, volume, amount, ingest_batch_id",
    )
    main_files = sorted(
        (target / "1m" / "ts_major").glob("year=*/month=*/data.parquet")
    )
    main_rows = _query(
        main_files,
        "mic, symbol, ts, open, high, low, close, volume, amount, ingest_batch_id",
    )
    assert sorted(layout_rows) == sorted(main_rows)
    assert all(row[-1] is None for row in layout_rows)

    verified = verify_migration(source, target)
    assert verified["files"] == 6
    assert verified["rows"] == 12
    assert verified["schema_version"] == 3

    # 源 v2 仍被当前运行时拒绝；目标 v3 可读写，旧行归属为 None
    with pytest.raises(ValueError, match="schema_version=2"):
        MarketStore(source)
    store = MarketStore(target)
    try:
        stored = store.bars_with_attribution(
            "600000.XSHG",
            Interval.MINUTE,
            datetime(2024, 1, 2, tzinfo=UTC),
            datetime(2024, 1, 4, tzinfo=UTC),
        )
        assert stored
        assert all(item.ingest_batch_id is None for item in stored)
        assert [round(item.bar.close_price, 2) for item in stored] == [10.0, 10.1, 10.2]
    finally:
        store.close()

    # 重跑 complete 目标只复核，不覆盖、不改字节
    target_before = _snapshot_bytes(target)
    again = migrate_market_attribution(source, target)
    assert again["status"] == "already_complete"
    assert _snapshot_bytes(target) == target_before


def test_incomplete_target_is_rejected_by_runtime_and_verify(tmp_path: Path) -> None:
    source = tmp_path / "v2"
    target = tmp_path / "v3"
    _seed_v2(source)
    migrate_market_attribution(source, target)
    marker_path = target / "_meta" / MARKER_FILENAME
    marker = json.loads(marker_path.read_text(encoding="utf-8"))
    marker["status"] = "in_progress"
    marker_path.write_text(json.dumps(marker), encoding="utf-8")

    with pytest.raises(ValueError, match="迁移尚未完成"):
        MarketStore(target)
    with pytest.raises(MigrationError, match="尚未完成"):
        verify_migration(source, target)
    # 未完成目标即使已有完整 schema v3 数据也不得被当作正式 v3 使用
    assert json.loads((target / "_meta" / "schema.json").read_text(encoding="utf-8"))[
        "schema_version"
    ] == 3


def test_migration_failure_keeps_source_and_rerun_recovers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "v2"
    target = tmp_path / "v3"
    _seed_v2(source)
    source_before = _snapshot_bytes(source)

    def boom(**_: object) -> dict[str, object]:
        raise RuntimeError("注入写 meta 失败")

    with monkeypatch.context() as patch:
        patch.setattr(migration_module, "write_meta", boom)
        with pytest.raises(RuntimeError, match="注入写 meta 失败"):
            migrate_market_attribution(source, target)

    assert _snapshot_bytes(source) == source_before
    marker = json.loads((target / "_meta" / MARKER_FILENAME).read_text(encoding="utf-8"))
    assert marker["status"] == "in_progress"
    # 未完成目标被运行时拒绝，源 v2 仍可供下一次迁移读取
    with pytest.raises(ValueError, match="迁移尚未完成"):
        MarketStore(target)
    with pytest.raises(MigrationError, match="尚未完成"):
        verify_migration(source, target)

    # 修复后重跑：清理未完成目标并从源重做
    report = migrate_market_attribution(source, target)
    assert report["status"] == "migrated"
    assert verify_migration(source, target)["rows"] == 12
    assert _snapshot_bytes(source) == source_before


def test_migration_verification_failure_leaves_incomplete_marker(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "v2"
    target = tmp_path / "v3"
    _seed_v2(source)

    with monkeypatch.context() as patch:
        def fail_layout(_source: Path, _target: Path) -> dict[str, int]:
            raise MigrationError("注入分桶校验失败")

        patch.setattr(migration_module, "_verify_symbol_layout", fail_layout)
        with pytest.raises(MigrationError, match="注入分桶校验失败"):
            migrate_market_attribution(source, target)

    marker = json.loads((target / "_meta" / MARKER_FILENAME).read_text(encoding="utf-8"))
    assert marker["status"] == "in_progress"

    report = migrate_market_attribution(source, target)
    assert report["status"] == "migrated"
    assert verify_migration(source, target)["rows"] == 12


def test_verify_detects_tampered_target_data(tmp_path: Path) -> None:
    source = tmp_path / "v2"
    target = tmp_path / "v3"
    _seed_v2(source)
    migrate_market_attribution(source, target)
    assert verify_migration(source, target)["rows"] == 12

    daily = target / "d" / "ts_major" / "data.parquet"
    conn = duckdb.connect()
    try:
        rows = conn.execute(
            "SELECT mic, symbol, ts, open, high, low, close, volume, amount,"
            " bar_count, ingest_batch_id FROM read_parquet(?)",
            [daily.as_posix()],
        ).fetchall()
        tampered = [
            (row[0], row[1], row[2], row[3], row[4], row[5], 999.0, *row[7:])
            for row in rows
        ]
        conn.execute("CREATE TEMP TABLE t AS SELECT * FROM read_parquet(?)", [daily.as_posix()])
        conn.execute("DELETE FROM t")
        placeholders = ", ".join("?" for _ in tampered[0])
        conn.executemany(f"INSERT INTO t VALUES ({placeholders})", tampered)
        conn.execute(
            f"COPY (SELECT * FROM t) TO '{daily.as_posix()}' (FORMAT PARQUET)"
        )
    finally:
        conn.close()

    with pytest.raises(MigrationError, match="不一致"):
        verify_migration(source, target)
    with pytest.raises(MigrationError, match="不一致"):
        migrate_market_attribution(source, target)


def test_cli_inventory_migrate_verify_and_errors(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source = tmp_path / "v2"
    target = tmp_path / "v3"
    _seed_v2(source)

    assert migration_main(["inventory", "--source", str(source), "--target", str(target)]) == 0
    inventory_payload = json.loads(capsys.readouterr().out)
    assert inventory_payload["source_rows"] == 12
    assert not target.exists()

    assert migration_main(["migrate", "--source", str(source), "--target", str(target)]) == 0
    migrated = json.loads(capsys.readouterr().out)
    assert migrated["status"] == "migrated"

    assert migration_main(["verify", "--source", str(source), "--target", str(target)]) == 0
    verified = json.loads(capsys.readouterr().out)
    assert verified["schema_version"] == 3

    # 失败路径：stderr 输出失败原因、非 0 退出
    assert migration_main(["verify", "--source", str(source), "--target", str(source)]) == 1
    assert "失败：" in capsys.readouterr().err
