"""选股常用的三类查询：横向切片、单标的历史、单分钟横截面。

参数一律走 DuckDB 的 ``?`` 绑定，不拼字符串——日期与代码都来自调用方。
返回 ``list[dict]``：不依赖 Arrow / pandas，字段名就是列名，直接交给 numpy 或
Python 循环都可以。
"""

from __future__ import annotations

from datetime import date
from typing import Any

import duckdb

__all__ = [
    "cross_section",
    "minute_cross_section",
    "symbol_history",
    "trading_days",
]

#: 默认返回的日线列（``bars`` 是当日根数，用于识别停牌 / 半天交易）。
DAILY_COLUMNS: tuple[str, ...] = (
    "symbol",
    "exchange",
    "trade_date",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "amount",
    "bars",
)

#: 默认返回的 1 分钟线列。
MINUTE_COLUMNS: tuple[str, ...] = (
    "symbol",
    "exchange",
    "ts",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "amount",
)


def _columns(columns: list[str] | tuple[str, ...] | None, default: tuple[str, ...]) -> str:
    selected = columns if columns else default
    if not selected:
        raise ValueError("columns 不能为空")
    # 只允许简单标识符：列名来自调用方，不能拼进 SQL 里当代码执行。
    for column in selected:
        if not column.replace("_", "").isalnum():
            raise ValueError(f"列名非法：{column!r}")
    return ", ".join(selected)


def _fetch(
    conn: duckdb.DuckDBPyConnection, sql: str, params: list[Any]
) -> list[dict[str, Any]]:
    """执行查询并返回 ``[{列名: 值}]``（不依赖 Arrow）。"""
    cursor = conn.execute(sql, params)
    names = [item[0] for item in cursor.description or ()]
    rows = cursor.fetchall()
    return [dict(zip(names, row, strict=True)) for row in rows]


def cross_section(
    conn: duckdb.DuckDBPyConnection,
    trade_date: date | str,
    columns: list[str] | tuple[str, ...] | None = None,
) -> list[dict[str, Any]]:
    """某一天的全市场日线切片（日频选股的主查询）。"""
    return _fetch(
        conn,
        f"SELECT {_columns(columns, DAILY_COLUMNS)} FROM daily "
        "WHERE trade_date = CAST(? AS DATE) ORDER BY symbol",
        [str(trade_date)],
    )


def symbol_history(
    conn: duckdb.DuckDBPyConnection,
    symbol: str,
    start: date | str | None = None,
    end: date | str | None = None,
    *,
    exchange: str | None = None,
    table: str = "daily",
    columns: list[str] | tuple[str, ...] | None = None,
) -> list[dict[str, Any]]:
    """单标的历史；``table="minute"`` 时返回分钟线（按 ``ts`` 排序）。

    同一代码可能在两个交易所同时存在（``000001`` 上证是上证指数、深证是平安银行），
    需要精确定位时传 ``exchange``（``SSE`` / ``SZSE`` / ``BSE``）。
    """
    if table not in {"daily", "minute"}:
        raise ValueError(f"未知视图：{table!r}")

    if table == "daily":
        selected = _columns(columns, DAILY_COLUMNS)
        order = "trade_date"
        cast = "DATE"
    else:
        # 1m 视图里的 ``ts`` 是 TIMESTAMP（UTC 墙钟）。这里必须用 TIMESTAMP 比较：
        # 换成 TIMESTAMPTZ 会迫使 DuckDB 逐行 cast，row-group 统计裁剪直接失效
        # （实测一分钟横截面从 55 秒降到 0.05 秒）。
        selected = _columns(columns, MINUTE_COLUMNS)
        order = "ts"
        cast = "TIMESTAMP"

    where = ["symbol = ?"]
    params: list[Any] = [symbol]
    if exchange is not None:
        where.append("exchange = ?")
        params.append(exchange)
    if start is not None:
        where.append(f"{order} >= CAST(? AS {cast})")
        params.append(str(start))
    if end is not None:
        where.append(f"{order} <= CAST(? AS {cast})")
        params.append(str(end))

    return _fetch(
        conn,
        f"SELECT {selected} FROM {table} WHERE {' AND '.join(where)} ORDER BY {order}",
        params,
    )


def minute_cross_section(
    conn: duckdb.DuckDBPyConnection,
    ts: str,
    columns: list[str] | tuple[str, ...] | None = None,
) -> list[dict[str, Any]]:
    """某一分钟的 1 分钟线横截面（全市场同一时刻）。

    ``ts`` 传 UTC 墙钟（``YYYY-MM-DD HH:MM:SS``），按 ``TIMESTAMP`` 比较——
    用 ``TIMESTAMPTZ`` 会让 DuckDB 逐行 cast，失去 row-group 裁剪。
    """
    return _fetch(
        conn,
        f"SELECT {_columns(columns, MINUTE_COLUMNS)} FROM minute "
        "WHERE ts = CAST(? AS TIMESTAMP) ORDER BY symbol",
        [ts],
    )


def trading_days(
    conn: duckdb.DuckDBPyConnection,
    start: date | str | None = None,
    end: date | str | None = None,
) -> list[date]:
    """日线里出现过的交易日（不需要外部交易日历：有数据就是交易日）。"""
    where: list[str] = []
    params: list[Any] = []
    if start is not None:
        where.append("trade_date >= CAST(? AS DATE)")
        params.append(str(start))
    if end is not None:
        where.append("trade_date <= CAST(? AS DATE)")
        params.append(str(end))
    clause = f"WHERE {' AND '.join(where)}" if where else ""
    rows = conn.execute(
        f"SELECT DISTINCT trade_date FROM daily {clause} ORDER BY trade_date", params
    ).fetchall()
    return [row[0] for row in rows]
