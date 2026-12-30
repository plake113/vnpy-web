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
from decimal import Decimal, InvalidOperation, localcontext
from typing import Any

from app.domain.enums import Exchange
from app.domain.symbols import parse_instrument_key
from app.services.backtest.encoding import canonical_decimal, format_utc_datetime
from app.services.backtest.metric_common import (
    HIGH_PRECISION,
    ZERO,
    DailyPoint,
    quantize,
    ratio_text,
)
from app.services.backtest.metric_definitions import AVERAGE_EXPOSURE_NOTE as AVERAGE_EXPOSURE_NOTE
from app.services.backtest.metric_definitions import (
    AVG_TRADE_PNL_NOTE,
    CAGR_NOTE,
    DAILY_DISTRIBUTION_NOTE,
    DRAWDOWN_DETAIL_UNITS,
    DRAWDOWN_DETAIL_UNITS_KEY,
    DRAWDOWN_DETAILS_KEY,
    DRAWDOWN_DETAILS_NOTE,
    DRAWDOWN_RATIOS_NOTE,
    METRIC_DECIMAL_PLACES,
    METRIC_INAPPLICABLE,
    METRIC_NOTES,
    METRIC_ROUNDING_MODE,
    METRIC_UNIT_CONVENTIONS,
    METRIC_UNITS,
    MONTHLY_RETURN_UNITS,
    MONTHLY_RETURN_UNITS_KEY,
    MONTHLY_RETURNS_KEY,
    MONTHLY_RETURNS_NOTE,
    NAV_TOTAL_PNL_NOTE,
    OUTLIER_NOTE,
    OUTLIER_SIGMA,
    POSITION_TIME_DETAIL_UNITS,
    POSITION_TIME_DETAIL_UNITS_KEY,
    POSITION_TIME_DETAILS_KEY,
    POSITION_TIME_DETAILS_NOTE,
    SEASONAL_CALENDAR_MONTH_BUCKET_UNITS,
    SEASONAL_CALENDAR_MONTH_BUCKET_UNITS_KEY,
    SEASONAL_CALENDAR_MONTH_BUCKETS_KEY,
    SEASONAL_CALENDAR_MONTH_BUCKETS_NOTE,
    SHARPE_NOTE,
    SHORT_SAMPLE_KEY,
    SHORT_SAMPLE_THRESHOLD_DAYS,
    SORTINO_NOTE,
    ULCER_NOTE,
)
from app.services.backtest.metric_definitions import (
    MAX_HOLDING_QUANTITY_NOTE as MAX_HOLDING_QUANTITY_NOTE,
)
from app.services.backtest.metric_definitions import POSITION_TIME_NOTE as POSITION_TIME_NOTE
from app.services.backtest.metric_returns import add_account_returns, add_monthly_returns
from app.services.backtest.metric_risk import (
    add_daily_risk_metrics,
    add_drawdown_metrics,
    add_ulcer_metrics,
)
from app.services.backtest.metric_trades import build_trade_metrics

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
) -> tuple[Exchange, list[DailyPoint], Decimal]:
    exchange = _parse_exchange(instrument_key)
    if len(daily) == 0:
        raise ValueError("daily 不能为空：至少需要一个交易日快照")
    points: list[DailyPoint] = []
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
            DailyPoint(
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


@dataclass(frozen=True, slots=True)
class _DailyChange:
    session: str
    previous_nav: Decimal
    change: Decimal
    raw_return: Decimal | None


def _build_daily_distribution(
    points: Sequence[DailyPoint],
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
                context.prec = HIGH_PRECISION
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
        "up_day_ratio": ratio_text(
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
                quantize(extreme.raw_return), name="metric"
            )
    return values, unavailable


def _build_position_time(
    points: Sequence[DailyPoint],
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
        "holding_time_ratio": ratio_text(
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
        context.prec = HIGH_PRECISION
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
            sum(valid_ratios, ZERO) / Decimal(len(valid_ratios))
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
            quantize(raw_mean), name="metric"
        )

    details = {
        "max_flat_episode": max_flat_episode,
        "exposure_ratio_excluded_sessions": excluded_sessions,
        "unavailable": details_unavailable,
    }
    return values, unavailable, details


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
    trade_stats = build_trade_metrics(trades)
    metrics = trade_stats.values.copy()
    unavailable = trade_stats.unavailable.copy()

    account = add_account_returns(metrics, unavailable, daily_points, initial_capital)
    monthly_entries = add_monthly_returns(
        metrics,
        unavailable,
        daily_points,
        initial_capital,
        exchange=exchange,
        pnls=trade_stats.pnls,
        exit_month_keys=trade_stats.exit_month_keys,
    )

    # 风险指标依赖未舍入的年化收益及其无定义原因。
    drawdown_details = add_drawdown_metrics(
        metrics,
        unavailable,
        daily_points,
        initial_capital,
        nav_total_pnl=account.nav_total_pnl,
        raw_cagr=account.raw_cagr,
    )
    add_daily_risk_metrics(
        metrics, unavailable, daily_points, initial_capital, risk_free_annual=risk_free_annual
    )
    add_ulcer_metrics(
        metrics,
        unavailable,
        daily_points,
        initial_capital,
        raw_cagr=account.raw_cagr,
        risk_free_annual=risk_free_annual,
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

    short_sample = account.short_sample()
    seasonal_buckets = trade_stats.seasonal_buckets()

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
