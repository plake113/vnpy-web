"""用腾讯批量行情接口补 ``instruments.name``。

为什么单独一个脚本：交易所官网只覆盖沪深股票、中证只覆盖上证/中证指数，
而腾讯的批量行情接口**一次能查 50 个代码、覆盖股票/指数/基金**，是补名称最省事的兜底。
实测补了 730 个，把覆盖率从 89% 拉到 99.95%。

局限：**拿不到上市日**。腾讯行情接口 88 个字段里没有日期字段；K 线接口
（可以用第一根日线反推上市日）现在返回 501 + JS 反爬挑战。上市日只能靠 TuShare
或交易所接口。

用法::

    cd backend
    python scripts/sync_names_tencent.py --dry-run
    python scripts/sync_names_tencent.py
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections import Counter
from pathlib import Path

import asyncpg
import httpx

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import get_settings  # noqa: E402

__all__ = ["main"]

QUOTE_URL = "https://qt.gtimg.cn/q="
HEADERS = {"User-Agent": "Mozilla/5.0", "Referer": "https://gu.qq.com/"}
PREFIX = {"XSHG": "sh", "XSHE": "sz", "XBSE": "bj"}
#: 腾讯一次能查的数量；50 实测稳定。
CHUNK = 50


def _dsn(url: str) -> dict[str, object]:
    from sqlalchemy import make_url

    parsed = make_url(url)
    return {
        "host": parsed.host or "localhost",
        "port": parsed.port or 5432,
        "database": parsed.database,
        "user": parsed.username,
        "password": parsed.password,
    }


async def fetch_names(client: httpx.AsyncClient, codes: list[str]) -> dict[str, str]:
    """批量查行情，返回 ``{腾讯代码: 名称}``。"""
    response = await client.get(QUOTE_URL + ",".join(codes), headers=HEADERS)
    response.encoding = "gbk"
    names: dict[str, str] = {}
    for line in response.text.split(";"):
        if "=" not in line:
            continue
        key, _, value = line.strip().partition("=")
        fields = value.strip('"').split("~")
        if len(fields) > 1 and fields[1].strip():
            names[key.replace("v_", "")] = fields[1].strip()
    return names


async def main(dry_run: bool) -> None:
    conn = await asyncpg.connect(**_dsn(get_settings().database_url))  # type: ignore[arg-type]
    try:
        rows = await conn.fetch(
            """
            SELECT mic, symbol, asset_class FROM instruments
            WHERE name IS NULL AND delist_date IS NULL
            ORDER BY asset_class, mic, symbol
            """
        )
        if not rows:
            print("没有缺名称的标的")
            return
        print(f"缺名称：{len(rows)}  {dict(Counter(r['asset_class'] for r in rows))}")

        filled = 0
        misses: list[str] = []
        async with httpx.AsyncClient(timeout=20.0) as client:
            for start in range(0, len(rows), CHUNK):
                batch = rows[start : start + CHUNK]
                codes = [f"{PREFIX[r['mic']]}{r['symbol']}" for r in batch]
                found = await fetch_names(client, codes)
                for row in batch:
                    name = found.get(f"{PREFIX[row['mic']]}{row['symbol']}")
                    if not name:
                        misses.append(f"{row['mic']}:{row['symbol']}")
                        continue
                    if not dry_run:
                        await conn.execute(
                            "UPDATE instruments SET name = $1, updated_at = now() "
                            "WHERE mic = $2 AND symbol = $3 AND asset_class = $4",
                            name,
                            row["mic"],
                            row["symbol"],
                            row["asset_class"],
                        )
                    filled += 1
                await asyncio.sleep(0.3)

        print(f"{'可补' if dry_run else '已补'}：{filled}，腾讯也查不到：{len(misses)}")
        if misses:
            print("  样例：", misses[:15])
    finally:
        await conn.close()


if __name__ == "__main__":  # pragma: no cover - 入口
    parser = argparse.ArgumentParser(description="用腾讯接口补全标的简称")
    parser.add_argument("--dry-run", action="store_true", help="只统计，不写库")
    asyncio.run(main(parser.parse_args().dry_run))
