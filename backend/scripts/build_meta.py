"""重建行情库的 ``_meta``（数据集结构说明 + 逐月统计 + 可选标的索引）。

``_meta`` 是数据集**自带的结构事实**：`schema.json` 记录列、排序键、分区方式与版本，
`month=YYYY-MM.json` 记录每月行数与首末时间（`/api/v1/market/overview` 直接读它，
不扫数据）。行情库改动（合并新月份、重跑构建）之后需要重算一次。

时间口径：schema_version 2 的 ``ts`` 是 **UTC 收盘时刻**（naive 墙钟）；v3 在末尾追加
可空 ``ingest_batch_id``（旧行 / 迁移行为 NULL，回测严格拒绝）。如果数据仍是 v1「开始
时刻」，必须先运行 ``scripts/migrate_market_time.py``，不能只重算 ``_meta`` 把旧数据标成
新结构；v2→v3 见 ``scripts/migrate_market_attribution.py``。

用法::

    cd backend

    python scripts/build_meta.py                    # 重算 schema + 逐月统计（几秒）
    python scripts/build_meta.py --with-symbols     # 另生成 symbols.json（全库扫一遍，几分钟）
    python scripts/build_meta.py --market-root D:/data/market
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Sequence
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import get_settings  # noqa: E402
from app.services.market_store import MARKET_SCHEMA_VERSION  # noqa: E402

__all__ = ["main", "write_meta"]

SCHEMA_VERSION = MARKET_SCHEMA_VERSION

#: 分钟线的列（与 ``MarketStore`` 的 ``_MINUTE_COLUMNS`` 一致）；日线多一列 ``bar_count``。
#: v3 在末尾追加可空 ``ingest_batch_id``（旧版 v2 仍保留 9/10 列，供旧迁移测试显式生成）。
COLUMNS_V2 = ("mic", "symbol", "ts", "open", "high", "low", "close", "volume", "amount")
DAILY_COLUMNS_V2 = (*COLUMNS_V2, "bar_count")
COLUMNS = (*COLUMNS_V2, "ingest_batch_id")
DAILY_COLUMNS = (*DAILY_COLUMNS_V2, "ingest_batch_id")


def write_meta(
    *,
    market_root: Path,
    with_symbols: bool = False,
    schema_version: int = SCHEMA_VERSION,
) -> dict[str, object]:
    """生成 ``_meta``：schema、逐月校验文件、（可选）标的索引。

    月统计只读 Parquet 的文件级元数据（``sum(row_group_num_rows)`` + ``ts`` 列的
    ``min/max`` 统计），不扫数据——48 亿行扫一遍要好几分钟，元数据是毫秒级。

    ``schema_version`` 默认当前版本；只有历史迁移（v1→v2）会显式传入 2。调用方需自行
    保证数据列与所写版本一致。
    """
    if schema_version not in (2, 3):
        raise ValueError(f"不支持的 schema_version：{schema_version!r}")
    minute_columns = COLUMNS if schema_version >= 3 else COLUMNS_V2
    daily_columns = DAILY_COLUMNS if schema_version >= 3 else DAILY_COLUMNS_V2
    import duckdb

    conn = duckdb.connect()
    meta_root = market_root / "_meta"
    if schema_version == 3:
        previous = meta_root / "schema.json"
        if (
            previous.is_file()
            and json.loads(previous.read_text(encoding="utf-8")).get("schema_version") != 3
        ):
            raise ValueError("旧版行情库需显式迁移，不允许直接重建为 v3")
        for interval, expected in (("1m", minute_columns), ("d", daily_columns)):
            for path in (market_root / interval).rglob("data.parquet"):
                columns = conn.execute(
                    "DESCRIBE SELECT * FROM read_parquet(?, hive_partitioning=false)", [str(path)]
                ).fetchall()
                if tuple(row[0] for row in columns) != tuple(expected):
                    raise ValueError(f"行情文件列与 v3 不符：{path}")
    meta_root.mkdir(parents=True, exist_ok=True)

    schema = {
        "schema_version": schema_version,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "layouts": {
            "1m/ts_major": {"sort": ["ts", "symbol"], "partition": ["year", "month"]},
            "1m/symbol_year": {"sort": ["symbol", "ts"], "partition": ["year", "bucket"]},
            "1m/_delta": {"partition": ["date"], "merged_monthly": True},
            "d/ts_major": {"sort": ["ts", "symbol"], "single_file": True},
        },
        "columns": {"1m": list(minute_columns), "d": list(daily_columns)},
        "mic": {"standard": "ISO 10383", "values": ["XSHG", "XSHE", "BJSE"]},
        "time": {
            "timezone": "UTC",
            "bar_ts": "close",
            "encoding": "naive UTC wall clock",
            "minute_ts": "minute close; source end time (not start time)",
            "daily_ts": "trade_date 15:00 Asia/Shanghai = trade_date 07:00 UTC",
        },
        "attribution": (
            {
                "column": "ingest_batch_id",
                "nullable": True,
                "meaning": "写入批次 ID；旧行 / 迁移行为 NULL，回测严格拒绝",
                "ledger": "_meta/ingest_ledger/records-YYYY-MM.jsonl",
                "evidence_digest": "批次 ID + 规范化无复权证据的 SHA-256",
            }
            if schema_version >= 3
            else None
        ),
        "note": "单标的查询：跨度 ≤3 个月走 ts_major（月份裁剪）；更长仅在 "
        "_meta/symbol_layout.json 中年份有效、版本与覆盖完整时走 symbol_year 分桶，"
        "否则整体回退 ts_major。长历史不要走 HTTP。",
    }
    (meta_root / "schema.json").write_text(
        json.dumps(schema, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    month_stats: list[dict[str, object]] = []
    total_rows = 0
    for path in sorted((market_root / "1m" / "ts_major").glob("year=*/month=*/data.parquet")):
        year = path.parent.parent.name.split("=", 1)[1]
        month = path.parent.name.split("=", 1)[1]
        # 必须按 row group 聚合：parquet_metadata 每行是一个（row group, 列）
        num_rows, first_ts, last_ts = conn.execute(
            "SELECT sum(row_group_num_rows), min(stats_min), max(stats_max)"
            " FROM parquet_metadata($1) WHERE path_in_schema = 'ts'",
            [path.as_posix()],
        ).fetchone()
        item = {
            "month": f"{year}-{month}",
            "rows": int(num_rows),
            "first_ts": str(first_ts),
            "last_ts": str(last_ts),
            "bytes": path.stat().st_size,
        }
        month_stats.append(item)
        total_rows += int(num_rows)
        (meta_root / f"month={item['month']}.json").write_text(
            json.dumps(item, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    symbols = 0
    if with_symbols:
        glob = (market_root / "1m" / "ts_major").as_posix() + "/year=*/month=*/data.parquet"
        rows = conn.execute(
            "SELECT mic, symbol, count(*) AS rows, min(ts) AS first_ts, max(ts) AS last_ts"
            f" FROM read_parquet('{glob}') GROUP BY 1, 2 ORDER BY 1, 2"
        ).fetchall()
        payload = [
            {
                "instrument_key": f"{mic}.{symbol}",
                "mic": mic,
                "symbol": symbol,
                "rows": int(count),
                "first_ts": str(first_ts),
                "last_ts": str(last_ts),
            }
            for mic, symbol, count, first_ts, last_ts in rows
        ]
        (meta_root / "symbols.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        symbols = len(payload)

    daily_rows = 0
    daily_path = market_root / "d" / "ts_major" / "data.parquet"
    if daily_path.is_file():
        daily_rows = int(
            conn.execute(
                f"SELECT num_rows FROM parquet_file_metadata('{daily_path.as_posix()}')"
            ).fetchone()[0]
        )

    conn.close()
    return {
        "months": len(month_stats),
        "rows": total_rows,
        "symbols": symbols,
        "daily_rows": daily_rows,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python scripts/build_meta.py",
        description="重建行情库的 _meta（schema + 逐月统计 + 可选标的索引）",
    )
    parser.add_argument(
        "--market-root",
        default=str(get_settings().market_root),
        help="行情库根目录（默认 Settings.market_root，即 D:/data/market）",
    )
    parser.add_argument(
        "--with-symbols",
        action="store_true",
        help="同时生成 _meta/symbols.json（按标的分组，需扫全库，几分钟）",
    )
    args = parser.parse_args(argv)

    root = Path(args.market_root)
    if not (root / "1m" / "ts_major").is_dir():
        print(f"找不到行情库：{root / '1m' / 'ts_major'}", file=sys.stderr)
        return 1

    started = time.time()
    info = write_meta(market_root=root, with_symbols=args.with_symbols)
    extra = f"、标的 {info['symbols']:,} 个" if info["symbols"] else ""
    print(
        f"_meta：{info['months']} 个月、{info['rows']:,} 行、"
        f"日线 {info['daily_rows']:,} 行{extra}，用时 {time.time() - started:,.1f}s"
    )
    return 0


if __name__ == "__main__":  # pragma: no cover - 入口
    raise SystemExit(main())
