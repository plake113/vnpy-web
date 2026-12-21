# vnpy-web · 个人量化研究与回测平台

单人自用的策略研究与回测系统，浏览器访问：
**Python 后端（FastAPI + SQLAlchemy 异步）+ TypeScript 前端（React 19 + Vite）**。

项目起源于 vnpy 的 Web 迁移，迁移已收口：`vnpy/` 只作历史参考，已落地的部分作为现在的基架，
后续按研究平台的需要自己长。不接真实柜台，交易链路只到纸面与回放；
现阶段 AI 只用于研究辅助，守卫由人承担。

当前状态：基架已就绪（分层、统一契约、异步事件总线、领域对象、网关 / 数据源端口、
OMS 与交易运行时、Parquet 行情库、交易 / 行情 API、历史数据导入）；前端只有空白模板；
策略契约与 v1 纯内存回测核心及初始 / 跟踪止损 helper 已在领域层落地（尚未接入 API、
数据库、行情库或网关）；纸面 / 回放网关尚未开始。
协作约定见 [AGENTS.md](AGENTS.md)。

## 特性

- **后端分层**：`api → services → domain / crud → models`，依赖方向单向，职责清晰；
- **统一契约**：分页响应 `Page<T>`、错误响应 `{ error: { code, message, details }, request_id }`；
- **可观测性**：请求级 `request_id`、访问日志、`X-Request-ID` / `X-Process-Time` 响应头、JSON 日志开关；
- **数据库**：SQLAlchemy 2.0 异步会话 + `backend/schema.sql`（当前结构的唯一事实）；默认 PostgreSQL，SQLite 作为可选本地轻量模式（通过 `DATABASE_URL` 切换）；
- **策略契约与回测**：领域层只读 `Observation` / `Action` / `Policy` 契约、同步纯内存批次级
  回测核心（2% 单笔预算、6% 月度额度、多空现金账与保护性止损）以及初始 / 跟踪止损纯函数
  helper；不依赖 FastAPI、SQLAlchemy 或行情库；
- **前端**：Vite + React + TS 空白模板 + 最小数据层占位（axios 实例、健康检查、契约类型、
  UI 状态与错误工具）+ 设计令牌，UI 待重新设计；
- **工程化**：pytest（异步 HTTP 集成测试）、ruff、mypy、Docker Compose 一键启动；

## 目录结构

```text
vnpy/                            # 仓库根目录
├── .env / .env.example          # docker compose 变量（PostgreSQL 凭据等）
├── docker-compose.yml           # db + backend + frontend
├── README.md                    # 使用说明
├── AGENTS.md                    # 项目定位与协作约定
├── MIGRATION.md                 # 历史迁移台账（已归档，不再维护）
├── docs/
│   └── demo/terminal-full.html   # UI 基线原型
├── backend/
│   ├── schema.sql               # 当前数据库结构（唯一事实）
│   ├── scripts/                 # 开发 / 数据侧脚本（gen_schema、_meta、布局与时间迁移等）
│   ├── app/
│   │   ├── main.py              # 应用工厂 + 生命周期 + 中间件装配
│   │   ├── cli/                 # 命令行入口（python -m app.cli.<name>）：db.py 建库、market_history.py 行情导入
│   │   ├── api/
│   │   │   ├── deps.py          # SessionDep / SettingsDep / PaginationDep / ServiceDep / MarketStoreDep
│   │   │   ├── router.py        # 聚合 v1 路由
│   │   │   └── v1/
│   │   │       ├── router.py
│   │   │       └── endpoints/   # health.py、items.py、market.py、trading.py
│   │   ├── core/                # config / database / logging / exceptions / events（异步事件总线）
│   │   ├── domain/              # 纯领域层（enums/base/market/contracts/symbols/orders/trades/positions/accounts/quotes/offset_converter/pricing/bar_generator/indicators/strategy/backtest/stop_loss）
│   │   ├── integrations/        # 网关 / 数据源异步端口（gateway.py、datafeed.py）
│   │   ├── middleware/          # request_context.py
│   │   ├── models/              # base.py（Base + TimestampMixin）、item.py、market_data.py（instruments）、trading.py
│   │   ├── schemas/             # common.py、health.py、item.py、market_data.py、trading.py
│   │   ├── crud/                # base.py（通用 CRUD）、item.py、instruments.py、trading.py
│   │   ├── services/            # market_store.py（Parquet + DuckDB 行情库）、item.py、trading/（OMS、运行时、持久化、查询）
│   │   └── utils/               # pagination.py、timezone.py（UTC 边界）
│   ├── tests/                   # conftest.py、接口 / 领域 / 端口契约 / OMS / 持久化测试
│   ├── Dockerfile
│   ├── pyproject.toml
│   └── .env.example
└── frontend/
    ├── index.html
    ├── vite.config.ts           # @ 别名、/api 开发代理
    ├── tsconfig.json            # strict + 路径别名
    ├── nginx.conf               # 生产静态托管 + SPA 回退 + /api 代理
    ├── Dockerfile
    ├── package.json
    └── src/
        ├── main.tsx / App.tsx   # 空白挂载点（外壳待重建）
        ├── api/                 # client.ts（axios 实例 + 错误归一）、health.ts、index.ts
        ├── hooks/               # useApiHealth.ts（占位）、index.ts
        ├── stores/              # appStore（toast / 连接状态）、preferencesStore、index.ts
        ├── types/               # api.ts（Page / ApiErrorPayload）、index.ts
        ├── utils/               # errors.ts（ApiError）、index.ts
        ├── styles/              # tokens.css（设计令牌）+ base.css（reset 与全局基础）
        └── vite-env.d.ts
```

