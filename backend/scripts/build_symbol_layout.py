"""建 ``1m/symbol_year`` 分桶布局：``year=YYYY/bucket=XX/data.parquet``。

文件内按 ``(symbol, ts)`` 排序。

**为什么需要第二份布局**：``ts_major`` 的文件内按 ``(ts, symbol)`` 排序，同一分钟几千个标的
连续写入，所以 ``symbol`` 的 row group 统计是 ``000001~999999``，单标的长历史查询无法裁剪
（实测 20 年 10.8 秒）。按 ``symbol`` 排序后统计收窄到相邻几个代码，单标的查询只扫 1 个
row group（实测 1/555）。

**为什么分桶而不是一个标的一个文件**：全局按 symbol 排序 48 亿行要 10 小时并溢出 596 GB
（实测）；分桶后每份只有几十 MB，内存有界。桶键取代码前 2 位（如 ``60`` / ``00`` / ``68``），
一个标的一辈子只落在一个桶里。

**与 ``ts_major`` 的新鲜度契约**：``ts_major`` 是唯一权威布局，``symbol_year`` 只是可重建
的查询副本。本脚本在暂存区为每个月写清单（源月份、主布局版本、桶键长度），按年合并前核对
暂存月份与源月份集合完整一致、版本与当前主布局一致；合并产物还要核对列、键集合与全部行情
值都等于源数据。发布时持行情库写锁复查版本，先持久化失效再替换桶文件，全部就绪后才在
``_meta/symbol_layout.json`` 把年份标为 ``valid``。构建中断、缺月、暂存过期或期间发生合并
都不会启用过期年份。

两趟：

1. 按月：把该月数据按桶分区写出到暂存区（每个月一次排序，40M 行级别，内存有界）；
2. 按年：把某年同一桶的 12 个月分片按 ``(symbol, ts)`` 合并成一个文件。

用法::

    cd backend
    python scripts/build_symbol_layout.py --dry-run
    python scripts/build_symbol_layout.py --month 2004-01     # 单月试跑（年份不完整时不会启用）
    python scripts/build_symbol_layout.py --jobs 3             # 全量
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import shutil
import sys
import time
from collections.abc import Sequence
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import get_settings  # noqa: E402
from app.services.market_ledger import recover_pending_transaction  # noqa: E402
from app.services.market_store import (  # noqa: E402
    MARKET_SCHEMA_VERSION,
    SYMBOL_LAYOUT_STATE_VERSION,
    layout_year_main_version,
    load_symbol_layout_state,
    market_write_guard,
    save_symbol_layout_state,
)

__all__ = ["main", "merge_year", "stage_month"]

BUCKET_CHARS = 2


def bucket_key_sql(alias: str = "p", chars: int = BUCKET_CHARS) -> str:
    return f"substr({alias}.symbol, 1, {chars})"


def _sql_path(path: Path) -> str:
    return path.as_posix().replace("'", "''")


def _sql_file_list(paths: Sequence[Path]) -> str:
    if not paths:
        raise ValueError("read_parquet 至少要有一个文件")
    return "[" + ", ".join(f"'{_sql_path(path)}'" for path in paths) + "]"


def _fetch_int(conn: Any, sql: str) -> int:
    row = conn.execute(sql).fetchone()
    if row is None:
        raise RuntimeError(f"查询没有返回结果：{sql}")
    return int(row[0])


def _ts_major_months(root: Path, year: str) -> list[str]:
    """主布局某年实际存在的月份（``YYYY-MM`` 升序）。"""
    year_dir = root / "1m" / "ts_major" / f"year={year}"
    if not year_dir.is_dir():
        return []
    return sorted(
        f"{year}-{path.parent.name.split('=', 1)[1]}"
        for path in year_dir.glob("month=*/data.parquet")
    )


def stage_month(payload: tuple[str, str, str, int]) -> tuple[str, int, int]:
    """按月分桶写到暂存区；返回 (month, 文件数, 字节数)。

    先记录源版本再读取源文件，避免把「读前已合并」误当成构建期间无更新；清单最后原子写入，
    中断残留的月目录没有清单，不会被后续合并当成有效暂存。
    """
    import duckdb

    root, stage, month, chars = payload
    year, mm = month.split("-")
    root_path = Path(root)
    stage_path = Path(stage)
    src = root_path / "1m" / "ts_major" / f"year={year}" / f"month={mm}" / "data.parquet"
    if not src.is_file():
        raise FileNotFoundError(f"找不到源月文件：{src}")

    with market_write_guard(root_path):
        recover_pending_transaction(root_path)
    state = load_symbol_layout_state(root_path, strict=True)
    source_version = layout_year_main_version(state, year)
    source_bytes = src.stat().st_size

    dest = stage_path / f"month={year}-{mm}"
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)

    conn = duckdb.connect()
    try:
        conn.execute(f"SET temp_directory='{_sql_path(stage_path / '_spill')}'")
        row = conn.execute(
            f"SELECT coalesce(sum(num_rows), 0) FROM parquet_file_metadata('{_sql_path(src)}')"
        ).fetchone()
        source_rows = int(row[0]) if row and row[0] is not None else 0
        conn.execute(
            f"""
            COPY (
                SELECT *, {bucket_key_sql('p', chars)} AS bucket_key
                FROM read_parquet('{_sql_path(src)}', hive_partitioning=false) p
                ORDER BY bucket_key, symbol, ts
            ) TO '{_sql_path(dest)}' (FORMAT PARQUET, COMPRESSION ZSTD, PARTITION_BY (bucket_key))
            """
        )
    finally:
        conn.close()

    files = list(dest.rglob("*.parquet"))
    manifest = {
        "month": f"{year}-{mm}",
        "year": year,
        "bucket_chars": chars,
        "main_version": source_version,
        "root": str(root_path.resolve()),
        "source_bytes": source_bytes,
        "source_rows": source_rows,
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    manifest_path = dest / "_manifest.json"
    tmp = manifest_path.with_name(manifest_path.name + ".tmp")
    tmp.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, manifest_path)

    total_size = sum(path.stat().st_size for path in files)
    return month, len(files), total_size


def _read_year_manifests(
    stage: Path,
    root: Path,
    year: str,
    chars: int,
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """读取某年的暂存清单；格式 / 参数 / 根目录不符都记为问题。"""
    manifests: dict[str, dict[str, Any]] = {}
    problems: list[str] = []
    root_resolved = str(root.resolve())
    for month_dir in sorted(stage.glob(f"month={year}-*")):
        if not month_dir.is_dir():
            continue
        path = month_dir / "_manifest.json"
        if not path.is_file():
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            problems.append(f"{path} 无法读取：{exc}")
            continue
        if not isinstance(payload, dict):
            problems.append(f"{path} 格式无效")
            continue
        month = payload.get("month")
        if (
            not isinstance(month, str)
            or month != month_dir.name.split("=", 1)[1]
            or payload.get("year") != year
            or payload.get("bucket_chars") != chars
            or payload.get("root") != root_resolved
            or type(payload.get("main_version")) is not int
        ):
            problems.append(f"{path} 与当前源或参数不符")
            continue
        manifests[month] = payload
    return manifests, problems


def _verify_bucket_outputs(
    root: Path,
    year: str,
    source_months: Sequence[str],
    tmp_by_bucket: dict[str, Path],
) -> None:
    """核对合并产物的列、键集合与全部行情值与当前主布局逐行一致。"""
    import duckdb

    source_files = [
        root / "1m" / "ts_major" / f"year={year}" / f"month={month.split('-')[1]}" / "data.parquet"
        for month in source_months
    ]
    missing = [path for path in source_files if not path.is_file()]
    if missing:
        raise RuntimeError(f"年份 {year} 的主布局月份文件缺失：{missing[0]}")
    output_files = [tmp_by_bucket[bucket] for bucket in sorted(tmp_by_bucket)]
    if not output_files:
        raise RuntimeError(f"年份 {year} 没有可校验的分桶产物")

    source_list = _sql_file_list(source_files)
    output_list = _sql_file_list(output_files)
    conn = duckdb.connect()
    try:
        for bucket, path in tmp_by_bucket.items():
            if len(bucket) != BUCKET_CHARS or conn.execute(
                "SELECT 1 FROM read_parquet(?, hive_partitioning=false) "
                "WHERE substr(symbol, 1, ?) IS DISTINCT FROM ? LIMIT 1",
                [str(path), BUCKET_CHARS, bucket],
            ).fetchone():
                raise RuntimeError(f"年份 {year} 分桶 {bucket} 的代码前缀不匹配")
        source_desc = conn.execute(
            f"DESCRIBE SELECT * FROM read_parquet({source_list}, hive_partitioning=false)"
        ).fetchall()
        output_desc = conn.execute(
            f"DESCRIBE SELECT * FROM read_parquet({output_list}, hive_partitioning=false)"
        ).fetchall()
        if source_desc != output_desc:
            raise RuntimeError(f"年份 {year} 分桶产物的列 / 类型与主布局不一致")
        source_rows = _fetch_int(
            conn,
            f"SELECT count(*) FROM read_parquet({source_list}, hive_partitioning=false)",
        )
        output_rows = _fetch_int(
            conn,
            f"SELECT count(*) FROM read_parquet({output_list}, hive_partitioning=false)",
        )
        if source_rows != output_rows:
            raise RuntimeError(
                f"年份 {year} 分桶行数 {output_rows} 与主布局 {source_rows} 不一致"
            )
        source_only = _fetch_int(
            conn,
            "SELECT count(*) FROM ("
            f"  SELECT * FROM read_parquet({source_list}, hive_partitioning=false)"
            "   EXCEPT ALL"
            f"  SELECT * FROM read_parquet({output_list}, hive_partitioning=false)"
            ")",
        )
        output_only = _fetch_int(
            conn,
            "SELECT count(*) FROM ("
            f"  SELECT * FROM read_parquet({output_list}, hive_partitioning=false)"
            "   EXCEPT ALL"
            f"  SELECT * FROM read_parquet({source_list}, hive_partitioning=false)"
            ")",
        )
        if source_only or output_only:
            raise RuntimeError(
                f"年份 {year} 分桶键集合或行情值与主布局不一致"
                f"（源多 {source_only} 行 / 分桶多 {output_only} 行）"
            )
    finally:
        conn.close()


def merge_year(payload: tuple[str, str, str, int]) -> tuple[str, int, int, int]:
    """把某年同一桶的月份分片合并成 ``year=YYYY/bucket=XX/data.parquet``。

    只有在暂存月份覆盖该年全部主布局月份、源版本与当前主布局版本一致、产物逐行核对通过，
    并在写锁内复查期间没有新合并时才替换桶文件并标记 ``valid``；否则保留失效状态。
    """
    import duckdb

    root, stage, year, chars = payload
    root_path = Path(root)
    stage_path = Path(stage)
    source_months = _ts_major_months(root_path, year)
    if not source_months:
        return year, 0, 0, 0

    manifests, problems = _read_year_manifests(stage_path, root_path, year, chars)
    if problems:
        print(
            f"[merge {year}] 暂存清单无效，跳过且不启用：{'；'.join(problems)}",
            file=sys.stderr,
            flush=True,
        )
        return year, 0, 0, 0
    staged_months = sorted(manifests)
    if staged_months != source_months:
        print(
            f"[merge {year}] 暂存月份 {staged_months} 与主布局 {source_months} 不一致，"
            "跳过且不启用",
            file=sys.stderr,
            flush=True,
        )
        return year, 0, 0, 0

    state = load_symbol_layout_state(root_path, strict=True)
    captured_version = layout_year_main_version(state, year)
    versions = {int(manifest["main_version"]) for manifest in manifests.values()}
    if versions != {captured_version}:
        print(
            f"[merge {year}] 暂存源版本 {sorted(versions)} 已过期"
            f"（当前主布局版本 {captured_version}），跳过且不启用",
            file=sys.stderr,
            flush=True,
        )
        return year, 0, 0, 0

    bucket_names = sorted(
        {
            path.name.split("=", 1)[1]
            for month in source_months
            for path in (stage_path / f"month={month}").glob("bucket_key=*")
            if path.is_dir()
        }
    )
    if not bucket_names:
        print(f"[merge {year}] 暂存区没有分桶文件，跳过且不启用", file=sys.stderr, flush=True)
        return year, 0, 0, 0

    final_dir = stage_path / f"_final_year={year}"
    if final_dir.exists():
        shutil.rmtree(final_dir)
    final_dir.mkdir(parents=True)

    tmp_by_bucket: dict[str, Path] = {}
    conn = duckdb.connect()
    try:
        conn.execute(f"SET temp_directory='{_sql_path(stage_path / '_spill')}'")
        # 大年份的单个桶可达 3,000 万行；限内存让它溢出到磁盘，而不是被系统 OOM 杀掉
        conn.execute("SET memory_limit='6GB'")
        for bucket in bucket_names:
            files: list[Path] = []
            for month in source_months:
                files.extend(
                    sorted(
                        path
                        for path in (
                            stage_path / f"month={month}" / f"bucket_key={bucket}"
                        ).glob("*.parquet")
                        if path.is_file()
                    )
                )
            if not files:
                raise RuntimeError(f"分桶 {bucket} 在暂存区缺少文件")
            tmp = final_dir / f"bucket={bucket}" / "data.parquet.tmp"
            tmp.parent.mkdir(parents=True, exist_ok=True)
            conn.execute(
                "COPY (SELECT * FROM read_parquet("
                f"{_sql_file_list(files)}, hive_partitioning=false)"
                f" ORDER BY symbol, ts) TO '{_sql_path(tmp)}'"
                " (FORMAT PARQUET, COMPRESSION ZSTD)"
            )
            tmp_by_bucket[bucket] = tmp
    except Exception:
        shutil.rmtree(final_dir, ignore_errors=True)
        raise
    finally:
        conn.close()

    try:
        _verify_bucket_outputs(root_path, year, source_months, tmp_by_bucket)
    except Exception:
        shutil.rmtree(final_dir, ignore_errors=True)
        raise

    with market_write_guard(root_path):
        recover_pending_transaction(root_path)
        state_now = load_symbol_layout_state(root_path, strict=True)
        if state_now is None:
            state_now = {"state_version": SYMBOL_LAYOUT_STATE_VERSION, "years": {}}
        current_version = layout_year_main_version(state_now, year)
        current_months = _ts_major_months(root_path, year)
        if current_version != captured_version or current_months != source_months:
            shutil.rmtree(final_dir, ignore_errors=True)
            print(
                f"[merge {year}] 构建期间源版本或月份发生变化，放弃启用；请重新构建",
                file=sys.stderr,
                flush=True,
            )
            return year, 0, 0, 0

        years_state = state_now["years"]
        try:
            entry = years_state.get(year)
            if not isinstance(entry, dict):
                entry = {}
            entry["main_version"] = captured_version
            entry["status"] = "invalid"
            years_state[year] = entry
            save_symbol_layout_state(root_path, state_now)

            target_base = root_path / "1m" / "symbol_year" / f"year={year}"
            for bucket in sorted(tmp_by_bucket):
                dest = target_base / f"bucket={bucket}" / "data.parquet"
                dest.parent.mkdir(parents=True, exist_ok=True)
                os.replace(tmp_by_bucket[bucket], dest)
            keep = {f"bucket={bucket}" for bucket in tmp_by_bucket}
            if target_base.is_dir():
                for stale in target_base.glob("bucket=*/data.parquet"):
                    if stale.parent.name not in keep:
                        stale.unlink()
                        with contextlib.suppress(OSError):
                            stale.parent.rmdir()
            entry = years_state[year]
            entry["status"] = "valid"
            entry["main_version"] = captured_version
            entry["source_version"] = captured_version
            entry["months"] = list(source_months)
            entry["built_at"] = datetime.now(UTC).isoformat(timespec="seconds")
            years_state[year] = entry
            save_symbol_layout_state(root_path, state_now)
        except Exception:
            shutil.rmtree(final_dir, ignore_errors=True)
            raise
        shutil.rmtree(final_dir, ignore_errors=True)

    total = sum(
        (
            root_path
            / "1m"
            / "symbol_year"
            / f"year={year}"
            / f"bucket={bucket}"
            / "data.parquet"
        ).stat().st_size
        for bucket in tmp_by_bucket
    )
    merged = len(tmp_by_bucket)
    return year, merged, total, len(bucket_names)


def run(args: argparse.Namespace) -> int:
    root = Path(args.market_root)
    stage = Path(args.stage)
    ts_root = root / "1m" / "ts_major"
    if not ts_root.is_dir():
        print(f"找不到 ts_major：{ts_root}", file=sys.stderr)
        return 1
    schema_path = root / "_meta" / "schema.json"
    if schema_path.is_file():
        version = json.loads(schema_path.read_text(encoding="utf-8")).get("schema_version")
        if version != MARKET_SCHEMA_VERSION:
            print(
                f"ts_major 还是 schema_version={version!r}；本脚本只建 v{MARKET_SCHEMA_VERSION} "
                "（UTC 收盘时刻 + 行批次归属）的 symbol_year，请先迁移并重建 _meta。",
                file=sys.stderr,
            )
            return 1

    if args.dry_run:
        import duckdb

        conn = duckdb.connect()
        paths = sorted(ts_root.glob("year=*/month=*/data.parquet"))
        months = [
            f"{path.parent.parent.name.split('=', 1)[1]}-{path.parent.name.split('=', 1)[1]}"
            for path in paths
        ]
        years = sorted({month.split("-")[0] for month in months})
        rows = sum(
            _fetch_int(
                conn,
                f"SELECT num_rows FROM parquet_file_metadata('{path.as_posix()}')",
            )
            for path in paths
        )
        conn.close()
        free = shutil.disk_usage(str(root)).free
        print(f"ts_major：{len(months)} 个月 / {len(years)} 年 / {rows:,} 行")
        print(f"分桶：代码前 {args.bucket_chars} 位（约 50 个桶/年）")
        print(f"暂存：{stage}（峰值约 60 GB，现有盘剩余 {free / 1024**3:,.0f} GB）")
        print(f"目标：{root / '1m' / 'symbol_year'}（约 60 GB）")
        print(f"计划：{len(months)} 次月排序 + {len(years)} 年 × 约 50 次桶合并")
        return 0

    if args.month:
        month, files, size = stage_month(
            (str(root), str(stage), args.month, args.bucket_chars)
        )
        print(f"[stage {month}] {files} 个桶分片 {size / 1024**2:,.0f} MB", flush=True)
        year, merged, total, buckets = merge_year(
            (str(root), str(stage), month.split("-")[0], args.bucket_chars)
        )
        print(f"[merge {year}] {merged}/{buckets} 个桶 {total / 1024**2:,.0f} MB", flush=True)
        return 0

    months = sorted(
        path.parent.parent.name.split("=", 1)[1] + "-" + path.parent.name.split("=", 1)[1]
        for path in ts_root.glob("year=*/month=*/data.parquet")
    )
    years = sorted({month.split("-")[0] for month in months})
    if args.years:
        wanted = {item.strip() for item in args.years.split(",") if item.strip()}
        years = [year for year in years if year in wanted]
    selected = set(years)
    months = [month for month in months if month.split("-")[0] in selected]

    started = time.time()
    if not args.merge_only:
        stage_payloads = [
            (str(root), str(stage), month, args.bucket_chars) for month in months
        ]
        with ProcessPoolExecutor(max_workers=args.jobs) as stage_pool:
            stage_futures = [stage_pool.submit(stage_month, payload) for payload in stage_payloads]
            for index, stage_future in enumerate(as_completed(stage_futures), start=1):
                month_name, files, size = stage_future.result()
                print(
                    f"[stage {index}/{len(months)}] {month_name}: {files} 片"
                    f" {size / 1024**2:,.0f} MB",
                    flush=True,
                )
        print(f"分桶暂存完成，用时 {time.time() - started:,.0f}s", flush=True)

    merge_payloads = [(str(root), str(stage), year, args.bucket_chars) for year in years]
    with ProcessPoolExecutor(max_workers=args.jobs) as merge_pool:
        merge_futures = [merge_pool.submit(merge_year, payload) for payload in merge_payloads]
        for index, merge_future in enumerate(as_completed(merge_futures), start=1):
            year, merged, total, buckets = merge_future.result()
            print(
                f"[merge {index}/{len(years)}] {year}: {merged}/{buckets} 桶 "
                f"{total / 1024**2:,.0f} MB",
                flush=True,
            )

    print(f"symbol_year 完成，总用时 {time.time() - started:,.0f}s", flush=True)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python scripts/build_symbol_layout.py",
        description="建 1m/symbol_year 分桶布局（年 + 代码前两位）",
    )
    parser.add_argument(
        "--market-root",
        default=str(get_settings().market_root),
        help="行情库根目录（默认 Settings.market_root）",
    )
    parser.add_argument(
        "--stage", default="D:/data/market/_symbol_stage", help="分桶暂存目录"
    )
    parser.add_argument("--bucket-chars", type=int, default=BUCKET_CHARS, help="桶键取代码前几位")
    parser.add_argument("--jobs", type=int, default=3, help="并行进程数（每个约 5 GB 内存）")
    parser.add_argument("--month", default=None, help="只处理某个月（YYYY-MM，试跑用）")
    parser.add_argument(
        "--merge-only", action="store_true", help="跳过暂存，只做年度桶合并（暂存已存在时用）"
    )
    parser.add_argument("--years", default=None, help="只合并这些年份，逗号分隔，例如 2022,2023")
    parser.add_argument("--dry-run", action="store_true", help="只打印计划")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return run(args)


if __name__ == "__main__":  # pragma: no cover - 入口
    raise SystemExit(main())
