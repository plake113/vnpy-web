"""指标容器与已平仓交易基础统计测试（issue #52）。

验证 ``metrics.json`` 的统一口径契约与首批 A 组 / 基础交易指标：

- 指标只读取已落盘的 ``trades.jsonl`` 记录形态（记录字典，十进制为规范字符串），
  仅统计平仓交易；盈利/亏损/保本按净盈亏与 0 比较分类，保本计入总笔数；
- 文件内容包含口径/公式版本之外的版本、单位约定、取整规则、每指标单位、说明、
  不适用/未执行项；每个指标要么有值，要么为 ``null`` 且在同文件 ``unavailable``
  中给出原因，不出现 NaN / Infinity 或把无定义值冒充 0；
- 手算覆盖多笔混合、无交易、全保本、全部盈利（总亏损为 0）、全部亏损、
  非整除比率与输入校验；``avg_trade_pnl`` 带固定说明，``closed_net_pnl`` 与
  账户口径 ``nav_total_pnl`` 分开命名。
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
    build_metrics_content,
)


def _outcome_for(pnl: str) -> str:
    value = Decimal(pnl)
    if value > 0:
        return "WIN"
    if value < 0:
        return "LOSS"
    return "BREAKEVEN"


def _records(pnls: list[str]) -> list[dict[str, Any]]:
    """构造与 ``trades.jsonl`` 行一致的记录字典（只保留指标所需字段）。"""
    return [
        {
            "schema": "backtest.trade",
            "schema_version": 1,
            "lot_id": index,
            "realized_pnl": pnl,
            "outcome": _outcome_for(pnl),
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
        trades=_records(["100", "50", "-30", "-70", "0"])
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
    }
    assert content["unavailable"] == {}

    # 文件顶部契约：单位约定、每指标单位、取整规则与说明。
    assert content["units"] == dict(METRIC_UNIT_CONVENTIONS)
    assert content["metric_units"] == dict(METRIC_UNITS)
    for unit_key in ("amount", "count", "price", "quantity", "return", "ratio"):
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
    assert set(content["metric_units"]) == set(content["metrics"])
    assert content["rounding"]["mode"] == METRIC_ROUNDING_MODE == "ROUND_HALF_UP"
    assert content["rounding"]["decimal_places"] == METRIC_DECIMAL_PLACES == 10
    assert content["notes"] == {"avg_trade_pnl": AVG_TRADE_PNL_NOTE}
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
    for key in (
        "win_rate",
        "profit_factor",
        "avg_trade_pnl",
        "avg_win",
        "avg_loss",
        "payoff_ratio",
        "max_single_win",
        "max_single_loss",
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
    }
    assert content["unavailable"]["profit_factor"]
    assert content["unavailable"]["avg_win"]
    assert content["unavailable"]["avg_loss"]
    assert content["unavailable"]["payoff_ratio"]
    assert content["unavailable"]["max_single_win"]
    assert content["unavailable"]["max_single_loss"]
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
    for key in (
        "profit_factor",
        "avg_loss",
        "payoff_ratio",
        "max_single_loss",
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
    for key in ("avg_win", "payoff_ratio", "max_single_win"):
        _assert_null_with_reason(content, key)


def test_non_terminating_ratios_use_fixed_decimal_places_and_rounding() -> None:
    content = build_metrics_content(trades=_records(["100", "0", "0"]))

    assert content["metrics"]["win_rate"] == "0.3333333333"
    assert content["metrics"]["avg_trade_pnl"] == "33.3333333333"
    assert content["metrics"]["closed_net_pnl"] == "100"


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