## 本地启动

### 后端（默认 PostgreSQL；SQLite 为可选本地轻量模式）

```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

cp .env.example .env          # 按需修改
# 默认连接 postgresql+asyncpg://vnpy:vnpy_dev_password@localhost:5432/vnpy-web
# 本地没有 PG 时，把 .env 里 DATABASE_URL 改成 sqlite+aiosqlite:///./data/app.db
python -m app.cli.db           # 按 schema.sql 建表（幂等）
uvicorn app.main:app --reload
```

- API 文档：<http://localhost:8000/docs>
- 健康检查：<http://localhost:8000/api/v1/health>、`/api/v1/health/ready`
- 数据库：默认 PostgreSQL；选 SQLite 时文件在 `backend/data/app.db`

### 前端

```bash
cd frontend
npm install
cp .env.example .env.local    # 可选
npm run dev
```

访问 <http://localhost:5173>，开发服务器会把 `/api` 代理到 `http://127.0.0.1:8000`。

### Docker Compose

```bash
cp .env.example .env
docker compose up --build
```

| 服务 | 地址 |
| --- | --- |
| 前端（Nginx） | <http://localhost:8080> |
| 后端（FastAPI） | <http://localhost:8000/docs> |
| PostgreSQL | `localhost:5432`，库名 `vnpy-web` |

后端容器启动时自动执行 `python -m app.cli.db` 按 schema.sql 建表。首次构建需要拉取依赖，耗时较长。

## 环境变量

### 后端（`backend/.env` 或环境变量）

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `APP_ENV` | `local` | `local` / `dev` / `test` / `prod` |
| `DEBUG` | `false` | 调试开关 |
| `APP_HOST` / `APP_PORT` | `0.0.0.0` / `8000` | 服务监听地址 |
| `DATABASE_URL` | `postgresql+asyncpg://vnpy:vnpy_dev_password@localhost:5432/vnpy-web` | 支持 `postgresql://` 简写并自动补 asyncpg；SQLite 用 `sqlite+aiosqlite:///./data/app.db` |
| `DATABASE_ECHO` | `false` | 是否打印 SQL |
| `DATABASE_POOL_SIZE` / `DATABASE_MAX_OVERFLOW` | `5` / `10` | 非 SQLite 连接池参数 |
| `MARKET_ROOT` | `D:/data/market` | 行情库（Parquet + DuckDB）根目录；容器里需把同一路径挂卷进去 |
| `LOG_LEVEL` | `INFO` | 日志级别 |
| `LOG_JSON` | `false` | 输出 JSON 结构化日志 |
| `CORS_ORIGINS` | `http://localhost:5173,http://127.0.0.1:5173` | 逗号分隔 |
| `CORS_ALLOW_CREDENTIALS` | `true` | 是否允许携带凭据 |
| `DATAFEED_TIMEZONE` | `Asia/Shanghai` | 数据源时间的默认时区（入库统一转 UTC） |
| `TUSHARE_TOKEN` | 空 | TuShare token；不配置则不启用该数据源 |
| `TUSHARE_CALLS_PER_MINUTE` | `180` | TuShare 调用限频 |
| `XT_USERNAME` | 空 | `client` 表示连接本机迅投客户端 |
| `XT_PASSWORD` | 空 | token 模式下的迅投研 token |
| `XT_LISTEN_PORT` | `58610` | token 模式 xtdatacenter 监听端口 |
| `XT_VIP_ADDRESSES` | 空 | 逗号分隔的 VIP 地址池，留空用 SDK 默认 |

