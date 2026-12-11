"""研究侧 DuckDB 目录：把 Parquet 数据集挂成 ``minute`` / ``daily`` 视图。

只读、无服务：DuckDB 是进程内库，连接即用，不需要部署任何东西。
"""

from __future__ import annotations

import os
from pathlib import Path

import duckdb

__all__ = ["DAILY_DIR", "DEFAULT_ROOT", "MINUTE_DIR", "connect", "install_views"]

#: 数据集根目录；换机器时用环境变量覆盖，不写死在代码里。
DEFAULT_ROOT = Path(os.environ.get("VNPY_PARQUET_ROOT", r"D:/data/1min"))

#: 1 分钟线目录（``year=YYYY/month=MM/data.parquet``）。
MINUTE_DIR = "parquet_v2"

#: 日线目录（``daily.parquet`` 单文件）。
DAILY_DIR = "daily"

#: 两个数据集为空时的列定义：视图照建，查询返回空列表，研究脚本不必先判存在。
_MINUTE_SCHEMA: tuple[tuple[str, str], ...] = (
    ("symbol", "VARCHAR"),
    ("exchange", "VARCHAR"),
    ("ts", "TIMESTAMP"),
    ("open", "FLOAT"),
    ("high", "FLOAT"),
    ("low", "FLOAT"),
    ("close", "FLOAT"),
    ("volume", "BIGINT"),
    ("amount", "FLOAT"),
)

_DAILY_SCHEMA: tuple[tuple[str, str], ...] = (
    ("symbol", "VARCHAR"),
    ("exchange", "VARCHAR"),
    ("trade_date", "DATE"),
    ("open", "FLOAT"),
    ("high", "FLOAT"),
    ("low", "FLOAT"),
    ("close", "FLOAT"),
    ("volume", "BIGINT"),
    ("amount", "DOUBLE"),
    ("bars", "INTEGER"),
)


def _minute_glob(base: Path) -> str:
    return f"{base.as_posix()}/{MINUTE_DIR}/**/*.parquet"


def _daily_glob(base: Path) -> str:
    # 日线是单文件，不能用 ``**``：DuckDB 的 globstar 不匹配零层目录。
    return f"{base.as_posix()}/{DAILY_DIR}/*.parquet"


def _empty_select(schema: tuple[tuple[str, str], ...]) -> str:
    columns = ", ".join(f"CAST(NULL AS {kind}) AS {name}" for name, kind in schema)
    return f"SELECT {columns} WHERE false"


def _install_one(
    conn: duckdb.DuckDBPyConnection,
    view: str,
    glob: str,
    schema: tuple[tuple[str, str], ...],
    has_files: bool,
) -> None:
    source = f"SELECT * FROM read_parquet('{glob}')" if has_files else _empty_select(schema)
    conn.execute(f"CREATE OR REPLACE VIEW {view} AS {source}")


def connect(
    root: Path | str | None = None,
    *,
    memory_limit: str = "8GB",
    threads: int | None = None,
    temp_dir: Path | str | None = None,
) -> duckdb.DuckDBPyConnection:
    """打开一个只读研究连接，并把两个数据集挂成视图。"""
    base = Path(root) if root is not None else DEFAULT_ROOT
    conn = duckdb.connect()
    # 时间统一按 UTC 解释：1 分钟线的 ts 是 UTC，日线的 trade_date 也按 UTC 日期切。
    conn.execute("SET TimeZone='UTC'")
    conn.execute(f"SET memory_limit='{memory_limit}'")
    if threads:
        conn.execute(f"SET threads={int(threads)}")
    directory = Path(temp_dir) if temp_dir is not None else base / "_duckdb_tmp"
    directory.mkdir(parents=True, exist_ok=True)
    conn.execute(f"SET temp_directory='{directory.as_posix()}'")
    install_views(conn, base)
    return conn


def install_views(conn: duckdb.DuckDBPyConnection, root: Path | str | None = None) -> None:
    """重建 ``minute`` / ``daily`` 视图（数据集换目录时调用）。

    数据集还没导出时也照建视图（空表）：研究脚本先跑查询拿到空结果，比先判断
    目录是否存在更顺手。
    """
    base = Path(root) if root is not None else DEFAULT_ROOT
    has_minute = any((base / MINUTE_DIR).glob("**/*.parquet"))
    has_daily = any((base / DAILY_DIR).glob("*.parquet"))
    _install_one(conn, "minute", _minute_glob(base), _MINUTE_SCHEMA, has_minute)
    _install_one(conn, "daily", _daily_glob(base), _DAILY_SCHEMA, has_daily)
