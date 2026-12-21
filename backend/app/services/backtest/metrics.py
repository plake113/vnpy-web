"""指标容器、已平仓交易统计、账户收益与双曲线回撤指标（issue #52–#59）。

统一口径契约：``metrics.json`` 的指标内容只从结果包中已落盘的记录派生——
本模块接收与 ``trades.jsonl`` / ``daily.jsonl`` 文件行一致的 JSON 记录字典（十进制
字段为规范字符串），不访问行情库、数据库、引擎内存中的对象，也不修改原始账本。
每个指标要么给出值，要么保持 ``null`` 并在 ``unavailable`` 中记录原因；单位约定、
每指标单位、取整规则、说明与不适用/未执行项集中在同一文件顶层，供后续 A–E 组指标
按同一契约扩展。

编码与取整口径：

- 金额、价格、数量、收益率与比率用规范十进制字符串；
- 收益率与比率使用小数形式（``0.05`` 表示 5%）；
- 计数使用 JSON 整数；
- 非整除的派生值与比率统一以 ``ROUND_HALF_UP`` 保留 10 位小数；原始账本保持主体。

已交付口径（全部平仓交易，净盈亏已扣分摊开仓费与平仓费）：

- A 组与基础交易（#52）：
  ``trade_count`` / ``win_count`` / ``loss_count`` / ``breakeven_count``；
  ``win_rate = win_count / trade_count``（总分母为全部平仓交易）；
  ``closed_net_pnl``、``gross_profit``、``gross_loss``、``profit_factor``；
  ``avg_trade_pnl``、``avg_win``、``avg_loss``、``payoff_ratio``；
  ``max_single_win``、``max_single_loss``（后者按带符号净盈亏保存，最负的一笔）。
- C 组利润来源与持仓周期（#53）：
  ``max_single_win_to_gross_profit``、``max_single_loss_to_gross_loss``
  （最大单笔亏损取绝对值）、``closed_net_pnl_to_max_single_loss``；
  ``max_consecutive_wins`` / ``max_consecutive_losses``（按落盘平仓顺序统计，
  保本交易中断两种连续段）；
  全部/盈利/亏损交易的平均 ``holding_sessions`` 与 ``holding_calendar_days``
  （直接聚合落盘单笔跨度字段，不重新解析时间或访问行情）。
- C 组月历季节桶与去离群辅助（#54）：
  ``seasonal_calendar_month_buckets`` 按每笔平仓成交出场会话所在交易所本地日历月
  （1–12 月）跨年聚合，每月给出平仓交易数、盈利/亏损/保本笔数、胜率、总盈利、
  总亏损、盈利因子与已平仓净盈亏；它与后续实际逐月收益序列分开命名，不是总月数。
  去离群固定 ``outlier_sigma = 3``，对盈利交易净盈亏组与亏损交易净盈亏绝对值组
  各自计算样本均值与样本标准差（ddof=1），严格满足“值 > 均值 + 3×样本标准差”
  的交易剔除；组内不足 2 笔或标准差为 0 时不剔除。输出两组剔除笔数与剔除后的
  ``gross_profit_ex_outliers``、``gross_loss_ex_outliers``、
  ``profit_factor_ex_outliers``；原始总盈利/总亏损/盈利因子始终保留为主。
- B 组账户收益、复利年化与实际月度（#55）：
  ``nav_total_pnl = nav_last − initial_capital`` 与
  ``nav_total_return = nav_total_pnl / initial_capital``；
  ``cagr = (nav_last / nav_first) ^ (365 / elapsed_days) − 1``，其中
  ``elapsed_days`` 为首末快照 UTC 时刻差 ÷ 86400（同时输出为指标），间隔 ≤ 0
  或首末净值非正时 ``cagr`` 为 ``null`` 并给原因；首末间隔不足 365 天标记为
  短样本（``short_sample``），仍输出已定义数值。
  ``monthly_returns`` 按快照所属交易所本地日历月分组，逐月给出月份、月初/月末
  净值、前值（首月为 ``initial_capital``）、月收益与该月平仓交易数/已平仓净盈亏；
  ``monthly_geometric_return`` 是各月收益因子的几何平均，不是年化 ÷ 12；
  ``monthly_return_std`` 用 ddof=1 且至少两个月；``monthly_return_to_std`` 为
  几何月化 ÷ 月收益标准差，任一无定义或分母为 0 时为 ``null`` 并给原因。
- B 组双曲线回撤与补偿比率（#56）：
  资产回撤用逐日盯市 ``nav`` 曲线、已实现回撤用逐日 ``realized_equity`` 曲线，
  两条曲线各自以 ``initial_capital`` 为序列起点与初始历史峰值独立计算：
  ``max_asset_drawdown_amount`` / ``max_asset_drawdown_pct`` /
  ``max_realized_drawdown_amount`` / ``max_realized_drawdown_pct`` 分别为各自
  ``peak_t − value_t`` 与 ``1 − value_t / peak_t``（peak_t > 0）的独立最大值，
  并列时取最早会话；``max_asset_drawdown_duration_sessions`` /
  ``max_realized_drawdown_duration_sessions`` 为连续 ``value_t < 当时历史峰值``
  的最长交易日段（无回撤为 0，并列取最早，未修复截至最后会话）。
  ``drawdown_details`` 记录每个最大值对应的峰值会话、谷底会话、首个恢复到
  ≥ 该峰值的会话与未修复状态，以及最长水下段的起止、峰值日期与是否修复；
  ``peak_session`` 为 ``null`` 表示峰值来自 ``initial_capital`` 且此前没有任何
  会话达到该峰值，``recovered_at`` 为 ``null`` 表示截至最后会话未修复。
  补偿比率严格按 ``recovery_factor = nav_total_pnl /
  max_asset_drawdown_amount``、``nav_pnl_to_max_realized_drawdown =
  nav_total_pnl / max_realized_drawdown_amount``、
  ``cagr_to_max_asset_drawdown = cagr / max_asset_drawdown_pct`` 计算，分母为 0
  或任一分量无定义时为 ``null`` 并给原因；不输出无杠杆有效年化/回撤或
  “年化 ÷ 前 25% 回撤均值”。
- D 组日频风险调整指标（#57）：
  以逐日落盘 ``nav`` 序列计算日收益 ``r_t = nav_t / 前值 − 1``（首日前值取
  ``initial_capital``，前值非正的交易日收益无定义、不计入有效样本）；
  ``risk_free_rate_daily = risk_free_rate_annual / 252``（年化无风险利率必须由
  调用方显式传入），``daily_return_sample_count`` 报出有效日收益样本数；
  ``sharpe = mean(r_t − rf_daily) × 252 / (sample_std(r_t − rf_daily) × √252)``
  （``sample_std`` 用 ddof=1）；``sortino = mean(r_t − rf_daily) × 252 /
  (downside_deviation × √252)``，``downside_deviation =
  √(mean(min(r_t − rf_daily, 0)^2))`` 且均值覆盖全部 N 个有效日收益；
  ``ulcer_index = √(mean(dd_pct_t^2))``，``dd_pct_t`` 为每日盯市净值相对当时
  历史峰值（含 ``initial_capital``）的百分比回撤；``ulcer_performance_index =
  (cagr − risk_free_rate_annual) / ulcer_index`` 复用复利年化。有效样本不足、
  分母 ≤ 0 或任一分量无定义时为 ``null`` 并给原因；不输出未定义公式的
  “ULCER 比率”。
- D 组日度分布（#58）：
  逐日 ``nav_t − nav_{t−1}``（首日前值取 ``initial_capital``）>0 为上涨日、<0 为
  下跌日、=0 为保白日，输出 ``total_sessions``、``up_days`` / ``down_days`` /
  ``flat_days`` 与 ``up_day_ratio = up_days / total_sessions``；
  ``max_single_day_gain`` / ``max_single_day_loss`` 及其 ``_return`` / ``_session``
  分别记录日终净值变化的最大正值/最负值（带符号）、对应日收益率与前值计算口径下
  的会话时间，并列时取最早会话；无上涨日/下跌日或无有效前值时置 ``null`` 并给
  原因。这里的“最大单日”是日终净值变化，不是盘中最大浮盈，与最大回撤、交易盈亏
  分属不同口径。
- E 组仓位、时间与占用（#59）：
  基于逐日落盘快照统计 ``total_sessions``（交易日数）、``held_sessions``（收盘
  ``position_qty > 0`` 的持仓日）、``holding_time_ratio = held_sessions /
  total_sessions``；``max_flat_sessions`` 为全样本最长连续无持仓交易日段（包含首尾
  空仓段，并列取最早），起止会话与持续期记在 ``position_time_details`` 的
  ``max_flat_episode``（全程持仓时为 ``null`` 并在 ``unavailable`` 给原因）；
  ``average_exposure_ratio = mean(gross_exposure_t / nav_t)``，按收盘市值敞口而非
  建仓成本，当日 ``nav <= 0`` 时该日仓位比无定义并逐日记入
  ``position_time_details.exposure_ratio_excluded_sessions``，全部无定义时指标为
  ``null`` 并给原因；``max_gross_exposure_amount = max(gross_exposure_t)`` 作为最大
  占用资金，``max_holding_quantity = max(Σ |remaining_qty|)``（首版单标的合计口径），
  ``min_nav = min(nav_t)``；平均仓位仅作逐日口径的平均，不得当作压力时点。

盈亏分类严格按 ``realized_pnl`` 与 0 比较：>0 盈利、<0 亏损、=0 保本。
``closed_net_pnl`` 是已平仓交易口径，与账户口径的 ``nav_total_pnl`` 分开命名，
不得互相替代。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation, localcontext
from types import MappingProxyType
from typing import Any

from app.domain.backtest import exchange_local_month
from app.domain.enums import Exchange
from app.domain.symbols import parse_instrument_key
from app.services.backtest.encoding import canonical_decimal, format_utc_datetime

__all__ = [
    "AVG_TRADE_PNL_NOTE",
    "CAGR_NOTE",
    "DAILY_DISTRIBUTION_NOTE",
    "DRAWDOWN_DETAILS_KEY",
    "DRAWDOWN_DETAILS_NOTE",
    "DRAWDOWN_DETAIL_UNITS",
    "DRAWDOWN_DETAIL_UNITS_KEY",
    "DRAWDOWN_RATIOS_NOTE",
    "METRIC_DECIMAL_PLACES",
    "METRIC_INAPPLICABLE",
    "METRIC_NOTES",
    "METRIC_ROUNDING_MODE",
    "METRIC_UNITS",
    "METRIC_UNIT_CONVENTIONS",
    "MONTHLY_RETURNS_KEY",
    "MONTHLY_RETURNS_NOTE",
    "MONTHLY_RETURN_UNITS",
    "MONTHLY_RETURN_UNITS_KEY",
    "NAV_TOTAL_PNL_NOTE",
    "OUTLIER_NOTE",
    "OUTLIER_SIGMA",
    "POSITION_TIME_DETAILS_KEY",
    "POSITION_TIME_DETAILS_NOTE",
    "POSITION_TIME_DETAIL_UNITS",
    "POSITION_TIME_DETAIL_UNITS_KEY",
    "SEASONAL_CALENDAR_MONTH_BUCKETS_KEY",
    "SEASONAL_CALENDAR_MONTH_BUCKET_UNITS",
    "SEASONAL_CALENDAR_MONTH_BUCKET_UNITS_KEY",
    "SEASONAL_CALENDAR_MONTH_BUCKETS_NOTE",
    "SHARPE_NOTE",
    "SHORT_SAMPLE_KEY",
    "SHORT_SAMPLE_THRESHOLD_DAYS",
    "SORTINO_NOTE",
    "ULCER_NOTE",
    "build_metrics_content",
]

#: 非整除派生值与比率的统一小数位与取整方式。
METRIC_DECIMAL_PLACES = 10
METRIC_ROUNDING_MODE = "ROUND_HALF_UP"

_QUANTUM = Decimal(1).scaleb(-METRIC_DECIMAL_PLACES)
_ZERO = Decimal("0")
_HIGH_PRECISION = 50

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


def _read_realized_pnl(record: object, *, index: int) -> Decimal:
    if not isinstance(record, Mapping):
        raise ValueError(f"trades[{index}] 必须是对象：{record!r}")
    raw = record.get("realized_pnl")
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(
            f"trades[{index}].realized_pnl 必须是非空规范十进制字符串：{raw!r}"
        )
    try:
        value = Decimal(raw.strip())
    except InvalidOperation as exc:
        raise ValueError(
            f"trades[{index}].realized_pnl 不是合法十进制数：{raw!r}"
        ) from exc
    if not value.is_finite():
        raise ValueError(
            f"trades[{index}].realized_pnl 必须是有限数值：{raw!r}"
        )
    outcome = record.get("outcome")
    if outcome is not None:
        if value > 0:
            expected = "WIN"
        elif value < 0:
            expected = "LOSS"
        else:
            expected = "BREAKEVEN"
        if outcome != expected:
            raise ValueError(
                f"trades[{index}].outcome {outcome!r} 与 realized_pnl="
                f"{raw!r} 的符号不一致（应为 {expected!r}）"
            )
    return value


def _read_holding(record: object, *, index: int, key: str) -> int:
    if not isinstance(record, Mapping):
        raise ValueError(f"trades[{index}] 必须是对象：{record!r}")
    raw = record.get(key)
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        raise ValueError(
            f"trades[{index}].{key} 必须是非负整数：{raw!r}"
        )
    return raw


def _read_exit_month(record: object, *, index: int) -> tuple[int, int]:
    """读取并校验交易记录的出场会话所在交易所本地日历月 ``(year, month)``。

    ``exit_time`` 必须是带时区偏移的 ISO 8601 时间；``instrument_key`` 决定交易所
    时区，月界按交易所本地日历月而非 UTC 判断（#35、#54、#55）。
    """
    if not isinstance(record, Mapping):
        raise ValueError(f"trades[{index}] 必须是对象：{record!r}")
    instrument_key = record.get("instrument_key")
    if not isinstance(instrument_key, str) or not instrument_key.strip():
        raise ValueError(
            f"trades[{index}].instrument_key 必须是非空字符串：{instrument_key!r}"
        )
    try:
        _, exchange = parse_instrument_key(instrument_key.strip())
    except ValueError as exc:
        raise ValueError(
            f"trades[{index}].instrument_key 不合法：{instrument_key!r}"
        ) from exc
    raw = record.get("exit_time")
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(
            f"trades[{index}].exit_time 必须是非空 ISO 8601 时间字符串：{raw!r}"
        )
    try:
        exit_time = datetime.fromisoformat(raw.strip())
    except ValueError as exc:
        raise ValueError(
            f"trades[{index}].exit_time 不是合法 ISO 8601 时间：{raw!r}"
        ) from exc
    if exit_time.tzinfo is None or exit_time.utcoffset() is None:
        raise ValueError(
            f"trades[{index}].exit_time 必须带时区偏移：{raw!r}"
        )
    return exchange_local_month(exit_time, exchange)


@dataclass(frozen=True, slots=True)
class _DailyPoint:
    as_of: datetime
    nav: Decimal
    realized_equity: Decimal
    position_qty: int
    gross_exposure: Decimal


def _parse_exchange(instrument_key: object) -> Exchange:
    if not isinstance(instrument_key, str) or not instrument_key.strip():
        raise ValueError(
            f"instrument_key 必须是非空字符串：{instrument_key!r}"
        )
    try:
        _, exchange = parse_instrument_key(instrument_key.strip())
    except ValueError as exc:
        raise ValueError(
            f"instrument_key 不合法：{instrument_key!r}"
        ) from exc
    return exchange


def _read_daily_as_of(record: object, *, index: int) -> datetime:
    if not isinstance(record, Mapping):
        raise ValueError(f"daily[{index}] 必须是对象：{record!r}")
    raw = record.get("as_of")
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(
            f"daily[{index}].as_of 必须是非空 ISO 8601 时间字符串：{raw!r}"
        )
    try:
        moment = datetime.fromisoformat(raw.strip())
    except ValueError as exc:
        raise ValueError(
            f"daily[{index}].as_of 不是合法 ISO 8601 时间：{raw!r}"
        ) from exc
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError(
            f"daily[{index}].as_of 必须带时区偏移：{raw!r}"
        )
    return moment


def _read_daily_decimal(
    record: object,
    *,
    key: str,
    index: int,
    non_negative: bool = False,
) -> Decimal:
    if not isinstance(record, Mapping):
        raise ValueError(f"daily[{index}] 必须是对象：{record!r}")
    raw = record.get(key)
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(
            f"daily[{index}].{key} 必须是非空规范十进制字符串：{raw!r}"
        )
    try:
        value = Decimal(raw.strip())
    except InvalidOperation as exc:
        raise ValueError(
            f"daily[{index}].{key} 不是合法十进制数：{raw!r}"
        ) from exc
    if not value.is_finite():
        raise ValueError(
            f"daily[{index}].{key} 必须是有限数值：{raw!r}"
        )
    if non_negative and value < 0:
        raise ValueError(
            f"daily[{index}].{key} 不能为负数：{raw!r}"
        )
    return value


def _read_daily_position_qty(record: object, *, index: int) -> int:
    if not isinstance(record, Mapping):
        raise ValueError(f"daily[{index}] 必须是对象：{record!r}")
    raw = record.get("position_qty")
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        raise ValueError(
            f"daily[{index}].position_qty 必须是非负整数：{raw!r}"
        )
    return raw


def _read_daily_points(
    daily: Sequence[Mapping[str, Any]],
    *,
    instrument_key: str,
) -> tuple[Exchange, list[_DailyPoint], Decimal]:
    exchange = _parse_exchange(instrument_key)
    if len(daily) == 0:
        raise ValueError("daily 不能为空：至少需要一个交易日快照")
    points: list[_DailyPoint] = []
    initial_capital: Decimal | None = None
    for index, record in enumerate(daily, start=1):
        as_of = _read_daily_as_of(record, index=index)
        nav = _read_daily_decimal(record, key="nav", index=index)
        realized_equity = _read_daily_decimal(
            record, key="realized_equity", index=index
        )
        position_qty = _read_daily_position_qty(record, index=index)
        gross_exposure = _read_daily_decimal(
            record, key="gross_exposure", index=index, non_negative=True
        )
        row_initial = _read_daily_decimal(
            record, key="initial_capital", index=index
        )
        if initial_capital is None:
            initial_capital = row_initial
        elif row_initial != initial_capital:
            raise ValueError(
                f"daily[{index}].initial_capital 与首行不一致："
                f"{row_initial} != {initial_capital}"
            )
        points.append(
            _DailyPoint(
                as_of=as_of,
                nav=nav,
                realized_equity=realized_equity,
                position_qty=position_qty,
                gross_exposure=gross_exposure,
            )
        )
    assert initial_capital is not None
    return exchange, points, initial_capital


def _require_risk_free_rate(value: object) -> Decimal:
    if not isinstance(value, Decimal):
        raise ValueError(
            f"risk_free_rate_annual 必须是 Decimal：{value!r}"
        )
    if not value.is_finite():
        raise ValueError(
            f"risk_free_rate_annual 必须是有限数值：{value!r}"
        )
    if value < 0:
        raise ValueError(
            f"risk_free_rate_annual 不能为负数：{value!r}"
        )
    return value


def _valid_daily_returns(
    points: Sequence[_DailyPoint],
    initial_capital: Decimal,
) -> list[Decimal]:
    """按首日前值 ``initial_capital`` 计算日收益；前值非正的交易日不计入有效样本。"""
    returns: list[Decimal] = []
    previous = initial_capital
    for point in points:
        if previous > 0:
            with localcontext() as context:
                context.prec = _HIGH_PRECISION
                returns.append(point.nav / previous - Decimal(1))
        previous = point.nav
    return returns


@dataclass(frozen=True, slots=True)
class _DailyChange:
    session: str
    previous_nav: Decimal
    change: Decimal
    raw_return: Decimal | None


def _build_daily_distribution(
    points: Sequence[_DailyPoint],
    initial_capital: Decimal,
) -> tuple[dict[str, Any], dict[str, str]]:
    """按日终盯市净值变化统计涨跌保白日及最大单日增值/减值（#58）。"""
    changes: list[_DailyChange] = []
    previous = initial_capital
    for point in points:
        session = format_utc_datetime(point.as_of, name="daily.as_of")
        change = point.nav - previous
        raw_return: Decimal | None = None
        if previous > 0:
            with localcontext() as context:
                context.prec = _HIGH_PRECISION
                raw_return = point.nav / previous - Decimal(1)
        changes.append(
            _DailyChange(
                session=session,
                previous_nav=previous,
                change=change,
                raw_return=raw_return,
            )
        )
        previous = point.nav

    up_changes = [entry for entry in changes if entry.change > 0]
    down_changes = [entry for entry in changes if entry.change < 0]
    total_sessions = len(changes)
    values: dict[str, Any] = {
        "total_sessions": total_sessions,
        "up_days": len(up_changes),
        "down_days": len(down_changes),
        "flat_days": sum(1 for entry in changes if entry.change == 0),
        "up_day_ratio": _ratio_text(
            Decimal(len(up_changes)), Decimal(total_sessions)
        ),
    }
    unavailable: dict[str, str] = {}

    def _extreme_entry(
        candidates: Sequence[_DailyChange],
        *,
        largest: bool,
    ) -> _DailyChange:
        extreme = candidates[0]
        for candidate in candidates[1:]:
            if largest:
                if candidate.change > extreme.change:
                    extreme = candidate
            elif candidate.change < extreme.change:
                extreme = candidate
        return extreme

    for prefix, candidates, direction, largest, empty_reason in (
        (
            "max_single_day_gain",
            up_changes,
            "增值",
            True,
            "没有上涨日（日终净值变化 > 0）",
        ),
        (
            "max_single_day_loss",
            down_changes,
            "减值",
            False,
            "没有下跌日（日终净值变化 < 0）",
        ),
    ):
        if not candidates:
            values[prefix] = None
            unavailable[prefix] = f"{empty_reason}，最大单日{direction}金额无定义"
            values[f"{prefix}_return"] = None
            unavailable[f"{prefix}_return"] = (
                f"{empty_reason}，最大单日{direction}日收益率无定义"
            )
            values[f"{prefix}_session"] = None
            unavailable[f"{prefix}_session"] = (
                f"{empty_reason}，最大单日{direction}日期无定义"
            )
            continue
        extreme = _extreme_entry(candidates, largest=largest)
        values[prefix] = canonical_decimal(extreme.change, name="metric")
        values[f"{prefix}_session"] = extreme.session
        if extreme.raw_return is None:
            values[f"{prefix}_return"] = None
            unavailable[f"{prefix}_return"] = (
                f"最大单日{direction}交易日 {extreme.session} 的前值净值 "
                f"{canonical_decimal(extreme.previous_nav, name='metric')} "
                "非正（<= 0），日收益率无定义"
            )
        else:
            values[f"{prefix}_return"] = canonical_decimal(
                _quantize(extreme.raw_return), name="metric"
            )
    return values, unavailable


