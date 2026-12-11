"""把通达信 ``.lc1`` 导出成 Parquet（时间序月布局），供 DuckDB 做全市场研究。

**为什么是两段**

源数据是「一标的一个文件」，而全市场横截面查询需要「一个月一个文件」。旧导出
（一标的一文件）实测横截面要 **3,106 ms**：2,351 个文件、每个只有一个覆盖 27 年的
row group，谓词下推彻底失效；换成按月、文件内按 ``ts`` 排序后是 **4.5 ms**。
差 690 倍的不是引擎，是布局。

- ``raw``  阶段：多进程解析 ``.lc1`` → 每个标的一個 Parquet（按 ``ts`` 排序，
  row group 约 6 万行 ≈ 一年），供 ``pack`` 阶段按时间裁剪；
- ``pack`` 阶段：DuckDB 逐月读取 → ``year=YYYY/month=MM/data.parquet``，
  文件内按 ``(ts, symbol)`` 排序。

**为什么写 CSV 再转**

这条链路刻意只依赖 ``duckdb``：DuckDB 自己就能写 Parquet，但**从 Python 内存接收
数据的通道（Arrow / pandas）需要额外依赖** ``pyarrow``。当前环境是 Python 3.14，
``pyarrow`` 没有预编译包、源码构建失败。所以 raw 阶段先按标的写一份定长 CSV，
再让 DuckDB 把它转成 Parquet——代价是一次约 300 GB 的临时写入（按标的删除，
峰值只有几十 MB），换来零额外依赖。

**口径**与 ``import_tdx.py`` 完全共用 ``scripts/lc1_reader.py``：垃圾前缀过滤、
09:30 竞价并入首根、结束时间 → 开始时间。少一条就会凭空多出约 1.98 亿行。

用法::

    cd backend

    python scripts/export_parquet.py --out D:/data/1min --workers 8 \\
        --root "D:/data/1min/vipdoc_个股_2000-2026.9.30(完整版)" \\
        --root "D:/data/1min/vipdoc_场内基金_2000-2026.9.30(完整版)" \\
        --root "D:/data/1min/vipdoc_指数_2000-2026.9.30 (完整版)"

    python scripts/export_parquet.py ... --stage raw     # 只解析
    python scripts/export_parquet.py ... --stage pack    # 只按月重排

产物::

    D:/data/1min/
    ├── _raw/<symbol>.<exchange>.parquet      # 中间产物，pack 后可删
    └── parquet_v2/year=2024/month=06/data.parquet
"""

from __future__ import annotations

import argparse
import json
import multiprocessing
import os
import sys
import time
from collections.abc import Iterable, Iterator
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from scripts.lc1_reader import (  # noqa: E402
    discover_files,
    iter_merged_rows,
)

__all__ = ["export_symbol", "main", "pack_months"]

#: CSV 的列定义（raw 阶段的中间格式）。
#: 价格保留 4 位小数、成交额 2 位——与 ``import_tdx.py`` 写 ``numeric(12,4)`` /
#: ``numeric(20,4)`` 的口径一致，避免 float32 的二进制尾巴污染数值。
CSV_COLUMNS: dict[str, str] = {
    "symbol": "VARCHAR",
    "exchange": "VARCHAR",
    "epoch": "BIGINT",
    "open": "FLOAT",
    "high": "FLOAT",
    "low": "FLOAT",
    "close": "FLOAT",
    "volume": "BIGINT",
    "amount": "FLOAT",
}


def _write_csv(path: Path, symbol: str, exchange: str, rows: Iterable[tuple]) -> int:
    """把一根根 K 线写成定长 CSV（``epoch`` 秒 + 4 位小数价格）；返回行数。

    不用 ``csv.writer``：它每行要跑一遍状态机，实测比手工格式化慢 2 倍以上，
    而这里是 48 亿行的热路径。
    """
    written = 0
    batch: list[str] = []
    with path.open("w", encoding="utf-8", newline="") as handle:
        for ts, open_price, high, low, close, volume, amount in rows:
            batch.append(
                f"{symbol},{exchange},{int(ts.timestamp())},"
                f"{open_price:.4f},{high:.4f},{low:.4f},{close:.4f},"
                f"{volume},{amount:.2f}"
            )
            if len(batch) >= 50_000:
                handle.write("\n".join(batch))
                handle.write("\n")
                written += len(batch)
                batch.clear()
        if batch:
            handle.write("\n".join(batch))
            handle.write("\n")
            written += len(batch)
    return written


