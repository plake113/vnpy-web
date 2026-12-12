"""建库：把 ``schema.sql`` 灌进一个空库（或补齐缺的表）。

**``schema.sql`` 是唯一事实**：表、列、约束、索引、注释都以它为准。这个脚本只负责
执行它，不含任何结构定义——所以「当前库长什么样」永远只有一个地方可看。

- PostgreSQL：直接执行 ``backend/schema.sql``（全部语句都是 ``IF NOT EXISTS``，可重复跑）；
- SQLite（本地轻量模式）：SQLite 不支持 schema.sql 的 PG 语法，改用 ORM 元数据
  ``create_all`` 建表。仅本地 / 测试使用。

用法::

    cd backend
    python scripts/init_db.py          # 建库（幂等）
    python scripts/init_db.py --dry-run  # 只看会连哪个库
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import get_settings  # noqa: E402

__all__ = ["main", "schema_path"]

#: 唯一事实：数据库结构的定义文件。
SCHEMA_FILE = BACKEND_DIR / "schema.sql"


def schema_path() -> Path:
    return SCHEMA_FILE


def _dsn(url: str) -> dict[str, object]:
    """把 ``DATABASE_URL`` 拆成 asyncpg 的连接参数。"""
    parts = urlsplit(url.replace("postgresql+asyncpg", "postgresql"))
    return {
        "host": parts.hostname or "localhost",
        "port": parts.port or 5432,
        "user": unquote(parts.username or ""),
        "password": unquote(parts.password or ""),
        "database": (parts.path or "/").lstrip("/"),
    }


async def _init_postgres(url: str, sql: str) -> int:
    import asyncpg

    conn = await asyncpg.connect(**_dsn(url))  # type: ignore[arg-type]
    try:
        await conn.execute(sql)
        rows = await conn.fetch(
            """
            SELECT count(*) FROM pg_tables
            WHERE schemaname = 'public' AND tablename NOT LIKE 'pg_%'
            """
        )
        return int(rows[0][0]) if rows else 0
    finally:
        await conn.close()


async def _init_sqlite(url: str) -> int:
    from sqlalchemy.ext.asyncio import create_async_engine

    from app.models import Base

    engine = create_async_engine(url)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        return len(Base.metadata.sorted_tables)
    finally:
        await engine.dispose()


async def run(dry_run: bool = False) -> int:
    settings = get_settings()
    url = settings.database_url
    if dry_run:
        print(f"数据库：{url}")
        print(f"schema：{SCHEMA_FILE}（{SCHEMA_FILE.stat().st_size} 字节）")
        return 0

    if settings.is_sqlite:
        tables = await _init_sqlite(url)
        print(f"SQLite 建表完成：{tables} 张（用 ORM 元数据；本地 / 测试模式）")
        return 0

    sql = SCHEMA_FILE.read_text(encoding="utf-8")
    tables = await _init_postgres(url, sql)
    print(f"PostgreSQL 建表完成：public 下共 {tables} 张表（执行 schema.sql，幂等）")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="按 schema.sql 建库（幂等）")
    parser.add_argument("--dry-run", action="store_true", help="只打印目标库与 schema 文件")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return asyncio.run(run(dry_run=args.dry_run))


if __name__ == "__main__":
    raise SystemExit(main())
