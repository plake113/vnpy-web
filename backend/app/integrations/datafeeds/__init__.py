"""具体数据源适配器。

三个实现覆盖三类场景：

- :class:`~app.integrations.datafeeds.csv.CsvDataFeed`：零依赖、离线导入，兼作测试基准；
- :class:`~app.integrations.datafeeds.tushare.TushareDataFeed`：A 股 / 期货 K 线；
- :class:`~app.integrations.datafeeds.xt.XtDataFeed`：迅投研 K 线 + Tick。

它们都实现 :class:`app.integrations.datafeed.DataFeed` 端口，由组合根或 CLI 按名创建；
SDK 一律懒加载，未安装对应依赖时只在实例化后的 ``init`` 阶段报
``DataFeedUnavailableError``，不影响应用启动与测试。

一次性批量导入（如券商导出的历史文件）**不放在这里**：那类任务只跑一次、
不提供运行时查询，写成独立脚本即可（数据集重建见 ``backend/scripts/rebuild_store.py``）。
行情落盘统一走 ``app/services/market_store.py`` 的 Parquet 行情库。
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
