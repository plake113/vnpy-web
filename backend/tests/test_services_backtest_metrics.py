"""指标容器、已平仓交易统计与账户收益指标测试（issue #52–#59）。

验证 ``metrics.json`` 的统一口径契约、A 组 / 基础交易指标、C 组利润来源
（集中度、连续盈亏、持仓周期、月历季节桶与去离群辅助）以及 B 组账户收益、
复利年化、实际月度序列与双曲线回撤/补偿比率：

- 指标只读取已落盘的 ``trades.jsonl`` 与 ``daily.jsonl`` 记录形态（记录字典，
  十进制为规范字符串），仅统计平仓交易；盈利/亏损/保本按净盈亏与 0 比较分类，
  保本计入总笔数；
- 文件内容包含口径/公式版本之外的版本、单位约定、取整规则、每指标单位、说明、
  不适用/未执行项；每个指标要么有值，要么为 ``null`` 且在同文件 ``unavailable``
  中给出原因，不出现 NaN / Infinity 或把无定义值冒充 0；
- 手算覆盖多笔混合、无交易、全保本、全部盈利（总亏损为 0）、全部亏损、
  非整除比率与输入校验；``avg_trade_pnl`` 带固定说明，``closed_net_pnl`` 与
  账户口径 ``nav_total_pnl`` 分开命名；
- 集中度比率以对应最大单笔为分子、总盈利/总亏损/最大单亏绝对值为分母；
  连续盈利/亏损按落盘平仓顺序统计且被保本交易中断；持仓跨度直接聚合落盘
  ``holding_sessions`` 与 ``holding_calendar_days``，分全部/盈利/亏损求均值；
- 月历季节桶按出场会话所在交易所本地日历月跨年聚合，与实际逐月收益序列分开
  命名；去离群对盈利组和亏损绝对值组各自按 ddof=1 的均值+3×样本标准差严格
  大于阈值剔除，原始总盈利/总亏损/盈利因子保留为主；
- 账户收益、复利年化（365 天复利、首末快照实际自然日间隔）、不足一年短样本
  标记、按交易所本地日历月聚合的实际逐月序列（首月前值 initial_capital）、
  月收益几何平均（ddof=1 标准差、月化波动比）及其无定义原因；
- 日度分布按日终盯市 nav 变化统计上涨/下跌/保白日、获利日占比与最大单日
  增值/减值的金额、日收益率和日期（并列取最早，日终口径而非盘中）；
- 仓位与时间按逐日收盘快照统计交易日/持仓日/持仓时间占比、最长连续空仓段
  （含首尾并记起止会话）、按收盘市值敞口计算且逐日排除 nav≤0 的平均仓位、
  最大总敞口金额、最大持仓数量（单标的合计口径）与最低净值。
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

import pytest

from app.services.backtest.metrics import (
    AVERAGE_EXPOSURE_NOTE,
    AVG_TRADE_PNL_NOTE,
    CAGR_NOTE,
    DAILY_DISTRIBUTION_NOTE,
    DRAWDOWN_DETAIL_UNITS,
    DRAWDOWN_DETAIL_UNITS_KEY,
    DRAWDOWN_DETAILS_KEY,
    DRAWDOWN_DETAILS_NOTE,
    DRAWDOWN_RATIOS_NOTE,
    MAX_HOLDING_QUANTITY_NOTE,
    METRIC_DECIMAL_PLACES,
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
    POSITION_TIME_NOTE,
    SEASONAL_CALENDAR_MONTH_BUCKET_UNITS,
    SEASONAL_CALENDAR_MONTH_BUCKET_UNITS_KEY,
    SEASONAL_CALENDAR_MONTH_BUCKETS_KEY,
    SEASONAL_CALENDAR_MONTH_BUCKETS_NOTE,
    SHARPE_NOTE,
    SHORT_SAMPLE_KEY,
    SHORT_SAMPLE_THRESHOLD_DAYS,
    SORTINO_NOTE,
    ULCER_NOTE,
    build_metrics_content,
)


def _outcome_for(pnl: str) -> str:
    value = Decimal(pnl)
    if value > 0:
        return "WIN"
    if value < 0:
        return "LOSS"
    return "BREAKEVEN"


def _records(
    pnls: list[str],
    *,
    holding_sessions: list[int] | None = None,
    holding_calendar_days: list[int] | None = None,
    exit_times: list[str] | None = None,
    instrument_keys: list[str] | None = None,
) -> list[dict[str, Any]]:
    """构造与 ``trades.jsonl`` 行一致的记录字典（只保留指标所需字段）。"""
    if holding_sessions is None:
        holding_sessions = [0] * len(pnls)
    if holding_calendar_days is None:
        holding_calendar_days = [0] * len(pnls)
    if exit_times is None:
        exit_times = ["2024-01-15T07:00:00+00:00"] * len(pnls)
    if instrument_keys is None:
        instrument_keys = ["600000.XSHG"] * len(pnls)
    assert len(holding_sessions) == len(pnls)
    assert len(holding_calendar_days) == len(pnls)
    assert len(exit_times) == len(pnls)
    assert len(instrument_keys) == len(pnls)
    return [
        {
            "schema": "backtest.trade",
            "schema_version": 1,
            "lot_id": index,
            "instrument_key": instrument_keys[index - 1],
            "realized_pnl": pnl,
            "outcome": _outcome_for(pnl),
            "holding_sessions": holding_sessions[index - 1],
            "holding_calendar_days": holding_calendar_days[index - 1],
            "exit_time": exit_times[index - 1],
        }
        for index, pnl in enumerate(pnls, start=1)
    ]


def _assert_null_with_reason(content: dict[str, Any], key: str) -> None:
    assert content["metrics"][key] is None
    reason = content["unavailable"][key]
    assert isinstance(reason, str)
    assert reason.strip()


def _daily(
    navs: list[str] | None = None,
    *,
    realized_equities: list[str] | None = None,
    as_ofs: list[str] | None = None,
    initial_capital: str = "1000",
    position_qtys: list[int] | None = None,
    gross_exposures: list[str] | None = None,
) -> list[dict[str, Any]]:
    """构造与 ``daily.jsonl`` 行一致的逐日快照记录（只保留指标所需字段）。"""
    if navs is None:
        navs = [initial_capital]
    if realized_equities is None:
        realized_equities = list(navs)
    if as_ofs is None:
        as_ofs = ["2024-01-31T07:00:00+00:00" for _ in navs]
    if position_qtys is None:
        position_qtys = [0] * len(navs)
    if gross_exposures is None:
        gross_exposures = ["0"] * len(navs)
    assert len(as_ofs) == len(navs)
    assert len(realized_equities) == len(navs)
    assert len(position_qtys) == len(navs)
    assert len(gross_exposures) == len(navs)
    return [
        {
            "schema": "backtest.daily",
            "schema_version": 1,
            "as_of": as_ofs[index],
            "initial_capital": initial_capital,
            "nav": nav,
            "realized_equity": realized_equities[index],
            "position_qty": position_qtys[index],
            "gross_exposure": gross_exposures[index],
        }
        for index, nav in enumerate(navs)
    ]


def _build(
    *,
    trades: list[dict[str, Any]],
    daily: list[dict[str, Any]] | None = None,
    instrument_key: str = "600000.XSHG",
    risk_free_rate_annual: Decimal = Decimal("0"),
) -> dict[str, Any]:
    """以默认单快照逐日曲线调用真实指标构建入口（交易指标测试专用）。"""
    return build_metrics_content(
        trades=trades,
        daily=_daily() if daily is None else daily,
        instrument_key=instrument_key,
        risk_free_rate_annual=risk_free_rate_annual,
    )


def test_mixed_trades_metrics_match_hand_calculation() -> None:
    content = _build(
        trades=_records(
            ["100", "50", "-30", "-70", "0"],
            holding_sessions=[2, 5, 1, 3, 4],
            holding_calendar_days=[4, 7, 2, 5, 6],
        )
    )

    assert content["metrics"] == {
        "trade_count": 5,
        "win_count": 2,
        "loss_count": 2,
        "breakeven_count": 1,
        "win_rate": "0.4",
        "closed_net_pnl": "50",
        "gross_profit": "150",
        "gross_loss": "100",
        "profit_factor": "1.5",
        "avg_trade_pnl": "10",
        "avg_win": "75",
        "avg_loss": "50",
        "payoff_ratio": "1.5",
        "max_single_win": "100",
        "max_single_loss": "-70",
        "max_single_win_to_gross_profit": "0.6666666667",
        "max_single_loss_to_gross_loss": "0.7",
        "closed_net_pnl_to_max_single_loss": "0.7142857143",
        "max_consecutive_wins": 2,
        "max_consecutive_losses": 2,
        "avg_holding_sessions": "3",
        "avg_win_holding_sessions": "3.5",
        "avg_loss_holding_sessions": "2",
        "avg_holding_calendar_days": "4.8",
        "avg_win_holding_calendar_days": "5.5",
        "avg_loss_holding_calendar_days": "3.5",
        "outlier_sigma": 3,
        "win_outliers_excluded": 0,
        "loss_outliers_excluded": 0,
        "gross_profit_ex_outliers": "150",
        "gross_loss_ex_outliers": "100",
        "profit_factor_ex_outliers": "1.5",
        "nav_total_pnl": "0",
        "nav_total_return": "0",
        "elapsed_days": "0",
        "cagr": None,
        "monthly_geometric_return": "0",
        "monthly_return_std": None,
        "monthly_return_to_std": None,
        "max_asset_drawdown_amount": "0",
        "max_asset_drawdown_pct": "0",
        "max_asset_drawdown_duration_sessions": 0,
        "max_realized_drawdown_amount": "0",
        "max_realized_drawdown_pct": "0",
        "max_realized_drawdown_duration_sessions": 0,
        "recovery_factor": None,
        "nav_pnl_to_max_realized_drawdown": None,
        "cagr_to_max_asset_drawdown": None,
        "risk_free_rate_daily": "0",
        "daily_return_sample_count": 1,
        "sharpe": None,
        "sortino": None,
        "ulcer_index": "0",
        "ulcer_performance_index": None,
        "total_sessions": 1,
        "up_days": 0,
        "down_days": 0,
        "flat_days": 1,
        "up_day_ratio": "0",
        "max_single_day_gain": None,
        "max_single_day_gain_return": None,
        "max_single_day_gain_session": None,
        "max_single_day_loss": None,
        "max_single_day_loss_return": None,
        "max_single_day_loss_session": None,
        "held_sessions": 0,
        "holding_time_ratio": "0",
        "max_flat_sessions": 1,
        "average_exposure_ratio": "0",
        "max_gross_exposure_amount": "0",
        "max_holding_quantity": 0,
        "min_nav": "1000",
    }
    assert set(content["unavailable"]) == {
        "cagr",
        "monthly_return_std",
        "monthly_return_to_std",
        "recovery_factor",
        "nav_pnl_to_max_realized_drawdown",
        "cagr_to_max_asset_drawdown",
        "sharpe",
        "sortino",
        "ulcer_performance_index",
        "max_single_day_gain",
        "max_single_day_gain_return",
        "max_single_day_gain_session",
        "max_single_day_loss",
        "max_single_day_loss_return",
        "max_single_day_loss_session",
    }

    # 文件顶部契约：单位约定、每指标单位、取整规则与说明。
    assert content["units"] == dict(METRIC_UNIT_CONVENTIONS)
    assert content["metric_units"] == dict(METRIC_UNITS)
    for unit_key in (
        "amount",
        "count",
        "price",
        "quantity",
        "return",
        "ratio",
        "sessions",
        "calendar_days",
        "sigma",
    ):
        assert isinstance(content["units"][unit_key], str)
        assert content["units"][unit_key].strip()
    assert "0.05" in content["units"]["return"]
    assert "5%" in content["units"]["return"]
    assert "0.05" in content["units"]["ratio"]
    assert "5%" in content["units"]["ratio"]
    assert content["metric_units"]["trade_count"] == "count"
    assert content["metric_units"]["closed_net_pnl"] == "amount"
    assert content["metric_units"]["win_rate"] == "ratio"
    assert content["metric_units"]["profit_factor"] == "ratio"
    assert content["metric_units"]["payoff_ratio"] == "ratio"
    assert content["metric_units"]["max_single_win_to_gross_profit"] == "ratio"
    assert content["metric_units"]["max_single_loss_to_gross_loss"] == "ratio"
    assert (
        content["metric_units"]["closed_net_pnl_to_max_single_loss"] == "ratio"
    )
    assert content["metric_units"]["max_consecutive_wins"] == "count"
    assert content["metric_units"]["max_consecutive_losses"] == "count"
    assert content["metric_units"]["avg_holding_sessions"] == "sessions"
    assert (
        content["metric_units"]["avg_win_holding_calendar_days"]
        == "calendar_days"
    )
    assert content["metric_units"]["outlier_sigma"] == "sigma"
    assert content["metric_units"]["win_outliers_excluded"] == "count"
    assert content["metric_units"]["gross_profit_ex_outliers"] == "amount"
    assert content["metric_units"]["profit_factor_ex_outliers"] == "ratio"
    assert set(content["metric_units"]) == set(content["metrics"])
    assert content[SEASONAL_CALENDAR_MONTH_BUCKET_UNITS_KEY] == dict(
        SEASONAL_CALENDAR_MONTH_BUCKET_UNITS
    )
    buckets = content[SEASONAL_CALENDAR_MONTH_BUCKETS_KEY]
    assert [bucket["month"] for bucket in buckets] == list(range(1, 13))
    assert set(buckets[0]) == {
        "month",
        "unavailable",
        *SEASONAL_CALENDAR_MONTH_BUCKET_UNITS,
    }
    assert content["rounding"]["mode"] == METRIC_ROUNDING_MODE == "ROUND_HALF_UP"
    assert content["rounding"]["decimal_places"] == METRIC_DECIMAL_PLACES == 10
    assert content["notes"] == {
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
    assert content["metric_units"]["max_asset_drawdown_amount"] == "amount"
    assert content["metric_units"]["max_asset_drawdown_pct"] == "ratio"
    assert (
        content["metric_units"]["max_asset_drawdown_duration_sessions"]
        == "sessions_count"
    )
    assert content["metric_units"]["max_realized_drawdown_amount"] == "amount"
    assert content["metric_units"]["max_realized_drawdown_pct"] == "ratio"
    assert (
        content["metric_units"]["max_realized_drawdown_duration_sessions"]
        == "sessions_count"
    )
    assert content["metric_units"]["recovery_factor"] == "ratio"
    assert (
        content["metric_units"]["nav_pnl_to_max_realized_drawdown"] == "ratio"
    )
    assert content["metric_units"]["cagr_to_max_asset_drawdown"] == "ratio"
    assert content["metric_units"]["risk_free_rate_daily"] == "return"
    assert content["metric_units"]["daily_return_sample_count"] == "count"
    assert content["metric_units"]["sharpe"] == "ratio"
    assert content["metric_units"]["sortino"] == "ratio"
    assert content["metric_units"]["ulcer_index"] == "ratio"
    assert content["metric_units"]["ulcer_performance_index"] == "ratio"
    assert content[DRAWDOWN_DETAIL_UNITS_KEY] == dict(DRAWDOWN_DETAIL_UNITS)
    assert content[POSITION_TIME_DETAIL_UNITS_KEY] == dict(
        POSITION_TIME_DETAIL_UNITS
    )
    position_time = content[POSITION_TIME_DETAILS_KEY]
    assert position_time["max_flat_episode"] == {
        "start_session": "2024-01-31T07:00:00+00:00",
        "end_session": "2024-01-31T07:00:00+00:00",
        "duration_sessions": 1,
    }
    assert position_time["exposure_ratio_excluded_sessions"] == []
    assert position_time["unavailable"] == {}
    for curve in ("asset", "realized_equity"):
        block = content[DRAWDOWN_DETAILS_KEY][curve]
        assert block["max_amount_episode"] is None
        assert block["max_pct_episode"] is None
        assert block["longest_duration_episode"] is None
        assert set(block["unavailable"]) == {
            "max_amount_episode",
            "max_pct_episode",
            "longest_duration_episode",
        }
        assert all(reason.strip() for reason in block["unavailable"].values())
    assert content["metric_units"]["nav_total_pnl"] == "amount"
    assert content["metric_units"]["nav_total_return"] == "return"
    assert content["metric_units"]["cagr"] == "return"
    assert content["metric_units"]["elapsed_days"] == "calendar_days"
    assert content["metric_units"]["monthly_geometric_return"] == "return"
    assert content["metric_units"]["monthly_return_std"] == "ratio"
    assert content["metric_units"]["monthly_return_to_std"] == "ratio"
    assert content[MONTHLY_RETURN_UNITS_KEY] == dict(MONTHLY_RETURN_UNITS)
    monthly = content[MONTHLY_RETURNS_KEY]
    assert len(monthly) == 1
    assert monthly[0] == {
        "month": "2024-01",
        "month_start_nav": "1000",
        "month_end_nav": "1000",
        "previous_nav": "1000",
        "month_return": "0",
        "trade_count": 5,
        "closed_net_pnl": "50",
        "unavailable": {},
    }
    assert content[SHORT_SAMPLE_KEY]["is_short_sample"] is True
    assert content[SHORT_SAMPLE_KEY]["threshold_days"] == (
        SHORT_SAMPLE_THRESHOLD_DAYS
    )
    assert content[SHORT_SAMPLE_KEY]["elapsed_days"] == "0"
    assert content[SHORT_SAMPLE_KEY]["reason"]
    assert AVG_TRADE_PNL_NOTE == (
        "仓位随风险预算与权益变化时不等同固定手数，仅作描述统计"
    )

    # 明确不适用与未执行项，不冒充已验证或已计算。
    inapplicable = {item["name"]: item for item in content["inapplicable"]}
    assert {
        "effective_annualized_return_to_drawdown",
        "intraday_drawdown",
        "intraday_max_favorable_excursion",
        "ulcer_ratio",
        "monte_carlo",
        "out_of_sample",
        "small_capital_live",
        "capacity",
        "always_tradable_real_rules",
    } <= set(inapplicable)
    for item in content["inapplicable"]:
        assert isinstance(item["name"], str) and item["name"].strip()
        assert isinstance(item["reason"], str) and item["reason"].strip()
    for stage in ("monte_carlo", "out_of_sample", "small_capital_live", "capacity"):
        assert inapplicable[stage]["status"] == "not_executed"

    # 可直接作为 JSON 写出，不含 NaN / Infinity。
    encoded = json.dumps(content, ensure_ascii=False, allow_nan=False)
    assert "NaN" not in encoded
    assert "Infinity" not in encoded


def test_no_trades_keeps_counts_and_nulls_ratios_with_reasons() -> None:
    content = _build(trades=[])

    assert content["metrics"]["trade_count"] == 0
    assert content["metrics"]["win_count"] == 0
    assert content["metrics"]["loss_count"] == 0
    assert content["metrics"]["breakeven_count"] == 0
    assert content["metrics"]["closed_net_pnl"] == "0"
    assert content["metrics"]["gross_profit"] == "0"
    assert content["metrics"]["gross_loss"] == "0"
    assert content["metrics"]["max_consecutive_wins"] == 0
    assert content["metrics"]["max_consecutive_losses"] == 0
    assert content["metrics"]["outlier_sigma"] == OUTLIER_SIGMA == 3
    assert content["metrics"]["win_outliers_excluded"] == 0
    assert content["metrics"]["loss_outliers_excluded"] == 0
    assert content["metrics"]["gross_profit_ex_outliers"] == "0"
    assert content["metrics"]["gross_loss_ex_outliers"] == "0"
    for key in (
        "win_rate",
        "profit_factor",
        "avg_trade_pnl",
        "avg_win",
        "avg_loss",
        "payoff_ratio",
        "max_single_win",
        "max_single_loss",
        "max_single_win_to_gross_profit",
        "max_single_loss_to_gross_loss",
        "closed_net_pnl_to_max_single_loss",
        "avg_holding_sessions",
        "avg_win_holding_sessions",
        "avg_loss_holding_sessions",
        "avg_holding_calendar_days",
        "avg_win_holding_calendar_days",
        "avg_loss_holding_calendar_days",
        "profit_factor_ex_outliers",
        "cagr",
        "monthly_return_std",
        "monthly_return_to_std",
        "recovery_factor",
        "nav_pnl_to_max_realized_drawdown",
        "cagr_to_max_asset_drawdown",
        "sharpe",
        "sortino",
        "ulcer_performance_index",
    ):
        _assert_null_with_reason(content, key)
    assert set(content["unavailable"]) == {
        "win_rate",
        "profit_factor",
        "avg_trade_pnl",
        "avg_win",
        "avg_loss",
        "payoff_ratio",
        "max_single_win",
        "max_single_loss",
        "max_single_win_to_gross_profit",
        "max_single_loss_to_gross_loss",
        "closed_net_pnl_to_max_single_loss",
        "avg_holding_sessions",
        "avg_win_holding_sessions",
        "avg_loss_holding_sessions",
        "avg_holding_calendar_days",
        "avg_win_holding_calendar_days",
        "avg_loss_holding_calendar_days",
        "profit_factor_ex_outliers",
        "cagr",
        "monthly_return_std",
        "monthly_return_to_std",
        "recovery_factor",
        "nav_pnl_to_max_realized_drawdown",
        "cagr_to_max_asset_drawdown",
        "sharpe",
        "sortino",
        "ulcer_performance_index",
        "max_single_day_gain",
        "max_single_day_gain_return",
        "max_single_day_gain_session",
        "max_single_day_loss",
        "max_single_day_loss_return",
        "max_single_day_loss_session",
    }
    assert content["metrics"]["nav_total_pnl"] == "0"
    assert content["metrics"]["nav_total_return"] == "0"
    assert content["metrics"]["monthly_geometric_return"] == "0"
    monthly = content[MONTHLY_RETURNS_KEY]
    assert len(monthly) == 1
    assert monthly[0]["trade_count"] == 0
    assert monthly[0]["closed_net_pnl"] == "0"


def test_all_breakeven_trades_count_but_are_not_win_or_loss() -> None:
    content = _build(trades=_records(["0", "0", "0"]))

    assert content["metrics"] == {
        "trade_count": 3,
        "win_count": 0,
        "loss_count": 0,
        "breakeven_count": 3,
        "win_rate": "0",
        "closed_net_pnl": "0",
        "gross_profit": "0",
        "gross_loss": "0",
        "profit_factor": None,
        "avg_trade_pnl": "0",
        "avg_win": None,
        "avg_loss": None,
        "payoff_ratio": None,
        "max_single_win": None,
        "max_single_loss": None,
        "max_single_win_to_gross_profit": None,
        "max_single_loss_to_gross_loss": None,
        "closed_net_pnl_to_max_single_loss": None,
        "max_consecutive_wins": 0,
        "max_consecutive_losses": 0,
        "avg_holding_sessions": "0",
        "avg_win_holding_sessions": None,
        "avg_loss_holding_sessions": None,
        "avg_holding_calendar_days": "0",
        "avg_win_holding_calendar_days": None,
        "avg_loss_holding_calendar_days": None,
        "outlier_sigma": 3,
        "win_outliers_excluded": 0,
        "loss_outliers_excluded": 0,
        "gross_profit_ex_outliers": "0",
        "gross_loss_ex_outliers": "0",
        "profit_factor_ex_outliers": None,
        "nav_total_pnl": "0",
        "nav_total_return": "0",
        "elapsed_days": "0",
        "cagr": None,
        "monthly_geometric_return": "0",
        "monthly_return_std": None,
        "monthly_return_to_std": None,
        "max_asset_drawdown_amount": "0",
        "max_asset_drawdown_pct": "0",
        "max_asset_drawdown_duration_sessions": 0,
        "max_realized_drawdown_amount": "0",
        "max_realized_drawdown_pct": "0",
        "max_realized_drawdown_duration_sessions": 0,
        "recovery_factor": None,
        "nav_pnl_to_max_realized_drawdown": None,
        "cagr_to_max_asset_drawdown": None,
        "risk_free_rate_daily": "0",
        "daily_return_sample_count": 1,
        "sharpe": None,
        "sortino": None,
        "ulcer_index": "0",
        "ulcer_performance_index": None,
        "total_sessions": 1,
        "up_days": 0,
        "down_days": 0,
        "flat_days": 1,
        "up_day_ratio": "0",
        "max_single_day_gain": None,
        "max_single_day_gain_return": None,
        "max_single_day_gain_session": None,
        "max_single_day_loss": None,
        "max_single_day_loss_return": None,
        "max_single_day_loss_session": None,
        "held_sessions": 0,
        "holding_time_ratio": "0",
        "max_flat_sessions": 1,
        "average_exposure_ratio": "0",
        "max_gross_exposure_amount": "0",
        "max_holding_quantity": 0,
        "min_nav": "1000",
    }
    assert content["unavailable"]["profit_factor"]
    assert content["unavailable"]["avg_win"]
    assert content["unavailable"]["avg_loss"]
    assert content["unavailable"]["payoff_ratio"]
    assert content["unavailable"]["max_single_win"]
    assert content["unavailable"]["max_single_loss"]
    assert content["unavailable"]["profit_factor_ex_outliers"]
    for key in (
        "max_single_win_to_gross_profit",
        "max_single_loss_to_gross_loss",
        "closed_net_pnl_to_max_single_loss",
        "avg_win_holding_sessions",
        "avg_loss_holding_sessions",
        "avg_win_holding_calendar_days",
        "avg_loss_holding_calendar_days",
    ):
        assert content["unavailable"][key]
    # 胜率 0 是定义明确的值，不是 null。
    assert "win_rate" not in content["unavailable"]


def test_wins_only_profit_factor_undefined_when_gross_loss_is_zero() -> None:
    content = _build(trades=_records(["100", "200"]))

    assert content["metrics"]["trade_count"] == 2
    assert content["metrics"]["win_count"] == 2
    assert content["metrics"]["loss_count"] == 0
    assert content["metrics"]["breakeven_count"] == 0
    assert content["metrics"]["win_rate"] == "1"
    assert content["metrics"]["closed_net_pnl"] == "300"
    assert content["metrics"]["gross_profit"] == "300"
    assert content["metrics"]["gross_loss"] == "0"
    assert content["metrics"]["avg_trade_pnl"] == "150"
    assert content["metrics"]["avg_win"] == "150"
    assert content["metrics"]["max_single_win"] == "200"
    assert content["metrics"]["max_single_win_to_gross_profit"] == (
        "0.6666666667"
    )
    assert content["metrics"]["max_consecutive_wins"] == 2
    assert content["metrics"]["max_consecutive_losses"] == 0
    assert content["metrics"]["avg_holding_sessions"] == "0"
    assert content["metrics"]["avg_win_holding_sessions"] == "0"
    assert content["metrics"]["avg_win_holding_calendar_days"] == "0"
    assert content["metrics"]["outlier_sigma"] == 3
    assert content["metrics"]["win_outliers_excluded"] == 0
    assert content["metrics"]["loss_outliers_excluded"] == 0
    assert content["metrics"]["gross_profit_ex_outliers"] == "300"
    assert content["metrics"]["gross_loss_ex_outliers"] == "0"
    for key in (
        "profit_factor",
        "avg_loss",
        "payoff_ratio",
        "max_single_loss",
        "max_single_loss_to_gross_loss",
        "closed_net_pnl_to_max_single_loss",
        "avg_loss_holding_sessions",
        "avg_loss_holding_calendar_days",
        "profit_factor_ex_outliers",
    ):
        _assert_null_with_reason(content, key)
    assert "0" in content["unavailable"]["profit_factor"]
    assert "亏损" in content["unavailable"]["profit_factor"]


def test_losses_only_has_defined_zero_profit_factor_and_signed_max_loss() -> None:
    content = _build(trades=_records(["-100", "-50"]))

    assert content["metrics"]["trade_count"] == 2
    assert content["metrics"]["win_count"] == 0
    assert content["metrics"]["loss_count"] == 2
    assert content["metrics"]["breakeven_count"] == 0
    assert content["metrics"]["win_rate"] == "0"
    assert content["metrics"]["closed_net_pnl"] == "-150"
    assert content["metrics"]["gross_profit"] == "0"
    assert content["metrics"]["gross_loss"] == "150"
    # 总盈利为 0、总亏损为正时盈利因子是定义明确的 0，不是 null。
    assert content["metrics"]["profit_factor"] == "0"
    assert "profit_factor" not in content["unavailable"]
    assert content["metrics"]["avg_trade_pnl"] == "-75"
    assert content["metrics"]["avg_loss"] == "75"
    assert content["metrics"]["max_single_loss"] == "-100"
    assert content["metrics"]["max_single_loss_to_gross_loss"] == (
        "0.6666666667"
    )
    assert content["metrics"]["closed_net_pnl_to_max_single_loss"] == "-1.5"
    assert content["metrics"]["max_consecutive_wins"] == 0
    assert content["metrics"]["max_consecutive_losses"] == 2
    assert content["metrics"]["avg_holding_sessions"] == "0"
    assert content["metrics"]["avg_loss_holding_sessions"] == "0"
    assert content["metrics"]["avg_loss_holding_calendar_days"] == "0"
    assert content["metrics"]["outlier_sigma"] == 3
    assert content["metrics"]["win_outliers_excluded"] == 0
    assert content["metrics"]["loss_outliers_excluded"] == 0
    assert content["metrics"]["gross_profit_ex_outliers"] == "0"
    assert content["metrics"]["gross_loss_ex_outliers"] == "150"
    assert content["metrics"]["profit_factor_ex_outliers"] == "0"
    for key in (
        "avg_win",
        "payoff_ratio",
        "max_single_win",
        "max_single_win_to_gross_profit",
        "avg_win_holding_sessions",
        "avg_win_holding_calendar_days",
    ):
        _assert_null_with_reason(content, key)


def test_non_terminating_ratios_use_fixed_decimal_places_and_rounding() -> None:
    content = _build(trades=_records(["100", "0", "0"]))

    assert content["metrics"]["win_rate"] == "0.3333333333"
    assert content["metrics"]["avg_trade_pnl"] == "33.3333333333"
    assert content["metrics"]["closed_net_pnl"] == "100"


def test_breakeven_trade_interrupts_both_consecutive_streaks() -> None:
    content = _build(
        trades=_records(["10", "20", "0", "30", "-5", "-10", "0", "-20"])
    )

    # 盈利序列：2 连盈 → 保本中断 → 1 笔 → 亏损中断；亏损序列同理。
    assert content["metrics"]["win_count"] == 3
    assert content["metrics"]["loss_count"] == 3
    assert content["metrics"]["max_consecutive_wins"] == 2
    assert content["metrics"]["max_consecutive_losses"] == 2
    assert "max_consecutive_wins" not in content["unavailable"]
    assert "max_consecutive_losses" not in content["unavailable"]


def test_consecutive_streaks_follow_record_order() -> None:
    separated = _build(trades=_records(["10", "-5", "10"]))
    adjacent = _build(trades=_records(["10", "10", "-5"]))

    assert separated["metrics"]["max_consecutive_wins"] == 1
    assert separated["metrics"]["max_consecutive_losses"] == 1
    assert adjacent["metrics"]["max_consecutive_wins"] == 2
    assert adjacent["metrics"]["max_consecutive_losses"] == 1


def test_holding_averages_use_recorded_spans_and_round_means() -> None:
    content = _build(
        trades=_records(
            ["10", "-20", "0"],
            holding_sessions=[0, 1, 1],
            holding_calendar_days=[0, 0, 1],
        )
    )

    assert content["metrics"]["avg_holding_sessions"] == "0.6666666667"
    assert content["metrics"]["avg_win_holding_sessions"] == "0"
    assert content["metrics"]["avg_loss_holding_sessions"] == "1"
    assert content["metrics"]["avg_holding_calendar_days"] == "0.3333333333"
    assert content["metrics"]["avg_win_holding_calendar_days"] == "0"
    assert content["metrics"]["avg_loss_holding_calendar_days"] == "0"


def test_metrics_content_rejects_inconsistent_or_invalid_trade_records() -> None:
    with pytest.raises(ValueError, match="outcome"):
        _build(
            trades=[
                {
                    "realized_pnl": "10",
                    "outcome": "LOSS",
                }
            ]
        )
    with pytest.raises(ValueError, match="realized_pnl"):
        _build(trades=[{"realized_pnl": "abc", "outcome": "WIN"}])
    with pytest.raises(ValueError, match="realized_pnl"):
        _build(trades=[{"realized_pnl": 10, "outcome": "WIN"}])
    with pytest.raises(ValueError, match="有限"):
        _build(trades=[{"realized_pnl": "NaN"}])
    with pytest.raises(ValueError, match="对象"):
        _build(trades=["not-a-mapping"])  # type: ignore[list-item]

    valid = {
        "instrument_key": "600000.XSHG",
        "realized_pnl": "10",
        "outcome": "WIN",
        "holding_sessions": 1,
        "holding_calendar_days": 2,
        "exit_time": "2024-01-15T07:00:00+00:00",
    }
    with pytest.raises(ValueError, match="holding_sessions"):
        _build(
            trades=[
                {
                    key: value
                    for key, value in valid.items()
                    if key != "holding_sessions"
                }
            ]
        )
    with pytest.raises(ValueError, match="holding_calendar_days"):
        _build(
            trades=[
                {
                    key: value
                    for key, value in valid.items()
                    if key != "holding_calendar_days"
                }
            ]
        )
    for key, bad_value in (
        ("holding_sessions", -1),
        ("holding_sessions", True),
        ("holding_sessions", "1"),
        ("holding_calendar_days", -1),
        ("holding_calendar_days", 1.5),
    ):
        records = [dict(valid)]
        records[0][key] = bad_value
        with pytest.raises(ValueError, match=key):
            _build(trades=records)


# ------------------------------------------------------------------ 月历季节桶（#54）


def test_seasonal_month_buckets_group_by_exit_exchange_local_month_across_years() -> None:
    content = _build(
        trades=_records(
            ["100", "-40", "0", "-10", "25"],
            exit_times=[
                "2023-03-10T07:00:00+00:00",
                "2024-03-20T07:00:00+00:00",
                "2024-01-05T07:00:00+00:00",
                # UTC 已是 2 月 1 日 01:00，但纽约本地仍是 1 月 31 日晚上。
                "2024-02-01T01:00:00+00:00",
                # UTC 仍是 1 月 31 日，但上海本地已是 2 月 1 日 00:30。
                "2024-01-31T16:30:00+00:00",
            ],
            instrument_keys=[
                "600000.XSHG",
                "600000.XSHG",
                "600000.XSHG",
                "SPY.ARCX",
                "600000.XSHG",
            ],
        )
    )

    buckets = content[SEASONAL_CALENDAR_MONTH_BUCKETS_KEY]
    assert [bucket["month"] for bucket in buckets] == list(range(1, 13))

    march = buckets[2]
    assert march == {
        "month": 3,
        "trade_count": 2,
        "win_count": 1,
        "loss_count": 1,
        "breakeven_count": 0,
        "win_rate": "0.5",
        "gross_profit": "100",
        "gross_loss": "40",
        "profit_factor": "2.5",
        "closed_net_pnl": "60",
        "unavailable": {},
    }

    # 1 月聚合的是：跨年 2024-01 的保本单 + 纽约本地 1 月的亏损单；
    # 不按入场时间或 UTC 月分桶。
    january = buckets[0]
    assert january["trade_count"] == 2
    assert january["win_count"] == 0
    assert january["loss_count"] == 1
    assert january["breakeven_count"] == 1
    assert january["win_rate"] == "0"
    assert january["gross_profit"] == "0"
    assert january["gross_loss"] == "10"
    assert january["profit_factor"] == "0"
    assert january["closed_net_pnl"] == "-10"
    assert january["unavailable"] == {}

    # 上海本地 2 月的唯一一笔盈利单：总亏损为 0 时盈利因子 null 且给原因。
    february = buckets[1]
    assert february["trade_count"] == 1
    assert february["win_count"] == 1
    assert february["loss_count"] == 0
    assert february["breakeven_count"] == 0
    assert february["win_rate"] == "1"
    assert february["gross_profit"] == "25"
    assert february["gross_loss"] == "0"
    assert february["profit_factor"] is None
    assert "2 月" in february["unavailable"]["profit_factor"]
    assert "亏损" in february["unavailable"]["profit_factor"]
    assert february["closed_net_pnl"] == "25"

    for empty_month in range(4, 13):
        empty = buckets[empty_month - 1]
        assert empty["trade_count"] == 0
        assert empty["win_count"] == 0
        assert empty["loss_count"] == 0
        assert empty["breakeven_count"] == 0
        assert empty["win_rate"] is None
        assert empty["profit_factor"] is None
        assert empty["gross_profit"] == "0"
        assert empty["gross_loss"] == "0"
        assert empty["closed_net_pnl"] == "0"
        assert set(empty["unavailable"]) == {"win_rate", "profit_factor"}
        assert empty["unavailable"]["win_rate"]


def test_empty_trades_still_produce_twelve_empty_seasonal_buckets() -> None:
    content = _build(trades=[])

    buckets = content[SEASONAL_CALENDAR_MONTH_BUCKETS_KEY]
    assert len(buckets) == 12
    assert [bucket["month"] for bucket in buckets] == list(range(1, 13))
    for bucket in buckets:
        assert bucket["trade_count"] == 0
        assert bucket["win_rate"] is None
        assert bucket["profit_factor"] is None
        assert set(bucket["unavailable"]) == {"win_rate", "profit_factor"}


# ------------------------------------------------------------------ 去离群辅助（#54）


def test_outlier_exclusion_is_strictly_greater_than_mean_plus_three_sample_std() -> None:
    # 11 笔盈利：8×99 + 2×98 + 112。样本均值 100，样本标准差(ddof=1) 4，
    # 阈值 = 100 + 3×4 = 112；等于阈值的 112 不得剔除。
    equality_values = ["99"] * 8 + ["98"] * 2 + ["112"]
    equality = _build(trades=_records(equality_values))
    assert equality["metrics"]["win_outliers_excluded"] == 0
    assert equality["metrics"]["gross_profit"] == "1100"
    assert equality["metrics"]["gross_profit_ex_outliers"] == "1100"
    assert equality["metrics"]["profit_factor_ex_outliers"] is None
    assert "离群" in equality["unavailable"]["profit_factor_ex_outliers"]

    # 把 112 换成 200：样本均值 108，样本标准差约 30.52，阈值约 199.55，
    # 200 严格大于阈值而被剔除；原始总值保持不变。
    above_values = ["99"] * 8 + ["98"] * 2 + ["200"]
    above = _build(trades=_records(above_values))
    assert above["metrics"]["win_outliers_excluded"] == 1
    assert above["metrics"]["gross_profit"] == "1188"
    assert above["metrics"]["gross_profit_ex_outliers"] == "988"
    assert above["metrics"]["loss_outliers_excluded"] == 0
    assert above["metrics"]["gross_loss"] == "0"
    assert above["metrics"]["gross_loss_ex_outliers"] == "0"
    assert above["metrics"]["profit_factor_ex_outliers"] is None
    assert above["unavailable"]["profit_factor_ex_outliers"]


def test_outlier_groups_are_independent_and_losses_use_absolute_values() -> None:
    pnls = ["100", "100"] + ["-99"] * 8 + ["-98"] * 2 + ["-200"]
    content = _build(trades=_records(pnls))

    assert content["metrics"]["win_count"] == 2
    assert content["metrics"]["loss_count"] == 11
    assert content["metrics"]["win_outliers_excluded"] == 0
    assert content["metrics"]["loss_outliers_excluded"] == 1
    assert content["metrics"]["gross_profit"] == "200"
    assert content["metrics"]["gross_profit_ex_outliers"] == "200"
    assert content["metrics"]["gross_loss"] == "1188"
    assert content["metrics"]["gross_loss_ex_outliers"] == "988"
    assert content["metrics"]["profit_factor"] == "0.1683501684"
    assert content["metrics"]["profit_factor_ex_outliers"] == "0.2024291498"


def test_outlier_exclusion_skips_groups_with_fewer_than_two_trades_or_zero_std() -> None:
    single_each = _build(trades=_records(["1000000", "-1"]))
    assert single_each["metrics"]["win_outliers_excluded"] == 0
    assert single_each["metrics"]["loss_outliers_excluded"] == 0
    assert single_each["metrics"]["gross_profit_ex_outliers"] == "1000000"
    assert single_each["metrics"]["gross_loss_ex_outliers"] == "1"
    assert single_each["metrics"]["profit_factor_ex_outliers"] == "1000000"

    zero_std = _build(
        trades=_records(["50", "50", "50", "-50", "-50"])
    )
    assert zero_std["metrics"]["win_outliers_excluded"] == 0
    assert zero_std["metrics"]["loss_outliers_excluded"] == 0
    assert zero_std["metrics"]["gross_profit_ex_outliers"] == "150"
    assert zero_std["metrics"]["gross_loss_ex_outliers"] == "100"
    assert zero_std["metrics"]["profit_factor_ex_outliers"] == "1.5"


def test_metrics_content_rejects_invalid_seasonal_bucket_record_fields() -> None:
    valid = {
        "instrument_key": "600000.XSHG",
        "realized_pnl": "10",
        "outcome": "WIN",
        "holding_sessions": 1,
        "holding_calendar_days": 2,
        "exit_time": "2024-01-15T07:00:00+00:00",
    }
    for missing_key in ("instrument_key", "exit_time"):
        record = {
            key: value for key, value in valid.items() if key != missing_key
        }
        with pytest.raises(ValueError, match=missing_key):
            _build(trades=[record])
    for bad_instrument in ("600000", "600000.NOPE", 123):
        record = dict(valid)
        record["instrument_key"] = bad_instrument
        with pytest.raises(ValueError, match="instrument_key"):
            _build(trades=[record])
    for bad_time in ("not-a-time", "2024-01-15T07:00:00", 123):
        record = dict(valid)
        record["exit_time"] = bad_time
        with pytest.raises(ValueError, match="exit_time"):
            _build(trades=[record])


# ---------------------------------------------- 账户收益、复利年化与实际月度（#55）


def test_account_returns_cagr_and_monthly_sequence_hand_calculated() -> None:
    daily = _daily(
        ["1020", "1200", "1050", "1080"],
        as_ofs=[
            "2024-01-02T07:00:00+00:00",
            "2024-01-31T07:00:00+00:00",
            "2024-02-15T07:00:00+00:00",
            "2024-02-29T07:00:00+00:00",
        ],
        initial_capital="1000",
    )
    trades = _records(
        ["100", "-40"],
        exit_times=[
            "2024-01-31T07:00:00+00:00",
            "2024-02-29T07:00:00+00:00",
        ],
    )
    content = build_metrics_content(
        trades=trades,
        daily=daily,
        instrument_key="600000.XSHG",
        risk_free_rate_annual=Decimal("0"),
    )

    metrics = content["metrics"]
    # 账户盯市口径与已平仓交易口径分开命名、分开计算。
    assert metrics["nav_total_pnl"] == "80"
    assert metrics["nav_total_return"] == "0.08"
    assert metrics["closed_net_pnl"] == "60"
    # 首末快照 2024-01-02 07:00 → 2024-02-29 07:00 = 58 个自然日。
    assert metrics["elapsed_days"] == "58"
    assert metrics["cagr"] == "0.4329049414"
    assert "cagr" not in content["unavailable"]
    assert content[SHORT_SAMPLE_KEY]["is_short_sample"] is True
    assert content[SHORT_SAMPLE_KEY]["elapsed_days"] == "58"
    assert content[SHORT_SAMPLE_KEY]["reason"]

    months = content[MONTHLY_RETURNS_KEY]
    assert [entry["month"] for entry in months] == ["2024-01", "2024-02"]
    assert months[0] == {
        "month": "2024-01",
        "month_start_nav": "1020",
        "month_end_nav": "1200",
        "previous_nav": "1000",
        "month_return": "0.2",
        "trade_count": 1,
        "closed_net_pnl": "100",
        "unavailable": {},
    }
    assert months[1] == {
        "month": "2024-02",
        "month_start_nav": "1050",
        "month_end_nav": "1080",
        "previous_nav": "1200",
        "month_return": "-0.1",
        "trade_count": 1,
        "closed_net_pnl": "-40",
        "unavailable": {},
    }
    # 几何月化 = sqrt(1.2 × 0.9) − 1，不是年化 ÷ 12。
    assert metrics["monthly_geometric_return"] == "0.0392304845"
    # ddof=1 样本标准差：均值 0.05，偏差 ±0.15，方差 0.045。
    assert metrics["monthly_return_std"] == "0.2121320344"
    assert metrics["monthly_return_to_std"] == "0.1849342777"
    assert content["unavailable"] == {}


def test_cagr_uses_365_day_compound_over_exact_elapsed_days() -> None:
    daily = _daily(
        ["1000", "1100"],
        as_ofs=[
            "2024-01-01T00:00:00+00:00",
            "2024-12-31T00:00:00+00:00",
        ],
        initial_capital="1000",
    )
    content = build_metrics_content(
        trades=[],
        daily=daily,
        instrument_key="600000.XSHG",
        risk_free_rate_annual=Decimal("0"),
    )

    assert content["metrics"]["elapsed_days"] == "365"
    # (1100/1000)^(365/365) − 1 = 0.1，不用单利或净利润÷天数。
    assert content["metrics"]["cagr"] == "0.1"
    assert content["metrics"]["nav_total_pnl"] == "100"
    assert content["metrics"]["nav_total_return"] == "0.1"
    assert "cagr" not in content["unavailable"]
    assert content[SHORT_SAMPLE_KEY]["is_short_sample"] is False
    assert "365" in content[SHORT_SAMPLE_KEY]["reason"]


def test_cagr_and_monthly_undefined_cases_keep_null_with_reasons() -> None:
    # 单快照：首末时间间隔为 0，cagr 无定义；只有一个实际月份，月标准差无定义。
    single = build_metrics_content(
        trades=[],
        daily=_daily(["1200"], initial_capital="1000"),
        instrument_key="600000.XSHG",
        risk_free_rate_annual=Decimal("0"),
    )
    assert single["metrics"]["elapsed_days"] == "0"
    _assert_null_with_reason(single, "cagr")
    assert "间隔" in single["unavailable"]["cagr"]
    assert single["metrics"]["nav_total_pnl"] == "200"
    assert single["metrics"]["nav_total_return"] == "0.2"
    assert single["metrics"]["monthly_geometric_return"] == "0.2"
    _assert_null_with_reason(single, "monthly_return_std")
    assert "不足 2" in single["unavailable"]["monthly_return_std"]
    _assert_null_with_reason(single, "monthly_return_to_std")

    # 首日净值为 0：cagr 无定义；单月收益仍按月末净值 100 / 初始 1000 计算。
    zero_first = build_metrics_content(
        trades=[],
        daily=_daily(
            ["0", "100"],
            as_ofs=[
                "2024-01-01T07:00:00+00:00",
                "2024-01-31T07:00:00+00:00",
            ],
            initial_capital="1000",
        ),
        instrument_key="600000.XSHG",
        risk_free_rate_annual=Decimal("0"),
    )
    _assert_null_with_reason(zero_first, "cagr")
    assert "首日" in zero_first["unavailable"]["cagr"]
    assert zero_first[MONTHLY_RETURNS_KEY][0]["month_return"] == "-0.9"
    assert zero_first["metrics"]["monthly_geometric_return"] == "-0.9"

    # 末月收益因子为 0（月末净值归零）：几何月化无定义。
    zero_factor = build_metrics_content(
        trades=[],
        daily=_daily(
            ["1000", "0"],
            as_ofs=[
                "2024-01-01T07:00:00+00:00",
                "2024-01-31T07:00:00+00:00",
            ],
            initial_capital="1000",
        ),
        instrument_key="600000.XSHG",
        risk_free_rate_annual=Decimal("0"),
    )
    _assert_null_with_reason(zero_factor, "cagr")
    assert "末日" in zero_factor["unavailable"]["cagr"]
    assert zero_factor[MONTHLY_RETURNS_KEY][0]["month_return"] == "-1"
    _assert_null_with_reason(zero_factor, "monthly_geometric_return")
    assert "1+r" in zero_factor["unavailable"]["monthly_geometric_return"]

    # 末日净值为负：cagr 无定义；月收益因子非正，几何月化无定义。
    negative_last = build_metrics_content(
        trades=[],
        daily=_daily(
            ["1000", "-10"],
            as_ofs=[
                "2024-01-01T07:00:00+00:00",
                "2024-01-31T07:00:00+00:00",
            ],
            initial_capital="1000",
        ),
        instrument_key="600000.XSHG",
        risk_free_rate_annual=Decimal("0"),
    )
    _assert_null_with_reason(negative_last, "cagr")
    assert "末日" in negative_last["unavailable"]["cagr"]
    assert negative_last[MONTHLY_RETURNS_KEY][0]["month_return"] == "-1.01"
    _assert_null_with_reason(negative_last, "monthly_geometric_return")
    assert "1+r" in negative_last["unavailable"]["monthly_geometric_return"]


def test_monthly_factor_missing_and_previous_nav_nonpositive_reasons() -> None:
    # 两个月因子均正但第二个因子为负：几何月化指出具体月份。
    negative_factor = build_metrics_content(
        trades=[],
        daily=_daily(
            ["500", "-100"],
            as_ofs=[
                "2024-01-31T07:00:00+00:00",
                "2024-02-29T07:00:00+00:00",
            ],
            initial_capital="1000",
        ),
        instrument_key="600000.XSHG",
        risk_free_rate_annual=Decimal("0"),
    )
    months = negative_factor[MONTHLY_RETURNS_KEY]
    assert months[0]["month_return"] == "-0.5"
    assert months[1]["month_return"] == "-1.2"
    _assert_null_with_reason(negative_factor, "monthly_geometric_return")
    assert "2024-02" in negative_factor["unavailable"]["monthly_geometric_return"]
    assert "1+r" in negative_factor["unavailable"]["monthly_geometric_return"]
    # 两个月收益均有定义，标准差仍可计算；月化波动比因几何月化无定义而为 null。
    assert negative_factor["metrics"]["monthly_return_std"] == "0.4949747468"
    _assert_null_with_reason(negative_factor, "monthly_return_to_std")
    assert "月几何收益" in negative_factor["unavailable"]["monthly_return_to_std"]

    # 第三个月的前值为负：该月收益无定义并给出原因，前值仍保留在月序列中。
    nonpositive_previous = build_metrics_content(
        trades=[],
        daily=_daily(
            ["500", "-100", "50"],
            as_ofs=[
                "2024-01-31T07:00:00+00:00",
                "2024-02-29T07:00:00+00:00",
                "2024-03-31T07:00:00+00:00",
            ],
            initial_capital="1000",
        ),
        instrument_key="600000.XSHG",
        risk_free_rate_annual=Decimal("0"),
    )
    march = nonpositive_previous[MONTHLY_RETURNS_KEY][2]
    assert march["month"] == "2024-03"
    assert march["previous_nav"] == "-100"
    assert march["month_start_nav"] == "50"
    assert march["month_end_nav"] == "50"
    assert march["month_return"] is None
    assert "前值" in march["unavailable"]["month_return"]
    _assert_null_with_reason(
        nonpositive_previous, "monthly_geometric_return"
    )
    assert "2024-03" in nonpositive_previous["unavailable"][
        "monthly_geometric_return"
    ]
    _assert_null_with_reason(nonpositive_previous, "monthly_return_std")


def test_monthly_return_to_std_null_when_std_is_zero() -> None:
    content = build_metrics_content(
        trades=[],
        daily=_daily(
            ["1100", "1210"],
            as_ofs=[
                "2024-01-31T07:00:00+00:00",
                "2024-02-29T07:00:00+00:00",
            ],
            initial_capital="1000",
        ),
        instrument_key="600000.XSHG",
        risk_free_rate_annual=Decimal("0"),
    )

    assert content["metrics"]["monthly_geometric_return"] == "0.1"
    assert content["metrics"]["monthly_return_std"] == "0"
    assert "monthly_return_std" not in content["unavailable"]
    _assert_null_with_reason(content, "monthly_return_to_std")
    assert "标准差为 0" in content["unavailable"]["monthly_return_to_std"]


def test_actual_monthly_grouping_uses_exchange_local_calendar_month() -> None:
    # 纽约本地：UTC 2024-02-01 01:00 仍是 2024-01-31（1 月）；
    # UTC 2024-02-29 21:00 是纽约 2024-02-29（2 月）。
    daily = _daily(
        ["1050", "1100"],
        as_ofs=[
            "2024-02-01T01:00:00+00:00",
            "2024-02-29T21:00:00+00:00",
        ],
        initial_capital="1000",
    )
    trades = _records(
        ["30", "-10"],
        exit_times=[
            "2024-02-01T01:00:00+00:00",
            "2024-02-02T15:00:00+00:00",
        ],
        instrument_keys=["SPY.ARCX", "SPY.ARCX"],
    )

    content = build_metrics_content(
        trades=trades,
        daily=daily,
        instrument_key="SPY.ARCX",
        risk_free_rate_annual=Decimal("0"),
    )

    months = content[MONTHLY_RETURNS_KEY]
    assert [entry["month"] for entry in months] == ["2024-01", "2024-02"]
    assert months[0] == {
        "month": "2024-01",
        "month_start_nav": "1050",
        "month_end_nav": "1050",
        "previous_nav": "1000",
        "month_return": "0.05",
        "trade_count": 1,
        "closed_net_pnl": "30",
        "unavailable": {},
    }
    assert months[1] == {
        "month": "2024-02",
        "month_start_nav": "1100",
        "month_end_nav": "1100",
        "previous_nav": "1050",
        "month_return": "0.0476190476",
        "trade_count": 1,
        "closed_net_pnl": "-10",
        "unavailable": {},
    }


def test_drawdown_no_drawdown_zero_episodes_and_ratio_reasons() -> None:
    content = build_metrics_content(
        trades=[],
        daily=_daily(
            ["1000", "1100"],
            as_ofs=[
                "2024-01-01T07:00:00+00:00",
                "2024-12-31T07:00:00+00:00",
            ],
            initial_capital="1000",
        ),
        instrument_key="600000.XSHG",
        risk_free_rate_annual=Decimal("0"),
    )

    metrics = content["metrics"]
    assert metrics["cagr"] == "0.1"
    assert metrics["max_asset_drawdown_amount"] == "0"
    assert metrics["max_asset_drawdown_pct"] == "0"
    assert metrics["max_asset_drawdown_duration_sessions"] == 0
    assert metrics["max_realized_drawdown_amount"] == "0"
    assert metrics["max_realized_drawdown_pct"] == "0"
    assert metrics["max_realized_drawdown_duration_sessions"] == 0
    assert metrics["recovery_factor"] is None
    assert "回撤金额为 0" in content["unavailable"]["recovery_factor"]
    assert metrics["nav_pnl_to_max_realized_drawdown"] is None
    assert "回撤金额为 0" in content["unavailable"][
        "nav_pnl_to_max_realized_drawdown"
    ]
    assert metrics["cagr_to_max_asset_drawdown"] is None
    assert "回撤幅度为 0" in content["unavailable"][
        "cagr_to_max_asset_drawdown"
    ]
    details = content[DRAWDOWN_DETAILS_KEY]
    for curve in ("asset", "realized_equity"):
        block = details[curve]
        assert block["max_amount_episode"] is None
        assert block["max_pct_episode"] is None
        assert block["longest_duration_episode"] is None
        assert set(block["unavailable"]) == {
            "max_amount_episode",
            "max_pct_episode",
            "longest_duration_episode",
        }


def test_drawdown_unrecovered_segment_extends_to_last_session() -> None:
    labels = [
        "2024-01-02T07:00:00+00:00",
        "2024-01-03T07:00:00+00:00",
        "2024-01-04T07:00:00+00:00",
    ]
    content = build_metrics_content(
        trades=[],
        daily=_daily(
            ["1050", "900", "950"],
            as_ofs=labels,
            initial_capital="1000",
        ),
        instrument_key="600000.XSHG",
        risk_free_rate_annual=Decimal("0"),
    )

    metrics = content["metrics"]
    assert metrics["max_asset_drawdown_amount"] == "150"
    assert metrics["max_asset_drawdown_pct"] == "0.1428571429"
    assert metrics["max_asset_drawdown_duration_sessions"] == 2
    expected_episode = {
        "peak_session": labels[0],
        "trough_session": labels[1],
        "recovered_at": None,
        "recovered": False,
    }
    for curve in ("asset", "realized_equity"):
        block = content[DRAWDOWN_DETAILS_KEY][curve]
        assert block["max_amount_episode"] == expected_episode
        assert block["max_pct_episode"] == expected_episode
        assert block["longest_duration_episode"] == {
            "duration_sessions": 2,
            "start_session": labels[1],
            "end_session": labels[2],
            "peak_session": labels[0],
            "recovered": False,
            "recovered_at": None,
        }
        assert block["unavailable"] == {}
    assert metrics["recovery_factor"] == "-0.3333333333"
    assert metrics["nav_pnl_to_max_realized_drawdown"] == "-0.3333333333"
    assert "recovery_factor" not in content["unavailable"]


def test_drawdown_max_amount_and_max_pct_pick_different_peaks_independently() -> (
    None
):
    labels = [
        "2024-01-01T07:00:00+00:00",
        "2024-01-02T07:00:00+00:00",
        "2024-01-03T07:00:00+00:00",
        "2024-12-31T07:00:00+00:00",
    ]
    content = build_metrics_content(
        trades=[],
        daily=_daily(
            ["1000", "800", "2000", "1700"],
            realized_equities=["1000", "950", "1050", "1020"],
            as_ofs=labels,
            initial_capital="1000",
        ),
        instrument_key="600000.XSHG",
        risk_free_rate_annual=Decimal("0"),
    )

    metrics = content["metrics"]
    assert metrics["max_asset_drawdown_amount"] == "300"
    assert metrics["max_asset_drawdown_pct"] == "0.2"
    assert metrics["max_asset_drawdown_duration_sessions"] == 1
    assert metrics["max_realized_drawdown_amount"] == "50"
    assert metrics["max_realized_drawdown_pct"] == "0.05"
    assert metrics["max_realized_drawdown_duration_sessions"] == 1
    assert metrics["nav_total_pnl"] == "700"
    assert metrics["cagr"] == "0.7"
    assert metrics["recovery_factor"] == "2.3333333333"
    assert metrics["nav_pnl_to_max_realized_drawdown"] == "14"
    assert metrics["cagr_to_max_asset_drawdown"] == "3.5"
    for key in (
        "max_asset_drawdown_amount",
        "max_asset_drawdown_pct",
        "max_asset_drawdown_duration_sessions",
        "max_realized_drawdown_amount",
        "max_realized_drawdown_pct",
        "max_realized_drawdown_duration_sessions",
        "recovery_factor",
        "nav_pnl_to_max_realized_drawdown",
        "cagr_to_max_asset_drawdown",
    ):
        assert key not in content["unavailable"]

    asset = content[DRAWDOWN_DETAILS_KEY]["asset"]
    # 最大金额来自 2000 → 1700：绝对金额 300，幅度 0.15。
    assert asset["max_amount_episode"] == {
        "peak_session": labels[2],
        "trough_session": labels[3],
        "recovered_at": None,
        "recovered": False,
    }
    # 最大幅度来自 1000 → 800：幅度 0.2，被 2000 修复。
    assert asset["max_pct_episode"] == {
        "peak_session": labels[0],
        "trough_session": labels[1],
        "recovered_at": labels[2],
        "recovered": True,
    }
    # 两个长度 1 的回撤段并列，取最早一段。
    assert asset["longest_duration_episode"] == {
        "duration_sessions": 1,
        "start_session": labels[1],
        "end_session": labels[1],
        "peak_session": labels[0],
        "recovered": True,
        "recovered_at": labels[2],
    }
    assert asset["unavailable"] == {}

    realized = content[DRAWDOWN_DETAILS_KEY]["realized_equity"]
    assert realized["max_amount_episode"] == {
        "peak_session": labels[0],
        "trough_session": labels[1],
        "recovered_at": labels[2],
        "recovered": True,
    }
    assert realized["max_pct_episode"] == {
        "peak_session": labels[0],
        "trough_session": labels[1],
        "recovered_at": labels[2],
        "recovered": True,
    }
    assert realized["longest_duration_episode"] == {
        "duration_sessions": 1,
        "start_session": labels[1],
        "end_session": labels[1],
        "peak_session": labels[0],
        "recovered": True,
        "recovered_at": labels[2],
    }
    assert realized["unavailable"] == {}


def test_drawdown_longest_duration_differs_from_max_drawdown_trough() -> None:
    labels = [
        f"2024-01-{day:02d}T07:00:00+00:00" for day in range(2, 9)
    ]
    content = build_metrics_content(
        trades=[],
        daily=_daily(
            ["1000", "990", "980", "970", "1000", "100", "1050"],
            as_ofs=labels,
            initial_capital="1000",
        ),
        instrument_key="600000.XSHG",
        risk_free_rate_annual=Decimal("0"),
    )

    metrics = content["metrics"]
    assert metrics["max_asset_drawdown_amount"] == "900"
    assert metrics["max_asset_drawdown_pct"] == "0.9"
    assert metrics["max_asset_drawdown_duration_sessions"] == 3
    asset = content[DRAWDOWN_DETAILS_KEY]["asset"]
    assert asset["max_amount_episode"] == {
        "peak_session": labels[4],
        "trough_session": labels[5],
        "recovered_at": labels[6],
        "recovered": True,
    }
    assert asset["longest_duration_episode"] == {
        "duration_sessions": 3,
        "start_session": labels[1],
        "end_session": labels[3],
        "peak_session": labels[0],
        "recovered": True,
        "recovered_at": labels[4],
    }


def test_drawdown_peak_only_from_initial_capital_leaves_null_peak_session() -> (
    None
):
    labels = [
        "2024-01-02T07:00:00+00:00",
        "2024-01-03T07:00:00+00:00",
    ]
    content = build_metrics_content(
        trades=[],
        daily=_daily(
            ["900", "1100"],
            as_ofs=labels,
            initial_capital="1000",
        ),
        instrument_key="600000.XSHG",
        risk_free_rate_annual=Decimal("0"),
    )

    metrics = content["metrics"]
    assert metrics["max_asset_drawdown_amount"] == "100"
    assert metrics["max_asset_drawdown_pct"] == "0.1"
    assert metrics["max_asset_drawdown_duration_sessions"] == 1
    asset = content[DRAWDOWN_DETAILS_KEY]["asset"]
    expected = {
        "peak_session": None,
        "trough_session": labels[0],
        "recovered_at": labels[1],
        "recovered": True,
    }
    assert asset["max_amount_episode"] == expected
    assert asset["max_pct_episode"] == expected
    assert asset["longest_duration_episode"] == {
        "duration_sessions": 1,
        "start_session": labels[0],
        "end_session": labels[0],
        "peak_session": None,
        "recovered": True,
        "recovered_at": labels[1],
    }


def test_drawdown_nonpositive_peak_has_amount_but_null_pct_with_reason() -> (
    None
):
    labels = [
        "2024-01-02T07:00:00+00:00",
        "2024-01-03T07:00:00+00:00",
    ]
    content = build_metrics_content(
        trades=[],
        daily=_daily(
            ["-5", "-10"],
            as_ofs=labels,
            initial_capital="0",
        ),
        instrument_key="600000.XSHG",
        risk_free_rate_annual=Decimal("0"),
    )

    metrics = content["metrics"]
    assert metrics["max_asset_drawdown_amount"] == "10"
    assert metrics["max_asset_drawdown_pct"] is None
    assert "峰值" in content["unavailable"]["max_asset_drawdown_pct"]
    assert metrics["max_realized_drawdown_pct"] is None
    assert "峰值" in content["unavailable"]["max_realized_drawdown_pct"]
    assert metrics["max_asset_drawdown_duration_sessions"] == 2
    assert metrics["recovery_factor"] == "-1"
    assert metrics["nav_pnl_to_max_realized_drawdown"] == "-1"
    assert metrics["cagr"] is None
    assert metrics["cagr_to_max_asset_drawdown"] is None
    assert "复利年化" in content["unavailable"][
        "cagr_to_max_asset_drawdown"
    ]
    asset = content[DRAWDOWN_DETAILS_KEY]["asset"]
    assert asset["max_amount_episode"] == {
        "peak_session": None,
        "trough_session": labels[1],
        "recovered_at": None,
        "recovered": False,
    }
    assert asset["max_pct_episode"] is None
    assert "峰值" in asset["unavailable"]["max_pct_episode"]
    assert asset["longest_duration_episode"] == {
        "duration_sessions": 2,
        "start_session": labels[0],
        "end_session": labels[1],
        "peak_session": None,
        "recovered": False,
        "recovered_at": None,
    }


def test_drawdown_ties_pick_earliest_episode() -> None:
    labels = [
        f"2024-01-{day:02d}T07:00:00+00:00" for day in range(2, 6)
    ]
    content = build_metrics_content(
        trades=[],
        daily=_daily(
            ["1000", "900", "1000", "900"],
            as_ofs=labels,
            initial_capital="1000",
        ),
        instrument_key="600000.XSHG",
        risk_free_rate_annual=Decimal("0"),
    )

    metrics = content["metrics"]
    assert metrics["max_asset_drawdown_amount"] == "100"
    assert metrics["max_asset_drawdown_pct"] == "0.1"
    assert metrics["max_asset_drawdown_duration_sessions"] == 1
    asset = content[DRAWDOWN_DETAILS_KEY]["asset"]
    assert asset["max_amount_episode"] == {
        "peak_session": labels[0],
        "trough_session": labels[1],
        "recovered_at": labels[2],
        "recovered": True,
    }
    assert asset["max_pct_episode"] == {
        "peak_session": labels[0],
        "trough_session": labels[1],
        "recovered_at": labels[2],
        "recovered": True,
    }
    assert asset["longest_duration_episode"] == {
        "duration_sessions": 1,
        "start_session": labels[1],
        "end_session": labels[1],
        "peak_session": labels[0],
        "recovered": True,
        "recovered_at": labels[2],
    }


def test_metrics_content_rejects_invalid_daily_series_and_instrument_key() -> None:
    valid = _daily(["1000"])[0]

    with pytest.raises(ValueError, match="daily"):
        build_metrics_content(
            trades=[],
            daily=[],
            instrument_key="600000.XSHG",
            risk_free_rate_annual=Decimal("0"),
        )
    with pytest.raises(ValueError, match="对象"):
        build_metrics_content(
            trades=[],
            daily=["not-a-mapping"],  # type: ignore[list-item]
            instrument_key="600000.XSHG",
            risk_free_rate_annual=Decimal("0"),
        )

    for key in (
        "as_of",
        "nav",
        "realized_equity",
        "initial_capital",
        "position_qty",
        "gross_exposure",
    ):
        record = {k: v for k, v in valid.items() if k != key}
        with pytest.raises(ValueError, match=key):
            build_metrics_content(
                trades=[],
                daily=[record],
                instrument_key="600000.XSHG",
                risk_free_rate_annual=Decimal("0"),
            )

    for key, bad_value in (
        ("as_of", "not-a-time"),
        ("as_of", "2024-01-31T07:00:00"),
        ("as_of", 123),
        ("nav", "abc"),
        ("nav", "NaN"),
        ("nav", 1000),
        ("realized_equity", "abc"),
        ("realized_equity", "NaN"),
        ("realized_equity", 1000),
        ("initial_capital", "abc"),
        ("initial_capital", "Infinity"),
        ("initial_capital", 1000),
        ("position_qty", -1),
        ("position_qty", True),
        ("position_qty", "100"),
        ("gross_exposure", "abc"),
        ("gross_exposure", "NaN"),
        ("gross_exposure", "-1"),
        ("gross_exposure", 100),
    ):
        record = dict(valid)
        record[key] = bad_value
        with pytest.raises(ValueError, match=key):
            build_metrics_content(
                trades=[],
                daily=[record],
                instrument_key="600000.XSHG",
                risk_free_rate_annual=Decimal("0"),
            )

    inconsistent = _daily(
        ["1000", "1000"],
        as_ofs=[
            "2024-01-01T07:00:00+00:00",
            "2024-01-02T07:00:00+00:00",
        ],
        initial_capital="1000",
    )
    inconsistent[1] = {**inconsistent[1], "initial_capital": "2000"}
    with pytest.raises(ValueError, match="initial_capital"):
        build_metrics_content(
            trades=[],
            daily=inconsistent,
            instrument_key="600000.XSHG",
            risk_free_rate_annual=Decimal("0"),
        )

    for bad_instrument in ("", "600000", "600000.NOPE", 123):
        with pytest.raises(ValueError, match="instrument_key"):
            build_metrics_content(
                trades=[],
                daily=[dict(valid)],
                instrument_key=bad_instrument,  # type: ignore[arg-type]
                risk_free_rate_annual=Decimal("0"),
            )


# ---------------------------------------------- D 组日频风险调整指标（#57）


def test_daily_risk_adjusted_metrics_hand_calculated_with_explicit_zero_rate() -> (
    None
):
    # 日收益：首日前值 1000 → 0.1；随后 −0.1、0.1，共 3 个有效样本。
    daily = _daily(
        ["1100", "990", "1089"],
        as_ofs=[
            "2024-01-01T00:00:00+00:00",
            "2024-06-01T00:00:00+00:00",
            "2024-12-31T00:00:00+00:00",
        ],
        initial_capital="1000",
    )
    content = build_metrics_content(
        trades=[],
        daily=daily,
        instrument_key="600000.XSHG",
        risk_free_rate_annual=Decimal("0"),
    )

    metrics = content["metrics"]
    assert metrics["daily_return_sample_count"] == 3
    assert metrics["risk_free_rate_daily"] == "0"
    # 超额收益 [0.1, −0.1, 0.1]：ddof=1 标准差 0.2/√3，
    # sharpe = mean/std × √252 = √21。
    assert metrics["sharpe"] == "4.582575695"
    # 下行偏差仅取负收益 −0.1，但均值覆盖全部 N=3：0.1/√3，
    # sortino = 2×√21。
    assert metrics["sortino"] == "9.1651513899"
    # 峰值含 initial_capital：dd_pct = [0, 0.1, 0.01]。
    assert metrics["ulcer_index"] == "0.058022984"
    # 首末净值 1100 → 1089、间隔 365 天：cagr = 1089/1100 − 1 = −0.01。
    assert metrics["cagr"] == "-0.01"
    assert metrics["ulcer_performance_index"] == "-0.1723454969"
    for key in (
        "risk_free_rate_daily",
        "daily_return_sample_count",
        "sharpe",
        "sortino",
        "ulcer_index",
        "ulcer_performance_index",
    ):
        assert key not in content["unavailable"]
    assert "ulcer_ratio" not in metrics
    assert any(
        item["name"] == "ulcer_ratio" for item in content["inapplicable"]
    )


def test_risk_free_rate_annual_shifts_daily_excess_metrics() -> None:
    daily = _daily(
        ["1100", "990", "1089"],
        as_ofs=[
            "2024-01-01T00:00:00+00:00",
            "2024-06-01T00:00:00+00:00",
            "2024-12-31T00:00:00+00:00",
        ],
        initial_capital="1000",
    )
    content = build_metrics_content(
        trades=[],
        daily=daily,
        instrument_key="600000.XSHG",
        risk_free_rate_annual=Decimal("0.252"),
    )

    metrics = content["metrics"]
    # rf_daily = 0.252 / 252 = 0.001；超额收益 [0.099, −0.101, 0.099]。
    assert metrics["risk_free_rate_daily"] == "0.001"
    assert metrics["daily_return_sample_count"] == 3
    assert metrics["sharpe"] == "4.4450984241"
    assert metrics["sortino"] == "8.8021750972"
    # ULCER 指数只依赖 nav 曲线，不受无风险利率影响。
    assert metrics["ulcer_index"] == "0.058022984"
    # UPI = (cagr − 0.252) / ulcer_index，复用同一 risk-free annual 与 cagr。
    assert metrics["ulcer_performance_index"] == "-4.5154520184"
    for key in (
        "risk_free_rate_daily",
        "daily_return_sample_count",
        "sharpe",
        "sortino",
        "ulcer_index",
        "ulcer_performance_index",
    ):
        assert key not in content["unavailable"]


def test_zero_volatility_zero_downside_and_zero_ulcer_null_with_reasons() -> None:
    daily = _daily(
        ["1000", "1000"],
        as_ofs=[
            "2024-01-01T00:00:00+00:00",
            "2024-12-31T00:00:00+00:00",
        ],
        initial_capital="1000",
    )
    content = build_metrics_content(
        trades=[],
        daily=daily,
        instrument_key="600000.XSHG",
        risk_free_rate_annual=Decimal("0"),
    )

    metrics = content["metrics"]
    assert metrics["daily_return_sample_count"] == 2
    assert metrics["sharpe"] is None
    assert "标准差为 0" in content["unavailable"]["sharpe"]
    assert metrics["sortino"] is None
    assert "downside_deviation 为 0" in content["unavailable"]["sortino"]
    assert metrics["ulcer_index"] == "0"
    assert metrics["cagr"] == "0"
    assert metrics["ulcer_performance_index"] is None
    assert "ULCER 指数为 0" in content["unavailable"][
        "ulcer_performance_index"
    ]


def test_daily_risk_metrics_sample_insufficiency_and_invalid_returns() -> None:
    # 单个快照：只有 1 个有效日收益，ddof=1 与样本约束使夏普/索提诺为 null。
    single = build_metrics_content(
        trades=[],
        daily=_daily(["900"], initial_capital="1000"),
        instrument_key="600000.XSHG",
        risk_free_rate_annual=Decimal("0.015"),
    )
    assert single["metrics"]["risk_free_rate_daily"] == "0.0000595238"
    assert single["metrics"]["daily_return_sample_count"] == 1
    _assert_null_with_reason(single, "sharpe")
    assert "不足 2" in single["unavailable"]["sharpe"]
    _assert_null_with_reason(single, "sortino")
    assert "不足 2" in single["unavailable"]["sortino"]
    assert single["metrics"]["ulcer_index"] == "0.1"
    _assert_null_with_reason(single, "ulcer_performance_index")
    assert "复利年化" in single["unavailable"]["ulcer_performance_index"]

    # 前值为非正的交易日收益无定义、不计入有效样本（3 个会话仅 2 个有效收益）。
    invalid_previous = build_metrics_content(
        trades=[],
        daily=_daily(["1000", "-100", "50"], initial_capital="1000"),
        instrument_key="600000.XSHG",
        risk_free_rate_annual=Decimal("0"),
    )
    metrics = invalid_previous["metrics"]
    assert metrics["daily_return_sample_count"] == 2
    assert metrics["sharpe"] == "-11.2249721603"
    assert metrics["sortino"] == "-11.2249721603"
    assert metrics["ulcer_index"] == "0.8391463917"

    # 全部日收益无定义：比率 null 并给出“没有有效日收益”原因。
    no_returns = build_metrics_content(
        trades=[],
        daily=_daily(["-5"], initial_capital="0"),
        instrument_key="600000.XSHG",
        risk_free_rate_annual=Decimal("0"),
    )
    assert no_returns["metrics"]["daily_return_sample_count"] == 0
    _assert_null_with_reason(no_returns, "sharpe")
    assert "没有有效日收益" in no_returns["unavailable"]["sharpe"]
    _assert_null_with_reason(no_returns, "sortino")
    assert "没有有效日收益" in no_returns["unavailable"]["sortino"]
    _assert_null_with_reason(no_returns, "ulcer_index")
    assert "峰值" in no_returns["unavailable"]["ulcer_index"]


def test_ulcer_index_uses_initial_capital_as_peak() -> None:
    content = build_metrics_content(
        trades=[],
        daily=_daily(["900", "1100", "990"], initial_capital="1000"),
        instrument_key="600000.XSHG",
        risk_free_rate_annual=Decimal("0"),
    )

    # 峰值序列 [1000, 1100, 1100] → dd_pct [0.1, 0, 0.1]。
    assert content["metrics"]["ulcer_index"] == "0.0816496581"


@pytest.mark.parametrize(
    "value",
    [
        None,
        "0.015",
        0,
        True,
        Decimal("NaN"),
        Decimal("Infinity"),
        Decimal("-0.01"),
    ],
)
def test_build_metrics_content_rejects_invalid_risk_free_rate(
    value: object,
) -> None:
    with pytest.raises(ValueError, match="risk_free_rate_annual"):
        build_metrics_content(
            trades=[],
            daily=_daily(),
            instrument_key="600000.XSHG",
            risk_free_rate_annual=value,  # type: ignore[arg-type]
        )


def test_build_metrics_content_requires_explicit_risk_free_rate() -> None:
    with pytest.raises(TypeError):
        build_metrics_content(
            trades=[],
            daily=_daily(),
            instrument_key="600000.XSHG",
        )  # type: ignore[call-arg]


# ---------------------------------------------- D 组日度分布（#58）


def test_daily_distribution_mixed_days_hand_calculated() -> None:
    labels = [
        f"2024-01-{day:02d}T07:00:00+00:00" for day in range(2, 7)
    ]
    content = build_metrics_content(
        trades=[],
        daily=_daily(
            ["1100", "990", "990", "1050", "900"],
            as_ofs=labels,
            initial_capital="1000",
        ),
        instrument_key="600000.XSHG",
        risk_free_rate_annual=Decimal("0"),
    )

    metrics = content["metrics"]
    # 日终变化：+100、−110、0、+60、−150。
    assert metrics["total_sessions"] == 5
    assert metrics["up_days"] == 2
    assert metrics["down_days"] == 2
    assert metrics["flat_days"] == 1
    assert metrics["up_day_ratio"] == "0.4"
    assert metrics["max_single_day_gain"] == "100"
    assert metrics["max_single_day_gain_return"] == "0.1"
    assert metrics["max_single_day_gain_session"] == labels[0]
    assert metrics["max_single_day_loss"] == "-150"
    assert metrics["max_single_day_loss_return"] == "-0.1428571429"
    assert metrics["max_single_day_loss_session"] == labels[4]
    for key in (
        "total_sessions",
        "up_days",
        "down_days",
        "flat_days",
        "up_day_ratio",
        "max_single_day_gain",
        "max_single_day_gain_return",
        "max_single_day_gain_session",
        "max_single_day_loss",
        "max_single_day_loss_return",
        "max_single_day_loss_session",
    ):
        assert key not in content["unavailable"]


def test_daily_distribution_ties_pick_earliest_session() -> None:
    labels = [
        f"2024-01-{day:02d}T07:00:00+00:00" for day in range(2, 9)
    ]
    content = build_metrics_content(
        trades=[],
        daily=_daily(
            ["1100", "1000", "1100", "1000", "900", "1000", "900"],
            as_ofs=labels,
            initial_capital="1000",
        ),
        instrument_key="600000.XSHG",
        risk_free_rate_annual=Decimal("0"),
    )

    metrics = content["metrics"]
    assert metrics["up_days"] == 3
    assert metrics["down_days"] == 4
    assert metrics["flat_days"] == 0
    assert metrics["up_day_ratio"] == "0.4285714286"
    assert metrics["max_single_day_gain"] == "100"
    assert metrics["max_single_day_gain_return"] == "0.1"
    assert metrics["max_single_day_gain_session"] == labels[0]
    assert metrics["max_single_day_loss"] == "-100"
    assert metrics["max_single_day_loss_return"] == "-0.0909090909"
    assert metrics["max_single_day_loss_session"] == labels[1]


def test_daily_distribution_zero_volatility_all_flat_days() -> None:
    labels = [
        f"2024-01-{day:02d}T07:00:00+00:00" for day in range(2, 5)
    ]
    content = build_metrics_content(
        trades=[],
        daily=_daily(
            ["1000", "1000", "1000"],
            as_ofs=labels,
            initial_capital="1000",
        ),
        instrument_key="600000.XSHG",
        risk_free_rate_annual=Decimal("0"),
    )

    metrics = content["metrics"]
    assert metrics["total_sessions"] == 3
    assert metrics["up_days"] == 0
    assert metrics["down_days"] == 0
    assert metrics["flat_days"] == 3
    assert metrics["up_day_ratio"] == "0"
    for key in (
        "max_single_day_gain",
        "max_single_day_gain_return",
        "max_single_day_gain_session",
    ):
        _assert_null_with_reason(content, key)
        assert "没有上涨日" in content["unavailable"][key]
    for key in (
        "max_single_day_loss",
        "max_single_day_loss_return",
        "max_single_day_loss_session",
    ):
        _assert_null_with_reason(content, key)
        assert "没有下跌日" in content["unavailable"][key]


def test_daily_distribution_single_session_boundaries() -> None:
    up_label = "2024-01-02T07:00:00+00:00"
    up = build_metrics_content(
        trades=[],
        daily=_daily(["1100"], as_ofs=[up_label], initial_capital="1000"),
        instrument_key="600000.XSHG",
        risk_free_rate_annual=Decimal("0"),
    )
    up_metrics = up["metrics"]
    assert up_metrics["total_sessions"] == 1
    assert up_metrics["up_days"] == 1
    assert up_metrics["down_days"] == 0
    assert up_metrics["flat_days"] == 0
    assert up_metrics["up_day_ratio"] == "1"
    assert up_metrics["max_single_day_gain"] == "100"
    assert up_metrics["max_single_day_gain_return"] == "0.1"
    assert up_metrics["max_single_day_gain_session"] == up_label
    _assert_null_with_reason(up, "max_single_day_loss")
    assert "没有下跌日" in up["unavailable"]["max_single_day_loss"]

    down_label = "2024-01-02T07:00:00+00:00"
    down = build_metrics_content(
        trades=[],
        daily=_daily(["900"], as_ofs=[down_label], initial_capital="1000"),
        instrument_key="600000.XSHG",
        risk_free_rate_annual=Decimal("0"),
    )
    down_metrics = down["metrics"]
    assert down_metrics["total_sessions"] == 1
    assert down_metrics["up_days"] == 0
    assert down_metrics["down_days"] == 1
    assert down_metrics["flat_days"] == 0
    assert down_metrics["up_day_ratio"] == "0"
    assert down_metrics["max_single_day_loss"] == "-100"
    assert down_metrics["max_single_day_loss_return"] == "-0.1"
    assert down_metrics["max_single_day_loss_session"] == down_label
    _assert_null_with_reason(down, "max_single_day_gain")
    assert "没有上涨日" in down["unavailable"]["max_single_day_gain"]


def test_daily_distribution_nonpositive_previous_nav_has_undefined_return() -> (
    None
):
    labels = [
        "2024-01-02T07:00:00+00:00",
        "2025-01-01T07:00:00+00:00",
    ]
    content = build_metrics_content(
        trades=[],
        daily=_daily(
            ["10", "20"],
            as_ofs=labels,
            initial_capital="0",
        ),
        instrument_key="600000.XSHG",
        risk_free_rate_annual=Decimal("0"),
    )

    metrics = content["metrics"]
    assert metrics["total_sessions"] == 2
    assert metrics["up_days"] == 2
    # 两个上涨日变化均为 +10，并列取最早；首日前值 0 非正，收益率无定义。
    assert metrics["max_single_day_gain"] == "10"
    assert metrics["max_single_day_gain_session"] == labels[0]
    _assert_null_with_reason(content, "max_single_day_gain_return")
    assert "前值净值" in content["unavailable"]["max_single_day_gain_return"]
    assert "非正" in content["unavailable"]["max_single_day_gain_return"]
    _assert_null_with_reason(content, "max_single_day_loss")
    assert "没有下跌日" in content["unavailable"]["max_single_day_loss"]

    loss = build_metrics_content(
        trades=[],
        daily=_daily(
            ["-10"],
            as_ofs=[labels[0]],
            initial_capital="0",
        ),
        instrument_key="600000.XSHG",
        risk_free_rate_annual=Decimal("0"),
    )
    assert loss["metrics"]["max_single_day_loss"] == "-10"
    assert loss["metrics"]["max_single_day_loss_session"] == labels[0]
    _assert_null_with_reason(loss, "max_single_day_loss_return")
    assert "前值净值" in loss["unavailable"]["max_single_day_loss_return"]


# ---------------------------------------------- E 组仓位与时间（#59）


def test_position_time_mixed_sessions_hand_calculated() -> None:
    labels = [
        f"2024-01-{day:02d}T07:00:00+00:00" for day in range(2, 7)
    ]
    daily = _daily(
        ["1000", "1100", "990", "1000", "950"],
        as_ofs=labels,
        initial_capital="1000",
        position_qtys=[0, 100, 100, 0, 0],
        gross_exposures=["0", "500", "400", "0", "0"],
    )
    content = build_metrics_content(
        trades=[],
        daily=daily,
        instrument_key="600000.XSHG",
        risk_free_rate_annual=Decimal("0"),
    )

    metrics = content["metrics"]
    assert metrics["total_sessions"] == 5
    assert metrics["held_sessions"] == 2
    assert metrics["holding_time_ratio"] == "0.4"
    assert metrics["max_flat_sessions"] == 2
    # 平均仓位 = mean(0/1000, 500/1100, 400/990, 0/1000, 0/950)
    #          = (5/11 + 40/99) / 5 = (85/99) / 5 = 17/99。
    assert metrics["average_exposure_ratio"] == "0.1717171717"
    assert metrics["max_gross_exposure_amount"] == "500"
    assert metrics["max_holding_quantity"] == 100
    assert metrics["min_nav"] == "950"
    for key in (
        "held_sessions",
        "holding_time_ratio",
        "max_flat_sessions",
        "average_exposure_ratio",
        "max_gross_exposure_amount",
        "max_holding_quantity",
        "min_nav",
    ):
        assert key not in content["unavailable"]
    details = content[POSITION_TIME_DETAILS_KEY]
    # 首段空仓 1 日、尾段空仓 2 日：最长取尾段。
    assert details["max_flat_episode"] == {
        "start_session": labels[3],
        "end_session": labels[4],
        "duration_sessions": 2,
    }
    assert details["exposure_ratio_excluded_sessions"] == []
    assert details["unavailable"] == {}


def test_position_time_flat_segment_ties_pick_earliest() -> None:
    labels = [
        f"2024-01-{day:02d}T07:00:00+00:00" for day in range(2, 7)
    ]
    content = build_metrics_content(
        trades=[],
        daily=_daily(
            ["1000", "1000", "1000", "1000", "1000"],
            as_ofs=labels,
            initial_capital="1000",
            position_qtys=[0, 0, 100, 0, 0],
            gross_exposures=["0", "0", "500", "0", "0"],
        ),
        instrument_key="600000.XSHG",
        risk_free_rate_annual=Decimal("0"),
    )

    metrics = content["metrics"]
    assert metrics["held_sessions"] == 1
    assert metrics["holding_time_ratio"] == "0.2"
    assert metrics["max_flat_sessions"] == 2
    assert content[POSITION_TIME_DETAILS_KEY]["max_flat_episode"] == {
        "start_session": labels[0],
        "end_session": labels[1],
        "duration_sessions": 2,
    }


def test_position_time_all_held_has_zero_flat_and_null_episode() -> None:
    labels = [
        "2024-01-02T07:00:00+00:00",
        "2024-01-03T07:00:00+00:00",
    ]
    content = build_metrics_content(
        trades=[],
        daily=_daily(
            ["1000", "1100"],
            as_ofs=labels,
            initial_capital="1000",
            position_qtys=[100, 200],
            gross_exposures=["1000", "2000"],
        ),
        instrument_key="600000.XSHG",
        risk_free_rate_annual=Decimal("0"),
    )

    metrics = content["metrics"]
    assert metrics["held_sessions"] == 2
    assert metrics["holding_time_ratio"] == "1"
    assert metrics["max_flat_sessions"] == 0
    # 每日比率 1 与 20/11，均值为 31/22。
    assert metrics["average_exposure_ratio"] == "1.4090909091"
    assert metrics["max_gross_exposure_amount"] == "2000"
    assert metrics["max_holding_quantity"] == 200
    assert metrics["min_nav"] == "1000"
    assert "max_flat_sessions" not in content["unavailable"]
    assert "average_exposure_ratio" not in content["unavailable"]
    details = content[POSITION_TIME_DETAILS_KEY]
    assert details["max_flat_episode"] is None
    assert "max_flat_episode" in details["unavailable"]
    reason = details["unavailable"]["max_flat_episode"]
    assert "均有持仓" in reason
    assert details["exposure_ratio_excluded_sessions"] == []


def test_position_time_all_flat_and_zero_boundaries() -> None:
    labels = [
        f"2024-01-{day:02d}T07:00:00+00:00" for day in range(2, 5)
    ]
    content = build_metrics_content(
        trades=[],
        daily=_daily(
            ["1000", "1000", "1000"],
            as_ofs=labels,
            initial_capital="1000",
            position_qtys=[0, 0, 0],
            gross_exposures=["0", "0", "0"],
        ),
        instrument_key="600000.XSHG",
        risk_free_rate_annual=Decimal("0"),
    )

    metrics = content["metrics"]
    assert metrics["held_sessions"] == 0
    assert metrics["holding_time_ratio"] == "0"
    assert metrics["max_flat_sessions"] == 3
    assert metrics["average_exposure_ratio"] == "0"
    assert metrics["max_gross_exposure_amount"] == "0"
    assert metrics["max_holding_quantity"] == 0
    assert metrics["min_nav"] == "1000"
    details = content[POSITION_TIME_DETAILS_KEY]
    assert details["max_flat_episode"] == {
        "start_session": labels[0],
        "end_session": labels[2],
        "duration_sessions": 3,
    }
    assert details["exposure_ratio_excluded_sessions"] == []
    assert details["unavailable"] == {}


def test_position_time_multi_lot_same_instrument_aggregates_quantity_and_exposure() -> (
    None
):
    # 同一标的多个在场批次：position_qty 与 gross_exposure 已按快照合计。
    labels = [
        "2024-01-02T07:00:00+00:00",
        "2024-01-03T07:00:00+00:00",
        "2024-01-04T07:00:00+00:00",
    ]
    content = build_metrics_content(
        trades=[],
        daily=_daily(
            ["1000", "1000", "1000"],
            as_ofs=labels,
            initial_capital="1000",
            position_qtys=[0, 300, 150],
            gross_exposures=["0", "3000", "1500"],
        ),
        instrument_key="600000.XSHG",
        risk_free_rate_annual=Decimal("0"),
    )

    metrics = content["metrics"]
    assert metrics["held_sessions"] == 2
    assert metrics["holding_time_ratio"] == "0.6666666667"
    assert metrics["max_holding_quantity"] == 300
    assert metrics["max_gross_exposure_amount"] == "3000"
    # 逐日比率 0、3000/1000、1500/1000 → 均值 4.5/3。
    assert metrics["average_exposure_ratio"] == "1.5"
    assert metrics["max_flat_sessions"] == 1
    assert content[POSITION_TIME_DETAILS_KEY]["max_flat_episode"] == {
        "start_session": labels[0],
        "end_session": labels[0],
        "duration_sessions": 1,
    }


def test_position_time_exposure_ratio_excludes_nonpositive_nav_days_with_reasons() -> (
    None
):
    labels = [
        "2024-01-02T07:00:00+00:00",
        "2024-01-03T07:00:00+00:00",
        "2024-01-04T07:00:00+00:00",
    ]
    content = build_metrics_content(
        trades=[],
        daily=_daily(
            ["1000", "0", "-50"],
            as_ofs=labels,
            initial_capital="1000",
            position_qtys=[100, 100, 100],
            gross_exposures=["200", "200", "200"],
        ),
        instrument_key="600000.XSHG",
        risk_free_rate_annual=Decimal("0"),
    )

    metrics = content["metrics"]
    # 仅首日 nav=1000 > 0：200/1000 = 0.2；后两日排除。
    assert metrics["average_exposure_ratio"] == "0.2"
    assert "average_exposure_ratio" not in content["unavailable"]
    assert metrics["min_nav"] == "-50"
    assert metrics["held_sessions"] == 3
    assert metrics["holding_time_ratio"] == "1"
    details = content[POSITION_TIME_DETAILS_KEY]
    excluded = details["exposure_ratio_excluded_sessions"]
    assert [entry["session"] for entry in excluded] == labels[1:]
    assert [entry["nav"] for entry in excluded] == ["0", "-50"]
    for entry in excluded:
        assert "非正" in entry["reason"]
        assert "<= 0" in entry["reason"]


def test_position_time_all_nonpositive_nav_makes_average_exposure_null() -> None:
    labels = [
        "2024-01-02T07:00:00+00:00",
        "2024-01-03T07:00:00+00:00",
    ]
    content = build_metrics_content(
        trades=[],
        daily=_daily(
            ["0", "-100"],
            as_ofs=labels,
            initial_capital="1000",
            position_qtys=[0, 100],
            gross_exposures=["0", "200"],
        ),
        instrument_key="600000.XSHG",
        risk_free_rate_annual=Decimal("0"),
    )

    _assert_null_with_reason(content, "average_exposure_ratio")
    reason = content["unavailable"]["average_exposure_ratio"]
    assert "全部 2 个交易日" in reason
    assert "<= 0" in reason
    # 其余 E 组指标仍由对应快照导出。
    metrics = content["metrics"]
    assert metrics["held_sessions"] == 1
    assert metrics["holding_time_ratio"] == "0.5"
    assert metrics["max_flat_sessions"] == 1
    assert metrics["max_gross_exposure_amount"] == "200"
    assert metrics["max_holding_quantity"] == 100
    assert metrics["min_nav"] == "-100"
    details = content[POSITION_TIME_DETAILS_KEY]
    assert len(details["exposure_ratio_excluded_sessions"]) == 2