def _csv_to_parquet(conn, csv_path: Path, dest: Path, row_group_size: int) -> None:
    """让 DuckDB 把 CSV 转成 Parquet。

    时间列用 ``epoch_ms`` 还原：它返回**不带时区**的 ``TIMESTAMP``（UTC 墙钟），
    而 ``to_timestamp`` 返回 ``TIMESTAMPTZ``，会被会话时区再解释一次——本机是
    Asia/Shanghai，那样会整体偏移 8 小时。
    """
    columns = ", ".join(f"'{name}': '{kind}'" for name, kind in CSV_COLUMNS.items())
    conn.execute(
        f"""
        COPY (
            SELECT symbol, exchange,
                   epoch_ms(CAST(epoch AS BIGINT) * 1000) AS ts,
                   open, high, low, close, volume, amount
            FROM read_csv('{csv_path.as_posix()}', header=false, columns={{{columns}}})
        ) TO '{dest.as_posix()}'
        (FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE {int(row_group_size)})
        """
    )


def export_symbol(
    path: Path,
    symbol: str,
    exchange: str,
    dest: Path,
    tz_name: str,
    *,
    row_group_size: int = 60_000,
    conn: object | None = None,
) -> dict[str, object]:
    """解析一个 ``.lc1`` 并写成按 ``ts`` 排序的 Parquet；返回统计。"""
    import duckdb

    tz = ZoneInfo(tz_name)
    dest.parent.mkdir(parents=True, exist_ok=True)
    csv_path = dest.with_suffix(".csv")

    previous: datetime | None = None
    non_monotonic = 0
    first_ts: str | None = None
    last_ts: str | None = None

    def rows() -> Iterator[tuple]:
        nonlocal previous, non_monotonic, first_ts, last_ts
        for row in iter_merged_rows(path, tz):
            moment = row[0]
            if previous is not None and moment < previous:
                non_monotonic += 1
            previous = moment
            if first_ts is None:
                first_ts = moment.isoformat()
            last_ts = moment.isoformat()
            yield row

    try:
        written = _write_csv(csv_path, symbol, exchange, rows())
        if not written:
            dest.unlink(missing_ok=True)
            return {
                "symbol": symbol,
                "exchange": exchange,
                "source": str(path),
                "rows": 0,
                "first_ts": None,
                "last_ts": None,
                "non_monotonic": 0,
            }
        own_conn = conn is None
        database = duckdb.connect() if own_conn else conn
        try:
            _csv_to_parquet(database, csv_path, dest, row_group_size)
        finally:
            if own_conn:
                database.close()  # type: ignore[union-attr]
    finally:
        csv_path.unlink(missing_ok=True)

    return {
        "symbol": symbol,
        "exchange": exchange,
        "source": str(path),
        "rows": written,
        "first_ts": first_ts,
        "last_ts": last_ts,
        "non_monotonic": non_monotonic,
    }


def _export_chunk(
    targets: list[tuple[str, str, Path]],
    raw_dir: str,
    tz_name: str,
    row_group_size: int,
) -> list[dict[str, object]]:
    """多进程入口：顺序处理一组文件，共用一个 DuckDB 连接。"""
    import duckdb

    conn = duckdb.connect()
    conn.execute("SET TimeZone='UTC'")
    # 每个 worker 只给 1 个线程：CSV→Parquet 是 I/O 与小批量转换，
    # 多进程已经用满 CPU；worker 内再开多线程会互相抢核，实测反而慢一个数量级。
    conn.execute("SET threads=1")
    results: list[dict[str, object]] = []
    try:
        for symbol, exchange, path in targets:
            dest = Path(raw_dir) / f"{symbol}.{exchange}.parquet"
            results.append(
                export_symbol(
                    path, symbol, exchange, dest, tz_name,
                    row_group_size=row_group_size, conn=conn,
                )
            )
    finally:
        conn.close()
    return results


