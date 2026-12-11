"""研究侧数据层：用 DuckDB 直接查 Parquet，不经过 Web 应用的 ORM。

**为什么不放进 ``app/``**：``app/`` 的依赖方向是
``api → services → crud → models``，全部围绕 PostgreSQL 与会话事务。研究侧是
只读、批量、面向分析的另一类负载，混进去会把两条访问路径缠在一起。这里保持
独立包：**不 import ``app.*``，也不被 ``app.*`` import**。

数据来源是两个 Parquet 数据集（见
``docs/design/2026-12-11-日频选股数据层执行清单.md``）：

- ``parquet_v2/``：1 分钟线，时间序月布局，约 52 GB；
- ``daily/``：日线，约 4,700 万行，1–2 GB。

环境变量 ``VNPY_PARQUET_ROOT`` 可覆盖数据集根目录。

用法::

    from research import catalog, queries

    conn = catalog.connect()
    table = queries.cross_section(conn, "2026-09-29")
"""

from __future__ import annotations

from research.catalog import DEFAULT_ROOT, connect, install_views
from research.queries import (
    cross_section,
    minute_cross_section,
    symbol_history,
    trading_days,
)

__all__ = [
    "DEFAULT_ROOT",
    "connect",
    "cross_section",
    "install_views",
    "minute_cross_section",
    "symbol_history",
    "trading_days",
]
