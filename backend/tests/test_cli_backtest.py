"""回测 CLI ``run`` 子命令测试（issue #50）。

用临时 Parquet 日线行情、临时 SQLite ``instruments`` 元数据与临时结果根目录跑通
真实日线链路，验证：

- 全部必需参数必须显式给出（无风险利率可显式给 0，无隐式默认），``price_tick``
  缺省时取元数据、显式给出时校验冲突；
- 成功退出码为 0，打印实际首末区间、初始/期末净值、交易/成交笔数、当前指标摘要
  与最终结果目录，结果目录含六类完整产物且由内置冒烟策略产生真实成交；
- 参数非法、非交易日端点、数据对齐失败、规格冲突与发布失败均返回非零与可读
  错误消息，且结果根目录下不留下最终结果目录。
"""

from __future__ import annotations

import asyncio
import json
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

import app.services.backtest.publish as publish_module
from app.cli import backtest as cli
from app.crud.instruments import ensure_instrument
from app.models import Base
from tests.market_seed import write_daily_attributed

KEY = "600000.XSHG"


def close_naive(day: int) -> datetime:
    return datetime(2024, 1, day, 7, 0)


def write_market_fixture(
    root: Path,
    *,
    sessions: int = 18,
    skip_candidate_day: int | None = None,
    invalid_ohlc_day: int | None = None,
) -> None:
    """写参考指数与候选品种各 ``sessions`` 天的温和上涨日线。"""
    rows: list[tuple[Any, ...]] = []
    for index in range(sessions):
        day = index + 1
        rows.append(
            (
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
        )
        open_price = 10.0 + 0.1 * index
        high_price = open_price + 0.3
        low_price = open_price - 0.2
        close_price = open_price + 0.1
        if invalid_ohlc_day == day:
            close_price = high_price + 1.0
        if skip_candidate_day != day:
            rows.append(
                (
                    "XSHG",
                    "600000",
                    close_naive(day),
                    open_price,
                    high_price,
                    low_price,
                    close_price,
                    500,
                    close_price * 500,
                    3,
                )
            )
    write_daily_attributed(root, rows)


async def _seed_database_async(
    db_path: Path,
    *,
    insert: bool,
    tick_size: Decimal | None,
    lot_size: int | None,
) -> None:
    url = f"sqlite+aiosqlite:///{db_path.as_posix()}"
    engine = create_async_engine(url)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        session_factory = async_sessionmaker(
            engine,
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
        )
        if insert:
            async with session_factory() as session:
                await ensure_instrument(
                    session,
                    mic="XSHG",
                    symbol="600000",
                    asset_class="EQUITY",
                    instrument_type="COMMON_STOCK",
                    source="test",
                    tick_size=tick_size,
                    lot_size=lot_size,
                )
                await session.commit()
    finally:
        await engine.dispose()


def seed_database(
    tmp_path: Path,
    *,
    insert: bool = True,
    tick_size: Decimal | None = Decimal("0.01"),
    lot_size: int | None = None,
) -> str:
    db_path = tmp_path / "app.db"
    asyncio.run(
        _seed_database_async(
            db_path,
            insert=insert,
            tick_size=tick_size,
            lot_size=lot_size,
        )
    )
    return f"sqlite+aiosqlite:///{db_path.as_posix()}"


def _run_args(
    market_root: Path,
    output_root: Path,
    **overrides: str | None,
) -> list[str]:
    """构造一组完整的显式 ``run`` 参数；``overrides`` 按形参名覆盖/删除选项。"""
    values: dict[str, str | None] = {
        "--instrument-key": KEY,
        "--start-date": "2024-01-01",
        "--end-date": "2024-01-18",
        "--initial-capital": "100000",
        "--lookback-bars": "15",
        "--risk-free-rate-annual": "0",
        "--min-trade-unit": "100",
        "--slippage": "0.001",
        "--fee-per-unit": "0.0003",
        "--price-tick": None,
        "--output-root": str(output_root),
        "--market-root": str(market_root),
    }
    for key, value in overrides.items():
        flag = f"--{key.replace('_', '-')}"
        if value is None:
            values.pop(flag, None)
        else:
            values[flag] = value
    args: list[str] = ["run"]
    for flag, value in values.items():
        if value is not None:
            args.extend([flag, value])
    return args


def install_settings(
    monkeypatch: pytest.MonkeyPatch,
    *,
    database_url: str,
    market_root: Path,
) -> None:
    settings = SimpleNamespace(
        database_url=database_url,
        market_root=market_root,
    )
    monkeypatch.setattr(cli, "get_settings", lambda: settings)


@pytest.fixture
def cli_context(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Path, Path]:
    market_root = tmp_path / "market"
    write_market_fixture(market_root)
    url = seed_database(tmp_path)
    install_settings(monkeypatch, database_url=url, market_root=market_root)
    return market_root, tmp_path / "results"


# ------------------------------------------------------------------ 参数解析


def test_parser_accepts_explicit_zero_risk_free_and_optional_price_tick(
    tmp_path: Path,
) -> None:
    args = cli.build_parser().parse_args(
        _run_args(tmp_path / "market", tmp_path / "results")
    )

    assert args.command == "run"
    assert args.instrument_key == KEY
    assert args.start_date == date(2024, 1, 1)
    assert args.end_date == date(2024, 1, 18)
    assert args.initial_capital == Decimal("100000")
    assert args.lookback_bars == 15
    assert args.risk_free_rate_annual == Decimal("0")
    assert args.min_trade_unit == 100
    assert args.slippage == Decimal("0.001")
    assert args.fee_per_unit == Decimal("0.0003")
    assert args.price_tick is None


@pytest.mark.parametrize(
    "flag",
    [
        "--instrument-key",
        "--start-date",
        "--end-date",
        "--initial-capital",
        "--lookback-bars",
        "--risk-free-rate-annual",
        "--min-trade-unit",
        "--slippage",
        "--fee-per-unit",
        "--output-root",
    ],
)
def test_run_requires_every_explicit_parameter(
    tmp_path: Path, flag: str
) -> None:
    output_root = tmp_path / "results"
    args = _run_args(tmp_path / "market", output_root)
    index = args.index(flag)
    missing = args[:index] + args[index + 2 :]

    with pytest.raises(SystemExit) as exc_info:
        cli.main(missing)

    assert exc_info.value.code != 0
    # 参数缺失在解析阶段拒绝，不创建结果根目录或最终结果目录。
    assert not output_root.exists()


@pytest.mark.parametrize("value", ["", "abc", "NaN", "Infinity", "-Infinity"])
def test_parser_rejects_invalid_decimal_parameters(tmp_path: Path, value: str) -> None:
    output_root = tmp_path / "results"
    args = _run_args(
        tmp_path / "market",
        output_root,
        risk_free_rate_annual=value,
    )

    with pytest.raises(SystemExit) as exc_info:
        cli.main(args)

    assert exc_info.value.code == 2
    assert not output_root.exists()


# ------------------------------------------------------------------ 成功路径


def test_run_success_prints_summary_and_publishes_complete_package(
    cli_context: tuple[Path, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, output_root = cli_context

    exit_code = cli.main(_run_args(market_root, output_root))

    assert exit_code == 0
    output = capsys.readouterr().out
    directories = list(output_root.iterdir())
    assert len(directories) == 1
    directory = directories[0]
    assert sorted(path.name for path in directory.iterdir()) == sorted(
        [
            "manifest.json",
            "daily.jsonl",
            "positions.jsonl",
            "executions.jsonl",
            "trades.jsonl",
            "metrics.json",
        ]
    )
    manifest = json.loads(
        (directory / "manifest.json").read_text(encoding="utf-8")
    )
    daily = [
        json.loads(line)
        for line in (directory / "daily.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    trades = [
        json.loads(line)
        for line in (directory / "trades.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    executions = [
        json.loads(line)
        for line in (directory / "executions.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]

    assert manifest["strategy"] == {"id": "smoke-long", "version": "1", "parameters": {}}
    assert manifest["instrument_key"] == KEY
    assert manifest["risk_free_rate_annual"] == "0"
    assert manifest["initial_capital"] == "100000"
    assert manifest["instrument_spec"]["price_tick"] == "0.01"
    assert manifest["instrument_spec"]["min_trade_unit"] == 100
    assert manifest["instrument_spec"]["sources"]["price_tick"] == "metadata"
    assert manifest["instrument_spec"]["sources"]["min_trade_unit"] == "preset"
    assert manifest["instrument_spec"]["sources"]["slippage"] == "preset"
    assert manifest["instrument_spec"]["sources"]["fee_per_unit"] == "preset"
    assert manifest["tradability"]["name"] == "AlwaysTradable"
    assert manifest["actual_sessions"] == {
        "first_session": "2024-01-01T07:00:00+00:00",
        "last_session": "2024-01-18T07:00:00+00:00",
        "session_count": 18,
    }
    assert len(daily) == 18
    assert [event["kind"] for event in executions] == ["open", "close"]
    assert len(trades) == 1

    # 摘要来自已落盘产物，不重复计算。
    assert "运行完成" in output
    assert "结果 schema 版本：3（口径/公式版本：1）" in output
    assert (
        "实际区间：2024-01-01T07:00:00+00:00 → 2024-01-18T07:00:00+00:00"
        "（18 个交易日）"
    ) in output
    assert "初始资金：100000" in output
    assert f"期末净值：{daily[-1]['nav']}" in output
    assert "交易笔数：1" in output
    assert "成交笔数：2" in output
    assert "指标摘要：" in output
    assert f"结果目录：{directory}" in output


def test_run_reads_price_tick_from_metadata_when_not_given(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root = tmp_path / "market"
    write_market_fixture(market_root)
    url = seed_database(tmp_path, tick_size=Decimal("0.01"))
    install_settings(monkeypatch, database_url=url, market_root=market_root)
    output_root = tmp_path / "results"

    exit_code = cli.main(_run_args(market_root, output_root))

    assert exit_code == 0
    directory = next(output_root.iterdir())
    manifest = json.loads(
        (directory / "manifest.json").read_text(encoding="utf-8")
    )
    assert manifest["instrument_spec"]["price_tick"] == "0.01"
    assert manifest["instrument_spec"]["sources"]["price_tick"] == "metadata"
    # 元数据 tick_size 同时供内置冒烟策略使用，产生真实成交。
    assert "交易笔数：1" in capsys.readouterr().out


def test_run_uses_explicit_price_tick_when_metadata_row_is_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    market_root = tmp_path / "market"
    write_market_fixture(market_root)
    url = seed_database(tmp_path, insert=False)
    install_settings(monkeypatch, database_url=url, market_root=market_root)
    output_root = tmp_path / "results"

    exit_code = cli.main(
        _run_args(market_root, output_root, price_tick="0.01")
    )

    assert exit_code == 0
    directory = next(output_root.iterdir())
    manifest = json.loads(
        (directory / "manifest.json").read_text(encoding="utf-8")
    )
    assert manifest["instrument_spec"]["price_tick"] == "0.01"
    assert manifest["instrument_spec"]["sources"]["price_tick"] == "preset"


# ------------------------------------------------------------------ 错误路径


def test_run_without_metadata_row_or_price_tick_fails_without_result_directory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root = tmp_path / "market"
    write_market_fixture(market_root)
    url = seed_database(tmp_path, insert=False)
    install_settings(monkeypatch, database_url=url, market_root=market_root)
    output_root = tmp_path / "results"

    exit_code = cli.main(_run_args(market_root, output_root))

    assert exit_code == 1
    error = capsys.readouterr().err
    assert "price_tick" in error
    assert not output_root.exists() or list(output_root.iterdir()) == []


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"price_tick": "0.001"}, "price_tick"),
        ({}, "min_trade_unit"),
    ],
)
def test_run_rejects_spec_conflict_with_metadata(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    overrides: dict[str, str],
    message: str,
) -> None:
    market_root = tmp_path / "market"
    write_market_fixture(market_root)
    url = seed_database(
        tmp_path,
        tick_size=Decimal("0.01"),
        lot_size=100,
    )
    install_settings(monkeypatch, database_url=url, market_root=market_root)
    output_root = tmp_path / "results"
    args_overrides: dict[str, str] = dict(overrides)
    if message == "min_trade_unit":
        args_overrides["min_trade_unit"] = "200"

    exit_code = cli.main(
        _run_args(market_root, output_root, **args_overrides)
    )

    assert exit_code == 1
    error = capsys.readouterr().err
    assert message in error
    assert "不一致" in error
    assert not output_root.exists() or list(output_root.iterdir()) == []


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"initial_capital": "0"}, "initial_capital"),
        ({"end_date": "2024-01-20"}, "不是参考交易日历的交易日"),
        ({"start_date": "2023-12-31"}, "不是参考交易日历的交易日"),
        ({"slippage": "-0.001"}, "slippage"),
        ({"fee_per_unit": "-0.001"}, "fee_per_unit"),
    ],
)
def test_run_rejects_invalid_inputs_without_result_directory(
    cli_context: tuple[Path, Path],
    capsys: pytest.CaptureFixture[str],
    overrides: dict[str, str],
    message: str,
) -> None:
    market_root, output_root = cli_context

    exit_code = cli.main(_run_args(market_root, output_root, **overrides))

    assert exit_code == 1
    assert message in capsys.readouterr().err
    assert not output_root.exists() or list(output_root.iterdir()) == []


