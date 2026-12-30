# AGENTS.md

本文件定义本仓库（工作区根目录）的**项目定位**与协作约定，供 AI 助手和后续维护者遵循。
人类可读的使用说明见 [README.md](README.md)。

## 1. 项目定位

**单人自用的量化研究与回测平台**：浏览器访问，Python 后端 + TypeScript 前端，
用于策略研究、回测与结果查看。

- **使用者**：只有维护者本人；单用户、无认证，本机或受信网络访问。
- **边界**：不接真实柜台，交易链路只到纸面（Paper）与回放；数据账号自备，不对外分发。
- **策略形态**：允许两种——模型本身就是策略；或规则 + 模型给出参数，由规则判断是否执行。
- **AI 的位置**：AI 技术结合是关键方向，现阶段只用于研究辅助；稳定盈利之前由人守卫，不做自动拦截。
- **与 vnpy 的关系**：项目起源于 vnpy 的 Web 迁移，迁移已收口；`vnpy/` 源码不再迁移，
  只作历史参考（不修改、不纳入版本管理、不作为运行依赖）。已落地的部分是现在的基架。

目标架构：

| 层 | 技术选型 |
| --- | --- |
| 后端 | Python 3.12 · FastAPI · SQLAlchemy 2.0（异步）· Pydantic v2 |
| 前端 | TypeScript · React 19 · Vite · React Router · axios · zustand |
| 数据库 | 默认 PostgreSQL；SQLite 作为可选本地轻量模式（通过 `DATABASE_URL` 切换，测试用内存库） |
| 部署 | Docker Compose：PostgreSQL + 后端 + Nginx 托管前端 |

仓库中的 `vnpy/` 子目录是**原始 vnpy 源码，仅作历史参考**：不修改、不纳入版本管理
（`.gitignore` 已忽略）、不作为本项目的运行依赖。所有新代码写在 `backend/` 与 `frontend/`。

### 当前阶段

- 基架已就绪：分层、统一响应契约、请求追踪、数据库结构（`schema.sql`）、异步事件总线、
  领域对象、网关 / 数据源端口、OMS 与交易运行时、Parquet 行情库（DuckDB）、
  交易 / 行情 API、历史数据导入 CLI、测试与 Docker；
- 前端 newone V1 已完成 WEB01（#161）的工作台、市场与研究分组导航、五个独立地址和底部设置入口。
  WEB14–16、WEB18（#174–176、#178）已接入只读回测中心、任务详情、独立报告与成功任务的
  明确运行引用。报告和任务分开查询，禁止按时间或配置猜测关联。#151 已接入策略版本目录、
  共享日线配置、草稿和恢复副本、预检与确认提交、原意图重放、直接来源复跑、权益图与四类
  账本、按有序运行标识对比和首次差异定位。验收见 `docs/design/2026-12-27-newone-workflow.md`。
  #152 已接入桌面折叠与窄窗菜单、顶栏、分隔线与专注模式、可复访的报告和有序对比，
  以及 `GET /api/v1/market/instruments`、历史日线 / 分钟图和数据详情。目录仅统计已发布的
  `ts_major`，主数据不可用时保留行情键和覆盖。验收见 `docs/design/2026-12-27-newone-layout.md`。
  #153 已统一系统 / 手动主题、三档表格密度、涨跌配色、原值排序和行情 / 权益图读数。
  MA5/10/20/60 按完整分页内的实际收盘序列预热。报告月收益直接取自已发布结果包。
  验收见 `docs/design/2026-12-28-newone-visual.md`。
  #154 已接入命令与快捷键、全局任务进度和轻量通知、继续研究、收藏、首次引导、最近五条与
  报告预览。任务和报告分别翻页，仅按成功任务明确引用的运行标识合并。数据页复用既有全库概览。
  验收见 `docs/design/2026-12-28-newone-workbench.md`。#155 已接入自选与最近、技术指标、
  按标的和周期保存的标注与选区、覆盖日历、来源追踪和多标的质量检查。分钟选区只带日期
  进入日线配置。只读 `GET /api/v1/market/inspection` 与 `GET /api/v1/market/maintenance`
  不修复行情库。验收见 `docs/design/2026-12-28-newone-market.md`。
  #156 已接入最近导入与实际范围、维护建议及返回重查、按区间检查状态筛选、配置与失败 /
  中断任务的只读核查。#227 发布待核对时阻止新提交，仅凭同一任务的服务端终态解除。
  验收见 `docs/design/2026-12-29-newone-data.md`。
  #157 已接入按版本核对的策略说明、本机参数方案、最近五份与分页历史、跨页有序对比和
  下架版本只读追溯。载入方案时重查声明，窗口单独填写。版本下架后复跑须明确重选并重新预检。
  验收见 `docs/design/2026-12-29-newone-strategies.md`。
  #158 已接入回测中心首份报告预览、确认受理后的字段记忆、占用任务与原配置往返、
  经确认的任务取消、清理等待和发布竞争重查。费用和滑点按完整标的键隔离。
  发布待核对标识跨刷新保留，仅由同一任务的服务端终态解除。验收见
  `docs/design/2026-12-29-newone-backtests.md`。
  #159 已接入双曲线三类回撤定位、按月下钻、日线执行标记和批次图层。
  `GET /api/v1/backtests/{run_id}/replay` 单独核验并返回同次读取的日线，
  只有该入口读取当前行情。原报告、账本和有序对比仍可独立离线查询。
  验收见 `docs/design/2026-12-30-newone-reports.md`。
  #160 已接入六类本机设置、启动恢复、通知与局部重试。恢复默认仅重置偏好。
  系统状态按存活、数据库、实际行情查询、提交反馈与任务分列。禁止试提交探测写权限或重连补交。
  验收见 `docs/design/2026-12-30-newone-settings.md`。#148 / #149 首版验收覆盖只读写入门禁、
  从策略发起回测、跨标签找回原任务、单参数复跑和有序对比，见
  `docs/design/2026-12-30-newone-v1-acceptance.md`。范围追溯见 `docs/design/newone-v1-tickets.md`；
