"""离线把 v2 行情库迁移到 v3（行级批次归属列 + 批次账本约定）。

背景：v3 在分钟 / 日线 Parquet 末尾追加可空 ``ingest_batch_id``。旧数据没有无复权证据，
迁移统一写成 ``NULL``（语义 ``unknown``），回测会严格拒绝这些行；只有通过新的
``MarketStore.append_delta`` 写入的批次才会带非空批次 ID 与账本记录。本工具不伪造证据、
不补采数据、不修改源目录，也不在线切换运行配置。

输入 / 输出：必须给出独立的源目录 ``--source`` 与目标目录 ``--target``。源目录只读；
目标目录不得与源目录相同或互相嵌套，也不得覆盖没有迁移标记的非空目录。迁移过程先写
``_meta/migration_v3.json`` 的 ``in_progress`` 标记，运行时据此拒绝把未完成目标当成正式
v3；全部数据逐文件核对、重建分钟分桶与 ``_meta`` 后，才原子发布 ``complete`` 标记。

用法（真实迁移前先盘点容量；本票只在临时库演练，不操作真实库）::

    cd backend
    python scripts/migrate_market_attribution.py inventory --source SRC --target DST
    python scripts/migrate_market_attribution.py migrate --source SRC --target DST
    python scripts/migrate_market_attribution.py verify --source SRC --target DST

迁移步骤：盘点容量/备份恢复点 → 写 in_progress 标记 → 主布局与未合并 delta 逐文件
加 ``ingest_batch_id = NULL`` → 逐行核对（列、行数、键集、时间、OHLCVA、日线附加列）→
重建 ``1m/symbol_year`` 并按 #64 校验收据 → 重建 ``_meta``（schema v3）→ 全量复核 →
发布 complete 标记。中断或校验失败时源目录保持可用；重跑会清理未完成目标并从源重做。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parents[1]
SCRIPT_DIR = Path(__file__).resolve().parent
for _path in (BACKEND_DIR, SCRIPT_DIR):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from scripts.build_meta import write_meta  # noqa: E402

try:  # 直接以脚本方式运行时 scripts 目录在 sys.path[0]
    from build_symbol_layout import BUCKET_CHARS, merge_year, stage_month  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - 以包方式导入时
    from scripts.build_symbol_layout import BUCKET_CHARS, merge_year, stage_month  # type: ignore[no-redef]

__all__ = [
    "MARKER_FILENAME",
    "MigrationError",
    "inventory_migration",
    "main",
    "migrate_market_attribution",
    "verify_migration",
]

MARKER_FILENAME = "migration_v3.json"
MIGRATION_STATE_VERSION = 1

#: 只处理这四个输入布局；``1m/symbol_year`` 是从主布局重建的派生副本，不从源复制。
_SOURCE_DIRS: tuple[tuple[str, str], ...] = (
    ("1m/ts_major", "1m"),
    ("1m/_delta", "1m"),
    ("d/ts_major", "d"),
    ("d/_delta", "d"),
)

_MINUTE_V2: tuple[str, ...] = (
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
_DAILY_V2: tuple[str, ...] = (*_MINUTE_V2, "bar_count")
_MINUTE_V3: tuple[str, ...] = (*_MINUTE_V2, "ingest_batch_id")
_DAILY_V3: tuple[str, ...] = (*_DAILY_V2, "ingest_batch_id")

_EXPECTED_V2 = {"1m": _MINUTE_V2, "d": _DAILY_V2}
_EXPECTED_V3 = {"1m": _MINUTE_V3, "d": _DAILY_V3}
#: 旧迁移脚本用 DuckDB 默认 hive 自动识别写出的路径分区列；迁移时剥掉，目标只保留标准列。
_HIVE_COLUMNS = frozenset({"year", "month", "bucket", "date"})


class MigrationError(ValueError):
    """迁移前置检查或校验失败。"""


@dataclass(frozen=True, slots=True)
class _SourceFile:
    rel: str
    interval: str
    bytes: int
    rows: int


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _resolve_pair(source: str | Path, target: str | Path) -> tuple[Path, Path]:
    source_root = Path(source).resolve()
    target_root = Path(target).resolve()
    if not source_root.is_dir():
        raise MigrationError(f"源行情库目录不存在：{source_root}")
    if source_root == target_root:
        raise MigrationError("拒绝原地迁移：--target 必须与 --source 不同")
    if target_root.is_relative_to(source_root) or source_root.is_relative_to(target_root):
        raise MigrationError("源目录与目标目录不能互相嵌套")
    return source_root, target_root


def _source_schema_version(source_root: Path) -> int:
    schema_path = source_root / "_meta" / "schema.json"
    if not schema_path.is_file():
        raise MigrationError(f"源目录缺少结构说明：{schema_path}")
    try:
        payload = json.loads(schema_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise MigrationError(f"源目录结构说明无法读取：{schema_path}（{exc}）") from exc
    version = payload.get("schema_version")
    if version != 2:
        raise MigrationError(
            f"离线归属迁移只接受 v2 源库，当前 schema_version={version!r}"
        )
    return 2


def _marker_path(root: Path) -> Path:
    return root / "_meta" / MARKER_FILENAME


def _read_marker(root: Path) -> dict[str, Any] | None:
    path = _marker_path(root)
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise MigrationError(f"迁移状态标记损坏：{path}（{exc}）") from exc
    if not isinstance(payload, dict):
        raise MigrationError(f"迁移状态标记必须是对象：{path}")
    if payload.get("state_version") != MIGRATION_STATE_VERSION:
        raise MigrationError(f"不支持的迁移状态版本：{payload.get('state_version')!r}")
    return payload


def _write_marker(root: Path, payload: dict[str, Any]) -> None:
    path = _marker_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    body = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    with open(tmp, "w", encoding="utf-8") as handle:
        handle.write(body)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)
    try:
        fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


def _discover_source_files(source_root: Path) -> list[_SourceFile]:
    found: list[_SourceFile] = []
    for rel_dir, interval in _SOURCE_DIRS:
        base = source_root / rel_dir
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.parquet")):
            if not path.is_file():
                continue
            found.append(
                _SourceFile(
                    rel=path.relative_to(source_root).as_posix(),
                    interval=interval,
                    bytes=path.stat().st_size,
                    rows=0,
                )
            )
    return found


def _parquet_columns(conn: Any, path: Path) -> tuple[str, ...]:
    rows = conn.execute(
        "DESCRIBE SELECT * FROM read_parquet(?, hive_partitioning=false)",
        [path.as_posix()],
    ).fetchall()
    return tuple(str(row[0]) for row in rows)


def _parquet_row_count(conn: Any, path: Path) -> int:
    row = conn.execute(
        "SELECT sum(num_rows) FROM parquet_file_metadata(?)",
        [path.as_posix()],
    ).fetchone()
    return int(row[0]) if row and row[0] is not None else 0


def _nearest_existing_parent(path: Path) -> Path:
    current = path
    while not current.exists():
        if current.parent == current:
            break
        current = current.parent
    return current if current.exists() else Path.cwd()


def _target_state(target_root: Path) -> str:
    if not target_root.exists():
        return "absent"
    if not target_root.is_dir():
        raise MigrationError(f"目标路径不是目录：{target_root}")
    entries = list(target_root.iterdir())
    if not entries:
        return "empty"
    marker = _read_marker(target_root)
    if marker is None:
        raise MigrationError(
            f"目标目录非空且没有迁移状态标记，拒绝覆盖：{target_root}"
        )
    status = marker.get("status")
    if status == "complete":
        return "complete"
    if status == "in_progress":
        return "in_progress"
    raise MigrationError(f"未知迁移状态：{status!r}")


def _select_columns(
    interval: str,
    *,
    source: bool,
) -> str:
    base = _EXPECTED_V2[interval]
    if source:
        return ", ".join(f'"{name}"' for name in base) + (
            ', CAST(NULL AS VARCHAR) AS "ingest_batch_id"'
        )
    return ", ".join(f'"{name}"' for name in _EXPECTED_V3[interval])


def _assert_source_schema(conn: Any, path: Path, interval: str) -> None:
    actual = _parquet_columns(conn, path)
    expected = _EXPECTED_V2[interval]
    standard = tuple(name for name in actual if name not in _HIVE_COLUMNS)
    if standard != expected:
        raise MigrationError(
            f"源文件列不符合 v2 约定：{path}，期望 {expected!r}，实际 {actual!r}"
        )


def _convert_file(
    conn: Any,
    source_path: Path,
    target_path: Path,
    interval: str,
) -> None:
    _assert_source_schema(conn, source_path, interval)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = target_path.with_name(target_path.name + ".tmp")
    if tmp.exists():
        tmp.unlink()
    try:
        conn.execute(
            f"COPY (SELECT {_select_columns(interval, source=True)}"
            " FROM read_parquet(?, hive_partitioning=false))"
            f" TO '{target_path.as_posix().replace(chr(39), chr(39) * 2)}.tmp'"
            " (FORMAT PARQUET, COMPRESSION ZSTD)",
            [source_path.as_posix()],
        )
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    os.replace(tmp, target_path)


def _compare_file(
    conn: Any,
    source_path: Path,
    target_path: Path,
    interval: str,
) -> int:
    if not target_path.is_file():
        raise MigrationError(f"目标缺少文件：{target_path}")
    target_columns = _parquet_columns(conn, target_path)
    expected_v3 = _EXPECTED_V3[interval]
    if target_columns != expected_v3:
        raise MigrationError(
            f"目标文件列不符合 v3 约定：{target_path}，"
            f"期望 {expected_v3!r}，实际 {target_columns!r}"
        )
    _assert_source_schema(conn, source_path, interval)
    source_count = _parquet_row_count(conn, source_path)
    target_count = _parquet_row_count(conn, target_path)
    if source_count != target_count:
        raise MigrationError(
            f"行数不一致：{source_path} 为 {source_count}，"
            f"目标 {target_path} 为 {target_count}"
        )
    if target_count:
        bad_null = conn.execute(
            "SELECT count(*) FROM read_parquet(?, hive_partitioning=false)"
            " WHERE ingest_batch_id IS NOT NULL OR ts IS NULL"
            " OR mic IS NULL OR symbol IS NULL",
            [target_path.as_posix()],
        ).fetchone()[0]
        if int(bad_null):
            raise MigrationError(
                f"迁移目标出现非 NULL 归属或空键：{target_path}（{bad_null} 行）"
            )
        left = _select_columns(interval, source=False)
        right = _select_columns(interval, source=True)
        forward = conn.execute(
            f"SELECT count(*) FROM ("
            f"SELECT {left} FROM read_parquet(?, hive_partitioning=false)"
            f" EXCEPT ALL "
            f"SELECT {right} FROM read_parquet(?, hive_partitioning=false)"
            ")",
            [target_path.as_posix(), source_path.as_posix()],
        ).fetchone()[0]
        backward = conn.execute(
            f"SELECT count(*) FROM ("
            f"SELECT {right} FROM read_parquet(?, hive_partitioning=false)"
            f" EXCEPT ALL "
            f"SELECT {left} FROM read_parquet(?, hive_partitioning=false)"
            ")",
            [source_path.as_posix(), target_path.as_posix()],
        ).fetchone()[0]
        if int(forward) or int(backward):
            raise MigrationError(
                f"逐行核对不一致：{source_path} → {target_path}"
                f"（目标多 {int(forward)} 行，目标少 {int(backward)} 行）"
            )
    return int(target_count)


def inventory_migration(
    source: str | Path,
    target: str | Path,
) -> dict[str, Any]:
    """盘点源库、目标状态、容量与备份/恢复点；不修改任何目录。"""
    import duckdb

    source_root, target_root = _resolve_pair(source, target)
    source_version = _source_schema_version(source_root)
    state = _target_state(target_root)

    files = _discover_source_files(source_root)
    conn = duckdb.connect()
    try:
        numbered = [
            _SourceFile(
                item.rel,
                item.interval,
                item.bytes,
                _parquet_row_count(conn, source_root / item.rel),
            )
            for item in files
        ]
    finally:
        conn.close()
    source_bytes = sum(item.bytes for item in numbered)
    source_rows = sum(item.rows for item in numbered)
    # 目标主/增量数据与源大致等大；分桶重建另需一份暂存峰值，预留 2x + 16 MiB。
    estimated_bytes = source_bytes * 2 + 16 * 1024 * 1024
    usage = shutil.disk_usage(_nearest_existing_parent(target_root))
    enough = usage.free >= estimated_bytes
    if not enough:
        raise MigrationError(
            f"目标所在磁盘可用空间不足：需要约 {estimated_bytes} 字节，"
            f"可用 {usage.free} 字节"
        )
    return {
        "source_root": str(source_root),
        "target_root": str(target_root),
        "source_schema_version": source_version,
        "target_state": state,
        "source_files": len(numbered),
        "source_rows": source_rows,
        "source_bytes": source_bytes,
        "estimated_target_bytes": estimated_bytes,
        "free_bytes": usage.free,
        "enough_capacity": enough,
        "backup_and_recovery": {
            "source_is_read_only_recovery_point": True,
            "source_untouched": True,
            "target_completion_marker": f"_meta/{MARKER_FILENAME}",
            "incomplete_target_rejected_by_runtime": True,
            "rerun_policy": "清理未完成目标后从源重做；源目录始终不被改写",
            "in_place_overwrite": False,
        },
    }


def _write_source_files(
    source_root: Path,
    target_root: Path,
    files: Sequence[_SourceFile],
) -> None:
    import duckdb

    conn = duckdb.connect()
    try:
        for item in files:
            _convert_file(
                conn,
                source_root / item.rel,
                target_root / item.rel,
                item.interval,
            )
    finally:
        conn.close()


def _verify_data_files(
    source_root: Path,
    target_root: Path,
    files: Sequence[_SourceFile],
) -> dict[str, int]:
    import duckdb

    conn = duckdb.connect()
    total_rows = 0
    try:
        for item in files:
            total_rows += _compare_file(
                conn,
                source_root / item.rel,
                target_root / item.rel,
                item.interval,
            )
    finally:
        conn.close()
    return {"files": len(files), "rows": total_rows}


def _minute_months(root: Path) -> list[str]:
    months: list[str] = []
    for path in sorted(
        (root / "1m" / "ts_major").glob("year=*/month=*/data.parquet")
    ):
        year = path.parent.parent.name.split("=", 1)[1]
        month = path.parent.name.split("=", 1)[1]
        months.append(f"{year}-{month}")
    return months


def _rebuild_symbol_layout(target_root: Path) -> dict[str, int]:
    months = _minute_months(target_root)
    if not months:
        return {"months": 0, "years": 0}
    stage = target_root / "_migration_symbol_stage"
    stage.mkdir(parents=True, exist_ok=False)
    years = sorted({month.split("-", 1)[0] for month in months})
    try:
        for month in months:
            stage_month((str(target_root), str(stage), month, BUCKET_CHARS))
        for year in years:
            merged_year, merged_buckets, _size, _buckets = merge_year(
                (str(target_root), str(stage), year, BUCKET_CHARS)
            )
            if merged_year != year or merged_buckets <= 0:
                raise MigrationError(f"分钟分桶重建失败：year={year}")
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    return {"months": len(months), "years": len(years)}


def _verify_symbol_layout(source_root: Path, target_root: Path) -> dict[str, int]:
    """核对重建后的 symbol_year 与源分钟主布局（键集合与全部行情值一致）。"""
    target_files = sorted(
        (target_root / "1m" / "symbol_year").glob("year=*/bucket=*/data.parquet")
    )
    source_files = sorted(
        (source_root / "1m" / "ts_major").glob("year=*/month=*/data.parquet")
    )
    if not source_files and not target_files:
        return {"files": 0}
    if not target_files and source_files:
        raise MigrationError("目标缺少重建后的 1m/symbol_year 分桶")

    import duckdb

    expected_v3 = _MINUTE_V3
    conn = duckdb.connect()
    try:
        for path in target_files:
            actual = _parquet_columns(conn, path)
            if actual != expected_v3:
                raise MigrationError(
                    f"分桶文件列不符合 v3 约定：{path}，实际 {actual!r}"
                )
            bad = conn.execute(
                "SELECT count(*) FROM read_parquet(?, hive_partitioning=false)"
                " WHERE ingest_batch_id IS NOT NULL",
                [path.as_posix()],
            ).fetchone()[0]
            if int(bad):
                raise MigrationError(f"分桶文件出现非 NULL 归属：{path}")

        target_list = [path.as_posix() for path in target_files]
        source_list = [path.as_posix() for path in source_files]
        left = ", ".join(f'"{name}"' for name in _MINUTE_V3)
        right = (
            ", ".join(f'"{name}"' for name in _MINUTE_V2)
            + ', CAST(NULL AS VARCHAR) AS "ingest_batch_id"'
        )
        forward = conn.execute(
            f"SELECT count(*) FROM ("
            f"SELECT {left} FROM read_parquet(?, hive_partitioning=false)"
            f" EXCEPT ALL SELECT {right} FROM read_parquet(?, hive_partitioning=false))",
            [target_list, source_list],
        ).fetchone()[0]
        backward = conn.execute(
            f"SELECT count(*) FROM ("
            f"SELECT {right} FROM read_parquet(?, hive_partitioning=false)"
            f" EXCEPT ALL SELECT {left} FROM read_parquet(?, hive_partitioning=false))",
            [source_list, target_list],
        ).fetchone()[0]
        if int(forward) or int(backward):
            raise MigrationError(
                "symbol_year 与源 ts_major 不一致："
                f"分桶多 {int(forward)} 行，分桶少 {int(backward)} 行"
            )
    finally:
        conn.close()
    return {"files": len(target_files)}


def _verify_meta(source_root: Path, target_root: Path) -> None:
    schema_path = target_root / "_meta" / "schema.json"
    if not schema_path.is_file():
        raise MigrationError(f"目标缺少结构说明：{schema_path}")
    payload = json.loads(schema_path.read_text(encoding="utf-8"))
    if payload.get("schema_version") != 3:
        raise MigrationError(
            f"目标结构说明版本不是 v3：{payload.get('schema_version')!r}"
        )
    columns = payload.get("columns") or {}
    if columns.get("1m") != list(_MINUTE_V3) or columns.get("d") != list(_DAILY_V3):
        raise MigrationError("目标结构说明列定义与 v3 不一致")
    attribution = payload.get("attribution")
    if not isinstance(attribution, dict) or attribution.get("column") != "ingest_batch_id":
        raise MigrationError("目标结构说明缺少 ingest_batch_id 归属说明")


def _retry_identity(root: Path, marker: dict[str, Any]) -> str:
    """绑定任务和中断时的目录清单，拒绝重跑时挪动新增文件或外部链接。"""
    digest = hashlib.sha256()
    fields = ("state_version", "schema_version", "source_root", "target_root", "started_at")
    digest.update(json.dumps([marker[key] for key in fields]).encode())
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or path.is_junction():
            raise MigrationError(f"迁移目标包含外部链接：{path}")
        if path == _marker_path(root):
            continue
        stat = path.stat()
        entry = [path.relative_to(root).as_posix(), stat.st_dev, stat.st_ino]
        if not path.is_dir():
            entry.extend([stat.st_size, stat.st_mtime_ns])
        digest.update(json.dumps(entry).encode())
    return digest.hexdigest()


def _clear_incomplete_target(target_root: Path) -> None:
    """隔离原目录，保留中断产物和未知文件，禁止递归删除。"""
    from uuid import uuid4
    target_root.rename(target_root.with_name(f"{target_root.name}.incomplete-{uuid4().hex}"))


def _base_marker(source_root: Path, target_root: Path, status: str) -> dict[str, Any]:
    return {
        "state_version": MIGRATION_STATE_VERSION,
        "schema_version": 3,
        "status": status,
        "source_root": str(source_root),
        "target_root": str(target_root),
        "updated_at": _utc_now(),
    }


def migrate_market_attribution(
    source: str | Path,
    target: str | Path,
    *,
    with_symbols: bool | None = None,
) -> dict[str, Any]:
    """执行离线 v2→v3 迁移；成功后才发布 complete 标记。"""
    inventory = inventory_migration(source, target)
    source_root = Path(inventory["source_root"])
    target_root = Path(inventory["target_root"])
    state = str(inventory["target_state"])
    if state == "complete":
        verified = verify_migration(source_root, target_root)
        return {"status": "already_complete", **verified}
    if target_root.exists() and state == "in_progress":
        saved = _read_marker(target_root)
        expected = _base_marker(source_root, target_root, "in_progress")
        if (
            not saved
            or any(saved.get(k) != v for k, v in expected.items() if k != "updated_at")
            or not saved.get("started_at")
        ):
            raise MigrationError("未完成迁移的路径或版本不匹配，拒绝清理")
        if any(
            p.name not in {"1m", "d", "_meta", "_migration_symbol_stage"} or p.is_symlink()
            for p in target_root.iterdir()
        ):
            raise MigrationError("目标包含未知文件，拒绝清理")
        if saved.get("retry_identity") != _retry_identity(target_root, saved):
            raise MigrationError("迁移任务身份或目录清单不符，拒绝移动未完成目标")
        _clear_incomplete_target(target_root)
    target_root.mkdir(parents=True, exist_ok=True)
    marker = _base_marker(source_root, target_root, "in_progress")
    marker["started_at"] = _utc_now()
    _write_marker(target_root, marker)

    if with_symbols is None:
        with_symbols = (source_root / "_meta" / "symbols.json").is_file()
    files = _discover_source_files(source_root)
    try:
        _write_source_files(source_root, target_root, files)
        data_summary = _verify_data_files(source_root, target_root, files)
        layout_summary = _rebuild_symbol_layout(target_root)
        write_meta(
            market_root=target_root,
            with_symbols=bool(with_symbols),
            schema_version=3,
        )
        # 完成标记发布前做完整复核（数据、副布局、结构说明）。
        _verify_data_files(source_root, target_root, files)
        layout_verify = _verify_symbol_layout(source_root, target_root)
        _verify_meta(source_root, target_root)
    except Exception:
        # 未完成目标保留 in_progress 标记，运行时拒绝；源目录从未被修改。
        current = _read_marker(target_root)
        if current == marker:
            marker["retry_identity"] = _retry_identity(target_root, marker)
            marker["updated_at"] = _utc_now()
            _write_marker(target_root, marker)
        raise

    marker.update(
        {
            "status": "complete",
            "completed_at": _utc_now(),
            "source_schema_version": 2,
            "target_schema_version": 3,
            "files": data_summary["files"],
            "rows": data_summary["rows"],
            "symbol_layout": layout_summary,
            "verified_symbol_layout_files": layout_verify["files"],
            "legacy_rows_attribution": "NULL (unknown; rejected by backtest)",
        }
    )
    _write_marker(target_root, marker)
    return {
        "status": "migrated",
        "source_root": str(source_root),
        "target_root": str(target_root),
        "files": data_summary["files"],
        "rows": data_summary["rows"],
        "symbol_layout": layout_summary,
        "with_symbols": bool(with_symbols),
    }


def verify_migration(
    source: str | Path,
    target: str | Path,
) -> dict[str, Any]:
    """只读核对一个已标记 complete 的 v3 目标与 v2 源库。"""
    source_root, target_root = _resolve_pair(source, target)
    _source_schema_version(source_root)
    marker = _read_marker(target_root)
    if marker is None:
        raise MigrationError(
            f"目标目录缺少迁移完成标记：{_marker_path(target_root)}"
        )
    if marker.get("status") != "complete":
        raise MigrationError(
            f"目标迁移尚未完成（status={marker.get('status')!r}）"
        )
    files = _discover_source_files(source_root)
    data_summary = _verify_data_files(source_root, target_root, files)
    layout_summary = _verify_symbol_layout(source_root, target_root)
    _verify_meta(source_root, target_root)
    return {
        "source_root": str(source_root),
        "target_root": str(target_root),
        "files": data_summary["files"],
        "rows": data_summary["rows"],
        "symbol_layout_files": layout_summary["files"],
        "schema_version": 3,
    }


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python scripts/migrate_market_attribution.py",
        description="离线把 v2 行情库迁移到 v3（旧行 ingest_batch_id=NULL）",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (
        ("inventory", "盘点容量、备份/恢复点与目标状态（只读）"),
        ("migrate", "执行离线迁移并校验，成功后发布完成标记"),
        ("verify", "只读核对已完成的 v3 目标"),
    ):
        command = sub.add_parser(name, help=help_text)
        command.add_argument("--source", required=True, help="v2 源行情库目录（只读）")
        command.add_argument("--target", required=True, help="独立的 v3 目标目录")
        if name == "migrate":
            command.add_argument(
                "--with-symbols",
                action="store_true",
                help="同时重建 _meta/symbols.json（默认仅在源存在时重建）",
            )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        if args.command == "inventory":
            result = inventory_migration(args.source, args.target)
        elif args.command == "migrate":
            result = migrate_market_attribution(
                args.source,
                args.target,
                with_symbols=True if getattr(args, "with_symbols", False) else None,
            )
        else:
            result = verify_migration(args.source, args.target)
    except (MigrationError, ValueError) as exc:
        print(f"失败：{exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":  # pragma: no cover - 入口
    raise SystemExit(main())