def _build_position_time(
    points: Sequence[_DailyPoint],
) -> tuple[dict[str, Any], dict[str, str], dict[str, Any]]:
    """基于逐日收盘快照统计 E 组仓位、时间与占用指标（#59）。"""
    total_sessions = len(points)
    labels = [
        format_utc_datetime(point.as_of, name="daily.as_of")
        for point in points
    ]
    held_sessions = sum(
        1 for point in points if point.position_qty > 0
    )
    values: dict[str, Any] = {
        "held_sessions": held_sessions,
        "holding_time_ratio": _ratio_text(
            Decimal(held_sessions), Decimal(total_sessions)
        ),
        "max_gross_exposure_amount": canonical_decimal(
            max(point.gross_exposure for point in points), name="metric"
        ),
        "max_holding_quantity": max(
            point.position_qty for point in points
        ),
        "min_nav": canonical_decimal(
            min(point.nav for point in points), name="metric"
        ),
    }
    unavailable: dict[str, str] = {}

    # 最长连续无持仓交易日段：包含首尾空仓段，并列取最早。
    longest_flat = 0
    best_start: int | None = None
    best_end: int | None = None
    index = 0
    while index < total_sessions:
        if points[index].position_qty == 0:
            start = index
            while (
                index + 1 < total_sessions
                and points[index + 1].position_qty == 0
            ):
                index += 1
            end = index
            length = end - start + 1
            if length > longest_flat:
                longest_flat = length
                best_start = start
                best_end = end
        index += 1
    values["max_flat_sessions"] = longest_flat

    details_unavailable: dict[str, str] = {}
    if best_start is None or best_end is None:
        max_flat_episode: dict[str, Any] | None = None
        details_unavailable["max_flat_episode"] = (
            "全样本每个交易日收盘均有持仓（position_qty > 0），"
            "最长连续空仓段为 0，无起止会话"
        )
    else:
        max_flat_episode = {
            "start_session": labels[best_start],
            "end_session": labels[best_end],
            "duration_sessions": longest_flat,
        }

    # 平均仓位：逐日 gross_exposure / nav 的均值；当日 nav <= 0 该日无定义并排除。
    excluded_sessions: list[dict[str, Any]] = []
    valid_ratios: list[Decimal] = []
    with localcontext() as context:
        context.prec = _HIGH_PRECISION
        for point, label in zip(points, labels, strict=True):
            if point.nav <= 0:
                nav_text = canonical_decimal(point.nav, name="metric")
                excluded_sessions.append(
                    {
                        "session": label,
                        "nav": nav_text,
                        "reason": (
                            f"当日盯市净值 {nav_text} 非正（<= 0），"
                            "仓位比无定义"
                        ),
                    }
                )
                continue
            valid_ratios.append(point.gross_exposure / point.nav)
        raw_mean = (
            sum(valid_ratios, _ZERO) / Decimal(len(valid_ratios))
            if valid_ratios
            else None
        )
    if raw_mean is None:
        values["average_exposure_ratio"] = None
        unavailable["average_exposure_ratio"] = (
            f"全部 {total_sessions} 个交易日盯市净值非正（<= 0），"
            "平均仓位无定义"
        )
    else:
        values["average_exposure_ratio"] = canonical_decimal(
            _quantize(raw_mean), name="metric"
        )

    details = {
        "max_flat_episode": max_flat_episode,
        "exposure_ratio_excluded_sessions": excluded_sessions,
        "unavailable": details_unavailable,
    }
    return values, unavailable, details