- 回测 V2 已落地：唯一引擎在领域层原地升级（OHLCVA bar、环境持有交易日历 / 合约交易规格 /
  可交易性、逐日快照 / 执行账本 / 平仓交易），服务层完成真实日线适配、报告层盯市与双曲线回撤、
  版本化六文件结果包（原子发布、不覆盖，schema v3，记录生效策略参数；旧 v1 / v2 只读兼容）
  与 A–E 指标，入口为 `python -m app.cli.backtest run|show|strategies|compare`、执行前
  实验预览 `python -m app.cli.backtest experiment preview`（显式选择策略版本、有限参数
  候选、固定运行条件、样本内 / 样本外区间、目标指标与排序方向；规范化去重并稳定列出
  有效 / 无效组合及字段原因，零有效组合停止；区间端点按参考交易日历校验、拒绝同日交界 /
  重叠 / 逆序 / 非法边界；只读参考日历与 `instruments` 元数据，不执行策略、不读取候选
  或样本外价格；成功在独立实验根目录原子发布不可变预览记录且不覆盖已有记录或结果包，
  失败不写记录；详见 ADR-0016）与样本内批量执行 `python -m app.cli.backtest experiment run`
  （按已发布预览的稳定顺序逐个重算校验并执行有效组合，无效组合保留原因且标记未执行；
  每组独立初始化账户与策略实例，复用单标的日线运行、归属校验与原子发布规则，只校验并
  读取样本内区间；单组失败保留失败原因并继续其他组合，不留下半成品、不覆盖已有结果；
  在实验根独立原子发布含参数 / 阶段 / 状态 / 成功运行标识 / 行情快照 / 指标 / 失败原因
  的不可变 `experiment-run.json`，未执行与失败可区分；详见 ADR-0016）与样本内指标排序
  `python -m app.cli.backtest experiment rank`（只读发现已发布运行记录与结果包，逐包核对
  实际行情快照、固定运行条件、策略参数、样本内区间与结果包运行环境及指标记录一致性，异常
  列明并停止跨条件排序、不静默删除不匹配项；仅已完成且目标指标有定义的组合按指定方向以原
  数值精度排序，同值按规范化参数顺序稳定展示，真实零值参与，失败 / 未执行 / 无定义组合保留
  原状态与排除原因；无可用组合明确说明且不自动选备用参数；不访问行情库 / 数据库、不执行策略、
  不改写已发布文件；详见 ADR-0016）、候选参数显式选择冻结
  `python -m app.cli.backtest experiment freeze`（只读发现已发布运行记录及其引用预览，按当前
  策略声明与固定回看窗口重算核对预览、运行记录、排序与结果包一致性；必须显式给出候选序号与
  非空选择依据，拒绝缺失依据、非当前实验序号、失败 / 未执行 / 无定义 / 无合格候选与排序异常，
  绝不自动回退排名首位或备用参数；在独立实验根原子发布不可变 `experiment-freeze.json`，固定
  策略版本、规范化参数、固定运行条件、样本内 / 样本外区间、目标指标与单位、排序方向、样本内
  结果运行标识 / 行情快照 / 序号 / 名次 / 指标原值及选择依据；不访问行情库 / 数据库或样本外
  价格，只追加不覆盖，只修改样本外价格不改变冻结内容；来源复核与策略描述符校验拒绝策略定义
  变化或参数篡改，不静默替换已冻结候选；详见 ADR-0016）与只读查回
  `python -m app.cli.backtest experiment show-freeze`（按冻结标识发现唯一记录并打印所选内容，
  不要求当前策略声明仍一致、不改写任何文件；未知 / 冲突 / 损坏 / 未知版本拒绝；详见
  ADR-0016）与独立样本外回测 `python -m app.cli.backtest experiment run-out-of-sample`
  （只能从有效冻结记录启动，禁止临时覆盖版本 / 参数 / 环境条件 / 区间；启动前只读复核冻结、
  当前策略版本与描述符、引用运行 / 预览、样本内排序与结果包一致性，缺少版本或校验失败即停止、
  不自动换参且不写文件；按冻结样本外区间新建账户、策略实例、指标、观察窗口与风险状态，
  只用本区间日线重新预热，复用行情归属校验与日线执行规则独立发布快照 / 结果包，与同配置
  单独运行后段一致；追加不可变 `experiment-out-of-sample-run.json` 记录冻结与运行引用、
  策略参数、条件、区间、目标指标、状态及成功运行标识 / 快照 / 指标或失败原因；不改写样本内
  文件、排序、冻结或单次运行未执行声明；详见 ADR-0016）与只读分段报告
  `python -m app.cli.backtest experiment report`（按冻结标识只读关联冻结依据、样本内选择与
  全部样本外验证尝试，核对来源一致后分段列出两段实际区间 / 会话数 / 运行标识 / 快照 / 参数 /
  指标与单位，区分未执行 / 失败 / 成功零交易 / 有交易并保留短样本、无定义原因与真实零值；
  不访问行情库 / 数据库 / 当前策略声明、不执行策略、不发布新记录，不计算跨区间差值、不拼接
  资金曲线、不自动判定通过或淘汰，报告前后原记录与结果包字节不变；详见 ADR-0016）与失败
  重试 / 只读重试历史 `python -m app.cli.backtest experiment retry|retry-history`（按阶段、
  原尝试标识与样本内组合序号定位最新失败尝试，保留原参数 / 固定条件 / 区间 / 失败原因并追加
  独立不可变 `experiment-retry.json`、显式关联前一次尝试；只允许重试链最新失败项，不覆盖
  旧记录或已完成结果，不提供版本 / 参数 / 条件 / 区间 / 冻结覆盖入口；样本内重试复核排序与
  结果包并继续遵守已完成组合行情快照一致性，发布前快照不一致即记录失败且不产生结果包；样本外
  重试必须复核有效冻结记录及来源，复用冻结候选与原样本外区间，缺少冻结或配置被更改即拒绝且
  不自动换参；成功记录独立运行标识 / 快照 / 指标，失败保留原因且无结果字段；重试链严格线性，
  拒绝分叉 / 环 / 断链 / 损坏 / 篡改；只读历史不访问行情库 / 数据库 / 当前策略声明或结果包、
  不执行策略、不改写文件；详见 ADR-0016）与验证区间复用 / 调参追溯
  `python -m app.cli.backtest experiment interval-history`（只读扫描全部已发布冻结、样本外
  运行与失败重试记录，按请求的样本外验证区间归组并逐项核对严格解析、标识唯一、引用与固定
  配置一致、重试链线性及同一请求区间实际会话一致；标明区间是否已复用及原因，列出相关
  实验 / 冻结 / 验证记录，区分首次验证、原配置失败重试、看过样本外结果后的改参复验、
  改参复验（此前尚无已完成样本外结果）与同配置重复验证，改参复验列出相对前一验证的策略 /
  参数变化；失败不标成功，新建实验、更换候选或追加尝试不抹掉历史，进程重启后可只读查回；
  不访问行情库 / 数据库 / 结果包 / 当前策略声明、不执行策略、不改写文件；标记仅作研究
  提示，不自动禁止实验、不调整排序、不替研究者作出取舍；详见 ADR-0016）；口径见
  `docs/design/2026-12-21-回测V2设计与指标口径.md`。结果包只读查询 API
  `GET /api/v1/backtests/{run_id}` 从 `BACKTEST_RESULT_ROOT` 按运行标识发现并返回单次详情
  （不把标识拼入路径、不访问行情库或数据库、不重算指标、无写接口；详见 ADR-0008），
  并提供稳定排序分页的只读列表 `GET /api/v1/backtests`（支持按策略标识 / 版本 / 标的 /
  运行创建时间组合筛选，隔离损坏 / 未知版本 / 标识冲突条目并按请求标识记日志；详见
  ADR-0009、ADR-0010），按会话时间升序分页的逐日净值与双曲线回撤明细
  `GET /api/v1/backtests/{run_id}/daily`（原样返回落盘字段与两条曲线独立的峰值 / 回撤，
  保留无定义原因与零值；详见 ADR-0011），以及按会话时间升序、同会话保留原始批次顺序的
  逐日持仓明细 `GET /api/v1/backtests/{run_id}/positions`（原样返回落盘持仓字段，多批次
  不合并；详见 ADR-0012），以及按账本序号升序、保留同会话执行次序的执行事件账本明细
  `GET /api/v1/backtests/{run_id}/executions`（原样返回落盘事件字段，非成交事件缺失值
  保持 `null`；详见 ADR-0013），以及按原始平仓顺序、逐笔保留部分平仓的平仓交易明细
  `GET /api/v1/backtests/{run_id}/trades`（原样返回落盘交易字段、费用与持仓跨度；
  详见 ADR-0014），以及按基准 A / 候选 B 运行标识离线对比两个已发布结果包的
  `GET /api/v1/backtests/compare`（复用 CLI `compare` 的只读校验与计算，返回两侧身份、
  条件与策略差异、可比性、六项指标原值与差值、首次执行差异，不泄露本机路径；
  详见 ADR-0015），并以真实生命周期 HTTP 验收双均线 A/B 复跑对照（A 5/20 提交、
  复制请求仅改快周期并附 `source_task_id` 提交 B，快照相同、首次执行差异在第 22
  个会话 `b_missing`，同输入 CLI 核对快照 / 执行 / 日线 / 绩效一致），并按默认只读 /
  显式写入两套部署配置验收权限边界与停服资源释放（默认只读下策略目录、预检与原七类
  查询可用、提交拒绝且无写入；显式写入仅结果卷可写、行情卷只读，任务完成停服后后台
  线程 / 引擎 / 行情读取资源与执行名额释放；OpenAPI 六个入口与 Compose 部署示例一致）。
  行情库 schema v3 带行级
  `ingest_batch_id` 无复权归属与 `_meta` 批次账本，回测在策略调用 / 发布前严格校验归属
  （旧 `NULL` 行拒绝）；真实库迁移与切换待 #69 盘点方案及维护者明确批准。
  首版只交付单标的日线文件结果包、CLI、执行前实验预览、样本内批量执行、样本内指标排序、
  候选显式选择冻结、独立样本外回测、只读分段报告、失败重试与只读重试历史、验证区间复用与
  调参追溯（只读历史），以及只读列表（含筛选）/ 单次详情 / 逐日净值、持仓 / 执行事件账本 /
  平仓交易明细 / 离线对比 API、离线策略目录 API `GET /api/v1/backtest-strategies`、
  离线配置预检 API `POST /api/v1/backtest-tasks/validate`（返回规范化请求与实际最小
  观察窗口；缺项、重复键、未知字段、布尔冒充整数、非有限 / 非法十进制、非法 MIC、
  非法日期与交易规格边界返回字段级 422，拒绝路径 / 数据库 / 代码 / 撮合 / 风险覆盖项
  且不回显提交值，显式 `price_tick` 与省略保持可区分；不访问数据库 / 行情库 / 结果根、
  不写任务、不占名额）、任务提交入口 `POST /api/v1/backtest-tasks` 的写入门禁、任务
  受理记录、后台执行与结果发布核对（复用同一预检并校验必填 `Idempotency-Key`
  （1–128 个 ASCII 字母 / 数字 / 点 / 下划线 / 连字符），配置或请求头错误返回字段级
  422 且拒绝不消耗提交键；按 `BACKTEST_TASKS_ENABLED`（默认关闭）与
  `BACKTEST_RESULT_ROOT` 可写性返回可区分的 503，不创建旁路目录、不访问数据库 /
  行情库，原七类只读查询不受影响；通过门禁时在结果根取得唯一执行名额，把任务标识 /
  规范化请求 / 提交键 / 初次提交 `request_id` / 创建时间原子持久化到隐藏 `.backtest-tasks.json`
  （schema `backtest.tasks` v2），同键同配置重放返回原任务（运行中与终态均 200 且结果
  至多一份，忽略对象键顺序与十进制尾零，不要求原策略仍可用；同键异参或显式
  `price_tick` 改为省略返回 409）、运行中活动名额被占返回 `409 BACKTEST_TASK_BUSY` 与
  `error.details.active_task_id`，活动任务发布待核对时新提交返回
  `503 BACKTEST_TASK_RECOVERY_REQUIRED`（同样给出活动任务标识与脱敏原因），不排队、
  不写状态、不消耗提交键，原任务结束不自动
  补跑且刚被拒的键可重新提交为新任务；独立物理结果根互不占位，既有 CLI 与实验
  命令不参与 API 调度；同一物理结果根的等价路径按解析后路径共享状态锁与执行名额，
  多进程并发提交在状态锁内先复核重放 / 异参冲突再判忙、取得名额后复读最新记录，
  计算期间另一进程可只读查询且状态更新不丢失；终态保存时在同一状态锁内释放名额；
  写入失败 503 不确认受理，
  任务状态文件损坏 / 未知 schema 或版本 / 重复键 / 非法记录不变量 / 状态路径为目录
  或符号链接等非普通文件时拒绝读写并返回 503，不覆盖原内容为空集合、不回退其他目录、
  不改写链接目标，原只读结果查询仍可用；刷新与原子替换边界进程退出后恢复时只存在
  完整旧版或完整新版，已确认提交键与任务保持对应、终态与去重记录不消失；
  执行器启动失败记 `failed`（开始时间为空、无运行
  标识）并释放名额；开启写入时应用生命周期启动单后台线程，请求断开后仍用独立数据库
  引擎 / 会话与 `MarketStore` 推进阶段（准备 / 加载 / 模拟 / 打包 / 发布，失败保留实际
  阶段并返回稳定原因、可修正字段或标的区间，计算 / 打包异常保留实际阶段与脱敏说明，
  持久记录创建 / 开始 / 更新 / 结束 UTC 时刻，未开始或未结束的时间字段保持为空，
  终态后不再改写；按交易会话报告进度（日历确定前总数为空、逐日快照单调推进并含末根
  不调用策略的会话、阶段切换刷新，计算完成到发布间仍不暴露运行标识），只读任务与结果
  查询不触发恢复、发布或重算且不改变结果，后台计算期间仍可响应，
  任务详情固定初次提交 `request_id` 不被轮询覆盖，日志不记凭据或完整提交键，不产生
  结果且旧包不变），发布前原子保存预分配运行标识 /
  清单摘要 / 实际规格，调用同卷原子发布并核对唯一完整 v3 结果包后才记 `succeeded` 与暴露
  `run_id`；执行 / 明确发布失败不暴露运行标识并释放名额（明确发布失败保留 `publishing`
  阶段与稳定原因，确认无对应可见结果包时不覆盖旧包），发布结果不明保留 `publishing`、
  发布意图与 `recovery_required`、不暴露 `run_id` 并占用名额；结果发现忽略隐藏状态
  文件）与任务取消入口 `POST /api/v1/backtest-tasks/{task_id}/cancel`（写入门禁下
  `accepted` 直接取消为 `cancelled` 返回 200、`started_at` 为空 / `finished_at` 有值 /
  无结果并释放名额，重复取消幂等；`running` 受理为 `cancel_requested` 返回 202 并保留
  名额，工作单元在行情读取前后、会话边界与打包前后检查取消并安全停止为 `cancelled`
  （保留阶段进度、无可见结果、恢复名额，取消后计算报错仍按 cancelled 收尾；取消先于
  发布意图持久化时在最后检查点停止且不产生结果包，发布意图先持久化时取消 409 且
  已发布结果保持完整；停止前重复取消 202、停止后 200；清理前新提交 409 忙）；未知
  标识 404，`publishing` 与终态 409 `BACKTEST_CANCEL_TOO_LATE`；迟到回调不再迁移且
  后续任务可执行，不删除任务 /
  结果 / 历史）与正常停服收尾（先停止受理新任务，新提交 503 且不写状态；未启动任务
  直接取消为 cancelled、计算中任务受理取消并在检查点收尾为 cancelled、已进入发布的
  任务等待完成且不改写已有结果包，退出后释放后台线程 / 引擎会话 / 行情读取资源与
  名额，重启后可读回原终态并提交下一次任务）与恢复核对（应用启动、执行器异常退出
  释放名额后及再次接单前以非阻塞取得执行名额确认原执行者已退出，不凭进程号或超时；
  其他进程仍持锁时不接管、只读查询不触发恢复；`accepted` / `running` 记
  `interrupted` 保留阶段进度与脱敏原因、`cancel_requested` 收尾 `cancelled`、
  `publishing` 按实际可见结果核对唯一匹配包补记 `succeeded` 并沿用原 `run_id` /
  确认无包记 `interrupted` / 无法确认保留待核对（结果恢复为唯一可信包后重启或再次接单
  重新核对并认回原包、解除阻塞，单纯 GET 不修复）、不自动续跑或补结果包；同键重启后
  仍指向原任务、重复恢复不改终态、另一进程可取消运行中任务）与只读历史任务列表
  `GET /api/v1/backtest-tasks`（按状态 / 策略标识 / 标的复合键交集筛选后再分页，
  按创建时间降序、同刻任务标识升序；返回身份 / 标的 / 策略版本 / 状态 / 阶段 /
  进度 / 时间 / 成功运行标识摘要，可定位任务详情；非法筛选或分页返回字段级 422；
  不要求写开关或执行器，不访问数据库 / 行情库，不触发恢复 / 发布 / 重算或写状态，
  无结果任务不进入结果列表且 CLI 历史包不补造任务记录）与只读任务详情查询
  `GET /api/v1/backtest-tasks/{task_id}`（未知标识返回 404，
  不将标识拼入路径；成功任务按 `run_id` 复用原只读结果接口离线复盘且不改写六类产物，
  CLI 历史包不补造任务记录，结果包移走或损坏保留原 404 / 409 而任务仍记录曾经成功，
  失败任务无结果入口），任务详情 `request` 可复制用于复跑（提交时省略 `price_tick`
  则详情也省略该字段，复制出的配置可直接提交；成功 / 失败 / 取消 / 中断终态任务均可
  复制修正后以新键独立复跑，旧诊断与无结果状态不变，无需伪造旧 `run_id`）；新键提交
  可带 `source_task_id` 或 `source_run_id` 保存唯一直接来源，不合并来源配置、不继承
  账户 / 持仓 / 进度 / 反馈 / 旧错误 / 更早来源，按当下元数据与行情重验并生成新任务
  与新运行、不改写原记录或包；`source_task_id` 须已存在且终态（未知 404、未结束 409
  `BACKTEST_SOURCE_NOT_TERMINAL`），`source_run_id` 可指向无任务记录的 CLI v3 结果包
  及旧 v1 / v2 结果并沿用结果接口校验（未知 404 `BACKTEST_RESULT_NOT_FOUND`、损坏 /
  重复 / 不支持版本沿用结果查询的 409 错误码，拒绝不写状态 / 不占名额 / 不消耗键，
  不补造来源任务）；旧 v1 / v2 未记录项保持未知，不推断参数、不默认切换策略版本，
  缺必填配置返回 422 且不消耗键，显式补齐后可创建独立新任务，旧包逐字节不变，可从
  结果详情显式还原配置提交并用对比接口核对新旧条件（改快照或交易规格判不可比且
  不产生实验记录）；
  同键重放不重新解析来源，双来源或缺必填配置返回 422，同键改参或改源返回 409，
  未配置可用执行器时通过门禁仍返回 `503 BACKTEST_TASK_STORAGE_UNAVAILABLE`
  （受控执行器仅测试注入或禁用），尚未接入数据库结果表或任务调度；
  纸面 / 回放网关与 OMS 交易链路尚未开始；
