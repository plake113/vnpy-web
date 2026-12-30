"""平仓交易指标、持有期与月历季节桶。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation, localcontext
from typing import Any

from app.domain.backtest import exchange_local_month
from app.domain.symbols import parse_instrument_key
from app.services.backtest.encoding import canonical_decimal
from app.services.backtest.metric_common import ZERO, divide, ratio_text
from app.services.backtest.metric_definitions import OUTLIER_SIGMA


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
        divide(Decimal(total), Decimal(count)), name="metric"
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
        mean = sum(values, ZERO) / Decimal(len(values))
        squared_deviations = sum(
            ((value - mean) * (value - mean) for value in values), ZERO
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
    gross_profit = sum(wins, ZERO)
    gross_loss = sum((-pnl for pnl in losses), ZERO)
    closed_net_pnl = sum(pnls, ZERO)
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
        bucket["win_rate"] = ratio_text(
            Decimal(win_count), Decimal(trade_count)
        )
    if gross_loss == 0:
        unavailable["profit_factor"] = (
            f"{month} 月亏损交易总亏损为 0，盈利因子无定义"
        )
    else:
        bucket["profit_factor"] = ratio_text(gross_profit, gross_loss)
    bucket["unavailable"] = unavailable
    return bucket


@dataclass(frozen=True, slots=True)
class TradeMetrics:
    """平仓统计和按原始平仓顺序保留的月度归属。"""

    values: dict[str, Any]
    unavailable: dict[str, str]
    pnls: list[Decimal]
    exit_month_keys: list[tuple[int, int]]

    def seasonal_buckets(self) -> list[dict[str, Any]]:
        """按退出月份跨年汇总，独立于按实际年月计算的账户收益。"""
        pnls_by_month: dict[int, list[Decimal]] = {
            month: [] for month in range(1, 13)
        }
        for pnl, month_key in zip(self.pnls, self.exit_month_keys, strict=True):
            pnls_by_month[month_key[1]].append(pnl)
        return [
            _seasonal_month_bucket(month, pnls_by_month[month])
            for month in range(1, 13)
        ]


def build_trade_metrics(trades: Sequence[Mapping[str, Any]]) -> TradeMetrics:
    """校验逐笔平仓记录，计算盈亏、离群与持有期统计。"""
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

    closed_net_pnl = sum(pnls, ZERO)
    gross_profit = sum((entry[0] for entry in wins), ZERO)
    gross_loss = sum((-entry[0] for entry in losses), ZERO)
    max_single_win = max((entry[0] for entry in wins), default=None)
    max_single_loss = min((entry[0] for entry in losses), default=None)

    kept_win_values, win_outliers_excluded = _exclude_outliers(
        [entry[0] for entry in wins]
    )
    kept_loss_values, loss_outliers_excluded = _exclude_outliers(
        [-entry[0] for entry in losses]
    )
    gross_profit_ex_outliers = sum(kept_win_values, ZERO)
    gross_loss_ex_outliers = sum(kept_loss_values, ZERO)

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
        metrics["win_rate"] = ratio_text(
            Decimal(win_count), Decimal(trade_count)
        )

    if gross_loss == 0:
        metrics["profit_factor"] = None
        unavailable["profit_factor"] = "亏损交易总亏损为 0，盈利因子无定义"
    else:
        metrics["profit_factor"] = ratio_text(gross_profit, gross_loss)

    if gross_loss_ex_outliers == 0:
        metrics["profit_factor_ex_outliers"] = None
        unavailable["profit_factor_ex_outliers"] = (
            "剔除离群后亏损交易总亏损为 0，盈利因子无定义"
        )
    else:
        metrics["profit_factor_ex_outliers"] = ratio_text(
            gross_profit_ex_outliers, gross_loss_ex_outliers
        )

    if trade_count == 0:
        metrics["avg_trade_pnl"] = None
        unavailable["avg_trade_pnl"] = "没有平仓交易，平均每笔盈亏无定义"
    else:
        metrics["avg_trade_pnl"] = ratio_text(
            closed_net_pnl, Decimal(trade_count)
        )

    if win_count == 0:
        metrics["avg_win"] = None
        unavailable["avg_win"] = "没有盈利交易，平均盈利无定义"
    else:
        metrics["avg_win"] = ratio_text(
            gross_profit, Decimal(win_count)
        )

    if loss_count == 0:
        metrics["avg_loss"] = None
        unavailable["avg_loss"] = "没有亏损交易，平均亏损无定义"
    else:
        metrics["avg_loss"] = ratio_text(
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
        metrics["payoff_ratio"] = ratio_text(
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
        metrics["max_single_win_to_gross_profit"] = ratio_text(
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
        metrics["max_single_loss_to_gross_loss"] = ratio_text(
            max_single_loss_abs, gross_loss
        )
        metrics["closed_net_pnl_to_max_single_loss"] = ratio_text(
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
    return TradeMetrics(metrics, unavailable, pnls, exit_month_keys)
