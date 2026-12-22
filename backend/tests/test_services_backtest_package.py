"""版本化结果包与运行 manifest 测试（issue #48）。

验证六个逻辑产物（manifest.json / daily.jsonl / positions.jsonl / executions.jsonl /
trades.jsonl / metrics.json）的外部文件契约：

- 字段、版本、运行身份、显式输入与假设、规格来源、风险常数、数据快照标识、
  无复权与四项「未执行」验证均如实落盘；
- 时间统一为带偏移 UTC ISO 8601，十进制统一为规范字符串，键顺序与记录顺序稳定；
- 同一运行重复构建除 run_id / created_at 外逐字节一致，数据变化会改变快照标识；
- 无持仓 / 无成交时不编造记录或指标，未定义数值保持 JSON null 并带原因；
- 非法输入与跨字段不一致（报告行数、会话时间、初始资金、规格标的）明确拒绝。
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pytest

from app.domain.backtest import BacktestResult, DailySnapshot
from app.domain.environment import InstrumentSpec
from app.domain.strategy import (
    AccountSnapshot,
    Action,
    Close,
    Observation,
    Open,
)
from app.services.backtest import (
    ALWAYS_TRADABLE_NAME,
    ALWAYS_TRADABLE_VERSION,
    ARTIFACT_FILENAMES,
    AVG_TRADE_PNL_NOTE,
    DAILY_FILENAME,
    ENGINE_ID,
    ENGINE_VERSION,
    EXECUTION_FILENAME,
    FORMULA_VERSION,
    MANIFEST_FILENAME,
    METRICS_FILENAME,
    POSITION_FILENAME,
    RESULT_SCHEMA_VERSION,
    TRADE_FILENAME,
    InstrumentMetadata,
    InstrumentSpecPreset,
    InstrumentSpecSources,
    ResultPackage,
    RunContext,
    RunInput,
    RunResult,
    SpecFieldSource,
    build_metrics_content,
    build_result_package,
    run_daily_backtest,
)
from app.services.backtest.attribution import (
    ATTRIBUTION_VALIDATION_RULE_VERSION,
    AttributionValidation,
)
from app.services.backtest.encoding import canonical_decimal, format_utc_datetime
from app.services.market_store import MARKET_SCHEMA_VERSION, MarketStore
from tests.market_seed import write_daily_attributed

CANDIDATE_KEY = "600000.XSHG"

CANDIDATE_PRICES: dict[int, tuple[float, float, float, float]] = {
    2: (11.0, 11.5, 10.8, 11.2),
    3: (11.2, 11.8, 11.1, 11.4),
    4: (11.4, 12.0, 11.3, 11.8),
    5: (11.8, 12.2, 11.6, 12.0),
}

FIXED_RUN_ID = "run-20240105-0001"
FIXED_CREATED_AT = datetime(2024, 1, 5, 8, 30, 15, 123456, tzinfo=UTC)


def close_utc(day: int) -> datetime:
    """交易日 15:00 上海收盘 = 07:00 UTC（aware）。"""
    return datetime(2024, 1, day, 7, 0, tzinfo=UTC)


def close_naive(day: int) -> datetime:
    return datetime(2024, 1, day, 7, 0)


def daily_row(
    mic: str,
    symbol: str,
    moment: datetime,
    *,
    open_price: float = 10.05,
    high_price: float = 10.25,
    low_price: float = 9.95,
    close_price: float = 10.15,
    volume: int = 300,
    amount: float = 3045.75,
    bar_count: int = 3,
) -> tuple[Any, ...]:
    return (
        mic,
        symbol,
        moment,
        open_price,
        high_price,
        low_price,
        close_price,
        volume,
        amount,
        bar_count,
    )


def write_store_rows(
    root: Path,
    *,
    candidate_close_override: tuple[int, float] | None = None,
) -> None:
    rows: list[tuple[Any, ...]] = []
    for day in (2, 3, 4, 5):
        rows.append(daily_row("XSHG", "000300", close_naive(day)))
    for day, (open_price, high_price, low_price, close_price) in CANDIDATE_PRICES.items():
        if candidate_close_override is not None and candidate_close_override[0] == day:
            close_price = candidate_close_override[1]
        rows.append(
            daily_row(
                "XSHG",
                "600000",
                close_naive(day),
                open_price=open_price,
                high_price=high_price,
                low_price=low_price,
                close_price=close_price,
                volume=500,
                amount=close_price * 500,
            )
        )
    write_daily_attributed(root, rows)


def make_store(root: Path, **overrides: Any) -> MarketStore:
    write_store_rows(root, **overrides)
    return MarketStore(root)


def full_preset() -> InstrumentSpecPreset:
    return InstrumentSpecPreset(
        price_tick=Decimal("0.01"),
        min_trade_unit=100,
        slippage=Decimal("0.001"),
        fee_per_unit=Decimal("0.0003"),
    )


def metadata_with_tick(currency: str | None = None) -> InstrumentMetadata:
    return InstrumentMetadata(tick_size=Decimal("0.01"), lot_size=None, currency=currency)


class PartialClosePolicy:
    """开多一次后分两次平仓：先平一半，下一会话再平剩余。"""

    def __init__(self, key: str) -> None:
        self._key = key
        self.observations: list[Observation] = []

    def __call__(self, observation: Observation) -> Action:
        self.observations.append(observation)
        if len(self.observations) == 1:
            return Action(opens=(Open(self._key, Decimal("10.50")),))
        if len(self.observations) == 2 and observation.positions:
            return Action(
                closes=(
                    Close(observation.positions[0].lot_id, Decimal("0.5")),
                )
            )
        if len(self.observations) == 3 and observation.positions:
            return Action(
                closes=(Close(observation.positions[0].lot_id, Decimal("1")),)
            )
        return Action()


class PassivePolicy:
    """从不产生意图的策略。"""

    def __init__(self) -> None:
        self.observations: list[Observation] = []

    def __call__(self, observation: Observation) -> Action:
        self.observations.append(observation)
        return Action()


def make_run_input(
    policy: object,
    **overrides: object,
) -> RunInput:
    values: dict[str, object] = {
        "instrument_key": CANDIDATE_KEY,
        "start_date": date(2024, 1, 2),
        "end_date": date(2024, 1, 5),
        "initial_capital": Decimal("100000"),
        "lookback_bars": 3,
        "risk_free_rate_annual": Decimal("0.015"),
        "spec_preset": InstrumentSpecPreset(
            price_tick=None,
            min_trade_unit=100,
            slippage=Decimal("0.001"),
            fee_per_unit=Decimal("0.0003"),
        ),
        "policy": policy,
        "strategy_id": "partial-close",
        "strategy_version": "1.2.3",
        "metadata": metadata_with_tick(),
    }
    values.update(overrides)
    return RunInput(**values)  # type: ignore[arg-type]


@pytest.fixture
def store(tmp_path: Path) -> MarketStore:
    instance = make_store(tmp_path / "market")
    try:
        yield instance
    finally:
        instance.close()


def parse_json_file(text: str) -> dict[str, Any]:
    assert text.endswith("\n")
    payload = json.loads(text)
    assert isinstance(payload, dict)
    # 文本是规范化后的确定性输出：键排序、2 空格缩进、UTF-8 非 ASCII 不转义。
    expected = (
        json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            indent=2,
            allow_nan=False,
        )
        + "\n"
    )
    assert text == expected
    return payload


def parse_jsonl_file(text: str) -> list[dict[str, Any]]:
    if text == "":
        return []
    assert text.endswith("\n")
    records: list[dict[str, Any]] = []
    for line in text.splitlines():
        record = json.loads(line)
        assert isinstance(record, dict)
        expected = json.dumps(
            record,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        assert line == expected
        records.append(record)
    return records


def assert_utc_text(value: object) -> None:
    assert isinstance(value, str)
    assert value.endswith("+00:00")
    parsed = datetime.fromisoformat(value)
    assert parsed.utcoffset() == timedelta(0)


# ------------------------------------------------------------------ 完整包契约


def test_build_result_package_serializes_all_six_artifacts(store: MarketStore) -> None:
    result = run_daily_backtest(
        store,
        make_run_input(
            PartialClosePolicy(CANDIDATE_KEY),
            instrument_key=CANDIDATE_KEY,
        ),
    )
    package = build_result_package(
        result, run_id=FIXED_RUN_ID, created_at=FIXED_CREATED_AT
    )

    assert isinstance(package, ResultPackage)
    assert package.run_id == FIXED_RUN_ID
    assert package.created_at == FIXED_CREATED_AT
    assert isinstance(package.files, MappingProxyType)
    assert tuple(package.files) == ARTIFACT_FILENAMES == (
        MANIFEST_FILENAME,
        DAILY_FILENAME,
        POSITION_FILENAME,
        EXECUTION_FILENAME,
        TRADE_FILENAME,
        METRICS_FILENAME,
    )
    with pytest.raises(TypeError):
        package.files[MANIFEST_FILENAME] = "tampered"  # type: ignore[index]

    for _name, content in package.files.items():
        assert isinstance(content, str)
        assert "\r" not in content
        content.encode("utf-8")  # 全部可按 UTF-8 落盘

    manifest = parse_json_file(package.files[MANIFEST_FILENAME])
    assert manifest["schema"] == "backtest.manifest"
    assert manifest["schema_version"] == RESULT_SCHEMA_VERSION == 3
    assert manifest["formula_version"] == FORMULA_VERSION
    assert manifest["run_id"] == FIXED_RUN_ID
    assert manifest["created_at"] == "2024-01-05T08:30:15.123456+00:00"
    assert manifest["engine"] == {"id": ENGINE_ID, "version": ENGINE_VERSION}
    assert manifest["strategy"] == {
        "id": "partial-close",
        "version": "1.2.3",
        "parameters": {},
    }
    assert manifest["instrument_key"] == CANDIDATE_KEY
    assert manifest["requested_date_range"] == {
        "start_date": "2024-01-02",
        "end_date": "2024-01-05",
        "timezone": "Asia/Shanghai",
    }
    assert manifest["actual_sessions"] == {
        "first_session": "2024-01-02T07:00:00+00:00",
        "last_session": "2024-01-05T07:00:00+00:00",
        "session_count": 4,
    }
    assert manifest["initial_capital"] == "100000"
    assert manifest["lookback_bars"] == 3
    assert manifest["risk_free_rate_annual"] == "0.015"
    assert manifest["instrument_spec"] == {
        "instrument_key": CANDIDATE_KEY,
        "price_tick": "0.01",
        "min_trade_unit": 100,
        "slippage": "0.001",
        "fee_per_unit": "0.0003",
        "sources": {
            "price_tick": "metadata",
            "min_trade_unit": "preset",
            "slippage": "preset",
            "fee_per_unit": "preset",
        },
    }
    assert manifest["tradability"]["name"] == ALWAYS_TRADABLE_NAME
    assert manifest["tradability"]["version"] == ALWAYS_TRADABLE_VERSION
    assert manifest["risk_constants"] == {
        "per_trade_risk_ratio": "0.02",
        "monthly_risk_limit_ratio": "0.06",
    }
    assert manifest["market_data"]["schema_version"] == MARKET_SCHEMA_VERSION == 3
    assert manifest["market_data"]["snapshot_id"] == result.context.data_snapshot_id
    assert manifest["market_data"]["snapshot_id"].startswith("sha256:")
    assert manifest["currency"] == "CNY"
    assert manifest["currency_unavailable_reason"] is None
    assert manifest["price_adjustment"] == {
        "mode": "none",
        "description": "无复权",
    }
    assert set(manifest["unexecuted_validations"]) == {
        "monte_carlo",
        "out_of_sample",
        "small_capital_live",
        "capacity",
    }
    for stage in manifest["unexecuted_validations"].values():
        assert stage == {"status": "not_executed", "description": "未执行"}
    assert manifest["artifacts"] == {
        MANIFEST_FILENAME: {"schema": "backtest.manifest", "schema_version": 3},
        DAILY_FILENAME: {
            "schema": "backtest.daily",
            "schema_version": 3,
            "record_count": 4,
        },
        POSITION_FILENAME: {
            "schema": "backtest.position",
            "schema_version": 3,
            "record_count": 2,
        },
        EXECUTION_FILENAME: {
            "schema": "backtest.execution",
            "schema_version": 3,
            "record_count": 3,
        },
        TRADE_FILENAME: {
            "schema": "backtest.trade",
            "schema_version": 3,
            "record_count": 2,
        },
        METRICS_FILENAME: {"schema": "backtest.metrics", "schema_version": 3},
    }

    daily = parse_jsonl_file(package.files[DAILY_FILENAME])
    assert len(daily) == result.context.session_count == 4
    for index, (record, session) in enumerate(
        zip(daily, result.context.sessions, strict=True)
    ):
        assert record["schema"] == "backtest.daily"
        assert record["schema_version"] == 3
        assert record["as_of"] == session.isoformat()
        assert "positions" not in record
        assert record["initial_capital"] == "100000"
        assert isinstance(record["nav"], str)
        assert isinstance(record["realized_equity"], str)
        assert isinstance(record["daily_pnl"], str)
        assert isinstance(record["nav_drawdown_amount"], str)
        assert isinstance(record["position_qty"], int)
        if index == 0:
            assert record["nav"] == "100000"
            assert record["position_qty"] == 0
    # 第 2 个交易日收盘开仓成交，第 3 日仍持仓，第 4 日部分平仓后仍持仓，
    # 第 5 日收盘平掉剩余仓位。
    assert daily[1]["position_qty"] == 2800
    assert daily[2]["position_qty"] == 1400
    assert daily[3]["position_qty"] == 0
    assert daily[1]["daily_return"] is not None
    assert daily[1]["daily_return_unavailable_reason"] is None

    positions = parse_jsonl_file(package.files[POSITION_FILENAME])
    assert len(positions) == 2
    assert [record["as_of"] for record in positions] == [
        "2024-01-03T07:00:00+00:00",
        "2024-01-04T07:00:00+00:00",
    ]
    assert [record["lot_id"] for record in positions] == [1, 1]
    assert [record["remaining_qty"] for record in positions] == [2800, 1400]
    for record in positions:
        assert record["schema"] == "backtest.position"
        assert record["schema_version"] == 3
        assert record["instrument_key"] == CANDIDATE_KEY
        assert record["direction"] == "LONG"
        assert_utc_text(record["entry_time"])
        assert isinstance(record["entry_price"], str)
        assert isinstance(record["initial_stop"], str)
        assert isinstance(record["current_stop"], str)
        assert isinstance(record["favorable_extreme"], str)
        assert isinstance(record["mark_price"], str)
        assert isinstance(record["unrealized_pnl"], str)
        assert isinstance(record["unamortized_open_fee"], str)

    executions = parse_jsonl_file(package.files[EXECUTION_FILENAME])
    assert len(executions) == len(result.execution_ledger) == 3
    assert [record["seq"] for record in executions] == [1, 2, 3]
    assert [record["kind"] for record in executions] == ["open", "close", "close"]
    assert [record["session_ts"] for record in executions] == [
        "2024-01-03T07:00:00+00:00",
        "2024-01-04T07:00:00+00:00",
        "2024-01-05T07:00:00+00:00",
    ]
    assert [record["lot_id"] for record in executions] == [1, 1, 1]
    assert [record["qty"] for record in executions] == [2800, 1400, 1400]
    for record, event in zip(executions, result.execution_ledger, strict=True):
        assert record["schema"] == "backtest.execution"
        assert record["schema_version"] == 3
        assert record["instrument_key"] == event.instrument_key
        assert record["reason"] == event.reason
        assert record["price"] == canonical_decimal(event.price)
        assert record["fee"] == canonical_decimal(event.fee)
        assert record["realized_pnl"] == (
            None if event.realized_pnl is None else canonical_decimal(event.realized_pnl)
        )
    assert executions[0]["realized_pnl"] is None

    trades = parse_jsonl_file(package.files[TRADE_FILENAME])
    assert len(trades) == len(result.trades) == 2
    for record, trade in zip(trades, result.trades, strict=True):
        assert record["schema"] == "backtest.trade"
        assert record["schema_version"] == 3
        assert record["lot_id"] == trade.lot_id == 1
        assert record["instrument_key"] == CANDIDATE_KEY
        assert record["direction"] == "LONG"
        assert record["entry_time"] == close_utc(3).isoformat()
        assert record["exit_time"] == trade.exit_time.isoformat()
        assert record["qty"] == 1400
        assert record["entry_price"] == canonical_decimal(trade.entry_price)
        assert record["exit_price"] == canonical_decimal(trade.exit_price)
        assert record["allocated_open_fee"] == canonical_decimal(
            trade.allocated_open_fee
        )
        assert record["close_fee"] == canonical_decimal(trade.close_fee)
        assert record["realized_pnl"] == canonical_decimal(trade.realized_pnl)
        assert record["outcome"] in {"WIN", "LOSS", "BREAKEVEN"}
        assert record["holding_sessions"] == trade.holding_sessions
        assert record["holding_calendar_days"] == trade.holding_calendar_days
        assert_utc_text(record["entry_time"])
        assert_utc_text(record["exit_time"])
    assert [record["exit_time"] for record in trades] == [
        "2024-01-04T07:00:00+00:00",
        "2024-01-05T07:00:00+00:00",
    ]

    metrics = parse_json_file(package.files[METRICS_FILENAME])
    assert metrics["schema"] == "backtest.metrics"
    assert metrics["schema_version"] == 3
    assert metrics["formula_version"] == FORMULA_VERSION
    trade_pnls = [Decimal(record["realized_pnl"]) for record in trades]
    wins = [pnl for pnl in trade_pnls if pnl > 0]
    losses = [pnl for pnl in trade_pnls if pnl < 0]
    assert metrics["metrics"]["trade_count"] == len(trades) == 2
    assert metrics["metrics"]["win_count"] == len(wins)
    assert metrics["metrics"]["loss_count"] == len(losses)
    assert metrics["metrics"]["breakeven_count"] == (
        len(trades) - len(wins) - len(losses)
    )
    assert metrics["metrics"]["closed_net_pnl"] == canonical_decimal(
        sum(trade_pnls, Decimal("0"))
    )
    assert metrics["metrics"]["gross_profit"] == canonical_decimal(
        sum(wins, Decimal("0"))
    )
    assert metrics["metrics"]["gross_loss"] == canonical_decimal(
        sum((-pnl for pnl in losses), Decimal("0"))
    )
    assert set(metrics["metrics"]) == set(metrics["metric_units"])
    for key, value in metrics["metrics"].items():
        if value is None:
            assert key in metrics["unavailable"]
        else:
            assert key not in metrics["unavailable"]
    assert "0.05" in metrics["units"]["return"]
    assert metrics["rounding"]["decimal_places"] == 10
    assert metrics["notes"]["avg_trade_pnl"] == AVG_TRADE_PNL_NOTE
    assert any(item["name"] == "monte_carlo" for item in metrics["inapplicable"])
    # 账户口径与已平仓交易口径分开，且由落盘 daily/trades 复算一致。
    initial_capital = Decimal(daily[0]["initial_capital"])
    nav_last = Decimal(daily[-1]["nav"])
    assert metrics["metrics"]["nav_total_pnl"] == canonical_decimal(
        nav_last - initial_capital
    )
    expected_total_return = (
        (nav_last - initial_capital) / initial_capital
    ).quantize(Decimal("0.0000000001"), rounding=ROUND_HALF_UP)
    assert metrics["metrics"]["nav_total_return"] == canonical_decimal(
        expected_total_return
    )
    assert len(metrics["monthly_returns"]) == 1
    assert metrics["monthly_returns"][0]["month"] == "2024-01"
    assert metrics["monthly_returns"][0]["trade_count"] == len(trades)
    # 指标只依赖落盘 trades.jsonl / daily.jsonl 记录与显式无风险利率，可原样复算。
    recomputed = build_metrics_content(
        trades=trades,
        daily=daily,
        instrument_key=manifest["instrument_key"],
        risk_free_rate_annual=Decimal(manifest["risk_free_rate_annual"]),
    )
    for key, value in recomputed.items():
        assert metrics[key] == value


def test_package_metrics_use_explicit_context_risk_free_rate(
    store: MarketStore,
) -> None:
    zero_rate = run_daily_backtest(
        store,
        make_run_input(
            PartialClosePolicy(CANDIDATE_KEY),
            risk_free_rate_annual=Decimal("0"),
        ),
    )
    positive_rate = run_daily_backtest(
        store,
        make_run_input(
            PartialClosePolicy(CANDIDATE_KEY),
            risk_free_rate_annual=Decimal("0.252"),
        ),
    )
    zero_package = build_result_package(
        zero_rate, run_id=FIXED_RUN_ID, created_at=FIXED_CREATED_AT
    )
    positive_package = build_result_package(
        positive_rate, run_id=FIXED_RUN_ID, created_at=FIXED_CREATED_AT
    )
    zero_metrics = parse_json_file(zero_package.files[METRICS_FILENAME])
    positive_metrics = parse_json_file(
        positive_package.files[METRICS_FILENAME]
    )
    daily = parse_jsonl_file(zero_package.files[DAILY_FILENAME])

    assert zero_metrics["metrics"]["risk_free_rate_daily"] == "0"
    assert positive_metrics["metrics"]["risk_free_rate_daily"] == "0.001"
    assert zero_metrics["metrics"]["daily_return_sample_count"] == len(daily)
    assert positive_metrics["metrics"]["daily_return_sample_count"] == len(daily)
    for key in (
        "sharpe",
        "sortino",
        "ulcer_index",
        "ulcer_performance_index",
    ):
        assert key in zero_metrics["metrics"]
        assert key in positive_metrics["metrics"]
        if zero_metrics["metrics"][key] is None:
            assert key in zero_metrics["unavailable"]
        if positive_metrics["metrics"][key] is None:
            assert key in positive_metrics["unavailable"]


# ------------------------------------------------------------------ 确定性与空结果


def test_package_is_deterministic_except_run_identity_and_time(
    store: MarketStore,
) -> None:
    result = run_daily_backtest(store, make_run_input(PartialClosePolicy(CANDIDATE_KEY)))
    first = build_result_package(
        result, run_id=FIXED_RUN_ID, created_at=FIXED_CREATED_AT
    )
    second = build_result_package(
        result, run_id=FIXED_RUN_ID, created_at=FIXED_CREATED_AT
    )

    assert first == second
    assert first.files == second.files
    for name in ARTIFACT_FILENAMES:
        assert first.files[name] == second.files[name]

    # 缺省身份/时间生成新值；除 manifest 中的 run_id / created_at 外逐字节一致。
    default_a = build_result_package(result)
    default_b = build_result_package(result)
    assert default_a.run_id != default_b.run_id
    assert default_a.created_at.tzinfo is UTC
    assert build_result_package(result, run_id=FIXED_RUN_ID).run_id == FIXED_RUN_ID
    manifest_a = parse_json_file(default_a.files[MANIFEST_FILENAME])
    manifest_b = parse_json_file(default_b.files[MANIFEST_FILENAME])
    manifest_a.pop("run_id")
    manifest_a.pop("created_at")
    manifest_b.pop("run_id")
    manifest_b.pop("created_at")
    assert manifest_a == manifest_b
    for name in ARTIFACT_FILENAMES[1:]:
        assert default_a.files[name] == default_b.files[name]

    # 相同输入重新运行一次：数据快照标识与全部产物一致。
    rerun = run_daily_backtest(
        store, make_run_input(PartialClosePolicy(CANDIDATE_KEY))
    )
    assert rerun.context.data_snapshot_id == result.context.data_snapshot_id
    rebuilt = build_result_package(
        rerun, run_id=FIXED_RUN_ID, created_at=FIXED_CREATED_AT
    )
    for name in ARTIFACT_FILENAMES:
        assert rebuilt.files[name] == first.files[name]


def test_empty_run_keeps_six_files_and_does_not_fabricate_records_or_metrics(
    store: MarketStore,
) -> None:
    result = run_daily_backtest(
        store,
        make_run_input(
            PassivePolicy(),
            risk_free_rate_annual=Decimal("0"),
            metadata=metadata_with_tick(currency="HKD"),
        ),
    )
    package = build_result_package(
        result, run_id=FIXED_RUN_ID, created_at=FIXED_CREATED_AT
    )

    assert tuple(package.files) == ARTIFACT_FILENAMES
    daily = parse_jsonl_file(package.files[DAILY_FILENAME])
    assert len(daily) == 4
    assert all(record["position_qty"] == 0 for record in daily)
    assert package.files[POSITION_FILENAME] == ""
    assert package.files[EXECUTION_FILENAME] == ""
    assert package.files[TRADE_FILENAME] == ""

    manifest = parse_json_file(package.files[MANIFEST_FILENAME])
    assert manifest["risk_free_rate_annual"] == "0"
    assert manifest["currency"] == "HKD"
    assert manifest["currency_unavailable_reason"] is None
    assert manifest["artifacts"][POSITION_FILENAME]["record_count"] == 0
    assert manifest["artifacts"][EXECUTION_FILENAME]["record_count"] == 0
    assert manifest["artifacts"][TRADE_FILENAME]["record_count"] == 0
    metrics = parse_json_file(package.files[METRICS_FILENAME])
    assert metrics["metrics"]["trade_count"] == 0
    assert metrics["metrics"]["win_count"] == 0
    assert metrics["metrics"]["closed_net_pnl"] == "0"
    assert metrics["metrics"]["win_rate"] is None
    assert metrics["metrics"]["profit_factor"] is None
    assert metrics["unavailable"]["win_rate"]
    assert metrics["unavailable"]["profit_factor"]
    assert metrics["notes"]["avg_trade_pnl"] == AVG_TRADE_PNL_NOTE
    assert metrics["inapplicable"]


def test_data_snapshot_id_and_package_change_when_input_bars_change(
    tmp_path: Path,
) -> None:
    store_a = make_store(tmp_path / "market-a")
    store_b = make_store(
        tmp_path / "market-b", candidate_close_override=(4, 11.7)
    )
    try:
        result_a = run_daily_backtest(
            store_a, make_run_input(PartialClosePolicy(CANDIDATE_KEY))
        )
        result_b = run_daily_backtest(
            store_b, make_run_input(PartialClosePolicy(CANDIDATE_KEY))
        )
    finally:
        store_a.close()
        store_b.close()

    assert result_a.context.data_snapshot_id != result_b.context.data_snapshot_id
    package_a = build_result_package(
        result_a, run_id=FIXED_RUN_ID, created_at=FIXED_CREATED_AT
    )
    package_b = build_result_package(
        result_b, run_id=FIXED_RUN_ID, created_at=FIXED_CREATED_AT
    )
    manifest_a = parse_json_file(package_a.files[MANIFEST_FILENAME])
    manifest_b = parse_json_file(package_b.files[MANIFEST_FILENAME])
    assert manifest_a["market_data"]["snapshot_id"] == (
        result_a.context.data_snapshot_id
    )
    assert manifest_b["market_data"]["snapshot_id"] == (
        result_b.context.data_snapshot_id
    )
    assert package_a.files[DAILY_FILENAME] != package_b.files[DAILY_FILENAME]


# ------------------------------------------------------------------ 无定义数值与合成边界


def _synthetic_result(
    *,
    instrument_key: str,
    initial_capital: Decimal,
    snapshots: tuple[DailySnapshot, ...],
    metadata: InstrumentMetadata | None = None,
) -> RunResult:
    spec = InstrumentSpec(
        instrument_key=instrument_key,
        price_tick=Decimal("0.01"),
        min_trade_unit=100,
        slippage=Decimal("0.001"),
        fee_per_unit=Decimal("0.0003"),
    )
    policy = PassivePolicy()
    context = RunContext(
        instrument_key=instrument_key,
        start_date=date(2024, 1, 2),
        end_date=date(2024, 1, 2),
        initial_capital=initial_capital,
        lookback_bars=1,
        risk_free_rate_annual=Decimal("0"),
        spec_preset=full_preset(),
        policy=policy,
        strategy_id="synthetic",
        strategy_version="0",
        metadata=metadata,
        sessions=tuple(snapshot.as_of for snapshot in snapshots),
        instrument_spec=spec,
        spec_sources=InstrumentSpecSources(
            price_tick=SpecFieldSource.PRESET,
            min_trade_unit=SpecFieldSource.PRESET,
            slippage=SpecFieldSource.PRESET,
            fee_per_unit=SpecFieldSource.PRESET,
        ),
        tradability_name=ALWAYS_TRADABLE_NAME,
        tradability_version=ALWAYS_TRADABLE_VERSION,
        market_schema_version=MARKET_SCHEMA_VERSION,
        data_snapshot_id="sha256:synthetic",
        bar_attribution=(),
        attribution_validation=AttributionValidation(
            rule_version=ATTRIBUTION_VALIDATION_RULE_VERSION,
            checked_rows=0,
            batches=(),
            bar_attribution=(),
        ),
    )
    last = snapshots[-1]
    observation = Observation(
        as_of=last.as_of,
        known_at=last.as_of,
        features={},
        account=last.account,
    )
    return RunResult(
        context=context,
        backtest_result=BacktestResult(
            final_observation=observation,
            snapshots=snapshots,
        ),
    )


def _account(
    *,
    initial_capital: Decimal,
    realized_equity: Decimal,
) -> AccountSnapshot:
    return AccountSnapshot(
        initial_capital=initial_capital,
        realized_equity=realized_equity,
        available_funds=realized_equity,
        month_start_equity=initial_capital,
        monthly_limit=Decimal("0.06") * initial_capital,
        month_realized_loss=Decimal("0"),
        month_reserved_risk=Decimal("0"),
    )


def test_undefined_daily_return_is_null_with_reason_not_zero_or_nan() -> None:
    initial_capital = Decimal("100")
    day1 = close_utc(2)
    day2 = close_utc(3)
    result = _synthetic_result(
        instrument_key=CANDIDATE_KEY,
        initial_capital=initial_capital,
        snapshots=(
            DailySnapshot(
                as_of=day1,
                account=_account(
                    initial_capital=initial_capital,
                    realized_equity=Decimal("-150"),
                ),
            ),
            DailySnapshot(
                as_of=day2,
                account=_account(
                    initial_capital=initial_capital,
                    realized_equity=Decimal("-150"),
                ),
            ),
        ),
    )

    package = build_result_package(
        result, run_id=FIXED_RUN_ID, created_at=FIXED_CREATED_AT
    )
    daily = parse_jsonl_file(package.files[DAILY_FILENAME])
    assert len(daily) == 2
    # 首日前值为正：收益率有定义；第二日前值为负：收益率必须为 null 并带原因。
    assert daily[0]["daily_return"] is not None
    assert daily[0]["daily_return_unavailable_reason"] is None
    assert daily[1]["nav"] == "-150"
    assert daily[1]["daily_return"] is None
    assert "前值为非正数" in daily[1]["daily_return_unavailable_reason"]
    combined = "".join(package.files.values())
    assert "NaN" not in combined
    assert "Infinity" not in combined


def test_undefined_drawdown_and_unknown_currency_are_preserved_as_null() -> None:
    result = _synthetic_result(
        instrument_key="A50.XSES",
        initial_capital=Decimal("0"),
        snapshots=(
            DailySnapshot(
                as_of=close_utc(2),
                account=_account(
                    initial_capital=Decimal("0"),
                    realized_equity=Decimal("0"),
                ),
            ),
        ),
    )

    package = build_result_package(
        result, run_id=FIXED_RUN_ID, created_at=FIXED_CREATED_AT
    )
    manifest = parse_json_file(package.files[MANIFEST_FILENAME])
    assert manifest["currency"] is None
    assert "XSES" in manifest["currency_unavailable_reason"]
    daily = parse_jsonl_file(package.files[DAILY_FILENAME])
    assert len(daily) == 1
    assert daily[0]["daily_return"] is None
    assert daily[0]["daily_return_unavailable_reason"] is not None
    assert daily[0]["nav_drawdown_pct"] is None
    assert daily[0]["nav_drawdown_pct_unavailable_reason"] is not None
    assert daily[0]["realized_equity_drawdown_pct"] is None
    assert daily[0]["realized_equity_drawdown_pct_unavailable_reason"] is not None


# ------------------------------------------------------------------ 输入与跨字段校验


def test_package_rejects_invalid_identity_and_created_at(
    store: MarketStore,
) -> None:
    result = run_daily_backtest(store, make_run_input(PassivePolicy()))

    with pytest.raises(ValueError, match="RunResult"):
        build_result_package("not-result")  # type: ignore[arg-type]
    for bad_run_id in ("", "   ", 123):
        with pytest.raises(ValueError, match="run_id"):
            build_result_package(
                result, run_id=bad_run_id, created_at=FIXED_CREATED_AT
            )
    for bad_created_at in (
        datetime(2024, 1, 5, 8, 0),
        date(2024, 1, 5),
        "2024-01-05T08:00:00+00:00",
    ):
        with pytest.raises(ValueError, match="created_at"):
            build_result_package(
                result,
                run_id=FIXED_RUN_ID,
                created_at=bad_created_at,  # type: ignore[arg-type]
            )
    # 非 UTC 的带时区时间归一为 UTC。
    shifted = build_result_package(
        result,
        run_id=FIXED_RUN_ID,
        created_at=datetime(
            2024, 1, 5, 16, 0, tzinfo=timezone(timedelta(hours=8))
        ),
    )
    assert shifted.created_at == datetime(2024, 1, 5, 8, 0, tzinfo=UTC)
    manifest = parse_json_file(shifted.files[MANIFEST_FILENAME])
    assert manifest["created_at"] == "2024-01-05T08:00:00+00:00"


def test_package_rejects_inconsistent_context_and_report(
    store: MarketStore,
) -> None:
    result = run_daily_backtest(store, make_run_input(PassivePolicy()))

    mismatched_spec = replace(
        result.context,
        instrument_spec=replace(
            result.context.instrument_spec,
            instrument_key="600001.XSHG",
        ),
    )
    with pytest.raises(ValueError, match="不一致"):
        build_result_package(
            replace(result, context=mismatched_spec),
            run_id=FIXED_RUN_ID,
            created_at=FIXED_CREATED_AT,
        )

    shorter_snapshots = replace(
        result.backtest_result,
        snapshots=result.backtest_result.snapshots[:-1],
    )
    with pytest.raises(ValueError, match="逐日报告行数"):
        build_result_package(
            replace(result, backtest_result=shorter_snapshots),
            run_id=FIXED_RUN_ID,
            created_at=FIXED_CREATED_AT,
        )

    shifted_context = replace(
        result.context,
        sessions=(
            result.context.sessions[0] + timedelta(minutes=1),
            *result.context.sessions[1:],
        ),
    )
    with pytest.raises(ValueError, match="不一致"):
        build_result_package(
            replace(result, context=shifted_context),
            run_id=FIXED_RUN_ID,
            created_at=FIXED_CREATED_AT,
        )

    other_capital_context = replace(
        result.context, initial_capital=Decimal("200000")
    )
    with pytest.raises(ValueError, match="初始资金"):
        build_result_package(
            replace(result, context=other_capital_context),
            run_id=FIXED_RUN_ID,
            created_at=FIXED_CREATED_AT,
        )


def test_result_package_validates_files_and_identity() -> None:
    valid_files = {name: "" for name in ARTIFACT_FILENAMES}
    package = ResultPackage(
        run_id=FIXED_RUN_ID,
        created_at=FIXED_CREATED_AT,
        files=valid_files,
    )
    assert tuple(package.files) == ARTIFACT_FILENAMES
    assert isinstance(package.files, MappingProxyType)

    with pytest.raises(ValueError, match="run_id"):
        ResultPackage(run_id=" ", created_at=FIXED_CREATED_AT, files=valid_files)
    with pytest.raises(ValueError, match="created_at"):
        ResultPackage(
            run_id=FIXED_RUN_ID,
            created_at=datetime(2024, 1, 5, 8, 0),
            files=valid_files,
        )
    with pytest.raises(ValueError, match="六类产物"):
        ResultPackage(
            run_id=FIXED_RUN_ID,
            created_at=FIXED_CREATED_AT,
            files={MANIFEST_FILENAME: ""},
        )
    with pytest.raises(ValueError, match="六类产物"):
        ResultPackage(
            run_id=FIXED_RUN_ID,
            created_at=FIXED_CREATED_AT,
            files={name: "" for name in reversed(ARTIFACT_FILENAMES)},
        )
    with pytest.raises(ValueError, match="字符串"):
        ResultPackage(
            run_id=FIXED_RUN_ID,
            created_at=FIXED_CREATED_AT,
            files={**valid_files, MANIFEST_FILENAME: 1},  # type: ignore[dict-item]
        )


def test_encoding_helpers_enforce_canonical_decimal_and_utc_text() -> None:
    assert canonical_decimal(Decimal("1.2300")) == "1.23"
    assert canonical_decimal(Decimal("10.000")) == "10"
    assert canonical_decimal(Decimal("1E+2")) == "100"
    assert canonical_decimal(Decimal("1.5E-3")) == "0.0015"
    assert canonical_decimal(Decimal("0.000")) == "0"
    assert canonical_decimal(Decimal("-0.000")) == "0"
    with pytest.raises(ValueError, match="Decimal"):
        canonical_decimal(1.23)
    with pytest.raises(ValueError, match="有限"):
        canonical_decimal(Decimal("NaN"))
    with pytest.raises(ValueError, match="有限"):
        canonical_decimal(Decimal("Infinity"))

    shifted = datetime(2024, 1, 5, 15, 0, tzinfo=timezone(timedelta(hours=8)))
    assert format_utc_datetime(shifted) == "2024-01-05T07:00:00+00:00"
    with pytest.raises(ValueError, match="时区"):
        format_utc_datetime(datetime(2024, 1, 5, 7, 0))
    with pytest.raises(ValueError, match="datetime"):
        format_utc_datetime("2024-01-05T07:00:00+00:00")


# ------------------------------------------------------------------ schema v3 策略参数


def test_package_v3_serializes_sorted_effective_strategy_parameters(
    store: MarketStore,
) -> None:
    result = run_daily_backtest(
        store,
        make_run_input(
            PartialClosePolicy(CANDIDATE_KEY),
            instrument_key=CANDIDATE_KEY,
            strategy_parameters={
                "zeta": Decimal("1.500"),
                "alpha": 3,
                "beta": Decimal("10.000"),
                "gamma": -2,
            },
        ),
    )
    package = build_result_package(
        result, run_id=FIXED_RUN_ID, created_at=FIXED_CREATED_AT
    )
    manifest = parse_json_file(package.files[MANIFEST_FILENAME])

    assert manifest["schema_version"] == 3
    assert manifest["formula_version"] == "1"
    assert manifest["market_data"]["schema_version"] == 3
    parameters = manifest["strategy"]["parameters"]
    assert list(parameters) == ["alpha", "beta", "gamma", "zeta"]
    assert parameters == {
        "alpha": 3,
        "beta": "10",
        "gamma": -2,
        "zeta": "1.5",
    }
    assert type(parameters["alpha"]) is int
    assert type(parameters["gamma"]) is int
    assert type(parameters["beta"]) is str
    assert type(parameters["zeta"]) is str
    # 六个产物全部使用结果 schema v3。
    for ref in manifest["artifacts"].values():
        assert ref["schema_version"] == 3
    assert parse_json_file(package.files[METRICS_FILENAME])["schema_version"] == 3
    for name in (
        DAILY_FILENAME,
        POSITION_FILENAME,
        EXECUTION_FILENAME,
        TRADE_FILENAME,
    ):
        for record in parse_jsonl_file(package.files[name]):
            assert record["schema_version"] == 3


def test_package_v3_default_parameters_are_explicit_empty_object(
    store: MarketStore,
) -> None:
    result = run_daily_backtest(store, make_run_input(PassivePolicy()))
    package = build_result_package(
        result, run_id=FIXED_RUN_ID, created_at=FIXED_CREATED_AT
    )
    manifest = parse_json_file(package.files[MANIFEST_FILENAME])

    assert manifest["schema_version"] == 3
    assert manifest["strategy"] == {
        "id": "partial-close",
        "version": "1.2.3",
        "parameters": {},
    }


def test_snapshot_is_independent_of_strategy_parameters(store: MarketStore) -> None:
    result_a = run_daily_backtest(
        store,
        make_run_input(
            PartialClosePolicy(CANDIDATE_KEY),
            instrument_key=CANDIDATE_KEY,
            strategy_parameters={"window": 20, "ratio": Decimal("0.015")},
        ),
    )
    result_b = run_daily_backtest(
        store,
        make_run_input(
            PartialClosePolicy(CANDIDATE_KEY),
            instrument_key=CANDIDATE_KEY,
            strategy_parameters={"window": 60, "ratio": Decimal("0.03")},
        ),
    )
    assert result_a.context.data_snapshot_id == result_b.context.data_snapshot_id

    package_a = build_result_package(
        result_a, run_id="run-a", created_at=FIXED_CREATED_AT
    )
    package_b = build_result_package(
        result_b, run_id="run-b", created_at=FIXED_CREATED_AT
    )
    manifest_a = parse_json_file(package_a.files[MANIFEST_FILENAME])
    manifest_b = parse_json_file(package_b.files[MANIFEST_FILENAME])
    assert manifest_a["market_data"]["snapshot_id"] == (
        manifest_b["market_data"]["snapshot_id"]
    )
    assert manifest_a["strategy"]["parameters"] == {
        "ratio": "0.015",
        "window": 20,
    }
    assert manifest_b["strategy"]["parameters"] == {
        "ratio": "0.03",
        "window": 60,
    }
    for name in ARTIFACT_FILENAMES:
        if name == MANIFEST_FILENAME:
            continue
        assert package_a.files[name] == package_b.files[name]


@pytest.mark.parametrize(
    ("parameters", "message"),
    [
        ({"": 1}, "非空字符串"),
        ({"  ": 1}, "非空字符串"),
        ({" window": 1}, "首尾空白"),
        ({"window ": 1}, "首尾空白"),
        ({"window": True}, "整数或 Decimal"),
        ({"window": 1.5}, "整数或 Decimal"),
        ({"window": "20"}, "整数或 Decimal"),
        ({"window": Decimal("NaN")}, "有限"),
        ({"window": Decimal("Infinity")}, "有限"),
    ],
)
def test_run_input_rejects_invalid_strategy_parameters(
    parameters: dict[str, object],
    message: str,
) -> None:
    with pytest.raises(ValueError, match=message):
        make_run_input(PassivePolicy(), strategy_parameters=parameters)


def test_run_context_rejects_non_mapping_strategy_parameters(store: MarketStore) -> None:
    result = run_daily_backtest(store, make_run_input(PassivePolicy()))
    with pytest.raises(ValueError, match="映射"):
        build_result_package(
            replace(
                result,
                context=replace(
                    result.context,
                    strategy_parameters=["not", "a", "mapping"],  # type: ignore[arg-type]
                ),
            ),
            run_id=FIXED_RUN_ID,
            created_at=FIXED_CREATED_AT,
        )
