"""把 1 分钟 Parquet 聚合成日线 Parquet——日频选股的研究主面。

**为什么单独一层**

日频选股每天要的是「全市场每只票一行」。1 分钟线是 48 亿行，而日线只有约
4,700 万行（8,793 标的 × 约 5,400 交易日）：聚合成日线后，横截面查询从「扫一个
月分区」降到「扫一张 1–2 GB 的小表」，甚至能整表进内存。

**口径**

- ``trade_date`` 取 **UTC 日期**：A 股连续竞价是 01:30–07:00 UTC，与上海日期同一天；
- ``open`` 取当日第一根的开盘价、``close`` 取最后一根的收盘价——09:30 竞价已经在
  导出 1 分钟线时并入第一根，所以这里不用再处理竞价；
- ``volume`` / ``amount`` 求和；``bars`` 记录当日根数（正常 240，停牌 / 半天交易不同）；
- **不复权**：源数据没有公司行为信息，日线是原始价。跨除权日的收益率需要另接
  复权因子（预留 ``adj_factor`` 位，见执行清单 §1）。

用法::

    cd backend
    python scripts/build_daily_bars.py --src D:/data/1min/parquet_v2 \\
        --out D:/data/1min/daily
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

__all__ = ["build_daily", "main"]


def build_daily(
    minute_glob: str,
    dest: str,
    *,
    threads: int = 8,
    memory_limit: str = "8GB",
    temp_dir: str | None = None,
    row_group_size: int = 1_000_000,
) -> dict[str, object]:
    """从 1 分钟 Parquet 聚合出日线 Parquet，返回统计。"""
    import duckdb

    dest_path = Path(dest)
    dest_path.parent.mkdir(parents=True, exist_ok=True)

    conn = duckdb.connect()
    conn.execute("SET TimeZone='UTC'")
    conn.execute(f"SET threads={int(threads)}")
    conn.execute(f"SET memory_limit='{memory_limit}'")
    if temp_dir:
        Path(temp_dir).mkdir(parents=True, exist_ok=True)
        conn.execute(f"SET temp_directory='{Path(temp_dir).as_posix()}'")

    started = time.monotonic()
    try:
        conn.execute(
            f"""
            COPY (
                SELECT symbol,
                       exchange,
                       CAST(ts AS DATE) AS trade_date,
                       arg_min(open, ts)  AS open,
                       max(high)          AS high,
                       min(low)           AS low,
                       arg_max(close, ts) AS close,
                       CAST(sum(volume) AS BIGINT)  AS volume,
                       CAST(sum(amount) AS DOUBLE)  AS amount,
                       CAST(count(*) AS INTEGER)    AS bars
                FROM read_parquet('{minute_glob}')
                GROUP BY 1, 2, 3
                ORDER BY trade_date, symbol
            ) TO '{dest_path.as_posix()}'
            (FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE {row_group_size})
            """
        )
        summary = conn.execute(
            f"""
            SELECT count(*)                AS rows,
                   count(DISTINCT trade_date) AS days,
                   min(trade_date)         AS first_day,
                   max(trade_date)         AS last_day,
                   count(DISTINCT symbol)  AS symbols
            FROM read_parquet('{dest_path.as_posix()}')
            """
        ).fetchone()
    finally:
        conn.close()

    rows, days, first_day, last_day, symbols = summary  # type: ignore[misc]
    result: dict[str, object] = {
        "rows": int(rows),
        "days": int(days),
        "symbols": int(symbols),
        "first_day": str(first_day),
        "last_day": str(last_day),
        "bytes": dest_path.stat().st_size,
        "elapsed_sec": round(time.monotonic() - started, 1),
        "source": minute_glob,
        "dest": str(dest_path),
    }
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="1 分钟 Parquet → 日线 Parquet")
    parser.add_argument("--src", required=True, help="1 分钟数据集目录（含 year=/month=）")
    parser.add_argument("--out", required=True, help="输出目录（写 daily.parquet）")
    parser.add_argument("--threads", type=int, default=8)
    parser.add_argument("--memory", default="8GB")
    parser.add_argument("--temp-dir", default=None)
    parser.add_argument("--manifest", default=None, help="可选：把统计写到这个 JSON")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    src = Path(args.src)
    if not src.is_dir():
        raise SystemExit(f"1 分钟数据集不存在：{src}")

    glob = (src / "**" / "*.parquet").as_posix()
    result = build_daily(
        glob,
        (Path(args.out) / "daily.parquet").as_posix(),
        threads=args.threads,
        memory_limit=args.memory,
        temp_dir=args.temp_dir,
    )
    print(
        "日线完成：{rows:,} 行 / {symbols:,} 标的 / {days:,} 个交易日 "
        "[{first_day} .. {last_day}]，{mb:.1f} MB，{elapsed_sec}s".format(
            **{**result, "mb": int(result["bytes"]) / 1e6}  # type: ignore[arg-type]
        )
    )

    manifest = args.manifest or (Path(args.out) / "_daily_manifest.json").as_posix()
    Path(manifest).write_text(
        json.dumps({**result, "built_at": datetime.now().isoformat(timespec="seconds")},
                   ensure_ascii=False, indent=1),
        encoding="utf-8",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