def _elapsed_days_between(first: datetime, last: datetime) -> Decimal:
    delta = last - first
    total_microseconds = (
        delta.days * 86_400_000_000
        + delta.seconds * 1_000_000
        + delta.microseconds
    )
    with localcontext() as context:
        context.prec = _HIGH_PRECISION
        return Decimal(total_microseconds) / Decimal(86_400_000_000)


def _max_consecutive(pnls: Sequence[Decimal], *, wins: bool) -> int:
    longest = 0
    current = 0
    for pnl in pnls:
        matched = pnl > 0 if wins else pnl < 0
        if matched:
            current += 1
            if current > longest:
                longest = current
        else:
            current = 0
    return longest


def _mean_decimal_text(total: int, count: int) -> str:
    return canonical_decimal(
        _divide(Decimal(total), Decimal(count)), name="metric"
    )


_HoldingEntry = tuple[Decimal, int, int]


def _holding_metrics(
    group: Sequence[_HoldingEntry],
    *,
    sessions_key: str,
    calendar_days_key: str,
    sessions_desc: str,
    calendar_days_desc: str,
    empty_reason: str,
) -> tuple[dict[str, Any], dict[str, str]]:
    values: dict[str, Any] = {}
    reasons: dict[str, str] = {}
    if not group:
        values[sessions_key] = None
        reasons[sessions_key] = f"{empty_reason}，{sessions_desc}无定义"
        values[calendar_days_key] = None
        reasons[calendar_days_key] = f"{empty_reason}，{calendar_days_desc}无定义"
        return values, reasons
    count = len(group)
    values[sessions_key] = _mean_decimal_text(
        sum(entry[1] for entry in group), count
    )
    values[calendar_days_key] = _mean_decimal_text(
        sum(entry[2] for entry in group), count
    )
    return values, reasons