def _split(items: list[object], parts: int) -> list[list[object]]:
    """按数量均分（源文件大小差异大，按文件数切已经够用）。"""
    parts = max(1, parts)
    chunks: list[list[object]] = [[] for _ in range(parts)]
    for index, item in enumerate(items):
        chunks[index % parts].append(item)
    return [chunk for chunk in chunks if chunk]


def _iter_months(first: tuple[int, int], last: tuple[int, int]) -> Iterator[tuple[int, int]]:
    year, month = first
    while (year, month) <= last:
        yield year, month
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)


def pack_months(
    raw_dir: Path,
    out_dir: Path,
    months: Iterable[tuple[int, int]],
    *,
    threads: int,
    memory_limit: str,
    temp_dir: Path,
    row_group_size: int = 500_000,
) -> dict[str, int]:
    """把 ``raw`` 里的按标的文件按月重排成 ``year=/month=`` 布局。"""
    import duckdb

    conn = duckdb.connect()
    conn.execute("SET TimeZone='UTC'")
    conn.execute(f"SET threads={int(threads)}")
    conn.execute(f"SET memory_limit='{memory_limit}'")
    temp_dir.mkdir(parents=True, exist_ok=True)
    conn.execute(f"SET temp_directory='{temp_dir.as_posix()}'")

    glob = (raw_dir / "*.parquet").as_posix()
    counts: dict[str, int] = {}
    try:
        for year, month in months:
            lo = datetime(year, month, 1)
            hi = datetime(year + (month == 12), (month % 12) + 1, 1)
            dest = out_dir / f"year={year}" / f"month={month:02d}" / "data.parquet"
            dest.parent.mkdir(parents=True, exist_ok=True)

            started = time.monotonic()
            conn.execute(
                f"""
                COPY (
                    SELECT symbol, exchange, ts, open, high, low, close, volume, amount
                    FROM read_parquet('{glob}')
                    WHERE ts >= TIMESTAMP '{lo:%Y-%m-%d %H:%M:%S}'
                      AND ts <  TIMESTAMP '{hi:%Y-%m-%d %H:%M:%S}'
                    ORDER BY ts, symbol
                ) TO '{dest.as_posix()}'
                (FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE {int(row_group_size)})
                """
            )
            rows = conn.execute(
                f"SELECT count(*) FROM read_parquet('{dest.as_posix()}')"
            ).fetchone()
            count = int(rows[0]) if rows else 0
            if count == 0:
                dest.unlink(missing_ok=True)
                dest.parent.rmdir()
                continue
            counts[f"{year}-{month:02d}"] = count
            print(
                f"  {year}-{month:02d}  {count:>12,} 行  {time.monotonic() - started:5.1f}s",
                flush=True,
            )
    finally:
        conn.close()

    return counts


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="通达信 .lc1 → Parquet（时间序月布局）")
    parser.add_argument(
        "--root",
        action="append",
        required=True,
        help="源目录，可重复；每个目录下是 {sh,sz,bj}/minline",
    )
    parser.add_argument("--out", required=True, help="输出根目录（例如 D:/data/1min）")
    parser.add_argument(
        "--stage",
        choices=("raw", "pack", "all"),
        default="all",
        help="raw=解析成按标的分文件；pack=按月重排；all=两段都跑",
    )
    parser.add_argument("--exchanges", default="sh,sz,bj", help="要导的交易所前缀，默认全部")
    parser.add_argument("--workers", type=int, default=min(8, os.cpu_count() or 4))
    parser.add_argument("--timezone", default="Asia/Shanghai")
    parser.add_argument(
        "--row-group-size", type=int, default=60_000, help="raw 阶段 row group 行数"
    )
    parser.add_argument("--pack-threads", type=int, default=min(8, os.cpu_count() or 4))
    parser.add_argument("--pack-memory", default="8GB", help="DuckDB 内存上限")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    out_dir = Path(args.out)
    raw_dir = out_dir / "_raw"
    pack_dir = out_dir / "parquet_v2"
    temp_dir = out_dir / "_duckdb_tmp"
    prefixes = [item.strip() for item in args.exchanges.split(",") if item.strip()]

    targets: dict[tuple[str, str], Path] = {}
    for root_text in args.root:
        root = Path(root_text)
        if not root.is_dir():
            raise SystemExit(f"源目录不存在：{root}")
        for symbol, exchange, path in discover_files(root, prefixes):
            targets.setdefault((symbol, exchange.value), path)
    if not targets:
        raise SystemExit("没有找到任何 .lc1 文件")

    print(f"待导出 {len(targets):,} 个标的", flush=True)
    started = time.monotonic()

    if args.stage in ("raw", "all"):
        raw_dir.mkdir(parents=True, exist_ok=True)
        items = [(symbol, exchange, path) for (symbol, exchange), path in sorted(targets.items())]
        chunks = _split(items, args.workers)
        results: list[dict[str, object]] = []
        print(f"raw 阶段：{len(chunks)} 个进程", flush=True)
        if len(chunks) == 1:
            results = _export_chunk(
                chunks[0], str(raw_dir), args.timezone, args.row_group_size  # type: ignore[arg-type]
            )
        else:
            context = multiprocessing.get_context("spawn")
            with ProcessPoolExecutor(max_workers=len(chunks), mp_context=context) as pool:
                futures = [
                    pool.submit(
                        _export_chunk, chunk, str(raw_dir), args.timezone, args.row_group_size
                    )
                    for chunk in chunks
                ]
                for future in futures:
                    results.extend(future.result())
        rows = sum(int(item["rows"]) for item in results)  # type: ignore[arg-type]
        non_monotonic = sum(int(item["non_monotonic"]) for item in results)  # type: ignore[arg-type]
        manifest = {
            "stage": "raw",
            "roots": args.root,
            "timezone": args.timezone,
            "files": len(results),
            "rows": rows,
            "non_monotonic": non_monotonic,
            "elapsed_sec": round(time.monotonic() - started, 1),
            "symbols": results,
        }
        (out_dir / "_raw_manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8"
        )
        print(f"raw 完成：{len(results):,} 个文件 / {rows:,} 行", flush=True)

    if args.stage in ("pack", "all"):
        months: list[tuple[int, int]] = []
        # 用 raw manifest 里的时间范围推算月份，避免再扫一遍源文件。
        manifest_path = out_dir / "_raw_manifest.json"
        if manifest_path.is_file():
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            stamps = [
                item["first_ts"] for item in manifest.get("symbols", []) if item.get("first_ts")
            ]
            ends = [
                item["last_ts"] for item in manifest.get("symbols", []) if item.get("last_ts")
            ]
            first = datetime.fromisoformat(min(stamps))
            last = datetime.fromisoformat(max(ends))
            months = list(_iter_months((first.year, first.month), (last.year, last.month)))
        if not months:
            raise SystemExit("pack 阶段需要先跑 raw（缺少 _raw_manifest.json）")

        print(f"pack 阶段：{len(months)} 个月", flush=True)
        counts = pack_months(
            raw_dir,
            pack_dir,
            months,
            threads=args.pack_threads,
            memory_limit=args.pack_memory,
            temp_dir=temp_dir,
            row_group_size=args.row_group_size * 8,
        )
        total = sum(counts.values())
        (out_dir / "_pack_manifest.json").write_text(
            json.dumps(
                {
                    "stage": "pack",
                    "months": len(counts),
                    "rows": total,
                    "per_month": counts,
                    "elapsed_sec": round(time.monotonic() - started, 1),
                },
                ensure_ascii=False,
                indent=1,
            ),
            encoding="utf-8",
        )
        print(f"pack 完成：{len(counts)} 个月 / {total:,} 行", flush=True)

    print(f"总耗时 {time.monotonic() - started:.1f}s", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
