"""P0 回测工作流 API 契约（issue #116、#117、#120、#139，BT03、BT04、BT07、BT26）。

包含离线策略目录的只读响应模型，以及配置预检、任务受理、任务列表与任务详情的
请求 / 响应模型：

- 策略目录只暴露离线声明，不包含策略实例工厂、校验回调、窗口计算回调或本机路径；
- 配置预检请求体与规范化请求均显式列出策略、参数、标的、日期、资金、窗口与交易
  条件字段；无参数策略必须显式传空对象，``price_tick`` 省略时在规范化请求中保持
  ``null`` 以区别于显式值，可选复跑来源字段仅在提供时输出；
- 预检响应除规范化请求与实际最小滚动观察窗口外，明确列出仍需在运行时核对的
  数据项与提示，避免调用方误以为元数据、交易日历、行情与批次归属已经通过验证；
- 任务列表支持按状态、策略标识与标的复合键组合筛选（取交集），摘要只包含身份、
  标的、策略版本、状态、阶段、进度、时间与成功运行标识，不返回配置与诊断细节；
- 任务详情响应返回任务标识、初次提交请求标识、状态、阶段、规范化请求、进度、
  取消与恢复标记、运行标识、错误与各时间戳（UTC）；未开始 / 未结束的时间字段
  保持 ``null``；提交时省略 ``price_tick`` 的任务详情请求也省略该字段，使复制出的
  配置可直接以新键和 ``source_task_id`` 再次提交，而预检规范化请求仍显式给出
  ``null`` 以区分显式值。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

TaskStatusValue = Literal[
    "accepted",
    "running",
    "cancel_requested",
    "publishing",
    "succeeded",
    "failed",
    "cancelled",
    "interrupted",
]


class BacktestStrategyParameterRead(BaseModel):
    """一个策略专属参数的离线声明。"""

    name: str = Field(description="参数名（snake_case）")
    value_type: str = Field(description="取值类型（integer / decimal）")
    required: bool = Field(description="是否必填")
    description: str = Field(description="参数用途与含义说明")
    minimum: int | str | None = Field(
        default=None,
        description=(
            "闭区间下限；整数参数为整数，十进制参数为规范十进制字符串，"
            "未限定为 null"
        ),
    )
    maximum: int | str | None = Field(
        default=None,
        description=(
            "闭区间上限；整数参数为整数，十进制参数为规范十进制字符串，"
            "未限定为 null"
        ),
    )


class BacktestStrategyConstraintRead(BaseModel):
    """策略参数之间的一个跨字段关联约束声明。"""

    code: str = Field(description="稳定约束代码（snake_case）")
    parameters: list[str] = Field(description="约束涉及的全部参数名")
    description: str = Field(description="约束内容说明")


class BacktestStrategyCatalogItemRead(BaseModel):
    """离线策略目录中的一条已登记日线策略版本。"""

    strategy_id: str = Field(description="策略标识")
    strategy_version: str = Field(description="策略版本")
    purpose: str = Field(description="策略用途说明")
    interval: str = Field(description="适用 K 线周期（日线为 d）")
    minimum_lookback_bars: int = Field(
        description=(
            "静态最小滚动观察窗口下限（正整数）；依赖参数的实际窗口由配置预检计算"
        )
    )
    parameters: list[BacktestStrategyParameterRead] = Field(
        description="专属参数声明；无专属参数时为空列表"
    )
    constraints: list[BacktestStrategyConstraintRead] = Field(
        description="跨参数关联约束声明；无约束时为空列表"
    )


class BacktestTaskValidateRequest(BaseModel):
    """``POST /backtest-tasks/validate`` 的 JSON 请求体文档模型。

    仅用于 OpenAPI 契约说明；实际字段校验由服务层保留重复键、布尔冒充整数等
    原始 JSON 语义后统一执行。
    """

    model_config = ConfigDict(extra="forbid")

    strategy_id: str = Field(min_length=1, description="已登记策略标识（必须显式指定）")
    strategy_version: str = Field(
        min_length=1, description="已登记策略版本（必须显式指定，不回退其他版本）"
    )
    strategy_parameters: dict[str, int | str] = Field(
        description=(
            "策略专属参数对象，必填；无参数策略显式传空对象。整数用 JSON 整数，"
            "十进制参数用十进制字符串"
        )
    )
    instrument_key: str = Field(
        description="跨交易所合约键（symbol.MIC，MIC 为 ISO 10383 交易所代码）"
    )
    start_date: str = Field(
        pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$",
        description="起始交易日（Asia/Shanghai 本地日期，含端点，YYYY-MM-DD）",
    )
    end_date: str = Field(
        pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$",
        description="结束交易日（Asia/Shanghai 本地日期，含端点，YYYY-MM-DD）",
    )
    initial_capital: str = Field(description="正的有限十进制字符串（初始资金）")
    lookback_bars: int = Field(
        ge=1, description="正整数回看窗口；须不小于策略按当前参数要求的最小观察窗口"
    )
    risk_free_rate_annual: str = Field(
        description="非负有限十进制字符串（年化无风险利率，小数形式，0 显式传入）"
    )
    min_trade_unit: int = Field(ge=1, description="正整数最小交易单位")
    price_tick: str | None = Field(
        default=None,
        description="可选正十进制字符串；省略时须在运行时从合约元数据取得",
    )
    slippage: str = Field(description="非负有限十进制字符串（每单位滑点，0 显式传入）")
    fee_per_unit: str = Field(
        description="非负有限十进制字符串（每单位费用，0 显式传入）"
    )
    source_task_id: str | None = Field(
        default=None,
        description="可选复跑来源任务标识；与 source_run_id 至多提供一个",
    )
    source_run_id: str | None = Field(
        default=None,
        description="可选复跑来源运行标识；与 source_task_id 至多提供一个",
    )


class BacktestTaskRequestRead(BaseModel):
    """标准化后的提交配置（十进制规范字符串、参数名排序、ISO 日期）。"""

    strategy_id: str = Field(description="策略标识")
    strategy_version: str = Field(description="策略版本")
    strategy_parameters: dict[str, int | str] = Field(
        description="规范化策略参数；整数保持整数，十进制输出规范字符串"
    )
    instrument_key: str = Field(description="跨交易所合约键（symbol.MIC）")
    start_date: str = Field(description="起始交易日（YYYY-MM-DD，含端点）")
    end_date: str = Field(description="结束交易日（YYYY-MM-DD，含端点）")
    initial_capital: str = Field(description="规范十进制字符串初始资金")
    lookback_bars: int = Field(description="回看窗口")
    risk_free_rate_annual: str = Field(description="规范十进制字符串年化无风险利率")
    min_trade_unit: int = Field(description="最小交易单位")
    price_tick: str | None = Field(
        default=None,
        description=(
            "显式时为正十进制规范字符串；预检规范化请求在省略时为 null，"
            "任务详情请求在省略时省略该字段以便直接复制复用（仍待元数据补齐）"
        ),
    )
    slippage: str = Field(description="规范十进制字符串每单位滑点")
    fee_per_unit: str = Field(description="规范十进制字符串每单位费用")
    source_task_id: str | None = Field(
        default=None, description="仅在请求显式提供时输出"
    )
    source_run_id: str | None = Field(
        default=None, description="仅在请求显式提供时输出"
    )


class BacktestTaskProgressRead(BaseModel):
    """按已完成交易会话计的任务进度。"""

    completed_sessions: int = Field(
        ge=0, description="已完成的交易会话数（单调增加）"
    )
    total_sessions: int | None = Field(
        default=None,
        description="参考交易日历确定的会话总数；日历校验前为 null",
    )


class BacktestTaskErrorRead(BaseModel):
    """失败或中断任务的可读错误信息（脱敏，不含本机路径）。"""

    code: str = Field(description="稳定错误码")
    message: str = Field(description="脱敏后的可读错误说明")
    details: dict[str, Any] | None = Field(
        default=None,
        description="可选的脱敏结构化细节",
    )


class BacktestTaskListFilters(BaseModel):
    """历史任务列表的可选筛选条件（单独或组合指定，组合取交集）。"""

    status: TaskStatusValue | None = Field(
        default=None,
        description=(
            "按任务状态精确筛选：accepted / running / cancel_requested / "
            "publishing / succeeded / failed / cancelled / interrupted"
        ),
    )
    strategy_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=128,
        description="按策略标识精确筛选",
    )
    instrument_key: str | None = Field(
        default=None,
        min_length=1,
        max_length=128,
        description="按标的复合键精确筛选",
    )


class BacktestTaskSummaryRead(BaseModel):
    """任务列表中的一条任务摘要（配置与诊断细节见任务详情）。"""

    task_id: str = Field(description="服务端生成的任务标识，可用于查询任务详情")
    request_id: str = Field(description="初次提交该任务时的请求标识")
    strategy_id: str = Field(description="提交配置中的策略标识")
    strategy_version: str = Field(description="提交配置中的策略版本")
    instrument_key: str = Field(description="提交配置中的标的复合键")
    status: str = Field(
        description=(
            "任务状态：accepted / running / cancel_requested / publishing / "
            "succeeded / failed / cancelled / interrupted"
        )
    )
    stage: str | None = Field(
        description=(
            "当前执行阶段：preparing / loading / simulating / packaging / "
            "publishing；未开始或未记录时为 null"
        )
    )
    progress: BacktestTaskProgressRead = Field(
        description="按已完成交易会话计的进度"
    )
    run_id: str | None = Field(
        description="成功任务对应的已发布运行标识；其他状态为 null"
    )
    created_at: datetime = Field(description="任务记录创建时间（UTC）")
    started_at: datetime | None = Field(
        description="执行器开始时间（UTC）；未开始为 null"
    )
    updated_at: datetime = Field(description="最近更新时间（UTC）")
    finished_at: datetime | None = Field(
        description="终态结束时间（UTC）；未结束为 null"
    )


class BacktestTaskRead(BaseModel):
    """回测任务受理 / 查询响应。"""

    task_id: str = Field(description="服务端生成的任务标识")
    request_id: str = Field(
        description="初次提交该任务时的请求标识；后续轮询或重放不会覆盖"
    )
    status: str = Field(
        description=(
            "任务状态：accepted / running / cancel_requested / publishing / "
            "succeeded / failed / cancelled / interrupted"
        )
    )
    stage: str | None = Field(
        description=(
            "当前执行阶段：preparing / loading / simulating / packaging / "
            "publishing；未开始或未记录时为 null"
        )
    )
    request: BacktestTaskRequestRead = Field(description="不可变的规范化提交配置")
    progress: BacktestTaskProgressRead = Field(
        description="按已完成交易会话计的进度"
    )
    can_cancel: bool = Field(description="查询当刻是否允许首次取消")
    recovery_required: bool = Field(description="发布结果是否需要恢复核对")
    run_id: str | None = Field(
        description="成功任务对应的已发布运行标识；其他状态为 null"
    )
    error: BacktestTaskErrorRead | None = Field(
        description="失败或中断时的错误；其余为 null"
    )
    created_at: datetime = Field(description="任务记录创建时间（UTC）")
    started_at: datetime | None = Field(
        description="执行器开始时间（UTC）；未开始为 null"
    )
    updated_at: datetime = Field(description="最近更新时间（UTC）")
    finished_at: datetime | None = Field(
        description="终态结束时间（UTC）；未结束为 null"
    )


class BacktestPreflightRead(BaseModel):
    """配置预检结果：规范化请求、实际最小窗口与仍需运行时核对的数据项。"""

    normalized_request: BacktestTaskRequestRead = Field(
        description="规范化后的完整提交配置"
    )
    required_lookback_bars: int = Field(
        ge=1, description="按当前策略与参数计算的最小滚动观察窗口（正整数）"
    )
    runtime_checks_required: list[str] = Field(
        description="预检未验证、必须在实际运行时核对的数据项标识"
    )
    notice: str = Field(
        description="说明预检边界：不承诺元数据、交易日历、行情与批次归属已通过"
    )
