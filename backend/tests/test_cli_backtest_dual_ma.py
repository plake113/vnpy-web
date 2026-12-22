"""回测 CLI 双均线完整回测测试（issue #77）。

用临时带归属 Parquet 日线、临时 SQLite 元数据与临时结果根目录验证：

- 同一份合成行情经 CLI 使用 ``dual-ma-long`` 版本 1 完成开仓、下穿平仓与
  开盘跳空保护性止损，发布可只读查看的 v3 六文件结果包；
- 执行账本区分策略意图与实际成交：正常下穿在下一根平仓、开盘跳空止损优先于
  已排队的平仓且已结束批次只记 ``ended``、不重复成交或记账；
- 缺失批次归属时整次运行失败、不发布新结果，且不修改先前已发布的结果包；
- 结果包保持显式全可交易叠加与“真实停牌、涨跌停、T+1 等规则未验证”提示。
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from app.cli import backtest as cli
from app.domain.dual_ma_strategy import (
    DUAL_MA_LONG_STRATEGY_ID,
    DUAL_MA_LONG_STRATEGY_VERSION,
)
from tests.market_seed import write_daily, write_daily_attributed
from tests.test_cli_backtest import _run_args, install_settings, seed_database

KEY = "600000.XSHG"
RESULT_FILES = (
    "manifest.json",
    "daily.jsonl",
    "positions.jsonl",
    "executions.jsonl",
    "trades.jsonl",
    "metrics.json",
)


def close_naive(day: int) -> datetime:
    return datetime(2024, 1, day, 7, 0)


def cycle_closes() -> list[float]:
    """22 根合成日线：第 18 根上穿、第 19 根开仓、第 21 根下穿、第 22 根平仓。"""
    return [100.0] * 15 + [100.0, 100.0, 102.0, 104.0, 103.0, 102.0, 101.0]


def write_cycle_fixture(
    root: Path,
    *,
    closes: list[float] | None = None,
    overrides: dict[int, dict[str, float]] | None = None,
    attributed: bool = True,
) -> None:
    """写参考指数与候选品种同日的合成行情，可选带真实批次归属或旧式 NULL 行。"""
    values = cycle_closes() if closes is None else list(closes)
    rows: list[tuple[Any, ...]] = []
    for index, close in enumerate(values):
        day = index + 1
        ref_row = (
            "XSHG",
            "000300",
            close_naive(day),
            10.0,
            10.2,
            9.9,
            10.1,
            100,
            1010.0,
            3,
        )
        override = (overrides or {}).get(index, {})
        open_price = override.get("open", close)
        high_price = override.get("high", close + 1.0)
        low_price = override.get("low", close - 1.0)
        close_price = override.get("close", close)
        candidate_row = (
            "XSHG",
            "600000",
            close_naive(day),
            open_price,
            high_price,
            low_price,
            close_price,
            10000,
            close_price * 10000,
            3,
        )
        rows.extend((ref_row, candidate_row))
    if attributed:
        write_daily_attributed(root, rows)
    else:
        write_daily(root, rows)


def _dual_ma_args(
    market_root: Path,
    output_root: Path,
) -> list[str]:
    return _run_args(
        market_root,
        output_root,
        start_date="2024-01-01",
        end_date="2024-01-22",
        lookback_bars="4",
        slippage="0",
        fee_per_unit="0",
        strategy_id=DUAL_MA_LONG_STRATEGY_ID,
        strategy_version=DUAL_MA_LONG_STRATEGY_VERSION,
    ) + [
        "--strategy-param",
        "fast_period=2",
        "--strategy-param",
        "slow_period=3",
    ]


def _manifest(directory: Path) -> dict[str, Any]:
    payload = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    assert isinstance(payload, dict)
    return payload


def _jsonl(path: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line
    ]


def _snapshot_files(directory: Path) -> dict[str, bytes]:
    return {
        name: (directory / name).read_bytes()
        for name in RESULT_FILES
    }


@pytest.fixture
def cli_context(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Path, Path]:
    market_root = tmp_path / "market"
    write_cycle_fixture(market_root)
    url = seed_database(tmp_path)
    install_settings(monkeypatch, database_url=url, market_root=market_root)
    return market_root, tmp_path


def test_cli_dual_ma_publishes_viewable_v3_with_normal_cross_down_exit(
    cli_context: tuple[Path, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, tmp_path = cli_context
    output_root = tmp_path / "results"

    assert cli.main(_dual_ma_args(market_root, output_root)) == 0
    output = capsys.readouterr().out
    assert f"策略：{DUAL_MA_LONG_STRATEGY_ID}（版本 {DUAL_MA_LONG_STRATEGY_VERSION}）" in output
    assert "策略参数：fast_period=2，slow_period=3" in output
    assert "交易笔数：1" in output

    directories = list(output_root.iterdir())
    assert len(directories) == 1
    directory = directories[0]
    manifest = _manifest(directory)
    assert manifest["schema_version"] == 3
    assert manifest["formula_version"] == "1"
    assert manifest["strategy"] == {
        "id": DUAL_MA_LONG_STRATEGY_ID,
        "version": DUAL_MA_LONG_STRATEGY_VERSION,
        "parameters": {"fast_period": 2, "slow_period": 3},
    }
    assert manifest["tradability"] == {
        "name": "AlwaysTradable",
        "version": "1",
        "note": "显式全可交易 overlay：真实停牌、涨跌停、T+1 等规则未验证",
    }
    assert manifest["validation"]["rule_version"] == "1"
    assert manifest["validation"]["checked_rows"] == 22

    executions = _jsonl(directory / "executions.jsonl")
    assert [event["kind"] for event in executions] == ["open", "close"]
    opened, closed = executions
    assert opened["instrument_key"] == KEY
    assert opened["price"] == "104"
    assert opened["reason"] is None
    assert closed["instrument_key"] == KEY
    assert closed["reason"] == "策略全量平仓"
    assert closed["price"] == "101"
    assert closed["lot_id"] == opened["lot_id"]
    assert closed["qty"] == opened["qty"]
    assert opened["qty"] > 0
    expected_pnl = (
        (101 - 104) * int(opened["qty"])
    )
    assert closed["realized_pnl"] == str(expected_pnl)

    trades = _jsonl(directory / "trades.jsonl")
    assert len(trades) == 1
    assert trades[0]["lot_id"] == opened["lot_id"]
    assert trades[0]["entry_price"] == "104"
    assert trades[0]["exit_price"] == "101"
    assert trades[0]["realized_pnl"] == str(expected_pnl)
    assert trades[0]["outcome"] == "LOSS"

    # 结果包可离线查看，不要求行情库或数据库可用。
    assert cli.main(["show", str(directory)]) == 0
    shown = capsys.readouterr().out
    assert "策略参数：fast_period=2，slow_period=3" in shown
    assert "已平仓交易：1 笔" in shown


def test_cli_dual_ma_gap_stop_takes_priority_and_missing_attribution_fails(
    cli_context: tuple[Path, Path],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    attributed_root, tmp_path = cli_context
    gap_root = tmp_path / "market-gap"
    write_cycle_fixture(
        gap_root,
        overrides={
            21: {"open": 95.0, "high": 96.0, "low": 94.0, "close": 95.0},
        },
    )
    output_root = tmp_path / "results"

    assert cli.main(_dual_ma_args(gap_root, output_root)) == 0
    capsys.readouterr()
    directory = next(iter(output_root.iterdir()))
    executions = _jsonl(directory / "executions.jsonl")
    assert [event["kind"] for event in executions] == [
        "open",
        "stop_loss",
        "ended",
    ]
    _, stopped, ended = executions
    assert stopped["reason"] == "开盘跳空触发保护性止损"
    assert stopped["price"] == "95"
    assert stopped["qty"] == executions[0]["qty"]
    assert ended["lot_id"] == stopped["lot_id"]
    assert ended["reason"] == "批次已结束"
    assert ended["price"] is None
    assert ended["qty"] is None
    assert ended["fee"] is None
    assert ended["realized_pnl"] is None
    trades = _jsonl(directory / "trades.jsonl")
    assert len(trades) == 1
    assert trades[0]["exit_price"] == "95"
    assert trades[0]["outcome"] == "LOSS"

    before = {
        path.name: _snapshot_files(path)
        for path in output_root.iterdir()
    }

    # 缺失批次归属的候选行情：整次运行失败且不发布新结果，已发布包字节不变。
    missing_root = tmp_path / "market-missing-attribution"
    write_cycle_fixture(missing_root, attributed=False)
    exit_code = cli.main(_dual_ma_args(missing_root, output_root))
    assert exit_code == 1
    error = capsys.readouterr().err
    assert "ingest_batch_id" in error
    assert "归属" in error

    after = {
        path.name: _snapshot_files(path)
        for path in output_root.iterdir()
    }
    assert after == before
    assert len(after) == 1
