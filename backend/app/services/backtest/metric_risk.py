"""双曲线回撤、补偿比率与日频风险调整指标。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal, localcontext
from typing import Any

from app.services.backtest.encoding import canonical_decimal, format_utc_datetime
from app.services.backtest.metric_common import (
    HIGH_PRECISION,
    ZERO,
    DailyPoint,
    quantize,
    ratio_text,
)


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
    points: Sequence[DailyPoint],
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
        context.prec = HIGH_PRECISION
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


def add_drawdown_metrics(
    metrics: dict[str, Any],
    unavailable: dict[str, str],
    daily_points: Sequence[DailyPoint],
    initial_capital: Decimal,
    *,
    nav_total_pnl: Decimal,
    raw_cagr: Decimal | None,
) -> dict[str, Any]:
    """分别分析资产净值与已实现权益，返回两条曲线各自的回撤区间。"""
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
            quantize(asset_drawdown.max_pct), name="metric"
        )
    if realized_drawdown.max_pct is None:
        metrics["max_realized_drawdown_pct"] = None
        unavailable["max_realized_drawdown_pct"] = (
            realized_drawdown.max_pct_reason or "最大已实现回撤幅度无定义"
        )
    else:
        metrics["max_realized_drawdown_pct"] = canonical_decimal(
            quantize(realized_drawdown.max_pct), name="metric"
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
        metrics["recovery_factor"] = ratio_text(
            nav_total_pnl, asset_drawdown.max_amount
        )
    if realized_drawdown.max_amount == 0:
        metrics["nav_pnl_to_max_realized_drawdown"] = None
        unavailable["nav_pnl_to_max_realized_drawdown"] = (
            "最大已实现回撤金额为 0，净值总盈亏对最大已实现回撤比无定义"
        )
    else:
        metrics["nav_pnl_to_max_realized_drawdown"] = ratio_text(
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
        metrics["cagr_to_max_asset_drawdown"] = ratio_text(
            raw_cagr, asset_drawdown.max_pct
        )
    return {
        "asset": _curve_drawdown_details(asset_drawdown),
        "realized_equity": _curve_drawdown_details(realized_drawdown),
    }


def _valid_daily_returns(
    points: Sequence[DailyPoint],
    initial_capital: Decimal,
) -> list[Decimal]:
    """按首日前值 ``initial_capital`` 计算日收益；前值非正的交易日不计入有效样本。"""
    returns: list[Decimal] = []
    previous = initial_capital
    for point in points:
        if previous > 0:
            with localcontext() as context:
                context.prec = HIGH_PRECISION
                returns.append(point.nav / previous - Decimal(1))
        previous = point.nav
    return returns


def add_daily_risk_metrics(
    metrics: dict[str, Any],
    unavailable: dict[str, str],
    daily_points: Sequence[DailyPoint],
    initial_capital: Decimal,
    *,
    risk_free_annual: Decimal,
) -> None:
    """用有效日收益和同一无风险利率计算夏普比率与索提诺比率。"""
    raw_daily_returns = _valid_daily_returns(daily_points, initial_capital)
    daily_return_sample_count = len(raw_daily_returns)
    with localcontext() as context:
        context.prec = HIGH_PRECISION
        raw_rf_daily = risk_free_annual / Decimal(252)
    metrics["risk_free_rate_daily"] = canonical_decimal(
        quantize(raw_rf_daily), name="metric"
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
            context.prec = HIGH_PRECISION
            raw_excess = [
                raw_return - raw_rf_daily
                for raw_return in raw_daily_returns
            ]
            sample_count = Decimal(daily_return_sample_count)
            mean_excess = sum(raw_excess, ZERO) / sample_count
            standard_root = Decimal(252).sqrt()
            # 夏普：ddof=1 样本标准差。
            squared = sum(
                (
                    (value - mean_excess) * (value - mean_excess)
                    for value in raw_excess
                ),
                ZERO,
            )
            sample_std = (squared / Decimal(daily_return_sample_count - 1)).sqrt()
            sharpe_denominator = sample_std * standard_root
            # 索提诺：下行偏差对全部 N 个有效日收益取均值。
            downside_squared = sum(
                (
                    min(value, ZERO) * min(value, ZERO)
                    for value in raw_excess
                ),
                ZERO,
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
            quantize(raw_sharpe), name="metric"
        )
    if raw_sortino is None:
        metrics["sortino"] = None
        unavailable["sortino"] = sortino_reason or "索提诺比率无定义"
    else:
        metrics["sortino"] = canonical_decimal(
            quantize(raw_sortino), name="metric"
        )


def add_ulcer_metrics(
    metrics: dict[str, Any],
    unavailable: dict[str, str],
    daily_points: Sequence[DailyPoint],
    initial_capital: Decimal,
    *,
    raw_cagr: Decimal | None,
    risk_free_annual: Decimal,
) -> None:
    """按日内已知的历史峰值计算溃疡指数与绩效指数。"""
    raw_ulcer: Decimal | None = None
    ulcer_reason: str | None = None
    nonpositive_peak_day: int | None = None
    with localcontext() as context:
        context.prec = HIGH_PRECISION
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
                (value * value for value in dd_pcts), ZERO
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
            quantize(raw_ulcer), name="metric"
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
            context.prec = HIGH_PRECISION
            raw_upi = (raw_cagr - risk_free_annual) / raw_ulcer
        metrics["ulcer_performance_index"] = canonical_decimal(
            quantize(raw_upi), name="metric"
        )
