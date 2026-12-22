"""只读核查行情复权存量、来源边界与回测结果包影响（issue #69）。

本工具只做只读盘点：不运行 merge / 重建 / 迁移，不写回任何行情行或结果包，不请求外部
数据源，也不输出凭据或整批行情。所有汇总均来自：

- ``Settings.market_root`` 下 ``_meta`` 的元数据（结构说明、月份统计、分桶状态、
  批次账本）与 Parquet 文件级元数据；
- 需要内容归纳时使用内存 DuckDB（``read_parquet(..., hive_partitioning=false)``）
  直接只读查询原文件，临时目录指向独立工作目录；
- 可选的一个或多个已发布回测结果根目录（只读 ``manifest.json``）。

输出 JSON（stdout）包含：取证时间与访问状态、库存盘点（主布局 / 分桶副本 / delta /
遗留 part 物理副本、逻辑行情与物理副本区分、delta 与主布局的新增 / 修订 / 已合并重复
分类、v3 归属覆盖与账本汇总）、来源与时间边界、结果包影响清单，以及待人工补充的样本
证据要求。无法访问行情库或结果目录时仍输出摘要，并把对应项标记为不可访问 / 未知，
不把历史观察值当作本次实测。

用法::

    cd backend
    python scripts/audit_market_adjustment.py
    python scripts/audit_market_adjustment.py --results-root '<结果根目录>' \\
        --results-root '<另一个>'
    python scripts/audit_market_adjustment.py --metadata-only

``--metadata-only`` 只读 ``_meta`` 与 Parquet 元数据（行数、字节、时间范围、列），
不做内容扫描（标的总覆盖与 delta 对比标为未执行）；默认执行完整只读归纳。
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import get_settings  # noqa: E402
from app.services.market_ledger import MarketLedger, _payload_to_record  # noqa: E402

__all__ = [
    "AUDIT_TOOL_VERSION",
    "audit_market_adjustment",
    "main",
]

AUDIT_TOOL_VERSION = 1

_MINUTE_BASE_COLUMNS: tuple[str, ...] = (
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
_DAILY_BASE_COLUMNS: tuple[str, ...] = (*_MINUTE_BASE_COLUMNS, "bar_count")
_ATTRIBUTION_COLUMN = "ingest_batch_id"

#: 增量分区内出现的旧 UUID part 仅在缺少规范 ``data.parquet`` 时才是生效文件（#62）。
_DELTA_PART_PREFIX = "part-"
_CANONICAL_PART_NAME = "data.parquet"


@dataclass(frozen=True, slots=True)
class _LayoutSpec:
    name: str
    interval: str
    role: str
    base: str
    partition_glob: str | None
    legacy_parts_active: bool


_LAYOUTS: tuple[_LayoutSpec, ...] = (
    _LayoutSpec("d/ts_major", "d", "primary", "d/ts_major", None, False),
    _LayoutSpec("1m/ts_major", "1m", "primary", "1m/ts_major", "year=*/month=*", False),
    _LayoutSpec(
        "1m/symbol_year",
        "1m",
        "derived_copy",
        "1m/symbol_year",
        "year=*/bucket=*",
        False,
    ),
    _LayoutSpec("d/_delta", "d", "delta", "d/_delta", "date=*", True),
    _LayoutSpec("1m/_delta", "1m", "delta", "1m/_delta", "date=*", True),
)


@dataclass(slots=True)
class _LayoutFiles:
    spec: _LayoutSpec
    partition_dirs: list[Path]
    active: list[Path]
    ignored_legacy: list[Path]
    unexpected: list[Path]
    temp_files: list[Path]


def _utc_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _ts_text(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat(sep=" ")
    return str(value)


def _bytes_text(value: int) -> str:
    return str(value)


def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _read_expr(union_by_name: bool) -> str:
    flag = "true" if union_by_name else "false"
    return f"read_parquet(?, hive_partitioning=false, union_by_name={flag})"


def _stat_size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


# --------------------------------------------------------------------------- 读取元数据


def _read_schema(root: Path) -> dict[str, Any]:
    path = root / "_meta" / "schema.json"
    result: dict[str, Any] = {
        "present": path.is_file(),
        "schema_version": None,
        "generated_at": None,
        "columns": None,
        "attribution": None,
        "error": None,
    }
    if not path.is_file():
        return result
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
        return result
    if not isinstance(payload, dict):
        result["error"] = "schema.json 不是 JSON 对象"
        return result
    result["schema_version"] = payload.get("schema_version")
    result["generated_at"] = payload.get("generated_at")
    columns = payload.get("columns")
    if isinstance(columns, dict):
        result["columns"] = {
            str(key): list(value) if isinstance(value, list) else value
            for key, value in columns.items()
        }
    attribution = payload.get("attribution")
    if isinstance(attribution, dict):
        result["attribution"] = {
            "column": attribution.get("column"),
            "nullable": attribution.get("nullable"),
            "meaning": attribution.get("meaning"),
            "ledger": attribution.get("ledger"),
            "evidence_digest": attribution.get("evidence_digest"),
        }
    return result


def _read_month_stats(root: Path) -> tuple[dict[str, Any], dict[str, int | None]]:
    meta_dir = root / "_meta"
    files = sorted(meta_dir.glob("month=*.json")) if meta_dir.is_dir() else []
    month_rows: dict[str, int | None] = {}
    malformed = 0
    total_rows = 0
    for path in files:
        month = path.name[len("month=") : -len(".json")]
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            malformed += 1
            month_rows[month] = None
            continue
        rows = payload.get("rows") if isinstance(payload, dict) else None
        if isinstance(rows, int) and not isinstance(rows, bool):
            month_rows[month] = rows
            total_rows += rows
        else:
            month_rows[month] = None
    months = sorted(month_rows)
    summary = {
        "files": len(files),
        "malformed": malformed,
        "rows_total": total_rows,
        "first_month": months[0] if months else None,
        "last_month": months[-1] if months else None,
    }
    return summary, month_rows


def _load_symbols_meta(root: Path) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    path = root / "_meta" / "symbols.json"
    summary: dict[str, Any] = {
        "present": path.is_file(),
        "count": None,
        "malformed": None,
        "error": None,
    }
    coverage: dict[str, dict[str, Any]] = {}
    if not path.is_file():
        return summary, coverage
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        summary["error"] = f"{type(exc).__name__}: {exc}"
        return summary, coverage
    if not isinstance(payload, list):
        summary["error"] = "symbols.json 不是 JSON 数组"
        return summary, coverage
    malformed = 0
    for item in payload:
        if not isinstance(item, dict):
            malformed += 1
            continue
        mic = item.get("mic")
        symbol = item.get("symbol")
        if not isinstance(mic, str) or not isinstance(symbol, str):
            malformed += 1
            continue
        coverage[f"{symbol}.{mic}"] = {
            "rows": item.get("rows"),
            "first_ts": item.get("first_ts"),
            "last_ts": item.get("last_ts"),
        }
    summary["count"] = len(coverage)
    summary["malformed"] = malformed
    return summary, coverage


def _read_symbol_layout(root: Path) -> dict[str, Any]:
    path = root / "_meta" / "symbol_layout.json"
    result: dict[str, Any] = {
        "present": path.is_file(),
        "state_version": None,
        "years": None,
        "valid_years": None,
        "invalid_years": None,
        "error": None,
    }
    if not path.is_file():
        return result
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
        return result
    if not isinstance(payload, dict):
        result["error"] = "symbol_layout.json 不是 JSON 对象"
        return result
    result["state_version"] = payload.get("state_version")
    years = payload.get("years")
    if isinstance(years, dict):
        statuses = [
            str(entry.get("status")) if isinstance(entry, dict) else "unknown"
            for entry in years.values()
        ]
        result["years"] = len(years)
        result["valid_years"] = sum(1 for status in statuses if status == "valid")
        result["invalid_years"] = len(statuses) - result["valid_years"]
    return result


def _update_counter(target: Counter[str], value: object) -> None:
    key = "null" if value is None else str(value)
    target[key] += 1


def _read_ledger(root: Path) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    ledger_dir = root / "_meta" / "ingest_ledger"
    summary: dict[str, Any] = {
        "present": ledger_dir.is_dir(),
        "record_files": 0,
        "index_files": 0,
        "records": 0,
        "malformed_records": 0,
        "duplicate_batch_ids": 0,
        "index_entries": 0,
        "malformed_index_entries": 0,
        "index_missing_record_ids": 0,
        "index_duplicate_ids": 0,
        "first_recorded_at": None,
        "last_recorded_at": None,
        "sources": {},
        "source_labels": {},
        "evidence_types": {},
        "adjustment_modes": {},
        "entry_points": {},
        "intervals": {},
        "instrument_keys": 0,
        "input_rows_total": 0,
        "written_rows_total": 0,
        "record_versions": {},
    }
    records: dict[str, dict[str, Any]] = {}
    if not ledger_dir.is_dir():
        return summary, records

    counters: dict[str, Counter[str]] = {
        "sources": Counter(),
        "source_labels": Counter(),
        "evidence_types": Counter(),
        "adjustment_modes": Counter(),
        "entry_points": Counter(),
        "intervals": Counter(),
        "record_versions": Counter(),
    }
    instrument_keys: set[str] = set()
    recorded_times: list[str] = []
    input_total = 0
    written_total = 0

    record_paths = sorted(ledger_dir.glob("records-*.jsonl"))
    for path in record_paths:
        try:
            raw = path.read_bytes()
            lines, complete = MarketLedger._read_complete_lines(raw)
            if complete < len(raw):
                summary["malformed_records"] += 1
        except OSError:
            summary["malformed_records"] += 1
            continue
        for _, _, line in lines:
            if not line.strip():
                continue
            try:
                payload = json.loads(line)
                _payload_to_record(payload, context=path.name)
            except (ValueError, TypeError):
                summary["malformed_records"] += 1
                continue
            if not isinstance(payload, dict):
                summary["malformed_records"] += 1
                continue
            batch_id = payload.get("batch_id")
            if not isinstance(batch_id, str) or not batch_id:
                summary["malformed_records"] += 1
                continue
            if batch_id in records:
                records[batch_id]["ambiguous"] = True
                summary["duplicate_batch_ids"] += 1
                continue
            records[batch_id] = payload
            for counter_name, payload_key in (
                ("sources", "source"),
                ("source_labels", "source_label"),
                ("evidence_types", "evidence_type"),
                ("adjustment_modes", "adjustment_mode"),
                ("entry_points", "entry_point"),
                ("intervals", "interval"),
                ("record_versions", "record_version"),
            ):
                _update_counter(counters[counter_name], payload.get(payload_key))
            if isinstance(payload.get("instrument_key"), str):
                instrument_keys.add(payload["instrument_key"])
            recorded_at = payload.get("recorded_at")
            if isinstance(recorded_at, str):
                recorded_times.append(recorded_at)
            for key in ("input_rows", "written_rows"):
                value = payload.get(key)
                if isinstance(value, int) and not isinstance(value, bool):
                    if key == "input_rows":
                        input_total += value
                    else:
                        written_total += value

    index_ids: set[str] = set()
    index_paths = sorted(ledger_dir.glob("index-*.jsonl"))
    for path in index_paths:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            summary["malformed_index_entries"] += 1
            continue
        for line in text.splitlines():
            if not line.strip():
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                summary["malformed_index_entries"] += 1
                continue
            if not isinstance(payload, dict):
                summary["malformed_index_entries"] += 1
                continue
            batch_id = payload.get("batch_id")
            if not isinstance(batch_id, str) or not batch_id:
                summary["malformed_index_entries"] += 1
                continue
            summary["index_entries"] += 1
            if batch_id in index_ids:
                summary["index_duplicate_ids"] += 1
            else:
                index_ids.add(batch_id)

    summary["record_files"] = len(record_paths)
    summary["index_files"] = len(index_paths)
    summary["records"] = len(records)
    summary["index_missing_record_ids"] = len(index_ids - set(records))
    summary["sources"] = dict(sorted(counters["sources"].items()))
    summary["source_labels"] = dict(sorted(counters["source_labels"].items()))
    summary["evidence_types"] = dict(sorted(counters["evidence_types"].items()))
    summary["adjustment_modes"] = dict(
        sorted(counters["adjustment_modes"].items())
    )
    summary["entry_points"] = dict(sorted(counters["entry_points"].items()))
    summary["intervals"] = dict(sorted(counters["intervals"].items()))
    summary["record_versions"] = dict(
        sorted(counters["record_versions"].items())
    )
    summary["instrument_keys"] = len(instrument_keys)
    summary["input_rows_total"] = input_total
    summary["written_rows_total"] = written_total
    if recorded_times:
        summary["first_recorded_at"] = min(recorded_times)
        summary["last_recorded_at"] = max(recorded_times)
    return summary, records


def _read_marker(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {"status": "unreadable"}
    if not isinstance(payload, dict):
        return {"status": "unreadable"}
    return {
        "status": payload.get("status"),
        "schema_version": payload.get("schema_version"),
        "updated_at": payload.get("updated_at") or payload.get("completed_at"),
    }


# --------------------------------------------------------------------------- 文件发现


def _discover_layout(root: Path, spec: _LayoutSpec) -> _LayoutFiles:
    base = root / spec.base
    partition_dirs: list[Path] = []
    if base.is_dir():
        if spec.partition_glob is None:
            partition_dirs = [base]
        else:
            partition_dirs = sorted(
                path
                for path in base.glob(spec.partition_glob)
                if path.is_dir()
            )

    active: list[Path] = []
    ignored_legacy: list[Path] = []
    unexpected: list[Path] = []
    temp_files: list[Path] = []
    handled: set[Path] = set()

    for directory in partition_dirs:
        try:
            entries = sorted(directory.iterdir())
        except OSError:
            continue
        parquet_files = [
            path
            for path in entries
            if path.is_file() and path.name.endswith(".parquet")
        ]
        tmp_files = [
            path
            for path in entries
            if path.is_file() and path.name.endswith(".tmp")
        ]
        canonical = directory / _CANONICAL_PART_NAME
        parts = [
            path
            for path in parquet_files
            if path.name.startswith(_DELTA_PART_PREFIX)
        ]
        others = [
            path
            for path in parquet_files
            if path != canonical and not path.name.startswith(_DELTA_PART_PREFIX)
        ]
        if canonical in parquet_files:
            active.append(canonical)
            ignored_legacy.extend(parts)
            unexpected.extend(others)
        elif spec.legacy_parts_active:
            active.extend(parts)
            unexpected.extend(others)
        else:
            ignored_legacy.extend(parts)
            unexpected.extend(others)
        temp_files.extend(tmp_files)
        handled.update(path for path in (*parquet_files, *tmp_files))

    if base.is_dir():
        for path in sorted(base.rglob("*.parquet")):
            if path not in handled:
                unexpected.append(path)
        for path in sorted(base.rglob("*.tmp")):
            if path not in handled:
                temp_files.append(path)

    return _LayoutFiles(
        spec=spec,
        partition_dirs=partition_dirs,
        active=sorted(active),
        ignored_legacy=sorted(ignored_legacy),
        unexpected=sorted(unexpected),
        temp_files=sorted(temp_files),
    )


def _other_parquet_files(root: Path, handled: set[str]) -> list[Path]:
    found: list[Path] = []
    if not root.is_dir():
        return found
    for path in sorted(root.rglob("*.parquet")):
        rel = path.relative_to(root).as_posix()
        if rel.startswith("_meta/"):
            continue
        skipped = False
        for item in handled:
            if item.endswith("/"):
                if rel.startswith(item):
                    skipped = True
                    break
            elif rel == item:
                skipped = True
                break
        if not skipped:
            found.append(path)
    return found


# --------------------------------------------------------------------------- Parquet 元数据


def _parquet_footer_metadata(
    conn: Any,
    files: list[Path],
) -> tuple[dict[str, dict[str, Any]], list[dict[str, str]]]:
    """返回每个文件的元数据行数与 ts 统计（只读 Parquet footer）。"""
    result: dict[str, dict[str, Any]] = {}
    errors: list[dict[str, str]] = []
    if not files:
        return result, errors
    paths = [path.as_posix() for path in files]

    rows_ok = True
    try:
        rows = conn.execute(
            "SELECT file_name, num_rows FROM parquet_file_metadata(?)",
            [paths],
        ).fetchall()
        for file_name, num_rows in rows:
            result[str(file_name)] = {
                "rows": int(num_rows or 0),
                "first_ts": None,
                "last_ts": None,
            }
    except Exception:
        rows_ok = False

    if not rows_ok:
        result = {}
        for path in files:
            entry: dict[str, Any] = {"rows": 0, "first_ts": None, "last_ts": None}
            try:
                row = conn.execute(
                    "SELECT num_rows FROM parquet_file_metadata(?)",
                    [path.as_posix()],
                ).fetchone()
                entry["rows"] = int(row[0] or 0) if row else 0
            except Exception as exc:
                entry["error"] = f"{type(exc).__name__}: {exc}"
                errors.append({"file": path.as_posix(), "error": str(exc)})
            result[path.as_posix()] = entry

    try:
        stats = conn.execute(
            "SELECT file_name, min(stats_min), max(stats_max)"
            " FROM parquet_metadata(?)"
            " WHERE path_in_schema = 'ts'"
            " GROUP BY file_name",
            [paths],
        ).fetchall()
        for file_name, first_ts, last_ts in stats:
            entry = result.setdefault(
                str(file_name), {"rows": 0, "first_ts": None, "last_ts": None}
            )
            entry["first_ts"] = _ts_text(first_ts)
            entry["last_ts"] = _ts_text(last_ts)
    except Exception:
        for path in files:
            entry = result.setdefault(
                path.as_posix(), {"rows": 0, "first_ts": None, "last_ts": None}
            )
            try:
                row = conn.execute(
                    "SELECT min(stats_min), max(stats_max)"
                    " FROM parquet_metadata(?)"
                    " WHERE path_in_schema = 'ts'",
                    [path.as_posix()],
                ).fetchone()
                if row:
                    entry["first_ts"] = _ts_text(row[0])
                    entry["last_ts"] = _ts_text(row[1])
            except Exception:
                continue
    return result, errors


def _parquet_columns_for_files(
    conn: Any,
    files: list[Path],
) -> tuple[dict[str, tuple[str, ...]], list[dict[str, str]]]:
    result: dict[str, tuple[str, ...]] = {}
    errors: list[dict[str, str]] = []
    if not files:
        return result, errors
    paths = [path.as_posix() for path in files]
    try:
        rows = conn.execute(
            "SELECT file_name, name FROM parquet_schema(?)"
            " WHERE num_children IS NULL",
            [paths],
        ).fetchall()
        grouped: dict[str, list[str]] = {}
        for file_name, name in rows:
            grouped.setdefault(str(file_name), []).append(str(name))
        for file_name, columns in grouped.items():
            result[file_name] = tuple(columns)
    except Exception:
        result = {}
        for path in files:
            try:
                rows = conn.execute(
                    "SELECT name FROM parquet_schema(?)"
                    " WHERE num_children IS NULL",
                    [path.as_posix()],
                ).fetchall()
                result[path.as_posix()] = tuple(str(row[0]) for row in rows)
            except Exception as exc:
                errors.append({"file": path.as_posix(), "error": str(exc)})
    return result, errors


def _expected_columns(
    interval: str,
    schema_version: object,
) -> tuple[str, ...] | None:
    if schema_version not in (2, 3):
        return None
    base = _MINUTE_BASE_COLUMNS if interval == "1m" else _DAILY_BASE_COLUMNS
    if schema_version >= 3:
        return (*base, _ATTRIBUTION_COLUMN)
    return base


def _aggregate_metadata(
    conn: Any,
    files: list[Path],
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    meta, errors = _parquet_footer_metadata(conn, files)
    return meta, errors


# --------------------------------------------------------------------------- 布局盘点


def _layout_inventory(
    conn: Any,
    *,
    root: Path,
    files: _LayoutFiles,
    schema_version: object,
    full_scan: bool,
    symbols_coverage: dict[str, dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, dict[str, Any]] | None]:
    spec = files.spec
    active_meta, active_errors = _aggregate_metadata(conn, files.active)
    ignored_meta, ignored_errors = _aggregate_metadata(conn, files.ignored_legacy)
    unexpected_meta, unexpected_errors = _aggregate_metadata(conn, files.unexpected)

    active_rows = sum(int(item.get("rows", 0)) for item in active_meta.values())
    active_bytes = sum(_stat_size(path) for path in files.active)
    first_candidates = [
        item["first_ts"]
        for item in active_meta.values()
        if item.get("first_ts") is not None
    ]
    last_candidates = [
        item["last_ts"]
        for item in active_meta.values()
        if item.get("last_ts") is not None
    ]
    first_ts = min(first_candidates) if first_candidates else None
    last_ts = max(last_candidates) if last_candidates else None

    columns_meta, column_errors = _parquet_columns_for_files(conn, files.active)
    variants: Counter[tuple[str, ...]] = Counter(
        columns_meta.get(path.as_posix(), ()) for path in files.active
    )
    variants.pop((), None)
    column_variants = [
        {"files": count, "columns": list(columns)}
        for columns, count in sorted(variants.items(), key=lambda item: (-item[1], item[0]))
    ]
    union_columns = {
        column
        for columns in variants
        for column in columns
    }
    expected = _expected_columns(spec.interval, schema_version)
    base_columns = (
        _MINUTE_BASE_COLUMNS if spec.interval == "1m" else _DAILY_BASE_COLUMNS
    )
    allowed_variants = {base_columns, (*base_columns, _ATTRIBUTION_COLUMN)}
    if expected is not None:
        schema_ok = all(columns == expected for columns in variants)
    elif variants:
        schema_ok = all(columns in allowed_variants for columns in variants)
    else:
        schema_ok = True

    has_attribution_column = _ATTRIBUTION_COLUMN in union_columns
    all_have_attribution_column = bool(variants) and all(
        _ATTRIBUTION_COLUMN in columns for columns in variants
    )
    attribution: dict[str, Any] = {
        "has_column": has_attribution_column,
        "all_files_have_column": all_have_attribution_column,
        "null_rows": None,
        "non_null_rows": None,
    }
    distinct_symbols: int | None = None
    coverage: dict[str, dict[str, Any]] | None = None
    scan_rows: int | None = None
    row_count_consistent: bool | None = None
    errors: list[dict[str, str]] = [
        *active_errors,
        *ignored_errors,
        *unexpected_errors,
        *column_errors,
    ]
    notes: list[str] = []

    if full_scan and files.active:
        required = {"mic", "symbol", "ts"}
        missing_required = sorted(required - union_columns)
        if missing_required:
            errors.append(
                {
                    "file": spec.name,
                    "error": f"缺少必要列，跳过内容扫描：{missing_required}",
                }
            )
        else:
            union_by_name = len(variants) > 1
            agg = [
                _quote_ident("mic"),
                _quote_ident("symbol"),
                "count(*) AS row_count",
                "min(ts) AS first_ts",
                "max(ts) AS last_ts",
            ]
            if has_attribution_column:
                agg.extend(
                    [
                        "count(*) FILTER (WHERE ingest_batch_id IS NULL) AS null_rows",
                        "count(*) FILTER (WHERE ingest_batch_id IS NOT NULL)"
                        " AS non_null_rows",
                    ]
                )
            sql = (
                f"SELECT {', '.join(agg)} FROM {_read_expr(union_by_name)}"
                " GROUP BY 1, 2"
            )
            try:
                rows = conn.execute(sql, [[p.as_posix() for p in files.active]]).fetchall()
            except Exception as exc:
                errors.append(
                    {"file": spec.name, "error": f"内容扫描失败：{type(exc).__name__}: {exc}"}
                )
            else:
                coverage = {}
                total_scan_rows = 0
                null_total = 0
                non_null_total = 0
                for row in rows:
                    mic, symbol, row_count, scan_first, scan_last = row[:5]
                    count = int(row_count or 0)
                    total_scan_rows += count
                    if has_attribution_column:
                        null_total += int(row[5] or 0)
                        non_null_total += int(row[6] or 0)
                    if isinstance(mic, str) and isinstance(symbol, str):
                        coverage[f"{symbol}.{mic}"] = {
                            "rows": count,
                            "first_ts": _ts_text(scan_first),
                            "last_ts": _ts_text(scan_last),
                        }
                scan_rows = total_scan_rows
                distinct_symbols = len(coverage)
                row_count_consistent = scan_rows == active_rows
                if has_attribution_column:
                    attribution["null_rows"] = null_total
                    attribution["non_null_rows"] = non_null_total
                else:
                    attribution["null_rows"] = total_scan_rows
                    attribution["non_null_rows"] = 0
                if scan_rows != active_rows:
                    notes.append(
                        f"Parquet footer 行数 {active_rows} 与扫描行数 {scan_rows} 不一致"
                    )
                scan_first = [
                    item["first_ts"]
                    for item in coverage.values()
                    if item.get("first_ts") is not None
                ]
                scan_last = [
                    item["last_ts"]
                    for item in coverage.values()
                    if item.get("last_ts") is not None
                ]
                if first_ts is None and scan_first:
                    first_ts = min(scan_first)
                if last_ts is None and scan_last:
                    last_ts = max(scan_last)
    elif files.active:
        if not has_attribution_column:
            attribution["null_rows"] = active_rows
            attribution["non_null_rows"] = 0
        if spec.name == "1m/ts_major" and symbols_coverage:
            distinct_symbols = len(symbols_coverage)
            coverage = dict(symbols_coverage)
            notes.append("标的总覆盖来自 _meta/symbols.json（未执行内容扫描）")
        else:
            notes.append("未执行内容扫描（--metadata-only），标的总覆盖未知")

    ignored_rows = sum(int(item.get("rows", 0)) for item in ignored_meta.values())
    ignored_bytes = sum(_stat_size(path) for path in files.ignored_legacy)
    unexpected_rows = sum(int(item.get("rows", 0)) for item in unexpected_meta.values())
    unexpected_bytes = sum(_stat_size(path) for path in files.unexpected)
    temp_bytes = sum(_stat_size(path) for path in files.temp_files)

    summary = {
        "present": bool(
            files.partition_dirs
            or files.active
            or files.ignored_legacy
            or files.unexpected
            or files.temp_files
        ),
        "interval": spec.interval,
        "role": spec.role,
        "partition_dirs": len(files.partition_dirs),
        "files": len(files.active),
        "rows": active_rows,
        "bytes": active_bytes,
        "bytes_human": _bytes_text(active_bytes),
        "first_ts": first_ts,
        "last_ts": last_ts,
        "distinct_symbols": distinct_symbols,
        "schema_ok": schema_ok,
        "expected_columns": list(expected) if expected is not None else None,
        "column_variants": column_variants,
        "attribution": attribution,
        "ignored_legacy_parts": {
            "files": len(files.ignored_legacy),
            "rows": ignored_rows,
            "bytes": ignored_bytes,
        },
        "unexpected_files": {
            "files": len(files.unexpected),
            "rows": unexpected_rows,
            "bytes": unexpected_bytes,
            "samples": [
                path.relative_to(root).as_posix()
                for path in files.unexpected[:10]
            ],
        },
        "temp_files": {
            "files": len(files.temp_files),
            "bytes": temp_bytes,
            "samples": [
                path.relative_to(root).as_posix()
                for path in files.temp_files[:10]
            ],
        },
        "scan_rows": scan_rows,
        "row_count_consistent": row_count_consistent,
        "notes": notes,
        "errors": errors,
    }
    return summary, coverage


# --------------------------------------------------------------------------- delta 对比


def _classify_delta(
    conn: Any,
    *,
    interval: str,
    root: Path,
    main_files: list[Path],
    delta_files: list[Path],
    main_columns: tuple[str, ...] | None,
    delta_columns: tuple[str, ...] | None,
    main_rows: int,
    main_union_by_name: bool = False,
) -> dict[str, Any]:
    value_columns = (
        ("open", "high", "low", "close", "volume", "amount")
        if interval == "1m"
        else ("open", "high", "low", "close", "volume", "amount", "bar_count")
    )
    result: dict[str, Any] = {
        "status": "no_delta",
        "main_rows": main_rows,
        "delta_rows": 0,
        "delta_valid_rows": 0,
        "delta_distinct_keys": None,
        "delta_duplicate_key_extra_rows": None,
        "invalid_key_rows": None,
        "new_rows": 0,
        "new_keys": 0,
        "revised_rows": 0,
        "already_merged_duplicate_rows": 0,
        "already_merged_attribution_diff_rows": 0,
        "logical_rows": main_rows,
        "main_key_uniqueness_verified": False,
        "assumption": (
            "逻辑行数按主布局键唯一假设估算：主布局行数 + delta 新增键数；"
            "未对主布局做全键去重扫描"
        ),
        "by_partition": [],
        "error": None,
    }
    if not delta_files:
        return result
    if not main_files:
        result["status"] = "no_primary"
    else:
        result["status"] = "compared"

    delta_set = set(delta_columns or ())
    main_set = set(main_columns or ())
    missing_delta = [
        col
        for col in ("mic", "symbol", "ts", *value_columns)
        if col not in delta_set
    ]
    if missing_delta:
        result["status"] = "unverifiable"
        result["logical_rows"] = None
        result["error"] = f"delta 文件缺少列：{missing_delta}"
        return result

    delta_select_parts = [
        _quote_ident("mic"),
        _quote_ident("symbol"),
        _quote_ident("ts"),
    ]
    for column in value_columns:
        delta_select_parts.append(_quote_ident(column))
    if _ATTRIBUTION_COLUMN in delta_set:
        delta_select_parts.append(_quote_ident(_ATTRIBUTION_COLUMN))
    else:
        delta_select_parts.append(
            f"CAST(NULL AS VARCHAR) AS {_quote_ident(_ATTRIBUTION_COLUMN)}"
        )
    delta_select_parts.append("strftime(ts, '%Y-%m') AS _month")

    try:
        conn.execute(
            "CREATE OR REPLACE TEMP TABLE _audit_delta AS"
            f" SELECT {', '.join(delta_select_parts)}"
            f" FROM {_read_expr(True)}",
            [[path.as_posix() for path in delta_files]],
        )
    except Exception as exc:
        result["status"] = "unverifiable"
        result["logical_rows"] = None
        result["error"] = f"读取 delta 失败：{type(exc).__name__}: {exc}"
        return result

    delta_rows = int(conn.execute("SELECT count(*) FROM _audit_delta").fetchone()[0])
    valid_condition = "mic IS NOT NULL AND symbol IS NOT NULL AND ts IS NOT NULL"
    valid_rows = int(
        conn.execute(
            f"SELECT count(*) FILTER (WHERE {valid_condition}) FROM _audit_delta"
        ).fetchone()[0]
    )
    distinct_keys = int(
        conn.execute(
            "SELECT count(*) FROM ("
            "SELECT DISTINCT mic, symbol, ts FROM _audit_delta"
            f" WHERE {valid_condition})"
        ).fetchone()[0]
    )
    invalid_rows = delta_rows - valid_rows
    result["delta_rows"] = delta_rows
    result["delta_valid_rows"] = valid_rows
    result["delta_distinct_keys"] = distinct_keys
    result["delta_duplicate_key_extra_rows"] = max(0, valid_rows - distinct_keys)
    result["invalid_key_rows"] = invalid_rows

    if not main_files:
        partitions = (
            [(str(row[0])) for row in conn.execute(
                "SELECT DISTINCT _month FROM _audit_delta"
                " WHERE _month IS NOT NULL AND "
                + valid_condition
                + " ORDER BY 1"
            ).fetchall()]
            if interval == "1m"
            else ["d"]
        )
        by_partition = []
        for partition in partitions:
            filter_sql = " WHERE _month = ? AND " if interval == "1m" else " WHERE "
            params = [partition] if interval == "1m" else []
            entry_rows = int(
                conn.execute(
                    "SELECT count(*) FROM _audit_delta"
                    + filter_sql
                    + valid_condition,
                    params,
                ).fetchone()[0]
            )
            entry_keys = int(
                conn.execute(
                    "SELECT count(*) FROM (SELECT DISTINCT mic, symbol, ts"
                    " FROM _audit_delta"
                    + filter_sql
                    + valid_condition
                    + ")",
                    params,
                ).fetchone()[0]
            )
            by_partition.append(
                {
                    "partition": partition,
                    "delta_rows": entry_rows,
                    "new_rows": entry_rows,
                    "new_keys": entry_keys,
                    "revised_rows": 0,
                    "already_merged_duplicate_rows": 0,
                    "already_merged_attribution_diff_rows": 0,
                }
            )
        result["new_rows"] = valid_rows
        result["new_keys"] = distinct_keys
        result["logical_rows"] = main_rows + distinct_keys
        result["by_partition"] = by_partition
        return result

    missing_main = [
        col
        for col in ("mic", "symbol", "ts", *value_columns)
        if col not in main_set
    ]
    if missing_main:
        result["status"] = "unverifiable"
        result["logical_rows"] = None
        result["error"] = f"主布局文件缺少列：{missing_main}"
        return result

    def _compare(
        partition_label: str,
        *,
        where_sql: str,
        params: list[Any],
        paths: list[Path],
        union_by_name: bool,
    ) -> dict[str, Any]:
        main_select = [
            _quote_ident("mic"),
            _quote_ident("symbol"),
            _quote_ident("ts"),
            *[_quote_ident(column) for column in value_columns],
        ]
        if _ATTRIBUTION_COLUMN in main_set:
            main_select.append(_quote_ident(_ATTRIBUTION_COLUMN))
        else:
            main_select.append(
                f"CAST(NULL AS VARCHAR) AS {_quote_ident(_ATTRIBUTION_COLUMN)}"
            )
        diff_terms = " OR ".join(
            f"d.{_quote_ident(column)} IS DISTINCT FROM m.{_quote_ident(column)}"
            for column in value_columns
        )
        attr_diff = (
            f"d.{_quote_ident(_ATTRIBUTION_COLUMN)}"
            f" IS DISTINCT FROM m.{_quote_ident(_ATTRIBUTION_COLUMN)}"
        )
        sql = f"""
        WITH d AS (
            SELECT * FROM _audit_delta {where_sql}
        ), m AS (
            SELECT {', '.join(main_select)} FROM {_read_expr(union_by_name)}
        )
        SELECT
            count(*) AS delta_rows,
            count(*) FILTER (WHERE m.ts IS NULL) AS new_rows,
            count(*) FILTER (WHERE m.ts IS NOT NULL AND ({diff_terms})) AS revised_rows,
            count(*) FILTER (WHERE m.ts IS NOT NULL AND NOT ({diff_terms}))
                AS already_merged_duplicate_rows,
            count(*) FILTER (
                WHERE m.ts IS NOT NULL AND NOT ({diff_terms}) AND ({attr_diff})
            ) AS already_merged_attribution_diff_rows
        FROM d
        LEFT JOIN m ON d.mic = m.mic AND d.symbol = m.symbol AND d.ts = m.ts
        WHERE d.mic IS NOT NULL AND d.symbol IS NOT NULL AND d.ts IS NOT NULL
        """
        path_param = [path.as_posix() for path in paths]
        row = conn.execute(sql, [*params, path_param]).fetchone()
        new_keys_sql = f"""
        WITH d AS (
            SELECT * FROM _audit_delta {where_sql}
        ), m AS (
            SELECT {', '.join(main_select)} FROM {_read_expr(union_by_name)}
        )
        SELECT count(*) FROM (
            SELECT DISTINCT d.mic, d.symbol, d.ts
            FROM d
            LEFT JOIN m ON d.mic = m.mic AND d.symbol = m.symbol AND d.ts = m.ts
            WHERE d.mic IS NOT NULL AND d.symbol IS NOT NULL AND d.ts IS NOT NULL
              AND m.ts IS NULL
        )
        """
        new_keys = int(
            conn.execute(new_keys_sql, [*params, path_param]).fetchone()[0]
        )
        return {
            "partition": partition_label,
            "delta_rows": int(row[0] or 0),
            "new_rows": int(row[1] or 0),
            "new_keys": new_keys,
            "revised_rows": int(row[2] or 0),
            "already_merged_duplicate_rows": int(row[3] or 0),
            "already_merged_attribution_diff_rows": int(row[4] or 0),
        }

    try:
        if interval == "d":
            by_partition = [
                _compare(
                    "d",
                    where_sql="",
                    params=[],
                    paths=main_files,
                    union_by_name=main_union_by_name,
                )
            ]
        else:
            months = [
                str(row[0])
                for row in conn.execute(
                    "SELECT DISTINCT _month FROM _audit_delta"
                    " WHERE _month IS NOT NULL ORDER BY 1"
                ).fetchall()
            ]
            by_partition = []
            for month in months:
                year, mm = month.split("-", 1)
                main_path = (
                    root / "1m" / "ts_major" / f"year={year}" / f"month={mm}" / "data.parquet"
                )
                if main_path.is_file():
                    by_partition.append(
                        _compare(
                            month,
                            where_sql="WHERE _month = ?",
                            params=[month],
                            paths=[main_path],
                            union_by_name=False,
                        )
                    )
                else:
                    count = int(
                        conn.execute(
                            "SELECT count(*) FROM _audit_delta"
                            " WHERE _month = ? AND " + valid_condition,
                            [month],
                        ).fetchone()[0]
                    )
                    count_keys = int(
                        conn.execute(
                            "SELECT count(*) FROM (SELECT DISTINCT mic, symbol, ts"
                            " FROM _audit_delta"
                            " WHERE _month = ? AND " + valid_condition + ")",
                            [month],
                        ).fetchone()[0]
                    )
                    by_partition.append(
                        {
                            "partition": month,
                            "delta_rows": count,
                            "new_rows": count,
                            "new_keys": count_keys,
                            "revised_rows": 0,
                            "already_merged_duplicate_rows": 0,
                            "already_merged_attribution_diff_rows": 0,
                        }
                    )
    except Exception as exc:
        result["status"] = "unverifiable"
        result["logical_rows"] = None
        result["error"] = f"delta 对比失败：{type(exc).__name__}: {exc}"
        return result

    result["by_partition"] = by_partition
    result["new_rows"] = sum(item["new_rows"] for item in by_partition)
    result["new_keys"] = sum(item["new_keys"] for item in by_partition)
    result["revised_rows"] = sum(item["revised_rows"] for item in by_partition)
    result["already_merged_duplicate_rows"] = sum(
        item["already_merged_duplicate_rows"] for item in by_partition
    )
    result["already_merged_attribution_diff_rows"] = sum(
        item["already_merged_attribution_diff_rows"] for item in by_partition
    )
    result["logical_rows"] = main_rows + result["new_keys"]
    return result


# --------------------------------------------------------------------------- 结果包


def _safe_mapping(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _parse_datetime(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _coverage_bounds(value: object) -> tuple[datetime | None, datetime | None]:
    if not isinstance(value, str):
        return None, None
    parsed = _parse_datetime(value)
    if parsed is None:
        # Parquet 元数据里的 naive 墙钟按 UTC 解释。
        try:
            naive = datetime.fromisoformat(value)
        except ValueError:
            return None, None
        return naive.replace(tzinfo=UTC), naive.replace(tzinfo=UTC)
    return parsed, parsed


def _intersect_inventory(
    *,
    market_accessible: bool,
    coverage: dict[str, dict[str, Any]] | None,
    instrument_key: object,
    actual_first: object,
    actual_last: object,
    requested_start: object,
    requested_end: object,
) -> tuple[str, dict[str, Any] | None]:
    if not market_accessible:
        return "unknown_market_inaccessible", None
    if not isinstance(instrument_key, str) or not instrument_key:
        return "unknown_manifest_missing_instrument", None
    if coverage is None:
        return "unknown_inventory_coverage_unavailable", None
    bounds = coverage.get(instrument_key)
    if bounds is None:
        return "symbol_absent_in_daily_inventory", None
    first_dt, _ = _coverage_bounds(bounds.get("first_ts"))
    _, last_dt = _coverage_bounds(bounds.get("last_ts"))
    session_start = _parse_datetime(actual_first)
    session_end = _parse_datetime(actual_last)
    if session_start is None and isinstance(requested_start, str):
        try:
            session_start = datetime.fromisoformat(requested_start).replace(tzinfo=UTC)
        except ValueError:
            session_start = None
    if session_end is None and isinstance(requested_end, str):
        try:
            session_end = datetime.fromisoformat(requested_end).replace(
                tzinfo=UTC, hour=23, minute=59, second=59
            )
        except ValueError:
            session_end = None
    if first_dt is None or last_dt is None or session_start is None or session_end is None:
        return "unknown_inventory_range_unavailable", {
            "first_ts": bounds.get("first_ts"),
            "last_ts": bounds.get("last_ts"),
        }
    overlaps = first_dt <= session_end and last_dt >= session_start
    return (
        "symbol_present_range_overlaps" if overlaps else "symbol_present_range_outside",
        {"first_ts": bounds.get("first_ts"), "last_ts": bounds.get("last_ts")},
    )


def _scan_result_packages(
    results_roots: list[str | Path],
    *,
    market_accessible: bool,
    daily_coverage: dict[str, dict[str, Any]] | None,
    ledger_records: dict[str, dict[str, Any]],
    ledger_present: bool,
) -> dict[str, Any]:
    roots_report: list[dict[str, Any]] = []
    packages: list[dict[str, Any]] = []
    for raw_root in results_roots:
        root = Path(raw_root).expanduser()
        entry = {
            "path": str(root),
            "accessible": root.is_dir(),
            "package_count": 0,
        }
        if not root.is_dir():
            roots_report.append(entry)
            continue
        manifest_paths: list[Path] = []
        for path in sorted(root.rglob("manifest.json")):
            rel_parts = path.relative_to(root).parts
            if any(part.startswith(".tmp-backtest-result-") for part in rel_parts):
                continue
            manifest_paths.append(path)
        entry["package_count"] = len(manifest_paths)
        roots_report.append(entry)
        for manifest_path in manifest_paths:
            package: dict[str, Any] = {
                "result_root": str(root),
                "directory": manifest_path.parent.relative_to(root).as_posix(),
                "readable": False,
                "error": None,
                "schema_version": None,
                "run_id": None,
                "created_at": None,
                "instrument_key": None,
                "requested_start_date": None,
                "requested_end_date": None,
                "actual_first_session": None,
                "actual_last_session": None,
                "session_count": None,
                "price_adjustment_mode": None,
                "snapshot_id": None,
                "validation": None,
                "assessment": "unreadable",
                "ledger_check": "not_applicable",
                "inventory_intersection": "unknown",
                "matched_symbol_coverage": None,
                "notes": [],
            }
            try:
                payload = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                package["error"] = f"{type(exc).__name__}: {exc}"
                packages.append(package)
                continue
            if not isinstance(payload, dict):
                package["error"] = "manifest.json 不是 JSON 对象"
                packages.append(package)
                continue
            package["readable"] = True
            package["schema_version"] = payload.get("schema_version")
            package["run_id"] = payload.get("run_id")
            package["created_at"] = payload.get("created_at")
            package["instrument_key"] = payload.get("instrument_key")
            requested = _safe_mapping(payload.get("requested_date_range"))
            package["requested_start_date"] = requested.get("start_date")
            package["requested_end_date"] = requested.get("end_date")
            actual = _safe_mapping(payload.get("actual_sessions"))
            package["actual_first_session"] = actual.get("first_session")
            package["actual_last_session"] = actual.get("last_session")
            package["session_count"] = actual.get("session_count")
            package["price_adjustment_mode"] = _safe_mapping(
                payload.get("price_adjustment")
            ).get("mode")
            package["snapshot_id"] = _safe_mapping(
                payload.get("market_data")
            ).get("snapshot_id")

            validation = payload.get("validation")
            batch_ids: list[str] = []
            assessment = "legacy_unverified"
            if isinstance(validation, dict):
                batches = validation.get("batches")
                if isinstance(batches, list):
                    for batch in batches:
                        if isinstance(batch, dict) and isinstance(
                            batch.get("batch_id"), str
                        ):
                            batch_ids.append(batch["batch_id"])
                package["validation"] = {
                    "rule_version": validation.get("rule_version"),
                    "checked_rows": validation.get("checked_rows"),
                    "sources": validation.get("sources"),
                    "evidence_types": validation.get("evidence_types"),
                    "batch_count": len(batch_ids),
                }
                assessment = "attribution_recorded_unverified_ledger"

            if package["validation"] is None:
                ledger_check = "not_applicable"
                if package["price_adjustment_mode"] == "none":
                    package["notes"].append(
                        "price_adjustment.mode=none 不是无复权口径证据"
                    )
            elif not batch_ids:
                ledger_check = "no_batch_ids_in_validation"
            elif len(batch_ids) != len(batches) or len(set(batch_ids)) != len(batch_ids):
                ledger_check = "invalid_batch_list"
            elif not ledger_present:
                ledger_check = "ledger_unavailable"
            elif any(batch_id not in ledger_records for batch_id in batch_ids):
                ledger_check = "batches_missing_from_ledger"
            elif any(
                ledger_records[b["batch_id"]].get("ambiguous")
                or ledger_records[b["batch_id"]].get("interval") != "d"
                or ledger_records[b["batch_id"]].get("instrument_key") != package["instrument_key"]
                or any(
                    ledger_records[b["batch_id"]].get(k) != b.get(k)
                    for k in ("content_digest", "evidence_digest")
                )
                for b in batches
                if isinstance(b, dict) and isinstance(b.get("batch_id"), str)
            ):
                ledger_check = "batch_evidence_mismatch"
            elif any(
                ledger_records[batch_id].get("adjustment_mode") != "none"
                for batch_id in batch_ids
            ):
                ledger_check = "batch_not_none"
            else:
                ledger_check = "all_batches_in_ledger_none"
                assessment = "attribution_pipeline_recorded"

            intersection, bounds = _intersect_inventory(
                market_accessible=market_accessible,
                coverage=daily_coverage,
                instrument_key=package["instrument_key"],
                actual_first=package["actual_first_session"],
                actual_last=package["actual_last_session"],
                requested_start=package["requested_start_date"],
                requested_end=package["requested_end_date"],
            )
            package["assessment"] = assessment
            package["ledger_check"] = ledger_check
            package["inventory_intersection"] = intersection
            package["matched_symbol_coverage"] = bounds
            packages.append(package)

    return {
        "searched_roots": roots_report,
        "searched_root_omission_note": (
            "只检索给出的结果根目录；未检索到的结果包不能推断为没有影响。"
        ),
        "packages": packages,
    }


# --------------------------------------------------------------------------- 主流程


def audit_market_adjustment(
    market_root: str | Path,
    *,
    results_roots: list[str | Path] | None = None,
    metadata_only: bool = False,
) -> dict[str, Any]:
    """执行只读复权核查并返回可 JSON 序列化的汇总报告。"""
    started = time.monotonic()
    started_at = _utc_now()
    configured = str(market_root)
    root = Path(market_root).expanduser()
    accessible = root.is_dir()
    resolved_root = root.resolve()

    report: dict[str, Any] = {
        "audit": {
            "tool": "audit_market_adjustment",
            "tool_version": AUDIT_TOOL_VERSION,
            "started_at": started_at,
            "finished_at": None,
            "elapsed_seconds": None,
            "mode": "metadata_only" if metadata_only else "full",
            "writes_performed": False,
            "notes": [
                "本工具只读文件与 Parquet footer/内容，不执行 merge、重建或迁移。",
                "K 线 ts 为 naive UTC 墙钟，日线为交易日 15:00 Asia/Shanghai。",
            ],
        },
        "market_root": {
            "configured": configured,
            "resolved": str(resolved_root),
            "accessible": accessible,
            "reason": None if accessible else "行情库目录不存在或不可访问",
        },
        "schema": {
            "present": False,
            "schema_version": None,
            "generated_at": None,
            "columns": None,
            "attribution": None,
            "error": None,
        },
        "meta": {},
        "inventory": {
            "layouts": {},
            "physical_totals": {},
            "logical": {},
            "meta_vs_metadata": {},
            "attribution": {},
            "other_parquet_files": {},
        },
        "provenance": {},
        "samples": {
            "status": "not_collected",
            "reason": (
                "只读审计不请求外部数据源，也不对无法访问的真实事件生成对照样本；"
                "缺少同源只读参考价格时结论保持 unknown。"
            ),
            "required_minimum": [
                "至少一个真实除权除息事件：标的、ISO MIC、周期（日线与分钟）、"
                "事件前后 UTC 收盘时刻",
                "同源只读参考数据：原始价与等比前复权价、请求参数、请求时间与复权参考时点",
                "价格单位与精度容差说明（含无区分力反例）",
            ],
        },
        "result_packages": {
            "searched_roots": [],
            "searched_root_omission_note": (
                "只检索给出的结果根目录；未检索到的结果包不能推断为没有影响。"
            ),
            "packages": [],
        },
    }

    if not accessible:
        report["meta"] = {
            "entries": [],
            "month_stats": {},
            "symbols_json": {"present": False, "count": None, "malformed": None, "error": None},
            "symbol_layout": {"present": False, "state_version": None, "years": None},
            "ingest_ledger": {"present": False, "records": 0},
            "ingest_txn_pending": False,
            "migration_marker": None,
        }
        report["provenance"] = {
            "status": "market_inaccessible",
            "records_locatable_to_source": False,
            "deployment_boundary": {
                "known": False,
                "note": "#63 / #68 部署时间未知；不能用提交时间代替。",
            },
            "note": "无法访问行情库，库存盘点与存量归属均未实测。",
        }
        report["result_packages"] = _scan_result_packages(
            list(results_roots or []),
            market_accessible=False,
            daily_coverage=None,
            ledger_records={},
            ledger_present=False,
        )
        report["audit"]["finished_at"] = _utc_now()
        report["audit"]["elapsed_seconds"] = round(time.monotonic() - started, 3)
        return report

    schema = _read_schema(root)
    report["schema"] = schema
    symbols_summary, symbols_coverage = _load_symbols_meta(root)
    month_summary, month_rows = _read_month_stats(root)
    ledger_summary, ledger_records = _read_ledger(root)
    layout_state = _read_symbol_layout(root)
    meta_entries: list[str] = []
    meta_dir = root / "_meta"
    if meta_dir.is_dir():
        for entry in sorted(meta_dir.iterdir()):
            if entry.name.startswith("month=") and entry.name.endswith(".json"):
                continue
            meta_entries.append(entry.name + ("/" if entry.is_dir() else ""))
    report["meta"] = {
        "entries": meta_entries,
        "month_stats": month_summary,
        "symbols_json": symbols_summary,
        "symbol_layout": layout_state,
        "ingest_ledger": ledger_summary,
        "ingest_txn_pending": (meta_dir / "ingest_txn" / "pending.json").is_file(),
        "migration_marker": _read_marker(meta_dir / "migration_v3.json"),
    }

    schema_version = schema.get("schema_version")
    full_scan = not metadata_only
    layout_summaries: dict[str, Any] = {}
    layout_files: dict[str, _LayoutFiles] = {}
    coverage_by_layout: dict[str, dict[str, dict[str, Any]] | None] = {}
    handled_rel: set[str] = set()

    import duckdb

    with tempfile.TemporaryDirectory(prefix="market-audit-") as temp_dir:
        conn = duckdb.connect()
        try:
            conn.execute(
                "SET temp_directory = '"
                + Path(temp_dir).as_posix().replace("'", "''")
                + "'"
            )
            for spec in _LAYOUTS:
                files = _discover_layout(root, spec)
                layout_files[spec.name] = files
                summary, coverage = _layout_inventory(
                    conn,
                    root=root,
                    files=files,
                    schema_version=schema_version,
                    full_scan=full_scan,
                    symbols_coverage=symbols_coverage,
                )
                layout_summaries[spec.name] = summary
                coverage_by_layout[spec.name] = coverage
                for path in (*files.active, *files.ignored_legacy, *files.unexpected):
                    handled_rel.add(path.relative_to(root).as_posix())
            handled_rel.add("_meta/")

            for spec in _LAYOUTS:
                handled_rel.add(spec.base + "/")
            other_parquet = _other_parquet_files(root, handled_rel)
            other_bytes = sum(_stat_size(path) for path in other_parquet)
            other_rows = 0
            if other_parquet:
                other_meta, _ = _aggregate_metadata(conn, other_parquet)
                other_rows = sum(int(item.get("rows", 0)) for item in other_meta.values())
            report["inventory"]["other_parquet_files"] = {
                "files": len(other_parquet),
                "rows": other_rows,
                "bytes": other_bytes,
                "samples": [
                    path.relative_to(root).as_posix() for path in other_parquet[:10]
                ],
            }

            daily_main = layout_files["d/ts_major"]
            minute_main = layout_files["1m/ts_major"]
            daily_delta = layout_files["d/_delta"]
            minute_delta = layout_files["1m/_delta"]

            def _union_columns(files: _LayoutFiles) -> tuple[str, ...]:
                summary = layout_summaries[files.spec.name]
                columns: list[str] = []
                for variant in summary["column_variants"]:
                    for column in variant["columns"]:
                        if column not in columns:
                            columns.append(column)
                return tuple(columns)

            daily_main_columns = _union_columns(daily_main)
            minute_main_columns = _union_columns(minute_main)
            daily_delta_columns = _union_columns(daily_delta)
            minute_delta_columns = _union_columns(minute_delta)

            if full_scan:
                daily_logic = _classify_delta(
                    conn,
                    interval="d",
                    root=root,
                    main_files=daily_main.active,
                    delta_files=daily_delta.active,
                    main_columns=daily_main_columns or None,
                    delta_columns=daily_delta_columns or None,
                    main_rows=int(layout_summaries["d/ts_major"]["rows"]),
                    main_union_by_name=len(
                        layout_summaries["d/ts_major"]["column_variants"]
                    )
                    > 1,
                )
                minute_logic = _classify_delta(
                    conn,
                    interval="1m",
                    root=root,
                    main_files=minute_main.active,
                    delta_files=minute_delta.active,
                    main_columns=minute_main_columns or None,
                    delta_columns=minute_delta_columns or None,
                    main_rows=int(layout_summaries["1m/ts_major"]["rows"]),
                )
            else:
                daily_logic = {
                    "status": "not_run_metadata_only",
                    "main_rows": int(layout_summaries["d/ts_major"]["rows"]),
                    "delta_rows": int(layout_summaries["d/_delta"]["rows"]),
                    "new_rows": None,
                    "revised_rows": None,
                    "already_merged_duplicate_rows": None,
                    "logical_rows": None,
                }
                minute_logic = {
                    "status": "not_run_metadata_only",
                    "main_rows": int(layout_summaries["1m/ts_major"]["rows"]),
                    "delta_rows": int(layout_summaries["1m/_delta"]["rows"]),
                    "new_rows": None,
                    "revised_rows": None,
                    "already_merged_duplicate_rows": None,
                    "logical_rows": None,
                }
        finally:
            conn.close()

    physical_active_files = sum(
        int(item["files"]) for item in layout_summaries.values()
    )
    physical_active_rows = sum(int(item["rows"]) for item in layout_summaries.values())
    physical_active_bytes = sum(int(item["bytes"]) for item in layout_summaries.values())
    physical_ignored_files = sum(
        int(item["ignored_legacy_parts"]["files"]) for item in layout_summaries.values()
    )
    physical_ignored_rows = sum(
        int(item["ignored_legacy_parts"]["rows"]) for item in layout_summaries.values()
    )
    physical_ignored_bytes = sum(
        int(item["ignored_legacy_parts"]["bytes"]) for item in layout_summaries.values()
    )
    physical_unexpected_files = sum(
        int(item["unexpected_files"]["files"]) for item in layout_summaries.values()
    )
    physical_unexpected_rows = sum(
        int(item["unexpected_files"]["rows"]) for item in layout_summaries.values()
    )
    physical_unexpected_bytes = sum(
        int(item["unexpected_files"]["bytes"]) for item in layout_summaries.values()
    )
    other = report["inventory"]["other_parquet_files"]

    for prefix, logic in (("d", daily_logic), ("1m", minute_logic)):
        for layout in ("ts_major", "_delta"):
            name = f"{prefix}/{layout}"
            summary = layout_summaries[name]
            if full_scan and layout_files[name].active and not summary["row_count_consistent"]:
                logic["status"] = "unverifiable"
                logic["logical_rows"] = None
                if not logic.get("error"):
                    logic["error"] = f"{name} 内容扫描失败或与文件行数不一致，见布局错误明细"

    logical_total: int | None
    if full_scan and isinstance(daily_logic.get("logical_rows"), int) and isinstance(
        minute_logic.get("logical_rows"), int
    ):
        logical_total = int(daily_logic["logical_rows"]) + int(minute_logic["logical_rows"])
    else:
        logical_total = None

    report["inventory"]["layouts"] = layout_summaries
    report["inventory"]["logical"] = {
        "daily": daily_logic,
        "minute": minute_logic,
        "logical_rows_total": logical_total,
        # 仅统计可读取的主布局物理行，避免将尚未去重的 delta 算入逻辑总数。
        "known_main_rows": daily_logic["main_rows"] + minute_logic["main_rows"],
        "note": (
            "逻辑行情 = 主布局（ts_major）+ 未合并 delta 覆盖；"
            "1m/symbol_year 是可重建查询副本，被忽略的遗留 part、临时文件与"
            "其它 stray Parquet 均不计入逻辑行数；delta 与主布局重复键按主键覆盖统计。"
        ),
    }
    report["inventory"]["physical_totals"] = {
        "active_parquet_files": physical_active_files,
        "active_rows": physical_active_rows,
        "active_bytes": physical_active_bytes,
        "ignored_legacy_parts_files": physical_ignored_files,
        "ignored_legacy_parts_rows": physical_ignored_rows,
        "ignored_legacy_parts_bytes": physical_ignored_bytes,
        "unexpected_parquet_files": physical_unexpected_files,
        "unexpected_parquet_rows": physical_unexpected_rows,
        "unexpected_parquet_bytes": physical_unexpected_bytes,
        "other_parquet_files": other["files"],
        "other_parquet_rows": other["rows"],
        "other_parquet_bytes": other["bytes"],
        "all_physical_parquet_files": (
            physical_active_files
            + physical_ignored_files
            + physical_unexpected_files
            + int(other["files"])
        ),
        "all_physical_bytes": (
            physical_active_bytes
            + physical_ignored_bytes
            + physical_unexpected_bytes
            + int(other["bytes"])
        ),
        "note": (
            "物理合计包含 1m/symbol_year 副本、被忽略的 part 与其它文件；"
            "不能与逻辑行情行数混用。临时文件 .tmp 单独计数，不视为有效数据。"
        ),
    }

    checked_months = 0
    mismatches: list[dict[str, Any]] = []
    missing_meta_months: list[str] = []
    conn2 = duckdb.connect()
    try:
        for month, meta_rows in sorted(month_rows.items()):
            year, mm = month.split("-", 1)
            path = root / "1m" / "ts_major" / f"year={year}" / f"month={mm}" / "data.parquet"
            if not path.is_file():
                mismatches.append(
                    {"month": month, "meta_rows": meta_rows, "actual_rows": None}
                )
                continue
            checked_months += 1
            try:
                row = conn2.execute(
                    "SELECT num_rows FROM parquet_file_metadata(?)",
                    [path.as_posix()],
                ).fetchone()
                actual = int(row[0]) if row and row[0] is not None else None
            except Exception:
                actual = None
            if actual != meta_rows:
                mismatches.append(
                    {"month": month, "meta_rows": meta_rows, "actual_rows": actual}
                )
        known_months = set(month_rows)
        minute_dir = root / "1m" / "ts_major"
        if minute_dir.is_dir():
            for path in sorted(minute_dir.glob("year=*/month=*/data.parquet")):
                year = path.parent.parent.name.split("=", 1)[1]
                mm = path.parent.name.split("=", 1)[1]
                month = f"{year}-{mm}"
                if month not in known_months:
                    missing_meta_months.append(month)
    finally:
        conn2.close()
    report["inventory"]["meta_vs_metadata"] = {
        "month_files_checked": checked_months,
        "mismatch_count": len(mismatches),
        "mismatches": mismatches[:20],
        "months_without_meta": len(missing_meta_months),
        "months_without_meta_samples": missing_meta_months[:20],
        "note": "仅比较 _meta/month=*.json 与对应 1m/ts_major 月文件的 Parquet footer 行数。",
    }

    report["inventory"]["attribution"] = {
        name: {
            "interval": summary["interval"],
            "role": summary["role"],
            "has_column": summary["attribution"]["has_column"],
            "all_files_have_column": summary["attribution"]["all_files_have_column"],
            "rows": summary["rows"],
            "null_rows": summary["attribution"]["null_rows"],
            "non_null_rows": summary["attribution"]["non_null_rows"],
        }
        for name, summary in layout_summaries.items()
    }

    stock_null_rows = {
        name: summary["attribution"]["null_rows"]
        for name, summary in layout_summaries.items()
        if summary["role"] != "derived_copy"
    }
    report["provenance"] = {
        "status": "ledger_records_present"
        if ledger_summary.get("records", 0) > 0
        else "no_source_records",
        "records_locatable_to_source": bool(ledger_summary.get("records", 0) > 0),
        "ledger_present": ledger_summary.get("present", False),
        "ledger_records": ledger_summary.get("records", 0),
        "stock_null_attribution_rows": stock_null_rows,
        "deployment_boundary": {
            "known": False,
            "note": (
                "#63 实际部署至 #68 证据链启用之间的写入无法从提交时间推断；"
                "部署时间未知时该区间单列为未知。"
            ),
        },
        "note": (
            "v2 存量没有可定位来源、请求参数与覆盖范围的导入记录；"
            "迁移 / 合并日志不是来源证据；旧结果包 price_adjustment.mode=none "
            "也不是口径证据。"
        ),
    }

    daily_cov = coverage_by_layout.get("d/ts_major")
    report["result_packages"] = _scan_result_packages(
        list(results_roots or []),
        market_accessible=True,
        daily_coverage=daily_cov,
        ledger_records=ledger_records,
        ledger_present=bool(ledger_summary.get("present")),
    )
    report["audit"]["finished_at"] = _utc_now()
    report["audit"]["elapsed_seconds"] = round(time.monotonic() - started, 3)
    return report


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python scripts/audit_market_adjustment.py",
        description=(
            "只读核查行情复权存量、delta 去重、批次归属与回测结果包影响（issue #69）"
        ),
    )
    parser.add_argument(
        "--market-root",
        default=None,
        help="行情库根目录（默认取 Settings.market_root）",
    )
    parser.add_argument(
        "--results-root",
        action="append",
        default=[],
        help="回测结果根目录（可重复；只读 manifest.json，不递归改写）",
    )
    parser.add_argument(
        "--metadata-only",
        action="store_true",
        help="只读 _meta 与 Parquet footer，不扫描内容（标的覆盖与 delta 对比不执行）",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    market_root = (
        args.market_root
        if args.market_root is not None
        else get_settings().market_root
    )
    report = audit_market_adjustment(
        market_root,
        results_roots=list(args.results_root),
        metadata_only=bool(args.metadata_only),
    )
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=False))
    return 0


if __name__ == "__main__":  # pragma: no cover - 入口
    raise SystemExit(main())