### 前端（`frontend/.env.local`）

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `VITE_API_BASE_URL` | `/api/v1` | API 基地址 |
| `VITE_PROXY_TARGET` | `http://127.0.0.1:8000` | 开发代理目标 |
| `VITE_API_DOCS_URL` | `http://localhost:8000/docs` | API 文档地址（前端可选用） |

## 历史数据导入

可反复查询的数据源走「适配器 → 清洗 → 幂等落盘 → `/api/v1/market/bars` 查询」，
写入的是 **Parquet 行情库的 delta 区**（`{MARKET_ROOT}/{1m,d}/_delta/date=YYYY-MM-DD/`）；
**PostgreSQL 不再保存行情**，只留交易表与证券主数据（`instruments`）。适配器实现
`app/integrations/datafeed.py` 的 `DataFeed` 端口，SDK 懒加载，没装对应依赖也能正常
启动与跑测试。

| 数据源 | 周期 | Tick | 依赖 |
| --- | --- | --- | --- |
| CSV | 1 分钟 / 日线 | ⚠️ 落盘未实现 | 无 |
| TuShare | 1 分钟 / 日线 | ❌ | `pip install -e ".[data]"` + `TUSHARE_TOKEN` |
| 迅投研 XT | 1 分钟 / 日线 | ⚠️ 落盘未实现 | 自行安装 xtquant；`XT_USERNAME=client` 或 token 模式 |

```bash
cd backend

# 1) CSV：零依赖，先把管道跑通
python -m app.cli.market_history import-csv --file data/rb2410_1m.csv \
    --symbol rb2410 --exchange XSGE --interval 1m

# 2) 网络数据源：按区间同步（delta 按天幂等，重拉安全）
python -m app.cli.market_history sync --source tushare \
    --symbols rb2410 --exchange XSGE --interval 1m --start 2025-01-01

# 3) 同理可换 --source xt
```

约定：

- **周期只有 1m / d**：小时线由 1m 聚合得到，入库链路不生成；`--interval 1h` 会被拒绝；
- **所有 K 线时间戳都是收盘时刻**（与策略契约 `Bar.ts` 一致，UTC aware 输出）；
  CSV 的 `datetime` 直接按收盘时刻解释，日线需写完整时刻（例如 `15:00:00`）；
  TuShare / XT 的分钟源时间原样保留，不再回退 1 分钟；日线只给交易日日期的，由适配器补成
  交易所本地 `15:00`（当前 A 股为 `07:00 UTC`）；
- 适配器输出带时区的时间（默认 `Asia/Shanghai`），落盘统一转成 **UTC**（naive UTC 墙钟），
  delta 按收盘时刻的 UTC 日期分区；
- **按天覆盖**：同一天重复导入会先删当天目录（行情不可变，重导即覆盖），
  所以一个交易日应一次导完；分批导同一天的后半段会覆盖前半段；
- `sync` 不再有「按已入库水位续跑」：水位原来存在 PostgreSQL 概览查询里，行情链路离开 PG
  后没有这个便宜入口；delta 按天幂等，重拉整段是安全的；
- Tick（`--kind tick`）落盘尚未实现，会明确报错，不会写进半成品结构；
- 未走完的当日日线会被过滤，集合竞价会合并进开盘第一根（XT / 通达信）。

## 行情库（Parquet + DuckDB）

行情读取不经过 PostgreSQL：`MarketStore`（`app/services/market_store.py`）是**唯一入口**，
DuckDB 是进程内库（不需要部署服务），读写 Parquet、写 delta、按月合并。
`/api/v1/market/bars` 与 `/api/v1/market/overview` 都从这里取数。

```text
{MARKET_ROOT}（默认 D:/data/market，环境变量 MARKET_ROOT）
├── 1m/ts_major/year=YYYY/month=MM/data.parquet   # 分钟线：带 mic 列，文件内按 (ts, symbol)
├── 1m/symbol_year/year=YYYY/bucket=XX/data.parquet # 分钟线第二份：文件内按 (symbol, ts)，桶键=代码前两位
├── 1m/_delta/date=YYYY-MM-DD/part-<uuid>.parquet # 增量区（导入写这里）
├── d/ts_major/data.parquet                       # 日线单文件：ts = 交易日收盘（上海 15:00 = 07:00 UTC）
├── d/_delta/date=YYYY-MM-DD/part-<uuid>.parquet
└── _meta/{schema.json, month=YYYY-MM.json, symbols.json} # 结构说明、行数与首末收盘时刻
```