- `items` 是占位示例模块（跑通 model → schema → crud → service → api；前端数据层与页面待重建），
  落地第一个真实业务模块时可删除或替换；
- 尚未包含：实时行情推送（tick）、任务队列、CI/CD（详见 README「尚未包含」）；
  认证授权、多租户、合规审计**明确不做**（单用户、无认证）。

## 2. 目录职责

```text
backend/app/
├── api/         路由层：参数解析、依赖注入、调用 service、返回 schema
├── cli/         命令行入口（`python -m app.cli.<name>`）：db.py 建库（部署启动第一步）、market_history.py 行情导入、backtest.py 回测 run/show/strategies/compare 与 experiment preview/run/rank/freeze/show-freeze/run-out-of-sample/report/retry/retry-history/interval-history
├── services/    业务层：事务边界、业务规则、异常转换、跨 CRUD 编排；market_store.py 是 Parquet 行情库唯一入口；backtest/ 是回测运行、结果包、发布、指标、只读查看、离线对比、离线策略目录与配置预检 / 实验预览 / 样本内批量执行 / 样本内指标排序 / 候选选择冻结 / 独立样本外回测 / 分段报告 / 验证区间复用与调参追溯 / 留痕
├── domain/      领域层：按业务概念拆分的纯 Python 模型（enums / market / orders 等），不镜像 vnpy 目录
├── integrations/ 外部系统端口与适配器：异步网关 Gateway / 历史数据源 DataFeed（CSV / TuShare / XT）
├── crud/        数据访问层：纯数据库读写，不提交事务
├── models/      SQLAlchemy ORM 模型（新增后需在 models/__init__.py 注册）
├── schemas/     Pydantic 请求 / 响应契约
├── core/        配置、数据库、日志、异常等基础设施
├── middleware/  请求上下文（request_id、访问日志）
└── utils/       无业务含义的通用工具

frontend/src/      # newone 研究工作区
├── main.tsx / App.tsx   createBrowserRouter 与应用外壳
├── routes/      index.tsx（路由注册）、navigation.ts（侧栏与工作台共用入口清单）
├── components/  侧栏与顶栏、系统设置、状态和通知、行情图、标的目录、配置抽屉、策略说明与参数方案、版本历史、报告选择、数据检查、任务、草稿、权益图与账本
├── pages/       WorkbenchPage、MarketPage、ResearchPage、StrategiesPage、BacktestsPage、BacktestReportPage、BacktestComparePage
├── api/         client.ts（axios 实例 + 错误归一）、health.ts、backtests.ts、workflow.ts、market.ts、marketRead.ts
├── hooks/       useApiHealth.ts、useBacktestQuery.ts、useTaskDetail.ts、useWorkflow.ts、useLayout.ts、useWorkbench.ts、useMarketPreference.ts
├── stores/      appStore（toast / 连接状态）、preferencesStore、workflowStore、workbenchStore
├── types/       api.ts（Page / ApiErrorPayload）、backtest.ts、workflow.ts、market.ts
├── utils/       errors.ts、backtests.ts、configuration.ts、researchStorage.ts、submissionMemory.ts、strategyPlans.ts、ledger.ts、market.ts、financial.ts、chart.ts、workbench.ts、indicators.ts、drawings.ts、watch.ts
├── styles/      tokens.css、base.css、workspace.css、backtests.css、research.css、market.css、workbench.css
└── vite-env.d.ts
```

