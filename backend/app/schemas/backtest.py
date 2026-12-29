"""回测结果只读查询 API 的请求 / 响应契约（issue #82–#89）。

响应只包含结果包已记录的运行身份、策略与参数、输入区间、交易规格及来源、假设、
数据快照、归属摘要、指标值与单位、无定义原因和短样本标记，以及逐日 / 持仓 / 执行
事件 / 平仓交易明细，也不返回本机路径。旧 v1 / v2 结果包未记录的字段
保持 ``null``，并在 ``unrecorded_fields`` 或对应原因字段中说明，不推断、不回填默认值。
列表项只返回运行身份、策略标识与版本、区间与取自落盘记录的结果摘要。列表筛选
条件（#84）单独建模为查询参数契约，时间必须带时区并统一按 UTC 时刻比较。逐日
净值与双曲线回撤明细（#85）按行保留原包字段与两条曲线各自的峰值 / 回撤，不重算；
逐日持仓明细（#86）按会话与原始批次顺序保留 ``positions.jsonl`` 原记录字段；
执行事件账本明细（#87）按 ``seq`` 升序保留 ``executions.jsonl`` 原记录字段，非成交
事件缺失的成交字段保持 ``null``；平仓交易明细（#88）按原始平仓顺序保留
``trades.jsonl`` 原记录字段，同一批次多次部分平仓逐笔返回、不合并。离线对比
（#89）复用 CLI ``compare`` 的校验与计算，返回两侧身份、输入条件差异、策略变化、
可比性及逐项原因、六项指标原值 / 差值与单位、短样本标记与首次执行差异，
不返回本机结果目录。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal, Self

from pydantic import (
    AwareDatetime,
    BaseModel,
    Field,
    field_validator,
    model_validator,
)

from app.domain.enums import Direction


class BacktestEngineRead(BaseModel):
    """结果包记录的引擎标识与版本。"""

    id: str
    version: str


class BacktestStrategyIdentityRead(BaseModel):
    """结果列表项中的策略标识与版本（生效参数见单次详情）。"""

    id: str
    version: str


class BacktestResultSummaryRead(BaseModel):
    """列表项的结果摘要（与 CLI run / show 摘要同源，不做重算）。

    初始资金取自 manifest，期末净值取自已校验的最后一根逐日记录，
    平仓交易数取 trades.jsonl 行数，成交笔数取执行账本中 open / close /
    stop_loss 事件数。
    """

    initial_capital: str = Field(description="初始资金（规范十进制字符串）")
    final_nav: str = Field(description="期末盯市净值（规范十进制字符串）")
    closed_trade_count: int = Field(description="平仓交易笔数")
    fill_count: int = Field(description="成交笔数（开仓 / 平仓 / 保护性止损）")


class BacktestStrategyRead(BaseModel):
    """结果包记录的策略身份与实际生效参数。"""

    id: str
    version: str
    parameters: dict[str, int | str] | None = Field(
        default=None,
        description=(
            "本次运行实际生效的策略专属参数；旧 v1 / v2 结果包当时未记录，"
            "保持 null"
        ),
    )
    parameters_unavailable_reason: str | None = Field(
        default=None,
        description="策略参数未记录时的原因；已记录时为 null",
    )


class BacktestRequestedDateRangeRead(BaseModel):
    """请求的回测本地日期区间。"""

    start_date: str = Field(description="请求起始日期（YYYY-MM-DD）")
    end_date: str = Field(description="请求结束日期（YYYY-MM-DD）")
    timezone: str | None = Field(
        default=None,
        description="请求区间解释所用时区；旧包未记录时为 null",
    )


class BacktestActualSessionsRead(BaseModel):
    """实际使用的交易日历会话范围（UTC 收盘时刻）。"""

    first_session: datetime
    last_session: datetime
    session_count: int


class BacktestResultListItemRead(BaseModel):
    """历史回测列表中的一条已发布运行摘要。"""

    run_id: str
    created_at: datetime = Field(description="结果包创建时间（UTC）")
    schema_version: int
    formula_version: str
    strategy: BacktestStrategyIdentityRead
    instrument_key: str
    requested_date_range: BacktestRequestedDateRangeRead
    actual_sessions: BacktestActualSessionsRead
    summary: BacktestResultSummaryRead


class BacktestResultListFilters(BaseModel):
    """历史回测列表的可选筛选条件（单独或组合指定，组合取交集）。

    创建时间筛选按运行创建时间（UTC 时刻）比较，区间为左闭右开
    ``[created_from, created_to)``；输入必须带时区，等价时区按同一时刻比较。
    """

    strategy_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=128,
        description="按策略标识精确筛选",
    )
    strategy_version: str | None = Field(
        default=None,
        min_length=1,
        max_length=128,
        description="按策略版本精确筛选",
    )
    instrument_key: str | None = Field(
        default=None,
        min_length=1,
        max_length=128,
        description="按标的复合键精确筛选",
    )
    created_from: AwareDatetime | None = Field(
        default=None,
        description="运行创建时间下界（带时区 ISO 8601，含）",
    )
    created_to: AwareDatetime | None = Field(
        default=None,
        description="运行创建时间上界（带时区 ISO 8601，不含）",
    )

    @field_validator("created_from", "created_to", mode="after")
    @classmethod
    def _normalize_utc(
        cls, value: AwareDatetime | None
    ) -> datetime | None:
        if value is None:
            return None
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def _validate_created_range(self) -> Self:
        if (
            self.created_from is not None
            and self.created_to is not None
            and self.created_from > self.created_to
        ):
            raise ValueError("created_from 不能晚于 created_to")
        return self


class BacktestDailyRecordRead(BaseModel):
    """逐日账户表现与双曲线回撤的一行已发布记录（#85）。

    字段与 ``daily.jsonl`` 原记录一一对应（不含每条记录的 schema 标记），
    十进制保持规范十进制字符串原样，不重新计算收益或调整精度。``nav_*`` 与
    ``realized_equity_*`` 是两条独立曲线的峰值 / 回撤字段，互不混用；无定义
    数值保持 ``null``，对应 ``*_unavailable_reason`` 保留原包原因，真实零值
    （含零回撤）正常显示。
    """

    as_of: datetime = Field(description="交易日收盘时刻（带时区 UTC）")
    initial_capital: str = Field(description="初始资金（规范十进制字符串）")
    realized_equity: str = Field(description="已实现权益（规范十进制字符串）")
    available_funds: str = Field(description="可用资金（规范十进制字符串）")
    month_start_equity: str = Field(description="月初权益（规范十进制字符串）")
    monthly_limit: str = Field(description="月度风险额度（规范十进制字符串）")
    month_realized_loss: str = Field(
        description="本月已实现亏损（规范十进制字符串）"
    )
    month_reserved_risk: str = Field(
        description="本月已预留风险（规范十进制字符串）"
    )
    unrealized_pnl: str = Field(
        description="未实现盈亏合计（规范十进制字符串）"
    )
    unamortized_open_fee: str = Field(
        description="未摊销开仓费合计（规范十进制字符串）"
    )
    nav: str = Field(description="盯市净值（规范十进制字符串）")
    daily_pnl: str = Field(description="当日盯市盈亏（规范十进制字符串）")
    daily_return: str | None = Field(
        description="当日收益率（小数形式）；无定义时为 null"
    )
    daily_return_unavailable_reason: str | None = Field(
        description="当日收益率无定义原因；有定义时为 null"
    )
    position_qty: int = Field(description="收盘持仓数量绝对值合计")
    market_value: str = Field(description="收盘持仓市值（规范十进制字符串）")
    gross_exposure: str = Field(description="总敞口（规范十进制字符串）")
    net_exposure: str = Field(description="净敞口（规范十进制字符串）")
    nav_peak: str = Field(
        description="盯市净值历史峰值（规范十进制字符串）"
    )
    nav_drawdown_amount: str = Field(
        description="盯市净值回撤金额（规范十进制字符串）"
    )
    nav_drawdown_pct: str | None = Field(
        description="盯市净值回撤幅度（小数形式）；无定义时为 null"
    )
    nav_drawdown_pct_unavailable_reason: str | None = Field(
        description="盯市净值回撤幅度无定义原因；有定义时为 null"
    )
    realized_equity_peak: str = Field(
        description="已实现权益历史峰值（规范十进制字符串）"
    )
    realized_equity_drawdown_amount: str = Field(
        description="已实现权益回撤金额（规范十进制字符串）"
    )
    realized_equity_drawdown_pct: str | None = Field(
        description="已实现权益回撤幅度（小数形式）；无定义时为 null"
    )
    realized_equity_drawdown_pct_unavailable_reason: str | None = Field(
        description="已实现权益回撤幅度无定义原因；有定义时为 null"
    )


class BacktestPositionRecordRead(BaseModel):
    """逐日持仓明细的一行已发布记录（#86）。

    字段与 ``positions.jsonl`` 原记录一一对应（不含每条记录的 schema 标记），
    十进制保持规范十进制字符串原样，不重新计算盈亏或调整精度。方向使用稳定
    机器码 ``LONG`` / ``SHORT``；``remaining_qty`` 为正整数，空仓日不生成记录，
    同一会话内多个在场批次逐批保留、不合并。
    """

    as_of: datetime = Field(description="交易日收盘时刻（带时区 UTC）")
    lot_id: int = Field(description="仓位批次标识")
    instrument_key: str = Field(description="标的复合键")
    direction: Direction = Field(description="批次方向（LONG / SHORT）")
    entry_time: datetime = Field(description="入场时刻（带时区 UTC）")
    entry_price: str = Field(description="入场价格（规范十进制字符串）")
    remaining_qty: int = Field(description="剩余数量（正整数）")
    initial_stop: str = Field(description="初始止损（规范十进制字符串）")
    current_stop: str = Field(description="当前止损（规范十进制字符串）")
    favorable_extreme: str = Field(description="有利极值（规范十进制字符串）")
    mark_price: str = Field(description="收盘标记价（规范十进制字符串）")
    unrealized_pnl: str = Field(description="未实现盈亏（规范十进制字符串）")
    unamortized_open_fee: str = Field(
        description="未摊销开仓费（规范十进制字符串）"
    )


class BacktestExecutionRecordRead(BaseModel):
    """执行事件账本的一条已发布记录（#87）。

    字段与 ``executions.jsonl`` 原记录一一对应（不含每条记录的 ``schema`` /
    ``schema_version`` 标记），十进制保持规范十进制字符串原样，不重新计算费用或
    盈亏。``kind`` 为稳定事件类型码（``open`` / ``close`` / ``stop_loss`` /
    ``stop_update`` / ``skipped`` / ``expired`` / ``ended`` / ``rejected``）；
    非成交事件不适用的价格、数量、费用与已实现盈亏保持 ``null``，不补为零。
    """

    seq: int = Field(description="运行内执行账本序号（从 1 严格递增）")
    session_ts: datetime = Field(description="事件所属交易日收盘时刻（带时区 UTC）")
    kind: str = Field(
        description="执行事件类型（开仓 / 平仓 / 止损 / 调止损 / 跳过 / 过期 / 结束 / 拒绝）"
    )
    reason: str | None = Field(
        description="事件业务原因；成交事件可为 null"
    )
    instrument_key: str | None = Field(
        description="标的复合键；事件不涉及标的时为 null"
    )
    lot_id: int | None = Field(
        description="仓位批次标识；事件不涉及批次时为 null"
    )
    price: str | None = Field(
        description="适用时的成交 / 止损价格（规范十进制字符串）；否则为 null"
    )
    qty: int | None = Field(
        description="适用时的成交数量（正整数）；非成交事件为 null"
    )
    fee: str | None = Field(
        description="适用时的费用（规范十进制字符串）；非成交事件为 null"
    )
    realized_pnl: str | None = Field(
        description="适用时的已实现盈亏（规范十进制字符串）；非成交事件为 null"
    )


class BacktestTradeRecordRead(BaseModel):
    """平仓交易明细的一条已发布记录（#88）。

    字段与 ``trades.jsonl`` 原记录一一对应（不含每条记录的 ``schema`` /
    ``schema_version`` 标记），十进制保持规范十进制字符串原样，不重新计算费用、
    盈亏或分摊。每次策略平仓或保护性止损成交各占一行，同一批次多次部分平仓共享
    ``lot_id`` 并逐笔返回、不按批次合并；仅开仓未平仓不产生记录。``outcome`` 为
    稳定分类码（``WIN`` / ``LOSS`` / ``BREAKEVEN``），保本是真实结果而非缺失。
    """

    lot_id: int = Field(description="仓位批次标识")
    instrument_key: str = Field(description="标的复合键")
    direction: Direction = Field(description="批次方向（LONG / SHORT）")
    entry_time: datetime = Field(description="入场时刻（带时区 UTC）")
    entry_price: str = Field(description="入场价格（规范十进制字符串）")
    exit_time: datetime = Field(description="出场时刻（带时区 UTC）")
    exit_price: str = Field(description="出场价格（规范十进制字符串）")
    qty: int = Field(description="本次平仓数量（正整数）")
    allocated_open_fee: str = Field(
        description="本次平仓分摊的原批次开仓费用（规范十进制字符串）"
    )
    close_fee: str = Field(description="本次平仓费用（规范十进制字符串）")
    realized_pnl: str = Field(description="已实现净盈亏（规范十进制字符串）")
    outcome: str = Field(
        description="净盈亏分类（WIN / LOSS / BREAKEVEN）"
    )
    holding_sessions: int = Field(
        description="持仓交易会话数（出场会话序号减入场会话序号，非负整数）"
    )
    holding_calendar_days: int = Field(
        description="持仓自然日数（出场与入场时刻间隔整自然日，非负整数）"
    )


class BacktestInstrumentSpecSourcesRead(BaseModel):
    """交易规格各项字段的来源。"""

    price_tick: str | None = None
    min_trade_unit: str | None = None
    slippage: str | None = None
    fee_per_unit: str | None = None


class BacktestInstrumentSpecRead(BaseModel):
    """结果包记录的单标的合约交易规格及来源（十进制保持字符串）。"""

    instrument_key: str | None = None
    price_tick: str | None = None
    min_trade_unit: int | None = None
    slippage: str | None = None
    fee_per_unit: str | None = None
    sources: BacktestInstrumentSpecSourcesRead | None = None


class BacktestTradabilityRead(BaseModel):
    """可交易性假设（首版为 AlwaysTradable overlay）。"""

    name: str | None = None
    version: str | None = None
    note: str | None = None


class BacktestPriceAdjustmentRead(BaseModel):
    """价格复权假设。"""

    mode: str | None = None
    description: str | None = None


class BacktestAssumptionsRead(BaseModel):
    """运行假设与尚未执行的验证阶段。"""

    tradability: BacktestTradabilityRead | None = None
    price_adjustment: BacktestPriceAdjustmentRead | None = None
    unexecuted_validations: dict[str, Any] | None = Field(
        default=None,
        description="尚未执行的验证阶段及说明；旧包未记录时为 null",
    )


class BacktestRiskConstantsRead(BaseModel):
    """固定的风险额度常量（十进制保持字符串）。"""

    per_trade_risk_ratio: str | None = None
    monthly_risk_limit_ratio: str | None = None


class BacktestMarketDataRead(BaseModel):
    """实际消费行情数据的 schema 版本与快照标识。"""

    schema_version: int | None = None
    snapshot_id: str | None = None
    snapshot_id_algorithm: str | None = None
    snapshot_id_basis: str | None = None


class ReplayBarRead(BaseModel):
    """本次核验实际采用的日线。"""

    ts: datetime
    open: str
    high: str
    low: str
    close: str
    volume: str
    amount: str


class BacktestReplayRead(BaseModel):
    """单次核验与对应的整段日线不可分开缓存或跨请求拼接。"""

    run_id: str
    instrument_key: str
    recorded_snapshot_id: str | None
    snapshot_id: str | None
    status: Literal["matched", "different", "unverified", "unavailable"]
    reason: str
    bars: list[ReplayBarRead]


class BacktestAttributionRead(BaseModel):
    """可用的行情批次归属校验摘要。"""

    recorded: bool = Field(description="结果包是否记录了归属校验摘要")
    rule_version: str | None = None
    checked_rows: int | None = None
    sources: list[str] | None = None
    evidence_types: list[str] | None = None
    batch_count: int | None = None
    batches: list[dict[str, Any]] | None = None
    unavailable_reason: str | None = Field(
        default=None,
        description="归属校验摘要未记录时的原因；已记录时为 null",
    )


class BacktestRoundingRead(BaseModel):
    """指标派生值的取整约定。"""

    mode: str
    decimal_places: int
    note: str | None = None


class BacktestShortSampleRead(BaseModel):
    """短样本标记（首末快照 UTC 自然日间隔不足阈值）。"""

    is_short_sample: bool
    elapsed_days: str
    threshold_days: int
    reason: str


class BacktestMonthRead(BaseModel):
    """月度条目只透传结果包已记录的数值与原因。"""

    month: str
    month_start_nav: str | None
    month_end_nav: str | None
    previous_nav: str | None
    month_return: str | None
    trade_count: int | None = Field(strict=True)
    closed_net_pnl: str | None
    unavailable: dict[str, str]


class BacktestMetricsRead(BaseModel):
    """指标值、单位、无定义原因、不适用项与短样本标记。"""

    formula_version: str
    values: dict[str, Any] = Field(description="指标原值；无定义值为 null")
    drawdown_details: dict[str, Any] | None = Field(
        default=None, description="已发布的双曲线峰谷与恢复区间，旧包可能未记录"
    )
    monthly_returns: list[BacktestMonthRead] | None = Field(
        default=None, description="实际观测月序列，旧包未记录时为 null"
    )
    monthly_return_units: dict[str, str] | None = Field(
        default=None, description="逐月指标的原始单位类别"
    )
    unavailable: dict[str, str] = Field(
        description="无定义指标及其具体原因"
    )
    inapplicable: list[Any] = Field(description="当前方法下不适用的项目")
    units: dict[str, str] | None = Field(
        default=None,
        description="指标单位类别说明（如 return / ratio / amount）",
    )
    metric_units: dict[str, str] | None = Field(
        default=None,
        description="每个指标对应的单位类别",
    )
    notes: dict[str, str] | None = Field(
        default=None,
        description="指标口径提醒",
    )
    rounding: BacktestRoundingRead | None = None
    short_sample: BacktestShortSampleRead | None = Field(
        default=None,
        description="短样本标记；旧包未记录时为 null",
    )
    note: str | None = None


class BacktestResultDetailRead(BaseModel):
    """按运行标识查询到的单次已发布回测详情。"""

    run_id: str
    created_at: datetime = Field(description="结果包创建时间（UTC）")
    schema_version: int
    formula_version: str
    engine: BacktestEngineRead
    strategy: BacktestStrategyRead
    instrument_key: str
    requested_date_range: BacktestRequestedDateRangeRead
    actual_sessions: BacktestActualSessionsRead
    initial_capital: str = Field(description="初始资金（规范十进制字符串）")
    lookback_bars: int | None = Field(
        default=None,
        description="策略滚动观察窗口；旧包未记录时为 null",
    )
    risk_free_rate_annual: str | None = Field(
        default=None,
        description="年化无风险利率（规范十进制字符串）",
    )
    currency: str | None = None
    currency_unavailable_reason: str | None = None
    instrument_spec: BacktestInstrumentSpecRead | None = None
    assumptions: BacktestAssumptionsRead
    risk_constants: BacktestRiskConstantsRead | None = None
    market_data: BacktestMarketDataRead | None = None
    attribution: BacktestAttributionRead
    unrecorded_fields: list[str] = Field(
        default_factory=list,
        description="旧结果包当时未记录的 manifest / metrics 字段路径",
    )
    metrics: BacktestMetricsRead


class BacktestComparisonIdentityRead(BaseModel):
    """离线对比中一侧结果包的运行身份摘要（不包含本机结果目录）。"""

    side: str = Field(description="对比侧标识（A 为基准，B 为候选）")
    run_id: str
    created_at: datetime = Field(description="结果包创建时间（UTC）")
    schema_version: int
    formula_version: str
    strategy_id: str
    strategy_version: str
    strategy_parameters: dict[str, int | str] | None = Field(
        default=None,
        description=(
            "本次运行实际生效的策略参数；旧 v1 / v2 结果包当时未记录，"
            "保持 null"
        ),
    )


class BacktestComparisonFieldRead(BaseModel):
    """单个输入条件或策略字段的两侧原值、缺失标记与比较结论。"""

    field: str
    label: str
    a_value: Any
    b_value: Any
    a_missing: bool
    b_missing: bool
    status: str = Field(description="比较结论（same / different / missing）")
    reason: str | None = None


class BacktestComparisonParameterChangeRead(BaseModel):
    """策略专属参数在两份结果包之间的单项变化。"""

    name: str
    a_value: Any
    b_value: Any
    a_present: bool
    b_present: bool
    status: str = Field(description="参数变化类型（added / removed / changed）")


class BacktestComparisonStrategyRead(BaseModel):
    """策略标识、版本与生效参数的单列对比结果。"""

    strategy_id: BacktestComparisonFieldRead
    strategy_version: BacktestComparisonFieldRead
    parameters: BacktestComparisonFieldRead
    parameter_changes: list[BacktestComparisonParameterChangeRead]
    single_parameter_control: bool = Field(
        description="是否仅在相同输入条件与策略身份下恰好一项既有参数变化"
    )


class BacktestComparisonMetricSideRead(BaseModel):
    """单侧结果包中某项核心指标的原值状态与原因。"""

    side: str = Field(description="对比侧标识（A 基准 / B 候选）")
    status: str = Field(description="指标状态（defined / undefined / missing）")
    value: str | int | None = Field(
        description="原值（计数为整数，其余为规范十进制字符串）；无定义或未记录为 null"
    )
    reason: str | None = Field(
        default=None,
        description="无定义或未记录时的具体原因；有定义时为 null",
    )


class BacktestComparisonMetricRead(BaseModel):
    """一项核心指标在 A、B 两侧的原值、差值与单位。"""

    metric: str
    label: str
    value_unit: str
    difference_unit: str
    a: BacktestComparisonMetricSideRead
    b: BacktestComparisonMetricSideRead
    difference: str | int | None = Field(
        description="B 减 A 差值；不可比较或任一侧无定义 / 未记录时为 null"
    )
    difference_status: str = Field(
        description="差值状态（computed / not_comparable / unavailable）"
    )
    difference_reason: str | None = None


class BacktestComparisonShortSampleRead(BaseModel):
    """单侧结果包的短样本标记（旧包未记录时保持 null 与 recorded=false）。"""

    side: str = Field(description="对比侧标识（A 基准 / B 候选）")
    recorded: bool
    is_short_sample: bool | None = None
    elapsed_days: str | None = None
    threshold_days: int | None = None
    reason: str | None = None


class BacktestComparisonMetricsRead(BaseModel):
    """六项核心指标的并列对比结果与两侧短样本标记。"""

    items: list[BacktestComparisonMetricRead]
    base_short_sample: BacktestComparisonShortSampleRead
    candidate_short_sample: BacktestComparisonShortSampleRead


class BacktestComparisonExecutionEventRead(BacktestExecutionRecordRead):
    """首次执行差异中一侧的原始执行事件记录。"""

    side: str = Field(description="对比侧标识（A 基准 / B 候选）")


class BacktestComparisonExecutionFieldDifferenceRead(BaseModel):
    """首次差异事件中一个被核对字段的两侧原值。"""

    field: str
    label: str
    a_value: Any
    b_value: Any


class BacktestComparisonFirstExecutionDifferenceRead(BaseModel):
    """两次运行最早不同的执行事件：会话、差异类型与两侧记录。"""

    session_ts: datetime = Field(description="首次差异所属交易日收盘时刻（UTC）")
    difference_kind: str = Field(
        description="差异类型（field_change / a_missing / b_missing）"
    )
    a_event: BacktestComparisonExecutionEventRead | None = None
    b_event: BacktestComparisonExecutionEventRead | None = None
    field_differences: list[BacktestComparisonExecutionFieldDifferenceRead]


class BacktestComparisonExecutionsRead(BaseModel):
    """两侧执行事件账本的只读对比结论。"""

    status: str = Field(description="执行序列结论（identical / different）")
    first_difference: BacktestComparisonFirstExecutionDifferenceRead | None = None
    base_event_count: int
    candidate_event_count: int


class BacktestComparisonRead(BaseModel):
    """两份已发布结果包的离线对比结果（基准 A，候选 B）。

    复用 CLI ``compare`` 的只读校验与计算：保留两侧身份、输入条件与策略变化、
    可比性及逐项原因、六项核心指标原值与 B 减 A 差值、无定义原因与短样本标记，
    以及首次执行差异；不重算指标、不由成交时刻推断信号、不返回本机路径。
    """

    base: BacktestComparisonIdentityRead
    candidate: BacktestComparisonIdentityRead
    conditions: list[BacktestComparisonFieldRead]
    strategy: BacktestComparisonStrategyRead
    status: str = Field(
        description="总体可比性（comparable / conditions_differ / insufficient_information）"
    )
    reasons: list[str]
    metrics: BacktestComparisonMetricsRead
    executions: BacktestComparisonExecutionsRead
