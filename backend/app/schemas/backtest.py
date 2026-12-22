"""回测结果只读查询 API 的响应契约（issue #82 / #83）。

响应只包含结果包已记录的运行身份、策略与参数、输入区间、交易规格及来源、假设、
数据快照、归属摘要、指标值与单位、无定义原因和短样本标记，不返回逐日 / 持仓 /
执行 / 交易明细，也不返回本机路径。旧 v1 / v2 结果包未记录的字段保持 ``null``，
并在 ``unrecorded_fields`` 或对应原因字段中说明，不推断、不回填默认值。列表项
只返回运行身份、策略标识与版本、区间与取自落盘记录的结果摘要。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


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


class BacktestMetricsRead(BaseModel):
    """指标值、单位、无定义原因、不适用项与短样本标记。"""

    formula_version: str
    values: dict[str, Any] = Field(description="指标原值；无定义值为 null")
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