依赖方向必须单向：`api` / `cli`（入口层）→ `services` → `domain` / `crud` → `models`，`schemas` 被各层引用；
`domain` 除指标容器（`numpy` / `TA-Lib`，见 `domain/indicators.py`）外只依赖标准库，
禁止反向依赖 app 的其他层或框架。

文档现状：根目录 README / AGENTS / `GLOSSARY.md`；`docs/agents/`（协作约定）、`docs/design/`（设计，含回测 V2 设计与指标口径、回测工作流 Spec 与验收记录）、`docs/adr/`（决策记录 0001–0016）、`docs/research/`（调研）、`docs/data-quality/`（数据核查）、`docs/demo/terminal-full.html`（UI 基线）。
新的重大取舍先写一条 `docs/adr/` 决策记录并同步相关设计与术语。

## 3. 后端约定

- 只有 service 层可以 `commit` / `rollback`；crud 层只 `flush`。
- 业务异常继承 `AppException`（或 `NotFoundError` / `ConflictError` 等），由全局处理器统一返回：
  `{ "error": { "code", "message", "details" }, "request_id": "..." }`。
- 列表接口统一使用 `Page<T>`：`items / total / page / page_size / pages`。
- 数据库结构只有**一个事实来源**：`backend/schema.sql`（由 `app/models` 的 SQLAlchemy 元数据渲染）。
  改表 = 改模型 + `python scripts/gen_schema.py` 重新生成 `schema.sql` + 对已在运行的库执行对应 `ALTER`，不需要迁移历史。
  建库走 `python -m app.cli.db`（PostgreSQL 执行 schema.sql，幂等；SQLite 本地模式用
  `Base.metadata.create_all`）；运行时不依赖 `create_all` 建正式库。
  `schema.sql` 与模型不一致由测试 `tests/test_schema_consistency.py` 直接拦下。
