# newone V1 · 开发任务与验收清单

2026 年 12 月 26 日　/　已发布　/　[设计地图 · #148](https://github.com/plake113/vnpy-web/issues/148)　/　[逐票清单](#list)　/　[题号追溯](#questions)

**80 张开发票 · 150 条直接依赖 · 240 项验收条件。** 每张票只挂在一个主 Spec 下。[产品定位与首版范围 · #149](https://github.com/plake113/vnpy-web/issues/149) 作为全局边界，Q1–Q5 分别落实在实际开发与验收票中。WEB 编号用于设计追溯。各票的 GitHub 链接和前置关系按发布时记录，最新状态以 GitHub 为准。

## 先从哪里开始

首批可并行。前端先走通研究入口，四项只读查询可各自用隔离样本验收。后续只需等本票的直接前置完成，同层无需一齐开工或结束。

1. [WEB01](#web01) **从空白入口进入五个研究页面**　从工作台按市场和研究两组导航，打开各自的独立地址。
2. [WEB02](#web02) **按完整标的键检索可用行情目录**　提供只读目录查询，让行情和数据页能找到真实存在的标的及元数据缺项。
3. [WEB03](#web03) **只读核对单标的预期和实际交易会话**　按标的、周期与日期查询覆盖证据，分别返回真实记录数、预期依据和无法判断的原因。
4. [WEB04](#web04) **按标的和日期核对已提交行情批次**　为来源追踪和最近维护记录补齐只读查询，明确每条可验证证据的覆盖范围。
5. [WEB05](#web05) **为历史报告核验当前行情快照**　提供只读核验结果，说明当前日线与指定历史运行的行情是否有一致性证据。

## 交付与验收路径

| 场景 | 重点票 | 可核对的结果 |
| --- | --- | --- |
| 历史只读 | [WEB14](#web14)、[WEB18](#web18)、[WEB16](#web16)、[WEB32](#web32)、[WEB34](#web34)、[WEB79](#web79) | 在禁写部署打开命令行历史报告，核对原配置并保存本机草稿。 |
| 数据核验 | [WEB02](#web02)、[WEB03](#web03)、[WEB04](#web04)、[WEB12](#web12)、[WEB46](#web46)、[WEB64](#web64)、[WEB45](#web45) | 从分钟选区核实数据，带日期进入日线配置，未核实来源不能显示通过。 |
| 首次运行 | [WEB30](#web30)、[WEB48](#web48)、[WEB57](#web57)、[WEB66](#web66)、[WEB31](#web31)、[WEB18](#web18) | 实际最小窗口通过预检后明确提交，只有成功且有运行标识才可打开报告。 |
| 异常恢复 | [WEB71](#web71)、[WEB72](#web72)、[WEB49](#web49)、[WEB67](#web67) | 重放只认回同一任务，占用不排队，取消与发布不同时成立。 |
| 研究迭代 | [WEB73](#web73)、[WEB51](#web51)、[WEB52](#web52)、[WEB60](#web60)、[WEB74](#web74) | 显式复跑生成新运行，按有序 A/B 对比，跳转首次执行差异。 |
| 体验与范围 | [WEB07](#web07)、[WEB70](#web70)、[WEB69](#web69)、[WEB80](#web80)、[WEB79](#web79) | 窄屏可操作，恢复偏好不丢资料，正式页面不出现演示数据。 |

这些路径用于抽查，所有开发票均须独立验收。只读部署和可执行部署两张端到端票分别核对主流程，不能代替其他票的单项检查。

## 各轮分配

| 主 Spec | 票数 | 票号 |
| --- | ---: | --- |
| [产品定位与首版范围 · #149](https://github.com/plake113/vnpy-web/issues/149) | 0 | 全局范围，不新建功能票 |
| [信息架构与研究对象 · #150](https://github.com/plake113/vnpy-web/issues/150) | 2 | [WEB01](#web01)、[WEB18](#web18) |
| [从配置到复盘的研究流程 · #151](https://github.com/plake113/vnpy-web/issues/151) | 4 | [WEB53](#web53)、[WEB54](#web54)、[WEB62](#web62)、[WEB74](#web74) |
| [页面布局与交互层级 · #152](https://github.com/plake113/vnpy-web/issues/152) | 4 | [WEB06](#web06)、[WEB19](#web19)、[WEB55](#web55)、[WEB70](#web70) |
| [靛蓝工作台与视觉规范 · #153](https://github.com/plake113/vnpy-web/issues/153) | 4 | [WEB07](#web07)、[WEB20](#web20)、[WEB37](#web37)、[WEB38](#web38) |
| [全局应用外壳与工作台 · #154](https://github.com/plake113/vnpy-web/issues/154) | 7 | [WEB08](#web08)、[WEB21](#web21)、[WEB22](#web22)、[WEB39](#web39)、[WEB40](#web40)、[WEB63](#web63)、[WEB75](#web75) |
| [行情与图表研究 · #155](https://github.com/plake113/vnpy-web/issues/155) | 10 | [WEB09](#web09)、[WEB23](#web23)、[WEB24](#web24)、[WEB25](#web25)、[WEB41](#web41)、[WEB42](#web42)、[WEB43](#web43)、[WEB44](#web44)、[WEB45](#web45)、[WEB64](#web64) |
| [数据覆盖与质量检查 · #156](https://github.com/plake113/vnpy-web/issues/156) | 10 | [WEB02](#web02)、[WEB03](#web03)、[WEB04](#web04)、[WEB10](#web10)、[WEB11](#web11)、[WEB12](#web12)、[WEB26](#web26)、[WEB27](#web27)、[WEB28](#web28)、[WEB46](#web46) |
| [策略版本与参数方案 · #157](https://github.com/plake113/vnpy-web/issues/157) | 7 | [WEB13](#web13)、[WEB29](#web29)、[WEB30](#web30)、[WEB47](#web47)、[WEB56](#web56)、[WEB65](#web65)、[WEB76](#web76) |
| [回测中心与任务生命周期 · #158](https://github.com/plake113/vnpy-web/issues/158) | 12 | [WEB14](#web14)、[WEB15](#web15)、[WEB31](#web31)、[WEB48](#web48)、[WEB49](#web49)、[WEB57](#web57)、[WEB66](#web66)、[WEB67](#web67)、[WEB71](#web71)、[WEB72](#web72)、[WEB73](#web73)、[WEB77](#web77) |
| [回测报告、交易复盘与对比 · #159](https://github.com/plake113/vnpy-web/issues/159) | 13 | [WEB05](#web05)、[WEB16](#web16)、[WEB32](#web32)、[WEB33](#web33)、[WEB34](#web34)、[WEB35](#web35)、[WEB50](#web50)、[WEB51](#web51)、[WEB52](#web52)、[WEB58](#web58)、[WEB59](#web59)、[WEB60](#web60)、[WEB68](#web68) |
| [设置、反馈与异常恢复 · #160](https://github.com/plake113/vnpy-web/issues/160) | 7 | [WEB17](#web17)、[WEB36](#web36)、[WEB61](#web61)、[WEB69](#web69)、[WEB78](#web78)、[WEB79](#web79)、[WEB80](#web80) |

## 发布记录与实施约定

- 开发票已作为对应 Spec 的直属子票发布，使用 ready-for-agent 标签和 GitHub 原生阻塞关系。设计地图与 12 份 Spec 的 22 条设计依赖不计入开发票的直接依赖。
- 先在现有接口和服务内核实能力。五张只读接口票按对外可验证结果划分，已有等价能力则补契约验收，不重复建设。禁止通过查询导入数据、修复账本或执行策略。
- 页面票包含浏览器行为验证和相关用法更新。前端改动做类型检查与构建，后端改动做 Ruff、mypy 与 pytest。接口契约沿用既有错误结构和字段名，回测口径及旧包兼容规则不变。
- 不引入新的权限体系、数据库迁移或交易终端。脚手架中未接入的功能要明示限制，验收不接受演示开关、编造的统计和伪造的成功状态。

<a id="list"></a>

## 逐票清单

| 编号 | GitHub | 开发事项 | 主 Spec | 直接前置 | 交付行为 |
| --- | --- | --- | --- | --- | --- |
| [WEB01](#web01) | [#161](https://github.com/plake113/vnpy-web/issues/161) | 从空白入口进入五个研究页面 | [#150](https://github.com/plake113/vnpy-web/issues/150) | 可开始 | 从工作台按市场和研究两组导航，打开各自的独立地址。 |
| [WEB02](#web02) | [#162](https://github.com/plake113/vnpy-web/issues/162) | 按完整标的键检索可用行情目录 | [#156](https://github.com/plake113/vnpy-web/issues/156) | 可开始 | 提供只读目录查询，让行情和数据页能找到真实存在的标的及元数据缺项。 |
| [WEB03](#web03) | [#163](https://github.com/plake113/vnpy-web/issues/163) | 只读核对单标的预期和实际交易会话 | [#156](https://github.com/plake113/vnpy-web/issues/156) | 可开始 | 按标的、周期与日期查询覆盖证据，分别返回真实记录数、预期依据和无法判断的原因。 |
| [WEB04](#web04) | [#164](https://github.com/plake113/vnpy-web/issues/164) | 按标的和日期核对已提交行情批次 | [#156](https://github.com/plake113/vnpy-web/issues/156) | 可开始 | 为来源追踪和最近维护记录补齐只读查询，明确每条可验证证据的覆盖范围。 |
| [WEB05](#web05) | [#165](https://github.com/plake113/vnpy-web/issues/165) | 为历史报告核验当前行情快照 | [#159](https://github.com/plake113/vnpy-web/issues/159) | 可开始 | 提供只读核验结果，说明当前日线与指定历史运行的行情是否有一致性证据。 |
| [WEB06](#web06) | [#166](https://github.com/plake113/vnpy-web/issues/166) | 让侧栏在桌面折叠、窄屏收起 | [#152](https://github.com/plake113/vnpy-web/issues/152) | [WEB01](#web01) | 在不同窗口宽度仍可辨认当前页面，随时打开导航并返回原位置。 |
| [WEB07](#web07) | [#167](https://github.com/plake113/vnpy-web/issues/167) | 落地 A 方案与深浅主题 | [#153](https://github.com/plake113/vnpy-web/issues/153) | [WEB01](#web01) | 在真实页面切换靛蓝工作台的跟随系统、浅色和深色外观。 |
| [WEB08](#web08) | [#168](https://github.com/plake113/vnpy-web/issues/168) | 从顶部命令面板跳转研究页面 | [#154](https://github.com/plake113/vnpy-web/issues/154) | [WEB01](#web01) | 在全局外壳显示小写 newone 并用 Ctrl + K 查找常用入口。 |
| [WEB09](#web09) | [#169](https://github.com/plake113/vnpy-web/issues/169) | 按完整标的键查看日线和一分钟图 | [#155](https://github.com/plake113/vnpy-web/issues/155) | [WEB01](#web01) | 在行情主图按真实历史收盘时刻读取两种周期的 K 线并切换查看。 |
| [WEB10](#web10) | [#170](https://github.com/plake113/vnpy-web/issues/170) | 展示真实行情库存和数据页四个入口 | [#156](https://github.com/plake113/vnpy-web/issues/156) | [WEB01](#web01) | 在数据页查看日线总览、分钟线分月统计以及各项统计的可用范围。 |
| [WEB11](#web11) | [#171](https://github.com/plake113/vnpy-web/issues/171) | 在标的列表和详情抽屉核查原始行情 | [#156](https://github.com/plake113/vnpy-web/issues/156) | [WEB01](#web01)、[WEB02](#web02) | 搜索、排序、多选后查看单标的基本信息及按收盘时刻排列的原始数据。 |
| [WEB12](#web12) | [#172](https://github.com/plake113/vnpy-web/issues/172) | 分别给出数据质量和日线回测数据结论 | [#156](https://github.com/plake113/vnpy-web/issues/156) | [WEB03](#web03)、[WEB04](#web04) | 提供有范围与时效的只读区间检查，让使用者知道哪条规则导致不可用。 |
| [WEB13](#web13) | [#173](https://github.com/plake113/vnpy-web/issues/173) | 按版本浏览已登记的策略目录 | [#157](https://github.com/plake113/vnpy-web/issues/157) | [WEB01](#web01) | 在主从分栏中按用途、周期和名称定位具体策略版本。 |
| [WEB14](#web14) | [#174](https://github.com/plake113/vnpy-web/issues/174) | 在回测中心检索历史报告 | [#158](https://github.com/plake113/vnpy-web/issues/158) | [WEB01](#web01) | 默认打开报告列表，按策略、版本、标的及创建时间查找已发布运行。 |
| [WEB15](#web15) | [#175](https://github.com/plake113/vnpy-web/issues/175) | 按状态筛选任务并查看原始请求 | [#158](https://github.com/plake113/vnpy-web/issues/158) | [WEB01](#web01) | 在任务列表打开指定任务的详情，追溯创建时间、原配置、执行阶段和原因。 |
| [WEB16](#web16) | [#176](https://github.com/plake113/vnpy-web/issues/176) | 按运行标识打开独立历史报告 | [#159](https://github.com/plake113/vnpy-web/issues/159) | [WEB01](#web01) | 从直接链接读取结果包，固定页头展示身份、返回动作和四个分析页签。 |
| [WEB17](#web17) | [#177](https://github.com/plake113/vnpy-web/issues/177) | 为保存、复制和请求失败提供一致反馈 | [#160](https://github.com/plake113/vnpy-web/issues/160) | [WEB01](#web01) | 复用现有统一错误结构和消息入口，让用户能判断操作结果并复制脱敏诊断。 |
| [WEB18](#web18) | [#178](https://github.com/plake113/vnpy-web/issues/178) | 按真实身份串联任务和已发布报告 | [#150](https://github.com/plake113/vnpy-web/issues/150) | [WEB14](#web14)、[WEB15](#web15)、[WEB16](#web16) | 在回测中心识别一条记录能提供哪些操作，并从成功任务进入它的原报告。 |
| [WEB19](#web19) | [#179](https://github.com/plake113/vnpy-web/issues/179) | 放大行情图并恢复原工作布局 | [#152](https://github.com/plake113/vnpy-web/issues/152) | [WEB09](#web09) | 收起右栏或调整预设分栏后，临时进入专注视图查看价格。 |
| [WEB20](#web20) | [#180](https://github.com/plake113/vnpy-web/issues/180) | 为历史列表提供三档密度和统一数字格式 | [#153](https://github.com/plake113/vnpy-web/issues/153) | [WEB14](#web14) | 从回测列表开始统一表格行高、金融数字、单位和北京时间显示规则。 |
| [WEB21](#web21) | [#181](https://github.com/plake113/vnpy-web/issues/181) | 让快捷键尊重输入法与弹层焦点 | [#154](https://github.com/plake113/vnpy-web/issues/154) | [WEB06](#web06)、[WEB08](#web08) | 用键盘开关侧栏、查阅帮助并安全退出叠放的界面。 |
| [WEB22](#web22) | [#182](https://github.com/plake113/vnpy-web/issues/182) | 在报告与工作台同步本机收藏 | [#154](https://github.com/plake113/vnpy-web/issues/154) | [WEB16](#web16) | 按运行标识收藏常查报告，允许从工作台打开或移除。 |
| [WEB23](#web23) | [#183](https://github.com/plake113/vnpy-web/issues/183) | 按名称、代码和市场查找研究标的 | [#155](https://github.com/plake113/vnpy-web/issues/155) | [WEB02](#web02)、[WEB09](#web09) | 从右侧最近及全部列表选择标的，同名代码按交易所辨认。 |
| [WEB24](#web24) | [#184](https://github.com/plake113/vnpy-web/issues/184) | 让价格均线和成交量随原始行情更新 | [#155](https://github.com/plake113/vnpy-web/issues/155) | [WEB09](#web09) | 默认显示四条均线和成交量副图，按已加载的连续历史计算读数。 |
| [WEB25](#web25) | [#185](https://github.com/plake113/vnpy-web/issues/185) | 绘制并管理水平线和趋势线 | [#155](https://github.com/plake113/vnpy-web/issues/155) | [WEB09](#web09) | 将研究标注锚定到实际时刻与价格，跨缩放和重开后仍可核查。 |
| [WEB26](#web26) | [#186](https://github.com/plake113/vnpy-web/issues/186) | 从覆盖日历下钻异常交易日 | [#156](https://github.com/plake113/vnpy-web/issues/156) | [WEB03](#web03)、[WEB11](#web11) | 显示单标的覆盖热力图，在日历和原始记录间往返核查。 |
| [WEB27](#web27) | [#187](https://github.com/plake113/vnpy-web/issues/187) | 在详情中追溯来源与不复权证据 | [#156](https://github.com/plake113/vnpy-web/issues/156) | [WEB04](#web04)、[WEB11](#web11) | 按当前周期和选区查看批次归属，解释为何某些记录尚未核实。 |
| [WEB28](#web28) | [#188](https://github.com/plake113/vnpy-web/issues/188) | 从维护历史找到只读处理建议 | [#156](https://github.com/plake113/vnpy-web/issues/156) | [WEB04](#web04)、[WEB10](#web10) | 在概览和维护页核对可证明的最近记录，沿既有命令行流程处理后返回重检。 |
| [WEB29](#web29) | [#189](https://github.com/plake113/vnpy-web/issues/189) | 按版本阅读策略规则和信号示意 | [#157](https://github.com/plake113/vnpy-web/issues/157) | [WEB13](#web13) | 对已核对版本提供交易规则、决策流程及示意图，明确说明使用条件。 |
| [WEB30](#web30) | [#190](https://github.com/plake113/vnpy-web/issues/190) | 按策略声明填写与校验参数 | [#157](https://github.com/plake113/vnpy-web/issues/157) | [WEB13](#web13) | 选择版本后根据声明填写整数、十进制及关联字段，并主动决定是否载入示例。 |
| [WEB31](#web31) | [#191](https://github.com/plake113/vnpy-web/issues/191) | 从顶部跟踪任务的真实阶段和进度 | [#158](https://github.com/plake113/vnpy-web/issues/158) | [WEB15](#web15) | 跨页、关闭详情和重新打开浏览器后，按真实任务查询恢复后台进度。 |
| [WEB32](#web32) | [#192](https://github.com/plake113/vnpy-web/issues/192) | 按口径呈现六项核心指标 | [#159](https://github.com/plake113/vnpy-web/issues/159) | [WEB16](#web16) | 在总览按固定顺序查看指标、单位、样本限制及无定义原因。 |
| [WEB33](#web33) | [#193](https://github.com/plake113/vnpy-web/issues/193) | 查看全程盯市净值与已实现权益 | [#159](https://github.com/plake113/vnpy-web/issues/159) | [WEB16](#web16) | 用完整逐日记录比较两种权益及各自回撤，联动查看同一交易日的账户变化。 |
| [WEB34](#web34) | [#194](https://github.com/plake113/vnpy-web/issues/194) | 核对实际生效的运行配置 | [#159](https://github.com/plake113/vnpy-web/issues/159) | [WEB16](#web16) | 追溯申请与实际日期、策略版本、参数、交易规格及行情快照，为复跑提供可信来源。 |
| [WEB35](#web35) | [#195](https://github.com/plake113/vnpy-web/issues/195) | 按日期联动每日账户与每日持仓 | [#159](https://github.com/plake113/vnpy-web/issues/159) | [WEB16](#web16) | 在复盘中按交易日查看账户、持仓数量、批次和止损，保留没有持仓的会话。 |
| [WEB36](#web36) | [#196](https://github.com/plake113/vnpy-web/issues/196) | 在加载、空结果及局部失败时保留研究现场 | [#160](https://github.com/plake113/vnpy-web/issues/160) | [WEB10](#web10)、[WEB14](#web14)、[WEB17](#web17) | 从报告列表和数据概览验证统一的加载、降级、找不到资源与恢复行为。 |
| [WEB37](#web37) | [#197](https://github.com/plake113/vnpy-web/issues/197) | 切换涨跌配色且不影响业务状态 | [#153](https://github.com/plake113/vnpy-web/issues/153) | [WEB07](#web07)、[WEB09](#web09)、[WEB32](#web32) | 在行情与收益显示之间全局切换红涨绿跌和绿涨红跌。 |
| [WEB38](#web38) | [#198](https://github.com/plake113/vnpy-web/issues/198) | 统一价格图与权益图的读数体验 | [#153](https://github.com/plake113/vnpy-web/issues/153) | [WEB07](#web07)、[WEB24](#web24)、[WEB33](#web33) | 在两种图表用同样的光标、图例和时间轴规则核对实际时刻。 |
| [WEB39](#web39) | [#199](https://github.com/plake113/vnpy-web/issues/199) | 在工作台查看最近五条独立回测 | [#154](https://github.com/plake113/vnpy-web/issues/154) | [WEB18](#web18) | 合并已发布运行与仍需处理的任务，筛选后直达正确详情。 |
| [WEB40](#web40) | [#200](https://github.com/plake113/vnpy-web/issues/200) | 在工作台和历史列表复用报告缩略图 | [#154](https://github.com/plake113/vnpy-web/issues/154) | [WEB14](#web14)、[WEB32](#web32)、[WEB33](#web33)、[WEB34](#web34) | 用同一次运行的净值走势、总收益率和最大资产回撤率判断是否值得深入查看。 |
| [WEB41](#web41) | [#201](https://github.com/plake113/vnpy-web/issues/201) | 按本机分组维护自选顺序 | [#155](https://github.com/plake113/vnpy-web/issues/155) | [WEB23](#web23) | 在右侧自选列表管理关注标的、分组和排序。 |
| [WEB42](#web42) | [#202](https://github.com/plake113/vnpy-web/issues/202) | 按需添加技术指标并保存样式 | [#155](https://github.com/plake113/vnpy-web/issues/155) | [WEB24](#web24) | 选择额外指标，调整各自参数、颜色、显隐和适用线宽。 |
| [WEB43](#web43) | [#203](https://github.com/plake113/vnpy-web/issues/203) | 用键盘和鼠标定位历史 K 线 | [#155](https://github.com/plake113/vnpy-web/issues/155) | [WEB19](#web19)、[WEB21](#web21)、[WEB23](#web23) | 在图上缩放平移，逐根读数或切换标的，不打断文本编辑。 |
| [WEB44](#web44) | [#204](https://github.com/plake113/vnpy-web/issues/204) | 用矩形、文字和测量工具选择区间 | [#155](https://github.com/plake113/vnpy-web/issues/155) | [WEB25](#web25) | 给一段行情写注释或测量跨度，并把临时测量与研究选区分开。 |
| [WEB45](#web45) | [#205](https://github.com/plake113/vnpy-web/issues/205) | 从行情图识别不复权证据和缺口 | [#155](https://github.com/plake113/vnpy-web/issues/155) | [WEB09](#web09)、[WEB27](#web27) | 查看实际记录对应的来源结论，从异常位置进入同标的的来源核查。 |
| [WEB46](#web46) | [#206](https://github.com/plake113/vnpy-web/issues/206) | 检查一个或多个标的并重查过期结论 | [#156](https://github.com/plake113/vnpy-web/issues/156) | [WEB12](#web12)、[WEB26](#web26)、[WEB27](#web27) | 在质量页发起按区间的检查，查看问题并进入具体日期、来源和处理建议。 |
| [WEB47](#web47) | [#207](https://github.com/plake113/vnpy-web/issues/207) | 保存与管理本机参数方案 | [#157](https://github.com/plake113/vnpy-web/issues/157) | [WEB30](#web30) | 为同一策略版本保存带名称、备注和参数的多套方案，并可编辑、载入或删除。 |
| [WEB48](#web48) | [#208](https://github.com/plake113/vnpy-web/issues/208) | 在宽抽屉完成五组日线回测配置 | [#158](https://github.com/plake113/vnpy-web/issues/158) | [WEB30](#web30) | 从回测中心新建单标的日线配置，使用统一参数表单，固定底部保存和预检区域。 |
| [WEB49](#web49) | [#209](https://github.com/plake113/vnpy-web/issues/209) | 安全取消并等待清理结束 | [#158](https://github.com/plake113/vnpy-web/issues/158) | [WEB17](#web17)、[WEB31](#web31) | 仅允许对服务端标明可取消的任务申请取消，明确取消与发布的先后。 |
| [WEB50](#web50) | [#210](https://github.com/plake113/vnpy-web/issues/210) | 按三种标准分别定位回撤 | [#159](https://github.com/plake113/vnpy-web/issues/159) | [WEB33](#web33) | 从最大幅度、最大金额或最长持续期进入对应的峰谷区间。 |
| [WEB51](#web51) | [#211](https://github.com/plake113/vnpy-web/issues/211) | 从平仓交易追到执行事件和仓位批次 | [#159](https://github.com/plake113/vnpy-web/issues/159) | [WEB35](#web35) | 默认打开平仓交易，按会话内执行序号与仓位批次关联到账户、持仓和执行事件。 |
| [WEB52](#web52) | [#212](https://github.com/plake113/vnpy-web/issues/212) | 选定 A/B 并核对条件、指标和曲线 | [#159](https://github.com/plake113/vnpy-web/issues/159) | [WEB14](#web14)、[WEB32](#web32)、[WEB33](#web33) | 按选择顺序打开独立对比，先读条件和参数变化，再决定是否展示差值。 |
| [WEB53](#web53) | [#213](https://github.com/plake113/vnpy-web/issues/213) | 让所有入口共享一份研究上下文 | [#151](https://github.com/plake113/vnpy-web/issues/151) | [WEB48](#web48) | 从工作台或选中的策略开始编辑，在同一配置视图中接收来源、选区和返回位置。 |
| [WEB54](#web54) | [#214](https://github.com/plake113/vnpy-web/issues/214) | 保存、恢复和删除本机回测草稿 | [#151](https://github.com/plake113/vnpy-web/issues/151) | [WEB48](#web48) | 将部分填写的配置保存为草稿，并区分编辑恢复副本与上次手动保存的内容。 |
| [WEB55](#web55) | [#215](https://github.com/plake113/vnpy-web/issues/215) | 用浏览器标签页复访报告和有序对比 | [#152](https://github.com/plake113/vnpy-web/issues/152) | [WEB52](#web52) | 在不同标签页核对两份报告，刷新或返回时保持各自身份和分析位置。 |
| [WEB56](#web56) | [#216](https://github.com/plake113/vnpy-web/issues/216) | 从策略版本追溯历史回测并选两份比较 | [#157](https://github.com/plake113/vnpy-web/issues/157) | [WEB13](#web13)、[WEB40](#web40)、[WEB52](#web52) | 在策略页精确查看该版本的最近五份报告、全部历史和有序对比。 |
| [WEB57](#web57) | [#217](https://github.com/plake113/vnpy-web/issues/217) | 只读预检并核对规范化配置 | [#158](https://github.com/plake113/vnpy-web/issues/158) | [WEB48](#web48) | 完整有效的编辑可触发自动预检，也能手动刷新，展示本次配置摘要和待运行时核验项。 |
| [WEB58](#web58) | [#218](https://github.com/plake113/vnpy-web/issues/218) | 按月分析绩效并下钻对应账本 | [#159](https://github.com/plake113/vnpy-web/issues/159) | [WEB32](#web32)、[WEB33](#web33)、[WEB51](#web51) | 在绩效页按月份检查收益表现、交易质量、利润来源和风险，选择月份后限定明细。 |
| [WEB59](#web59) | [#219](https://github.com/plake113/vnpy-web/issues/219) | 在日线图上双向定位执行事件 | [#159](https://github.com/plake113/vnpy-web/issues/159) | [WEB05](#web05)、[WEB09](#web09)、[WEB33](#web33)、[WEB51](#web51) | 复用行情图叠加开仓、平仓及止损标记，并按账本精确联动。 |
| [WEB60](#web60) | [#220](https://github.com/plake113/vnpy-web/issues/220) | 从首次执行差异跳转到相应账本 | [#159](https://github.com/plake113/vnpy-web/issues/159) | [WEB51](#web51)、[WEB52](#web52) | 在有序对比中找到第一次执行记录变化，并可在报告与对比之间往返。 |
| [WEB61](#web61) | [#221](https://github.com/plake113/vnpy-web/issues/221) | 从一个设置窗口管理外观、工作区和图表 | [#160](https://github.com/plake113/vnpy-web/issues/160) | [WEB20](#web20)、[WEB21](#web21)、[WEB37](#web37) | 侧栏底部打开约 800 px 的集中设置，行情快捷设置与全局使用同一组偏好。 |
| [WEB62](#web62) | [#222](https://github.com/plake113/vnpy-web/issues/222) | 离开编辑中的配置时保护改动 | [#151](https://github.com/plake113/vnpy-web/issues/151) | [WEB17](#web17)、[WEB54](#web54)、[WEB57](#web57) | 让导航、返回和关闭抽屉对未保存输入给出一致的选择。 |
| [WEB63](#web63) | [#223](https://github.com/plake113/vnpy-web/issues/223) | 提供真实的首次研究引导 | [#154](https://github.com/plake113/vnpy-web/issues/154) | [WEB08](#web08)、[WEB10](#web10)、[WEB39](#web39)、[WEB53](#web53) | 在没有历史的工作台引导检查数据、浏览策略、配置回测。 |
| [WEB64](#web64) | [#224](https://github.com/plake113/vnpy-web/issues/224) | 把行情选区带入检查和日线回测 | [#155](https://github.com/plake113/vnpy-web/issues/155) | [WEB44](#web44)、[WEB46](#web46)、[WEB53](#web53) | 选定历史区间后进入数据检查或新建回测，完成后可返回原图。 |
| [WEB65](#web65) | [#225](https://github.com/plake113/vnpy-web/issues/225) | 核对实际最小观察窗口 | [#157](https://github.com/plake113/vnpy-web/issues/157) | [WEB57](#web57) | 在配置中对照目录静态下限与服务端预检所需窗口，按需采用实际最小值。 |
| [WEB66](#web66) | [#226](https://github.com/plake113/vnpy-web/issues/226) | 确认一次配置并受理一个后台任务 | [#158](https://github.com/plake113/vnpy-web/issues/158) | [WEB15](#web15)、[WEB57](#web57) | 核对摘要后明确确认运行，受理即展示对应任务，避免双击或未知回执引发新提交。 |
| [WEB67](#web67) | [#227](https://github.com/plake113/vnpy-web/issues/227) | 从失败阶段进入核查并识别发布待核对 | [#158](https://github.com/plake113/vnpy-web/issues/158) | [WEB31](#web31)、[WEB46](#web46)、[WEB53](#web53) | 对失败、中断和发布结果不明的任务分别提供正确处理入口。 |
| [WEB68](#web68) | [#228](https://github.com/plake113/vnpy-web/issues/228) | 按批次显示持仓区间、止损线和盈亏连线 | [#159](https://github.com/plake113/vnpy-web/issues/159) | [WEB59](#web59) | 独立开关持仓、止损、交易连线及适用均线，观察同批持仓的变化。 |
| [WEB69](#web69) | [#229](https://github.com/plake113/vnpy-web/issues/229) | 恢复启动位置并只重置偏好 | [#160](https://github.com/plake113/vnpy-web/issues/160) | [WEB22](#web22)、[WEB41](#web41)、[WEB44](#web44)、[WEB47](#web47)、[WEB54](#web54)、[WEB55](#web55)、[WEB61](#web61) | 保存本机设置，刷新恢复上次研究，明确确认后只清除偏好。 |
| [WEB70](#web70) | [#230](https://github.com/plake113/vnpy-web/issues/230) | 在窄屏完成查表、核对和确认 | [#152](https://github.com/plake113/vnpy-web/issues/152) | [WEB06](#web06)、[WEB11](#web11)、[WEB51](#web51)、[WEB62](#web62) | 从列表打开详情并处理确认层，调整复盘分隔线后仍能回原记录。 |
| [WEB71](#web71) | [#231](https://github.com/plake113/vnpy-web/issues/231) | 在超时或断网后找回原提交 | [#158](https://github.com/plake113/vnpy-web/issues/158) | [WEB66](#web66) | 把响应丢失显示为提交待确认，允许核对已知任务或显式按原意图重放。 |
| [WEB72](#web72) | [#232](https://github.com/plake113/vnpy-web/issues/232) | 只读、名额占用与存储故障时保留配置 | [#158](https://github.com/plake113/vnpy-web/issues/158) | [WEB54](#web54)、[WEB66](#web66) | 准确说明当前无法执行的原因，允许保存草稿、返回修改或查看占用任务。 |
| [WEB73](#web73) | [#233](https://github.com/plake113/vnpy-web/issues/233) | 从终态任务或历史运行主动复跑 | [#158](https://github.com/plake113/vnpy-web/issues/158) | [WEB34](#web34)、[WEB53](#web53)、[WEB66](#web66) | 将可用条件带回配置，允许修改并再确认，用新提交意图保留直接来源。 |
| [WEB74](#web74) | [#234](https://github.com/plake113/vnpy-web/issues/234) | 用两次真实双均线运行验收策略迭代 | [#151](https://github.com/plake113/vnpy-web/issues/151) | [WEB18](#web18)、[WEB60](#web60)、[WEB65](#web65)、[WEB71](#web71)、[WEB73](#web73) | 在隔离的可执行部署从策略发起 A，再只改快线得到 B，核对首处执行差异并记录运行证据。 |
| [WEB75](#web75) | [#235](https://github.com/plake113/vnpy-web/issues/235) | 从工作台继续上次研究 | [#154](https://github.com/plake113/vnpy-web/issues/154) | [WEB40](#web40)、[WEB54](#web54)、[WEB73](#web73) | 按最近查看的对象恢复报告、任务或草稿，允许从报告修改并复跑。 |
| [WEB76](#web76) | [#236](https://github.com/plake113/vnpy-web/issues/236) | 带方案进入回测并处理失效版本 | [#157](https://github.com/plake113/vnpy-web/issues/157) | [WEB47](#web47)、[WEB54](#web54)、[WEB73](#web73) | 让已选方案能带入统一配置，旧策略下架后仍能查回原结果。 |
| [WEB77](#web77) | [#237](https://github.com/plake113/vnpy-web/issues/237) | 按字段来源记忆上次提交条件 | [#158](https://github.com/plake113/vnpy-web/issues/158) | [WEB54](#web54)、[WEB73](#web73) | 区分显式方案、来源配置、本机草稿和上一次已提交的有效设置。 |
| [WEB78](#web78) | [#238](https://github.com/plake113/vnpy-web/issues/238) | 逐项解释系统就绪与执行条件 | [#160](https://github.com/plake113/vnpy-web/issues/160) | [WEB09](#web09)、[WEB31](#web31)、[WEB72](#web72) | 在顶部区分服务、数据库、最近行情、执行权限、名额和任务，显示检查时间与版本。 |
| [WEB79](#web79) | [#239](https://github.com/plake113/vnpy-web/issues/239) | 在只读部署验收首版研究入口 | [#160](https://github.com/plake113/vnpy-web/issues/160) | [WEB06](#web06)、[WEB34](#web34)、[WEB36](#web36)、[WEB63](#web63)、[WEB72](#web72) | 用真实只读环境验证首次使用、历史复盘与配置预检，排除演示内容和越界操作。 |
| [WEB80](#web80) | [#240](https://github.com/plake113/vnpy-web/issues/240) | 在本机通知中心处理研究事件 | [#160](https://github.com/plake113/vnpy-web/issues/160) | [WEB61](#web61)、[WEB67](#web67)、[WEB78](#web78) | 右侧约 380 px 面板保留最近事件，支持未读管理、分类偏好与按事件返回。 |

## 逐票验收

<a id="web01"></a>

### WEB01 · [#161](https://github.com/plake113/vnpy-web/issues/161) · 从空白入口进入五个研究页面

[信息架构与研究对象 · #150](https://github.com/plake113/vnpy-web/issues/150)　/　Q1、Q6、Q7、Q8、Q9、Q10、Q12　/　页面与交互　/　[清单](#list)

**直接前置**　无，可独立开工　　**后续使用本票**　[WEB06](#web06)、[WEB07](#web07)、[WEB08](#web08)、[WEB09](#web09)、[WEB10](#web10)、[WEB11](#web11)、[WEB13](#web13)、[WEB14](#web14)、[WEB15](#web15)、[WEB16](#web16)、[WEB17](#web17)

从工作台按市场和研究两组导航，打开各自的独立地址。

- [ ] 桌面首次启动进入工作台，依次可达行情、数据、策略、回测，设置固定在侧栏底部。
- [ ] 直接刷新任一主页面仍选中原入口，未接入内容明示可用范围，页面中没有模拟收益。
- [ ] 无需登录或创建研究项目，不显示实验、模拟交易和下单入口。

在真实浏览器核对可见结果、键盘操作与回访状态。使用已确认的离线原型作交互参照，运行数据取自隔离服务。

<a id="web02"></a>

### WEB02 · [#162](https://github.com/plake113/vnpy-web/issues/162) · 按完整标的键检索可用行情目录

[数据覆盖与质量检查 · #156](https://github.com/plake113/vnpy-web/issues/156)　/　Q50、Q58、Q59　/　只读接口　/　[清单](#list)

**直接前置**　无，可独立开工　　**后续使用本票**　[WEB11](#web11)、[WEB23](#web23)

提供只读目录查询，让行情和数据页能找到真实存在的标的及元数据缺项。

- [ ] 以行情库实际标的键为覆盖依据，关联可用主数据，只有行情且无主数据的标的仍能按完整键查到。
- [ ] 按代码、名称、市场、品种和周期组合查询，稳定分页，同代码不同市场不合并。
- [ ] 主数据缺失不猜名称和交易规格，明确目录覆盖或降级范围，查询不注册新标的、不写数据库。

用隔离行情库、参考日历和批次样本做 HTTP 契约测试，核对查询前后原记录不变。遵循 ADR-0004、0006。

<a id="web03"></a>

### WEB03 · [#163](https://github.com/plake113/vnpy-web/issues/163) · 只读核对单标的预期和实际交易会话

[数据覆盖与质量检查 · #156](https://github.com/plake113/vnpy-web/issues/156)　/　Q60、Q61、Q62　/　只读接口　/　[清单](#list)

**直接前置**　无，可独立开工　　**后续使用本票**　[WEB12](#web12)、[WEB26](#web26)

按标的、周期与日期查询覆盖证据，分别返回真实记录数、预期依据和无法判断的原因。

- [ ] 复用 000300.XSHG 参考日历，区分首个有效会话前未覆盖、会话内缺失、重复与非交易日记录。
- [ ] 分钟数量须有对应交易时段依据，午休不计入，依据缺失时预期未知，禁止套用固定根数。
- [ ] 缺日历、空区间、首尾日期非法和查询失败可分别识别，跨月核对不补行、不缩短申请区间。

用隔离行情库、参考日历和批次样本做 HTTP 契约测试，核对查询前后原记录不变。遵循 ADR-0004、0006。

<a id="web04"></a>

### WEB04 · [#164](https://github.com/plake113/vnpy-web/issues/164) · 按标的和日期核对已提交行情批次

[数据覆盖与质量检查 · #156](https://github.com/plake113/vnpy-web/issues/156)　/　Q58、Q60、Q63　/　只读接口　/　[清单](#list)

**直接前置**　无，可独立开工　　**后续使用本票**　[WEB12](#web12)、[WEB27](#web27)、[WEB28](#web28)

为来源追踪和最近维护记录补齐只读查询，明确每条可验证证据的覆盖范围。

- [ ] 只依据实际批次归属、已提交账本及不复权证据返回来源、时间、批次和可核验状态。
- [ ] 验证混合批次、无证据、索引不完整及无法归属样本，区分未知与明确否定，不任取最近批次代替。
- [ ] 查询不修复索引、不追加记录，不暴露供应商凭据、本机路径或完整敏感参数。

用隔离行情库、参考日历和批次样本做 HTTP 契约测试，核对查询前后原记录不变。遵循 ADR-0004、0006。

<a id="web05"></a>

### WEB05 · [#165](https://github.com/plake113/vnpy-web/issues/165) · 为历史报告核验当前行情快照

[回测报告、交易复盘与对比 · #159](https://github.com/plake113/vnpy-web/issues/159)　/　Q87　/　只读接口　/　[清单](#list)

**直接前置**　无，可独立开工　　**后续使用本票**　[WEB59](#web59)

提供只读核验结果，说明当前日线与指定历史运行的行情是否有一致性证据。

- [ ] 读取运行记录的快照算法、范围和依据，按同一口径核对当前可用数据，不用标的与日期相同代替一致。
- [ ] 覆盖一致、明确不同、证据不足与行情不可用，旧包缺依据或算法不支持时说明原因。
- [ ] 结论能关联到实际复盘使用的数据版本，发生变化须失效。读取不修改结果包，不影响原报告离线查询。

用同一运行、变更过的行情和缺快照旧包做 HTTP 契约测试，核对原结果包不变。遵循 ADR-0006 至 0008。

<a id="web06"></a>

### WEB06 · [#166](https://github.com/plake113/vnpy-web/issues/166) · 让侧栏在桌面折叠、窄屏收起

[页面布局与交互层级 · #152](https://github.com/plake113/vnpy-web/issues/152)　/　Q3、Q21、Q28、Q38　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB01](#web01)　　**后续使用本票**　[WEB21](#web21)、[WEB70](#web70)、[WEB79](#web79)

在不同窗口宽度仍可辨认当前页面，随时打开导航并返回原位置。

- [ ] 侧栏工作台置顶、市场和研究分组，顶部可开关，折叠后保留当前项和可读名称，默认展开并记住选择。
- [ ] 窄窗左上角打开菜单，切换页面后收起，回到桌面不丢原折叠偏好。
- [ ] 键盘可进入菜单和退出，关闭后焦点回到触发按钮。

在真实浏览器核对可见结果、键盘操作与回访状态。使用已确认的离线原型作交互参照，运行数据取自隔离服务。

<a id="web07"></a>

### WEB07 · [#167](https://github.com/plake113/vnpy-web/issues/167) · 落地 A 方案与深浅主题

[靛蓝工作台与视觉规范 · #153](https://github.com/plake113/vnpy-web/issues/153)　/　Q29、Q30、Q34、Q36　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB01](#web01)　　**后续使用本票**　[WEB37](#web37)、[WEB38](#web38)

在真实页面切换靛蓝工作台的跟随系统、浅色和深色外观。

- [ ] 初始跟随系统，顶部可切换明暗，刷新保持选择，显式选择不被系统变化覆盖。
- [ ] 对照已选 A 方案检查主操作、焦点、细边框和浅深工作面，浮层和禁用项可辨。
- [ ] 过渡仅用于面板和状态变化，约 120–200 毫秒，数字更新与错误提示不等待动画。

在真实浏览器核对可见结果、键盘操作与回访状态。使用已确认的离线原型作交互参照，运行数据取自隔离服务。

<a id="web08"></a>

### WEB08 · [#168](https://github.com/plake113/vnpy-web/issues/168) · 从顶部命令面板跳转研究页面

[全局应用外壳与工作台 · #154](https://github.com/plake113/vnpy-web/issues/154)　/　Q22、Q37、Q38、Q39　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB01](#web01)　　**后续使用本票**　[WEB21](#web21)、[WEB63](#web63)

在全局外壳显示小写 newone 并用 Ctrl + K 查找常用入口。

- [ ] 侧栏与浏览器均显示 newone，顶部安排侧栏开关、命令、状态、任务、通知和明暗入口，未接入项不伪造状态。
- [ ] 键入中文筛选，方向键选择，回车只打开目标，空结果有清除入口。
- [ ] 无直接提交、取消、删除命令，未接入的命令不显示假成功。

在真实浏览器核对可见结果、键盘操作与回访状态。使用已确认的离线原型作交互参照，运行数据取自隔离服务。

<a id="web09"></a>

### WEB09 · [#169](https://github.com/plake113/vnpy-web/issues/169) · 按完整标的键查看日线和一分钟图

[行情与图表研究 · #155](https://github.com/plake113/vnpy-web/issues/155)　/　Q8、Q49、Q51、Q55　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB01](#web01)　　**后续使用本票**　[WEB19](#web19)、[WEB23](#web23)、[WEB24](#web24)、[WEB25](#web25)、[WEB37](#web37)、[WEB45](#web45)、[WEB59](#web59)、[WEB78](#web78)

在行情主图按真实历史收盘时刻读取两种周期的 K 线并切换查看。

- [ ] 使用既有分页行情查询，上海自然日起至结束日的次日零点转为 UTC 左闭右开，末日收盘不丢失。
- [ ] 跨页无重漏，午休不造柱，显示周期、最后收盘时间和历史口径，空记录与读取失败分开。
- [ ] 切换周期或标的后迟到响应不覆盖当前图，各自视图可恢复，目录不可用时仍可用完整键。

浏览器检查真实收盘时刻和跨页样本，复用行情查询契约与现有图表库。按 ADR-0004、0006 核对时间与来源。

<a id="web10"></a>

### WEB10 · [#170](https://github.com/plake113/vnpy-web/issues/170) · 展示真实行情库存和数据页四个入口

[数据覆盖与质量检查 · #156](https://github.com/plake113/vnpy-web/issues/156)　/　Q8、Q57、Q58　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB01](#web01)　　**后续使用本票**　[WEB28](#web28)、[WEB36](#web36)、[WEB63](#web63)

在数据页查看日线总览、分钟线分月统计以及各项统计的可用范围。

- [ ] 概览、标的管理、质量检查、数据维护可单独访问，新能力未接入时标明限制。
- [ ] 复用已有概览，核对日线为空、分钟线跨月及北京时间首尾时刻，全库日期不推断单标的连续。
- [ ] 未提供的标的数量、存储占用和维护历史标为待核实，不能用零或演示值填充。

浏览器用有记录、无记录和缺证据的样本核对范围与只读行为。时间和来源按 ADR-0004、0006。

<a id="web11"></a>

### WEB11 · [#171](https://github.com/plake113/vnpy-web/issues/171) · 在标的列表和详情抽屉核查原始行情

[数据覆盖与质量检查 · #156](https://github.com/plake113/vnpy-web/issues/156)　/　Q59、Q60　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB01](#web01)、[WEB02](#web02)　　**后续使用本票**　[WEB26](#web26)、[WEB27](#web27)、[WEB70](#web70)

搜索、排序、多选后查看单标的基本信息及按收盘时刻排列的原始数据。

- [ ] 表格明确区分选中本页和跨页选择，切换筛选不保留不可见的错误选择，排序作用于声明的范围。
- [ ] 桌面约 45% 右侧抽屉含基本信息、数据覆盖、原始数据、来源追踪，未接入项显式待核实。
- [ ] 日线和分钟分页无重漏，退回列表保留筛选与原行，能从目录核对真实标的数量和可用分类分布。

浏览器用有记录、无记录和缺证据的样本核对范围与只读行为。时间和来源按 ADR-0004、0006。

<a id="web12"></a>

### WEB12 · [#172](https://github.com/plake113/vnpy-web/issues/172) · 分别给出数据质量和日线回测数据结论

[数据覆盖与质量检查 · #156](https://github.com/plake113/vnpy-web/issues/156)　/　Q62　/　只读接口　/　[清单](#list)

**直接前置**　[WEB03](#web03)、[WEB04](#web04)　　**后续使用本票**　[WEB46](#web46)

提供有范围与时效的只读区间检查，让使用者知道哪条规则导致不可用。

- [ ] 核对重复、收盘时刻、价格关系、量额、缺口及不复权证据，各项记录异常日期和原因。
- [ ] 日线可用性复用现有运行期规则，覆盖首段无行情但后段连续、区间内断档、错误端点和证据不足。
- [ ] 返回检查对象、时刻和可验证的数据版本或无法核实原因，分钟检查不承诺日线可用，不启动任务。

用隔离行情库、参考日历和批次样本做 HTTP 契约测试，核对查询前后原记录不变。遵循 ADR-0004、0006。

<a id="web13"></a>

### WEB13 · [#173](https://github.com/plake113/vnpy-web/issues/173) · 按版本浏览已登记的策略目录

[策略版本与参数方案 · #157](https://github.com/plake113/vnpy-web/issues/157)　/　Q9、Q65、Q66　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB01](#web01)　　**后续使用本票**　[WEB29](#web29)、[WEB30](#web30)、[WEB56](#web56)

在主从分栏中按用途、周期和名称定位具体策略版本。

- [ ] 已有只读目录跨页检索不漏版本，未提供名称时显示标识，无注册写操作。
- [ ] 研究策略与链路验证策略可区分，四个详情页签跟随当前版本，目录可收起。
- [ ] 空目录、筛选无匹配和查询失败各有独立提示与恢复路径。

浏览器验证用户操作和最终记录，复用策略、预检、任务或结果查询契约。按 ADR-0017 区分任务和已发布运行。

<a id="web14"></a>

### WEB14 · [#174](https://github.com/plake113/vnpy-web/issues/174) · 在回测中心检索历史报告

[回测中心与任务生命周期 · #158](https://github.com/plake113/vnpy-web/issues/158)　/　Q10、Q11、Q73　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB01](#web01)　　**后续使用本票**　[WEB18](#web18)、[WEB20](#web20)、[WEB36](#web36)、[WEB40](#web40)、[WEB52](#web52)

默认打开报告列表，按策略、版本、标的及创建时间查找已发布运行。

- [ ] 三个入口分别为回测报告、任务记录、本机草稿，报告按创建时间倒序稳定分页。
- [ ] 日期筛选按运行创建时刻转换为左闭右开，明确区分申请区间、实际会话与创建时间。
- [ ] 核对多页、无匹配和命令行旧包，摘要未提供的指标不得自行从当前页推算。

浏览器验证用户操作和最终记录，复用策略、预检、任务或结果查询契约。按 ADR-0017 区分任务和已发布运行。

<a id="web15"></a>

### WEB15 · [#175](https://github.com/plake113/vnpy-web/issues/175) · 按状态筛选任务并查看原始请求

[回测中心与任务生命周期 · #158](https://github.com/plake113/vnpy-web/issues/158)　/　Q11、Q73、Q79　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB01](#web01)　　**后续使用本票**　[WEB18](#web18)、[WEB31](#web31)、[WEB66](#web66)

在任务列表打开指定任务的详情，追溯创建时间、原配置、执行阶段和原因。

- [ ] 状态、标的和策略筛选可组合分页，列表只用摘要，打开后按 task_id 查询详情。
- [ ] 明确初次提交请求编号与本次查询编号，未开始或未结束时间保持空，诊断可脱敏复制。
- [ ] 失败、取消、中断以及详情查询失败是不同结果，不凭近似配置猜任务身份。

浏览器验证用户操作和最终记录，复用策略、预检、任务或结果查询契约。按 ADR-0017 区分任务和已发布运行。

<a id="web16"></a>

### WEB16 · [#176](https://github.com/plake113/vnpy-web/issues/176) · 按运行标识打开独立历史报告

[回测报告、交易复盘与对比 · #159](https://github.com/plake113/vnpy-web/issues/159)　/　Q18、Q26、Q81　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB01](#web01)　　**后续使用本票**　[WEB18](#web18)、[WEB22](#web22)、[WEB32](#web32)、[WEB33](#web33)、[WEB34](#web34)、[WEB35](#web35)

从直接链接读取结果包，固定页头展示身份、返回动作和四个分析页签。

- [ ] 总览、绩效分析、交易复盘、运行配置切换时共用同一运行，页头展示运行身份与基本摘要，未接入分析项标示范围。
- [ ] 命令行生成的历史包无需任务、行情或数据库即可查看，旧包未记录项明确降级。
- [ ] 运行不存在、包损坏和版本不支持给出不同说明及返回入口，不替换为其他结果。

浏览器对照现有结果 API 样本测试，保留缺字段旧包与零值用例。遵循 ADR-0007 至 0015。

<a id="web17"></a>

### WEB17 · [#177](https://github.com/plake113/vnpy-web/issues/177) · 为保存、复制和请求失败提供一致反馈

[设置、反馈与异常恢复 · #160](https://github.com/plake113/vnpy-web/issues/160)　/　Q27、Q93、Q95　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB01](#web01)　　**后续使用本票**　[WEB36](#web36)、[WEB49](#web49)、[WEB62](#web62)

复用现有统一错误结构和消息入口，让用户能判断操作结果并复制脱敏诊断。

- [ ] 复制当前页面地址后，成功提示约 3 秒消失，复制失败有可见原因，普通查询成功保持安静。
- [ ] 在工作台触发重复请求故障时合并提示，持续异常可查看详情，关闭轻提示不表示故障已修复。
- [ ] 诊断只含可分享的错误码、时间和对应请求编号，排除凭据、提交键、完整请求与本机路径。

在真实浏览器核对可见结果、键盘操作与回访状态。使用已确认的离线原型作交互参照，运行数据取自隔离服务。

<a id="web18"></a>

### WEB18 · [#178](https://github.com/plake113/vnpy-web/issues/178) · 按真实身份串联任务和已发布报告

[信息架构与研究对象 · #150](https://github.com/plake113/vnpy-web/issues/150)　/　Q11、Q18、Q73　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB14](#web14)、[WEB15](#web15)、[WEB16](#web16)　　**后续使用本票**　[WEB39](#web39)、[WEB74](#web74)

在回测中心识别一条记录能提供哪些操作，并从成功任务进入它的原报告。

- [ ] 只按成功任务返回的 run_id 跳转，相同时间或参数的两条任务不会互指。
- [ ] 命令行报告无需任务即可打开，未产出结果的任务只可看详情。
- [ ] 移走结果包后任务仍显示曾成功，报告不可用有返回入口。

浏览器验证用户操作和最终记录，复用策略、预检、任务或结果查询契约。按 ADR-0017 区分任务和已发布运行。

<a id="web19"></a>

### WEB19 · [#179](https://github.com/plake113/vnpy-web/issues/179) · 放大行情图并恢复原工作布局

[页面布局与交互层级 · #152](https://github.com/plake113/vnpy-web/issues/152)　/　Q24、Q25、Q53　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB09](#web09)　　**后续使用本票**　[WEB43](#web43)

收起右栏或调整预设分栏后，临时进入专注视图查看价格。

- [ ] 在正常布局调整分隔位置并重开页面，原尺寸在可用空间内恢复。
- [ ] 双击主图或用可见按钮放大和还原，保留标的、缩放与选区。
- [ ] Esc 先退出顶部工具再退出专注视图，窗口缩窄后仍有退出动作。

在真实浏览器核对可见结果、键盘操作与回访状态。使用已确认的离线原型作交互参照，运行数据取自隔离服务。

<a id="web20"></a>

### WEB20 · [#180](https://github.com/plake113/vnpy-web/issues/180) · 为历史列表提供三档密度和统一数字格式

[靛蓝工作台与视觉规范 · #153](https://github.com/plake113/vnpy-web/issues/153)　/　Q4、Q31、Q32　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB14](#web14)　　**后续使用本票**　[WEB61](#web61)

从回测列表开始统一表格行高、金融数字、单位和北京时间显示规则。

- [ ] 标准、紧凑、宽松切换不改变排序、筛选或选择，默认标准行高约 36 px。
- [ ] 数字等宽右对齐，同指标精度一致，日期按北京时间，长标识可完整复制。
- [ ] 负值、真实零、缺数据和无定义可区别，按原值排序，显示舍入不会改变原数值。

在真实浏览器核对可见结果、键盘操作与回访状态。使用已确认的离线原型作交互参照，运行数据取自隔离服务。

<a id="web21"></a>

### WEB21 · [#181](https://github.com/plake113/vnpy-web/issues/181) · 让快捷键尊重输入法与弹层焦点

[全局应用外壳与工作台 · #154](https://github.com/plake113/vnpy-web/issues/154)　/　Q39、Q42、Q91　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB06](#web06)、[WEB08](#web08)　　**后续使用本票**　[WEB43](#web43)、[WEB61](#web61)

用键盘开关侧栏、查阅帮助并安全退出叠放的界面。

- [ ] Ctrl + Shift + L 切换侧栏，问号打开帮助，Ctrl + K 打开命令。
- [ ] 中文组词、文本输入、数字输入和选择框内不触发冲突动作。
- [ ] 连续 Esc 每次只退出最上层，关闭后焦点返回原处，不触发业务写入。

在真实浏览器核对可见结果、键盘操作与回访状态。使用已确认的离线原型作交互参照，运行数据取自隔离服务。

<a id="web22"></a>

### WEB22 · [#182](https://github.com/plake113/vnpy-web/issues/182) · 在报告与工作台同步本机收藏

[全局应用外壳与工作台 · #154](https://github.com/plake113/vnpy-web/issues/154)　/　Q47、Q81　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB16](#web16)　　**后续使用本票**　[WEB69](#web69)

按运行标识收藏常查报告，允许从工作台打开或移除。

- [ ] 不同运行同名也能分别收藏，同一运行重复操作不产生副本。
- [ ] 刷新后可从收藏回到对应报告，移除只改本机收藏。
- [ ] 报告已移走时允许移除失效引用，存储失败明确仅本次有效。

在真实浏览器核对可见结果、键盘操作与回访状态。使用已确认的离线原型作交互参照，运行数据取自隔离服务。

<a id="web23"></a>

### WEB23 · [#183](https://github.com/plake113/vnpy-web/issues/183) · 按名称、代码和市场查找研究标的

[行情与图表研究 · #155](https://github.com/plake113/vnpy-web/issues/155)　/　Q49、Q50　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB02](#web02)、[WEB09](#web09)　　**后续使用本票**　[WEB41](#web41)、[WEB43](#web43)

从右侧最近及全部列表选择标的，同名代码按交易所辨认。

- [ ] 名称、代码、完整键匹配和市场、品种筛选能组合，分页以可检索目录为界。
- [ ] 点击后主图、标题和最近列表同步，重复访问只更新最近位置。
- [ ] 无目录时说明检索限制，最近记录不能冒充全库，可继续输入完整键。

浏览器检查真实收盘时刻和跨页样本，复用行情查询契约与现有图表库。按 ADR-0004、0006 核对时间与来源。

<a id="web24"></a>

### WEB24 · [#184](https://github.com/plake113/vnpy-web/issues/184) · 让价格均线和成交量随原始行情更新

[行情与图表研究 · #155](https://github.com/plake113/vnpy-web/issues/155)　/　Q35、Q52　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB09](#web09)　　**后续使用本票**　[WEB38](#web38)、[WEB42](#web42)

默认显示四条均线和成交量副图，按已加载的连续历史计算读数。

- [ ] 默认 MA 5、10、20、60 与 VOL 开启，预热不足留空。
- [ ] 用已知收盘序列核对首个有效值，翻页边界不重置窗口，缺口不补虚构价格。
- [ ] 切换周期后图例和成交量对应当前 K 线，不沿用上个标的数据。

浏览器检查真实收盘时刻和跨页样本，复用行情查询契约与现有图表库。按 ADR-0004、0006 核对时间与来源。

<a id="web25"></a>

### WEB25 · [#185](https://github.com/plake113/vnpy-web/issues/185) · 绘制并管理水平线和趋势线

[行情与图表研究 · #155](https://github.com/plake113/vnpy-web/issues/155)　/　Q54　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB09](#web09)　　**后续使用本票**　[WEB44](#web44)

将研究标注锚定到实际时刻与价格，跨缩放和重开后仍可核查。

- [ ] 工具栏默认收起，两种线均可创建、编辑和确认删除，Esc 可中止未完成绘制。
- [ ] 滚动、缩放或补载历史后锚点仍落在原时间与价格。
- [ ] 同一标的不同周期以及不同标的之间互相隔离，重开可恢复。

浏览器检查真实收盘时刻和跨页样本，复用行情查询契约与现有图表库。按 ADR-0004、0006 核对时间与来源。

<a id="web26"></a>

### WEB26 · [#186](https://github.com/plake113/vnpy-web/issues/186) · 从覆盖日历下钻异常交易日

[数据覆盖与质量检查 · #156](https://github.com/plake113/vnpy-web/issues/156)　/　Q60、Q61、Q64　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB03](#web03)、[WEB11](#web11)　　**后续使用本票**　[WEB46](#web46)

显示单标的覆盖热力图，在日历和原始记录间往返核查。

- [ ] 蓝、黄、红、浅灰、斜纹配文字图例标明完整、不完整、缺失、非交易日、未知，未覆盖单独解释。
- [ ] 悬停查看预期和实际数量，选择异常日能打开相应日期的原始记录，缺失日不跳到最近有值日。
- [ ] 按年份和周期切换后范围同步，日历不可用仍可查原始数据，首个有效会话前无记录不得误报为区间内断档。

浏览器用有记录、无记录和缺证据的样本核对范围与只读行为。时间和来源按 ADR-0004、0006。

<a id="web27"></a>

### WEB27 · [#187](https://github.com/plake113/vnpy-web/issues/187) · 在详情中追溯来源与不复权证据

[数据覆盖与质量检查 · #156](https://github.com/plake113/vnpy-web/issues/156)　/　Q60、Q63　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB04](#web04)、[WEB11](#web11)　　**后续使用本票**　[WEB45](#web45)、[WEB46](#web46)

按当前周期和选区查看批次归属，解释为何某些记录尚未核实。

- [ ] 展示已提交批次、来源、导入时间和证据类型，支持区间含多批次及部分记录缺失。
- [ ] 区分供应商依据、操作人声明和无证据，不能通过界面手工标为通过。
- [ ] 切换标的时旧批次不残留，来源读取失败只影响该面板。

浏览器用有记录、无记录和缺证据的样本核对范围与只读行为。时间和来源按 ADR-0004、0006。

<a id="web28"></a>

### WEB28 · [#188](https://github.com/plake113/vnpy-web/issues/188) · 从维护历史找到只读处理建议

[数据覆盖与质量检查 · #156](https://github.com/plake113/vnpy-web/issues/156)　/　Q58、Q63、Q64　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB04](#web04)、[WEB10](#web10)　　**后续使用本票**　无

在概览和维护页核对可证明的最近记录，沿既有命令行流程处理后返回重检。

- [ ] 记录按时间呈现实际操作、范围及可核实结果，未知操作或无记录不编造。
- [ ] 日线缺失、分钟不完整和缺少来源证据各有针对性建议，明确仍须操作人处理。
- [ ] 页面无导入、修复、重写和补跑动作，返回检查入口保留问题标的与日期。

浏览器用有记录、无记录和缺证据的样本核对范围与只读行为。时间和来源按 ADR-0004、0006。

<a id="web29"></a>

### WEB29 · [#189](https://github.com/plake113/vnpy-web/issues/189) · 按版本阅读策略规则和信号示意

[策略版本与参数方案 · #157](https://github.com/plake113/vnpy-web/issues/157)　/　Q67　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB13](#web13)　　**后续使用本票**　无

对已核对版本提供交易规则、决策流程及示意图，明确说明使用条件。

- [ ] 双均线示例区分收盘决策、最早下一根执行、进场条件、退出和止损。
- [ ] 链路验证策略明确标注用途，示意图与真实运行数据分开。
- [ ] 缺少版本说明时保持未知，不显示其他版本规则，不执行策略源代码。

浏览器验证用户操作和最终记录，复用策略、预检、任务或结果查询契约。按 ADR-0017 区分任务和已发布运行。

<a id="web30"></a>

### WEB30 · [#190](https://github.com/plake113/vnpy-web/issues/190) · 按策略声明填写与校验参数

[策略版本与参数方案 · #157](https://github.com/plake113/vnpy-web/issues/157)　/　Q68、Q69　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB13](#web13)　　**后续使用本票**　[WEB47](#web47)、[WEB48](#web48)

选择版本后根据声明填写整数、十进制及关联字段，并主动决定是否载入示例。

- [ ] 核对必填、上下界与快线小于慢线，异常定位到涉及字段，保留十进制精度。
- [ ] 示例只在显式载入后生效，无专属参数策略允许空对象，未知字段不能进入配置。
- [ ] 切换版本后重读声明，不沿用之前版本的值与校验结论。

浏览器验证用户操作和最终记录，复用策略、预检、任务或结果查询契约。按 ADR-0017 区分任务和已发布运行。

<a id="web31"></a>

### WEB31 · [#191](https://github.com/plake113/vnpy-web/issues/191) · 从顶部跟踪任务的真实阶段和进度

[回测中心与任务生命周期 · #158](https://github.com/plake113/vnpy-web/issues/158)　/　Q17、Q22、Q40、Q78　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB15](#web15)　　**后续使用本票**　[WEB49](#web49)、[WEB67](#web67)、[WEB78](#web78)

跨页、关闭详情和重新打开浏览器后，按真实任务查询恢复后台进度。

- [ ] 总会话未知只显示阶段，预热与无交易日按服务端计数，满格但打包或发布时不提供报告。
- [ ] 切换页面和关闭详情不发送取消，刷新重新定位任务，过时响应不会让终态倒退。
- [ ] 查询失败显示上次状态及检查时间，重试只读，正常终态停止无意义的更新。

浏览器验证用户操作和最终记录，复用策略、预检、任务或结果查询契约。按 ADR-0017 区分任务和已发布运行。

<a id="web32"></a>

### WEB32 · [#192](https://github.com/plake113/vnpy-web/issues/192) · 按口径呈现六项核心指标

[回测报告、交易复盘与对比 · #159](https://github.com/plake113/vnpy-web/issues/159)　/　Q32、Q82　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB16](#web16)　　**后续使用本票**　[WEB37](#web37)、[WEB40](#web40)、[WEB52](#web52)、[WEB58](#web58)

在总览按固定顺序查看指标、单位、样本限制及无定义原因。

- [ ] 总收益率、最大资产回撤率、夏普比率、胜率、盈亏比、平仓交易数逐项与后端同一次运行核对。
- [ ] 真实零与无定义不同，零平仓时胜率展示原因，短样本有明确提醒。
- [ ] 旧版无单位或缺口径时不擅自补值，切换运行后不沿用上份指标。

浏览器对照现有结果 API 样本测试，保留缺字段旧包与零值用例。遵循 ADR-0007 至 0015。

<a id="web33"></a>

### WEB33 · [#193](https://github.com/plake113/vnpy-web/issues/193) · 查看全程盯市净值与已实现权益

[回测报告、交易复盘与对比 · #159](https://github.com/plake113/vnpy-web/issues/159)　/　Q20、Q83　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB16](#web16)　　**后续使用本票**　[WEB38](#web38)、[WEB40](#web40)、[WEB50](#web50)、[WEB52](#web52)、[WEB58](#web58)、[WEB59](#web59)

用完整逐日记录比较两种权益及各自回撤，联动查看同一交易日的账户变化。

- [ ] 用跨三页的运行核对首日、页边界、末日与总数，部分加载失败明确覆盖并允许重试。
- [ ] 金额和归一化可切换，显隐、缩放、平移、锁定日期及复位后，两条回撤各自对应正确权益。
- [ ] 日期读数与原记录的当日损益、浮动盈亏和持仓一致，基准不可用时不强行归一化。

浏览器对照现有结果 API 样本测试，保留缺字段旧包与零值用例。遵循 ADR-0007 至 0015。

<a id="web34"></a>

### WEB34 · [#194](https://github.com/plake113/vnpy-web/issues/194) · 核对实际生效的运行配置

[回测报告、交易复盘与对比 · #159](https://github.com/plake113/vnpy-web/issues/159)　/　Q18、Q19、Q81　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB16](#web16)　　**后续使用本票**　[WEB40](#web40)、[WEB73](#web73)、[WEB79](#web79)

追溯申请与实际日期、策略版本、参数、交易规格及行情快照，为复跑提供可信来源。

- [ ] 显示实际记录的窗口、账户、费用、滑点、规格来源与快照，区分请求值和实际值。
- [ ] 旧版缺参数、归属或直接来源时标为未记录，不套用现有策略默认值。
- [ ] 同策略两份运行切换后身份与配置一致，复制标识无本机路径，不依赖当前策略目录。

浏览器对照现有结果 API 样本测试，保留缺字段旧包与零值用例。遵循 ADR-0007 至 0015。

<a id="web35"></a>

### WEB35 · [#195](https://github.com/plake113/vnpy-web/issues/195) · 按日期联动每日账户与每日持仓

[回测报告、交易复盘与对比 · #159](https://github.com/plake113/vnpy-web/issues/159)　/　Q20、Q86　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB16](#web16)　　**后续使用本票**　[WEB51](#web51)

在复盘中按交易日查看账户、持仓数量、批次和止损，保留没有持仓的会话。

- [ ] 按日读取账户和持仓两类明细，选择日期后按真实日期定位，不按分页行号配对。
- [ ] 同日多批持仓分行，空仓与查询失败区分，切换页签保留日期。
- [ ] 跨页筛选、排序和列宽、列显隐设置可验证，未取得全量时明确范围。

浏览器对照现有结果 API 样本测试，保留缺字段旧包与零值用例。遵循 ADR-0007 至 0015。

<a id="web36"></a>

### WEB36 · [#196](https://github.com/plake113/vnpy-web/issues/196) · 在加载、空结果及局部失败时保留研究现场

[设置、反馈与异常恢复 · #160](https://github.com/plake113/vnpy-web/issues/160)　/　Q27、Q95　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB10](#web10)、[WEB14](#web14)、[WEB17](#web17)　　**后续使用本票**　[WEB79](#web79)

从报告列表和数据概览验证统一的加载、降级、找不到资源与恢复行为。

- [ ] 首次加载有骨架，刷新保留可辨时效的旧内容，真实空列表提供起点，筛选无结果可清空。
- [ ] 局部失败只重试对应区域，网络中断后可恢复，其他可用内容和原筛选仍在。
- [ ] 版本不兼容和 404 显示不同影响、返回及重试路径，查询失败不当成没有记录。

在真实浏览器核对可见结果、键盘操作与回访状态。使用已确认的离线原型作交互参照，运行数据取自隔离服务。

<a id="web37"></a>

### WEB37 · [#197](https://github.com/plake113/vnpy-web/issues/197) · 切换涨跌配色且不影响业务状态

[靛蓝工作台与视觉规范 · #153](https://github.com/plake113/vnpy-web/issues/153)　/　Q30、Q33　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB07](#web07)、[WEB09](#web09)、[WEB32](#web32)　　**后续使用本票**　[WEB61](#web61)

在行情与收益显示之间全局切换红涨绿跌和绿涨红跌。

- [ ] 默认红涨绿跌，切换后 K 线与收益数字同步，刷新仍有效。
- [ ] 涨跌有符号或文字辅助，平盘和空值不使用上涨样式。
- [ ] 服务故障、保存成功与数据质量图例不随涨跌偏好反转。

在真实浏览器核对可见结果、键盘操作与回访状态。使用已确认的离线原型作交互参照，运行数据取自隔离服务。

<a id="web38"></a>

### WEB38 · [#198](https://github.com/plake113/vnpy-web/issues/198) · 统一价格图与权益图的读数体验

[靛蓝工作台与视觉规范 · #153](https://github.com/plake113/vnpy-web/issues/153)　/　Q35、Q36　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB07](#web07)、[WEB24](#web24)、[WEB33](#web33)　　**后续使用本票**　无

在两种图表用同样的光标、图例和时间轴规则核对实际时刻。

- [ ] 主副图在同一交易日或收盘时刻显示对应价格、数量或金额。
- [ ] 切换主题和缩放后日期、单位与已锁定位置不漂移，暗色坐标清晰。
- [ ] 移动光标不触发面板动画，缺失交易日与空指标不补值。

在真实浏览器核对可见结果、键盘操作与回访状态。使用已确认的离线原型作交互参照，运行数据取自隔离服务。

<a id="web39"></a>

### WEB39 · [#199](https://github.com/plake113/vnpy-web/issues/199) · 在工作台查看最近五条独立回测

[全局应用外壳与工作台 · #154](https://github.com/plake113/vnpy-web/issues/154)　/　Q45、Q46　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB18](#web18)　　**后续使用本票**　[WEB63](#web63)

合并已发布运行与仍需处理的任务，筛选后直达正确详情。

- [ ] 准备超过一页且有重复引用的记录，按真实时间取最新五条，同一成功任务与报告去重。
- [ ] 支持全部、已完成、需处理与全部历史，成功到报告、其他到详情，独立命令行报告保留。
- [ ] 一侧查询失败明确提示范围不全并允许重试，不误报无历史，不展示自选行情卡。

浏览器验证用户操作和最终记录，复用策略、预检、任务或结果查询契约。按 ADR-0017 区分任务和已发布运行。

<a id="web40"></a>

### WEB40 · [#200](https://github.com/plake113/vnpy-web/issues/200) · 在工作台和历史列表复用报告缩略图

[全局应用外壳与工作台 · #154](https://github.com/plake113/vnpy-web/issues/154)　/　Q44、Q73　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB14](#web14)、[WEB32](#web32)、[WEB33](#web33)、[WEB34](#web34)　　**后续使用本票**　[WEB56](#web56)、[WEB75](#web75)

用同一次运行的净值走势、总收益率和最大资产回撤率判断是否值得深入查看。

- [ ] 参数和指标按运行标识从已发布详情核对，不从列表摘要倒推。只显示总收益率、最大资产回撤率与净值缩略图。
- [ ] 列表与工作台同一运行的数值与报告一致，无参数的旧包标为未记录。
- [ ] 分页不全或加载失败时不把首段当成全程，切换记录后迟到的缩略图不显示到别的记录上。

在真实浏览器核对可见结果、键盘操作与回访状态。使用已确认的离线原型作交互参照，运行数据取自隔离服务。

<a id="web41"></a>

### WEB41 · [#201](https://github.com/plake113/vnpy-web/issues/201) · 按本机分组维护自选顺序

[行情与图表研究 · #155](https://github.com/plake113/vnpy-web/issues/155)　/　Q50　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB23](#web23)　　**后续使用本票**　[WEB69](#web69)

在右侧自选列表管理关注标的、分组和排序。

- [ ] 可新建与重命名分组，空名称、同组重复标的有明确反馈。
- [ ] 拖动排序、加入及移出后重开仍保持，各组之间互不影响。
- [ ] 移出自选不删除标注和行情，存储失败时保留会话并说明。

浏览器检查真实收盘时刻和跨页样本，复用行情查询契约与现有图表库。按 ADR-0004、0006 核对时间与来源。

<a id="web42"></a>

### WEB42 · [#202](https://github.com/plake113/vnpy-web/issues/202) · 按需添加技术指标并保存样式

[行情与图表研究 · #155](https://github.com/plake113/vnpy-web/issues/155)　/　Q52　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB24](#web24)　　**后续使用本票**　无

选择额外指标，调整各自参数、颜色、显隐和适用线宽。

- [ ] EMA、BOLL、MACD、RSI、KDJ 初始关闭，启用后与已知样本及明确的初始化口径一致。
- [ ] 无效周期或关联参数指出原因，原图不被破坏，样本不足留空。
- [ ] 修改一项不改变其他指标，刷新和恢复默认都有可验证结果。

浏览器检查真实收盘时刻和跨页样本，复用行情查询契约与现有图表库。按 ADR-0004、0006 核对时间与来源。

<a id="web43"></a>

### WEB43 · [#203](https://github.com/plake113/vnpy-web/issues/203) · 用键盘和鼠标定位历史 K 线

[行情与图表研究 · #155](https://github.com/plake113/vnpy-web/issues/155)　/　Q53、Q91　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB19](#web19)、[WEB21](#web21)、[WEB23](#web23)　　**后续使用本票**　无

在图上缩放平移，逐根读数或切换标的，不打断文本编辑。

- [ ] 滚轮缩放、拖动平移、双击价格轴自动缩放，主图放大后可还原。
- [ ] 左右键逐根，边界停在有效记录，上下键按当前列表切标的，直接键入代码可搜索。
- [ ] 输入法、搜索框及弹层优先，退出后回到原图焦点。

浏览器检查真实收盘时刻和跨页样本，复用行情查询契约与现有图表库。按 ADR-0004、0006 核对时间与来源。

<a id="web44"></a>

### WEB44 · [#204](https://github.com/plake113/vnpy-web/issues/204) · 用矩形、文字和测量工具选择区间

[行情与图表研究 · #155](https://github.com/plake113/vnpy-web/issues/155)　/　Q54、Q56　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB25](#web25)　　**后续使用本票**　[WEB64](#web64)、[WEB69](#web69)

给一段行情写注释或测量跨度，并把临时测量与研究选区分开。

- [ ] 矩形与文字可修改、删除及重开恢复，文字按纯文本显示。
- [ ] 测量正反两个方向显示一致的首尾时间与有方向的价格变化。
- [ ] 清除测量不清除回测选区，清除选区不删除永久标注。

浏览器检查真实收盘时刻和跨页样本，复用行情查询契约与现有图表库。按 ADR-0004、0006 核对时间与来源。

<a id="web45"></a>

### WEB45 · [#205](https://github.com/plake113/vnpy-web/issues/205) · 从行情图识别不复权证据和缺口

[行情与图表研究 · #155](https://github.com/plake113/vnpy-web/issues/155)　/　Q55、Q64　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB09](#web09)、[WEB27](#web27)　　**后续使用本票**　无

查看实际记录对应的来源结论，从异常位置进入同标的的来源核查。

- [ ] 不复权展示口径和已核实证据分开，证据不足不能标为已验证。
- [ ] 展示实际截至时刻，午休与未确认缺口分开，缺口原因不推断为停牌。
- [ ] 来源服务异常时仍能看已读行情并重试，跳转保留标的、周期和日期。

浏览器检查真实收盘时刻和跨页样本，复用行情查询契约与现有图表库。按 ADR-0004、0006 核对时间与来源。

<a id="web46"></a>

### WEB46 · [#206](https://github.com/plake113/vnpy-web/issues/206) · 检查一个或多个标的并重查过期结论

[数据覆盖与质量检查 · #156](https://github.com/plake113/vnpy-web/issues/156)　/　Q59、Q61、Q62、Q64　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB12](#web12)、[WEB26](#web26)、[WEB27](#web27)　　**后续使用本票**　[WEB64](#web64)、[WEB67](#web67)

在质量页发起按区间的检查，查看问题并进入具体日期、来源和处理建议。

- [ ] 单标的和多选逐项显示通过、异常、待核实或请求失败，单项失败可单独重试。
- [ ] 标的、区间、周期或可识别版本改变时旧结果失效，无法核实时不可沿用通过状态。
- [ ] 结果分列数据质量和回测数据条件，跳转日历或来源后可返回，检查不自动修复或提交。

浏览器用有记录、无记录和缺证据的样本核对范围与只读行为。时间和来源按 ADR-0004、0006。

<a id="web47"></a>

### WEB47 · [#207](https://github.com/plake113/vnpy-web/issues/207) · 保存与管理本机参数方案

[策略版本与参数方案 · #157](https://github.com/plake113/vnpy-web/issues/157)　/　Q70　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB30](#web30)　　**后续使用本票**　[WEB69](#web69)、[WEB76](#web76)

为同一策略版本保存带名称、备注和参数的多套方案，并可编辑、载入或删除。

- [ ] 同版本重名或空名有提示，载入时重新校验当前声明，不跨版本套用。
- [ ] 已载入参数独立于后续方案编辑，删除需确认且保留历史与草稿。
- [ ] 本机存储失败提示仅会话有效，保存方案不会创建任务。

浏览器验证用户操作和最终记录，复用策略、预检、任务或结果查询契约。按 ADR-0017 区分任务和已发布运行。

<a id="web48"></a>

### WEB48 · [#208](https://github.com/plake113/vnpy-web/issues/208) · 在宽抽屉完成五组日线回测配置

[回测中心与任务生命周期 · #158](https://github.com/plake113/vnpy-web/issues/158)　/　Q13、Q14、Q74　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB30](#web30)　　**后续使用本票**　[WEB53](#web53)、[WEB54](#web54)、[WEB57](#web57)

从回测中心新建单标的日线配置，使用统一参数表单，固定底部保存和预检区域。

- [ ] 按对象、区间与数据、策略参数、账户、交易设置分组，收起高级项不丢值，未接入动作禁用并说明。
- [ ] 首尾日均包含，资金为正，最小交易单位为正整数，费用和滑点非负，年化无风险利率标清单位，编辑观察窗口可见当前根数。
- [ ] 选择按元数据解析时省略价格变动字段，显式值必须为正，输入精度和原值可复核。

浏览器验证用户操作和最终记录，复用策略、预检、任务或结果查询契约。按 ADR-0017 区分任务和已发布运行。

<a id="web49"></a>

### WEB49 · [#209](https://github.com/plake113/vnpy-web/issues/209) · 安全取消并等待清理结束

[回测中心与任务生命周期 · #158](https://github.com/plake113/vnpy-web/issues/158)　/　Q79、Q93　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB17](#web17)、[WEB31](#web31)　　**后续使用本票**　无

仅允许对服务端标明可取消的任务申请取消，明确取消与发布的先后。

- [ ] 确认前不发送请求，受理前阶段取消返回已取消，计算中受理取消后仍显示清理中。
- [ ] 取消中不可重复申请或提前释放名额，清理完成后无截断报告。
- [ ] 发布中禁用取消，发生过晚冲突时重查状态并保留成功事实，关详情不代表取消。

浏览器验证用户操作和最终记录，复用策略、预检、任务或结果查询契约。按 ADR-0017 区分任务和已发布运行。

<a id="web50"></a>

### WEB50 · [#210](https://github.com/plake113/vnpy-web/issues/210) · 按三种标准分别定位回撤

[回测报告、交易复盘与对比 · #159](https://github.com/plake113/vnpy-web/issues/159)　/　Q84　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB33](#web33)　　**后续使用本票**　无

从最大幅度、最大金额或最长持续期进入对应的峰谷区间。

- [ ] 构造三者不重合的样本，点击后高亮正确权益曲线和区间。
- [ ] 峰值、谷底、恢复日以及会话跨度与完整记录一致，期末未恢复不虚构恢复日。
- [ ] 缺少依据或无回撤时给出说明，复位后回到完整图域。

浏览器对照现有结果 API 样本测试，保留缺字段旧包与零值用例。遵循 ADR-0007 至 0015。

<a id="web51"></a>

### WEB51 · [#211](https://github.com/plake113/vnpy-web/issues/211) · 从平仓交易追到执行事件和仓位批次

[回测报告、交易复盘与对比 · #159](https://github.com/plake113/vnpy-web/issues/159)　/　Q20、Q86　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB35](#web35)　　**后续使用本票**　[WEB58](#web58)、[WEB59](#web59)、[WEB60](#web60)、[WEB70](#web70)

默认打开平仓交易，按会话内执行序号与仓位批次关联到账户、持仓和执行事件。

- [ ] 四类明细共享当前运行，执行表保留跳过等非成交记录，未平仓持仓不制造平仓行。
- [ ] 同日多批次、同批部分平仓和多次执行分别可查，选中交易准确定位对应批次与事件。
- [ ] 跨分页、筛选或调整列后仍按身份定位，目标暂不可见时允许清除筛选。

浏览器对照现有结果 API 样本测试，保留缺字段旧包与零值用例。遵循 ADR-0007 至 0015。

<a id="web52"></a>

### WEB52 · [#212](https://github.com/plake113/vnpy-web/issues/212) · 选定 A/B 并核对条件、指标和曲线

[回测报告、交易复盘与对比 · #159](https://github.com/plake113/vnpy-web/issues/159)　/　Q19、Q80、Q88　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB14](#web14)、[WEB32](#web32)、[WEB33](#web33)　　**后续使用本票**　[WEB55](#web55)、[WEB56](#web56)、[WEB60](#web60)

按选择顺序打开独立对比，先读条件和参数变化，再决定是否展示差值。

- [ ] 仅选择两个对象才开放比较，允许清空和交换，按有序标识调用比较接口，费用、窗口、快照及单参数变化可追溯。
- [ ] 依服务端可比性展示 B 减 A，收益差用百分点，交换后非零差反号。条件不同、信息不足或无定义项仅列原值与原因。
- [ ] 两侧按实际日期同步光标，单侧缺日留空，曲线不以行号硬对齐，缺页明确标出。

浏览器对照现有结果 API 样本测试，保留缺字段旧包与零值用例。遵循 ADR-0007 至 0015。

<a id="web53"></a>

### WEB53 · [#213](https://github.com/plake113/vnpy-web/issues/213) · 让所有入口共享一份研究上下文

[从配置到复盘的研究流程 · #151](https://github.com/plake113/vnpy-web/issues/151)　/　Q13、Q14、Q72　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB48](#web48)　　**后续使用本票**　[WEB63](#web63)、[WEB64](#web64)、[WEB67](#web67)、[WEB73](#web73)

从工作台或选中的策略开始编辑，在同一配置视图中接收来源、选区和返回位置。

- [ ] 工作台新建不混入上一份任务的版本，策略入口保留明确选定的版本和参数。
- [ ] 进入前区分显式传值与未指定值，零费用不被当作空值。
- [ ] 关闭未更改的配置能回到原入口，表单全文和提交键不进入地址。

浏览器验证用户操作和最终记录，复用策略、预检、任务或结果查询契约。按 ADR-0017 区分任务和已发布运行。

<a id="web54"></a>

### WEB54 · [#214](https://github.com/plake113/vnpy-web/issues/214) · 保存、恢复和删除本机回测草稿

[从配置到复盘的研究流程 · #151](https://github.com/plake113/vnpy-web/issues/151)　/　Q15、Q47、Q73　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB48](#web48)　　**后续使用本票**　[WEB62](#web62)、[WEB69](#web69)、[WEB72](#web72)、[WEB75](#web75)、[WEB76](#web76)、[WEB77](#web77)

将部分填写的配置保存为草稿，并区分编辑恢复副本与上次手动保存的内容。

- [ ] 填一半保存后重开，空字段、来源与数值精度保持，草稿不产生任务。
- [ ] 修改后意外刷新可选择恢复，原已保存版本仍在，另一个草稿不被覆盖。
- [ ] 确认删除只影响对应草稿，取消不变，本机存储失败不能显示持久保存成功。

浏览器验证用户操作和最终记录，复用策略、预检、任务或结果查询契约。按 ADR-0017 区分任务和已发布运行。

<a id="web55"></a>

### WEB55 · [#215](https://github.com/plake113/vnpy-web/issues/215) · 用浏览器标签页复访报告和有序对比

[页面布局与交互层级 · #152](https://github.com/plake113/vnpy-web/issues/152)　/　Q23、Q26、Q80　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB52](#web52)　　**后续使用本票**　[WEB69](#web69)

在不同标签页核对两份报告，刷新或返回时保持各自身份和分析位置。

- [ ] 分别用新标签打开 A 和 B，报告标题及固定页头独立，滚动长表仍能辨认当前运行。
- [ ] 刷新对比页保持 A/B 顺序，前进后退能返回原页签和历史筛选。
- [ ] 失效地址解释对象不可用，不自动替换成最新报告或泄露本机信息。

在真实浏览器核对可见结果、键盘操作与回访状态。使用已确认的离线原型作交互参照，运行数据取自隔离服务。

<a id="web56"></a>

### WEB56 · [#216](https://github.com/plake113/vnpy-web/issues/216) · 从策略版本追溯历史回测并选两份比较

[策略版本与参数方案 · #157](https://github.com/plake113/vnpy-web/issues/157)　/　Q71、Q80　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB13](#web13)、[WEB40](#web40)、[WEB52](#web52)　　**后续使用本票**　无

在策略页精确查看该版本的最近五份报告、全部历史和有序对比。

- [ ] 以策略标识和版本组合查询，近五条与完整分页一致，无报告时指向配置或任务历史。
- [ ] 标的、参数、收益和回撤复用历史列表及详情能力，未记录值明确标识，失败和取消的任务另查任务记录。
- [ ] 选两份进入有序对比，返回保留策略版本和列表状态。

浏览器验证用户操作和最终记录，复用策略、预检、任务或结果查询契约。按 ADR-0017 区分任务和已发布运行。

<a id="web57"></a>

### WEB57 · [#217](https://github.com/plake113/vnpy-web/issues/217) · 只读预检并核对规范化配置

[回测中心与任务生命周期 · #158](https://github.com/plake113/vnpy-web/issues/158)　/　Q16、Q75　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB48](#web48)　　**后续使用本票**　[WEB62](#web62)、[WEB65](#web65)、[WEB66](#web66)

完整有效的编辑可触发自动预检，也能手动刷新，展示本次配置摘要和待运行时核验项。

- [ ] 使用已有预检接口，422 映射到对应字段，错误不清空其他分组。
- [ ] 展示规范化请求、实际窗口与未核验的行情和规格，自动价格字段返回空时仍保持自动。
- [ ] 编辑任意执行字段后通过状态立即失效，模拟旧请求迟到也不能恢复通过，预检无任务写入。

浏览器验证用户操作和最终记录，复用策略、预检、任务或结果查询契约。按 ADR-0017 区分任务和已发布运行。

<a id="web58"></a>

### WEB58 · [#218](https://github.com/plake113/vnpy-web/issues/218) · 按月分析绩效并下钻对应账本

[回测报告、交易复盘与对比 · #159](https://github.com/plake113/vnpy-web/issues/159)　/　Q20、Q85　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB32](#web32)、[WEB33](#web33)、[WEB51](#web51)　　**后续使用本票**　无

在绩效页按月份检查收益表现、交易质量、利润来源和风险，选择月份后限定明细。

- [ ] 月度与年度收益、分笔盈亏、盈利贡献和日收益分布以完整范围及原指标为依据，无数据月份不填零。
- [ ] 选月后标出起止日期并能打开当月账本，全报告指标仍为原区间，清除后恢复全部明细。
- [ ] 缺页时禁用受影响的整段统计并解释范围，零交易和无盈利样本不产生虚构比例。

浏览器对照现有结果 API 样本测试，保留缺字段旧包与零值用例。遵循 ADR-0007 至 0015。

<a id="web59"></a>

### WEB59 · [#219](https://github.com/plake113/vnpy-web/issues/219) · 在日线图上双向定位执行事件

[回测报告、交易复盘与对比 · #159](https://github.com/plake113/vnpy-web/issues/159)　/　Q20、Q87　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB05](#web05)、[WEB09](#web09)、[WEB33](#web33)、[WEB51](#web51)　　**后续使用本票**　[WEB68](#web68)

复用行情图叠加开仓、平仓及止损标记，并按账本精确联动。

- [ ] 点击执行行定位相应交易日、价格和执行序号，反向点击标记可定位同日的正确记录。
- [ ] 快照不同或无法核验时持续提示仅按日期关联，不能按成交反推信号。
- [ ] 行情读取失败保留权益和四类明细，重试图表不丢失选中事件，网格和涨跌色沿用当前图表偏好。

浏览器对照现有结果 API 样本测试，保留缺字段旧包与零值用例。遵循 ADR-0007 至 0015。

<a id="web60"></a>

### WEB60 · [#220](https://github.com/plake113/vnpy-web/issues/220) · 从首次执行差异跳转到相应账本

[回测报告、交易复盘与对比 · #159](https://github.com/plake113/vnpy-web/issues/159)　/　Q19、Q20、Q88　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB51](#web51)、[WEB52](#web52)　　**后续使用本票**　[WEB74](#web74)

在有序对比中找到第一次执行记录变化，并可在报告与对比之间往返。

- [ ] 以服务端返回的会话、会话内序号和差异字段为准，区分两侧字段变化、单侧缺记录与无差异。
- [ ] 只有存在事件的一边可以跳转，进入正确报告、页签和事件，不推断信号时刻。
- [ ] 返回保持原 A/B 顺序和查看位置，交换后重新核对事件，信息不足时不宣称完全相同。

浏览器对照现有结果 API 样本测试，保留缺字段旧包与零值用例。遵循 ADR-0007 至 0015。

<a id="web61"></a>

### WEB61 · [#221](https://github.com/plake113/vnpy-web/issues/221) · 从一个设置窗口管理外观、工作区和图表

[设置、反馈与异常恢复 · #160](https://github.com/plake113/vnpy-web/issues/160)　/　Q89、Q90、Q91　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB20](#web20)、[WEB21](#web21)、[WEB37](#web37)　　**后续使用本票**　[WEB69](#web69)、[WEB80](#web80)

侧栏底部打开约 800 px 的集中设置，行情快捷设置与全局使用同一组偏好。

- [ ] 外观、工作区、图表、通知、快捷键、关于均可进入，窄窗分类可横向切换，未接入功能如实说明。
- [ ] 主题、密度、涨跌色、默认周期、网格与十字光标在适用页面一致，语言和时区固定。
- [ ] 工作区可选择启动工作台、行情或上次页面，可切换侧栏记忆，键位帮助与真实命令一致。

在真实浏览器核对可见结果、键盘操作与回访状态。使用已确认的离线原型作交互参照，运行数据取自隔离服务。

<a id="web62"></a>

### WEB62 · [#222](https://github.com/plake113/vnpy-web/issues/222) · 离开编辑中的配置时保护改动

[从配置到复盘的研究流程 · #151](https://github.com/plake113/vnpy-web/issues/151)　/　Q15、Q16、Q93　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB17](#web17)、[WEB54](#web54)、[WEB57](#web57)　　**后续使用本票**　[WEB70](#web70)

让导航、返回和关闭抽屉对未保存输入给出一致的选择。

- [ ] 应用内分别选择保存草稿、放弃修改和继续编辑，去向及字段值符合选择。
- [ ] 放弃只清除本次改动和相应恢复副本，保存失败保留编辑，不能直接离开。
- [ ] 恢复旧输入时重新预检，真实刷新使用可恢复副本，不依赖浏览器自定义退出文案。

浏览器验证用户操作和最终记录，复用策略、预检、任务或结果查询契约。按 ADR-0017 区分任务和已发布运行。

<a id="web63"></a>

### WEB63 · [#223](https://github.com/plake113/vnpy-web/issues/223) · 提供真实的首次研究引导

[全局应用外壳与工作台 · #154](https://github.com/plake113/vnpy-web/issues/154)　/　Q1、Q7、Q46、Q48　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB08](#web08)、[WEB10](#web10)、[WEB39](#web39)、[WEB53](#web53)　　**后续使用本票**　[WEB79](#web79)

在没有历史的工作台引导检查数据、浏览策略、配置回测。

- [ ] 首次进入时三步分别打开数据、策略和统一配置，命令面板的新建动作也只打开配置。
- [ ] 已有记录时继续研究优先，查询失败时显示失败及重试，不能假定首次使用。
- [ ] 首次路径无样例收益、假任务和未开放交易模块，能从各步返回工作台。

在真实浏览器核对可见结果、键盘操作与回访状态。使用已确认的离线原型作交互参照，运行数据取自隔离服务。

<a id="web64"></a>

### WEB64 · [#224](https://github.com/plake113/vnpy-web/issues/224) · 把行情选区带入检查和日线回测

[行情与图表研究 · #155](https://github.com/plake113/vnpy-web/issues/155)　/　Q13、Q56、Q64　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB44](#web44)、[WEB46](#web46)、[WEB53](#web53)　　**后续使用本票**　无

选定历史区间后进入数据检查或新建回测，完成后可返回原图。

- [ ] 检查沿用标的、原周期及首尾日，从检查返回后选区与查看位置仍在。
- [ ] 一分钟选区仅传交易日期，显式提示回测用日线，未选区间时由用户确认日期。
- [ ] 切换标的后旧选区不串入新配置，往返不执行任务。

浏览器检查真实收盘时刻和跨页样本，复用行情查询契约与现有图表库。按 ADR-0004、0006 核对时间与来源。

<a id="web65"></a>

### WEB65 · [#225](https://github.com/plake113/vnpy-web/issues/225) · 核对实际最小观察窗口

[策略版本与参数方案 · #157](https://github.com/plake113/vnpy-web/issues/157)　/　Q69、Q72　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB57](#web57)　　**后续使用本票**　[WEB74](#web74)

在配置中对照目录静态下限与服务端预检所需窗口，按需采用实际最小值。

- [ ] 用双均线 5/20 和 10/30 核对分别需要 21 和 31 根，业务判断以服务端为准。
- [ ] 用户手填更长窗口时保留，过短时显示原因和修正路径，不能静默覆盖。
- [ ] 参数调整后旧结论立即失效，完整配置不足时只能标示静态下限。

浏览器验证用户操作和最终记录，复用策略、预检、任务或结果查询契约。按 ADR-0017 区分任务和已发布运行。

<a id="web66"></a>

### WEB66 · [#226](https://github.com/plake113/vnpy-web/issues/226) · 确认一次配置并受理一个后台任务

[回测中心与任务生命周期 · #158](https://github.com/plake113/vnpy-web/issues/158)　/　Q16、Q17、Q75、Q77　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB15](#web15)、[WEB57](#web57)　　**后续使用本票**　[WEB71](#web71)、[WEB72](#web72)、[WEB73](#web73)

核对摘要后明确确认运行，受理即展示对应任务，避免双击或未知回执引发新提交。

- [ ] 确认前无写入，确认时绑定提交键和对应不可变配置，连续点击只产生一个提交意图。
- [ ] 首次 202 进入原任务详情，同意图 200 重放返回同一 task_id，受理不等于成功。
- [ ] 未确认回执保留原键和配置并暂停重复运行，明确拒绝不伪造任务，键不进入链接或诊断。

浏览器验证用户操作和最终记录，复用策略、预检、任务或结果查询契约。按 ADR-0017 区分任务和已发布运行。

<a id="web67"></a>

### WEB67 · [#227](https://github.com/plake113/vnpy-web/issues/227) · 从失败阶段进入核查并识别发布待核对

[回测中心与任务生命周期 · #158](https://github.com/plake113/vnpy-web/issues/158)　/　Q64、Q77、Q79　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB31](#web31)、[WEB46](#web46)、[WEB53](#web53)　　**后续使用本票**　[WEB80](#web80)

对失败、中断和发布结果不明的任务分别提供正确处理入口。

- [ ] 从配置或失败任务按原标的和区间检查数据，返回保留编辑或原任务状态，检查不会重跑。
- [ ] 明确失败、中断与已取消保留原配置和诊断，尚未获得运行标识时无报告入口。
- [ ] 恢复标记为真时持续警告并禁止盲目新交，浏览器不能确认发布成功，服务端恢复后才重新判定。

浏览器验证用户操作和最终记录，复用策略、预检、任务或结果查询契约。按 ADR-0017 区分任务和已发布运行。

<a id="web68"></a>

### WEB68 · [#228](https://github.com/plake113/vnpy-web/issues/228) · 按批次显示持仓区间、止损线和盈亏连线

[回测报告、交易复盘与对比 · #159](https://github.com/plake113/vnpy-web/issues/159)　/　Q87　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB59](#web59)　　**后续使用本票**　无

独立开关持仓、止损、交易连线及适用均线，观察同批持仓的变化。

- [ ] 同日不同批次单独定位，部分平仓按实际数量连线，未平仓批次无虚构终点。
- [ ] 止损更新按可用记录展示，缺初始条件或策略参数时不编造轨迹和均线。
- [ ] 切换图层保持日期与所选批次，图例、账本和图上盈亏方向一致。

浏览器对照现有结果 API 样本测试，保留缺字段旧包与零值用例。遵循 ADR-0007 至 0015。

<a id="web69"></a>

### WEB69 · [#229](https://github.com/plake113/vnpy-web/issues/229) · 恢复启动位置并只重置偏好

[设置、反馈与异常恢复 · #160](https://github.com/plake113/vnpy-web/issues/160)　/　Q90　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB22](#web22)、[WEB41](#web41)、[WEB44](#web44)、[WEB47](#web47)、[WEB54](#web54)、[WEB55](#web55)、[WEB61](#web61)　　**后续使用本票**　无

保存本机设置，刷新恢复上次研究，明确确认后只清除偏好。

- [ ] 上次打开报告或有序对比后重启，恢复正确对象。直接链接优先，失效目标有返回路径。
- [ ] 恢复默认后跟随系统、红涨绿跌、标准密度、工作台启动、侧栏展开并记忆，取消则不变。
- [ ] 本机自选、收藏、画线、方案、草稿、通知和历史均保留，存储失败明确提示仅本次会话有效。

在真实浏览器核对可见结果、键盘操作与回访状态。使用已确认的离线原型作交互参照，运行数据取自隔离服务。

<a id="web70"></a>

### WEB70 · [#230](https://github.com/plake113/vnpy-web/issues/230) · 在窄屏完成查表、核对和确认

[页面布局与交互层级 · #152](https://github.com/plake113/vnpy-web/issues/152)　/　Q3、Q24、Q27、Q28　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB06](#web06)、[WEB11](#web11)、[WEB51](#web51)、[WEB62](#web62)　　**后续使用本票**　无

从列表打开详情并处理确认层，调整复盘分隔线后仍能回原记录。

- [ ] 对宽屏、笔记本和平板宽度逐一检查，长表只在自身区域横向滚动。
- [ ] 回测配置的主要按钮、详情关闭入口和弹窗可见，Esc 一次只退出一层。
- [ ] 复盘上图下表可拖动并恢复高度，收窄窗口后选中记录与筛选仍在。

在真实浏览器核对可见结果、键盘操作与回访状态。使用已确认的离线原型作交互参照，运行数据取自隔离服务。

<a id="web71"></a>

### WEB71 · [#231](https://github.com/plake113/vnpy-web/issues/231) · 在超时或断网后找回原提交

[回测中心与任务生命周期 · #158](https://github.com/plake113/vnpy-web/issues/158)　/　Q17、Q19、Q77　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB66](#web66)　　**后续使用本票**　[WEB74](#web74)

把响应丢失显示为提交待确认，允许核对已知任务或显式按原意图重放。

- [ ] 在服务已受理但浏览器未收到回执的场景刷新，仍可用原键原配置找回唯一任务。
- [ ] 同键异参冲突必须提示，不能改键重试、靠时间猜测或在恢复网络时自动重发。
- [ ] 本机无法持久保存意图时清楚提示风险，未知状态不显示为失败，不开放盲目复跑。

浏览器验证用户操作和最终记录，复用策略、预检、任务或结果查询契约。按 ADR-0017 区分任务和已发布运行。

<a id="web72"></a>

### WEB72 · [#232](https://github.com/plake113/vnpy-web/issues/232) · 只读、名额占用与存储故障时保留配置

[回测中心与任务生命周期 · #158](https://github.com/plake113/vnpy-web/issues/158)　/　Q15、Q77、Q94　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB54](#web54)、[WEB66](#web66)　　**后续使用本票**　[WEB78](#web78)、[WEB79](#web79)

准确说明当前无法执行的原因，允许保存草稿、返回修改或查看占用任务。

- [ ] 只读部署可读报告并预检，禁写时明确说明，未知权限不主动发试单。
- [ ] 忙时按返回的任务标识进入详情并能带原输入回来，同键冲突不展示为忙。
- [ ] 存储不可用与只读、发布待核对分开，恢复空闲后不排队、不自行提交。

浏览器验证用户操作和最终记录，复用策略、预检、任务或结果查询契约。按 ADR-0017 区分任务和已发布运行。

<a id="web73"></a>

### WEB73 · [#233](https://github.com/plake113/vnpy-web/issues/233) · 从终态任务或历史运行主动复跑

[回测中心与任务生命周期 · #158](https://github.com/plake113/vnpy-web/issues/158)　/　Q19、Q43、Q76、Q79、Q80　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB34](#web34)、[WEB53](#web53)、[WEB66](#web66)　　**后续使用本票**　[WEB74](#web74)、[WEB75](#web75)、[WEB76](#web76)、[WEB77](#web77)

将可用条件带回配置，允许修改并再确认，用新提交意图保留直接来源。

- [ ] 分别从成功、失败、取消、中断任务及独立命令行报告进入，来源字段只有直接任务或直接运行之一。
- [ ] 旧结果缺项提示补充，版本不存在时不得自动升级。在途或发布待核对任务不直接复跑。
- [ ] 预检后显式提交，新任务键与标识均不同，成功后产生新运行，原记录不改写。

浏览器验证用户操作和最终记录，复用策略、预检、任务或结果查询契约。按 ADR-0017 区分任务和已发布运行。

<a id="web74"></a>

### WEB74 · [#234](https://github.com/plake113/vnpy-web/issues/234) · 用两次真实双均线运行验收策略迭代

[从配置到复盘的研究流程 · #151](https://github.com/plake113/vnpy-web/issues/151)　/　Q5、Q17、Q18、Q19、Q20、Q96　/　端到端验收　/　[清单](#list)

**直接前置**　[WEB18](#web18)、[WEB60](#web60)、[WEB65](#web65)、[WEB71](#web71)、[WEB73](#web73)　　**后续使用本票**　无

在隔离的可执行部署从策略发起 A，再只改快线得到 B，核对首处执行差异并记录运行证据。

- [ ] 使用既有双均线对照样本，5/20 改为 10/20，固定标的、区间、费用及行情版本。
- [ ] 模拟首次回执丢失再恢复只得到一个 A，主动复跑得到独立的 B 和直接来源。
- [ ] 任务跳到正确报告，对比能定位已知首次差异并返回，A 的账本和已发布值始终不变。

在隔离部署用真实浏览器、临时行情与结果根验证，附请求结果、任务或运行标识及界面证据，不使用原型假数据。

<a id="web75"></a>

### WEB75 · [#235](https://github.com/plake113/vnpy-web/issues/235) · 从工作台继续上次研究

[全局应用外壳与工作台 · #154](https://github.com/plake113/vnpy-web/issues/154)　/　Q7、Q43、Q47　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB40](#web40)、[WEB54](#web54)、[WEB73](#web73)　　**后续使用本票**　无

按最近查看的对象恢复报告、任务或草稿，允许从报告修改并复跑。

- [ ] 分别打开三类对象后回首页，继续研究进入原对象，未完成任务不会被当成报告。
- [ ] 草稿、新建回测入口常驻，报告复跑进入带直接来源的配置。
- [ ] 失效引用说明原因并给历史入口，临时读取失败可重试，不自动打开另一条记录。

浏览器验证用户操作和最终记录，复用策略、预检、任务或结果查询契约。按 ADR-0017 区分任务和已发布运行。

<a id="web76"></a>

### WEB76 · [#236](https://github.com/plake113/vnpy-web/issues/236) · 带方案进入回测并处理失效版本

[策略版本与参数方案 · #157](https://github.com/plake113/vnpy-web/issues/157)　/　Q68、Q70、Q72　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB47](#web47)、[WEB54](#web54)、[WEB73](#web73)　　**后续使用本票**　无

让已选方案能带入统一配置，旧策略下架后仍能查回原结果。

- [ ] 从当前策略带入明确方案并显示来源，后续修改不回写原方案。
- [ ] 旧草稿、任务或报告引用未登记版本时允许读历史，禁止直接提交且提供重选入口。
- [ ] 重选后丢弃不兼容参数，其他有效输入保留，重新预检前不能运行。

浏览器验证用户操作和最终记录，复用策略、预检、任务或结果查询契约。按 ADR-0017 区分任务和已发布运行。

<a id="web77"></a>

### WEB77 · [#237](https://github.com/plake113/vnpy-web/issues/237) · 按字段来源记忆上次提交条件

[回测中心与任务生命周期 · #158](https://github.com/plake113/vnpy-web/issues/158)　/　Q76　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB54](#web54)、[WEB73](#web73)　　**后续使用本票**　无

区分显式方案、来源配置、本机草稿和上一次已提交的有效设置。

- [ ] 新建优先当前标的与选区，资金和利率来自上次已提交配置，费用与滑点按完整标的键隔离。
- [ ] 复跑与草稿原值优先，切换标的清除不适用的规格和费用，零值不会被覆盖。
- [ ] 编辑、预检或明确失败不更新提交记忆，切换来源可看到各字段出处并重新校验。

浏览器验证用户操作和最终记录，复用策略、预检、任务或结果查询契约。按 ADR-0017 区分任务和已发布运行。

<a id="web78"></a>

### WEB78 · [#238](https://github.com/plake113/vnpy-web/issues/238) · 逐项解释系统就绪与执行条件

[设置、反馈与异常恢复 · #160](https://github.com/plake113/vnpy-web/issues/160)　/　Q22、Q40、Q94　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB09](#web09)、[WEB31](#web31)、[WEB72](#web72)　　**后续使用本票**　[WEB80](#web80)

在顶部区分服务、数据库、最近行情、执行权限、名额和任务，显示检查时间与版本。

- [ ] 检查中、正常、部分异常和连接中断可辨，HTTP 200 但数据库 degraded 仍显示部分异常。
- [ ] 无写权限证据标为未确认，占用名额属于正常业务状态，不能通过试提交探测。
- [ ] 行情失败显示最近真实结果及时间，网络恢复只重查，不补交任何回测。

浏览器验证用户操作和最终记录，复用策略、预检、任务或结果查询契约。按 ADR-0017 区分任务和已发布运行。

<a id="web79"></a>

### WEB79 · [#239](https://github.com/plake113/vnpy-web/issues/239) · 在只读部署验收首版研究入口

[设置、反馈与异常恢复 · #160](https://github.com/plake113/vnpy-web/issues/160)　/　Q1、Q2、Q3、Q4、Q5、Q96　/　端到端验收　/　[清单](#list)

**直接前置**　[WEB06](#web06)、[WEB34](#web34)、[WEB36](#web36)、[WEB63](#web63)、[WEB72](#web72)　　**后续使用本票**　无

用真实只读环境验证首次使用、历史复盘与配置预检，排除演示内容和越界操作。

- [ ] 空环境从工作台找到数据、策略与新建入口，无虚构账户、收益、任务、场景开关和交易终端。
- [ ] 在只读部署查看命令行历史报告及实际运行配置，预检并保存草稿，确认没有创建任务或改写服务端文件。
- [ ] 窄窗口与桌面都能完成关键动作，记录部署模式、实际请求与结果，结合可执行双均线验收判断主路径。

在隔离部署用真实浏览器、临时行情与结果根验证，附请求结果、任务或运行标识及界面证据，不使用原型假数据。

<a id="web80"></a>

### WEB80 · [#240](https://github.com/plake113/vnpy-web/issues/240) · 在本机通知中心处理研究事件

[设置、反馈与异常恢复 · #160](https://github.com/plake113/vnpy-web/issues/160)　/　Q41、Q92　/　页面与交互　/　[清单](#list)

**直接前置**　[WEB61](#web61)、[WEB67](#web67)、[WEB78](#web78)　　**后续使用本票**　无

右侧约 380 px 面板保留最近事件，支持未读管理、分类偏好与按事件返回。

- [ ] 基于任务查询和真实异常生成通知，重复轮询去重，101 条事件仅保留最近 100 条，倒序展示。
- [ ] 设置中可开关类别，全部或未读筛选、角标和已读状态重开后正确，关闭提醒保留历史且不改任务。
- [ ] 完成到报告、异常到任务、行情问题到数据、连接异常到状态，目标缺失有解释，不承诺闭页推送。

浏览器验证用户操作和最终记录，复用策略、预检、任务或结果查询契约。按 ADR-0017 区分任务和已发布运行。

<a id="questions"></a>

## 题号追溯

每个题号都能反查到承接它的开发票。跨页设计会落到多张票，同一项实现仅由其主责票提供。

| 原题 | 设计依据 | 承接票 |
| --- | --- | --- |
| Q1 | [产品定位与首版范围 · #149](https://github.com/plake113/vnpy-web/issues/149) | [WEB01](#web01)、[WEB63](#web63)、[WEB79](#web79) |
| Q2 | [产品定位与首版范围 · #149](https://github.com/plake113/vnpy-web/issues/149) | [WEB79](#web79) |
| Q3 | [产品定位与首版范围 · #149](https://github.com/plake113/vnpy-web/issues/149) | [WEB06](#web06)、[WEB70](#web70)、[WEB79](#web79) |
| Q4 | [产品定位与首版范围 · #149](https://github.com/plake113/vnpy-web/issues/149) | [WEB20](#web20)、[WEB79](#web79) |
| Q5 | [产品定位与首版范围 · #149](https://github.com/plake113/vnpy-web/issues/149) | [WEB74](#web74)、[WEB79](#web79) |
| Q6 | [信息架构与研究对象 · #150](https://github.com/plake113/vnpy-web/issues/150) | [WEB01](#web01) |
| Q7 | [信息架构与研究对象 · #150](https://github.com/plake113/vnpy-web/issues/150) | [WEB01](#web01)、[WEB63](#web63)、[WEB75](#web75) |
| Q8 | [信息架构与研究对象 · #150](https://github.com/plake113/vnpy-web/issues/150) | [WEB01](#web01)、[WEB09](#web09)、[WEB10](#web10) |
| Q9 | [信息架构与研究对象 · #150](https://github.com/plake113/vnpy-web/issues/150) | [WEB01](#web01)、[WEB13](#web13) |
| Q10 | [信息架构与研究对象 · #150](https://github.com/plake113/vnpy-web/issues/150) | [WEB01](#web01)、[WEB14](#web14) |
| Q11 | [信息架构与研究对象 · #150](https://github.com/plake113/vnpy-web/issues/150) | [WEB14](#web14)、[WEB15](#web15)、[WEB18](#web18) |
| Q12 | [信息架构与研究对象 · #150](https://github.com/plake113/vnpy-web/issues/150) | [WEB01](#web01) |
| Q13 | [从配置到复盘的研究流程 · #151](https://github.com/plake113/vnpy-web/issues/151) | [WEB48](#web48)、[WEB53](#web53)、[WEB64](#web64) |
| Q14 | [从配置到复盘的研究流程 · #151](https://github.com/plake113/vnpy-web/issues/151) | [WEB48](#web48)、[WEB53](#web53) |
| Q15 | [从配置到复盘的研究流程 · #151](https://github.com/plake113/vnpy-web/issues/151) | [WEB54](#web54)、[WEB62](#web62)、[WEB72](#web72) |
| Q16 | [从配置到复盘的研究流程 · #151](https://github.com/plake113/vnpy-web/issues/151) | [WEB57](#web57)、[WEB62](#web62)、[WEB66](#web66) |
| Q17 | [从配置到复盘的研究流程 · #151](https://github.com/plake113/vnpy-web/issues/151) | [WEB31](#web31)、[WEB66](#web66)、[WEB71](#web71)、[WEB74](#web74) |
| Q18 | [从配置到复盘的研究流程 · #151](https://github.com/plake113/vnpy-web/issues/151) | [WEB16](#web16)、[WEB18](#web18)、[WEB34](#web34)、[WEB74](#web74) |
| Q19 | [从配置到复盘的研究流程 · #151](https://github.com/plake113/vnpy-web/issues/151) | [WEB34](#web34)、[WEB52](#web52)、[WEB60](#web60)、[WEB71](#web71)、[WEB73](#web73)、[WEB74](#web74) |
| Q20 | [从配置到复盘的研究流程 · #151](https://github.com/plake113/vnpy-web/issues/151) | [WEB33](#web33)、[WEB35](#web35)、[WEB51](#web51)、[WEB58](#web58)、[WEB59](#web59)、[WEB60](#web60)、[WEB74](#web74) |
| Q21 | [页面布局与交互层级 · #152](https://github.com/plake113/vnpy-web/issues/152) | [WEB06](#web06) |
| Q22 | [页面布局与交互层级 · #152](https://github.com/plake113/vnpy-web/issues/152) | [WEB08](#web08)、[WEB31](#web31)、[WEB78](#web78) |
| Q23 | [页面布局与交互层级 · #152](https://github.com/plake113/vnpy-web/issues/152) | [WEB55](#web55) |
| Q24 | [页面布局与交互层级 · #152](https://github.com/plake113/vnpy-web/issues/152) | [WEB19](#web19)、[WEB70](#web70) |
| Q25 | [页面布局与交互层级 · #152](https://github.com/plake113/vnpy-web/issues/152) | [WEB19](#web19) |
| Q26 | [页面布局与交互层级 · #152](https://github.com/plake113/vnpy-web/issues/152) | [WEB16](#web16)、[WEB55](#web55) |
| Q27 | [页面布局与交互层级 · #152](https://github.com/plake113/vnpy-web/issues/152) | [WEB17](#web17)、[WEB36](#web36)、[WEB70](#web70) |
| Q28 | [页面布局与交互层级 · #152](https://github.com/plake113/vnpy-web/issues/152) | [WEB06](#web06)、[WEB70](#web70) |
| Q29 | [靛蓝工作台与视觉规范 · #153](https://github.com/plake113/vnpy-web/issues/153) | [WEB07](#web07) |
| Q30 | [靛蓝工作台与视觉规范 · #153](https://github.com/plake113/vnpy-web/issues/153) | [WEB07](#web07)、[WEB37](#web37) |
| Q31 | [靛蓝工作台与视觉规范 · #153](https://github.com/plake113/vnpy-web/issues/153) | [WEB20](#web20) |
| Q32 | [靛蓝工作台与视觉规范 · #153](https://github.com/plake113/vnpy-web/issues/153) | [WEB20](#web20)、[WEB32](#web32) |
| Q33 | [靛蓝工作台与视觉规范 · #153](https://github.com/plake113/vnpy-web/issues/153) | [WEB37](#web37) |
| Q34 | [靛蓝工作台与视觉规范 · #153](https://github.com/plake113/vnpy-web/issues/153) | [WEB07](#web07) |
| Q35 | [靛蓝工作台与视觉规范 · #153](https://github.com/plake113/vnpy-web/issues/153) | [WEB24](#web24)、[WEB38](#web38) |
| Q36 | [靛蓝工作台与视觉规范 · #153](https://github.com/plake113/vnpy-web/issues/153) | [WEB07](#web07)、[WEB38](#web38) |
| Q37 | [全局应用外壳与工作台 · #154](https://github.com/plake113/vnpy-web/issues/154) | [WEB08](#web08) |
| Q38 | [全局应用外壳与工作台 · #154](https://github.com/plake113/vnpy-web/issues/154) | [WEB06](#web06)、[WEB08](#web08) |
| Q39 | [全局应用外壳与工作台 · #154](https://github.com/plake113/vnpy-web/issues/154) | [WEB08](#web08)、[WEB21](#web21) |
| Q40 | [全局应用外壳与工作台 · #154](https://github.com/plake113/vnpy-web/issues/154) | [WEB31](#web31)、[WEB78](#web78) |
| Q41 | [全局应用外壳与工作台 · #154](https://github.com/plake113/vnpy-web/issues/154) | [WEB80](#web80) |
| Q42 | [全局应用外壳与工作台 · #154](https://github.com/plake113/vnpy-web/issues/154) | [WEB21](#web21) |
| Q43 | [全局应用外壳与工作台 · #154](https://github.com/plake113/vnpy-web/issues/154) | [WEB73](#web73)、[WEB75](#web75) |
| Q44 | [全局应用外壳与工作台 · #154](https://github.com/plake113/vnpy-web/issues/154) | [WEB40](#web40) |
| Q45 | [全局应用外壳与工作台 · #154](https://github.com/plake113/vnpy-web/issues/154) | [WEB39](#web39) |
| Q46 | [全局应用外壳与工作台 · #154](https://github.com/plake113/vnpy-web/issues/154) | [WEB39](#web39)、[WEB63](#web63) |
| Q47 | [全局应用外壳与工作台 · #154](https://github.com/plake113/vnpy-web/issues/154) | [WEB22](#web22)、[WEB54](#web54)、[WEB75](#web75) |
| Q48 | [全局应用外壳与工作台 · #154](https://github.com/plake113/vnpy-web/issues/154) | [WEB63](#web63) |
| Q49 | [行情与图表研究 · #155](https://github.com/plake113/vnpy-web/issues/155) | [WEB09](#web09)、[WEB23](#web23) |
| Q50 | [行情与图表研究 · #155](https://github.com/plake113/vnpy-web/issues/155) | [WEB02](#web02)、[WEB23](#web23)、[WEB41](#web41) |
| Q51 | [行情与图表研究 · #155](https://github.com/plake113/vnpy-web/issues/155) | [WEB09](#web09) |
| Q52 | [行情与图表研究 · #155](https://github.com/plake113/vnpy-web/issues/155) | [WEB24](#web24)、[WEB42](#web42) |
| Q53 | [行情与图表研究 · #155](https://github.com/plake113/vnpy-web/issues/155) | [WEB19](#web19)、[WEB43](#web43) |
| Q54 | [行情与图表研究 · #155](https://github.com/plake113/vnpy-web/issues/155) | [WEB25](#web25)、[WEB44](#web44) |
| Q55 | [行情与图表研究 · #155](https://github.com/plake113/vnpy-web/issues/155) | [WEB09](#web09)、[WEB45](#web45) |
| Q56 | [行情与图表研究 · #155](https://github.com/plake113/vnpy-web/issues/155) | [WEB44](#web44)、[WEB64](#web64) |
| Q57 | [数据覆盖与质量检查 · #156](https://github.com/plake113/vnpy-web/issues/156) | [WEB10](#web10) |
| Q58 | [数据覆盖与质量检查 · #156](https://github.com/plake113/vnpy-web/issues/156) | [WEB02](#web02)、[WEB04](#web04)、[WEB10](#web10)、[WEB28](#web28) |
| Q59 | [数据覆盖与质量检查 · #156](https://github.com/plake113/vnpy-web/issues/156) | [WEB02](#web02)、[WEB11](#web11)、[WEB46](#web46) |
| Q60 | [数据覆盖与质量检查 · #156](https://github.com/plake113/vnpy-web/issues/156) | [WEB03](#web03)、[WEB04](#web04)、[WEB11](#web11)、[WEB26](#web26)、[WEB27](#web27) |
| Q61 | [数据覆盖与质量检查 · #156](https://github.com/plake113/vnpy-web/issues/156) | [WEB03](#web03)、[WEB26](#web26)、[WEB46](#web46) |
| Q62 | [数据覆盖与质量检查 · #156](https://github.com/plake113/vnpy-web/issues/156) | [WEB03](#web03)、[WEB12](#web12)、[WEB46](#web46) |
| Q63 | [数据覆盖与质量检查 · #156](https://github.com/plake113/vnpy-web/issues/156) | [WEB04](#web04)、[WEB27](#web27)、[WEB28](#web28) |
| Q64 | [数据覆盖与质量检查 · #156](https://github.com/plake113/vnpy-web/issues/156) | [WEB26](#web26)、[WEB28](#web28)、[WEB45](#web45)、[WEB46](#web46)、[WEB64](#web64)、[WEB67](#web67) |
| Q65 | [策略版本与参数方案 · #157](https://github.com/plake113/vnpy-web/issues/157) | [WEB13](#web13) |
| Q66 | [策略版本与参数方案 · #157](https://github.com/plake113/vnpy-web/issues/157) | [WEB13](#web13) |
| Q67 | [策略版本与参数方案 · #157](https://github.com/plake113/vnpy-web/issues/157) | [WEB29](#web29) |
| Q68 | [策略版本与参数方案 · #157](https://github.com/plake113/vnpy-web/issues/157) | [WEB30](#web30)、[WEB76](#web76) |
| Q69 | [策略版本与参数方案 · #157](https://github.com/plake113/vnpy-web/issues/157) | [WEB30](#web30)、[WEB65](#web65) |
| Q70 | [策略版本与参数方案 · #157](https://github.com/plake113/vnpy-web/issues/157) | [WEB47](#web47)、[WEB76](#web76) |
| Q71 | [策略版本与参数方案 · #157](https://github.com/plake113/vnpy-web/issues/157) | [WEB56](#web56) |
| Q72 | [策略版本与参数方案 · #157](https://github.com/plake113/vnpy-web/issues/157) | [WEB53](#web53)、[WEB65](#web65)、[WEB76](#web76) |
| Q73 | [回测中心与任务生命周期 · #158](https://github.com/plake113/vnpy-web/issues/158) | [WEB14](#web14)、[WEB15](#web15)、[WEB18](#web18)、[WEB40](#web40)、[WEB54](#web54) |
| Q74 | [回测中心与任务生命周期 · #158](https://github.com/plake113/vnpy-web/issues/158) | [WEB48](#web48) |
| Q75 | [回测中心与任务生命周期 · #158](https://github.com/plake113/vnpy-web/issues/158) | [WEB57](#web57)、[WEB66](#web66) |
| Q76 | [回测中心与任务生命周期 · #158](https://github.com/plake113/vnpy-web/issues/158) | [WEB73](#web73)、[WEB77](#web77) |
| Q77 | [回测中心与任务生命周期 · #158](https://github.com/plake113/vnpy-web/issues/158) | [WEB66](#web66)、[WEB67](#web67)、[WEB71](#web71)、[WEB72](#web72) |
| Q78 | [回测中心与任务生命周期 · #158](https://github.com/plake113/vnpy-web/issues/158) | [WEB31](#web31) |
| Q79 | [回测中心与任务生命周期 · #158](https://github.com/plake113/vnpy-web/issues/158) | [WEB15](#web15)、[WEB49](#web49)、[WEB67](#web67)、[WEB73](#web73) |
| Q80 | [回测中心与任务生命周期 · #158](https://github.com/plake113/vnpy-web/issues/158) | [WEB52](#web52)、[WEB55](#web55)、[WEB56](#web56)、[WEB73](#web73) |
| Q81 | [回测报告、交易复盘与对比 · #159](https://github.com/plake113/vnpy-web/issues/159) | [WEB16](#web16)、[WEB22](#web22)、[WEB34](#web34) |
| Q82 | [回测报告、交易复盘与对比 · #159](https://github.com/plake113/vnpy-web/issues/159) | [WEB32](#web32) |
| Q83 | [回测报告、交易复盘与对比 · #159](https://github.com/plake113/vnpy-web/issues/159) | [WEB33](#web33) |
| Q84 | [回测报告、交易复盘与对比 · #159](https://github.com/plake113/vnpy-web/issues/159) | [WEB50](#web50) |
| Q85 | [回测报告、交易复盘与对比 · #159](https://github.com/plake113/vnpy-web/issues/159) | [WEB58](#web58) |
| Q86 | [回测报告、交易复盘与对比 · #159](https://github.com/plake113/vnpy-web/issues/159) | [WEB35](#web35)、[WEB51](#web51) |
| Q87 | [回测报告、交易复盘与对比 · #159](https://github.com/plake113/vnpy-web/issues/159) | [WEB05](#web05)、[WEB59](#web59)、[WEB68](#web68) |
| Q88 | [回测报告、交易复盘与对比 · #159](https://github.com/plake113/vnpy-web/issues/159) | [WEB52](#web52)、[WEB60](#web60) |
| Q89 | [设置、反馈与异常恢复 · #160](https://github.com/plake113/vnpy-web/issues/160) | [WEB61](#web61) |
| Q90 | [设置、反馈与异常恢复 · #160](https://github.com/plake113/vnpy-web/issues/160) | [WEB61](#web61)、[WEB69](#web69) |
| Q91 | [设置、反馈与异常恢复 · #160](https://github.com/plake113/vnpy-web/issues/160) | [WEB21](#web21)、[WEB43](#web43)、[WEB61](#web61) |
| Q92 | [设置、反馈与异常恢复 · #160](https://github.com/plake113/vnpy-web/issues/160) | [WEB80](#web80) |
| Q93 | [设置、反馈与异常恢复 · #160](https://github.com/plake113/vnpy-web/issues/160) | [WEB17](#web17)、[WEB49](#web49)、[WEB62](#web62) |
| Q94 | [设置、反馈与异常恢复 · #160](https://github.com/plake113/vnpy-web/issues/160) | [WEB72](#web72)、[WEB78](#web78) |
| Q95 | [设置、反馈与异常恢复 · #160](https://github.com/plake113/vnpy-web/issues/160) | [WEB17](#web17)、[WEB36](#web36) |
| Q96 | [设置、反馈与异常恢复 · #160](https://github.com/plake113/vnpy-web/issues/160) | [WEB74](#web74)、[WEB79](#web79) |