def _exclude_outliers(values: Sequence[Decimal]) -> tuple[list[Decimal], int]:
    """按 ``均值 + 3×样本标准差(ddof=1)`` 严格大于阈值剔除，返回保留值与剔除笔数。"""
    if len(values) < 2:
        return list(values), 0
    with localcontext() as context:
        context.prec = 50
        mean = sum(values, _ZERO) / Decimal(len(values))
        squared_deviations = sum(
            ((value - mean) * (value - mean) for value in values), _ZERO
        )
        variance = squared_deviations / Decimal(len(values) - 1)
        if variance == 0:
            return list(values), 0
        threshold = mean + Decimal(OUTLIER_SIGMA) * variance.sqrt()
    kept = [value for value in values if value <= threshold]
    return kept, len(values) - len(kept)


def _seasonal_month_bucket(month: int, pnls: Sequence[Decimal]) -> dict[str, Any]:
    wins = [pnl for pnl in pnls if pnl > 0]
    losses = [pnl for pnl in pnls if pnl < 0]
    trade_count = len(pnls)
    win_count = len(wins)
    loss_count = len(losses)
    gross_profit = sum(wins, _ZERO)
    gross_loss = sum((-pnl for pnl in losses), _ZERO)
    closed_net_pnl = sum(pnls, _ZERO)
    bucket: dict[str, Any] = {
        "month": month,
        "trade_count": trade_count,
        "win_count": win_count,
        "loss_count": loss_count,
        "breakeven_count": trade_count - win_count - loss_count,
        "win_rate": None,
        "gross_profit": canonical_decimal(gross_profit, name="metric"),
        "gross_loss": canonical_decimal(gross_loss, name="metric"),
        "profit_factor": None,
        "closed_net_pnl": canonical_decimal(closed_net_pnl, name="metric"),
    }
    unavailable: dict[str, str] = {}
    if trade_count == 0:
        unavailable["win_rate"] = f"{month} 月没有平仓交易，胜率分母为 0"
    else:
        bucket["win_rate"] = _ratio_text(
            Decimal(win_count), Decimal(trade_count)
        )
    if gross_loss == 0:
        unavailable["profit_factor"] = (
            f"{month} 月亏损交易总亏损为 0，盈利因子无定义"
        )
    else:
        bucket["profit_factor"] = _ratio_text(gross_profit, gross_loss)
    bucket["unavailable"] = unavailable
    return bucket


def _quantize(value: Decimal) -> Decimal:
    """按固定小数位与取整模式量化，并把负零归一为正零。"""
    digits = len(value.as_tuple().digits)
    with localcontext() as context:
        context.prec = max(50, digits + METRIC_DECIMAL_PLACES + 5)
        quantized = value.quantize(_QUANTUM, rounding=ROUND_HALF_UP)
    if quantized == 0:
        return _ZERO
    return quantized


def _divide(numerator: Decimal, denominator: Decimal) -> Decimal:
    if denominator == 0:
        raise ValueError("分母为 0，不能计算派生指标")
    with localcontext() as context:
        context.prec = 50
        quotient = numerator / denominator
    return _quantize(quotient)


def _ratio_text(numerator: Decimal, denominator: Decimal) -> str:
    return canonical_decimal(
        _divide(numerator, denominator), name="metric"
    )


def _build_monthly_returns(
    points: Sequence[_DailyPoint],
    *,
    exchange: Exchange,
    initial_capital: Decimal,
    trade_month_counts: Mapping[tuple[int, int], int],
    trade_month_pnls: Mapping[tuple[int, int], Decimal],
) -> tuple[list[dict[str, Any]], list[str], list[Decimal | None], list[Decimal | None]]:
    """按交易所本地日历月聚合快照，返回月序列、月份标签、原始收益与收益因子。"""
    grouped: dict[tuple[int, int], list[_DailyPoint]] = {}
    for point in points:
        month_key = exchange_local_month(point.as_of, exchange)
        grouped.setdefault(month_key, []).append(point)

    entries: list[dict[str, Any]] = []
    labels: list[str] = []
    raw_returns: list[Decimal | None] = []
    raw_factors: list[Decimal | None] = []
    previous_nav = initial_capital
    for (year, month), month_points in grouped.items():
        label = f"{year:04d}-{month:02d}"
        labels.append(label)
        month_start_nav = month_points[0].nav
        month_end_nav = month_points[-1].nav
        entry_unavailable: dict[str, str] = {}
        factor: Decimal | None = None
        raw_return: Decimal | None = None
        if previous_nav <= 0:
            month_return: str | None = None
            entry_unavailable["month_return"] = (
                f"前值净值 "
                f"{canonical_decimal(previous_nav, name='metric')} 非正（<= 0），"
                f"{label} 月收益无定义"
            )
        else:
            with localcontext() as context:
                context.prec = _HIGH_PRECISION
                factor = month_end_nav / previous_nav
                raw_return = factor - 1
            month_return = canonical_decimal(
                _quantize(raw_return), name="metric"
            )
        entries.append(
            {
                "month": label,
                "month_start_nav": canonical_decimal(
                    month_start_nav, name="metric"
                ),
                "month_end_nav": canonical_decimal(
                    month_end_nav, name="metric"
                ),
                "previous_nav": canonical_decimal(
                    previous_nav, name="metric"
                ),
                "month_return": month_return,
                "trade_count": trade_month_counts.get((year, month), 0),
                "closed_net_pnl": canonical_decimal(
                    trade_month_pnls.get((year, month), _ZERO),
                    name="metric",
                ),
                "unavailable": entry_unavailable,
            }
        )
        raw_returns.append(raw_return)
        raw_factors.append(factor)
        previous_nav = month_end_nav
    return entries, labels, raw_returns, raw_factors


def _monthly_geometric_return(
    labels: Sequence[str],
    raw_factors: Sequence[Decimal | None],
) -> tuple[Decimal | None, str | None, str | None]:
    missing = [
        label
        for label, factor in zip(labels, raw_factors, strict=True)
        if factor is None
    ]
    if missing:
        return (
            None,
            None,
            f"月份 {', '.join(missing)} 月收益无定义，月几何收益无定义",
        )
    nonpositive = [
        label
        for label, factor in zip(labels, raw_factors, strict=True)
        if factor is not None and factor <= 0
    ]
    if nonpositive:
        return (
            None,
            None,
            f"月份 {', '.join(nonpositive)} 的收益因子 1+r 非正，"
            "月几何收益无定义",
        )
    try:
        with localcontext() as context:
            context.prec = _HIGH_PRECISION
            product = Decimal(1)
            for factor in raw_factors:
                if factor is None:  # pragma: no cover - 已在上方拒绝
                    raise ValueError("月收益因子缺失")
                product *= factor
            exponent = Decimal(1) / Decimal(len(raw_factors))
            raw = (product ** exponent) - 1
    except ArithmeticError:
        return None, None, "月几何收益数值超出可表示范围或无定义"
    if not raw.is_finite():
        return None, None, "月几何收益数值超出可表示范围或无定义"
    return raw, canonical_decimal(_quantize(raw), name="metric"), None


