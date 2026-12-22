"""仓库内的脚本工具包（一次性 ETL / 数据重建，不参与应用启动）。

行情数据的日常读写**在应用里**：``app/services/market_store.py``（Parquet + DuckDB）
负责区间查询、delta 写入与按月合并，Web API 与 CLI 都走它。这里只放不常跑的重活：

- ``build_meta.py``：重算行情库的 ``_meta``（结构说明 + 逐月统计 + 可选标的索引）；
- ``build_symbol_layout.py``：校验并重建 ``1m/symbol_year`` 分桶查询副本，
  维护 ``_meta/symbol_layout.json`` 版本状态；
- ``migrate_market_time.py``：一次性 v1 → v2 时间口径迁移（备份对账、逐文件重写、全量验证）；
- ``audit_market_adjustment.py``：只读复权存量盘点、delta 去重与旧结果包影响核查；
- ``sync_instruments.py`` / ``sync_names_tencent.py``：证券主数据（``instruments``）补录。

注意：建库入口不在这里——``app/cli/db.py`` 是部署启动链路的一部分；
判断标准是「谁触发」：部署 / 产品运行链路放 ``app/cli/``，一次性数据任务留在这里。
"""

from __future__ import annotations
