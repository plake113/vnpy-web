"""建库 CLI（``app.cli.db``）的测试：参数、dry-run、SQLite 建表与 PG 分支接线。

PG 分支用假的 ``asyncpg`` 模块覆盖，只验证「拿了哪些参数、执行了什么 SQL」这一层接线，
不依赖本地数据库服务。行情表（K 线 / Tick）已经不在 PostgreSQL 里，因此这里没有分区、
也没有「重建行情表」的开关。
"""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest
from sqlalchemy import inspect
from sqlalchemy.ext.asyncio import create_async_engine

from app.cli import db as db_cli
from app.models import Base


def test_parser_defaults_and_dry_run_flag() -> None:
    parser = db_cli.build_parser()
    assert parser.parse_args([]).dry_run is False
    assert parser.parse_args(["--dry-run"]).dry_run is True


def test_schema_path_falls_back_to_cwd_for_installed_package(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """镜像里 pip install 后 BASE_DIR 指向 site-packages，只能靠 WORKDIR=/app 兜底。"""
    schema_file = tmp_path / "schema.sql"
    schema_file.write_text("-- demo\n", encoding="utf-8")
    monkeypatch.setattr(db_cli, "BASE_DIR", tmp_path / "site-packages")
    monkeypatch.chdir(tmp_path)

    assert db_cli.schema_path() == schema_file


async def test_dry_run_prints_target_without_connecting(
    capsys: pytest.CaptureFixture[str],
) -> None:
    exit_code = await db_cli.run(dry_run=True, url="postgresql+asyncpg://u:p@db.example:5432/vnpy")

    assert exit_code == 0
    output = capsys.readouterr().out
    assert "postgresql+asyncpg://u:p@db.example:5432/vnpy" in output
    assert "schema.sql" in output


async def test_sqlite_creates_all_tables(
    tmp_path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # 故意用两层的未创建目录：顺带验证 ensure_sqlite_directory 的兜底
    db_file = tmp_path / "nested" / "app.db"
    url = f"sqlite+aiosqlite:///{db_file.as_posix()}"

    assert await db_cli.run(url=url) == 0

    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            created = await connection.run_sync(
                lambda sync_connection: set(inspect(sync_connection).get_table_names())
            )
    finally:
        await engine.dispose()

    expected = {table.name for table in Base.metadata.sorted_tables}
    assert created == expected
    assert "SQLite 建表完成" in capsys.readouterr().out


async def test_postgres_branch_executes_schema_with_expected_dsn(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    schema_file = tmp_path / "schema.sql"
    schema_file.write_text("CREATE TABLE IF NOT EXISTS demo (id integer);", encoding="utf-8")
    monkeypatch.setattr(db_cli, "schema_path", lambda: schema_file)

    recorded: dict[str, object] = {}
    executed: list[str] = []

    class _FakeConnection:
        async def execute(self, sql: str) -> None:
            executed.append(sql)

        async def fetch(self, sql: str) -> list[tuple[int]]:
            return [(7,)]

        async def close(self) -> None:
            recorded["closed"] = True

    async def _fake_connect(**kwargs: object) -> _FakeConnection:
        recorded["dsn"] = kwargs
        return _FakeConnection()

    monkeypatch.setitem(sys.modules, "asyncpg", SimpleNamespace(connect=_fake_connect))

    exit_code = await db_cli.run(url="postgresql+asyncpg://vnpy:p%40ss@db.example:5433/vnpy-web")

    assert exit_code == 0
    # 只执行 schema.sql 一条（没有分区 / 行情表补建）
    assert executed == ["CREATE TABLE IF NOT EXISTS demo (id integer);"]
    assert recorded["closed"] is True
    # 密码里的 %40 必须还原成 @，端口取 URL 里的值
    assert recorded["dsn"] == {
        "host": "db.example",
        "port": 5433,
        "user": "vnpy",
        "password": "p@ss",
        "database": "vnpy-web",
    }
    assert "共 7 张表" in capsys.readouterr().out


async def test_postgres_missing_schema_returns_one(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(db_cli, "schema_path", lambda: tmp_path / "missing.sql")

    exit_code = await db_cli.run(url="postgresql+asyncpg://vnpy@db.example:5432/vnpy-web")

    assert exit_code == 1
    assert "找不到" in capsys.readouterr().err