def _monthly_return_std(
    labels: Sequence[str],
    raw_returns: Sequence[Decimal | None],
) -> tuple[Decimal | None, str | None, str | None]:
    if len(raw_returns) < 2:
        return (
            None,
            None,
            f"实际月份数 {len(raw_returns)} 不足 2 个，月度收益标准差无定义",
        )
    missing = [
        label
        for label, value in zip(labels, raw_returns, strict=True)
        if value is None
    ]
    if missing:
        return (
            None,
            None,
            f"月份 {', '.join(missing)} 月收益无定义，月度收益标准差无定义",
        )
    defined: list[Decimal] = []
    for value in raw_returns:
        if value is None:  # pragma: no cover - 已在上方拒绝
            raise ValueError("月收益缺失")
        defined.append(value)
    with localcontext() as context:
        context.prec = _HIGH_PRECISION
        count = Decimal(len(defined))
        mean = sum(defined, _ZERO) / count
        squared = sum(
            ((value - mean) * (value - mean) for value in defined), _ZERO
        )
        variance = squared / Decimal(len(defined) - 1)
        raw = variance.sqrt()
    return raw, canonical_decimal(_quantize(raw), name="metric"), None


@dataclass(frozen=True, slots=True)
class _DrawdownEpisode:
    peak_session: str | None
    trough_session: str
    recovered_at: str | None
    recovered: bool


@dataclass(frozen=True, slots=True)
class _DrawdownDurationEpisode:
    duration_sessions: int
    start_session: str
    end_session: str
    peak_session: str | None
    recovered: bool
    recovered_at: str | None


@dataclass(frozen=True, slots=True)
class _CurveDrawdown:
    max_amount: Decimal
    max_pct: Decimal | None
    max_pct_reason: str | None
    max_amount_episode: _DrawdownEpisode | None
    max_amount_episode_reason: str | None
    max_pct_episode: _DrawdownEpisode | None
    max_pct_episode_reason: str | None
    longest_duration_sessions: int
    longest_duration_episode: _DrawdownDurationEpisode | None
    longest_duration_episode_reason: str | None


def _latest_peak_session(
    labels: Sequence[str],
    values: Sequence[Decimal],
    trough_index: int,
    peak_value: Decimal,
) -> str | None:
    """谷底之前最后一次达到该峰值的会话；峰值仅来自初始资金时为 ``None``。"""
    for index in range(trough_index, -1, -1):
        if values[index] == peak_value:
            return labels[index]
    return None


def _first_recovery_index(
    values: Sequence[Decimal],
    start_index: int,
    peak_value: Decimal,
) -> int | None:
    for index in range(start_index + 1, len(values)):
        if values[index] >= peak_value:
            return index
    return None


def _analyze_curve_drawdown(
    points: Sequence[_DailyPoint],
    values: Sequence[Decimal],
    initial_capital: Decimal,
) -> _CurveDrawdown:
    labels = [
        format_utc_datetime(point.as_of, name="daily.as_of")
        for point in points
    ]
    peaks: list[Decimal] = []
    amounts: list[Decimal] = []
    pcts: list[Decimal | None] = []
    with localcontext() as context:
        context.prec = _HIGH_PRECISION
        peak = initial_capital
        for value in values:
            if value > peak:
                peak = value
            peaks.append(peak)
            amounts.append(peak - value)
            if peak > 0:
                pcts.append(Decimal(1) - value / peak)
            else:
                pcts.append(None)

    max_amount = max(amounts)
    if max_amount > 0:
        trough_index = next(
            index
            for index, amount in enumerate(amounts)
            if amount == max_amount
        )
        peak_value = peaks[trough_index]
        recovery_index = _first_recovery_index(
            values, trough_index, peak_value
        )
        recovered_at = (
            labels[recovery_index]
            if recovery_index is not None
            else None
        )
        max_amount_episode: _DrawdownEpisode | None = _DrawdownEpisode(
            peak_session=_latest_peak_session(
                labels, values, trough_index, peak_value
            ),
            trough_session=labels[trough_index],
            recovered_at=recovered_at,
            recovered=recovered_at is not None,
        )
        max_amount_episode_reason: str | None = None
    else:
        max_amount_episode = None
        max_amount_episode_reason = (
            "无回撤（最大回撤金额为 0），无对应峰值/谷底会话"
        )

    defined_pcts = [
        (index, pct) for index, pct in enumerate(pcts) if pct is not None
    ]
    if not defined_pcts:
        max_pct: Decimal | None = None
        max_pct_reason: str | None = (
            "所有会话的历史峰值均非正（<= 0），最大回撤幅度无定义"
        )
        max_pct_episode: _DrawdownEpisode | None = None
        max_pct_episode_reason: str | None = max_pct_reason
    else:
        max_pct = max(pct for _, pct in defined_pcts)
        max_pct_reason = None
        if max_pct > 0:
            trough_index = next(
                index
                for index, pct in defined_pcts
                if pct == max_pct
            )
            peak_value = peaks[trough_index]
            recovery_index = _first_recovery_index(
                values, trough_index, peak_value
            )
            recovered_at = (
                labels[recovery_index]
                if recovery_index is not None
                else None
            )
            max_pct_episode = _DrawdownEpisode(
                peak_session=_latest_peak_session(
                    labels, values, trough_index, peak_value
                ),
                trough_session=labels[trough_index],
                recovered_at=recovered_at,
                recovered=recovered_at is not None,
            )
            max_pct_episode_reason = None
        else:
            max_pct_episode = None
            max_pct_episode_reason = (
                "无回撤（最大回撤幅度为 0），无对应峰值/谷底会话"
            )

    longest_duration = 0
    best_start: int | None = None
    best_end: int | None = None
    index = 0
    while index < len(amounts):
        if amounts[index] > 0:
            start = index
            while index + 1 < len(amounts) and amounts[index + 1] > 0:
                index += 1
            end = index
            duration = end - start + 1
            if duration > longest_duration:
                longest_duration = duration
                best_start = start
                best_end = end
        index += 1

    if best_start is None or best_end is None:
        longest_duration_episode: _DrawdownDurationEpisode | None = None
        longest_duration_episode_reason: str | None = (
            "无回撤（最长回撤持续期为 0 个交易日），无对应回撤段"
        )
    else:
        peak_value = peaks[best_start]
        recovery_index = _first_recovery_index(
            values, best_end, peak_value
        )
        recovered_at = (
            labels[recovery_index]
            if recovery_index is not None
            else None
        )
        longest_duration_episode = _DrawdownDurationEpisode(
            duration_sessions=longest_duration,
            start_session=labels[best_start],
            end_session=labels[best_end],
            peak_session=_latest_peak_session(
                labels, values, best_start, peak_value
            ),
            recovered=recovered_at is not None,
            recovered_at=recovered_at,
        )
        longest_duration_episode_reason = None

    return _CurveDrawdown(
        max_amount=max_amount,
        max_pct=max_pct,
        max_pct_reason=max_pct_reason,
        max_amount_episode=max_amount_episode,
        max_amount_episode_reason=max_amount_episode_reason,
        max_pct_episode=max_pct_episode,
        max_pct_episode_reason=max_pct_episode_reason,
        longest_duration_sessions=longest_duration,
        longest_duration_episode=longest_duration_episode,
        longest_duration_episode_reason=longest_duration_episode_reason,
    )


def _episode_record(episode: _DrawdownEpisode) -> dict[str, Any]:
    return {
        "peak_session": episode.peak_session,
        "trough_session": episode.trough_session,
        "recovered_at": episode.recovered_at,
        "recovered": episode.recovered,
    }


def _duration_episode_record(
    episode: _DrawdownDurationEpisode,
) -> dict[str, Any]:
    return {
        "duration_sessions": episode.duration_sessions,
        "start_session": episode.start_session,
        "end_session": episode.end_session,
        "peak_session": episode.peak_session,
        "recovered": episode.recovered,
        "recovered_at": episode.recovered_at,
    }


def _curve_drawdown_details(analysis: _CurveDrawdown) -> dict[str, Any]:
    unavailable: dict[str, str] = {}
    if analysis.max_amount_episode is None:
        max_amount_episode = None
        unavailable["max_amount_episode"] = (
            analysis.max_amount_episode_reason
            or "无回撤，无最大回撤金额区间"
        )
    else:
        max_amount_episode = _episode_record(
            analysis.max_amount_episode
        )
    if analysis.max_pct_episode is None:
        max_pct_episode = None
        unavailable["max_pct_episode"] = (
            analysis.max_pct_episode_reason
            or "最大回撤幅度无定义或无回撤，无对应区间"
        )
    else:
        max_pct_episode = _episode_record(analysis.max_pct_episode)
    if analysis.longest_duration_episode is None:
        longest_duration_episode = None
        unavailable["longest_duration_episode"] = (
            analysis.longest_duration_episode_reason
            or "无回撤，无最长回撤段"
        )
    else:
        longest_duration_episode = _duration_episode_record(
            analysis.longest_duration_episode
        )
    return {
        "max_amount_episode": max_amount_episode,
        "max_pct_episode": max_pct_episode,
        "longest_duration_episode": longest_duration_episode,
        "unavailable": unavailable,
    }


