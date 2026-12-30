"""指标结果包的字段名、单位、口径说明与不适用项。"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

#: 非整除派生值与比率的统一小数位与取整方式。
METRIC_DECIMAL_PLACES = 10
METRIC_ROUNDING_MODE = "ROUND_HALF_UP"


#: ``avg_trade_pnl`` 必须随附的口径说明（#35）。
AVG_TRADE_PNL_NOTE = (
    "仓位随风险预算与权益变化时不等同固定手数，仅作描述统计"
)

#: 去离群固定标准差倍数（#35、#54）。
OUTLIER_SIGMA = 3

OUTLIER_NOTE = (
    "去离群为辅助指标：盈利组按净盈亏、亏损组按净盈亏绝对值，各自对严格大于"
    "组均值 + 3×样本标准差（ddof=1）的交易剔除；原始总盈利、总亏损与盈利因子"
    "保留为主，不被辅助值替代"
)

SEASONAL_CALENDAR_MONTH_BUCKETS_KEY = "seasonal_calendar_month_buckets"
SEASONAL_CALENDAR_MONTH_BUCKET_UNITS_KEY = (
    "seasonal_calendar_month_bucket_units"
)
SEASONAL_CALENDAR_MONTH_BUCKETS_NOTE = (
    "按每笔平仓成交出场会话所在交易所本地日历月（1–12 月）跨年聚合，"
    "与实际逐月收益序列分开命名，不代表总交易月数"
)

#: 账户盯市口径与已平仓交易口径的区分说明（#55）。
NAV_TOTAL_PNL_NOTE = (
    "nav_total_pnl 为账户盯市净值口径（最后一日 nav − initial_capital），"
    "与已平仓交易口径 closed_net_pnl 分开命名，不得互相替代"
)

#: 复利年化口径说明（#55）。
CAGR_NOTE = (
    "cagr = (nav_last / nav_first) ^ (365 / elapsed_days) − 1，"
    "elapsed_days 为首末快照 UTC 时刻差 ÷ 86400；"
    "间隔 ≤ 0 或首末快照净值非正时无定义并给原因；"
    "不足 365 天标记为短样本但仍输出已定义数值"
)

MONTHLY_RETURNS_KEY = "monthly_returns"
MONTHLY_RETURN_UNITS_KEY = "monthly_return_units"
MONTHLY_RETURNS_NOTE = (
    "实际逐月收益按快照所属交易所本地日历月分组，取每月最后一个快照 nav；"
    "首月前值为 initial_capital，之后为上月月末 nav；"
    "monthly_geometric_return 为各月收益因子的几何平均，不是年化 ÷ 12；"
    "monthly_return_std 用 ddof=1 且至少两个月；"
    "与月历季节桶 seasonal_calendar_month_buckets 分开命名"
)

SHORT_SAMPLE_KEY = "short_sample"
SHORT_SAMPLE_THRESHOLD_DAYS = 365

#: 双曲线回撤明细与补偿比率说明（#56）。
DRAWDOWN_DETAILS_KEY = "drawdown_details"
DRAWDOWN_DETAIL_UNITS_KEY = "drawdown_detail_units"
DRAWDOWN_DETAILS_NOTE = (
    "两条曲线各自以 initial_capital 为起点与初始历史峰值独立计算："
    "资产回撤用逐日盯市 nav，已实现回撤用逐日 realized_equity；"
    "最大回撤金额 = max(peak_t − value_t)，最大回撤幅度 = max(1 − value_t / peak_t)"
    "（仅 peak_t > 0），二者独立取最大值，并列时取最早会话；"
    "峰值会话取谷底之前最后一次达到该峰值的会话，若峰值来自 initial_capital 且"
    "此前没有任何会话达到该峰值则为 null；"
    "recovered_at 为谷底后首个 value >= 该峰值的会话，截至最后会话未恢复则为 null"
    "（recovered=false）；"
    "最长回撤持续期为连续 value_t < 当时历史峰值 的最长交易日段（并列取最早），"
    "无回撤为 0 个交易日且无对应段，未修复段截至最后会话"
)

DRAWDOWN_RATIOS_NOTE = (
    "recovery_factor = nav_total_pnl / max_asset_drawdown_amount；"
    "nav_pnl_to_max_realized_drawdown = nav_total_pnl / "
    "max_realized_drawdown_amount；"
    "cagr_to_max_asset_drawdown = cagr / max_asset_drawdown_pct；"
    "分母为 0 或任一分量无定义时为 null 并给原因"
)

#: D 组日频风险调整指标说明（#57）。
SHARPE_NOTE = (
    "日频风险调整指标统一使用逐日盯市 nav 口径：首日日收益前值取 "
    "initial_capital，r_t = nav_t / 前值 − 1，前值非正的交易日收益无定义且"
    "不计入有效样本；rf_daily = risk_free_rate_annual / 252；"
    "sharpe = mean(r_t − rf_daily) × 252 ÷ (sample_std(r_t − rf_daily) × √252)，"
    "sample_std 用 ddof=1；有效样本不足 2 个或分母为 0 时为 null 并给原因"
)

SORTINO_NOTE = (
    "sortino = mean(r_t − rf_daily) × 252 ÷ (downside_deviation × √252)，"
    "downside_deviation = √(mean(min(r_t − rf_daily, 0)^2))，"
    "均值覆盖全部 N 个有效日收益（不是只取负收益日样本）；"
    "有效样本不足 2 个或下行偏差为 0 时为 null 并给原因"
)

ULCER_NOTE = (
    "ulcer_index = √(mean(dd_pct_t^2))，dd_pct_t 为每日盯市 nav 相对当时"
    "历史峰值（含 initial_capital）的百分比回撤；ulcer_performance_index = "
    "(cagr − risk_free_rate_annual) ÷ ulcer_index，复用复利年化；"
    "任一分量无定义或 ULCER 指数为 0 时为 null 并给原因；"
    "不输出源材料未定义公式的 ULCER 比率"
)

#: 日度分布口径说明（#58）。
DAILY_DISTRIBUTION_NOTE = (
    "日度分布按日终盯市 nav 变化 nav_t − 前值（首日前值取 initial_capital）"
    "分类：>0 为上涨日、<0 为下跌日、=0 为保白日；"
    "最大单日增值/最大单日减值取日终净值变化的最大正值/最负值（带符号），"
    "并列时取最早会话；日收益率 = 日终净值变化 ÷ 前值，前值非正时无定义；"
    "这里是日终净值口径，不是盘中最大浮盈，与最大回撤、交易盈亏分属不同口径"
)

#: E 组仓位、时间与占用统计说明（#59）。
POSITION_TIME_NOTE = (
    "仓位与时间按逐日落盘快照统计：total_sessions 为交易日数；"
    "held_sessions 为收盘 position_qty > 0 的持仓日；"
    "holding_time_ratio = held_sessions / total_sessions；"
    "max_flat_sessions 为全样本最长连续无持仓交易日段（包含首尾空仓段，"
    "并列取最早），起止会话与持续期见 position_time_details.max_flat_episode"
)

AVERAGE_EXPOSURE_NOTE = (
    "average_exposure_ratio = mean(gross_exposure_t / nav_t)，"
    "按收盘市值敞口而非建仓成本；当日 nav <= 0 时该日仓位比无定义并在 "
    "position_time_details.exposure_ratio_excluded_sessions 逐日记原因；"
    "全部交易日无定义时为 null 并给原因；平均仓位仅为逐日口径的平均，"
    "不得当作压力时点"
)

MAX_HOLDING_QUANTITY_NOTE = (
    "max_holding_quantity = max(Σ |remaining_qty|)，首版单标的合计口径；"
    "max_gross_exposure_amount = max(gross_exposure_t) 作为最大占用资金；"
    "min_nav = min(nav_t)"
)

POSITION_TIME_DETAILS_KEY = "position_time_details"
POSITION_TIME_DETAIL_UNITS_KEY = "position_time_detail_units"
POSITION_TIME_DETAILS_NOTE = (
    "position_time_details.max_flat_episode 记录最长连续空仓段的起始/结束会话"
    "与持续交易日数（全程持仓时为 null 并在 unavailable 给原因）；"
    "exposure_ratio_excluded_sessions 按会话顺序记录 average_exposure_ratio "
    "计算中因当日 nav <= 0 被排除的会话、净值与原因"
)

#: 仓位与时间明细字段的单位键。
POSITION_TIME_DETAIL_UNITS: Mapping[str, str] = MappingProxyType(
    {
        "start_session": "session",
        "end_session": "session",
        "duration_sessions": "sessions_count",
    }
)

#: 回撤明细中会话时间、布尔与持续期字段的单位键。
DRAWDOWN_DETAIL_UNITS: Mapping[str, str] = MappingProxyType(
    {
        "peak_session": "session",
        "trough_session": "session",
        "recovered_at": "session",
        "recovered": "boolean",
        "duration_sessions": "sessions_count",
        "start_session": "session",
        "end_session": "session",
    }
)

#: 实际逐月收益条目的字段单位键。
MONTHLY_RETURN_UNITS: Mapping[str, str] = MappingProxyType(
    {
        "month_start_nav": "amount",
        "month_end_nav": "amount",
        "previous_nav": "amount",
        "month_return": "return",
        "trade_count": "count",
        "closed_net_pnl": "amount",
    }
)

#: 文件顶部的单位约定（类型 -> 含义）。
METRIC_UNIT_CONVENTIONS: Mapping[str, str] = MappingProxyType(
    {
        "amount": "金额：规范十进制字符串；币种见 manifest.json 的 currency",
        "count": "计数：JSON 整数",
        "price": "价格：规范十进制字符串",
        "quantity": "数量：规范十进制字符串",
        "ratio": "比率：规范十进制字符串的小数形式（0.05 表示 5%）",
        "return": "收益率：规范十进制字符串的小数形式（0.05 表示 5%）",
        "sessions": "交易日数：规范十进制字符串（均值可为小数）",
        "sessions_count": "交易日计数（如回撤持续期）：JSON 整数",
        "calendar_days": "自然日数：规范十进制字符串（均值可为小数）",
        "sigma": "标准差倍数：JSON 整数",
        "session": "会话时刻：带时区偏移的 UTC ISO 8601 字符串",
        "boolean": "布尔值：JSON true / false",
    }
)

#: 每个指标对应的单位键（与 ``metrics`` 的键一一对应）。
METRIC_UNITS: Mapping[str, str] = MappingProxyType(
    {
        "trade_count": "count",
        "win_count": "count",
        "loss_count": "count",
        "breakeven_count": "count",
        "win_rate": "ratio",
        "closed_net_pnl": "amount",
        "gross_profit": "amount",
        "gross_loss": "amount",
        "profit_factor": "ratio",
        "avg_trade_pnl": "amount",
        "avg_win": "amount",
        "avg_loss": "amount",
        "payoff_ratio": "ratio",
        "max_single_win": "amount",
        "max_single_loss": "amount",
        "max_single_win_to_gross_profit": "ratio",
        "max_single_loss_to_gross_loss": "ratio",
        "closed_net_pnl_to_max_single_loss": "ratio",
        "max_consecutive_wins": "count",
        "max_consecutive_losses": "count",
        "avg_holding_sessions": "sessions",
        "avg_win_holding_sessions": "sessions",
        "avg_loss_holding_sessions": "sessions",
        "avg_holding_calendar_days": "calendar_days",
        "avg_win_holding_calendar_days": "calendar_days",
        "avg_loss_holding_calendar_days": "calendar_days",
        "outlier_sigma": "sigma",
        "win_outliers_excluded": "count",
        "loss_outliers_excluded": "count",
        "gross_profit_ex_outliers": "amount",
        "gross_loss_ex_outliers": "amount",
        "profit_factor_ex_outliers": "ratio",
        "nav_total_pnl": "amount",
        "nav_total_return": "return",
        "elapsed_days": "calendar_days",
        "cagr": "return",
        "monthly_geometric_return": "return",
        "monthly_return_std": "ratio",
        "monthly_return_to_std": "ratio",
        "max_asset_drawdown_amount": "amount",
        "max_asset_drawdown_pct": "ratio",
        "max_asset_drawdown_duration_sessions": "sessions_count",
        "max_realized_drawdown_amount": "amount",
        "max_realized_drawdown_pct": "ratio",
        "max_realized_drawdown_duration_sessions": "sessions_count",
        "recovery_factor": "ratio",
        "nav_pnl_to_max_realized_drawdown": "ratio",
        "cagr_to_max_asset_drawdown": "ratio",
        "risk_free_rate_daily": "return",
        "daily_return_sample_count": "count",
        "sharpe": "ratio",
        "sortino": "ratio",
        "ulcer_index": "ratio",
        "ulcer_performance_index": "ratio",
        "total_sessions": "count",
        "up_days": "count",
        "down_days": "count",
        "flat_days": "count",
        "up_day_ratio": "ratio",
        "max_single_day_gain": "amount",
        "max_single_day_gain_return": "return",
        "max_single_day_gain_session": "session",
        "max_single_day_loss": "amount",
        "max_single_day_loss_return": "return",
        "max_single_day_loss_session": "session",
        "held_sessions": "count",
        "holding_time_ratio": "ratio",
        "max_flat_sessions": "sessions_count",
        "average_exposure_ratio": "ratio",
        "max_gross_exposure_amount": "amount",
        "max_holding_quantity": "count",
        "min_nav": "amount",
    }
)

#: 月历季节桶内每个指标的单位键。
SEASONAL_CALENDAR_MONTH_BUCKET_UNITS: Mapping[str, str] = MappingProxyType(
    {
        "trade_count": "count",
        "win_count": "count",
        "loss_count": "count",
        "breakeven_count": "count",
        "win_rate": "ratio",
        "gross_profit": "amount",
        "gross_loss": "amount",
        "profit_factor": "ratio",
        "closed_net_pnl": "amount",
    }
)

#: 指标随附说明（平均每笔盈亏、去离群、月历季节桶、账户口径与逐月序列）。
METRIC_NOTES: Mapping[str, str] = MappingProxyType(
    {
        "avg_trade_pnl": AVG_TRADE_PNL_NOTE,
        "outlier_sigma": OUTLIER_NOTE,
        SEASONAL_CALENDAR_MONTH_BUCKETS_KEY: SEASONAL_CALENDAR_MONTH_BUCKETS_NOTE,
        "nav_total_pnl": NAV_TOTAL_PNL_NOTE,
        "cagr": CAGR_NOTE,
        MONTHLY_RETURNS_KEY: MONTHLY_RETURNS_NOTE,
        DRAWDOWN_DETAILS_KEY: DRAWDOWN_DETAILS_NOTE,
        "recovery_factor": DRAWDOWN_RATIOS_NOTE,
        "sharpe": SHARPE_NOTE,
        "sortino": SORTINO_NOTE,
        "ulcer_index": ULCER_NOTE,
        "max_single_day_gain": DAILY_DISTRIBUTION_NOTE,
        "holding_time_ratio": POSITION_TIME_NOTE,
        "average_exposure_ratio": AVERAGE_EXPOSURE_NOTE,
        "max_holding_quantity": MAX_HOLDING_QUANTITY_NOTE,
        POSITION_TIME_DETAILS_KEY: POSITION_TIME_DETAILS_NOTE,
    }
)

#: 明确不适用项与未执行的验证阶段；不写成 0 或“通过”。
METRIC_INAPPLICABLE: tuple[Mapping[str, Any], ...] = (
    MappingProxyType(
        {
            "name": "effective_annualized_return_to_drawdown",
            "reason": "无杠杆账户不适用“有效年化/回撤”",
        }
    ),
    MappingProxyType(
        {
            "name": "intraday_drawdown",
            "reason": "日线数据不提供盘中回撤",
        }
    ),
    MappingProxyType(
        {
            "name": "intraday_max_favorable_excursion",
            "reason": "日线数据不提供盘中最大浮盈时刻",
        }
    ),
    MappingProxyType(
        {
            "name": "ulcer_ratio",
            "reason": "源材料未给出“ULCER 比率”公式，不输出该指标",
        }
    ),
    MappingProxyType(
        {
            "name": "annual_return_to_top_quartile_drawdown",
            "reason": "源材料未给出“年化÷前25%回撤均值”的公式，不输出该指标",
        }
    ),
    MappingProxyType(
        {
            "name": "monte_carlo",
            "status": "not_executed",
            "reason": "未执行蒙特卡洛验证",
        }
    ),
    MappingProxyType(
        {
            "name": "out_of_sample",
            "status": "not_executed",
            "reason": "未执行样本外验证",
        }
    ),
    MappingProxyType(
        {
            "name": "small_capital_live",
            "status": "not_executed",
            "reason": "未执行小仓实盘验证",
        }
    ),
    MappingProxyType(
        {
            "name": "capacity",
            "status": "not_executed",
            "reason": "未执行容量/冲击成本验证",
        }
    ),
    MappingProxyType(
        {
            "name": "always_tradable_real_rules",
            "status": "not_executed",
            "reason": "AlwaysTradable 下的停牌、涨跌停、T+1 等真实不可交易规则未验证",
        }
    ),
)
