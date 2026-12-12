"""具体数据源适配器。

三个实现覆盖三类场景：

- :class:`~app.integrations.datafeeds.csv.CsvDataFeed`：零依赖、离线导入，兼作测试基准；
- :class:`~app.integrations.datafeeds.tushare.TushareDataFeed`：A 股 / 期货 K 线；
- :class:`~app.integrations.datafeeds.xt.XtDataFeed`：迅投研 K 线 + Tick。

它们都实现 :class:`app.integrations.datafeed.DataFeed` 端口，由组合根或 CLI 按名创建；
SDK 一律懒加载，未安装对应依赖时只在实例化后的 ``init`` 阶段报
``DataFeedUnavailableError``，不影响应用启动与测试。

一次性批量导入（如通达信 ``.lc1`` 历史数据）**不放在这里**：那类任务只跑一次、
不提供运行时查询，写成独立脚本即可，见 ``backend/scripts/export_parquet.py``
（导出为 Parquet 供 DuckDB 查询；PostgreSQL 只保留在线 / 增量行情）。
"""

from __future__ import annotations

from app.integrations.datafeeds.csv import CsvDataFeed
from app.integrations.datafeeds.errors import (
    DataFeedConfigError,
    DataFeedError,
    DataFeedQueryError,
    DataFeedUnavailableError,
)
from app.integrations.datafeeds.tushare import TushareDataFeed
from app.integrations.datafeeds.xt import XtDataFeed

__all__ = [
    "CsvDataFeed",
    "DataFeedConfigError",
    "DataFeedError",
    "DataFeedQueryError",
    "DataFeedUnavailableError",
    "TushareDataFeed",
    "XtDataFeed",
]
