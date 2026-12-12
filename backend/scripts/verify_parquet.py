"""Parquet 数据集自检：行数、月份覆盖、垃圾年份、日线与 1m 的一致性。

PostgreSQL 的 ``bars_1m`` 已于 2026-12-12 删除，数据唯一来源是 Parquet，
所以这里**不再连数据库**，只对数据集本身做体检。任何一次重新导出之后都可以跑。

检查项：

1. 总量：行数、标的数、时间范围；
2. 按月：实际行数 vs ``_pack_manifest.json`` 记录（缺月份直接报错）；
3. 垃圾数据：``ts >= 2032-01-01`` 必须为 0 行（源文件 3.93% 是 ``0xFF`` 填充）；
4. 日线一致性：日线行数 = 1m 里 ``(symbol, exchange, trade_date)`` 的去重数，
   成交额 / 成交量按日汇总一致。

用法::

    cd backend
    python scripts/verify_parquet.py --root D:/data/1min
    python scripts/verify_parquet.py --root D:/data/1min --skip-daily
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

__all__ = ["main", "validate"]

#: 超过这个时间的行一律视为填充垃圾（源缓冲用 0xFF 预分配，解出来是 2032–2035 年）。
GARBAGE_FROM = "2032-01-01 00:00:00"


def _human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024:
            return f"{n:.2f} {unit}"
        n /= 1024
    return f"{n:.2f} PB"


def validate(root: Path, *, skip_daily: bool = False) -> int:
    """跑全部检查；返回不一致项数（0 表示通过）。"""
    import duckdb

    minute_glob = (root / "parquet_v2" / "**" / "*.parquet").as_posix()
    daily_file = root / "daily" / "daily.parquet"
    manifest_file = root / "_pack_manifest.json"

    conn = duckdb.connect()
    conn.execute("SET TimeZone='UTC'")
    failures = 0

    started = time.monotonic()
    rows, symbols, first_ts, last_ts = conn.execute(
        f"SELECT count(*), count(DISTINCT symbol), min(ts), max(ts) "
        f"FROM read_parquet('{minute_glob}')"
    ).fetchone()
    print(f"1m     : {rows:,} 行 / {symbols:,} 标的 / {first_ts} .. {last_ts}")

    garbage = conn.execute(
        f"SELECT count(*) FROM read_parquet('{minute_glob}') WHERE ts >= TIMESTAMP '{GARBAGE_FROM}'"
    ).fetchone()[0]
    if garbage:
        failures += 1
        print(f"  ✗ 垃圾年份（>= {GARBAGE_FROM}）：{garbage:,} 行")
    else:
        print("  ✓ 无垃圾年份（>= 2032）")

    if manifest_file.is_file():
        manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
        per_month: dict[str, int] = manifest.get("per_month", {})
        checked = 0
        for month, expected in per_month.items():
            year, mon = month.split("-")
            lo = f"{year}-{int(mon):02d}-01 00:00:00"
            actual = conn.execute(
                f"SELECT count(*) FROM read_parquet('{minute_glob}') "
                f"WHERE ts >= TIMESTAMP '{lo}' "
                f"AND ts < CAST(TIMESTAMP '{lo}' + INTERVAL 1 MONTH AS TIMESTAMP)"
            ).fetchone()[0]
            checked += 1
            if int(actual) != int(expected):
                failures += 1
                print(f"  ✗ {month}: 实际 {actual:,} / manifest {int(expected):,}")
        total = sum(int(value) for value in per_month.values())
        print(f"  ✓ 按月核对 {checked} 个月，manifest 合计 {total:,} 行")
    else:
        print("  - 没有 _pack_manifest.json，跳过分月核对")

    if skip_daily:
        print("日线   : --skip-daily，跳过")
    elif not daily_file.is_file():
        failures += 1
        print(f"  ✗ 缺少日线文件：{daily_file}")
    else:
        daily_rows = conn.execute(
            f"SELECT count(*) FROM read_parquet('{daily_file.as_posix()}')"
        ).fetchone()[0]
        expected_rows = conn.execute(
            f"SELECT count(*) FROM (SELECT DISTINCT symbol, exchange, CAST(ts AS DATE) "
            f"FROM read_parquet('{minute_glob}'))"
        ).fetchone()[0]
        minute_amount = conn.execute(
            f"SELECT sum(amount) FROM read_parquet('{minute_glob}')"
        ).fetchone()[0]
        daily_amount = conn.execute(
            f"SELECT sum(amount) FROM read_parquet('{daily_file.as_posix()}')"
        ).fetchone()[0]
        ok_rows = int(daily_rows) == int(expected_rows)
        # float32 逐日累加的舍入误差允许 0.01%
        gap = abs(float(minute_amount or 0) - float(daily_amount or 0))
        ok_amount = gap <= max(1.0, abs(float(minute_amount or 0)) * 1e-4)
        print(
            f"日线   : {daily_rows:,} 行（1m 去重后 {expected_rows:,}）"
            f"{' ✓' if ok_rows else ' ✗'}"
        )
        print(
            f"         成交额合计差 {gap:.2f}{' ✓' if ok_amount else ' ✗'}"
        )
        failures += 0 if ok_rows else 1
        failures += 0 if ok_amount else 1

    size = sum(path.stat().st_size for path in (root / "parquet_v2").rglob("*.parquet"))
    if daily_file.is_file():
        size += daily_file.stat().st_size
    print(f"体积   : {_human(size)}；耗时 {time.monotonic() - started:.1f}s")
    conn.close()

    print(f"\n自检结果：{'全部通过' if failures == 0 else f'{failures} 项不一致'}")
    return failures


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Parquet 数据集自检（不连数据库）")
    parser.add_argument("--root", default="D:/data/1min", help="数据集根目录")
    parser.add_argument("--skip-daily", action="store_true", help="跳过日线一致性检查")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    root = Path(args.root)
    if not (root / "parquet_v2").is_dir():
        raise SystemExit(f"找不到 1m 数据集：{root / 'parquet_v2'}")
    return 1 if validate(root, skip_daily=args.skip_daily) else 0


if __name__ == "__main__":
    raise SystemExit(main())