- **行情（K 线）不在这套结构里**：1m / 日线是 Parquet 数据集（`Settings.market_root`，
  默认 `D:/data/market`），结构事实是数据集自带的 `_meta/schema.json`，读写入口只有一个
  `app/services/market_store.py`（DuckDB）。行情不写 PostgreSQL，因此没有 bars / ticks 表，
  改行情结构 = 改 Parquet 布局 + 重建数据集，不动 `schema.sql`。
  当前 `schema_version` 为 3：K 线 `ts` 一律是 **UTC 收盘时刻**（1m 为分钟结束，
  日线为交易日 15:00 Asia/Shanghai = 07:00 UTC），物理上仍是 naive UTC 墙钟，
  `MarketStore` / API 边界返回 aware UTC；数据源适配器必须输出收盘时刻，不得再把源结束时间回退。
  行末追加可空 `ingest_batch_id`，新写入必须带结构化无复权证据并在 `_meta/ingest_ledger`
  记账（旧行 / 迁移行 `NULL`，回测严格拒绝）；真实迁移须等 #69 与维护者批准。
- 配置只从 `app.core.config.Settings`（环境变量 / `backend/.env`）读取，不硬编码密钥或环境差异。
- 新 endpoint 在 `app/api/v1/router.py` 注册；跨 endpoint 复用的依赖放到 `app/api/deps.py`。
- 字段命名遵循 vnpy 领域术语（gateway / contract / order / trade / position / tick / bar / strategy），
  数据库与 API 使用 snake_case；代码标识符英文，注释与文档中文。