def test_run_rejects_data_alignment_error_without_result_directory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root = tmp_path / "market"
    write_market_fixture(market_root, skip_candidate_day=10)
    url = seed_database(tmp_path)
    install_settings(monkeypatch, database_url=url, market_root=market_root)
    output_root = tmp_path / "results"

    exit_code = cli.main(_run_args(market_root, output_root))

    assert exit_code == 1
    error = capsys.readouterr().err
    assert "缺少交易日 bar" in error
    assert not output_root.exists() or list(output_root.iterdir()) == []


def test_run_rejects_invalid_ohlc_without_result_directory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root = tmp_path / "market"
    write_market_fixture(market_root, invalid_ohlc_day=10)
    url = seed_database(tmp_path)
    install_settings(monkeypatch, database_url=url, market_root=market_root)
    output_root = tmp_path / "results"

    exit_code = cli.main(_run_args(market_root, output_root))

    assert exit_code == 1
    error = capsys.readouterr().err
    assert "OHLC 价格关系非法" in error
    assert KEY in error
    assert "2024-01-10T07:00:00" in error
    assert "close=" in error and "high=" in error
    assert "low=" in error and "open=" in error
    assert not output_root.exists() or list(output_root.iterdir()) == []


def test_run_publish_failure_returns_nonzero_without_final_directory(
    cli_context: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, output_root = cli_context

    def failing_write(path: Path, content: str) -> None:
        raise OSError("injected publish failure")

    monkeypatch.setattr(publish_module, "_write_artifact", failing_write)

    exit_code = cli.main(_run_args(market_root, output_root))

    assert exit_code == 1
    assert "injected publish failure" in capsys.readouterr().err
    assert output_root.is_dir()
    assert list(output_root.iterdir()) == []
