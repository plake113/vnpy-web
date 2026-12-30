"""盯市收益、年化与按交易所本地日历月聚合的实际逐月收益。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, localcontext
from typing import Any

from app.domain.backtest import exchange_local_month
from app.domain.enums import Exchange
from app.services.backtest.encoding import canonical_decimal
from app.services.backtest.metric_common import (
    HIGH_PRECISION,
    ZERO,
    DailyPoint,
    quantize,
    ratio_text,
)
from app.services.backtest.metric_definitions import SHORT_SAMPLE_THRESHOLD_DAYS


def _elapsed_days_between(first: datetime, last: datetime) -> Decimal:
    delta = last - first
    total_microseconds = (
        delta.days * 86_400_000_000
        + delta.seconds * 1_000_000
        + delta.microseconds
    )
    with localcontext() as context:
        context.prec = HIGH_PRECISION
        return Decimal(total_microseconds) / Decimal(86_400_000_000)


@dataclass(frozen=True, slots=True)
class AccountReturns:
    """保留后续风险计算使用的未舍入值，短样本判定使用实际间隔。"""

    nav_total_pnl: Decimal
    raw_cagr: Decimal | None
    raw_elapsed_days: Decimal
    elapsed_days_text: str

    def short_sample(self) -> dict[str, Any]:
        elapsed_days_text = self.elapsed_days_text
        is_short_sample = self.raw_elapsed_days < Decimal(SHORT_SAMPLE_THRESHOLD_DAYS)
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
        return {
            "is_short_sample": is_short_sample,
            "elapsed_days": elapsed_days_text,
            "threshold_days": SHORT_SAMPLE_THRESHOLD_DAYS,
            "reason": short_sample_reason,
        }


def add_account_returns(
    metrics: dict[str, Any],
    unavailable: dict[str, str],
    daily_points: Sequence[DailyPoint],
    initial_capital: Decimal,
) -> AccountReturns:
    """记录净值盈亏和年化收益，并传递后续计算所需的原值。"""
    nav_first = daily_points[0].nav
    nav_last = daily_points[-1].nav
    raw_elapsed_days = _elapsed_days_between(
        daily_points[0].as_of, daily_points[-1].as_of
    )
    elapsed_days_text = canonical_decimal(
        quantize(raw_elapsed_days), name="metric"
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
        metrics["nav_total_return"] = ratio_text(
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
                context.prec = HIGH_PRECISION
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
                quantize(raw_cagr), name="metric"
            )
    return AccountReturns(nav_total_pnl, raw_cagr, raw_elapsed_days, elapsed_days_text)


def _build_monthly_returns(
    points: Sequence[DailyPoint],
    *,
    exchange: Exchange,
    initial_capital: Decimal,
    trade_month_counts: Mapping[tuple[int, int], int],
    trade_month_pnls: Mapping[tuple[int, int], Decimal],
) -> tuple[list[dict[str, Any]], list[str], list[Decimal | None], list[Decimal | None]]:
    """按交易所本地日历月聚合快照，返回月序列、月份标签、原始收益与收益因子。"""
    grouped: dict[tuple[int, int], list[DailyPoint]] = {}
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
                context.prec = HIGH_PRECISION
                factor = month_end_nav / previous_nav
                raw_return = factor - 1
            month_return = canonical_decimal(
                quantize(raw_return), name="metric"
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
                    trade_month_pnls.get((year, month), ZERO),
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
            context.prec = HIGH_PRECISION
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
    return raw, canonical_decimal(quantize(raw), name="metric"), None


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
        context.prec = HIGH_PRECISION
        count = Decimal(len(defined))
        mean = sum(defined, ZERO) / count
        squared = sum(
            ((value - mean) * (value - mean) for value in defined), ZERO
        )
        variance = squared / Decimal(len(defined) - 1)
        raw = variance.sqrt()
    return raw, canonical_decimal(quantize(raw), name="metric"), None


def add_monthly_returns(
    metrics: dict[str, Any],
    unavailable: dict[str, str],
    daily_points: Sequence[DailyPoint],
    initial_capital: Decimal,
    *,
    exchange: Exchange,
    pnls: Sequence[Decimal],
    exit_month_keys: Sequence[tuple[int, int]],
) -> list[dict[str, Any]]:
    """按交易所本地年月对齐平仓与账户曲线，返回实际月度明细。"""
    trade_month_counts: dict[tuple[int, int], int] = {}
    trade_month_pnls: dict[tuple[int, int], Decimal] = {}
    for pnl, month_key in zip(pnls, exit_month_keys, strict=True):
        trade_month_counts[month_key] = (
            trade_month_counts.get(month_key, 0) + 1
        )
        trade_month_pnls[month_key] = (
            trade_month_pnls.get(month_key, ZERO) + pnl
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
            context.prec = HIGH_PRECISION
            raw_to_std = raw_geo / raw_std
        metrics["monthly_return_to_std"] = canonical_decimal(
            quantize(raw_to_std), name="metric"
        )
    return monthly_entries