当前结构是 **`schema_version: 2`**：所有 `ts` 都是 UTC **收盘时刻**（naive UTC 墙钟存储，
`MarketStore` 边界转 aware UTC 返回）。旧行情库是 v1「开始时刻」口径，新代码会直接拒绝，
不会把旧数据当新口径读。v1 → v2 的一次性迁移（先完整备份 SHA-256 对账，再逐文件原地
`os.replace`，支持断点续跑与全量逐行验证）：

```bash
cd backend
python scripts/migrate_market_time.py prepare  --backup-root D:/data/market.v1-backup-20261218
python scripts/migrate_market_time.py apply    --backup-root D:/data/market.v1-backup-20261218 --jobs 3
python scripts/migrate_market_time.py finalize --backup-root D:/data/market.v1-backup-20261218
python scripts/migrate_market_time.py verify   --backup-root D:/data/market.v1-backup-20261218 --jobs 3
```

迁移只做 `1m` 两份布局 + 日线 + 两类 `_delta` 的时间平移和 `_meta` 重建；详见
[ADR-0004](docs/adr/0004-行情库ts统一为收盘时刻.md)。备份目录不自动删除，验收后再由维护者决定。

**为什么两份布局**：同一份文件不可能同时对「按时间的横截面」和「按标的的时序」都快。
`ts_major` 文件内按 `(ts, symbol)` 排，单日横截面只扫 5/10,140 个 row group（0.14 秒），
但单标的 20 年要扫全部 273 个文件（11 秒）；`symbol_year` 按 `(symbol, ts)` 排，单标的
查询只扫 1 个 row group，实测 **20 年 0.13 秒**。`MarketStore.bars` 按查询跨度自动选：
≤3 个月走 `ts_major`（最近 240 根约 0.1 秒），更长走 `symbol_year`；后者**缺年份时自动
回退**，不会静默返回半份数据。

重建第二份布局：`python scripts/build_symbol_layout.py --jobs 3`（先按月分桶到暂存区，
再按年合并；2026-12-13 实测全量约 55 分钟 + 45 分钟合并，产物约 46.7 GB）。

```bash
cd backend

# 把某个时间范围的 delta 并回 ts_major（dry_run 只报告，不写盘）
python -m app.cli.market_store merge --month 2026-09 --dry-run
python -m app.cli.market_store merge --month 2026-09
```

约定：

- **K 线 `ts` 是收盘时刻**：v2 中分钟线是所在分钟的结束时刻，日线是交易日
  `15:00 Asia/Shanghai`（等价 `07:00 UTC`）；`datetime` / `first_ts` / `last_ts` 与查询区间
  全部按这个时刻理解；
- **区间左闭右开**：`MarketStore.bars` 与 `/api/v1/market/bars` 的 `[start, end)` 一致，
  `end` 不含——右开才能让「按天 / 按月切片」不重不漏；
- **物理存储全 UTC**：Parquet 的 `ts` 仍是 naive TIMESTAMP（UTC 墙钟），查询按 `TIMESTAMP`
  比较；读出的 API / `BarData.datetime` 是 aware UTC。换成 `TIMESTAMPTZ` 会让 DuckDB 逐行
  cast，row group 裁剪失效（实测横截面 55 秒 → 0.05 秒）；
- **按月份挑文件**：先按时间区间算出候选月文件，再作为参数交给 `read_parquet`，
  不会为了过滤打开全部 273 个文件；
- **合并**：先写 `.tmp` 再 `os.replace` 原子替换；去重键 `(mic, symbol, ts)`、delta 优先。
  合并**不自动刷新 `_meta`**（重算走 `python scripts/build_meta.py`，几秒），
  也不删 delta 文件（合并幂等，保留便于追溯）；
- **查询超时 5 秒**（`MarketStore(timeout_s=...)`）：超时用 `conn.interrupt()` 中断，
  API 返回 503 `MARKET_QUERY_TIMEOUT`；全历史单标的查询属于研究侧负载，不适合走这个接口；
- **溢写目录**在系统临时目录（`%TEMP%/vnpy-market-duckdb`），不写数据集、也不写仓库；
  超出 `memory_limit`（默认 2 GB）的大查询才会用到它；
