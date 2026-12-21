"""指标容器与已平仓交易统计测试（issue #52、#53、#54）。

验证 ``metrics.json`` 的统一口径契约、首批 A 组 / 基础交易指标、C 组利润来源
（集中度、连续盈亏、持仓周期、月历季节桶与去离群辅助）：

- 指标只读取已落盘的 ``trades.jsonl`` 记录形态（记录字典，十进制为规范字符串），
  仅统计平仓交易；盈利/亏损/保本按净盈亏与 0 比较分类，保本计入总笔数；
- 文件内容包含口径/公式版本之外的版本、单位约定、取整规则、每指标单位、说明、
  不适用/未执行项；每个指标要么有值，要么为 ``null`` 且在同文件 ``unavailable``
  中给出原因，不出现 NaN / Infinity 或把无定义值冒充 0；
- 手算覆盖多笔混合、无交易、全保本、全部盈利（总亏损为 0）、全部亏损、
  非整除比率与输入校验；``avg_trade_pnl`` 带固定说明，``closed_net_pnl`` 与
  账户口径 ``nav_total_pnl`` 分开命名；
- 集中度比率以对应最大单笔为分子、总盈利/总亏损/最大单亏绝对值为分母；
  连续盈利/亏损按落盘平仓顺序统计且被保本交易中断；持仓跨度直接聚合落盘
  ``holding_sessions`` 与 ``holding_calendar_days``，分全部/盈利/亏损求均值；
- 月历季节桶按出场会话所在交易所本地日历月跨年聚合，与逐月实际收益序列分开
  命名；去离群对盈利组和亏损绝对值组各自按 ddof=1 的均值+3×样本标准差严格
  大于阈值剔除，原始总盈利/总亏损/盈利因子保留为主。
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

import pytest

from app.services.backtest.metrics import (
    AVG_TRADE_PNL_NOTE,
    METRIC_DECIMAL_PLACES,
    METRIC_ROUNDING_MODE,
    METRIC_UNIT_CONVENTIONS,
    METRIC_UNITS,
    OUTLIER_NOTE,
    OUTLIER_SIGMA,
    SEASONAL_CALENDAR_MONTH_BUCKET_UNITS,
    SEASONAL_CALENDAR_MONTH_BUCKET_UNITS_KEY,
    SEASONAL_CALENDAR_MONTH_BUCKETS_KEY,
    SEASONAL_CALENDAR_MONTH_BUCKETS_NOTE,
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


def test_mixed_trades_metrics_match_hand_calculation() -> None:
    content = build_metrics_content(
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
    }
    assert content["unavailable"] == {}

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
    }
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
    content = build_metrics_content(trades=[])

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
    }


def test_all_breakeven_trades_count_but_are_not_win_or_loss() -> None:
    content = build_metrics_content(trades=_records(["0", "0", "0"]))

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
    content = build_metrics_content(trades=_records(["100", "200"]))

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
    content = build_metrics_content(trades=_records(["-100", "-50"]))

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
    content = build_metrics_content(trades=_records(["100", "0", "0"]))

    assert content["metrics"]["win_rate"] == "0.3333333333"
    assert content["metrics"]["avg_trade_pnl"] == "33.3333333333"
    assert content["metrics"]["closed_net_pnl"] == "100"


def test_breakeven_trade_interrupts_both_consecutive_streaks() -> None:
    content = build_metrics_content(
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
    separated = build_metrics_content(trades=_records(["10", "-5", "10"]))
    adjacent = build_metrics_content(trades=_records(["10", "10", "-5"]))

    assert separated["metrics"]["max_consecutive_wins"] == 1
    assert separated["metrics"]["max_consecutive_losses"] == 1
    assert adjacent["metrics"]["max_consecutive_wins"] == 2
    assert adjacent["metrics"]["max_consecutive_losses"] == 1


def test_holding_averages_use_recorded_spans_and_round_means() -> None:
    content = build_metrics_content(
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
        build_metrics_content(
            trades=[
                {
                    "realized_pnl": "10",
                    "outcome": "LOSS",
                }
            ]
        )
    with pytest.raises(ValueError, match="realized_pnl"):
        build_metrics_content(trades=[{"realized_pnl": "abc", "outcome": "WIN"}])
    with pytest.raises(ValueError, match="realized_pnl"):
        build_metrics_content(trades=[{"realized_pnl": 10, "outcome": "WIN"}])
    with pytest.raises(ValueError, match="有限"):
        build_metrics_content(trades=[{"realized_pnl": "NaN"}])
    with pytest.raises(ValueError, match="对象"):
        build_metrics_content(trades=["not-a-mapping"])  # type: ignore[list-item]

    valid = {
        "instrument_key": "600000.XSHG",
        "realized_pnl": "10",
        "outcome": "WIN",
        "holding_sessions": 1,
        "holding_calendar_days": 2,
        "exit_time": "2024-01-15T07:00:00+00:00",
    }
    with pytest.raises(ValueError, match="holding_sessions"):
        build_metrics_content(
            trades=[
                {
                    key: value
                    for key, value in valid.items()
                    if key != "holding_sessions"
                }
            ]
        )
    with pytest.raises(ValueError, match="holding_calendar_days"):
        build_metrics_content(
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
            build_metrics_content(trades=records)


# ------------------------------------------------------------------ 月历季节桶（#54）


def test_seasonal_month_buckets_group_by_exit_exchange_local_month_across_years() -> None:
    content = build_metrics_content(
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
    content = build_metrics_content(trades=[])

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
    equality = build_metrics_content(trades=_records(equality_values))
    assert equality["metrics"]["win_outliers_excluded"] == 0
    assert equality["metrics"]["gross_profit"] == "1100"
    assert equality["metrics"]["gross_profit_ex_outliers"] == "1100"
    assert equality["metrics"]["profit_factor_ex_outliers"] is None
    assert "离群" in equality["unavailable"]["profit_factor_ex_outliers"]

    # 把 112 换成 200：样本均值 108，样本标准差约 30.52，阈值约 199.55，
    # 200 严格大于阈值而被剔除；原始总值保持不变。
    above_values = ["99"] * 8 + ["98"] * 2 + ["200"]
    above = build_metrics_content(trades=_records(above_values))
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
    content = build_metrics_content(trades=_records(pnls))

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
    single_each = build_metrics_content(trades=_records(["1000000", "-1"]))
    assert single_each["metrics"]["win_outliers_excluded"] == 0
    assert single_each["metrics"]["loss_outliers_excluded"] == 0
    assert single_each["metrics"]["gross_profit_ex_outliers"] == "1000000"
    assert single_each["metrics"]["gross_loss_ex_outliers"] == "1"
    assert single_each["metrics"]["profit_factor_ex_outliers"] == "1000000"

    zero_std = build_metrics_content(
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
            build_metrics_content(trades=[record])
    for bad_instrument in ("600000", "600000.NOPE", 123):
        record = dict(valid)
        record["instrument_key"] = bad_instrument
        with pytest.raises(ValueError, match="instrument_key"):
            build_metrics_content(trades=[record])
    for bad_time in ("not-a-time", "2024-01-15T07:00:00", 123):
        record = dict(valid)
        record["exit_time"] = bad_time
        with pytest.raises(ValueError, match="exit_time"):
            build_metrics_content(trades=[record])