- **交易场所一律用 ISO 10383 MIC**：`Exchange` 的成员名与取值都是 4 位 MIC（`XSHG` / `XSGE` /
  `BJSE`，上期所是 `XSGE` 不是 `XSHF`、上金所是 `SGEX`），`instrument_key` 形如 `rb2410.XSGE`。
  数据源的厂商缩写（TuShare 的 `SHF` / `CFX`、迅投的 `SF` / `IF`）只允许出现在
  `integrations/datafeeds` 的映射表里，不得进入领域对象、数据库或 API。
- 新代码不使用 vnpy 的 `vt_` 前缀；跨网关复合键统一为 `instrument_key` / `order_key` /
  `trade_key` / `position_key` / `account_key` / `quote_key`（跨网关复合键约定）。

## 4. 前端约定

- 类型与后端字段保持 snake_case，不额外增加映射层。
- HTTP 调用集中在 `src/api/`，错误由 `src/api/client.ts` 的 axios 拦截器统一转换为 `ApiError`。
- 用户可见反馈通过 `useAppStore().pushToast(message, tone)`，不要每个页面各写一套提示
  （外壳 `ToastRegion` 统一展示）。
- 默认保持轻量依赖（React / Router / axios / zustand）；引入 UI 库、数据请求库或 Redux 时先说明理由。
- 使用路径别名 `@/`；页面级逻辑放 hooks；前端业务目录见第 2 节。
- 新增页面：`pages/XxxPage.tsx` → `routes/index.tsx` 注册 → 需要时在 `routes/navigation.ts` 中增加入口。
- 行情图表统一使用 TradingView Lightweight Charts（图表库选型）；
  不引入 pyqtgraph/Qt 或其他图表库；图表组件只负责渲染，数据通过 `api/` + `hooks/` 获取。