- **概览来自 `_meta`**：`month=YYYY-MM.json` 是数据集生成时写好的统计，日线概览用
  Parquet 元数据现算（`d` 没有月份文件）。

## API 约定

- 所有业务接口位于 `/api/v1` 下；
- 分页响应：

  ```json
  { "items": [], "total": 0, "page": 1, "page_size": 20, "pages": 0 }
  ```

- 错误响应（校验失败、业务异常、404、500 一致）：

  ```json
  {
    "error": {
      "code": "ITEM_NAME_CONFLICT",
      "message": "名称 'alpha' 已存在",
      "details": null
    },
    "request_id": "d36b41c28b4e4f2e8605a7e7c89b0d57"
  }
  ```

- 每个响应都带 `X-Request-ID` 与 `X-Process-Time`，便于前后端日志串联；
- 新增业务异常只需继承 `AppException`（或现成的 `NotFoundError` / `ConflictError` 等）。

## 新增一个业务模块

以 `order` 为例，按层依次添加：

1. `app/models/order.py`：定义 ORM 模型，并在 `app/models/__init__.py` 导入；
2. `app/schemas/order.py`：`OrderCreate` / `OrderUpdate` / `OrderRead`；
3. `app/crud/order.py`：继承 `CRUDBase[Order, OrderCreate, OrderUpdate]` 并扩展查询；
4. `app/services/order.py`：业务规则与事务（`commit` / `rollback` 只出现在这一层）；
5. `app/api/v1/endpoints/orders.py`：路由，并在 `app/api/v1/router.py` 注册；
6. 同步结构事实：

   ```bash
   python scripts/gen_schema.py   # 从模型重新生成 schema.sql（唯一事实）
   python -m app.cli.db           # 幂等执行 schema.sql（新表会被创建）
   # 已在运行的库：手工执行对应 ALTER
   ```

7. 前端：`types/order.ts` → `api/orders.ts` → `hooks/useOrders.ts` → `pages/OrdersPage.tsx` →
   在 `routes/index.tsx` 注册路由（前端数据层、页面与路由待重建，外壳重建后按此链路添加）。

`items` 模块就是按上述链路实现的完整示例，接入真实业务后可直接删除：

- 后端：`models/item.py`、`schemas/item.py`、`crud/item.py`、`services/item.py`、
  `api/v1/endpoints/items.py`、`get_item_service`（`api/deps.py`）、`backend/schema.sql` 里的 `items` 表；
- 前端：数据层、页面、导航与路由项尚未重建；外壳重建后如需示例页，按上面的链路自行接入。

## 测试与质量

```bash
cd backend
pytest                 # 异步集成测试（每个用例独立内存库）
ruff check .           # 静态检查
mypy app               # 可选：类型检查

cd ../frontend
npm run typecheck      # tsc --noEmit
npm run build          # 生产构建
```

## 尚未包含（后续迭代）

- 纸面 / 回放网关，以及策略契约 / 回测核心与 API、数据库、行情库、OMS 的集成
  （v1 纯领域回测核心与止损 helper 已落地）；
- 实时行情推送（当前 WebSocket 只推委托 / 成交 / 持仓 / 账户 / 合约 / 报价，tick 未进推送通道）；
- 行情库的运维入口：`python -m app.cli.market_store merge --month ...`（delta 合并）、
  `python scripts/build_meta.py`（`_meta` 重建，`--with-symbols` 另生成标的索引）；
- 历史同步的 HTTP 任务端点（当前是 CLI，配合系统计划任务运行）；
- 前端重建（分组侧栏、行情终端与移动下单待重新设计）；
- 任务队列（Celery / ARQ）与定时任务；
- CI / CD 流水线与生产部署配置。

## 明确不做（单用户前提）

本项目定位为**单用户、本机/受信网络**使用，以下能力不做：

- 认证授权（JWT / RBAC）、登录会话、多租户与用户体系；应用自身不做认证，
  远程访问由 VPN / 反向代理承担；
- 合规审计与不可篡改操作审计；保留运行日志、请求追踪与操作时间线用于排查；
- 真实柜台接入（CTP/IB/易盛等）；只做 PaperGateway 与回放，保留 `Gateway` 端口；
- 第三方动态应用插件、Excel RTD / PyXLL 兼容；分别用内部 manifest、CSV/Excel 导出 + API 替代；
- 行情与历史数据的对外再分发；账号与许可自备，仅本机单用户使用。
