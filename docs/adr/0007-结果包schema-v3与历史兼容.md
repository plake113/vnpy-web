# 结果包 schema v3：记录生效策略参数与历史只读兼容

回测 CLI 已能按标识、版本与显式参数解析并运行已登记策略（#72、#73），但结果包
schema v2 的 `manifest.json` 只记录 `strategy.id` 与 `strategy.version`，没有记录本次
实际生效的策略专属参数。同一策略版本在不同参数下会产生不同结果，缺少参数就无法从落盘
结果解释或复现一次运行。另一方面，已经发布的 v1 / v2 结果目录必须继续可读且不能被改写。
2026-12-22 的 #74 据此引入结果包 schema v3 并明确版本演进与兼容规则。

## 决定

- **schema v3 记录生效策略参数**：`manifest.json` 的 `strategy` 在原有 `id`、`version`
  之外新增必填 `parameters` 对象。参数名按字典序稳定排序；整数保持 JSON 整数（非布尔），
  十进制数以规范十进制字符串落盘（复用 `canonical_decimal`）；没有专属参数时显式写空对象
  `{}`，不得省略或写成 `null`。其余六个产物统一使用结果 schema 版本 `3`，`artifacts`
  引用与逐记录 `schema_version` 同步为 `3`。
- **参数必须进入运行上下文**：`RunInput` / `RunContext` 携带已校验的生效策略参数映射，
  CLI 把 `ResolvedStrategy.parameters` 原样传入。参数校验拒绝空名称、首尾空白、布尔值、
  非整数/非 `Decimal` 与 NaN/Infinity；不猜测缺省值，不回填策略声明中的默认值。
- **数据快照不包含策略参数**：`snapshot_id` 仍只描述实际消费的行情数据（日历、OHLCVA、
  行级归属与批次证据）。同一数据仅改变策略参数时快照标识不变，结果包差异只反映在 manifest
  的策略参数与由此产生的运行结果中。
- **旧包只读兼容、不改写不补猜**：`load_result_view` 支持 `(1, 2, 3)`：
  - v1 没有 `validation` 与 `strategy.parameters`；
  - v2 必须有 `validation`，但没有 `strategy.parameters`；
  - v3 必须同时具备 `validation` 与合法的 `strategy.parameters`（缺少该字段、非对象、
    非法键或非规范值均拒绝）。
  CLI `show` 对 v1 / v2 缺失的参数栏显示“当时未记录”，不做推断或回填；查看旧包不需要
  当前策略登记表或行情库可用。
- **严格拒绝不一致**：包内 manifest、产物引用、逐条记录与 `metrics.json` 的 schema 版本
  必须一致；混合版本、未知版本以及缺少 v3 必需参数信息的包一律拒绝，原文件保持不变。
- **版本演进规则**：schema 版本只增不减。新增结果包字段或语义变化必须提升
  `RESULT_SCHEMA_VERSION`、写入决策记录并同步设计文档、术语、README 与测试；已发布目录的
  字段含义不得静默改变。指标公式口径独立使用 `formula_version`，本次仍为 `"1"`，指标
  公式未变；行情库 schema 仍为 v3，本次不改动。
- **发布语义不变**：仍先写隐藏临时目录再以不覆盖语义原子改名，失败清理临时目录；每次重跑
  生成独立 `run_id` 与新结果目录，不覆盖旧结果。

## 影响与边界

- 结果包 schema 的版本演进记录：v1 为初始六文件契约；v2 增加 `manifest.validation` 归属
  校验块（#68）；v3 增加 `manifest.strategy.parameters` 生效策略参数（#74）。
- 详细字段与校验契约以
  [2026-12-21-回测V2设计与指标口径.md](../design/2026-12-21-回测V2设计与指标口径.md)
  为事实来源；术语见 [GLOSSARY.md](../../GLOSSARY.md)，使用说明见
  [README.md](../../README.md)。
- 本决定不新增结果 API、数据库表、前端页面或结果迁移工具；旧目录仍按原样只读查看，
  不提供自动升级或重写旧包的路径。