## 5. 工程原则

1. **Web 原生设计**：以 FastAPI 异步服务、REST、数据库持久化为中心；事件引擎用 asyncio；
   外部系统走 `integrations` 端口 + 适配器；禁止在 `domain` 引入框架依赖。
2. **不擅自引入 vnpy 依赖**：`backend/pyproject.toml` 不依赖 vnpy；数值依赖只允许进入
   `domain/indicators.py`（`numpy` / `TA-Lib` 是数值依赖例外）；若确需复用某个纯 Python 模块，
   先说明原因与方案，再改动依赖。
3. **控制范围**：默认不主动实现交易、行情、回测、策略等业务逻辑，任务明确要求时再做；
   保持骨架可运行、可测试。
4. **保持契约稳定**：改动统一错误结构、分页结构或认证方式属于架构级变更，需要同步更新前后端、
   README 与测试。

## 6. 常用命令

```bash
# 后端（当前工作区已初始化 backend/.venv）
# Windows 工作区：解释器与工具在 .venv/Scripts/；Linux / macOS 换成 .venv/bin/
cd backend
.venv/Scripts/python -m app.cli.db                 # 按 schema.sql 建表（幂等）
.venv/Scripts/python -m app.cli.market_store merge --month 2026-09 --dry-run  # delta 合并
.venv/Scripts/python -m app.cli.backtest run --help   # 真实日线回测（参数全部显式；见 README）
.venv/Scripts/python -m app.cli.backtest show <结果目录> # 只读查看结果包
.venv/Scripts/python -m app.cli.backtest experiment preview --help # 执行前实验预览（只核对配置与参考日历）
.venv/Scripts/python -m app.cli.backtest experiment run-out-of-sample --help # 独立样本外回测（只按冻结记录启动）
.venv/Scripts/python -m app.cli.backtest experiment report --help # 样本内与样本外分段报告（只读关联）
.venv/Scripts/python scripts/build_meta.py         # 重算行情库 _meta（几秒）
.venv/Scripts/python scripts/gen_schema.py --check # schema.sql 与模型是否一致
.venv/Scripts/uvicorn.exe app.main:app --reload     # http://127.0.0.1:8000/docs
.venv/Scripts/pytest.exe
.venv/Scripts/ruff.exe check .
.venv/Scripts/mypy.exe app

# 前端
cd frontend
npm run dev                                  # http://127.0.0.1:5173，/api 代理到 8000
npm test                                     # 主导航、回测配置、幂等恢复、身份关联与复盘
npm run typecheck
npm run build

# 容器（PostgreSQL + 后端 + Nginx 前端）
docker compose up --build                    # 前端 http://localhost:8080
```