def build_metrics_content(
    *,
    trades: Sequence[Mapping[str, Any]],
    daily: Sequence[Mapping[str, Any]],
    instrument_key: str,
    risk_free_rate_annual: Decimal,
) -> dict[str, Any]:
    """从落盘交易与逐日曲线内容派生 ``metrics.json`` 除 schema/公式版本外的全部字段。

    ``trades`` 必须是与 ``trades.jsonl`` 行结构一致的记录字典序列，顺序即落盘
    平仓顺序；``daily`` 必须是与 ``daily.jsonl`` 行结构一致的逐日快照记录序列
    （至少一行），提供 ``as_of``、``nav``、``realized_equity``、
    ``initial_capital``、``position_qty`` 与 ``gross_exposure``；``instrument_key``
    决定交易所时区，用于把快照与平仓交易归属到交易所本地日历月；
    ``risk_free_rate_annual`` 必须显式传入（十进制小数，0 也必须明确给出），
    用于派生日频风险调整指标，不设隐式默认。本函数不接收领域对象、不访问行情库
    或数据库；``nav_total_pnl`` 等账户口径与 ``closed_net_pnl`` 等已平仓交易
    口径分开计算、分开命名。

    :raises ValueError: 记录不是对象、``realized_pnl`` / ``nav`` /
        ``initial_capital`` / ``gross_exposure`` 不是合法有限十进制字符串、
        ``gross_exposure`` 为负、``position_qty`` 不是非负整数、``outcome`` 与
        ``realized_pnl`` 符号矛盾、持仓跨度不是非负整数、``daily`` 为空、
        ``as_of`` / ``exit_time`` 缺失、无时区或非法、各行
        ``initial_capital`` 不一致、``instrument_key`` 缺失/非法，或
        ``risk_free_rate_annual`` 不是有限非负 ``Decimal``
    """
    risk_free_annual = _require_risk_free_rate(risk_free_rate_annual)
    exchange, daily_points, initial_capital = _read_daily_points(
        daily, instrument_key=instrument_key
    )
    entries: list[_HoldingEntry] = []
    pnls: list[Decimal] = []
    exit_month_keys: list[tuple[int, int]] = []
    for index, record in enumerate(trades, start=1):
        pnl = _read_realized_pnl(record, index=index)
        sessions = _read_holding(
            record, index=index, key="holding_sessions"
        )
        calendar_days = _read_holding(
            record, index=index, key="holding_calendar_days"
        )
        exit_month_keys.append(_read_exit_month(record, index=index))
        pnls.append(pnl)
        entries.append((pnl, sessions, calendar_days))

    wins = [entry for entry in entries if entry[0] > 0]
    losses = [entry for entry in entries if entry[0] < 0]
    trade_count = len(entries)
    win_count = len(wins)
    loss_count = len(losses)

    closed_net_pnl = sum(pnls, _ZERO)
    gross_profit = sum((entry[0] for entry in wins), _ZERO)
    gross_loss = sum((-entry[0] for entry in losses), _ZERO)
    max_single_win = max((entry[0] for entry in wins), default=None)
    max_single_loss = min((entry[0] for entry in losses), default=None)

    kept_win_values, win_outliers_excluded = _exclude_outliers(
        [entry[0] for entry in wins]
    )
    kept_loss_values, loss_outliers_excluded = _exclude_outliers(
        [-entry[0] for entry in losses]
    )
    gross_profit_ex_outliers = sum(kept_win_values, _ZERO)
    gross_loss_ex_outliers = sum(kept_loss_values, _ZERO)

    metrics: dict[str, Any] = {
        "trade_count": trade_count,
        "win_count": win_count,
        "loss_count": loss_count,
        "breakeven_count": trade_count - win_count - loss_count,
        "closed_net_pnl": canonical_decimal(closed_net_pnl, name="metric"),
        "gross_profit": canonical_decimal(gross_profit, name="metric"),
        "gross_loss": canonical_decimal(gross_loss, name="metric"),
        "max_consecutive_wins": _max_consecutive(pnls, wins=True),
        "max_consecutive_losses": _max_consecutive(pnls, wins=False),
        "outlier_sigma": OUTLIER_SIGMA,
        "win_outliers_excluded": win_outliers_excluded,
        "loss_outliers_excluded": loss_outliers_excluded,
        "gross_profit_ex_outliers": canonical_decimal(
            gross_profit_ex_outliers, name="metric"
        ),
        "gross_loss_ex_outliers": canonical_decimal(
            gross_loss_ex_outliers, name="metric"
        ),
    }
    unavailable: dict[str, str] = {}

    if trade_count == 0:
        metrics["win_rate"] = None
        unavailable["win_rate"] = "没有平仓交易，胜率分母为 0"
    else:
        metrics["win_rate"] = _ratio_text(
            Decimal(win_count), Decimal(trade_count)
        )

    if gross_loss == 0:
        metrics["profit_factor"] = None
        unavailable["profit_factor"] = "亏损交易总亏损为 0，盈利因子无定义"
    else:
        metrics["profit_factor"] = _ratio_text(gross_profit, gross_loss)

    if gross_loss_ex_outliers == 0:
        metrics["profit_factor_ex_outliers"] = None
        unavailable["profit_factor_ex_outliers"] = (
            "剔除离群后亏损交易总亏损为 0，盈利因子无定义"
        )
    else:
        metrics["profit_factor_ex_outliers"] = _ratio_text(
            gross_profit_ex_outliers, gross_loss_ex_outliers
        )

    if trade_count == 0:
        metrics["avg_trade_pnl"] = None
        unavailable["avg_trade_pnl"] = "没有平仓交易，平均每笔盈亏无定义"
    else:
        metrics["avg_trade_pnl"] = _ratio_text(
            closed_net_pnl, Decimal(trade_count)
        )

    if win_count == 0:
        metrics["avg_win"] = None
        unavailable["avg_win"] = "没有盈利交易，平均盈利无定义"
    else:
        metrics["avg_win"] = _ratio_text(
            gross_profit, Decimal(win_count)
        )

    if loss_count == 0:
        metrics["avg_loss"] = None
        unavailable["avg_loss"] = "没有亏损交易，平均亏损无定义"
    else:
        metrics["avg_loss"] = _ratio_text(
            gross_loss, Decimal(loss_count)
        )

    if win_count == 0:
        metrics["payoff_ratio"] = None
        unavailable["payoff_ratio"] = "没有盈利交易，盈亏比无定义"
    elif loss_count == 0:
        metrics["payoff_ratio"] = None
        unavailable["payoff_ratio"] = (
            "没有亏损交易，平均亏损为 0，盈亏比无定义"
        )
    else:
        # payoff_ratio = avg_win / avg_loss，直接用总盈利/总亏损约分，避免二次舍入。
        metrics["payoff_ratio"] = _ratio_text(
            gross_profit * Decimal(loss_count),
            gross_loss * Decimal(win_count),
        )

    if max_single_win is None:
        metrics["max_single_win"] = None
        unavailable["max_single_win"] = "没有盈利交易，最大单笔盈利无定义"
    else:
        metrics["max_single_win"] = canonical_decimal(
            max_single_win, name="metric"
        )

    if max_single_loss is None:
        metrics["max_single_loss"] = None
        unavailable["max_single_loss"] = "没有亏损交易，最大单笔亏损无定义"
    else:
        metrics["max_single_loss"] = canonical_decimal(
            max_single_loss, name="metric"
        )

    if max_single_win is None:
        metrics["max_single_win_to_gross_profit"] = None
        unavailable["max_single_win_to_gross_profit"] = (
            "没有盈利交易，总盈利为 0，最大单笔盈利占比无定义"
        )
    else:
        metrics["max_single_win_to_gross_profit"] = _ratio_text(
            max_single_win, gross_profit
        )

    if max_single_loss is None:
        metrics["max_single_loss_to_gross_loss"] = None
        unavailable["max_single_loss_to_gross_loss"] = (
            "没有亏损交易，总亏损为 0，最大单笔亏损占比无定义"
        )
        metrics["closed_net_pnl_to_max_single_loss"] = None
        unavailable["closed_net_pnl_to_max_single_loss"] = (
            "没有亏损交易，最大单笔亏损绝对值为 0，该比率无定义"
        )
    else:
        max_single_loss_abs = -max_single_loss
        metrics["max_single_loss_to_gross_loss"] = _ratio_text(
            max_single_loss_abs, gross_loss
        )
        metrics["closed_net_pnl_to_max_single_loss"] = _ratio_text(
            closed_net_pnl, max_single_loss_abs
        )

    for group, sessions_key, days_key, sessions_desc, days_desc, empty_reason in (
        (
            entries,
            "avg_holding_sessions",
            "avg_holding_calendar_days",
            "平均持仓交易日数",
            "平均持仓自然日数",
            "没有平仓交易",
        ),
        (
            wins,
            "avg_win_holding_sessions",
            "avg_win_holding_calendar_days",
            "平均盈利持仓交易日数",
            "平均盈利持仓自然日数",
            "没有盈利交易",
        ),
        (
            losses,
            "avg_loss_holding_sessions",
            "avg_loss_holding_calendar_days",
            "平均亏损持仓交易日数",
            "平均亏损持仓自然日数",
            "没有亏损交易",
        ),
    ):
        values, reasons = _holding_metrics(
            group,
            sessions_key=sessions_key,
            calendar_days_key=days_key,
            sessions_desc=sessions_desc,
            calendar_days_desc=days_desc,
            empty_reason=empty_reason,
        )
        metrics.update(values)
        unavailable.update(reasons)

    # ------------------------------------------------ B 组账户收益、年化与实际月度（#55）
    nav_first = daily_points[0].nav
    nav_last = daily_points[-1].nav
    raw_elapsed_days = _elapsed_days_between(
        daily_points[0].as_of, daily_points[-1].as_of
    )
    elapsed_days_text = canonical_decimal(
        _quantize(raw_elapsed_days), name="metric"
    )
    nav_total_pnl = nav_last - initial_capital
    metrics["nav_total_pnl"] = canonical_decimal(nav_total_pnl, name="metric")
    metrics["elapsed_days"] = elapsed_days_text

    if initial_capital <= 0:
        metrics["nav_total_return"] = None
        unavailable["nav_total_return"] = (
            f"初始资金 {canonical_decimal(initial_capital, name='metric')} "
            "非正（<= 0），净值总收益率无定义"
        )
    else:
        metrics["nav_total_return"] = _ratio_text(
            nav_total_pnl, initial_capital
        )

    raw_cagr: Decimal | None = None
    if raw_elapsed_days <= 0:
        metrics["cagr"] = None
        unavailable["cagr"] = (
            f"首末快照自然日间隔 {elapsed_days_text} 天（<= 0），复利年化无定义"
        )
    elif nav_first <= 0:
        metrics["cagr"] = None
        unavailable["cagr"] = (
            f"首日快照净值 {canonical_decimal(nav_first, name='metric')} "
            "非正（<= 0），复利年化无定义"
        )
    elif nav_last <= 0:
        metrics["cagr"] = None
        unavailable["cagr"] = (
            f"末日快照净值 {canonical_decimal(nav_last, name='metric')} "
            "非正（<= 0），复利年化无定义"
        )
    else:
        try:
            with localcontext() as context:
                context.prec = _HIGH_PRECISION
                ratio = nav_last / nav_first
                exponent = Decimal(365) / raw_elapsed_days
                raw_cagr = (ratio**exponent) - 1
        except ArithmeticError:
            raw_cagr = None
        if raw_cagr is None or not raw_cagr.is_finite():
            metrics["cagr"] = None
            unavailable["cagr"] = "复利年化数值超出可表示范围或无定义"
        else:
            metrics["cagr"] = canonical_decimal(
                _quantize(raw_cagr), name="metric"
            )

    trade_month_counts: dict[tuple[int, int], int] = {}
    trade_month_pnls: dict[tuple[int, int], Decimal] = {}
    for pnl, month_key in zip(pnls, exit_month_keys, strict=True):
        trade_month_counts[month_key] = (
            trade_month_counts.get(month_key, 0) + 1
        )
        trade_month_pnls[month_key] = (
            trade_month_pnls.get(month_key, _ZERO) + pnl
        )
    (
        monthly_entries,
        month_labels,
        raw_monthly_returns,
        raw_monthly_factors,
    ) = _build_monthly_returns(
        daily_points,
        exchange=exchange,
        initial_capital=initial_capital,
        trade_month_counts=trade_month_counts,
        trade_month_pnls=trade_month_pnls,
    )

    raw_geo, geo_text, geo_reason = _monthly_geometric_return(
        month_labels, raw_monthly_factors
    )
    if geo_text is None:
        metrics["monthly_geometric_return"] = None
        unavailable["monthly_geometric_return"] = (
            geo_reason or "月几何收益无定义"
        )
    else:
        metrics["monthly_geometric_return"] = geo_text

    raw_std, std_text, std_reason = _monthly_return_std(
        month_labels, raw_monthly_returns
    )
    if std_text is None:
        metrics["monthly_return_std"] = None
        unavailable["monthly_return_std"] = (
            std_reason or "月度收益标准差无定义"
        )
    else:
        metrics["monthly_return_std"] = std_text

    if raw_geo is None:
        metrics["monthly_return_to_std"] = None
        unavailable["monthly_return_to_std"] = (
            f"月几何收益无定义（{geo_reason or '无定义'}），月化波动比无定义"
        )
    elif raw_std is None:
        metrics["monthly_return_to_std"] = None
        unavailable["monthly_return_to_std"] = (
            f"月度收益标准差无定义（{std_reason or '无定义'}），"
            "月化波动比无定义"
        )
    elif raw_std == 0:
        metrics["monthly_return_to_std"] = None
        unavailable["monthly_return_to_std"] = (
            "月度收益标准差为 0，月化波动比无定义"
        )
    else:
        with localcontext() as context:
            context.prec = _HIGH_PRECISION
            raw_to_std = raw_geo / raw_std
        metrics["monthly_return_to_std"] = canonical_decimal(
            _quantize(raw_to_std), name="metric"
        )

    # ------------------------------------------------ 双曲线回撤与补偿比率（#56）
    nav_values = [point.nav for point in daily_points]
    realized_values = [point.realized_equity for point in daily_points]
    asset_drawdown = _analyze_curve_drawdown(
        daily_points, nav_values, initial_capital
    )
    realized_drawdown = _analyze_curve_drawdown(
        daily_points, realized_values, initial_capital
    )

    metrics["max_asset_drawdown_amount"] = canonical_decimal(
        asset_drawdown.max_amount, name="metric"
    )
    metrics["max_realized_drawdown_amount"] = canonical_decimal(
        realized_drawdown.max_amount, name="metric"
    )
    if asset_drawdown.max_pct is None:
        metrics["max_asset_drawdown_pct"] = None
        unavailable["max_asset_drawdown_pct"] = (
            asset_drawdown.max_pct_reason or "最大资产回撤幅度无定义"
        )
    else:
        metrics["max_asset_drawdown_pct"] = canonical_decimal(
            _quantize(asset_drawdown.max_pct), name="metric"
        )
    if realized_drawdown.max_pct is None:
        metrics["max_realized_drawdown_pct"] = None
        unavailable["max_realized_drawdown_pct"] = (
            realized_drawdown.max_pct_reason or "最大已实现回撤幅度无定义"
        )
    else:
        metrics["max_realized_drawdown_pct"] = canonical_decimal(
            _quantize(realized_drawdown.max_pct), name="metric"
        )
    metrics["max_asset_drawdown_duration_sessions"] = (
        asset_drawdown.longest_duration_sessions
    )
    metrics["max_realized_drawdown_duration_sessions"] = (
        realized_drawdown.longest_duration_sessions
    )

    if asset_drawdown.max_amount == 0:
        metrics["recovery_factor"] = None
        unavailable["recovery_factor"] = (
            "最大资产回撤金额为 0，恢复因子无定义"
        )
    else:
        metrics["recovery_factor"] = _ratio_text(
            nav_total_pnl, asset_drawdown.max_amount
        )
    if realized_drawdown.max_amount == 0:
        metrics["nav_pnl_to_max_realized_drawdown"] = None
        unavailable["nav_pnl_to_max_realized_drawdown"] = (
            "最大已实现回撤金额为 0，净值总盈亏对最大已实现回撤比无定义"
        )
    else:
        metrics["nav_pnl_to_max_realized_drawdown"] = _ratio_text(
            nav_total_pnl, realized_drawdown.max_amount
        )
    if raw_cagr is None or not raw_cagr.is_finite():
        metrics["cagr_to_max_asset_drawdown"] = None
        unavailable["cagr_to_max_asset_drawdown"] = (
            f"复利年化无定义（{unavailable.get('cagr', '无定义')}），"
            "复利年化对最大资产回撤比无定义"
        )
    elif asset_drawdown.max_pct is None:
        metrics["cagr_to_max_asset_drawdown"] = None
        unavailable["cagr_to_max_asset_drawdown"] = (
            f"最大资产回撤幅度无定义（{asset_drawdown.max_pct_reason or '无定义'}），"
            "复利年化对最大资产回撤比无定义"
        )
    elif asset_drawdown.max_pct == 0:
        metrics["cagr_to_max_asset_drawdown"] = None
        unavailable["cagr_to_max_asset_drawdown"] = (
            "最大资产回撤幅度为 0，复利年化对最大资产回撤比无定义"
        )
    else:
        metrics["cagr_to_max_asset_drawdown"] = _ratio_text(
            raw_cagr, asset_drawdown.max_pct
        )

    # ------------------------------------------------ D 组日频风险调整指标（#57）
    raw_daily_returns = _valid_daily_returns(daily_points, initial_capital)
    daily_return_sample_count = len(raw_daily_returns)
    with localcontext() as context:
        context.prec = _HIGH_PRECISION
        raw_rf_daily = risk_free_annual / Decimal(252)
    metrics["risk_free_rate_daily"] = canonical_decimal(
        _quantize(raw_rf_daily), name="metric"
    )
    metrics["daily_return_sample_count"] = daily_return_sample_count

    raw_sharpe: Decimal | None = None
    sharpe_reason: str | None = None
    raw_sortino: Decimal | None = None
    sortino_reason: str | None = None
    if daily_return_sample_count == 0:
        sharpe_reason = "没有有效日收益，夏普比率无定义"
        sortino_reason = "没有有效日收益，索提诺比率无定义"
    elif daily_return_sample_count < 2:
        sharpe_reason = (
            f"有效日收益样本数 {daily_return_sample_count} 不足 2 个，"
            "夏普比率无定义"
        )
        sortino_reason = (
            f"有效日收益样本数 {daily_return_sample_count} 不足 2 个，"
            "索提诺比率无定义"
        )
    else:
        with localcontext() as context:
            context.prec = _HIGH_PRECISION
            raw_excess = [
                raw_return - raw_rf_daily
                for raw_return in raw_daily_returns
            ]
            sample_count = Decimal(daily_return_sample_count)
            mean_excess = sum(raw_excess, _ZERO) / sample_count
            standard_root = Decimal(252).sqrt()
            # 夏普：ddof=1 样本标准差。
            squared = sum(
                (
                    (value - mean_excess) * (value - mean_excess)
                    for value in raw_excess
                ),
                _ZERO,
            )
            sample_std = (squared / Decimal(daily_return_sample_count - 1)).sqrt()
            sharpe_denominator = sample_std * standard_root
            # 索提诺：下行偏差对全部 N 个有效日收益取均值。
            downside_squared = sum(
                (
                    min(value, _ZERO) * min(value, _ZERO)
                    for value in raw_excess
                ),
                _ZERO,
            )
            downside_deviation = (downside_squared / sample_count).sqrt()
            sortino_denominator = downside_deviation * standard_root
            annualized_mean = mean_excess * Decimal(252)
            if sharpe_denominator <= 0:
                sharpe_reason = (
                    "日收益超额样本标准差为 0，夏普比率分母为 0"
                )
            else:
                raw_sharpe = annualized_mean / sharpe_denominator
            if sortino_denominator <= 0:
                sortino_reason = (
                    "日收益超额的 downside_deviation 为 0，"
                    "索提诺比率分母为 0"
                )
            else:
                raw_sortino = annualized_mean / sortino_denominator

    if raw_sharpe is None:
        metrics["sharpe"] = None
        unavailable["sharpe"] = sharpe_reason or "夏普比率无定义"
    else:
        metrics["sharpe"] = canonical_decimal(
            _quantize(raw_sharpe), name="metric"
        )
    if raw_sortino is None:
        metrics["sortino"] = None
        unavailable["sortino"] = sortino_reason or "索提诺比率无定义"
    else:
        metrics["sortino"] = canonical_decimal(
            _quantize(raw_sortino), name="metric"
        )

    raw_ulcer: Decimal | None = None
    ulcer_reason: str | None = None
    nonpositive_peak_day: int | None = None
    with localcontext() as context:
        context.prec = _HIGH_PRECISION
        peak = initial_capital
        dd_pcts: list[Decimal] = []
        for index, point in enumerate(daily_points, start=1):
            if point.nav > peak:
                peak = point.nav
            if peak <= 0:
                nonpositive_peak_day = index
                break
            dd_pcts.append(Decimal(1) - point.nav / peak)
        if nonpositive_peak_day is None:
            mean_square = sum(
                (value * value for value in dd_pcts), _ZERO
            ) / Decimal(len(dd_pcts))
            raw_ulcer = mean_square.sqrt()
    if nonpositive_peak_day is not None:
        ulcer_reason = (
            f"daily 第 {nonpositive_peak_day} 个交易日的盯市净值历史峰值"
            "非正（<= 0），逐日回撤百分比无定义，ULCER 指数无定义"
        )
        metrics["ulcer_index"] = None
        unavailable["ulcer_index"] = ulcer_reason
    else:
        assert raw_ulcer is not None
        metrics["ulcer_index"] = canonical_decimal(
            _quantize(raw_ulcer), name="metric"
        )

    if raw_cagr is None or not raw_cagr.is_finite():
        metrics["ulcer_performance_index"] = None
        unavailable["ulcer_performance_index"] = (
            f"复利年化无定义（{unavailable.get('cagr', '无定义')}），"
            "ULCER 绩效指数无定义"
        )
    elif raw_ulcer is None:
        metrics["ulcer_performance_index"] = None
        unavailable["ulcer_performance_index"] = (
            f"ULCER 指数无定义（{ulcer_reason or '无定义'}），"
            "ULCER 绩效指数无定义"
        )
    elif raw_ulcer == 0:
        metrics["ulcer_performance_index"] = None
        unavailable["ulcer_performance_index"] = (
            "ULCER 指数为 0，ULCER 绩效指数分母为 0"
        )
    else:
        with localcontext() as context:
            context.prec = _HIGH_PRECISION
            raw_upi = (raw_cagr - risk_free_annual) / raw_ulcer
        metrics["ulcer_performance_index"] = canonical_decimal(
            _quantize(raw_upi), name="metric"
        )

    # ------------------------------------------------ D 组日度分布（#58）
    daily_distribution_values, daily_distribution_unavailable = (
        _build_daily_distribution(daily_points, initial_capital)
    )
    metrics.update(daily_distribution_values)
    unavailable.update(daily_distribution_unavailable)

    # ------------------------------------------------ E 组仓位与时间（#59）
    position_time_values, position_time_unavailable, position_time_details = (
        _build_position_time(daily_points)
    )
    metrics.update(position_time_values)
    unavailable.update(position_time_unavailable)

    drawdown_details = {
        "asset": _curve_drawdown_details(asset_drawdown),
        "realized_equity": _curve_drawdown_details(realized_drawdown),
    }

    is_short_sample = raw_elapsed_days < Decimal(
        SHORT_SAMPLE_THRESHOLD_DAYS
    )
    if is_short_sample:
        short_sample_reason = (
            f"首末快照自然日间隔 {elapsed_days_text} 天，不足 "
            f"{SHORT_SAMPLE_THRESHOLD_DAYS} 天，标记为短样本"
        )
    else:
        short_sample_reason = (
            f"首末快照自然日间隔 {elapsed_days_text} 天，不少于 "
            f"{SHORT_SAMPLE_THRESHOLD_DAYS} 天"
        )
    short_sample = {
        "is_short_sample": is_short_sample,
        "elapsed_days": elapsed_days_text,
        "threshold_days": SHORT_SAMPLE_THRESHOLD_DAYS,
        "reason": short_sample_reason,
    }

    # ------------------------------------------------ 月历季节桶（#54）
    pnls_by_month: dict[int, list[Decimal]] = {
        month: [] for month in range(1, 13)
    }
    for pnl, month_key in zip(pnls, exit_month_keys, strict=True):
        pnls_by_month[month_key[1]].append(pnl)
    seasonal_buckets = [
        _seasonal_month_bucket(month, pnls_by_month[month])
        for month in range(1, 13)
    ]

    return {
        "units": dict(METRIC_UNIT_CONVENTIONS),
        "metric_units": dict(METRIC_UNITS),
        "rounding": {
            "mode": METRIC_ROUNDING_MODE,
            "decimal_places": METRIC_DECIMAL_PLACES,
            "note": (
                "非整除派生值与比率统一按 ROUND_HALF_UP 保留 10 位小数；"
                "原始账本保持主体，指标可由落盘数据复算。"
            ),
        },
        "metrics": metrics,
        "unavailable": unavailable,
        "inapplicable": [dict(item) for item in METRIC_INAPPLICABLE],
        "notes": dict(METRIC_NOTES),
        SEASONAL_CALENDAR_MONTH_BUCKETS_KEY: seasonal_buckets,
        SEASONAL_CALENDAR_MONTH_BUCKET_UNITS_KEY: dict(
            SEASONAL_CALENDAR_MONTH_BUCKET_UNITS
        ),
        MONTHLY_RETURNS_KEY: monthly_entries,
        MONTHLY_RETURN_UNITS_KEY: dict(MONTHLY_RETURN_UNITS),
        DRAWDOWN_DETAILS_KEY: drawdown_details,
        DRAWDOWN_DETAIL_UNITS_KEY: dict(DRAWDOWN_DETAIL_UNITS),
        POSITION_TIME_DETAILS_KEY: position_time_details,
        POSITION_TIME_DETAIL_UNITS_KEY: dict(POSITION_TIME_DETAIL_UNITS),
        SHORT_SAMPLE_KEY: short_sample,
    }
