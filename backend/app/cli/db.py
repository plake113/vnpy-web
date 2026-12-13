"""建库命令行：把 ``schema.sql`` 灌进目标库（幂等，部署启动的第一步）。

**``schema.sql`` 是唯一事实**：表、列、约束、索引、注释都以 ``backend/schema.sql``
为准。这个入口只负责执行它，不含任何结构定义——所以「当前库长什么样」永远只有
一个地方可看。

- PostgreSQL：直接执行 ``schema.sql``（语句全部 ``IF NOT EXISTS``，可重复跑）；
- SQLite（本地轻量模式）：SQLite 不支持 schema.sql 的 PG 语法，改用 ORM 元数据
  ``create_all`` 建表。仅本地 / 测试使用。

**行情不在这里建表**：1m / 日线历史在 Parquet + DuckDB（``Settings.market_root``），
PostgreSQL 只保留交易表与证券主数据。因此这里没有分区表、也没有「重建行情表」开关。

为什么在 ``app/cli/`` 而不是 ``scripts/``：它是**部署必经**的一步（Dockerfile 的
CMD 第一步），失败即服务起不来；``scripts/`` 留给一次性数据任务。放在包里还能被
测试直接 import，不必像 ``python scripts/x.py`` 那样靠 ``sys.path.insert`` 自举。

用法::

    cd backend
    python -m app.cli.db             # 建库（幂等）
    python -m app.cli.db --dry-run   # 只看会连哪个库
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Sequence
from pathlib import Path
from urllib.parse import unquote, urlsplit

from sqlalchemy import make_url

from app.core.config import BASE_DIR, get_settings

__all__ = [
    "build_parser",
    "main",
    "run",
    "schema_path",
]


def schema_path() -> Path:
    """定位 ``schema.sql``：源码树 / 可编辑安装 → 当前目录（镜像里 ``WORKDIR=/app``）。

    镜像里 ``pip install .`` 会把 ``app`` 装进 site-packages，``BASE_DIR`` 就不再指向
    仓库的 ``backend/``，因此需要当前目录这一兜底：Dockerfile 把 ``schema.sql``
    放在 ``/app/schema.sql``。
    """
    for candidate in (BASE_DIR / "schema.sql", Path.cwd() / "schema.sql"):
        if candidate.is_file():
            return candidate
    return BASE_DIR / "schema.sql"


def _is_sqlite(database_url: str) -> bool:
    return make_url(database_url).get_backend_name() == "sqlite"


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
    """执行 schema.sql，返回 public 下的表数量。"""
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
    """用 ORM 元数据建表，返回表数量。"""
    from sqlalchemy.ext.asyncio import create_async_engine

    from app.core.database import ensure_sqlite_directory
    from app.models import Base

    ensure_sqlite_directory(url)
    engine = create_async_engine(url)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        return len(Base.metadata.sorted_tables)
    finally:
        await engine.dispose()


async def run(*, dry_run: bool = False, url: str | None = None) -> int:
    """执行建库并打印摘要；返回进程退出码。

    :param dry_run: 只打印目标库与 schema 文件，不连库
    :param url: 覆盖配置里的 ``database_url``（测试注入用；CLI 不暴露该参数）
    """
    database_url = url or get_settings().database_url
    target = schema_path()

    if dry_run:
        size = f"{target.stat().st_size} 字节" if target.is_file() else "缺失"
        print(f"数据库：{database_url}")
        print(f"schema：{target}（{size}）")
        return 0

    if _is_sqlite(database_url):
        tables = await _init_sqlite(database_url)
        print(f"SQLite 建表完成：{tables} 张（用 ORM 元数据；本地 / 测试模式）")
        return 0

    if not target.is_file():
        print(
            f"找不到 {target}：schema.sql 是唯一事实，缺它无法建库",
            file=sys.stderr,
        )
        return 1

    tables = await _init_postgres(database_url, target.read_text(encoding="utf-8"))
    print(f"PostgreSQL 建表完成：public 下共 {tables} 张表（执行 {target.name}，幂等）")
    return 0


def build_parser() -> argparse.ArgumentParser:
    """构造命令行解析器（独立函数便于测试参数）。"""
    parser = argparse.ArgumentParser(
        prog="python -m app.cli.db",
        description="按 schema.sql 建库（幂等）；SQLite 模式改用 ORM 元数据建表",
    )
    parser.add_argument("--dry-run", action="store_true", help="只打印目标库与 schema 文件")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI 入口；返回进程退出码。"""
    args = build_parser().parse_args(argv)
    try:
        return asyncio.run(run(dry_run=args.dry_run))
    except RuntimeError as exc:
        # 配置错误等可预期失败：给一句可执行的话，不打印 traceback
        print(f"失败：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover - 入口
    raise SystemExit(main())
