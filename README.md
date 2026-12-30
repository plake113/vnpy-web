# vnpy-web · 个人量化研究与回测平台

单人自用的策略研究与回测系统，浏览器访问：
**Python 后端（FastAPI + SQLAlchemy 异步）+ TypeScript 前端（React 19 + Vite）**。

项目起源于 vnpy 的 Web 迁移，迁移已收口：`vnpy/` 只作历史参考，已落地的部分作为现在的基架，
后续按研究平台的需要自己长。不接真实柜台，交易链路只到纸面与回放；
现阶段 AI 只用于研究辅助，守卫由人承担。

当前状态：基架已就绪（分层、统一契约、异步事件总线、领域对象、网关 / 数据源端口、
OMS 与交易运行时、Parquet 行情库、交易 / 行情 API、历史数据导入）；**回测 V2 已落地**
真实日线适配、内存运行服务、报告层盯市、版本化六文件结果包、A–E 指标、
`python -m app.cli.backtest run|show|strategies|compare`、执行前实验预览
`python -m app.cli.backtest experiment preview`、样本内批量执行
`python -m app.cli.backtest experiment run`、样本内指标排序
`python -m app.cli.backtest experiment rank`、候选参数显式选择冻结
`python -m app.cli.backtest experiment freeze|show-freeze`、独立样本外回测
`python -m app.cli.backtest experiment run-out-of-sample`、只读分段报告
`python -m app.cli.backtest experiment report`、失败重试 / 只读重试历史
`python -m app.cli.backtest experiment retry|retry-history` 与验证区间复用 / 调参追溯
`python -m app.cli.backtest experiment interval-history`（独立实验根目录发布不可变预览、
运行、冻结、样本外运行与重试记录；预览只核对配置与参考交易日历，不执行策略、不读取候选或样本外价格；
运行按预览顺序执行样本内有效组合，每组独立运行并原子发布结果包，单组失败不影响其他结果；
排序只读核对结果包行情快照 / 固定条件 / 环境与指标记录一致性，有异常即停止跨条件排序，
仅对已完成且有定义的指标按原精度稳定排序并保留排除原因；冻结只允许基于运行记录与排序结果
显式选择一组合格候选并保存非空依据，固定策略版本、参数、条件、两个区间、样本内结果标识 /
快照、指标与排序方向，拒绝失败 / 未执行 / 无定义 / 非当前实验候选且不自动回退，不读取
样本外价格、不覆盖原记录；独立样本外回测仅从有效冻结记录启动，禁止临时覆盖版本 / 参数 /
条件，新建账户与观察窗口且只用样本外区间日线重新预热，复用归属校验与日线执行规则独立发布
结果包并追加不可变样本外运行记录，不改写样本内文件 / 未执行声明 / 排序 / 冻结内容；
分段报告按冻结标识只读关联样本内选择、冻结依据与全部样本外验证尝试，两段独立展示区间 /
会话数 / 参数 / 运行标识 / 快照 / 指标与单位，区分未执行 / 失败 / 成功零交易 / 有交易并
保留短样本、无定义原因与真实零值，不计算跨区间差值、不拼接资金曲线、不自动判定通过或淘汰，
断开行情库与数据库仍可复盘且不改写原记录；失败重试按阶段与原尝试定位最新失败项，保留原
参数 / 条件 / 区间 / 失败原因并追加不可变重试记录关联前一次尝试，样本外只复用有效冻结候选与
原区间、缺少冻结或配置变化即拒绝且不自动换参，成功产生独立结果包、失败保留原因且不覆盖旧
记录或已完成结果，只读重试历史可追溯完整尝试链；验证区间复用历史只读扫描全部冻结、
样本外运行与重试记录，按样本外区间归组并标明是否已复用及相关实验 / 冻结 / 验证记录，
区分首次验证、原配置失败重试、看过样本外结果后的改参复验与同配置重复验证，改参复验
列出相对前一验证的策略 / 参数变化，标记仅作研究提示、不阻止实验或调整排序；单标的
日线首版，结果以文件为唯一事实来源，
提供历史列表（支持策略 / 版本 / 标的 / 创建时间筛选）、按运行标识的单次详情、逐日净值 /
双曲线回撤明细、逐日持仓明细、执行事件账本明细、平仓交易明细与双结果包离线对比只读 API，
不写数据库，任务调度尚未交付）；
行情库升至 **schema v3**，行级 `ingest_batch_id` 绑定无复权归属证据与 `_meta`
批次账本，回测严格校验归属后才运行（结果包 schema v3，记录生效策略参数；旧 v1 / v2 只读兼容且不改写）；
前端 [newone 工作台](#前端) 支持日线回测配置、预检、明确提交、复跑与对比复盘。
纸面 / 回放网关尚未开始。真实行情库迁移 / 切换须等 #69 盘点方案与维护者明确批准（见
[归属迁移隔离演练记录](docs/data-quality/2026-12-22-归属迁移隔离演练记录.md)）。
回测口径见 [回测 V2 设计与指标口径](docs/design/2026-12-21-回测V2设计与指标口径.md)，
验收与覆盖矩阵见 [回测 V2 全量验收与覆盖矩阵](docs/design/2026-12-21-回测V2全量验收与覆盖矩阵.md)，
P0 策略研究与回测对比验收见
[策略研究与回测对比 P0 验收记录](docs/design/2026-12-22-策略研究与回测对比P0验收记录.md)，
P1 只读结果 API 与 P2 样本外验证验收见
[策略研究与回测对比 P1/P2 全量验收记录](docs/design/2026-12-22-策略研究与回测对比全量验收记录.md)，
回测工作流 HTTP API 验收见
[回测工作流验收记录](docs/design/2026-12-23-回测工作流验收记录.md)，
术语见 [GLOSSARY.md](GLOSSARY.md)，协作约定见 [AGENTS.md](AGENTS.md)。

## 特性

- **后端分层**：`api → services → domain / crud → models`，依赖方向单向，职责清晰；
- **统一契约**：分页响应 `Page<T>`、错误响应 `{ error: { code, message, details }, request_id }`；
- **可观测性**：请求级 `request_id`、访问日志、`X-Request-ID` / `X-Process-Time` 响应头、JSON 日志开关；
- **数据库**：SQLAlchemy 2.0 异步会话 + `backend/schema.sql`（当前结构的唯一事实）；默认 PostgreSQL，SQLite 作为可选本地轻量模式（通过 `DATABASE_URL` 切换）；
- **回测 V2**：唯一回测引擎在领域层原地升级（无状态 `Observation` / `Action` / `Policy`，
  环境持有交易日历、合约交易规格与可交易性，OHLCVA bar，2% 单笔预算、6% 月度额度、
  多空现金账与保护性止损）；服务层提供真实日线适配、报告层盯市与双曲线回撤、版本化
  六文件结果包（schema v3 记录生效策略参数、旧 v1/v2 只读兼容、临时目录原子发布、不覆盖）、
  显式配置统一校验与单次运行 / 出包共享路径（发布前可取得完整包并指定运行标识）、A–E 指标，以及
  `python -m app.cli.backtest run|show|strategies|compare`、执行前实验预览
  `python -m app.cli.backtest experiment preview`、样本内批量执行
  `python -m app.cli.backtest experiment run`、样本内指标排序
  `python -m app.cli.backtest experiment rank`、候选参数显式选择冻结
  `python -m app.cli.backtest experiment freeze|show-freeze`、独立样本外回测
  `python -m app.cli.backtest experiment run-out-of-sample`、只读分段报告
  `python -m app.cli.backtest experiment report`、失败重试 / 只读重试历史
  `python -m app.cli.backtest experiment retry|retry-history` 与验证区间复用 / 调参追溯
  `python -m app.cli.backtest experiment interval-history`（预览只核对配置与参考日历，
  运行按预览顺序执行样本内有效组合并原子发布结果包与独立运行记录，排序只读核对快照 /
  固定条件一致性并稳定排序，冻结显式选择合格候选并保存依据且只读可查回，样本外仅从有效
  冻结记录启动并独立发布结果包与不可变样本外运行记录，分段报告只读关联两段记录并独立展示
  指标与限制，失败重试按阶段与原尝试追加不可变尝试并保留原因 / 关联前次 / 不覆盖旧记录或
  已完成结果，只读历史可追溯完整尝试链，验证区间历史按区间标明是否复用并区分失败重试 /
  改参复验 / 同配置重复验证且只读不改写任何文件），以及只读结果查询
  `GET /api/v1/backtests`（支持策略 / 版本 / 标的 / 创建时间筛选的稳定分页列表）、
  `GET /api/v1/backtests/{run_id}`
  （按 `run_id` 精确发现、不把标识拼入路径、不访问行情库或数据库、不重算指标）与
  `GET /api/v1/backtests/{run_id}/daily`（逐日净值与双曲线回撤分页明细）、
  `GET /api/v1/backtests/{run_id}/positions`（逐日持仓分页明细）、
  `GET /api/v1/backtests/{run_id}/executions`（执行事件账本分页明细）与
  `GET /api/v1/backtests/{run_id}/trades`（平仓交易分页明细）与
  `GET /api/v1/backtests/compare`（按基准 A / 候选 B 运行标识离线对比）、离线策略目录
  `GET /api/v1/backtest-strategies`（分页列出已登记日线策略、用途、周期、静态窗口下限、
  参数声明与关联约束，不访问数据库、行情库或结果根）与配置预检
  `POST /api/v1/backtest-tasks/validate`（离线校验配置结构、策略参数、最小观察窗口与
  交易规格边界，非法输入返回 422 字段位置并拒绝路径 / 数据库 / 代码 / 撮合 / 风险
  覆盖项，返回规范化请求及仍需运行时核对的数据项，不访问数据库、行情库或结果根，
  不写任务、不占名额）、任务提交入口 `POST /api/v1/backtest-tasks`（复用预检并校验
  必填 `Idempotency-Key`，按 `BACKTEST_TASKS_ENABLED` 与结果根可写性返回可区分的
  503；通过门禁时取得唯一执行名额并原子写入隐藏任务状态后返回 202 与 `Location`，
  同键同配置重放（运行中与终态均可，忽略对象键顺序与十进制尾零，不要求原策略仍可用）
  200、同键异参 / 显式 `price_tick` 改为省略 / 活动名额被占返回 409，写入失败返回 503
  且不确认受理；忙时返回 `active_task_id`、不排队、原任务结束不自动补跑、被拒键可
  重新提交且独立结果根互不占位，既有 CLI 与实验命令不参与 API 调度；执行器启动
  失败保留可查 failed 并释放名额；开启写入时应用生命周期启动
  单后台线程执行器，请求断开后继续用独立数据库引擎 / 会话与 `MarketStore` 完成
  计算，发布前持久化预分配运行标识 / 清单摘要 / 实际规格，原子发布并核对唯一
  完整 v3 结果包后才记 succeeded 与暴露 `run_id`，失败或待核对不暴露运行标识，
  待核对保留 publishing / 发布意图 / `recovery_required`，复核仍不通过时新提交返回 503；
  原执行者在发布中断后退出时按实际可见结果恢复（唯一匹配包补记 succeeded 并沿用原
  `run_id`、确认无包记 interrupted、无法确认保留待核对）；
  执行失败按
  preparing（配置 / 元数据 / 交易规格）与 loading（参考日历 / 候选日线 / 批次归属）
  等实际阶段保留（计算 / 打包异常以通用脱敏错误保留 `simulating` / `packaging`），
  详情返回 HTTP 200 failed、稳定 `error.details.reason`、可修正字段
  `fields`（如有）及 `instrument_key` / `start_date` / `end_date`，不产生结果；修正后
  用新提交键可正常提交，原失败记录仍可按任务标识查询；任务详情记录初次提交的
  `request_id`，轮询与重放不覆盖，后台失败日志按该请求标识可追踪且不记录凭据或
  完整提交键；拒绝时无写入，默认只读查询
  不受影响）、任务取消入口 `POST /api/v1/backtest-tasks/{task_id}/cancel`
  （`accepted` 直接取消为 `cancelled` 返回 200 并释放名额、`started_at` 为空且无结果，
  重复取消幂等；运行中受理返回 202 `cancel_requested`，工作单元在行情读取前后、会话
  边界与打包前后安全停止为 `cancelled` 且无可见结果、恢复名额，停止前重复取消仍 202、
  停止后重复取消 200；未知标识 404；已成功 / 失败 / 发布中等不可取消状态返回 409
  `BACKTEST_CANCEL_TOO_LATE`；迟到回调不再迁移，不删除任务、结果或历史）、历史任务
  列表 `GET /api/v1/backtest-tasks`（按状态 / 策略标识 / 标的复合键组合筛选取交集
  后再分页，按创建时间降序、同刻任务标识升序返回任务摘要，含身份、标的、策略版本、
  状态、阶段、进度、时间与成功 `run_id`；筛选 / 分页非法返回字段级 422；不要求写开关
  或执行器，不访问数据库 / 行情库，不触发恢复、发布或重算，查询前后状态文件与结果包
  不变；无结果任务不进入结果列表且 CLI 历史包不补造任务记录）与任务详情只读查询
  `GET /api/v1/backtest-tasks/{task_id}`
  （未知标识返回 404，不要求写开关，不访问数据库或行情库；成功任务可按 `run_id`
  直接复用原只读结果接口离线复盘，查询前后六类结果产物字节不变，CLI 历史包不补造
  任务记录，结果包移走或损坏保留原 404 / 409 错误而任务仍记录曾经成功，失败任务
  无结果入口，标识不会被解释为文件路径）；正常停服时应用生命周期先停止受理新任务，未开始
  任务按取消规则直接收尾为 `cancelled`、计算中任务受理取消并在检查点安全停止为
  `cancelled`、已进入发布的任务等待完成且已有结果包保持完整，退出后释放后台线程、
  数据库引擎 / 会话、行情读取资源与执行名额，重新启动可读回原终态并提交下一次任务；
  领域层回测核心不依赖 FastAPI、SQLAlchemy 或行情库；
- **前端**：Vite + React + TypeScript + React Router 实现工作台、分组导航与独立页面地址。
  回测中心通过统一 axios 客户端进行预检、提交、任务跟踪与报告查询，草稿只保存在本机浏览器。
- **工程化**：pytest（异步 HTTP 集成测试）、ruff、mypy、Docker Compose 一键启动；

## 目录结构

```text
vnpy/                            # 仓库根目录
├── .env / .env.example          # docker compose 变量（PostgreSQL 凭据等）
├── docker-compose.yml           # db + backend + frontend（默认只读部署：行情 / 结果卷 :ro）
├── docker-compose.tasks.yml     # 显式写入覆盖示例：仅结果卷 :rw，行情卷仍 :ro
├── README.md                    # 使用说明
├── AGENTS.md                    # 项目定位与协作约定
├── GLOSSARY.md                  # 领域术语
├── MIGRATION.md                 # 历史迁移台账（已归档，不再维护）
├── docs/
│   ├── adr/                     # 决策记录（0001–0016）
│   ├── design/                  # 设计文档（含回测 V2 设计与指标口径）
│   └── demo/terminal-full.html   # UI 基线原型
├── backend/
│   ├── schema.sql               # 当前数据库结构（唯一事实）
│   ├── scripts/                 # 开发 / 数据侧脚本（gen_schema、_meta、布局、时间与归属迁移等）
│   ├── app/
│   │   ├── main.py              # 应用工厂 + 生命周期 + 中间件装配
│   │   ├── cli/                 # 命令行入口（python -m app.cli.<name>）：db.py 建库、market_history.py 行情导入、backtest.py 回测 run/show/strategies/compare 与 experiment preview/run/rank/freeze/show-freeze/run-out-of-sample/report/retry/retry-history/interval-history
│   │   ├── api/
│   │   │   ├── deps.py          # SessionDep / SettingsDep / PaginationDep / ServiceDep / MarketStoreDep
│   │   │   ├── router.py        # 聚合 v1 路由
│   │   │   └── v1/
│   │   │       ├── router.py
│   │   │       └── endpoints/   # health.py、items.py、market.py、trading.py
│   │   ├── core/                # config / database / logging / exceptions / events（异步事件总线）
│   │   ├── domain/              # 纯领域层（enums/base/market/contracts/symbols/orders/trades/positions/accounts/quotes/offset_converter/pricing/bar_generator/indicators/strategy/environment/backtest/stop_loss/smoke_strategy/dual_ma_strategy/strategy_registry/strategy_catalog）
│   │   ├── integrations/        # 网关 / 数据源异步端口（gateway.py、datafeed.py）
│   │   ├── middleware/          # request_context.py
│   │   ├── models/              # base.py（Base + TimestampMixin）、item.py、market_data.py（instruments）、trading.py
│   │   ├── schemas/             # common.py、health.py、item.py、market_data.py、trading.py
│   │   ├── crud/                # base.py（通用 CRUD）、item.py、instruments.py、trading.py
│   │   ├── services/            # market_store.py（Parquet + DuckDB 行情库）、market_ledger.py（批次账本 / 事务恢复）、item.py、trading/（OMS、运行时、持久化、查询）、backtest/（真实日线、归属校验、结果包、发布、指标、只读查看、离线对比、实验预览、样本内批量执行、样本内指标排序、独立样本外回测、验证区间复用 / 调参追溯与留痕）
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
        ├── main.tsx / App.tsx   # 浏览器路由与工作区外壳
        ├── routes/              # 路由注册与导航清单
        ├── components/          # 侧栏、顶栏、行情图、标的目录、配置抽屉、任务详情、草稿、权益图与账本
        ├── pages/               # 工作台、行情、数据核查、策略目录、回测中心、独立报告与对比
        ├── api/                 # client.ts（axios 实例 + 错误归一）、health.ts、backtests.ts、workflow.ts、market.ts
        ├── hooks/               # useApiHealth.ts、useBacktestQuery.ts、useWorkflow.ts、useLayout.ts
        ├── stores/              # appStore、preferencesStore、workflowStore
        ├── types/               # api.ts（Page / ApiErrorPayload）、backtest.ts、workflow.ts、market.ts
        ├── utils/               # errors.ts、backtests.ts、configuration.ts、researchStorage.ts、ledger.ts、market.ts
        ├── styles/              # tokens.css、base.css、workspace.css、backtests.css、research.css、market.css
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

**newone 工作台（[WEB01 · #161](https://github.com/plake113/vnpy-web/issues/161)）**

默认从根地址直接进入工作台，无需登录或创建项目。前端可以独立打开，查询行情、预检和读取历史需要后端。
工作台和左侧导航都能打开下列页面。

| 分组 | 页面 | 地址 |
| --- | --- | --- |
| 置顶 | 工作台 | `/` |
| 市场 | 行情 | `/market` |
| 市场 | 数据 | `/data` |
| 研究 | 策略 | `/strategies` |
| 研究 | 回测 | `/backtests` |

地址可以收藏或在新标签页打开。刷新、前进和后退时，当前地址决定侧栏选中项。
用 Tab 移动焦点、Enter 打开入口。侧栏底部的“系统设置”可查看语言和时区、修改显示偏好，按 Esc 关闭。

首次研究可从“检查数据”开始，再到“策略”选择版本、配置日线回测。只读部署可预检、保存本机草稿和查看历史。
可执行部署在确认运行后生成任务，成功后从任务打开报告。要验证单项修改，从原任务点“修改并复跑”，
只改一个参数，重新预检并确认。回到报告列表，先选原运行 A，再选新运行 B，点“对比报告”核对运行条件和首次执行差异。
详见 [V1 首版验收与双均线复现步骤](docs/design/2026-12-30-newone-v1-acceptance.md)。

**页面布局与交互（[#152](https://github.com/plake113/vnpy-web/issues/152)）**

- 顶栏可折叠导航、切换明暗、查系统状态和最近十个任务。宽度小于 900 像素时从左上角打开菜单。
- 行情与策略目录可收起。拖动分隔线或聚焦后按方向键，调整列表宽度和复盘图高度。
  偏好只记在当前浏览器，窗口收窄时自动适配。行情图可双击放大，行情和权益图均可点
  “专注查看”。按 Esc 先关闭上层工具，再退出专注。
- 历史行情支持日线和 1 分钟。选择列表中的标的，或输入完整键和起止日期查询。
  时间按北京时间收盘展示，首尾两天均包含。点“选择区间”后依次点两根柱，可带日期核查数据
  或配置日线回测。历史图不推送实时行情，不补午休空柱。
- 数据页按完整键核对已发布覆盖。排序和跨页选择覆盖当前全部匹配项，改筛选时清空选择。
  点标的键查看主数据、覆盖与分页原始记录。缺少证据的来源明确标记待核实。
- 报告和对比可在新标签独立打开。报告页签、定位日期和执行序号随地址复访，对比保留 A/B
  顺序。原标签内可返回筛选列表。详见[浏览器验收记录](docs/design/2026-12-27-newone-layout.md)。

**显示与读数（[#153](https://github.com/plake113/vnpy-web/issues/153)）**

- 顶栏“显示设置”和侧栏“系统设置”共用本机偏好，默认跟随系统、标准密度、红涨绿跌。
  可单独选择浅色或深色、紧凑或宽松、绿涨红跌。顶栏日月按钮会切到手动主题。
  同源标签页同步更新，切换时保留筛选、排序、所选报告和图表选区。
- 表格数量与金额右对齐，日期按北京时间显示。点击列表中的缩略标识可复制完整值。
  悬停数字可核对原值。收益显示百分比，差值按服务端单位显示百分点，舍入不参与排序。
  微量非零值用不等号标记，真实零保留，未记录与无定义原因分别显示。
- 行情预设 MA5、MA10、MA20、MA60 和 VOL。均线仅按已加载的真实收盘价计算，预热不足显示空缺。
  单击锁定量价读数，点“解除锁定”恢复跟随光标。权益与回撤按实际交易日联动。
  详见[视觉与图表验收记录](docs/design/2026-12-28-newone-visual.md)。

**继续研究与全局任务（[#154](https://github.com/plake113/vnpy-web/issues/154)）**

- 工作台优先恢复最近查看的报告、任务或本机草稿。引用失效时从历史重新选择。首次使用时按
  “检查数据 → 浏览策略 → 配置回测”开始。列表读取失败时可重试，仍可操作已读到的记录。
- 最近回测跨页读取任务与报告，按成功任务的明确 `run_id` 归并，保留独立命令行报告。
  先筛选再取最新五条，“需处理”包括失败和中断。点“全部历史”可切换到完整任务或报告列表。
- 工作台与报告列表的预览共用运行详情和逐日净值。仅在会话数、首尾和日期顺序核对通过时绘图。
  可从报告收藏或修改并复跑。收藏和访问位置保存在本机浏览器，移除收藏不影响原报告。
- Ctrl+K 按名称查找页面或“新建回测”，方向键选择，回车打开。新建只进入配置。
  Ctrl+Shift+L 切换侧栏，按 ? 查看帮助，Esc 逐层退出。输入和中文组词时优先处理文本。
- 系统连接与任务进度分开查看。顶栏在有未结束任务时轮询，发布核对成功后才提供报告。
  顶栏查询最近十个任务，工作台另查完整分页历史。通知按实际查询结果去重，点开可回到对应报告或任务。
  另可查看本次会话最近二十条轻提示。标为已读不改变任务状态。
- 数据页可按 `/data?tab=overview|instruments|quality|maintenance` 进入概览、标的管理、
  质量检查或数据维护。全库统计不能证明单个标的连续。数据维护可只读查看已提交的导入批次。
  详见[工作台验收记录](docs/design/2026-12-28-newone-workbench.md)。

**行情与图表研究（[#155](https://github.com/plake113/vnpy-web/issues/155)）**

- 右栏可在自选、最近、全部之间切换。名称、代码或完整键可与市场、品种组合筛选。
  “全部”限已发布目录，目录不可用时也可手填完整键和日期。自选分组可改名、拖动或按箭头排序。
- 在图上滚轮缩放、拖动平移，双击主图放大或还原，双击价格轴自动缩放。左右逐根查看，
  上下切标的，直接键入代码搜索，Esc 逐层退出。默认显示 MA 5/10/20/60 和成交量，
  可在技术指标中启用 EMA、BOLL、MACD、RSI、KDJ 并调整样式。窗口不足时留空。
- 展开画线工具添加水平线、趋势线、矩形或文字。浏览器按标的和周期分别保存观察位置与标注。
  临时测量和研究选区可分别清除。选区进入数据检查保留周期与首尾日，返回后继续看原图。
  进入回测只带标的和日期，分钟选区也按日线执行。未选区时需自行确认日期，均不自动提交。
- 图表提示缺口时，点“核查来源”可核对当日原始记录。质量检查支持按标的分别重试，分列数据质量与日线回测条件。
  来源待核实时仍可看已读行情。详见[行情与核查验收记录](docs/design/2026-12-28-newone-market.md)。

**数据覆盖与质量检查（[#156](https://github.com/plake113/vnpy-web/issues/156)）**

- 概览列最近三条已提交导入，数据维护可翻页。点“检查该范围”按原周期和实际收盘首尾日核查。
  查看维护建议后，点“返回并重查”重新读取问题区间。补采、导入与合并由操作人通过 CLI 处理。
- 标的管理可用检查状态和市场、品种、周期组合筛选。状态只对应当前目录会话中该标的最近检查的
  周期和日期，离开目录后不保存。切回窗口后已关闭的检查标为过期，打开的检查会重新读取。
- 回测配置点“核查数据”，失败或中断任务点“核查原区间”。关闭核查抽屉即可继续编辑或查看原诊断。
  日线数据可用仍需通过实际执行时的校验。任务发布待核对时可编辑和保存草稿，暂停新提交，
  由服务端确认原任务终态。详见[数据页验收记录](docs/design/2026-12-29-newone-data.md)。

**策略版本与参数方案（[#157](https://github.com/plake113/vnpy-web/issues/157)）**

- 在 `/strategies` 按用途和周期筛选，选定策略与版本。双均线多头与链路验证策略的版本 1
  有规则和流程示意。未核对的版本会提示暂无说明。示例需主动载入。
- 在“参数配置”填写数值，点“参数方案 → 新建方案”复制参数，填写同一版本内唯一的名称和可选备注。
  载入时会重查策略声明。编辑或删除原方案不会改变已载入的副本、草稿或报告。
  方案只存当前浏览器，存储不可用时仅本次页面会话有效。观察窗口单独填写。
- 在“配置回测”补齐交易条件，预检后核对实际窗口。双均线 5/20 需要至少 21 根，10/30 需要 31 根。
  保存方案不会提交任务。
- “历史回测”先列该版本最近五份报告，展开后可跨页勾选两份对比。从报告点“此版本历史”
  也可找到已下架版本。旧版本复跑须明确重选，重新填写参数和观察窗口并通过预检。
  详见[策略页验收记录](docs/design/2026-12-29-newone-strategies.md)。

**回测中心（[信息架构与研究对象 · #150](https://github.com/plake113/vnpy-web/issues/150)）**

查询历史时启动后端，将 `BACKTEST_RESULT_ROOT` 指向已发布结果包的上级目录。可保持
`BACKTEST_TASKS_ENABLED=false`。任务与报告可以分别访问，策略目录和配置预检在只读模式下也可使用。

| 入口 | 用法 |
| --- | --- |
| `/backtests` | 默认按创建时间倒序展示回测报告，每页 10 条，展开首份报告的参数、收益、回撤和净值预览。可按策略标识、版本、标的和创建日期组合筛选。日期按北京时间含首尾两天，与申请区间和实际交易会话分开。 |
| `/backtests?tab=tasks` | 按状态、策略和标的筛选任务。点“详情”按 `task_id` 查看原请求、阶段、进度、时间与失败原因。初次提交请求编号和当前查询编号分开显示。 |
| `/backtests?tab=drafts` | 保存、重新编辑或删除当前浏览器的完整或部分配置。草稿与未保存编辑的恢复副本分开存放，不生成任务或报告。 |
| `/backtests/reports/<run_id>` | 查看六项核心指标、短样本提示、实际配置和旧包缺失说明。锁定权益图日期后查看当日账户、持仓、执行事件及平仓交易。“绩效分析”展示月度收益，空格表示没有观测。 |
| `/backtests/compare?base_run_id=…&candidate_run_id=…` | 按勾选顺序核对 A、B 的条件与参数，可交换两侧。查看服务端给出的差值、按实际日期对齐的曲线和首次执行差异，点击已有事件定位到账本后可返回对比。 |

只有状态为 `succeeded` 且返回 `run_id` 的任务提供报告链接。结果包被移走、损坏或版本不支持时，
可返回原任务查看当时的成功记录。命令行报告不需要任务记录。任务查询失败时仍可直接访问报告。
列表只展示摘要已有的数字，详情区分真实零值、无定义原因和未记录项。复制诊断只包含错误码、时间及请求编号。

**系统设置、通知与异常恢复（[#160](https://github.com/plake113/vnpy-web/issues/160)）**

- 侧栏底部打开“系统设置”。在“工作区”选择工作台、行情或上次页面，也可关闭侧栏记忆。
  启动偏好只在打开首页时生效。直接链接优先，报告保留运行标识，对比保留 A、B 顺序。
  “图表”与行情页的“图表设置”共用默认周期、网格、十字光标和涨跌色。
- 偏好仅保存在当前浏览器。保存失败时有常驻提示。确认恢复默认会重置显示、布局、启动和通知偏好，
  保留自选、标注、收藏、参数方案、草稿、通知和历史结果。
- 通知中心倒序保留最近 100 条。可筛选未读、单条或全部标为已读。完成事件打开报告，任务异常打开详情，
  行情异常前往数据页，连接异常打开系统状态。关闭分类保留历史，关闭页面后不推送。
- 系统状态分列服务版本、数据库就绪、最近行情、写入条件、名额和任务，附检查时间。
  只凭实际提交反馈说明当时的写入条件。名额占用不代表服务故障，重新检查不会提交任务。
- 报告列表、任务记录和数据概览可单独刷新。同一查询刷新失败时仍可查看上次成功的内容和时间，
  点“重试”只重查对应区域。可复制脱敏诊断。[只读与可执行验收](docs/design/2026-12-30-newone-settings.md)

**报告下钻与交易复盘（[#159](https://github.com/plake113/vnpy-web/issues/159)）**

- 在总览中分别点盯市净值、已实现权益的最大回撤幅度、最大回撤金额或最长回撤期，核对峰值、
  谷底和恢复日。期末仍未恢复会明确标出。“复位”恢复两条曲线和完整日期范围。
- 在绩效分析中点有观测值的月份，查看实际会话范围、分笔盈亏、盈利贡献和日收益分布。
  “查看当月账本”带入月份，“清除月份”恢复全部明细。全报告指标及年度拆分始终保留原范围。
- 在交易复盘点“图上查看”，再点日线标记或带执行序号的按钮返回原记录。可单独切换开平仓、
  持仓区间、止损与更新、分笔盈亏连线和适用均线。未平仓部分只显示已观测的持仓。
- 独立只读接口 `GET /api/v1/backtests/{run_id}/replay` 核验并返回同一份日线。
  快照不同或无法核实时只按日期关联，不能从成交推断信号。行情不可用时仍可查看权益和四类账本。
  修复行情后点“重试行情”或“重新核验”。[验收记录与口径](docs/design/2026-12-30-newone-reports.md)

**提交、跟踪与取消（[#158](https://github.com/plake113/vnpy-web/issues/158)）**

- 新建时会带入当前浏览器上次确认受理的资金和利率。费用和滑点按完整标的代码（含 MIC）记忆。
  切换标的后重新填写最小交易单位，价格变动重置为自动解析。显式值优先，草稿和复跑保留原配置，
  旧报告缺失项需自行补齐。输入旁显示来源。
- 只读、任务存储不可用或结果根不可写时可保留草稿。名额被占时，点“查看占用任务”核对详情，
  点“返回配置”保留原输入并重新预检。名额释放不会自动提交。系统状态中的上次反馈仅作参考。
- 从顶栏或任务记录打开详情。仅当服务端允许时可点“取消任务”，确认后才发送。未启动的任务可立即取消，
  运行中的任务须等清理结束才释放名额。关闭详情不会取消任务。会话进度满格仍可能在打包或发布。
- “提交待确认”可按原配置和原提交键核对。“发布待核对”须等待服务端核对同一任务，
  期间暂停新提交。只有成功且有运行标识时才可从该任务进入报告。
  详见[回测中心与任务生命周期验收记录](docs/design/2026-12-29-newone-backtests.md)。

**从配置到复盘（[#151](https://github.com/plake113/vnpy-web/issues/151)）**

1. 在工作台或回测中心点“新建回测”。也可从行情或数据页带入标的和交易日期，或在策略目录选择
   具体版本、填写参数或主动载入示例。回测使用日线，日期含首尾两天。抽屉内可核对逐日覆盖与批次归属。
2. 填完五组配置后自动预检，也可点“预检配置”。观察窗口以服务端要求为准，双均线 5/20
   最少需要 21 根。自动价格变动在预检摘要中为 `null`，提交时省略该字段。行情完整性、归属、
   日历与元数据留待运行时验证。修改配置后需重新通过预检。
3. 要实际执行，请按下方显式写入部署配置可写结果根和只读行情，准备好合约元数据。
   点“核对并运行”查看本次规范化请求，点“确认运行”才会提交。受理后按任务标识跟踪，
   离开页面不会取消执行。若显示“提交待确认”，可刷新后点“按原意图核对”找回同一任务。
   浏览器会在发送前保存原配置和提交键，保存失败时不会发送。待确认期间请保留当前站点数据。
4. 在终态任务或独立报告点“修改并复跑”。任务沿用原请求，报告带入已记录的实际规格，
   旧包缺项需手动补齐。再次确认会创建独立提交，只保留直接来源。完成后按顺序选两份报告对比。

多个标签页可独立编辑同一草稿。刷新后优先显示本页的恢复副本，也可按名称、标的和时间选择其他副本。
遇到已有编辑时，可选“保留副本并继续”。若原草稿已在其他标签页更新，可将当前内容“另存为新草稿”。
其他配置的提交待确认时，当前编辑仍可保存，暂停新提交。按原意图核对成功后保留本页未提交的配置。

在 `frontend/` 运行 `npm test` 可检查主导航、草稿、精度、幂等恢复、明细分页、报告关联与对比。
实际请求与浏览器验收见[研究流程验收记录](docs/design/2026-12-27-newone-workflow.md)。

### Docker Compose

默认只读部署（与原部署一致）：任务写入关闭，行情卷与结果卷均只读。

```bash
cp .env.example .env
docker compose up --build
```

显式写入部署：开启回测任务工作流时，仅结果卷可写（任务隐藏状态文件 `.backtest-tasks.json`
与新结果包写入其中），行情卷保持只读。

```bash
cp .env.example .env
docker compose -f docker-compose.yml -f docker-compose.tasks.yml up --build
```

| 配置 | 行情卷 | 结果卷 | `BACKTEST_TASKS_ENABLED` |
| --- | --- | --- | --- |
| 默认只读（`docker-compose.yml`） | 只读 `:ro` | 只读 `:ro` | 未设置（默认 `false`，提交返回 503） |
| 显式写入（叠加 `docker-compose.tasks.yml`） | 只读 `:ro` | 可写 `:rw` | `true` |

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
| `BACKTEST_RESULT_ROOT` | 未配置 | 已发布回测结果包根目录；只读结果 API 从这里按 `run_id` 发现结果包，未配置或不可用时接口返回 503；默认部署以只读卷提供结果包、不写入不迁移；显式开启 `BACKTEST_TASKS_ENABLED` 后仅结果卷需可写，用于保存隐藏任务状态与新结果包，既有结果包仍不被改写，行情卷始终保持只读 |
| `BACKTEST_TASKS_ENABLED` | `false` | 回测任务工作流写入开关；默认关闭时 `POST /api/v1/backtest-tasks` 与任务取消入口返回 503；开启后要求 `BACKTEST_RESULT_ROOT` 存在且可写，任务状态记录保存于其隐藏文件 `.backtest-tasks.json`，应用生命周期启动单线程后台执行器执行计算与原子发布并核对唯一完整结果包；忙时返回 409 与活动任务标识且不排队、不自动补跑，独立结果根互不占位，CLI / 实验命令不参与 API 调度；无法确认发布时任务保留 `publishing` / `recovery_required` 且不暴露运行标识，新提交返回 503 待恢复核对；正常停服先停止受理新任务，未开始 / 计算中任务按取消规则收尾，已进入发布的任务等待完成并保留已有结果包，退出后释放线程、会话、行情资源与执行名额；原只读结果查询不受影响 |
| `PERSISTENCE_FAILURE_FILE` | `data/trading_persistence_failures.json` | 交易持久化失败事件保留文件（本地 JSON，与主库独立） |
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

## 交易持久化失败处理

交易控制事件（委托 / 成交 / 持仓 / 账户 / 合约 / 报价）由事件总线订阅者批量写入
PostgreSQL。瞬时故障在原批次内有界重试（最多 3 次尝试、每次独立会话并回滚失败事务）；
确定的数据错误按顺序二分隔离坏事件；提交调用抛错但结果未知时先读回核对，无法核对则
不盲目重试。未提交或结果未知的事件写入与主库独立的本地失败文件（默认
`data/trading_persistence_failures.json`，可用 `PERSISTENCE_FAILURE_FILE` 指定），
整份原子替换、按事件标识去重。普通日志只输出脱敏摘要，不记录完整事件载荷。

`flush()` / `stop()` 在存在未解决失败时抛出 `PersistenceError`（含事件顺序、主题、
业务键、类别、尝试次数与是否已保留），队列排空不会吞掉错误；`stop()` 即使报告失败
也会完成退订与后台任务清理。

失败文件通过 `FailureStore` / `PersistenceService` 查看、重放与确认：

```python
import asyncio

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.core.events import EventBus
from app.services.trading.persistence import PersistenceService

service = PersistenceService(
    EventBus(),
    SessionLocal,
    failure_path=get_settings().persistence_failure_file,
)

records = service.load_failures()          # 按原始事件顺序列出
result = asyncio.run(service.replay_failures())
print(result.replayed, result.manual_review, result.failed)

# 人工核对某条记录后确认处理（从失败文件与未解决摘要中移除）
asyncio.run(service.confirm_failure(records[0].failure_id))
```

处理约定：

- **自动重放成功**：成交按 `trade_key` 核对与去重；快照在库中不存在则写入，
  已存在且相同视为已生效；回放按原始顺序执行，本轮已写入的同键更早记录可被更高顺序
  的记录覆盖。确认成功后记录从失败文件移除，`replay_failures().replayed` 列出。
- **需要人工核对**：`manual_review` 表示快照业务键在库中已存在且值与失败记录不同，
  无法证明失败记录比库内状态更新，禁止盲目覆盖。核对网关 / 源端最新状态后：
  若库内已是最新，调用 `confirm_failure(failure_id)`；若失败记录应生效，按正常写路径
  补写后确认。损坏或不支持的载荷也进入人工核对。
- **重放失败**：`failed` 表示写库仍失败，记录保留且尝试次数递增，主库恢复后可再次重放。
- **保留文件写入失败**：`PersistenceError` 中对应失败项 `preserved=False`（在 `stop()`
  的错误里也可看到），日志记录“保留文件写入失败”，不会静默返回成功。请先修复磁盘 /
  权限，再从数据源或事件来源重新获取该批事件并补写；进程退出前未落盘的载荷只在日志
  摘要中保留定位信息（顺序、主题、业务键）。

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

# 1) CSV：零依赖，先把管道跑通；来源标签与无复权声明必须由操作者显式提供（无默认值）
python -m app.cli.market_history import-csv --file data/rb2410_1m.csv \
    --symbol rb2410 --exchange XSGE --interval 1m \
    --source-label '<operator_source_label>' \
    --no-adjustment-declaration none

# 2) 网络数据源：按区间同步（delta 按 key 幂等，重拉安全）
python -m app.cli.market_history sync --source tushare \
    --symbols rb2410 --exchange XSGE --interval 1m --start 2025-01-01

# 3) 同理可换 --source xt
```

约定：

- **适配器返回结构化证据，写入前严格校验无复权**：`query_bar_history` 返回
  `BarHistoryResult`（bars + 来源 / 来源标签 / 复权模式 / 证据类型 / 实际调用参数）；
  XT 显式传 `dividend_type="none"`，TuShare 每页 / 每次重试显式传 `adj=None`，CSV 仅接受
  操作者声明的 `--no-adjustment-declaration none`（证据类型 `operator_assertion`，与
  `provider_parameter` 分开报告）。缺失、冲突、未知、已复权、行级标的 / 周期不匹配都在
  写入前拒绝；空结果不产生批次；`ingest_bars` 一次非空调用对应一个批次，`sync_bars`
  每个标的各一个批次；公开 K 线写入口都显式接受归属，不根据数据源名称推断参数；
- **周期只有 1m / d**：小时线由 1m 聚合得到，入库链路不生成；`--interval 1h` 会被拒绝；
- **所有 K 线时间戳都是收盘时刻**（与策略契约 `Bar.ts` 一致，UTC aware 输出）；
  CSV 的 `datetime` 直接按收盘时刻解释，日线需写完整时刻（例如 `15:00:00`）；
  TuShare / XT 的分钟源时间原样保留，不再回退 1 分钟；日线只给交易日日期的，由适配器补成
  交易所本地 `15:00`（当前 A 股为 `07:00 UTC`）；
- 适配器输出带时区的时间（默认 `Asia/Shanghai`），落盘统一转成 **UTC**（naive UTC 墙钟），
  delta 按收盘时刻的 UTC 日期分区；
- **按 `(mic, symbol, ts)` 增量更新**：增量区按周期与 UTC 日期分区，同一分区内
  upsert；同一天重导 / 局部补采只覆盖同名键（其他标的、其他分钟、其他 MIC 保持不变），
  同一批内重复键以最后一条为准；同一批新值与新的 `ingest_batch_id` 一起覆盖，未涉及的
  行原归属不变，派生布局原样复制；写入先落临时文件、校验后原子替换分区文件（跨日期写入
  作为一个批次事务：全部临时分区 / 校验 / pending 记录就绪后发布，全部就绪才提交账本，
  中途失败回滚旧分区，重试使用新批次 ID），替换成功后才清理旧版 `part-<uuid>.parquet`；
- `sync` 不再有「按已入库水位续跑」：水位原来存在 PostgreSQL 概览查询里，行情链路离开 PG
  后没有这个便宜入口；delta 按 key 幂等，重拉整段是安全的；
- Tick（`--kind tick`）落盘尚未实现，会明确报错，不会写进半成品结构；
- 未走完的当日日线会被过滤，集合竞价会合并进开盘第一根（XT / 通达信）。

## 行情库（Parquet + DuckDB）

行情读取不经过 PostgreSQL：`MarketStore`（`app/services/market_store.py`）是**唯一入口**，
DuckDB 是进程内库（不需要部署服务），读写 Parquet、写 delta、按月合并。
`/api/v1/market/bars` 与 `/api/v1/market/overview` 都从这里取数。

`GET /api/v1/market/instruments` 按 MIC、代码升序分页，支持组合条件 `code`（含点时匹配完整键）、
`name`、`market`（MIC）、`product`（资产大类或细分品种）、`interval`（`d` / `1m`）。
范围为已发布日线和分钟线主布局的并集（`scope=published_ts_major`），排除未合并增量和查询副本。
按实际行数和首末收盘时刻统计各周期，首次查询需扫描主布局，进程内按文件身份、大小和修改时间
复用汇总。已知月份缺失时返回 503。主数据取在市记录，若只有历史行取最新登记的一条。
主数据连接不可用时响应中 `metadata_available=false`，仍能按完整键核对覆盖，不推断名称或规格。

`GET /api/v1/market/inspection` 接受 `instrument_key`、`interval`（`d` / `1m`）、`start_date`
和 `end_date`（北京时间自然日，YYYY-MM-DD，含首尾，最多 36601 天）。返回逐日预期与实际、
异常、批次、不复权证据 `evidence`、质量 `quality` 和日线回测条件 `backtest`。
分钟预期缺少同日参考时段依据时为未知。图表用 `bars_checksum` 核对量价与时刻，
重查时用 `version` 识别区间数据、日历或归属变化。参数错误返回 422，行情不可读返回 503。
批次账本读取失败时保留可读行情，返回 `evidence=error`、`version=null`。

`GET /api/v1/market/maintenance` 按记账时间倒序分页（`page`、`page_size`），只列已提交导入批次。
与区间核查共用批次摘要。操作 `operation` 按账本入口区分 `import_csv`、`sync`、`ingest`、
`unknown`。`actual_start` 与 `actual_end` 是整批实际收盘边界，`written_rows` 是当时写入根数，
`matched_rows` 仅在区间核查时返回命中数。批次记录不能证明当前仍有同样数量或已经合并。
Web 查询以 `recover=False` 打开行情库，初始化时如有待恢复事务则返回 503，不执行修复。

```text
{MARKET_ROOT}（默认 D:/data/market，环境变量 MARKET_ROOT）
├── 1m/ts_major/year=YYYY/month=MM/data.parquet   # 分钟线：带 mic 列，文件内按 (ts, symbol)
├── 1m/symbol_year/year=YYYY/bucket=XX/data.parquet # 分钟线第二份：文件内按 (symbol, ts)，桶键=代码前两位
├── 1m/_delta/date=YYYY-MM-DD/data.parquet        # 增量区（按 key upsert；兼容旧 part-<uuid>.parquet）
├── d/ts_major/data.parquet                       # 日线单文件：ts = 交易日收盘（上海 15:00 = 07:00 UTC）
├── d/_delta/date=YYYY-MM-DD/data.parquet
├── _meta/ingest_ledger/records-YYYY-MM.jsonl   # 批次账本（按月追加、不可变；UTC 记账月）
├── _meta/ingest_ledger/index-YYYY-MM.jsonl     # 可重建的批次 ID → 记录位置索引
├── _meta/ingest_txn/                           # 跨日期写入的 pending 事务与旧分区备份
└── _meta/{schema.json, symbol_layout.json, month=YYYY-MM.json, symbols.json} # 结构说明、分桶版本状态、行数与首末收盘时刻
```

当前结构是 **`schema_version: 3`**：所有 `ts` 都是 UTC **收盘时刻**（naive UTC 墙钟存储，
`MarketStore` 边界转 aware UTC 返回）；分钟 / 日线末尾追加可空 `ingest_batch_id`。新写入的
每一行都带非空批次 ID，并与 `_meta/ingest_ledger` 中已提交的批次记录（来源、入口、周期、
标的、请求 / 实际窗口、去重前后行数、复权模式、证据类型与参数、记录时间、证据 / 内容摘要）
对应；记录不可变、按 UTC 记账月分段，查询走可重建索引，索引损坏 / 尾行异常可在打开或追加
前修复。旧行（含 v2 迁移行）`ingest_batch_id = NULL`，只有离线迁移路径会写 `NULL`，回测
严格拒绝；运行时拒绝 v2 目录，不混用版本。

旧行情库 v1 → v2 的一次性迁移（先完整备份 SHA-256 对账，再逐文件原地 `os.replace`，支持
断点续跑与全量逐行验证）：

```bash
cd backend
python scripts/migrate_market_time.py prepare  --backup-root D:/data/market.v1-backup-20261218
python scripts/migrate_market_time.py apply    --backup-root D:/data/market.v1-backup-20261218 --jobs 3
python scripts/migrate_market_time.py finalize --backup-root D:/data/market.v1-backup-20261218
python scripts/migrate_market_time.py verify   --backup-root D:/data/market.v1-backup-20261218 --jobs 3
```

迁移只做 `1m` 两份布局 + 日线 + 两类 `_delta` 的时间平移和 `_meta` 重建；详见
[ADR-0004](docs/adr/0004-行情库ts统一为收盘时刻.md)。备份目录不自动删除，验收后再由维护者决定。

v2 → v3 的离线迁移工具只写独立目标目录，源目录只读、拒绝原地覆盖，先盘点容量 / 备份恢复点，
旧行与未合并 delta 写 `NULL` 并保留，重建分钟分桶，逐列 / 键集 / OHLCVA 验证通过后才发布
`_meta/migration_v3.json` 的 `complete` 标记；中断或校验失败不产生正式 v3：

```bash
cd backend
python scripts/migrate_market_attribution.py inventory --source '<v2_source>' --target '<v3_target>'
python scripts/migrate_market_attribution.py migrate   --source '<v2_source>' --target '<v3_target>'
python scripts/migrate_market_attribution.py verify    --source '<v2_source>' --target '<v3_target>'
```

**真实库尚未迁移 / 切换**：真实迁移与 rollout 必须先等 #69 完成盘点与方案、获得维护者
明确批准，再在独立目录用有代表性的日线 / 分钟数据试点并确认常用回测区间、容量与回滚，
详见 [ADR-0006](docs/adr/0006-行情批次归属与无复权证据.md) 与
[隔离演练记录](docs/data-quality/2026-12-22-归属迁移隔离演练记录.md)。旧行缺失归属时回测严格
拒绝，不得用迁移或放宽校验绕过。

只读复权核查（#69）：`python scripts/audit_market_adjustment.py` 默认读取
`Settings.market_root`，可重复传 `--results-root` 检索已发布 manifest；只读 `_meta`、
Parquet footer 与必要的内存 DuckDB 查询，不运行 merge / 重建 / 迁移，也不写回旧行或结果包。
`--metadata-only` 跳过内容扫描；未检索到的结果包不能推断为没有影响。本次盘点受限说明与
分批补采 / 回滚方案见
[复权只读核查与补采方案](docs/data-quality/2026-12-22-复权只读核查与补采方案.md)。

**为什么两份布局**：同一份文件不可能同时对「按时间的横截面」和「按标的的时序」都快。
`ts_major` 文件内按 `(ts, symbol)` 排，单日横截面只扫 5/10,140 个 row group（0.14 秒），
但单标的 20 年要扫全部 273 个文件（11 秒）；`symbol_year` 按 `(symbol, ts)` 排，单标的
查询只扫 1 个 row group，实测 **20 年 0.13 秒**。`MarketStore.bars` 按查询跨度自动选：
≤3 个月走 `ts_major`（最近 240 根约 0.1 秒），更长优先 `symbol_year`。

**双布局的新鲜度契约**：`ts_major` 是唯一权威布局，`symbol_year` 只是可重建的查询副本。
`_meta/symbol_layout.json` 按年份记录分桶状态（`valid` / `invalid`）、主布局版本
（`main_version`）、构建时的源版本（`source_version`）与构建月份清单。`merge` 在发布
月文件前先把受影响年份持久化标为 `invalid`（进程重启仍然生效）；读查询只有在该请求
涉及的**全部年份**都有效、源版本与主布局一致、月份覆盖完整且桶文件齐全时才走分桶，
否则整个请求回退 `ts_major`。若主布局缺少已知应存在的月份文件（`_meta/month=*.json`
或布局状态记录过），则显式报错，不会静默返回半份数据。旧库没有版本状态时先走主布局；
升级后运行一次重建脚本即可生成初始有效状态并启用分桶。

重建第二份布局：`python scripts/build_symbol_layout.py --jobs 3`（先按月分桶到暂存区并
写逐月清单，再按年校验列 / 行数 / 键与行情值后合并；2026-12-13 实测全量约 55 分钟 +
45 分钟合并，产物约 46.7 GB）。重建在写锁内复核源版本与月份清单、先标 `invalid` 再
发布、全部成功后才标 `valid`；缺月、暂存版本过期、校验失败或构建期间又发生合并都会
跳过启用，保持回退安全。`--month` 只生成单个暂存月，年份覆盖不完整时不会启用。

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
  合并只消费已提交版本，保留每行 `ingest_batch_id`，并在动盘前处理遗留 pending 事务；
  合并**不自动刷新 `_meta`**（重算走 `python scripts/build_meta.py`，几秒），
  也不删 delta 文件（合并幂等，保留便于追溯）；
- **查询超时 5 秒**（`MarketStore(timeout_s=...)`）：超时用 `conn.interrupt()` 中断，
  API 返回 503 `MARKET_QUERY_TIMEOUT`；全历史单标的查询属于研究侧负载，不适合走这个接口；
- **溢写目录**在系统临时目录（`%TEMP%/vnpy-market-duckdb`），不写数据集、也不写仓库；
  超出 `memory_limit`（默认 2 GB）的大查询才会用到它；
- **概览来自 `_meta`**：`month=YYYY-MM.json` 是数据集生成时写好的统计，日线概览用
  Parquet 元数据现算（`d` 没有月份文件）。

## 回测 V2（真实日线 + 文件结果包 + CLI）

回测 V2 是当前唯一的回测实现，直接在 v1 领域实现上原地升级，不保留并行 v1 引擎或兼容开关。
首版交付的是**单标的日线**：真实日线从 `MarketStore` 读取，以 `000300.XSHG` 日线作为参考
交易日历校验请求区间和候选品种逐会话完整性；同时从同一次读取取得行级归属，在策略调用与
结果发布前批量查询批次账本，校验全部候选日线（含 lookback）的批次 ID、已提交、完整性、
标的、周期、实际范围与无复权模式；任一缺失 / `NULL` / 未知 / 已复权 / 断链 / 未提交 / 篡改 /
不一致都拒绝整次运行并报告标的、日期范围与原因，不跳过、不截断、不换源、不补标签；跨来源
但各自合格可以通过；交易规格由 `instruments` 元数据与显式参数组装（缺失即报错，不默认
手数、费用、滑点或最小变动）；可交易性只显式使用 `AlwaysTradable`
overlay，真实停牌、涨跌停、T+1 等规则尚未验证。

完整契约、事件顺序、结果 schema 与 A–E 全部指标公式见
[回测 V2 设计与指标口径](docs/design/2026-12-21-回测V2设计与指标口径.md)，
#35 的逐项覆盖与验收证据见
[回测 V2 全量验收与覆盖矩阵](docs/design/2026-12-21-回测V2全量验收与覆盖矩阵.md)，
P0 双均线对照实验与 P0-A–P0-G 回归证据见
[策略研究与回测对比 P0 验收记录](docs/design/2026-12-22-策略研究与回测对比P0验收记录.md)，
P1 只读结果 API 与 P2 参数搜索 / 样本外验证的复现步骤、预期与实测见
[策略研究与回测对比 P1/P2 全量验收记录](docs/design/2026-12-22-策略研究与回测对比全量验收记录.md)，
回测工作流 HTTP API（策略目录、预检、任务提交 / 取消 / 恢复与复跑）验收见
[回测工作流验收记录](docs/design/2026-12-23-回测工作流验收记录.md)，
取舍见 [ADR-0005](docs/adr/0005-回测V2首交付文件结果包与CLI.md)、
[ADR-0007](docs/adr/0007-结果包schema-v3与历史兼容.md)，术语见 [GLOSSARY.md](GLOSSARY.md)。

### 前置条件

- 行情库为 `schema_version: 3`，含目标标的的 `d` 日线与行级归属（非 `NULL` 且账本已提交），
  以及参考日历标的 `000300.XSHG` 日线（默认 `MARKET_ROOT`，可用 `--market-root` 覆盖）；
  旧 v2 目录或迁移后仍为 `NULL` 的旧行会被拒绝；
- 目标标的区间两端是参考日历会话（`Asia/Shanghai` 本地日期、两端包含），区间内该标的自首个
  有效会话起到区间末逐会话有且仅有一根日线；平台不补行、不换标的、不做标的筛选；
- 后端数据库可连接以读取 `instruments` 元数据（`tick_size` / `lot_size` / `currency`）；
  无法映射币种时 manifest 记 `null` 与原因。

### 运行与查看

```bash
cd backend

# 真实日线运行：以下占位符全部由维护者按本次研究显式提供，平台没有内置标的、区间或默认数值
python -m app.cli.backtest run \
    --instrument-key '<instrument_key>' \
    --start-date '<YYYY-MM-DD>' --end-date '<YYYY-MM-DD>' \
    --initial-capital '<positive_decimal>' \
    --lookback-bars '<positive_integer>' \
    --risk-free-rate-annual '<non_negative_decimal>' \
    --min-trade-unit '<positive_integer>' \
    --slippage '<non_negative_decimal>' \
    --fee-per-unit '<non_negative_decimal>' \
    --strategy-id '<registered_strategy_id>' --strategy-version '<version>' \
    --strategy-param '<name>=<value>' \
    --output-root '<output_root>'

# 只读查看已发布结果（不访问行情库，不重算指标）
python -m app.cli.backtest show '<result_directory>'

# 离线列出本地已登记的显式策略与参数要求（不访问数据库 / 行情库）
python -m app.cli.backtest strategies

# 离线对比两个已发布结果包（只读，不访问行情库/数据库，不重跑策略）
python -m app.cli.backtest compare '<base_result_directory>' '<candidate_result_directory>'

# 执行前实验预览：显式给出策略版本、有限参数候选、固定运行条件、两个区间、指标与排序方向
python -m app.cli.backtest experiment preview \
    --strategy-id '<registered_strategy_id>' --strategy-version '<version>' \
    --strategy-param-candidates '<name>=<v1>,<v2>' \
    --instrument-key '<instrument_key>' \
    --initial-capital '<positive_decimal>' \
    --lookback-bars '<positive_integer>' \
    --risk-free-rate-annual '<non_negative_decimal>' \
    --min-trade-unit '<positive_integer>' \
    --slippage '<non_negative_decimal>' \
    --fee-per-unit '<non_negative_decimal>' \
    --in-sample-start '<YYYY-MM-DD>' --in-sample-end '<YYYY-MM-DD>' \
    --out-of-sample-start '<YYYY-MM-DD>' --out-of-sample-end '<YYYY-MM-DD>' \
    --target-metric '<metric_id>' --sort-direction '<asc|desc>' \
    --experiment-root '<experiment_root>'

# 样本内批量执行：按已发布预览记录的稳定顺序运行有效组合并发布结果包与运行记录
python -m app.cli.backtest experiment run \
    --experiment-id '<preview_experiment_id>' \
    --experiment-root '<experiment_root>' \
    --output-root '<output_root>'

# 样本内指标排序：只读核对已发布结果包的快照与固定运行条件并按指标稳定排序
python -m app.cli.backtest experiment rank \
    --experiment-run-id '<experiment_run_id>' \
    --experiment-root '<experiment_root>' \
    --output-root '<output_root>'

# 候选参数选择与冻结：基于已发布样本内运行记录显式选择一组合格候选并保存依据
python -m app.cli.backtest experiment freeze \
    --experiment-run-id '<experiment_run_id>' \
    --combination-ordinal '<positive_integer>' \
    --selection-rationale '<non_empty_text>' \
    --experiment-root '<experiment_root>' \
    --output-root '<output_root>'

# 只读查回已发布冻结记录（不访问行情库 / 数据库，不要求当前策略声明仍一致）
python -m app.cli.backtest experiment show-freeze \
    --freeze-id '<experiment_freeze_id>' \
    --experiment-root '<experiment_root>'

# 独立样本外回测：仅从有效冻结记录启动，独立账户与观察窗口，追加不可变样本外运行记录
python -m app.cli.backtest experiment run-out-of-sample \
    --freeze-id '<experiment_freeze_id>' \
    --experiment-root '<experiment_root>' \
    --output-root '<output_root>'

# 样本内与样本外分段报告：只读关联冻结依据、样本内选择与全部样本外验证尝试
python -m app.cli.backtest experiment report \
    --freeze-id '<experiment_freeze_id>' \
    --experiment-root '<experiment_root>' \
    --output-root '<output_root>'

# 失败重试：按阶段与原尝试定位最新失败尝试并追加独立不可变重试记录
# （样本内必须给 --combination-ordinal；样本外不接受该参数，且必须复用有效冻结记录）
python -m app.cli.backtest experiment retry \
    --stage '<in_sample|out_of_sample>' \
    --attempt-id '<experiment_run_id | out_of_sample_run_id | retry_id>' \
    [--combination-ordinal '<positive_integer>'] \
    --experiment-root '<experiment_root>' \
    --output-root '<output_root>'

# 只读重试历史：按阶段与原尝试展示完整重试链（不访问行情库 / 数据库 / 执行策略）
python -m app.cli.backtest experiment retry-history \
    --stage '<in_sample|out_of_sample>' \
    --attempt-id '<experiment_run_id | out_of_sample_run_id | retry_id>' \
    [--combination-ordinal '<positive_integer>'] \
    --experiment-root '<experiment_root>'

# 验证区间复用与调参追溯：只读按冻结标识、显式样本外区间或全部区间查询历史标记
# （不访问行情库 / 数据库 / 结果包 / 当前策略声明，不改写任何文件）
python -m app.cli.backtest experiment interval-history \
    --experiment-root '<experiment_root>' \
    [--freeze-id '<experiment_freeze_id>'] \
    [--out-of-sample-start '<YYYY-MM-DD>' \
     --out-of-sample-end '<YYYY-MM-DD>']
```

- `strategies` 只读本地显式登记表，按策略标识、版本稳定排序，打印用途、适用周期、
  最小滚动观察窗口、参数声明（参数名、类型、必填性、取值范围）与关联约束；不执行策略、
  不访问数据库或行情库、不产生任何结果文件。当前登记 `dual-ma-long` 版本 `1`（双均线
  多头研究示例：收盘快线上穿慢线且空仓时申请开多，持仓下穿慢线时按下一根开盘申请全量
  平仓，空仓下穿不卖空、持仓不加仓也不主动调止损，沿用分形与 ATR14 初始止损规则；必填
  整数参数 `fast_period` / `slow_period`，约束快周期严格小于慢周期，所需最小滚动观察
  窗口为 `slow_period + 1`）与 `smoke-long` 版本 `1`（明确标注“链路验证”
  且专属参数为空）。只允许显式登记的本地策略，用户不能指定任意模块路径或提交代码。
- `run` 从本地显式策略登记表解析策略实例、标识与版本。用 `--strategy-id` 与
  `--strategy-version` 同时指定已登记策略（如 `smoke-long` / `1`），并用可重复的
  `--strategy-param NAME=VALUE` 传策略专属参数；两项完全省略且未给参数时继续运行默认
  `smoke-long` 版本 `1`（摘要显示“链路验证”），与显式选择该版本执行行为一致。
  只给标识、只给版本、只给参数、未知策略或版本均在读行情前失败、非零退出、不回退到
  其他版本且不发布结果。
- 策略专属参数按所选策略版本的声明校验：缺项、未知项、重复键、类型错误（含布尔值
  冒充整数）、非有限十进制、越界值以及跨参数关联约束冲突（如快周期不小于慢周期）均
  定位到字段并明确失败，在读行情前非零退出且不发布任何结果。资金、交易规格、观察
  窗口、日期、策略身份与风险常量等环境运行条件字段为保留名，不能声明为策略专属参数
  或通过策略参数覆盖；合法参数按实际值传给策略并记入 v3 结果包
  `manifest.strategy.parameters`，仅改变参数值不提升策略版本。
- 策略描述符声明的 `minimum_lookback_bars` 是策略要求的最小滚动观察窗口；声明参数相关
  最小窗口的策略（如 `dual-ma-long`）按已校验参数计算最终窗口。`--lookback-bars` 小于
  它是配置错误（读行情前失败并说明），不等于运行初期可见数据不足时的正常预热等待。
- 单次日线运行的显式配置经共享校验入口统一核对策略身份、规范化参数与最小滚动观察窗口，
  后续单次运行服务与 `run` 遵循同一规则：`dual-ma-long` 的 5/20 与 10/20 都要求至少
  21 根日线，未知版本、参数冲突与过短窗口均在读行情前被拒。共享入口只接收完整显式配置，
  遗漏策略或版本不会回退到默认冒烟策略；命令行仍负责参数文本解析、默认 `smoke-long`
  选择与输出格式，原有错误提示、输出内容与退出行为保持兼容。
- `run` 与后续 API 等调用方共用服务层的单次运行与出包路径：`prepare_single_backtest`
  接收显式配置与可选的 `instruments` 元数据，在发布前返回完整 v3 六文件结果包，调用方
  可显式指定 `run_id` / `created_at`；`publish_prepared_single_backtest` 复用既有原子发布，
  写入或改名失败会清理临时目录，缺失行情归属则在运行阶段失败，结果根下不留下半包且已有
  结果不被覆盖。准备阶段只读、不写文件系统，命令行仍负责读取数据库元数据与摘要输出。
- `smoke-long` 只用于产生成交验证链路，**不是可盈利策略**；平台不预选代码、区间或参数。
- 上面命令中的占位符不是示例标的或推荐参数：标的、区间、初始资金、`lookback-bars`、
  无风险年利率（可显式填 `0`）、最小交易单位、滑点、每单位费用与输出根目录都由维护者运行时
  显式给出；平台没有隐藏默认值，也不提供标的筛选建议或固定区间。
- `--price-tick` 可省略，省略时从 `instruments.tick_size` 读取（并在 manifest 记录来源）；
  其余规格（`--min-trade-unit`、`--slippage`、`--fee-per-unit`）与 `--risk-free-rate-annual`
  均必须显式。
- 任一步失败返回非零退出码并打印可读错误，不留下最终结果目录或半成品。
- 结果发布到 `--output-root` 下唯一新目录（`YYYYMMDDTHHMMSSZ-<slug>-<hash8>[-attempt]`），
  先写隐藏临时目录再以不覆盖语义原子改名；已有结果永不覆盖。
- 成功摘要包含实际使用的策略（标识、版本、生效参数与用途；无专属参数时显示
  “无专属参数（空集合）”）、实际首末区间、初始/期末净值、交易/成交笔数、指标状态与结果目录路径。
- `compare` 先对两个已发布结果包做只读契约校验（损坏、缺文件、混合或未知版本明确失败且
  不改写任何文件），再逐项核对标的、请求区间与实际会话、行情快照、复权模式、初始资金与
  币种、滚动观察窗口、无风险利率、交易规格、风险常量、可交易性、引擎与口径版本；策略
  标识、版本与生效参数变化单列，不影响输入条件判定。全部输入条件一致且关键信息完整时
  标为 `可比较`；运行标识、创建时间与目录名不同不影响可比性。存在条件差异时标为
  `条件不同`，两侧原值逐项保留并给出原因；关键信息缺失（含旧 v1 / v2 未记录生效策略
  参数，显示“当时未记录”）时标为 `信息不足`。仅在全部条件一致、策略标识与版本一致且恰好
  一个既有参数取值变化时标为 `单参数对照：是`（参数新增或移除不算）。
- 对比并列展示六项核心指标的 A / B 原值与单位：总收益率（`nav_total_return`）、最大资产
  回撤率（`max_asset_drawdown_pct`，盯市净值曲线）、平仓交易数（`trade_count`，不是成交
  笔数）、胜率（`win_rate`）、盈亏比（`payoff_ratio`）与夏普比率（`sharpe`）。仅当对比
  状态为 `可比较` 且两侧均有定义时按 B 减 A 计算差值：总收益率、最大资产回撤率与胜率用
  `百分点`，平仓交易数用 `笔`，盈亏比与夏普比率用 `数值差`，全程用 `Decimal` 保持十进制
  精度。任一侧无定义或未记录时该项差值留空并列出具体原因，真实零值与无定义分开；短样本
  标记按 A / B 分别展示；条件不同或信息不足时保留两侧原值、差值留空并保留原因。对比始终
  只读离线，不重算指标、不判断优劣。
- 对比最后按会话时间与账本顺序核对两侧全部执行事件（含开仓、平仓、保护性止损、调止损、
  跳过、过期、批次已结束与整批拒绝等成交与非成交事件），逐项比较事件类型（`kind`）、
  仓位批次（`lot_id`）、价格（`price`）、数量（`qty`）、费用（`fee`）与原因（`reason`），
  不比较运行内序号 `seq`。以会话时间升序、会话内执行顺序对齐两侧事件序列（单侧缺少事件
  时不会导致后续事件错位），展示首次差异的会话、两侧原始记录与差异字段，或明确标注
  A / B 在该会话缺少对应事件；两侧序列完全一致时显示“未发现执行差异”。该结果只依据
  账本记录，不用成交时刻反推未记录信号、不作自动优劣判断，并保留此前的可比性提示；
  执行事件记录损坏（如缺少合法 `session_ts` 或 `seq`）时明确失败且不改写原文件。
- 回测 CLI、实验命令和后台回测任务只读打开行情库。若发现未决导入事务，先停止执行，
  保留事务日志、备份与分区，交由行情维护流程处理。没有未决日志时也不清理残留备份。
- `experiment preview` 是执行前实验预览，不执行策略、不产生回测结果。策略标识与版本
  必须同时显式给出（不预选版本），无参数策略无需候选声明；每个声明参数通过可重复的
  `--strategy-param-candidates NAME=V1,V2,...` 给出有限候选值，缺失、未知、重复声明、
  空列表、语法错误、类型错误、非有限十进制或布尔冒充整数均在读取行情前非零退出且不写
  记录。候选值按声明类型规范化（整数按数值归一前导零与正号；十进制必须有限并转为无尾零
  的规范定点字符串，零为 `"0"`），同参数下规范值相同的输入只保留一个组合取值并报告重复
  出现次数；组合按参数名与数值升序稳定展开，逐组合校验参数范围、关联约束与固定
  `lookback-bars` 对应的最小滚动观察窗口，无效组合保留参数值并逐字段说明原因。有效组合
  列出稳定编号与数量；有效组合为零时立即停止，不写实验记录也不产生运行结果。
- 两个区间由 Asia/Shanghai 本地起止交易日定义且两端包含；端点必须是参考交易日历
  `000300.XSHG` 的会话，样本内末日必须严格早于样本外首日，同日交界、重叠、逆序、
  非交易日端点与越界端点均拒绝，不自动移动或截断日期。目标指标必须是指标中可比较的
  数值指标（排除非数值的 `session` 单位），排序方向仅接受 `asc` / `desc`，均无隐式默认。
  预览只读取参考日历覆盖所需日期范围的日线和 `instruments` 元数据，不构建或执行策略，
  不读取候选品种或样本外价格。
- 成功时把不可变预览记录 `experiment.json`（`schema = "backtest.experiment"`、
  `schema_version = 1`）原子发布到独立实验根目录 `--experiment-root` 下的唯一新目录；
  实验根与回测结果根分开，记录不回写、不覆盖，已有实验记录与已发布结果包保持不变。
  失败时非零退出且不留下实验记录或半成品。设计决策见
  [ADR-0016](docs/adr/0016-实验记录与留痕设计.md)，术语见 [GLOSSARY.md](GLOSSARY.md)。
- `experiment run` 读取 `--experiment-root` 下与 `--experiment-id` 匹配的唯一已发布预览记录
  （跳过隐藏临时目录与无法解析文件；未知标识、重复标识、不支持 schema 版本或重算校验不一致
  均拒绝且不写新记录或结果包）。执行前按当前策略声明、固定运行条件与固定回看窗口重算校验
  预览内容，并只校验样本内参考交易日历；整个样本内阶段不读取样本外参考日历或价格。
- 按预览稳定顺序处理全部组合：无效组合保留字段原因并标记为 `not_executed`，不运行；有效组合
  每组独立构建策略实例与运行上下文（独立账户与观察状态），复用单标的日线运行、逐行归属校验
  与原子发布规则，把六文件结果包发布到 `--output-root` 下的唯一新目录。单组在策略、归属、
  打包或发布阶段失败时只记录该组 `failed` 与可读失败原因、清理临时目录与半成品，继续执行
  后续组合，不覆盖或丢弃其他已完成结果；成功组合保留 `run_id`、`data_snapshot_id`（行情快照）
  与完整指标内容，失败组合不保留运行标识、快照或指标。只要存在失败组合，仍会发布运行记录
  但返回非零退出。
- 运行结束后在实验根下唯一新目录原子发布不可变运行记录 `experiment-run.json`
  （`schema = "backtest.experiment_run"`、`schema_version = 1`），独立保存 `experiment_run_id`、
  `preview_experiment_id`、UTC 创建时间、阶段 `in_sample`、策略身份、固定运行条件、样本内区间、
  目标指标 / 排序方向、逐组合参数 / 阶段 / 状态 / 无效原因 / 成功运行标识 / 行情快照 / 指标 /
  失败原因与汇总计数；未执行与失败可区分，所有组合均可按预览序号追溯。运行记录发布失败会
  清理临时目录并保留此前已发布的结果包，预览记录与已有结果包从不改写。
- `experiment rank` 读取 `--experiment-root` 下与 `--experiment-run-id` 匹配的唯一已发布运行记录
  （未知、重复或损坏记录拒绝且不写任何内容），只读发现 `--output-root` 中已完成组合引用的结果包，
  不访问行情库或数据库、不执行策略、不重算指标。逐包核对实际行情快照 `data_snapshot_id`、固定
  运行条件（含交易规格、风险常数、币种、无复权口径与行情 schema 版本）、策略身份 / 生效参数与
  样本内请求 / 实际区间，并检查各已完成结果包之间的行情快照、运行环境（schema / 引擎 / 口径 /
  校验规则版本）与运行记录保存指标的一致性；同时检查运行记录自身已完成组合的快照是否一致。
  任何异常（快照变化、条件 / 环境不一致、指标不一致、结果包缺失 / 重复 / 损坏）均逐条列明并
  停止跨条件排序，不输出排名、不静默删除不匹配项，命令非零退出。仅已完成且目标指标有定义的
  组合参与排序：按记录指定的 `asc` / `desc` 使用原始数值精度（十进制精确比较）排序，真实零值
  正常参与；同值按规范化参数顺序稳定展示；失败、未执行与指标无定义的组合保留原状态与排除原因。
  没有可选组合时明确说明且不自动选择备用参数并返回非零退出；排序前后已发布运行记录、结果包与
  实验记录均不改写。
- `experiment freeze` 依据已发布样本内运行记录 `--experiment-run-id` 与显式候选序号
  `--combination-ordinal`、非空选择依据 `--selection-rationale` 冻结一个合格候选，不预选、
  不自动回退到排名首位或备用参数。执行前只读发现运行记录及其 `preview_experiment_id` 引用的
  预览记录，按当前策略声明与固定 `lookback_bars` 重算核对预览、运行记录、排序结果（逐包核对
  快照 / 固定条件 / 环境 / 指标一致性）与所选候选；只读取实验根与结果包，不访问行情库、
  数据库或样本外价格。缺失选择依据、未知 / 不属于当前实验的候选序号、`failed`、`not_executed`、
  目标指标无定义 / 未进入排名、排除后无合格候选或排序存在异常时明确拒绝、非零退出、不发布
  记录，且绝不自动选择其他候选。成功时在 `--experiment-root` 下唯一新目录原子发布不可变
  `experiment-freeze.json`（`schema = "backtest.experiment_freeze"`、`schema_version = 1`），
  固定策略标识 / 版本、规范化参数、固定运行条件、样本内与样本外区间（样本外区间取自引用
  预览记录）、目标指标与单位、排序方向、所选候选的样本内结果运行标识 / 行情快照 / 组合序号 /
  名次 / 指标原值及选择依据；只追加不覆盖，原预览、运行记录与结果包字节不变，同一候选再次
  显式冻结生成独立新记录。冻结记录严格解析并校验 schema / 版本与规范往返，后续阶段可只读
  复核冻结记录与运行记录、预览、排序及当前策略声明的一致性，策略声明变更或参数被篡改时
  明确拒绝而不会静默替换已冻结候选；发布失败清理临时目录并保留已有冻结记录与结果包。
- `experiment show-freeze` 只读发现 `--experiment-root` 下与 `--freeze-id` 匹配的唯一冻结
  记录并打印所选参数、依据、策略版本、固定条件、两个区间、目标指标 / 排序方向及样本内
  结果标识 / 快照；不访问行情库或数据库、不要求当前策略登记表仍可用、不改写任何文件；
  未知标识、重复标识、损坏记录或未知 schema 版本拒绝并返回非零退出。设计决策见
  [ADR-0016](docs/adr/0016-实验记录与留痕设计.md)。
- `experiment run-out-of-sample` 只能按已发布 `--freeze-id` 启动，只接受冻结标识、
  实验根、结果根与可选行情库根路径，禁止临时覆盖策略版本、参数、运行条件或区间。
  启动前只读复核冻结记录、当前策略版本与描述符、冻结引用的样本内运行记录 / 预览记录、
  样本内排序与结果包快照一致性；缺少对应策略版本、策略定义变化、来源或参数 / 条件 /
  区间被篡改、排序存在异常或缺少行情库目录时停止且不自动换参、不产生样本外记录或结果包。
  执行时按冻结样本外区间重新校验参考交易日历，每次新建独立账户（相同初始资金、空仓）、
  策略实例、指标、滚动观察窗口与风险状态，只加载样本外区间日线并重新预热，不继承样本内
  ATR14、仓位、执行反馈或观察历史；复用逐行行情归属校验、日线执行规则与六文件结果包
  原子发布，独立生成样本外快照与结果包，与相同配置下单独运行后段的结果除 manifest 运行
  标识 / 创建时间外逐文件一致。成功或运行期失败都在实验根唯一新目录原子发布不可变
  `experiment-out-of-sample-run.json`（`schema = "backtest.experiment_out_of_sample_run"`、
  `schema_version = 1`），记录冻结标识、来源运行 / 预览标识、策略与参数、固定条件、样本外
  区间、目标指标 / 排序方向与成功运行标识 / 快照 / 指标或失败原因；失败不留半成品结果包，
  既有样本内预览、运行、冻结记录、结果包、排序及单次运行未执行声明均不改写，重复运行
  或只修改样本外价格只追加新记录与结果包。首次交付不提供实验 HTTP 接口。
- `experiment report` 按已发布 `--freeze-id` 只读关联冻结依据、样本内选择与全部样本外验证
  尝试，只扫描实验根与结果根、不访问行情库 / 数据库 / 当前策略声明、不执行策略、不发布新
  实验记录，报告前后全部记录与结果包字节不变。先校验冻结、样本内运行 / 预览、排序与结果包
  及所选候选一致，再逐次校验样本外记录与结果包的标识、策略 / 参数、固定条件、区间 / 会话、
  快照与指标记录一致；未知、冲突、损坏或篡改来源拒绝并返回非零退出。输出把样本内段与
  样本外段分开列出请求 / 实际区间、会话数、参数、运行标识、行情快照、指标原值与单位，区分
  未执行、失败、成功但零交易与有交易，保留短样本标记、指标无定义原因与真实零值；样本外尚无
  尝试时明确标为“未运行”且不展示指标，失败尝试不展示指标。两段不计算同条件差值、不拼接
  连续资金曲线，也不自动判定策略通过或淘汰。设计决策见
  [ADR-0016](docs/adr/0016-实验记录与留痕设计.md)。
- `experiment retry` 按 `--stage`（`in_sample` / `out_of_sample`）与 `--attempt-id` 定位
  失败尝试：样本内必须显式给出 `--combination-ordinal`，按原 `experiment_run_id` 或最新
  失败重试标识定位；样本外不接受组合序号，按原 `out_of_sample_run_id` 或最新失败重试标识
  定位。只允许重试该原尝试重试链的最新一次且状态为 `failed` 的尝试；已完成、未执行、已有
  后续重试、缺少可读失败原因或标识 / 阶段 / 组合不匹配时拒绝且不写任何记录或结果包。命令
  不提供任何临时覆盖策略版本、参数、运行条件、区间或冻结标识的入口，每次沿用原记录的策略
  身份、规范化参数、固定运行条件、区间、目标指标与排序方向，不自动切换候选或区间。
- `experiment retry` 的样本内路径先只读复核原预览、运行记录、完整排序与结果包无异常，确认
  目标仍为有效组合；以已完成组合的行情快照为基准独立执行该组合，发布结果包前若新快照与
  基准不一致则按失败处理且不发布结果包，继续遵守快照一致性限制。样本外路径必须找到并严格
  解析原有效冻结记录，按当前策略描述符与固定回看窗口复核冻结、引用样本内运行 / 预览、排序
  与结果包一致性，并核对原样本外运行及重试链与冻结记录的标识引用、策略、参数、固定条件、
  样本外区间、目标指标与排序方向完全一致；缺少冻结、冻结来源异常、策略定义变化或参数 /
  条件 / 区间被篡改时拒绝作为同一次验证重试且不写文件，不自动切换候选。
- 每次重试无论成功或失败都在 `--experiment-root` 下唯一新目录原子发布不可变
  `experiment-retry.json`（`schema = "backtest.experiment_retry"`、`schema_version = 1`），
  保存重试标识、UTC 创建时间、阶段、原运行 / 预览标识、组合序号、冻结标识（样本外）、策略
  身份、规范化参数、固定运行条件、区间、目标指标 / 排序方向、前一次尝试类型 / 标识 / 失败
  原因与状态；成功记录独立运行标识、行情快照与完整指标，失败只保留可读失败原因且无运行
  标识 / 快照 / 指标、不留半成品结果包，失败不会被标为已验证成功。重试链严格线性（同一
  前次尝试至多一个后续重试，禁止分叉、环、断链或跨阶段 / 配置不一致），损坏、未知版本、
  冲突或篡改记录均拒绝；旧尝试、原记录、冻结、选择依据与已完成结果包字节保持不变，成功
  重试结果包唯一。失败重试命令返回非零退出码。
- 同一实验运行的样本内和样本外重试在原 `experiment-run.json` 的只读句柄上互斥。
  遇到正在执行的重试，竞争命令立即非零退出，不排队、不执行策略、不追加记录。
  锁随句柄关闭或进程退出释放，不创建锁文件。期间仍可用 `experiment retry-history`
  查看已发布的尝试。
- 样本内重试成功后，继续用**原样本内运行标识**执行 `experiment rank` 和 `experiment freeze`。
  每个组合只计一次。若首次批量运行全部失败，首个成功重试的快照就是其余组合的校验基准。
  后续重试可能改变当前排名，已冻结选择仍按冻结时的结果与名次复核。
- 样本外重试后，用原冻结标识执行 `experiment report`。报告按时间列出原尝试及每次重试，
  每次重试注明前一次尝试标识。已发布记录无法读取或解析时，命令报错退出。
- `experiment retry-history` 按 `--stage`、`--attempt-id` 与样本内必需的
  `--combination-ordinal`（样本外不接受）只读查回原尝试与完整重试链，逐次展示尝试类型 / 标识、创建时间、
  参数、固定运行条件、区间、目标指标 / 排序方向、前一次尝试关联与失败原因、状态，以及成功
  运行标识 / 快照 / 指标或失败原因；不访问行情库、数据库、当前策略声明或结果包，不执行策略、
  不改写任何文件，未知 / 冲突 / 损坏 / 分叉或配置篡改链拒绝。设计决策见
  [ADR-0016](docs/adr/0016-实验记录与留痕设计.md)。
- `experiment interval-history` 只读按 `--experiment-root` 扫描全部已发布冻结、样本外运行
  与失败重试记录，按请求的样本外验证区间归组；可传 `--freeze-id` 或成对的
  `--out-of-sample-start` / `--out-of-sample-end`（两者不能同时使用；拒绝缺项、逆序、
  非法格式、未知冻结与未找到区间），不传筛选时列出全部区间。每个区间标明是否已复用
  （同一区间多个冻结记录，或样本外原尝试与失败重试合计超过一次）及原因，列出相关预览
  实验标识、样本内运行记录标识、全部冻结记录与全部样本外尝试（含原尝试与失败重试）；
  冻结与尝试区分首次验证、原配置失败重试、看过样本外结果后的改参复验（列出相对前一验证
  的策略 / 参数变化）、改参复验（此前尚无已完成样本外结果）与同配置重复验证。失败尝试
  保持失败状态与原因、不标为成功；新建实验、更换候选或追加尝试不会抹掉或覆盖已有记录与
  结果包。查询逐项核对记录严格解析、标识唯一、冻结 / 样本外 / 重试引用与固定配置一致、
  重试链线性及同一请求区间实际会话一致，损坏 / 冲突 / 断链 / 篡改 / 会话不一致均拒绝且
  不写文件；不访问行情库、数据库、结果包或当前策略声明，不执行策略、不发布新记录，进程
  重启后仍可查回。复用与改参标记仅作研究提示，不自动禁止实验、不调整排序、不替研究者
  作出取舍。设计决策见 [ADR-0016](docs/adr/0016-实验记录与留痕设计.md)。

### 结果包与指标

每个结果目录固定包含六个文件，当前结果 schema 版本为 `3`、口径版本 `formula_version = "1"`、
引擎标识 `backtest-v2` / `1`。schema v2 的 `manifest.json` 增加 `validation` 块，由通过归属
校验的运行上下文生成（校验行数、批次列表及来源 / 证据类型、规则版本
`ATTRIBUTION_VALIDATION_RULE_VERSION = "1"`），发布时不重扫行情库；`price_adjustment.mode`
仍为 `"none"`。schema v3 的 `manifest.strategy` 在 `id` / `version` 之外增加必填
`parameters`：按参数名稳定排序记录本次生效策略参数，整数保持整数，十进制使用规范十进制
字符串，没有专属参数时显式写空对象 `{}`。全部六个产物及 `artifacts` 引用统一使用 schema v3；
数据快照身份在原有价格 / 日历外加入有序
`(instrument_key, ts, ingest_batch_id)` 与批次证据 / 内容摘要，因此相同 OHLCVA、不同来源
归属会产生不同 `snapshot_id`，而同一数据仅改变策略参数时 `snapshot_id` 不变。每次重跑生成
独立 `run_id` 与新结果目录。旧 schema v1 / v2 结果包保持只读兼容、原文件不改写：
`show` 对其缺失的策略参数显示“当时未记录”，不猜测、不回填，且查看旧包不要求旧策略登记或
行情库可用；混合版本、未知版本与缺少 v3 必需参数信息的包会被拒绝。`compare` 沿用同一
只读校验；旧 v1 / v2 包仍可对比，缺失的生效策略参数或条件字段归入“信息不足”，不推断、
不回填。

```text
manifest.json      运行输入、策略/引擎/口径版本、规格来源、数据快照 ID、未执行验证
daily.jsonl        逐交易日账户、盯市净值、双曲线回撤与敞口
positions.jsonl    逐交易日每个在场批次的明细
executions.jsonl   完整执行事件账本（含跳过、过期、拒绝、调止损等非成交事件）
trades.jsonl       逐笔平仓交易（含费用、净盈亏、持仓跨度）
metrics.json       A–E 指标、单位、无定义原因、不适用/未执行项与明细结构
```

`metrics.json` 中 A–E 共 72 个指标只从落盘的 `trades.jsonl` / `daily.jsonl` 派生
（`formula_version` 仍为 `"1"`，公式口径未变）：A 基础交易
统计与已平仓盈亏、B 账户收益/复利年化/实际月度与双曲线回撤及补偿比率、C 利润集中度/连续
盈亏/持仓周期/去离群辅助/月历季节桶、D 日频风险调整指标与日度分布、E 仓位/时间/占用。收益率与
比率统一用小数形式（`0.05` = 5%），派生值 `ROUND_HALF_UP` 保留 10 位小数；无定义输出 `null`
并在 `unavailable` 记原因，不适用或未执行项列在 `inapplicable`；**只给值与口径，不做自动合格
或淘汰判断**。`show` 只做 schema/一致性校验并打印摘要。

### 只读结果查询 API

结果包是唯一事实来源；设置 `BACKTEST_RESULT_ROOT` 后，后端提供历史列表、按运行标识的
单次详情、逐日净值 / 双曲线回撤明细、逐日持仓明细、执行事件账本明细、平仓交易明细
与双结果包离线对比查询（实现票 #82 / #83 / #84 / #85 / #86 / #87 / #88 / #89，取舍见
[ADR-0008](docs/adr/0008-结果包只读查询API.md)、
[ADR-0009](docs/adr/0009-结果包列表与稳定分页API.md)、
[ADR-0010](docs/adr/0010-结果包列表筛选条件.md)、
[ADR-0011](docs/adr/0011-结果包逐日净值与双曲线回撤API.md)、
[ADR-0012](docs/adr/0012-结果包逐日仓位明细API.md)、
[ADR-0013](docs/adr/0013-结果包执行事件账本API.md)、
[ADR-0014](docs/adr/0014-结果包平仓交易明细API.md)、
[ADR-0015](docs/adr/0015-结果包对比API.md)）：

```http
GET /api/v1/backtests
GET /api/v1/backtests/{run_id}
GET /api/v1/backtests/{run_id}/daily
GET /api/v1/backtests/{run_id}/positions
GET /api/v1/backtests/{run_id}/executions
GET /api/v1/backtests/{run_id}/trades
GET /api/v1/backtests/compare?base_run_id=...&candidate_run_id=...
```

- 列表 `GET /api/v1/backtests` 沿用统一 `Page` 分页（`page` 从 1 开始、`page_size` 1–100，
  默认 20），按 `created_at` 降序、相同创建时间按 `run_id` 升序稳定排列；先隔离异常条目
  再筛选、排序分页，`total` 只统计筛选后有效结果。每条返回 `run_id`、`created_at`（UTC aware）、
  `schema_version`、`formula_version`、策略 `id` / `version`、标的、请求 / 实际区间与
  结果摘要 `summary`（初始资金、期末净值、平仓交易数、成交笔数，直接取自已校验产物，
  不重算指标）。旧 v1 / v2 包可读；可访问的空根目录或超出末页返回空页，非法分页返回
  `422`，根目录未配置或不可用返回 `503`。
- 列表支持可选筛选参数，可单独或组合指定，组合取交集（未指定不限制）：`strategy_id`、
  `strategy_version`、`instrument_key` 按结果包记录精确匹配；`created_from` / `created_to`
  筛选运行创建时间，输入必须带时区（ISO 8601），按 UTC 时刻比较左闭右开区间
  `[created_from, created_to)`（恰好下界包含、恰好上界排除，等价时区按同一时刻处理；
  相等为合法空区间，仅下界晚于上界算逆序）。筛选在异常隔离之后、排序分页之前执行，
  合法条件无匹配返回 200 空页，不传条件恢复完整列表；非法时间、无时区输入、逆序范围、
  空标识与非法分页返回 `422`（统一错误结构与请求标识）。
- 损坏、未知 schema 版本或运行标识冲突（多个可见目录同 `run_id`）的条目被隔离，
  不计入 `total` 且不影响其他结果，服务日志按请求标识记录被跳过目录名与原因（路径脱敏）；
  响应不泄露绝对路径或目录名。
- 详情 `GET /api/v1/backtests/{run_id}` 服务端只扫描配置根目录的直接子目录，精确匹配
  `manifest.json` 的 `run_id`；`run_id` 只作为匹配键，绝不拼接为客户端可控路径，也不接受
  客户端传入目录或文件路径。点号开头的隐藏临时目录、符号链接目录与越界目录不可见；
  未知运行返回 `404`（`BACKTEST_RESULT_NOT_FOUND`），响应不回显任何本机绝对路径。
- 同一 `run_id` 命中多个可见结果包时返回 `409`（`BACKTEST_RESULT_DUPLICATE`）并报告
  候选数量，不任意选取；已定位但缺文件 / 损坏 / 版本不一致返回 `409`
  （`BACKTEST_RESULT_CORRUPT`）；未知 schema 版本返回 `409`
  （`BACKTEST_RESULT_SCHEMA_UNSUPPORTED`）；根目录未配置或不可用返回 `503`
  （`BACKTEST_RESULT_ROOT_NOT_CONFIGURED` / `BACKTEST_RESULT_ROOT_UNAVAILABLE`）。
  错误统一使用 `{ "error": { "code", "message", "details" }, "request_id": "..." }` 与
  `X-Request-ID`，原因中的绝对路径已脱敏。
- 详情返回运行身份（`run_id`、`created_at` UTC、schema / 口径 / 引擎版本）、策略标识 /
  版本与实际生效参数、请求区间与实际会话（UTC aware）、交易规格及各项来源、假设与未执行
  验证、风险常量、行情数据 schema 版本与快照标识、归属校验摘要、指标原值 / 单位 / 无定义
  原因 / 不适用项 / 取整与短样本标记。`metrics.monthly_returns` 与 `metrics.monthly_return_units`
  透传已记录月份和单位，未记录时为 `null` 并列入 `unrecorded_fields`。十进制金额保持字符串，不重算指标、不重跑策略、不访问
  行情库或数据库，也没有任何写接口；只读查询前后原结果包字节与修改时间不变。
- 逐日明细 `GET /api/v1/backtests/{run_id}/daily` 沿用统一 `Page` 分页（`page` ≥ 1、
  `page_size` 1–100），按会话时间升序返回已校验 `daily.jsonl` 原记录字段：UTC 会话时刻、
  净值 `nav`、已实现权益 `realized_equity`、逐日盈亏 `daily_pnl`、收益率 `daily_return`
  与敞口等，并分别给出盯市净值与已实现权益两条曲线独立的峰值、回撤金额和回撤幅度
  （`nav_*` / `realized_equity_*`，互不混用）。十进制保持字符串原样，不重算收益或调整
  精度；无定义值保持 `null` 并保留 `*_unavailable_reason`，真实零值与零回撤正常显示；
  逐日记录乱序、缺字段或非法数值返回 `409`（`BACKTEST_RESULT_CORRUPT`）；超出末页返回
  空页，非法分页返回 `422`，非法运行标识遵循详情接口的 404 / 409 / 503 约定。旧
  v1 / v2 结果包保持可读且不改写。
- 逐日持仓 `GET /api/v1/backtests/{run_id}/positions` 沿用统一 `Page` 分页（`page` ≥ 1、
  `page_size` 1–100），按会话时间升序返回已校验 `positions.jsonl` 原记录字段（不含
  `schema` / `schema_version` 标记）：UTC 会话时刻 `as_of`、批次标识 `lot_id`、标的、
  方向 `direction`（`LONG` / `SHORT`）、入场时刻与价格、剩余数量、初始 / 当前止损、
  有利极值、收盘标记价、未实现盈亏与未摊销开仓费。同一会话允许多条记录并保留原始
  批次顺序（不按 `lot_id` 重排），同一标的多批次逐批保留、不合并；十进制保持字符串
  精度，不重算盈亏；空仓日不虚构记录，全程空仓返回正常空页；缺字段、非法方向 /
  数值或会话时间倒退返回 `409`（`BACKTEST_RESULT_CORRUPT`），非法分页 `422`，非法
  运行标识遵循详情接口的 404 / 409 / 503 约定，旧 v1 / v2 结果包保持可读且不改写。
- 执行事件账本 `GET /api/v1/backtests/{run_id}/executions` 沿用统一 `Page` 分页（`page` ≥ 1、
  `page_size` 1–100），按 `seq` 严格递增返回已校验 `executions.jsonl` 原记录字段（不含
  `schema` / `schema_version` 标记）：`seq`、UTC 会话时刻 `session_ts`、事件类型 `kind`
  （`open` / `close` / `stop_loss` / `stop_update` / `skipped` / `expired` / `ended` /
  `rejected`）、原因 `reason`、标的 `instrument_key`、批次 `lot_id` 及适用的价格 `price`、
  数量 `qty`、费用 `fee` 与已实现盈亏 `realized_pnl`。同一会话保留原始执行次序，跨页
  不重排；非成交事件缺失的成交字段保持 `null`，不补零、不构造成交，真实零值正常保留；
  十进制保持字符串精度，不重算费用或盈亏。空账本返回正常空页；缺字段、未知事件类型、
  非法数值、空字符串原因或标的、无时区时间、`seq` 非严格递增或会话时间倒退返回 `409`
  （`BACKTEST_RESULT_CORRUPT`），非法分页 `422`，非法运行标识遵循详情接口的
  404 / 409 / 503 约定，旧 v1 / v2 结果包保持可读且不改写。
- 平仓交易 `GET /api/v1/backtests/{run_id}/trades` 沿用统一 `Page` 分页（`page` ≥ 1、
  `page_size` 1–100），按 `trades.jsonl` 原始平仓顺序返回已校验记录字段（不含
  `schema` / `schema_version` 标记）：`lot_id`、标的 `instrument_key`、方向
  `direction`（`LONG` / `SHORT`）、入场时刻与价格 `entry_time` / `entry_price`、
  出场时刻与价格 `exit_time` / `exit_price`、平仓数量 `qty`、分摊开仓费
  `allocated_open_fee`、平仓费 `close_fee`、已实现净盈亏 `realized_pnl`、结果分类
  `outcome`（`WIN` / `LOSS` / `BREAKEVEN`）与持仓交易会话数 / 自然日数
  `holding_sessions` / `holding_calendar_days`。同一批次多次部分平仓逐笔返回、不合并，
  仅开仓未平仓不计作记录；十进制保持字符串精度，不重新分摊费用或重算盈亏，保本与
  真实零值原样保留；空交易返回正常空页。缺字段、非法方向 / 结果分类、非法数值、
  空字符串标的、`lot_id` / `qty` 非正整数、持仓跨度为负、无时区时间、出场早于入场
  或出场时间倒退返回 `409`（`BACKTEST_RESULT_CORRUPT`），非法分页 `422`，非法运行
  标识遵循详情接口的 404 / 409 / 503 约定，旧 v1 / v2 结果包保持可读且不改写。
- 离线对比 `GET /api/v1/backtests/compare` 以必填查询参数 `base_run_id`（基准 A）与
  `candidate_run_id`（候选 B）接收两个运行标识，只按运行标识精确匹配 manifest 的
  `run_id`，不接受文件路径；复用详情发现、契约校验与 CLI `compare` 的只读对比逻辑，
  不重跑策略、不访问行情库或数据库、不重算指标、不修改原包。响应返回两侧身份
  （`side` 为 `A` / `B`、运行标识、UTC 创建时间、schema / 口径版本、策略标识 / 版本 /
  生效参数）、全部输入条件逐项差异、策略参数变化与 `single_parameter_control`、
  总体可比性 `status`（`comparable` / `conditions_differ` /
  `insufficient_information`）及 `reasons`；六项核心指标并列给出 A / B 原值、单位与
  无定义原因，两侧可比较且均有定义时按 B 减 A 计算差值（单位同 CLI：百分点 / 笔 /
  数值差，十进制保持字符串精度），条件不同或信息不足时保留两侧原值并抑制差值，
  真实零值正常参与计算、无定义原因原样保留，短样本标记逐侧返回。执行事件对比按会话
  时间与会话内顺序定位最早差异，返回差异类型（字段变化 / 单侧缺少）、会话时刻、
  两侧事件与逐字段差异；序列一致时明确标注 `identical`，不从成交时刻反推信号。
  未知运行与越界 / 路径形式标识返回 `404`（不拼接路径、不回显本机路径），重复标识
  返回 `409`（`BACKTEST_RESULT_DUPLICATE`），损坏、投影字段非法或不支持 schema
  版本返回可区分的 `409`，根目录未配置或不可用返回 `503`，非法参数返回 `422`；
  错误沿用统一结构与 `X-Request-ID`，各错误与正常结果互不影响。旧 v1 / v2 包可对比
  并归入 `insufficient_information`，查询前后原包字节与修改时间不变。
- 旧 v1 / v2 结果包未记录的内容保持 `null` 并在对应原因字段或 `unrecorded_fields` 中说明，
  不猜测、不回填、不改写。当前只覆盖列表（含筛选）、单次详情、逐日净值 / 双曲线回撤、
  逐日持仓明细、执行事件账本明细、平仓交易明细与离线对比 API。前端接入情况见[回测中心](#前端)。

范围边界：结果不写数据库，无结果写接口、任务队列或调度；
纸面 / 回放、OMS、真实可交易性规则、1 分钟、多标的、基准对比、复权/公司行为等均不在首版交付内。

### 离线策略目录 API

`GET /api/v1/backtest-strategies` 离线分页列出本地显式登记的日线策略（实现票 #116 · BT03），
沿用统一 `Page` 分页（`page` ≥ 1、`page_size` 1–100，默认 20），按策略标识与版本字符串
升序稳定排列。每项包含 `strategy_id`、`strategy_version`、`purpose`、`interval`
（日线为 `d`）、静态最小滚动观察窗口下限 `minimum_lookback_bars`、`parameters` 与
`constraints`：参数声明给出 `name`、`value_type`（`integer` / `decimal`）、`required`、
`description`、`minimum` / `maximum`（整数参数为整数，十进制参数为规范十进制字符串，
未限定或未提供为 `null`）；关联约束给出 `code`、涉及参数 `parameters` 与 `description`。
双均线的静态窗口下限为 3，实际最小窗口由后续配置预检按参数计算；冒烟策略用途明确标注
“链路验证”。响应只暴露离线声明，不包含实例工厂、校验回调、窗口计算回调或本机路径。
非法分页参数返回统一 `422` 错误结构与 `details` 字段位置；查询不依赖写入开关、数据库、
行情库、元数据或结果根，也不产生任何文件写入。

### 配置预检 API

`POST /api/v1/backtest-tasks/validate` 离线预检单次日线回测配置（实现票 #117 · BT04、
字段级非法输入反馈 #118 · BT05）：
校验必填配置结构、策略标识与版本、策略参数、合约键（`symbol.MIC`）、日期先后、
初始资金、回看窗口与交易条件，返回**规范化请求**、按策略与参数计算的**实际最小滚动
观察窗口**，以及仍需在运行时核对的 `runtime_checks_required` 数据项与提示 `notice`。
请求示例：

```json
{
  "strategy_id": "dual-ma-long",
  "strategy_version": "1",
  "strategy_parameters": { "fast_period": 5, "slow_period": 20 },
  "instrument_key": "600000.XSHG",
  "start_date": "2024-01-01",
  "end_date": "2024-01-24",
  "initial_capital": "100000",
  "lookback_bars": 21,
  "risk_free_rate_annual": "0",
  "min_trade_unit": 100,
  "slippage": "0",
  "fee_per_unit": "0"
}
```

- 双均线 5/20 与 10/20 均返回 `required_lookback_bars = 21`；`lookback_bars` 小于实际
  窗口、快慢周期相等或未知策略版本返回统一 `422` 错误结构与字段位置（`details`）。
- 非法输入逐项返回 `422` 与字段位置（`details[].loc`）：缺少必填字段、根与嵌套对象的
  重复 JSON 键、未知字段（包括 `market_root` / `result_root` 等路径项、数据库地址、
  策略代码、撮合模式与风险覆盖项，统一拒绝且不回显提交的路径、地址或表达式值）、
  布尔冒充整数、空值 / 非字符串 / 非有限 / 非法十进制（含 JSON `NaN` / `Infinity`
  常量）、非法 `symbol.MIC` 合约键、非法日期与反向日期、策略参数类型 / 范围 /
  关联约束，以及初始资金、窗口、最小交易单位、最小价格变动、滑点与费用边界。
- 无参数策略必须显式传入空对象 `strategy_parameters: {}`，省略该字段返回 `422`；
  `source_task_id` 与 `source_run_id` 均为可选且至多提供一个。
- 规范化请求统一十进制规范字符串、策略参数按名排序并保留 ISO 日期；`price_tick` 省略时
  输出 `null` 以区别于显式值，可选复跑来源字段仅在提供时输出；显式 `price_tick` 与
  省略保持可区分，超出或不同于合约元数据的冲突留待实际执行时核对。
- 预检是纯配置校验：不访问数据库、行情库、结果根或写入开关，不读取候选价格、不验证
  行级批次归属或真实交易日历、不创建任务、不占执行名额、不写任何文件；`notice` 与
  `runtime_checks_required` 明确说明合约元数据、交易日历、行情完整性与批次归属仍需在
  实际运行时核对。

### 回测任务提交、后台执行与结果发布

`POST /api/v1/backtest-tasks`（实现票 #119 · BT06、#120 · BT07、#121 · BT08、#122 · BT09、
#123 · BT10、#124 · BT11、#125 · BT12、#126 · BT13、#127 · BT14、#128 · BT15、
#130 · BT17、#132 · BT19、#133 · BT20、#134 · BT21、#135 · BT22、#138 · BT25、
#139 · BT26）是任务工作流的唯一创建入口，交付请求校验、写入前置门禁、任务记录受理、忙时定位与
重试、后台计算、按交易会话报告进度、结果发布核对、正常停服收尾与离线复盘；`POST
/api/v1/backtest-tasks/{task_id}/cancel`（#131 · BT18、#132 · BT19、#133 · BT20）取消尚未发布的任务：

- 请求体复用上述离线配置预检，字段错误返回与 `/backtest-tasks/validate` 一致的
  `422 VALIDATION_ERROR` 字段级 `details`；非法配置即使写开关关闭也先返回 `422`。
- 必须携带 `Idempotency-Key` 请求头：非空、限 1–128 个 ASCII 字母（`A-Z` / `a-z`）、
  数字（`0-9`）、点（`.`）、下划线（`_`）或连字符（`-`）。缺失返回 `422`（`loc` 为
  `["header", "Idempotency-Key"]`，`type = "missing"`），空值、超长或含其他字符返回
  `422`（`type = "value_error"`）；错误不回显提交的键，拒绝不消耗提交键、不写状态。
- 通过请求校验后依次检查写入前置条件，均以统一 `503` 错误结构返回并说明原因：
  `BACKTEST_TASKS_ENABLED` 未开启返回 `BACKTEST_TASKS_DISABLED`；
  `BACKTEST_RESULT_ROOT` 未配置返回 `BACKTEST_RESULT_ROOT_NOT_CONFIGURED`；
  目录不存在、不是目录或不可读取返回 `BACKTEST_RESULT_ROOT_UNAVAILABLE`；
  目录无写权限返回 `BACKTEST_RESULT_ROOT_NOT_WRITABLE`。
- 门禁只做只读探测：不创建缺失的结果根或旁路目录、不写任务记录或结果包、不访问
  数据库或行情库，也不在响应或错误中泄露本机路径；默认关闭写入时原有七类只读结果
  查询（列表、详情、逐日、持仓、执行、平仓与对比）继续按原契约工作。
- 通过门禁且配置了执行器时，服务层在隔离结果根内取得唯一执行名额，把任务标识、
  规范化请求、提交键、初次提交 `request_id` 与创建时间等状态原子写入隐藏普通文件
  `.backtest-tasks.json`
  （`schema = "backtest.tasks"`、`schema_version = 2`，同目录隐藏临时文件 `fsync`
  后 `os.replace` 替换；结果发现跳过隐藏条目，状态文件不会被当作结果包）。同一提交键
  同规范化配置幂等重放返回原任务（首次 `202`，重放 `200`，`Location` 指向任务详情）；
  运行中与终态重放均直接返回当前任务且不重新执行、不新增结果包（结果至多一份）；
  对象键顺序与十进制尾零不影响规范化配置相等性，显式 `price_tick` 与省略仍视为不同
  配置。同键异参（含把显式 `price_tick` 改为省略）返回
  `409 BACKTEST_IDEMPOTENCY_CONFLICT`；已有活动任务或同一物理结果根唯一执行名额被占用
  返回 `409 BACKTEST_TASK_BUSY`，`error.details.active_task_id` 给出活动任务标识；活动
  任务处于发布待核对状态（`recovery_required`）时，新提交返回
  `503 BACKTEST_TASK_RECOVERY_REQUIRED`，`error.details` 给出 `active_task_id` 与脱敏
  `reason`，等待恢复核对期间不写入或新建任务。忙时
  拒绝不写状态、不落任务记录、不消耗提交键也不排队；原任务结束后不会自动补跑被拒
  请求，刚被拒的键再次提交按独立新任务正常受理。执行名额与状态文件按解析后的结果根
  隔离，独立结果根互不占位；既有 CLI `run` 与实验 `preview` / `run` 命令不读取、占用
  或释放 API 任务名额，API 任务忙碌时仍可独立发布结果。终态落盘时在同一状态锁内释放
  执行名额，避免调用方看到活动任务已清空却仍收到缺少 `active_task_id` 的忙时冲突。
  重放先按提交结构归一化并在状态锁内只读查找已受理记录，命中时不再走完整预检，
  因此不要求原策略 / 版本仍登记或执行器仍可用；结构非法或未命中时才进入完整预检
  与受理流程。状态锁 `.backtest-tasks.state.lock` 与执行锁
  `.backtest-tasks.execution.<代次>.lock` 位于共享结果根中，进程的临时目录不同也能互斥。
  启动前取消的累计次数决定代次，旧进程的迟到回调只能释放旧锁。运行中取消仍需等待清理。
  只读访问不创建锁文件。切换到此版本前请先停止共用该结果根的所有旧版写入进程，
  避免两套锁并存；运行期间请勿删除锁文件。并发提交在状态锁内串行
  判定，先复核已落盘提交键（同键同参仅一个 `202`、其余 `200`，同键异参返回
  `409 BACKTEST_IDEMPOTENCY_CONFLICT`），再判断忙闲（异键返回
  `409 BACKTEST_TASK_BUSY` 并给出 `active_task_id`）。取得执行名额后在同一状态锁内
  重新读取最新记录复核重放与活动任务，避免覆盖其他进程已落盘任务；取得名额确认原
  执行者已退出时，先按恢复规则收尾遗留的未发布活动任务再受理本次提交。计算期间另一进程
  可只读查询任务阶段、进度与终态，状态更新按最新版本原子读改写不丢失。
- 状态文件受保护：文件内容损坏（含截断或非法 JSON）、未知 `schema` / `schema_version`、
  重复 JSON 键、重复提交键或违反任务不变量的内容，以及状态路径为符号链接、目录等
  非普通文件时，读取、新提交、同键重放、任务详情与取消均返回
  `503 BACKTEST_TASK_STORAGE_UNAVAILABLE`，不将原内容覆盖为空集合、不回退其他结果根、
  不创建旁路目录或改写链接目标，原七类只读结果查询在状态损坏时仍可用。状态文件刷新
  使用同目录隐藏临时文件 `fsync` 后 `os.replace`，在刷新与替换边界进程退出后恢复时
  只观察到完整旧版或完整新版；已确认受理的提交键与任务保持对应，终态、去重记录与
  历史不会自动消失，未被确认的崩溃提交键不被占用、可按新任务重新受理。状态损坏与
  崩溃边界以独立进程共享同一临时结果根、通过公开接口与可见结果复验，不以固定等待
  时间推测顺序。
- 状态文件写入失败返回 `503 BACKTEST_TASK_STORAGE_UNAVAILABLE`，不确认受理、不留下
  状态或临时文件、不消耗提交键并释放名额；受理后执行器启动失败时，任务保留为可查的
  `failed`（`started_at = null`、`run_id = null`、`error.code =
  "BACKTEST_TASK_START_FAILED"`，不泄露异常原文或本机路径），并立即释放执行名额供
  后续提交使用。
- `POST /api/v1/backtest-tasks/{task_id}/cancel` 取消尚未发布的任务（要求写入开关开启且
  结果根可写，不删除任务、结果或历史，不改写旧结果包）：任务停在 `accepted` 时首次
  取消直接转为 `cancelled` 并返回 `200`，`stage = null`、`started_at = null`、
  `finished_at` 有值、`run_id = null`、`error = null`，同一状态锁内释放执行名额；重复
  取消返回 `200` 且不改写状态文件。`running` 任务受理取消后转为
  `cancel_requested` 并返回 `202`，清理完成前保留名额（新提交返回
  `409 BACKTEST_TASK_BUSY` 并给出活动任务标识，被拒的提交键仍可复用）；重复取消
  仍返回 `202` 且不改写状态。工作单元在读取行情前后、交易会话边界与打包前后检查
  取消并安全停止为 `cancelled`，保留最后阶段与进度、写入 `finished_at`、
  `run_id = null`、`error = null` 并恢复名额；同步读取行情期间可延迟到读取结束后
  退出；取消受理后即使计算报错也按 `cancelled` 收尾，不产生截断报告、伪造交易或
  任何可见结果包。停止后重复取消返回 `200` 且不改写状态。未知标识返回
  `404 BACKTEST_TASK_NOT_FOUND`；`publishing` 与 `succeeded` / `failed` /
  `interrupted` 等不可取消状态返回 `409 BACKTEST_CANCEL_TOO_LATE`。取消与发布意图
  在同一状态锁内裁决先后：取消先持久化（`cancel_requested`）时，工作单元在最后
  一次取消检查后写入发布意图时发现状态已不再是 `running`，停止执行、不调用发布且
  不产生结果包；发布意图先持久化（`publishing`）时取消返回 409，已发布六类结果
  产物保持逐字节完整并按原意图成功收尾。取消受理后的引擎报错只记录诊断日志，
  最终仍为 `cancelled`；终态后的迟到回调因终态检查被拒绝，不能改写任务记录；
  多个进程共享结果根时同样由状态锁与持久化状态裁决，以公开查询结果与可见包数量
  验收。取消后的迟到执行器启动回调因终态检查被拒绝，原任务不再迁移、不产生结果包，
  也不影响后续任务受理执行。
- `GET /api/v1/backtest-tasks` 只读筛选并分页返回历史任务摘要，不要求写开关或执行器，
  不访问数据库或行情库，不触发恢复、发布或重新计算，也不写状态文件。支持 `status`
  （`accepted` / `running` / `cancel_requested` / `publishing` / `succeeded` /
  `failed` / `cancelled` / `interrupted`）、`strategy_id` 与 `instrument_key` 组合
  筛选，条件取交集且先筛选后分页；`page` 从 1 起、`page_size` 取 1–100（默认 20），
  非法或未知筛选值返回统一 `422 VALIDATION_ERROR` 字段级 `details` 且不回显本机路径。
  结果按 `created_at` 降序、同一时刻按 `task_id` 升序稳定排列；空结果返回空 `items`
  与 `pages = 0`，越界页保留总数并返回空 `items`。每条摘要包含 `task_id`、初次提交
  `request_id`、`strategy_id`、`strategy_version`、`instrument_key`、`status`、
  `stage`、`progress`、成功任务的 `run_id` 与 `created_at` / `started_at` /
  `updated_at` / `finished_at`，可定位任务详情；失败 / 取消 / 中断等无结果任务即使
  出现在任务列表也不进入结果列表，既有 CLI 结果包仍由原只读结果接口查询且不补造
  任务记录。
- `GET /api/v1/backtest-tasks/{task_id}` 只读返回任务标识、初次提交的 `request_id`、
  状态、阶段、规范化请求、进度、取消 / 恢复标记、运行标识、错误与时间戳（UTC）；
  未知标识返回 `404 BACKTEST_TASK_NOT_FOUND`，不把标识拼入文件路径，不要求写开关或
  执行器，不访问数据库或行情库。任务 `request_id` 在受理时固定，后续轮询或同键重放
  携带新的请求标识也不会覆盖。
- 复制终态任务并复跑：从任务详情 `request` 取得完整配置后，可原样或改动字段（例如
  只改快周期参数）并用新的 `Idempotency-Key` 提交，产生独立的新任务与新运行标识；
  成功、失败、取消与中断四类终态任务的详情均保留可复制的完整 `request`，失败任务可
  修正字段（例如移除冲突的 `price_tick`），取消与中断任务也可改动配置后重新提交，
  旧任务的状态、阶段、进度、错误诊断与无结果状态保持不变，无需伪造旧 `run_id`。
  提交时省略 `price_tick` 的任务其详情 `request` 也省略该字段（显式值原样保留），
  因此复制出的配置可直接提交而不会被预检当作显式 `null` 拒绝。需要记录直接来源时
  在复制请求中设置 `source_task_id`（同时移除更早来源，只保留本次直接来源）并使用
  新键提交；服务端不隐式合并来源配置，仍按本次请求完整预检（缺必填字段返回
  `422`，同时提供 `source_task_id` 与 `source_run_id` 也返回 `422`），只保存本次
  直接来源，不继承来源任务或更早来源的账户、持仓、进度、反馈、旧错误或运行结果。
  复跑按当下合约元数据与行情重新校验，独立创建账户、策略实例与运行标识并发布新
  结果包，原任务记录与原结果包保持不变。原键同参仍返回原任务；同键改参、改源或移除
  来源（含显式 `price_tick` 改为省略）返回 `409 BACKTEST_IDEMPOTENCY_CONFLICT`。
  `source_task_id` 必须指向已存在且已进入终态（成功 / 失败 / 取消 / 中断）的任务：
  未知来源返回 `404 BACKTEST_TASK_NOT_FOUND`，尚未结束的来源返回
  `409 BACKTEST_SOURCE_NOT_TERMINAL`（`error.details` 含 `source_task_id` 与
  `status`）；来源校验拒绝不写状态、不占名额、不消耗提交键，同键重放命中已受理
  记录时不重新解析来源（即使原来源记录已失效仍返回原任务）。`source_run_id` 可
  指向结果根中任一可通过只读结果接口查询的运行，包括没有任务记录的既有 CLI v3
  结果包与只读兼容的旧 v1 / v2 结果包：未知运行返回
  `404 BACKTEST_RESULT_NOT_FOUND`，损坏、重复标识或不支持的 schema 版本分别沿用
  `409 BACKTEST_RESULT_CORRUPT` / `409 BACKTEST_RESULT_DUPLICATE` /
  `409 BACKTEST_RESULT_SCHEMA_UNSUPPORTED`，拒绝不写状态、不占名额、不消耗提交键；
  服务端只保存这一直接来源，不合并来源配置、不补造来源任务记录。旧 v1 / v2 结果
  包当时未记录的生效策略参数等字段保持未知（`null`、原因与 `unrecorded_fields`），
  不推断参数，也不会默认沿用或切换策略版本；调用方必须显式补齐全部必填配置
  （缺 `strategy_parameters` / `strategy_version` 等必填字段返回字段级 `422`，
  拒绝不消耗提交键）才能创建独立新任务与新运行，原旧包逐字节不变且缺失项不会被
  新参数回填。对 v3 结果可从详情显式还原策略、参数、请求区间、资金、利率、窗口
  与交易规格，附 `source_run_id` 以新键提交并生成新任务与新运行，原结果包逐字节
  不变。新旧结果可用
  `GET /api/v1/backtests/compare` 按原结果接口核对条件：同一条件判定为 `comparable`；
  仅改变行情快照或交易规格时返回 `conditions_differ` 并列出具体差异字段，指标差值
  为 `not_comparable` 而非纯参数收益差异，且不新增实验冻结或验证记录。
- 任务详情的 `progress` 按交易会话报告进度：`total_sessions` 在交易日历校验完成前
  为 `null`，日历确定后固定为本次运行的实际会话总数；`completed_sessions` 在受理时
  为 0，随后按已完成逐日快照单调推进，包含末个不调用策略的会话，并在阶段切换时与
  阶段一起刷新（相同进度合并更新、不回退，总数确定后不可改变）。无交易、预热不足
  与短区间也按实际会话数正确计数；计算完成进入 `packaging` / `publishing` 时进度
  已达总数，但仍不暴露公开 `run_id`，直到发布核对成功才给出。进度报告只读，打开或
  轮询进度不改变观察、交易、净值或 CLI 结果，查询前后任务状态文件与结果包字节保持
  不变。
- 任务与结果分开查询：成功任务返回的 `run_id` 可直接定位原只读结果接口的列表、
  详情、逐日、持仓、执行与平仓交易明细，复盘不依赖数据库、行情库、合约元数据或
  隐藏任务状态文件，六类结果产物在查询前后逐字节不变。由 CLI 发布的历史结果包
  保持纯结果语义，原结果接口可读且不补造任务记录。结果包被移走或损坏时，原结果
  查询保留既有 `404 BACKTEST_RESULT_NOT_FOUND` / `409 BACKTEST_RESULT_CORRUPT` 错误，
  任务详情仍记录曾经成功及其原 `run_id`；失败任务 `run_id` 为空、没有结果入口，
  任务标识与运行标识只做精确匹配，不会被解释为文件路径。
- 开启 `BACKTEST_TASKS_ENABLED` 时，应用生命周期启动单个专用后台工作线程执行已受理
  任务。请求在受理记录落盘并把任务交给执行器后即返回 `202`（`Location` 指向任务
  详情），客户端断开不会取消任务；执行线程每次独立创建并释放 SQLAlchemy 异步引擎 /
  会话读取合约元数据，独立打开并在结束时关闭 `MarketStore`，不共享请求作用域资源。
  后台按 `accepted` → `running`（`preparing` → `loading` → `simulating` →
  `packaging`）推进任务，并在打包完成后预分配运行标识。
- 任务详情持久记录 `created_at`、`started_at`、`updated_at` 与 `finished_at`（统一
  UTC）：`accepted` 尚未开始，`stage` / `started_at` / `finished_at` 均为空且
  `updated_at = created_at`；执行器开始时写入 `started_at` 并进入 `preparing`，
  随后按 `loading` → `simulating` → `packaging` → `publishing` 单调推进并在阶段
  迁移时更新 `updated_at`，未结束时 `finished_at` 保持为空；终态保留最后执行阶段
  并写入 `finished_at`，此后任何迁移或查询都不再改写记录。`can_cancel` 仅在
  `accepted` / `running` 为真，`publishing` 与终态为假。后台计算暂停或进行期间，
  健康检查、任务查询与原只读结果接口仍可响应；任务与结果查询只读，不触发恢复、
  发布或重新计算，查询前后状态文件与已有结果包字节保持不变。
- 进入发布前，服务在短状态锁内把任务从 `running` 切到 `publishing`，同时持久化内部
  发布意图（预分配 `run_id`、预期 `manifest.json` 字节 SHA-256 与解析后的实际交易
  规格）；发布意图落盘成功后才调用现有同卷原子发布。发布后按运行标识扫描可见结果
  目录，要求唯一候选且为完整 v3 结果包（六类普通文件、清单摘要、实际规格与只读契约
  校验均一致），核对通过后才把任务记为 `succeeded` 并暴露 `run_id`；结果包可直接
  通过原只读结果 API 查询。正常发布和重启恢复都对同次读取的报告详情、逐日净值、持仓、
  执行事件和平仓交易执行查询接口的字段及顺序校验。即使清单摘要与行数不变，
  发现指标值非法、交易次数与账本不符、成交字段缺失或执行序号错误等问题时，
  仍会保留发布意图并阻止新提交。
- 执行异常使仍未发布的任务记为 `failed`（`error.code =
  "BACKTEST_TASK_EXECUTION_FAILED"`、`run_id = null`、阶段保留实际失败位置并释放名额）。
  `preparing` 阶段失败（如 `price_tick` / `min_trade_unit` 冲突或缺失）返回可修正
  `error.details.fields`；`loading` 阶段失败（参考日历不符、候选缺行、无有效批次归属等）
  返回稳定 `error.details.reason` 与 `instrument_key` / `start_date` / `end_date`
  标的区间；计算与打包异常分别保留 `simulating`、`packaging` 阶段并返回稳定
  `error.code = "BACKTEST_TASK_EXECUTION_FAILED"` 与脱敏说明；`error.message` 为脱敏
  提示，不产生结果包、不暴露原始异常、凭据、堆栈或本机路径；后台失败日志包含初次
  提交的 `request_id`（可按原请求标识追踪），不记录凭据或完整 `Idempotency-Key`。
  修正请求字段或行情批次后用新的 `Idempotency-Key` 提交即可，原失败记录、原有
  结果包仍保持不变，下一次合法提交可正常执行。发布调用失败后核对结果根：确认无对应可见结果时记
  `failed`（`error.code = "BACKTEST_TASK_PUBLISH_FAILED"`、`error.details.reason =
  "PUBLISH_FAILED_NO_VISIBLE_PACKAGE"`、保留 `publishing` 阶段与 `run_id = null`）并释放名额，
  不覆盖旧结果包；若完整匹配结果包实际已发布则记 `succeeded`。结果根不可读、存在重复标识、
  包损坏、目录与清单运行标识冲突或摘要 / 规格不符时保留 `publishing` 与发布意图，标记 `recovery_required = true`
  和脱敏原因（`error.code = "BACKTEST_TASK_PUBLISH_UNCONFIRMED"`），不暴露 `run_id`、不覆盖或
  删除结果。工作单元结束时释放执行锁，由待核对记录阻止新任务。存储恢复后，重启或
  下一次合法提交会重新核对并认回原包、补记 `succeeded` 解除阻塞（单纯 GET 与只读重放不
  触发修复）；待核对期间新提交返回
  `503 BACKTEST_TASK_RECOVERY_REQUIRED`（同键重放仍返回原任务），错误不泄露异常原文或
  本机路径。
- 未配置可用执行器时，通过门禁的合法请求仍返回
  `503 BACKTEST_TASK_STORAGE_UNAVAILABLE`，不伪造 `202` 已受理回执；受控执行器可在
  测试中通过应用状态显式注入或禁用。
- 正常停服（应用生命周期退出）先撤下执行器入口并立即停止受理新任务：新提交返回
  `503 BACKTEST_TASK_STORAGE_UNAVAILABLE`，不写状态、不占名额，原提交键的只读重放
  仍返回原任务。尚未开始（`accepted`）的任务按取消规则直接转为 `cancelled`
  （`started_at = null`、`finished_at` 有值、无结果、无错误，迟到启动回调不再改写
  终态）；计算中（`running`）的任务受理为 `cancel_requested`，工作单元在下一检查点
  安全停止为 `cancelled` 并保留最后阶段与进度、不产生可见结果；已进入 `publishing`
  的任务不取消，等待发布与核对流程完成并按实际结果收尾，已有结果包不删除且逐字节
  保持。退出后后台执行线程、工作数据库引擎 / 会话、`MarketStore` 读取资源与执行名额
  均释放；重新启动后可按原任务标识读回终态，并可提交下一次研究正常完成。
- 开启任务写入时，应用启动与再次接单前核对原执行者是否仍在运行（后台工作单元异常
  退出释放名额后也会立即尝试核对）：以非阻塞取得物理结果根唯一执行名额作为原执行者
  已退出的判断依据，不依赖进程号或超时；其他进程仍持有执行名额时不接管、不写状态。
  确认退出后，遗留 `accepted` / `running` 任务记为 `interrupted`（保留原阶段、进度、
  开始时刻与请求，写入 `finished_at`，`run_id = null`，`error.code =
  "BACKTEST_TASK_INTERRUPTED"`、脱敏 `error.message` 与 `error.details.reason =
  "EXECUTION_PROCESS_EXITED"`），`cancel_requested` 收尾为 `cancelled`（`error =
  null`、无结果）；仍在 `publishing` 的任务按实际可见结果核对：存在唯一完整匹配的
  六类产物且清单摘要 / 实际规格与发布意图一致时补记 `succeeded` 并沿用原 `run_id`
  （不再写包、结果包逐字节保持），完整扫描确认无对应结果包时记为 `interrupted`
  （与进程仍在且明确发布失败的 `failed` 区分，保留 `publishing` 阶段与脱敏原因、
  无结果），存储不可读、重复标识、包损坏或摘要不符时保留发布意图并标记
  `recovery_required = true` 继续阻断新提交；待结果恢复为唯一可信完整包后，重启或
  下一次合法提交重新核对并认回原包、沿用原 `run_id` 解除阻塞。不自动续跑、不补齐旧任务结果包；
  相同提交键在重启后仍返回原任务，重复恢复不改变终态；只读查询接口与只读重放不
  触发恢复或文件修复，正在运行的任务可由另一进程通过取消接口受理取消。
- 双均线 A / B 复跑对照（#144 · BT31）：通过真实 HTTP 客户端先离线发现
  `dual-ma-long` 版本 `1` 并用 `/backtest-tasks/validate` 预检 5/20 与 10/20
  （实际最小窗口均为 21），提交 A 并轮询至 `succeeded` 取得 `run_id`；从任务详情
  复制完整 `request`，仅将 `fast_period` 改为 10 并附 `source_task_id` 以新键提交
  B。两次运行各自发布 v3 结果包，运行标识不同、行情快照相同；A 在第 22 个会话、
  B 在第 24 个会话以 102 首次开仓，两侧均一次开仓、零笔平仓，期末净值 100000、
  总收益率真实为 0、胜率无定义并保留原因 `没有平仓交易，胜率分母为 0`。
  `GET /api/v1/backtests/compare` 返回 `comparable`、单参数对照，首次执行差异在
  第 22 个会话且差异类型为 `b_missing`（B 当天尚无对应事件）。另以相同输入运行
  CLI `run`，其行情快照、执行事件、逐日结果、持仓、平仓交易与指标产物与 HTTP
  结果一致（除运行标识与创建时间外 manifest 相同），不以预制包替代 HTTP 提交。
- 部署边界与停服资源释放（#145 · BT32）：默认只读部署（任务写入关闭、行情卷与
  结果卷只读）下，离线策略目录、配置预检与原七类只读结果查询仍可用，任务提交返回
  `503 BACKTEST_TASKS_DISABLED` 且不写任何文件，任务列表只读返回空页；显式写入
  部署下仅结果卷可写，行情卷保持只读且内容不变，任务可经 HTTP 完成并发布，结果包
  可由原只读接口复盘；正常停服后后台执行线程、工作数据库引擎 / 会话、行情库读取
  资源与执行名额全部释放，重新启动可继续查询结果。`docker-compose.yml` 为默认只读
  部署示例，`docker-compose.tasks.yml` 为显式写入覆盖示例；OpenAPI 六个任务工作流
  入口（`GET /api/v1/backtest-strategies`、`POST /api/v1/backtest-tasks/validate`、
  `POST` / `GET /api/v1/backtest-tasks`、`GET /api/v1/backtest-tasks/{task_id}`、
  `POST /api/v1/backtest-tasks/{task_id}/cancel`）与原七个只读结果查询入口均与
  配置说明一致。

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
   在 `routes/index.tsx` 注册路由，需要主导航入口时同步 `routes/navigation.ts`。

`items` 模块就是按上述链路实现的完整示例，接入真实业务后可直接删除：

- 后端：`models/item.py`、`schemas/item.py`、`crud/item.py`、`services/item.py`、
  `api/v1/endpoints/items.py`、`get_item_service`（`api/deps.py`）、`backend/schema.sql` 里的 `items` 表；
- 前端未提供 items 示例页或对应导航。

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

- 纸面 / 回放网关与 OMS 交易链路；回测 V2 的结果写接口、
  数据库表与任务调度（当前已交付真实日线、文件结果包、CLI 与只读列表（含筛选）/
  单次详情 / 逐日净值与双曲线回撤 / 逐日持仓明细 / 执行事件账本明细 / 平仓交易明细 /
  双结果包离线对比 API）；
- 实时行情推送（当前 WebSocket 只推委托 / 成交 / 持仓 / 账户 / 合约 / 报价，tick 未进推送通道）；
- 行情库的运维入口：`python -m app.cli.market_store merge --month ...`（delta 合并）、
  `python scripts/build_meta.py`（`_meta` 重建，`--with-symbols` 另生成标的索引）；
- 历史同步的 HTTP 任务端点（当前是 CLI，配合系统计划任务运行）；
- 策略管理、交易质量分析与月度下钻；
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
