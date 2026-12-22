"""把 v1 行情库原地迁移到 v2：K 线 ``ts`` 从开始时刻统一为 UTC 收盘时刻。

迁移对象（全部是 Parquet 数据文件）::

    1m/ts_major/year=*/month=*/data.parquet          ts + 1 分钟
    1m/symbol_year/year=*/bucket=*/data.parquet      ts + 1 分钟
    1m/_delta/date=*/*.parquet                       ts + 1 分钟（data 与旧 part）
    d/ts_major/data.parquet                          ts + 7 小时（交易日 15:00 上海 = 07:00 UTC）
    d/_delta/date=*/*.parquet                        ts + 7 小时

为什么按这个量：v1 的 1m 是数据源的结束时刻回退 1 分钟后的开始时刻，日线是 UTC 零点；
策略契约要求 ``ts`` 是收盘时刻。改写是逐文件写 ``.tmp`` 后 ``os.replace``，中途失败时
该文件仍是旧的完整文件，重跑按 Parquet 的 min/max 识别已迁移文件，不会重复加偏移。

使用（本机实际执行过的顺序）：:

    cd backend

    # 0. 先由运维把整库完整复制到另一个根目录，并确保没有进程写旧库
    # 1. 校验备份逐文件 SHA-256、写迁移清单、检查分区边界（不改数据）
    python scripts/migrate_market_time.py prepare --backup-root D:/data/market.v1-backup-20261218

    # 2. 原地逐文件重写；已迁移文件自动跳过（--dry-run 只看计划）
    python scripts/migrate_market_time.py apply \
        --backup-root D:/data/market.v1-backup-20261218 --jobs 3

    # 3. 全部文件成功后重建 _meta（含 symbols.json），把 schema_version 写成 2
    python scripts/migrate_market_time.py finalize --backup-root D:/data/market.v1-backup-20261218

    # 4. 逐行核对全部 Parquet 与备份（ts 已精确平移、其余列逐值一致）并核对 _meta
    python scripts/migrate_market_time.py verify \
        --backup-root D:/data/market.v1-backup-20261218 --jobs 3

备份目录必须与行情库根目录不同且不在其内部。脚本不删除备份；验收后是否清交由维护者决定。
本脚本只做**数值平移 + 重建元数据**，不会按策略或样本筛选标的。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import get_settings  # noqa: E402

#: 本脚本只做 v1→v2：pin 住目标版本，避免后续 schema v3 把旧迁移的校验口径带跑。
TARGET_SCHEMA_VERSION = 2

__all__ = [
    "apply_migration",
    "build_manifest",
    "finalize_migration",
    "main",
    "verify_migration",
]

#: v1 里 1m 用开始时刻；v2 收盘 = 开始 + 1 分钟。
MINUTE_SHIFT = timedelta(minutes=1)
#: v1 日线是交易日 00:00 UTC；v2 收盘 = 上海 15:00 = UTC 07:00。
DAILY_SHIFT = timedelta(hours=7)
#: 只扫描这五个数据目录；_meta 不是数据文件，由 build_meta 重建。
_DATA_DIRS = (
    "1m/ts_major",
    "1m/symbol_year",
    "1m/_delta",
    "d/ts_major",
    "d/_delta",
)


@dataclass(frozen=True, slots=True)
class DataFile:
    """迁移清单中的一个 Parquet 文件（记录 v1 原始事实，供断点续跑 / 验证）。"""

    path: str
    interval: str
    rows: int
    size: int
    sha256: str
    min_ts: str | None
    max_ts: str | None


@dataclass(frozen=True, slots=True)
class MigrationReport:
    """一次 apply / verify 的摘要。"""

    total: int
    rewritten: int
    already_done: int
    failed: int = 0


def _interval_for(rel: str) -> str:
    head = rel.split("/", 1)[0]
    if head not in {"1m", "d"}:
        raise ValueError(f"不认识的行情文件路径：{rel}")
    return head


def _shift_for(interval: str) -> timedelta:
    return MINUTE_SHIFT if interval == "1m" else DAILY_SHIFT


def _shift_sql(interval: str) -> str:
    return "INTERVAL 1 MINUTE" if interval == "1m" else "INTERVAL 7 HOURS"


def _shifted(dt: datetime, interval: str) -> datetime:
    return dt + _shift_for(interval)


def _parse_ts(value: str | None) -> datetime | None:
    if value is None:
        return None
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(UTC).replace(tzinfo=None)
    return parsed


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat(sep=" ") if dt is not None else None


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(8 * 1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _hash_tree(root: Path, workers: int) -> dict[str, tuple[int, str]]:
    """``相对路径 -> (字节数, SHA-256)``；包含 `_meta` 在内的全部普通文件。"""
    paths = sorted(path for path in root.rglob("*") if path.is_file())

    def work(path: Path) -> tuple[str, int, str]:
        return path.relative_to(root).as_posix(), path.stat().st_size, _sha256(path)

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        rows = list(pool.map(work, paths))
    return {rel: (size, digest) for rel, size, digest in rows}


def _parquet_stats(path: Path) -> tuple[int, datetime | None, datetime | None]:
    """用 Parquet 元数据取 (行数, min(ts), max(ts))；统计缺失时退回扫 ts 列。"""
    import duckdb

    conn = duckdb.connect()
    try:
        row = conn.execute(
            "SELECT sum(row_group_num_rows), min(stats_min), max(stats_max)"
            " FROM parquet_metadata(?) WHERE path_in_schema = 'ts'",
            [path.as_posix()],
        ).fetchone()
        rows = int(row[0]) if row and row[0] is not None else 0
        if rows == 0:
            return 0, None, None
        first = _as_naive_datetime(row[1]) if row else None
        last = _as_naive_datetime(row[2]) if row else None
        if first is None or last is None:
            fallback = conn.execute(
                "SELECT min(ts), max(ts) FROM read_parquet(?)", [path.as_posix()]
            ).fetchone()
            first = _as_naive_datetime(fallback[0]) if fallback else None
            last = _as_naive_datetime(fallback[1]) if fallback else None
        return rows, first, last
    finally:
        conn.close()


def _as_naive_datetime(value: Any) -> datetime | None:
    if value is None:
        return None
    parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(UTC).replace(tzinfo=None)
    return parsed


def _discover_files(market_root: Path) -> list[str]:
    found: set[str] = set()
    for name in _DATA_DIRS:
        base = market_root / name
        if base.is_dir():
            for path in base.rglob("*.parquet"):
                found.add(path.relative_to(market_root).as_posix())
    return sorted(found)


def _require_v1_schema(market_root: Path) -> None:
    schema_path = market_root / "_meta" / "schema.json"
    if not schema_path.is_file():
        raise ValueError(f"找不到 v1 结构说明：{schema_path}")
    payload = json.loads(schema_path.read_text(encoding="utf-8"))
    version = payload.get("schema_version")
    if version != 1:
        raise ValueError(
            f"prepare 只接受 v1 行情库，当前 schema_version={version!r}；"
            "已迁移的数据请直接运行 verify。"
        )


def build_manifest(market_root: Path, backup_root: Path, workers: int = 8) -> dict[str, Any]:
    """逐文件 SHA-256 校验备份与原地库一致，并记录迁移所需的 v1 元数据。"""
    root = market_root.resolve()
    backup = backup_root.resolve()
    if root == backup or backup.is_relative_to(root) or root.is_relative_to(backup):
        raise ValueError("备份目录必须与行情库分开，不能相同或互相嵌套")
    _require_v1_schema(root)

    current = _hash_tree(root, workers)
    saved = _hash_tree(backup, workers)
    if current.keys() != saved.keys():
        missing = sorted(saved.keys() - current.keys())[:5]
        extra = sorted(current.keys() - saved.keys())[:5]
        raise RuntimeError(f"备份文件集合不一致：备份缺 {missing}，备份多 {extra}")
    mismatched = [rel for rel in sorted(current) if current[rel] != saved[rel]]
    if mismatched:
        raise RuntimeError(
            f"备份校验失败：{len(mismatched)} 个文件大小或 SHA-256 不一致，"
            f"例如 {mismatched[:5]}"
        )

    files: list[DataFile] = []
    for rel in _discover_files(root):
        path = root / rel
        size, digest = current[rel]
        rows, first, last = _parquet_stats(path)
        files.append(
            DataFile(
                path=rel,
                interval=_interval_for(rel),
                rows=rows,
                size=size,
                sha256=digest,
                min_ts=_iso(first),
                max_ts=_iso(last),
            )
        )

    return {
        "schema_version": 1,
        "target_schema_version": TARGET_SCHEMA_VERSION,
        "created_at": datetime.now(UTC).isoformat(),
        "market_root": str(root),
        "backup_root": str(backup),
        "tree_files": len(current),
        "data_files": [asdict(item) for item in files],
    }


def _load_manifest(path: Path) -> list[DataFile]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("schema_version") != 1:
        raise ValueError("迁移清单不是 v1 行情库的清单")
    if payload.get("target_schema_version") != TARGET_SCHEMA_VERSION:
        raise ValueError("迁移清单与当前代码的 schema_version 不一致")
    return [DataFile(**item) for item in payload["data_files"]]


def _file_state(entry: DataFile, market_root: Path) -> str:
    """按 v1 min/max 与 v2 应有 min/max 判断文件状态；异常状态直接拒绝猜。"""
    path = market_root / entry.path
    if not path.is_file():
        return "missing"
    rows, first, last = _parquet_stats(path)
    if rows != entry.rows:
        return "other"
    old_first = _parse_ts(entry.min_ts)
    old_last = _parse_ts(entry.max_ts)
    if old_first is None or old_last is None:
        return "original"
    if first == old_first and last == old_last:
        return "original"
    if first == _shifted(old_first, entry.interval) and last == _shifted(old_last, entry.interval):
        return "migrated"
    return "other"


def _check_boundary(entry: DataFile) -> None:
    """收盘时间平移后仍必须落在原分区里；若不是，拒绝自动迁移。"""
    old_first = _parse_ts(entry.min_ts)
    old_last = _parse_ts(entry.max_ts)
    if old_first is None or old_last is None:
        return
    new_first = _shifted(old_first, entry.interval)
    new_last = _shifted(old_last, entry.interval)
    parts = entry.path.split("/")

    if entry.path.startswith("1m/ts_major/"):
        year = int(parts[2].split("=", 1)[1])
        month = int(parts[3].split("=", 1)[1])
        for value in (new_first, new_last):
            if (value.year, value.month) != (year, month):
                raise RuntimeError(f"平移后跨月，需要重新分区：{entry.path} @ {value}")
    elif entry.path.startswith("1m/symbol_year/"):
        year = int(parts[2].split("=", 1)[1])
        for value in (new_first, new_last):
            if value.year != year:
                raise RuntimeError(f"平移后跨年，需要重新分区：{entry.path} @ {value}")
    elif entry.path.startswith("d/_delta/") or entry.path.startswith("1m/_delta/"):
        date_part = parts[2].split("=", 1)[1]
        for value in (new_first, new_last):
            if value.date().isoformat() != date_part:
                raise RuntimeError(f"平移后跨 UTC 日，需要重新分区：{entry.path} @ {value}")


def _daily_has_non_midnight_times(path: Path) -> bool:
    """v1 日线必须全是交易日 00:00 UTC；否则不能套用 +7h 的固定规则。"""
    import duckdb

    conn = duckdb.connect()
    try:
        row = conn.execute(
            "SELECT count(*) FROM read_parquet(?) WHERE CAST(ts AS TIME) <> TIME '00:00:00'",
            [path.as_posix()],
        ).fetchone()
        return bool(row and int(row[0]))
    finally:
        conn.close()


def _preflight(
    entries: Sequence[DataFile],
    market_root: Path,
) -> tuple[list[DataFile], list[DataFile]]:
    """只读检查：返回 (待重写, 已迁移)，任何异常都在第一次写盘前报出来。"""
    pending: list[DataFile] = []
    done: list[DataFile] = []
    for entry in entries:
        state = _file_state(entry, market_root)
        if state == "migrated":
            done.append(entry)
            continue
        if state != "original":
            raise RuntimeError(f"文件既不是 v1 原样也不是 v2 已迁移状态（{state}）：{entry.path}")
        _check_boundary(entry)
        if entry.interval == "d" and entry.rows and _daily_has_non_midnight_times(
            market_root / entry.path
        ):
            raise RuntimeError(f"v1 日线存在非 00:00 UTC 的时间，不能按固定 +7h 迁移：{entry.path}")
        pending.append(entry)
    return pending, done


def _rewrite_file(
    market_root: Path,
    entry: DataFile,
    *,
    threads: int,
    memory_limit: str,
) -> tuple[str, int]:
    """重写一个 Parquet：所有列逐行原样、只平移 ``ts``；原子替换原文件。"""
    import duckdb

    src = market_root / entry.path
    tmp = src.with_name(f"{src.name}.v2.tmp")
    if tmp.exists():
        tmp.unlink()
    escaped_tmp = tmp.as_posix().replace("'", "''")
    conn = duckdb.connect()
    try:
        conn.execute("SET preserve_insertion_order=true")
        conn.execute(f"SET threads={int(threads)}")
        conn.execute(f"SET memory_limit='{memory_limit}'")
        conn.execute(
            f"COPY (SELECT * REPLACE (ts + {_shift_sql(entry.interval)} AS ts)"
            " FROM read_parquet(?))"
            f" TO '{escaped_tmp}' (FORMAT PARQUET, COMPRESSION ZSTD)",
            [src.as_posix()],
        )
        rows, first, last = _parquet_stats(tmp)
        old_first = _parse_ts(entry.min_ts)
        old_last = _parse_ts(entry.max_ts)
        good = rows == entry.rows
        if old_first is not None and old_last is not None:
            good = (
                good
                and first == _shifted(old_first, entry.interval)
                and last == _shifted(old_last, entry.interval)
            )
        if not good:
            raise RuntimeError(f"临时文件核对失败，原文件未替换：{entry.path}")
        size = tmp.stat().st_size
        os.replace(tmp, src)
        return entry.path, size
    finally:
        conn.close()
        if tmp.exists():
            tmp.unlink()


def apply_migration(
    market_root: Path,
    backup_root: Path,
    manifest_path: Path,
    *,
    jobs: int = 3,
    threads: int = 4,
    memory_limit: str = "3GB",
    dry_run: bool = False,
) -> MigrationReport:
    """校验状态后并行重写尚未迁移的文件；可重复执行（按文件断点续跑）。"""
    if not (backup_root / "1m" / "ts_major").is_dir():
        raise ValueError(f"备份目录不像完整行情库：{backup_root}")
    entries = _load_manifest(manifest_path)
    pending, done = _preflight(entries, market_root)
    print(
        f"v1 文件 {len(entries)}：待重写 {len(pending)}，已迁移 {len(done)}",
        flush=True,
    )
    if dry_run:
        return MigrationReport(total=len(entries), rewritten=0, already_done=len(done))

    rewritten = 0
    failed = 0
    started = time.time()
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        futures = {
            pool.submit(
                _rewrite_file,
                market_root,
                entry,
                threads=threads,
                memory_limit=memory_limit,
            ): entry
            for entry in pending
        }
        for index, future in enumerate(as_completed(futures), start=1):
            entry = futures[future]
            try:
                _path, size = future.result()
            except Exception as exc:  # noqa: BLE001 - 单个文件失败后汇总，不掩盖已成功文件
                failed += 1
                print(f"[失败] {entry.path}: {exc}", file=sys.stderr, flush=True)
            else:
                rewritten += 1
                print(
                    f"[{index}/{len(pending)}] {entry.path} → {size / 1024**2:,.1f} MiB",
                    flush=True,
                )
            if index % 25 == 0 or index == len(pending):
                print(
                    f"进度 {index}/{len(pending)}，用时 {time.time() - started:,.0f}s",
                    flush=True,
                )

    if failed:
        raise RuntimeError(f"{failed} 个文件迁移失败；原文件只在临时文件核对通过后才会替换")
    return MigrationReport(total=len(entries), rewritten=rewritten, already_done=len(done))


def finalize_migration(
    market_root: Path,
    backup_root: Path,
    manifest_path: Path,
) -> dict[str, object]:
    """所有数据文件已迁移后，重建 v2 的 ``_meta``（包括 symbols.json）。"""
    if not backup_root.is_dir():
        raise ValueError(f"备份目录不存在：{backup_root}")
    entries = _load_manifest(manifest_path)
    states = [_file_state(entry, market_root) for entry in entries]
    invalid = [
        entry.path
        for entry, state in zip(entries, states, strict=True)
        if state not in {"migrated", "original"} or state == "original" and entry.rows
    ]
    if invalid:
        raise RuntimeError(f"仍有 {len(invalid)} 个文件未迁移，先执行 apply：{invalid[:5]}")
    # 空文件没有 ts 可判，状态 original 视为已完成；其余 original 不应存在。
    from scripts.build_meta import write_meta

    return write_meta(
        market_root=market_root, with_symbols=True, schema_version=TARGET_SCHEMA_VERSION
    )


def _verify_one_file(
    market_root: Path,
    backup_root: Path,
    entry: DataFile,
    *,
    threads: int,
    memory_limit: str,
) -> tuple[str, int, int]:
    """按行序成对扫描：检查所有原始列与 ``ts`` 的精确平移。

    用 DuckDB 的 ``POSITIONAL JOIN`` 按扫描位置配对两侧文件，避免对大文件做
    全列哈希连接（实测会把十几 GB 溢写到磁盘，验证比迁移本身还慢）。
    """
    import duckdb

    actual = market_root / entry.path
    original = backup_root / entry.path
    rows, first, last = _parquet_stats(actual)
    expected_min = _shifted(_parse_ts(entry.min_ts), entry.interval) if entry.min_ts else None
    expected_max = _shifted(_parse_ts(entry.max_ts), entry.interval) if entry.max_ts else None
    if rows != entry.rows or first != expected_min or last != expected_max:
        return entry.path, rows, max(rows, 1)

    conn = duckdb.connect()
    try:
        conn.execute(f"SET threads={int(threads)}")
        conn.execute(f"SET memory_limit='{memory_limit}'")
        columns = [
            str(row[0])
            for row in conn.execute(
                "DESCRIBE SELECT * FROM read_parquet(?)", [original.as_posix()]
            ).fetchall()
        ]
        other_columns = [name for name in columns if name != "ts"]
        n_columns = ", ".join(
            f"{_quote_ident(name)} AS {_quote_ident(f'n_{name}')}" for name in other_columns
        )
        b_columns = ", ".join(
            f"{_quote_ident(name)} AS {_quote_ident(f'b_{name}')}" for name in other_columns
        )
        comparisons = [
            f"n.{_quote_ident(f'n_{name}')} IS DISTINCT FROM b.{_quote_ident(f'b_{name}')}"
            for name in other_columns
        ]
        comparisons.extend(
            [
                "n.n_rn IS DISTINCT FROM b.b_rn",
                f"n.n_ts IS DISTINCT FROM b.b_ts + {_shift_sql(entry.interval)}",
            ]
        )
        sql = (
            "SELECT count(*) AS checked,"
            f" count(*) FILTER (WHERE {' OR '.join(comparisons)}) AS bad"
            f" FROM (SELECT file_row_number AS n_rn, ts AS n_ts, {n_columns}"
            " FROM read_parquet(?, file_row_number=true)) n"
            " POSITIONAL JOIN (SELECT file_row_number AS b_rn, ts AS b_ts,"
            f" {b_columns} FROM read_parquet(?, file_row_number=true)) b"
            " WHERE n.n_rn = b.b_rn"
        )
        checked, bad = conn.execute(sql, [actual.as_posix(), original.as_posix()]).fetchone()
        checked_count = int(checked or 0)
        if checked_count != entry.rows:
            return entry.path, checked_count, max(entry.rows, 1)
        return entry.path, checked_count, int(bad or 0)
    finally:
        conn.close()


def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _verify_meta(market_root: Path, backup_root: Path, entries: Sequence[DataFile]) -> list[str]:
    """核对 schema_version、逐月统计与可选的标的索引（不信任生成器的自述）。"""
    errors: list[str] = []
    meta_root = market_root / "_meta"
    schema = json.loads((meta_root / "schema.json").read_text(encoding="utf-8"))
    if schema.get("schema_version") != TARGET_SCHEMA_VERSION:
        errors.append(f"schema_version={schema.get('schema_version')!r}")
    if schema.get("time", {}).get("bar_ts") != "close":
        errors.append("schema.json 的 time.bar_ts 不是 close")

    monthly: dict[str, list[DataFile]] = {}
    for entry in entries:
        parts = entry.path.split("/")
        if entry.path.startswith("1m/ts_major/") and len(parts) == 5:
            month = f"{parts[2].split('=', 1)[1]}-{parts[3].split('=', 1)[1]}"
            monthly.setdefault(month, []).append(entry)
    found_months = {
        path.stem.removeprefix("month=") for path in meta_root.glob("month=*.json")
    }
    if found_months != monthly.keys():
        errors.append(
            f"month=*.json 集合不一致：缺 {sorted(monthly.keys() - found_months)[:3]}，"
            f"多 {sorted(found_months - monthly.keys())[:3]}"
        )

    for month, month_entries in monthly.items():
        payload = json.loads((meta_root / f"month={month}.json").read_text(encoding="utf-8"))
        expected_rows = sum(item.rows for item in month_entries)
        expected_first = min(
            _shifted(_parse_ts(item.min_ts), item.interval)
            for item in month_entries
            if item.min_ts is not None
        )
        expected_last = max(
            _shifted(_parse_ts(item.max_ts), item.interval)
            for item in month_entries
            if item.max_ts is not None
        )
        if int(payload["rows"]) != expected_rows:
            errors.append(f"month={month} rows 与迁移清单不一致")
        if _parse_ts(payload["first_ts"]) != expected_first:
            errors.append(f"month={month} first_ts 与 v1 收盘平移预期不一致")
        if _parse_ts(payload["last_ts"]) != expected_last:
            errors.append(f"month={month} last_ts 与 v1 收盘平移预期不一致")
        actual_size = sum((market_root / item.path).stat().st_size for item in month_entries)
        if int(payload.get("bytes", -1)) != actual_size:
            errors.append(f"month={month} bytes 与当前文件不一致")

    backup_symbols_path = backup_root / "_meta" / "symbols.json"
    new_symbols_path = meta_root / "symbols.json"
    if backup_symbols_path.is_file():
        if not new_symbols_path.is_file():
            errors.append("原库有 symbols.json，迁移后缺失")
        else:
            old_symbols = json.loads(backup_symbols_path.read_text(encoding="utf-8"))
            new_symbols = json.loads(new_symbols_path.read_text(encoding="utf-8"))
            old_by_key = {
                (str(item["mic"]), str(item["symbol"])): item for item in old_symbols
            }
            new_by_key = {
                (str(item["mic"]), str(item["symbol"])): item for item in new_symbols
            }
            if old_by_key.keys() != new_by_key.keys():
                errors.append("symbols.json 的标的集合与备份不一致")
            else:
                for key, old in old_by_key.items():
                    new = new_by_key[key]
                    if int(new["rows"]) != int(old["rows"]):
                        errors.append(f"symbols.json {key} rows 不一致")
                        break
                    if _parse_ts(new["first_ts"]) != _shifted(
                        _parse_ts(old["first_ts"]), "1m"
                    ) or _parse_ts(new["last_ts"]) != _shifted(_parse_ts(old["last_ts"]), "1m"):
                        errors.append(f"symbols.json {key} 首末时间不是 +1 分钟")
                        break
    return errors


def verify_migration(
    market_root: Path,
    backup_root: Path,
    manifest_path: Path,
    *,
    jobs: int = 3,
    threads: int = 4,
    memory_limit: str = "3GB",
) -> MigrationReport:
    """全量逐行核对所有数据文件，并独立核对 ``_meta``。"""
    entries = _load_manifest(manifest_path)
    failed = 0
    checked = 0
    started = time.time()
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        futures = {
            pool.submit(
                _verify_one_file,
                market_root,
                backup_root,
                entry,
                threads=threads,
                memory_limit=memory_limit,
            ): entry
            for entry in entries
        }
        for index, future in enumerate(as_completed(futures), start=1):
            entry = futures[future]
            try:
                path, checked_rows, bad_rows = future.result()
            except Exception as exc:  # noqa: BLE001 - 汇总所有失败后统一抛
                failed += 1
                print(f"[失败] {entry.path}: {exc}", file=sys.stderr, flush=True)
                continue
            checked += checked_rows
            if bad_rows:
                failed += 1
                print(f"[不一致] {path}: {bad_rows:,} 行", file=sys.stderr, flush=True)
            if index % 25 == 0 or index == len(entries):
                print(
                    f"核对 {index}/{len(entries)} 个文件，用时 {time.time() - started:,.0f}s",
                    flush=True,
                )

    meta_errors = _verify_meta(market_root, backup_root, entries)
    for message in meta_errors:
        print(f"[_meta 不一致] {message}", file=sys.stderr)
    failed += len(meta_errors)
    return MigrationReport(total=len(entries), rewritten=checked, already_done=0, failed=failed)


def _default_manifest(backup_root: Path) -> Path:
    return backup_root.parent / f"{backup_root.name}.migration-manifest.json"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python scripts/migrate_market_time.py",
        description="v1 行情库 → v2：原地把 K 线 ts 从开始时刻改成 UTC 收盘时刻",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (
        ("prepare", "校验备份并写迁移清单（不改数据）"),
        ("apply", "原地重写 Parquet（可断点续跑）"),
        ("finalize", "全部重写成功后重建 _meta 与 symbols.json"),
        ("verify", "逐行核对全部 Parquet 与 _meta 对照备份"),
    ):
        sub = subparsers.add_parser(name, help=help_text)
        sub.add_argument("--market-root", default=None, help="默认 Settings.market_root")
        sub.add_argument("--backup-root", required=True, help="完整 v1 备份根目录")
        sub.add_argument(
            "--manifest", default=None, help="默认备份目录旁的 .migration-manifest.json"
        )
        if name in {"prepare", "apply", "verify"}:
            sub.add_argument("--jobs", type=int, default=3, help="并行文件数 / 哈希线程数")
        if name in {"apply", "verify"}:
            sub.add_argument("--threads", type=int, default=4, help="每个 DuckDB 连接的线程数")
            sub.add_argument("--memory-limit", default="3GB", help="每个 DuckDB 连接的内存上限")
        if name == "apply":
            sub.add_argument("--dry-run", action="store_true", help="只检查并打印待重写数量")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    market_root = Path(args.market_root) if args.market_root else get_settings().market_root
    backup_root = Path(args.backup_root)
    manifest_path = Path(args.manifest) if args.manifest else _default_manifest(backup_root)

    if args.command == "prepare":
        manifest = build_manifest(market_root, backup_root, workers=args.jobs)
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        total_rows = sum(int(item["rows"]) for item in manifest["data_files"])
        print(
            f"备份 SHA-256 对账通过：{manifest['tree_files']} 个文件；"
            f"数据文件 {len(manifest['data_files'])} 个、{total_rows:,} 行；清单 {manifest_path}"
        )
        return 0

    if args.command == "apply":
        report = apply_migration(
            market_root,
            backup_root,
            manifest_path,
            jobs=args.jobs,
            threads=args.threads,
            memory_limit=args.memory_limit,
            dry_run=args.dry_run,
        )
        print(
            f"apply 完成：重写 {report.rewritten}，本来已迁移 {report.already_done}，"
            f"合计 {report.total}"
        )
        return 0

    if args.command == "finalize":
        info = finalize_migration(market_root, backup_root, manifest_path)
        print(f"_meta v2 已重建：{info}")
        return 0

    if args.command == "verify":
        report = verify_migration(
            market_root,
            backup_root,
            manifest_path,
            jobs=args.jobs,
            threads=args.threads,
            memory_limit=args.memory_limit,
        )
        print(
            f"verify：{report.total} 个文件、{report.rewritten:,} 行逐行核对，"
            f"失败项 {report.failed}"
        )
        return 0 if report.failed == 0 else 1

    raise SystemExit(f"未知子命令：{args.command}")


if __name__ == "__main__":  # pragma: no cover - 入口
    raise SystemExit(main())