## 7. 质量门槛

- 后端改动后至少执行：`ruff check .`、`mypy app`、`pytest`；涉及模型时同步 `backend/schema.sql`。
- 前端改动后至少执行：`npm run typecheck`、`npm run build`。
- 新增接口 / 业务规则必须有测试；测试使用独立的 SQLite 内存库，不依赖本地数据库服务。
- 修改后如做了端到端验证，应停掉自己启动的开发服务，避免端口占用。
- 不提交 `.env`、`.venv`、`node_modules`、`dist`、`backend/data` 与各类缓存（见各目录 `.gitignore`）。
  任何凭据只通过环境变量注入，不写入代码、日志或文档。

## 8. 与维护者协作的纪律

> 2026-12-12 维护者要求写入（对应一次返工复盘），是本文件里少数**有明确拍板记录**的章节之一。

这几条来自一次真实的返工，写进来是为了不再犯。核心一句话：
**不要用间接证据代替直接验证**——该问人的话去查文档，该查仓库的事去凭印象。

1. **全局指令先盘点，再动手。**
   遇到「改全仓 / 删表 / 去掉某个机制 / 按某个设计对齐代码」这类指令，先用实体名做
   全仓 `grep`（`.py`、`.ps1`、`.yml`、`Dockerfile`、`.md`、`frontend/`），先给出
   **受影响文件清单 + 总数**，再动手；改完再 grep 一次，证明活引用为 0。
   判断范围的标准是「哪些文件提到它」，不是「它属于哪一层」——只按目录印象改，
   必然漏掉脚本、`.ps1` 与文档。反例：删 `bars_1m` 时只改了 `app/`，漏掉
   `scripts/verify_parquet.py`（4 处查已删表，跑即崩）和 `move_pgdata.ps1`。

2. **规则先验授权，不默认执行。**
   `AGENTS.md` 里的强制条款**不等于**维护者拍板。执行前先确认有没有维护者的拍板记录；
   没有记录的，先问一句「这条是你定的吗」，再决定做不做。
   反例：把「新增表必须写 Alembic 迁移」当铁律执行了很久，而它从未被拍板。

3. **表结构、建库 / 迁移机制、新增依赖或目录，由维护者选。**
   给选项与推荐，不替他做决定。实现层面的小决定可以自己定，但必须单列汇报。
   反例：维护者只说「删库」，就自己选了「用 Alembic 迁移删并写 downgrade」；
   只说「去掉迁移机制」，就顺手定了 `schema.sql` + `gen_schema.py` + `init_db.py` 三件套。

4. **汇报固定两节。**
   「你的要求 → 我做了什么」与「我替你做的决定 → 依据」。不要把技术选择混进执行结果里，
   让人误以为是你要求的。

## Agent skills

### Issue tracker

Issues and specs live as GitHub issues in `plake113/vnpy-web`; use the `gh` CLI. See [docs/agents/issue-tracker.md](docs/agents/issue-tracker.md).

### Triage labels

The five canonical triage roles keep their default label strings. See [docs/agents/triage-labels.md](docs/agents/triage-labels.md).

### Domain docs

single-context: 全仓共用一份根目录 `GLOSSARY.md`，决策记录放 `docs/adr/`；两者均已建立。 See [docs/agents/domain.md](docs/agents/domain.md).
