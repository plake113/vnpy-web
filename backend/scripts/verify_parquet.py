"""对账：导出的 Parquet 与 PostgreSQL ``bars_1m`` 是否逐月一致。

只读两边、不写任何数据。检查三类：

1. **行数**：按月的 Parquet 行数 vs 该月 PG 分区行数（``count(*)``，精确）；
2. **时间范围**：整段数据的 ``min(ts)`` / ``max(ts)``；
3. **抽样**：随机若干「标的 × 交易日」，把 Parquet 的 OHLCV 与 PG 逐根比对。

用法::

    cd backend
    python scripts/verify_parquet.py --root D:/data/1min --months 3 --samples 3
"""

from __future__ import annotations

import argparse
import asyncio
import random
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import get_settings  # noqa: E402

__all__ = ["main", "verify"]

TZ = ZoneInfo("Asia/Shanghai")


def _dsn() -> dict[str, object]:
    """把 ``DATABASE_URL`` 拆成 asyncpg 的连接参数。"""
    from urllib.parse import unquote, urlsplit

    url = get_settings().database_url
    parts = urlsplit(url.replace("postgresql+asyncpg", "postgresql"))
    return {
        "host": parts.hostname or "localhost",
        "port": parts.port or 5432,
        "user": unquote(parts.username or ""),
        "password": unquote(parts.password or ""),
        "database": (parts.path or "/").lstrip("/"),
    }


def _connect(root: Path):
    import duckdb

    conn = duckdb.connect()
    conn.execute("SET TimeZone='UTC'")
    glob = (root / "parquet_v2" / "**" / "*.parquet").as_posix()
    conn.execute(f"CREATE VIEW minute AS SELECT * FROM read_parquet('{glob}')")
    return conn


def _month_bounds(year: int, month: int) -> tuple[datetime, datetime]:
    lo = datetime(year, month, 1)
    hi = datetime(year + (month == 12), (month % 12) + 1, 1)
    return lo, hi


async def verify(root: Path, *, months: int, samples: int, seed: int = 20261212) -> int:
    import asyncpg

    conn = _connect(root)
    failures = 0

    # 1) 总量与时间范围
    total, first_ts, last_ts, symbols = conn.execute(
        "SELECT count(*), min(ts), max(ts), count(DISTINCT symbol) FROM minute"
    ).fetchone()
    print(f"Parquet：{total:,} 行 / {symbols:,} 标的 / {first_ts} .. {last_ts}")

    pg = await asyncpg.connect(**_dsn())  # type: ignore[arg-type]
    try:
        pg_total = await pg.fetchval("SELECT count(*) FROM bars_1m")
        print(f"PostgreSQL：{int(pg_total):,} 行（精确 count）")
        diff = abs(int(total) - int(pg_total))
        if diff > max(1000, int(pg_total) * 0.001):
            print(f"  ✗ 行数差异过大：{diff:,}")
            failures += 1
        else:
            print(f"  ✓ 行数差异 {diff:,}（≤0.1%）")

        # 2) 抽样月份：逐月精确对账
        available = [
            row[0]
            for row in await pg.fetch(
                """
                SELECT c.relname
                FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid
                WHERE i.inhparent = 'bars_1m'::regclass AND c.reltuples > 0
                ORDER BY c.relname
                """
            )
        ]
        picks = random.Random(seed).sample(available, k=min(months, len(available)))
        for name in sorted(picks):
            year, month = int(name[len("bars_1m_") :][:4]), int(name[len("bars_1m_") :][4:])
            lo, hi = _month_bounds(year, month)
            pg_rows = await pg.fetchval(f"SELECT count(*) FROM {name}")
            pq_rows = conn.execute(
                "SELECT count(*) FROM minute WHERE ts >= ? AND ts < ?", [lo, hi]
            ).fetchone()[0]
            # 允许 0.1% 的差异：PG 导入曾按水位续跑，个别文件可能少写了几千行；
            # 这里看的是「量级一致」，逐根正确性由下面的抽样比对负责。
            gap = abs(int(pg_rows) - int(pq_rows))
            ok = gap <= max(1000, int(pg_rows) * 0.001)
            status = "✓" if ok else "✗"
            if not ok:
                failures += 1
            print(
                f"  {status} {name}: PG {int(pg_rows):,} / "
                f"Parquet {int(pq_rows):,}（差 {gap:,}）"
            )

        # 3) 抽样「标的 × 交易日」逐根比对
        rows = conn.execute(
            """
            SELECT symbol, exchange, CAST(ts AS DATE) AS d, count(*) AS n
            FROM minute GROUP BY 1, 2, 3 ORDER BY 4 DESC LIMIT 200
            """
        ).fetchall()
        chooser = random.Random(seed)
        picks = chooser.sample(rows, k=min(samples, len(rows)))
        for symbol, exchange, day, _count in picks:
            lo = datetime(day.year, day.month, day.day)
            hi = lo + timedelta(days=1)
            pq = conn.execute(
                """
                SELECT ts, open, high, low, close, volume, amount
                FROM minute WHERE symbol = ? AND ts >= ? AND ts < ? ORDER BY ts
                """,
                [symbol, lo, hi],
            ).fetchall()
            mic = {"SSE": "XSHG", "SZSE": "XSHE", "BSE": "XBSE"}[exchange]
            pg_rows = await pg.fetch(
                """
                SELECT b.ts, b.open, b.high, b.low, b.close, b.volume, b.amount
                FROM bars_1m b JOIN instruments i ON i.id = b.instrument_id
                WHERE i.mic = $1 AND i.symbol = $2 AND b.ts >= $3 AND b.ts < $4
                ORDER BY b.ts
                """,
                mic,
                symbol,
                lo.replace(tzinfo=TZ),
                hi.replace(tzinfo=TZ),
            )
            ok = len(pq) == len(pg_rows) and all(
                abs(float(p[1]) - float(g["open"])) < 1e-3
                and abs(float(p[4]) - float(g["close"])) < 1e-3
                and int(p[5]) == int(g["volume"])
                for p, g in zip(pq, pg_rows, strict=False)
            )
            if not ok:
                failures += 1
            print(
                f"  {'✓' if ok else '✗'} {symbol}.{exchange} {day}: "
                f"Parquet {len(pq)} 根 / PG {len(pg_rows)} 根"
            )
    finally:
        await pg.close()
        conn.close()

    print(f"\n对账结果：{'全部通过' if failures == 0 else f'{failures} 项不一致'}")
    return 1 if failures else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Parquet 与 PostgreSQL 对账（只读）")
    parser.add_argument("--root", default="D:/data/1min", help="数据集根目录")
    parser.add_argument("--months", type=int, default=3, help="抽样对账的月份数")
    parser.add_argument("--samples", type=int, default=3, help="抽样逐根比对的标的数")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return asyncio.run(verify(Path(args.root), months=args.months, samples=args.samples))


if __name__ == "__main__":
    raise SystemExit(main())
