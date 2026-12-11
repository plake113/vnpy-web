# ADR 0001：证券主数据（reference data）采用 MIC + 两级分类 + 部分唯一索引

- 状态：已采纳
- 日期：2026-12-10
- 相关：`docs/design/2026-12-10-分钟线存储设计.md` §4.1、`backend/alembic/versions/0006_reference_data.py`

## 背景

1 分钟线事实表 `bars_1m` 只存 `instrument_id`，品种、交易单位、生命周期全部查 `instruments`。
这张表最初按 vnpy / 通达信的惯例设计成 `(exchange, symbol, list_date)` 三元组唯一键，
`exchange` 存 `SSE` / `SZSE` / `BSE`。它有三个问题：

- `exchange` 是框架自定义的字符串，不是行业标准的场所代码，接第二个数据源就要写映射；
- `list_date` 为 NULL 时唯一键失效（NULL 互不相等），所以代码里被迫用 `1900-01-01` 当哨兵，
  把「未知」伪装成「已知」；
- 品种只有 `asset_type` 一个扁平字段（`stock`/`etf`/`index`），无法区分 LOF 与 ETF、
  也无法表达「这只 ETF 跟踪哪个指数」。

## 决策

1. **场所用 MIC（ISO 10383）**：`XSHG` / `XSHE` / `XBSE`，不用 `SSE` / `SZSE`。
2. **两级分类**：`asset_class`（EQUITY / FUND / INDEX / BOND）+ `instrument_type`
   （COMMON_STOCK / ETF / LOF / EQUITY_INDEX / CONVERTIBLE_BOND …）。
3. **唯一性用「在市」部分索引**：`UNIQUE (mic, symbol) WHERE delist_date IS NULL`。
   同一代码同一时间只能有一个在市标的；历史同码可以分行。
4. **属性允许为空**：`tick_size` / `lot_size` / `price_precision` / `list_date` / `delist_date`
   都允许 NULL。不知道就留空，不用默认值掩盖未知。
5. **`source` 记录来源**：`vendor:<schema>.<table>` / `manual` / `bootstrap`，用来区分
   「厂商同步的」和「导入时兜底的」。
6. **分类只能来自显式输入**：导入脚本的 `--asset-type` 必填；**不从源目录名推断、
   不从代码号段猜**。目录名是通达信那套打包约定，号段会随新板块漂移。

## 后果

**好处**

- 接 TuShare / Wind / 交易所文件时，靠 `mic + symbol` 就能对齐，不需要维护厂商字符串映射；
- 「同码不同期」不需要哨兵日期，`list_date` 真正表达「未知」；
- 补元数据（`list_date`、`name`、`lot_size`）是纯增量操作，不动事实表；
- `source` 让「哪些标的是猜的」可查询、可审计。

**代价**

- `--asset-type` 变成必填参数，导入三个数据集要跑三次（可接受：本来就该显式）；
- 部分唯一索引让 upsert 语句变复杂（`ON CONFLICT (mic, symbol) WHERE delist_date IS NULL`），
  且 SQLite 需要显式 `sqlite_where` 才能建同构索引；
- 现阶段 `list_date` / `name` / `lot_size` 全为空，需要后续接一次厂商主数据才有意义；
- `XBSE` 这个 MIC 建议对着 ISO 10383 注册表复核一次（XSHG / XSHE 无争议）。

## 备选方案

| 方案 | 为什么不选 |
| --- | --- |
| 沿用 `(exchange, symbol, list_date)` 三元组 | NULL 使唯一键失效，被迫用哨兵日期；`exchange` 不是标准码 |
| 不建主表，从 `bars_1m` 的代码里推品种 | 事实表不携带品种；号段推断会静默出错 |
| 独立 `instrument_identifiers` 交叉引用表（ISIN / FIGI / ticker 历史） | 更标准，但当前只有单一数据源、还没有 ISIN/FIGI，先不引入空转的结构 |
| 用代码号段 + 白名单做分类 | 号段随新板块漂移（688 / 8xx / 4xx / 51x-58x），维护成本高且错了不报错 |

## 后续

- 接一次厂商主数据（TuShare `stock_basic` / `fund_basic` / `index_basic`），把
  `name` / `list_date` / `delist_date` / `lot_size` 补上，`source` 改成 `vendor:*`；
- 等真的有 ISIN / FIGI 需求时，再加 `instrument_identifiers` 交叉引用表；
- 属性变更历史（SCD2）暂不实现：现在只有一个快照，回测的点时正确性还没到必须解决的时候。
