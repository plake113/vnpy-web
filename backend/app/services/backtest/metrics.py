"""指标容器与已平仓交易统计（issue #52、#53、#54）。

统一口径契约：``metrics.json`` 的指标内容只从结果包中已落盘的记录派生——
本模块接收与 ``trades.jsonl`` 文件行一致的 JSON 记录字典（十进制字段为规范字符串），
不访问行情库、数据库、引擎内存中的对象，也不修改原始账本。每个指标要么给出值，
要么保持 ``null`` 并在 ``unavailable`` 中记录原因；单位约定、每指标单位、取整规则、
说明与不适用/未执行项集中在同一文件顶层，供后续 A–E 组指标按同一契约扩展。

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

盈亏分类严格按 ``realized_pnl`` 与 0 比较：>0 盈利、<0 亏损、=0 保本。
``closed_net_pnl`` 是已平仓交易口径，与账户口径的 ``nav_total_pnl`` 分开命名，
不得互相替代。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation, localcontext
from types import MappingProxyType
from typing import Any

from app.domain.backtest import exchange_local_month
from app.domain.symbols import parse_instrument_key
from app.services.backtest.encoding import canonical_decimal

__all__ = [
    "AVG_TRADE_PNL_NOTE",
    "METRIC_DECIMAL_PLACES",
    "METRIC_INAPPLICABLE",
    "METRIC_NOTES",
    "METRIC_ROUNDING_MODE",
    "METRIC_UNITS",
    "METRIC_UNIT_CONVENTIONS",
    "OUTLIER_NOTE",
    "OUTLIER_SIGMA",
    "SEASONAL_CALENDAR_MONTH_BUCKETS_KEY",
    "SEASONAL_CALENDAR_MONTH_BUCKET_UNITS",
    "SEASONAL_CALENDAR_MONTH_BUCKET_UNITS_KEY",
    "SEASONAL_CALENDAR_MONTH_BUCKETS_NOTE",
    "build_metrics_content",
]

#: 非整除派生值与比率的统一小数位与取整方式。
METRIC_DECIMAL_PLACES = 10
METRIC_ROUNDING_MODE = "ROUND_HALF_UP"

_QUANTUM = Decimal(1).scaleb(-METRIC_DECIMAL_PLACES)
_ZERO = Decimal("0")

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
        "calendar_days": "自然日数：规范十进制字符串（均值可为小数）",
        "sigma": "标准差倍数：JSON 整数",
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

#: 指标随附说明（平均每笔盈亏、去离群与月历季节桶口径）。
METRIC_NOTES: Mapping[str, str] = MappingProxyType(
    {
        "avg_trade_pnl": AVG_TRADE_PNL_NOTE,
        "outlier_sigma": OUTLIER_NOTE,
        SEASONAL_CALENDAR_MONTH_BUCKETS_KEY: SEASONAL_CALENDAR_MONTH_BUCKETS_NOTE,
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


def _read_exit_month(record: object, *, index: int) -> int:
    """读取并校验交易记录的出场会话所在交易所本地日历月（1–12）。

    ``exit_time`` 必须是带时区偏移的 ISO 8601 时间；``instrument_key`` 决定交易所
    时区，月界按交易所本地日历月而非 UTC 判断（#35、#54）。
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
    _, month = exchange_local_month(exit_time, exchange)
    return month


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


def build_metrics_content(
    *,
    trades: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """从落盘交易记录内容派生 ``metrics.json`` 除 schema/公式版本外的全部字段。

    ``trades`` 必须是与 ``trades.jsonl`` 行结构一致的记录字典序列，顺序即落盘
    平仓顺序；这里读取 ``realized_pnl``（并校验可选的 ``outcome`` 与符号一致）、
    ``holding_sessions``、``holding_calendar_days``、``instrument_key`` 与
    ``exit_time``（用于按出场会话交易所本地日历月分桶），不接收领域对象、不访问
    行情库或数据库。

    :raises ValueError: 记录不是对象、``realized_pnl`` 不是合法有限十进制字符串、
        ``outcome`` 与 ``realized_pnl`` 符号矛盾、持仓跨度不是非负整数，或
        ``instrument_key`` / ``exit_time`` 缺失或非法
    """
    entries: list[_HoldingEntry] = []
    pnls: list[Decimal] = []
    exit_months: list[int] = []
    for index, record in enumerate(trades, start=1):
        pnl = _read_realized_pnl(record, index=index)
        sessions = _read_holding(
            record, index=index, key="holding_sessions"
        )
        calendar_days = _read_holding(
            record, index=index, key="holding_calendar_days"
        )
        exit_months.append(_read_exit_month(record, index=index))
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

    pnls_by_month: dict[int, list[Decimal]] = {
        month: [] for month in range(1, 13)
    }
    for pnl, month in zip(pnls, exit_months, strict=True):
        pnls_by_month[month].append(pnl)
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
    }
