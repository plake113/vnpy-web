"""建 ``1m/symbol_year`` 分桶布局：``year=YYYY/bucket=XX/data.parquet``。

文件内按 ``(symbol, ts)`` 排序。

**为什么需要第二份布局**：``ts_major`` 的文件内按 ``(ts, symbol)`` 排序，同一分钟几千个标的
连续写入，所以 ``symbol`` 的 row group 统计是 ``000001~999999``，单标的长历史查询无法裁剪
（实测 20 年 10.8 秒）。按 ``symbol`` 排序后统计收窄到相邻几个代码，单标的查询只扫 1 个
row group（实测 1/555）。

**为什么分桶而不是一个标的一个文件**：全局按 symbol 排序 48 亿行要 10 小时并溢出 596 GB
（实测）；分桶后每份只有几十 MB，内存有界。桶键取代码前 2 位（如 ``60`` / ``00`` / ``68``），
一个标的一辈子只落在一个桶里。

两趟：

1. 按月：把该月数据按桶分区写出到暂存区（每个月一次排序，40M 行级别，内存有界）；
2. 按年：把某年同一桶的 12 个月分片按 ``(symbol, ts)`` 合并成一个文件。

用法::

    cd backend
    python scripts/build_symbol_layout.py --dry-run
    python scripts/build_symbol_layout.py --month 2004-01     # 单月试跑
    python scripts/build_symbol_layout.py --jobs 3             # 全量
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from collections.abc import Sequence
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import get_settings  # noqa: E402
from app.services.market_store import MARKET_SCHEMA_VERSION  # noqa: E402

__all__ = ["main", "merge_year", "stage_month"]

BUCKET_CHARS = 2


def bucket_key_sql(alias: str = "p", chars: int = BUCKET_CHARS) -> str:
    return f"substr({alias}.symbol, 1, {chars})"


def stage_month(payload: tuple[str, str, str, int]) -> tuple[str, int, int]:
    """按月分桶写到暂存区；返回 (month, 文件数, 字节数)。"""
    import duckdb

    root, stage, month, chars = payload
    year, mm = month.split("-")
    src = Path(root) / "1m" / "ts_major" / f"year={year}" / f"month={mm}" / "data.parquet"
    dest = Path(stage) / f"month={year}-{mm}"
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)

    conn = duckdb.connect()
    try:
        conn.execute(f"SET temp_directory='{Path(stage).as_posix()}/_spill'")
        conn.execute(
            f"""
            COPY (
                SELECT *, {bucket_key_sql('p', chars)} AS bucket_key
                FROM read_parquet('{src.as_posix()}') p
                ORDER BY bucket_key, symbol, ts
            ) TO '{dest.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD, PARTITION_BY (bucket_key))
            """
        )
    finally:
        conn.close()

    files = list(dest.rglob("*.parquet"))
    return month, len(files), sum(path.stat().st_size for path in files)


def merge_year(payload: tuple[str, str, str, int]) -> tuple[str, int, int, int]:
    """把某年同一桶的月份分片合并成 ``year=YYYY/bucket=XX/data.parquet``。"""
    import duckdb

    root, stage, year, chars = payload
    groups = [
        (Path(stage) / f"month={year}-{m:02d}").glob("bucket_key=*") for m in range(1, 13)
    ]
    buckets = sorted({path.name for group in groups for path in group})
    if not buckets:
        return year, 0, 0, 0

    conn = duckdb.connect()
    merged = 0
    total = 0
    try:
        conn.execute(f"SET temp_directory='{Path(stage).as_posix()}/_spill'")
        # 大年份的单个桶可达 3,000 万行；限内存让它溢出到磁盘，而不是被系统 OOM 杀掉
        conn.execute("SET memory_limit='6GB'")
        for name in buckets:
            bucket = name.split("=", 1)[1]
            # DuckDB 分区写出的文件名是 data_0.parquet（不是 data.parquet），用 glob 取
            files = [
                path.as_posix()
                for m in range(1, 13)
                for path in (Path(stage) / f"month={year}-{m:02d}" / name).glob("*.parquet")
            ]
            if not files:
                continue
            dest = (
                Path(root)
                / "1m"
                / "symbol_year"
                / f"year={year}"
                / f"bucket={bucket}"
                / "data.parquet"
            )
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_suffix(".parquet.tmp")
            file_list = "[" + ", ".join(f"'{path}'" for path in files) + "]"
            conn.execute(
                f"COPY (SELECT * EXCLUDE bucket_key FROM read_parquet({file_list})"
                f" ORDER BY symbol, ts) TO '{tmp.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)"
            )
            os.replace(tmp, dest)
            merged += 1
            total += dest.stat().st_size
    finally:
        conn.close()
    return year, merged, total, len(buckets)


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
                "（ts=UTC 收盘时刻）的 symbol_year，请先迁移并重建 _meta。",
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
            conn.execute(
                f"SELECT num_rows FROM parquet_file_metadata('{path.as_posix()}')"
            ).fetchone()[0]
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

    started = time.time()
    if not args.merge_only:
        payloads = [(str(root), str(stage), month, args.bucket_chars) for month in months]
        with ProcessPoolExecutor(max_workers=args.jobs) as pool:
            futures = [pool.submit(stage_month, payload) for payload in payloads]
            for index, future in enumerate(as_completed(futures), start=1):
                month, files, size = future.result()
                print(
                    f"[stage {index}/{len(months)}] {month}: {files} 片"
                    f" {size / 1024**2:,.0f} MB",
                    flush=True,
                )
        print(f"分桶暂存完成，用时 {time.time() - started:,.0f}s", flush=True)

    payloads = [(str(root), str(stage), year, args.bucket_chars) for year in years]
    with ProcessPoolExecutor(max_workers=args.jobs) as pool:
        futures = [pool.submit(merge_year, payload) for payload in payloads]
        for index, future in enumerate(as_completed(futures), start=1):
            year, merged, total, buckets = future.result()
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
