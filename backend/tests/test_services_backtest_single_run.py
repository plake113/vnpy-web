"""单次日线回测共享运行与出包路径测试（issue #115，BT02）。

验证命令行与另一个调用方共用同一份配置校验、规格解析、日线引擎、打包与发布路径：

- 同一份样例 A 经 CLI 与共享入口运行，交易规格、日历、行情快照、执行事件、指标与
  v3 六类产物一致，仅运行标识与生成时刻不同；
- 调用方可在发布前取得完整六文件包并显式指定运行标识，发布后才写入结果根；
- 缺失行情归属或发布失败时不产生半包、不覆盖已有结果，准备好的包仍可再次发布。
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

import app.services.backtest.publish as publish_module
from app.cli import backtest as cli
from app.domain.dual_ma_strategy import (
    DUAL_MA_LONG_STRATEGY_ID,
    DUAL_MA_LONG_STRATEGY_VERSION,
)
from app.services.backtest import (
    ARTIFACT_FILENAMES,
    DAILY_FILENAME,
    EXECUTION_FILENAME,
    MANIFEST_FILENAME,
    METRICS_FILENAME,
    POSITION_FILENAME,
    TRADE_FILENAME,
    ExplicitBacktestConfig,
    InstrumentMetadata,
    PreparedSingleBacktest,
    ValidatedBacktestConfiguration,
    prepare_single_backtest,
    publish_prepared_single_backtest,
)
from app.services.market_store import MarketStore
from tests.market_seed import write_daily, write_daily_attributed
from tests.test_cli_backtest import _run_args, install_settings, seed_database

KEY = "600000.XSHG"
PARENT_SPEC_CLOSES = [100.0] * 10 + [98.0] * 5 + [99.0] * 5 + [102.0] * 4
FIXED_CREATED_AT = datetime(2024, 2, 1, 0, 30, 15, 123456, tzinfo=UTC)


def close_naive(day: int) -> datetime:
    return datetime(2024, 1, day, 7, 0)


def _parent_spec_rows() -> list[tuple[Any, ...]]:
    rows: list[tuple[Any, ...]] = []
    for index, close in enumerate(PARENT_SPEC_CLOSES):
        day = index + 1
        for symbol in ("000300", "600000"):
            rows.append(
                (
                    "XSHG",
                    symbol,
                    close_naive(day),
                    close,
                    close + 1.0,
                    close - 1.0,
                    close,
                    10000,
                    close * 10000,
                    3,
                )
            )
    return rows


def write_parent_spec_market(root: Path) -> None:
    """写入样例 A 的 24 会话合成行情，带有效批次归属。"""
    write_daily_attributed(root, _parent_spec_rows())


def write_unattributed_market(root: Path) -> None:
    """写入同一份行情但所有行缺失批次归属（旧式 NULL 行）。"""
    write_daily(root, _parent_spec_rows())


def sample_a_config(**overrides: object) -> ExplicitBacktestConfig:
    values: dict[str, object] = {
        "strategy_id": DUAL_MA_LONG_STRATEGY_ID,
        "strategy_version": DUAL_MA_LONG_STRATEGY_VERSION,
        "strategy_parameters": {"fast_period": 5, "slow_period": 20},
        "instrument_key": KEY,
        "start_date": date(2024, 1, 1),
        "end_date": date(2024, 1, 24),
        "initial_capital": Decimal("100000"),
        "lookback_bars": 21,
        "risk_free_rate_annual": Decimal("0"),
        "min_trade_unit": 100,
        "price_tick": Decimal("0.01"),
        "slippage": Decimal("0"),
        "fee_per_unit": Decimal("0"),
    }
    values.update(overrides)
    return ExplicitBacktestConfig(**values)  # type: ignore[arg-type]


def sample_a_cli_args(
    market_root: Path,
    output_root: Path,
    *,
    fast_period: int = 5,
) -> list[str]:
    return _run_args(
        market_root,
        output_root,
        start_date="2024-01-01",
        end_date="2024-01-24",
        initial_capital="100000",
        lookback_bars="21",
        risk_free_rate_annual="0",
        min_trade_unit="100",
        slippage="0",
        fee_per_unit="0",
        price_tick="0.01",
        strategy_id=DUAL_MA_LONG_STRATEGY_ID,
        strategy_version=DUAL_MA_LONG_STRATEGY_VERSION,
    ) + [
        "--strategy-param",
        f"fast_period={fast_period}",
        "--strategy-param",
        "slow_period=20",
    ]


def sample_metadata() -> InstrumentMetadata:
    return InstrumentMetadata(
        tick_size=Decimal("0.01"),
        lot_size=None,
        currency="CNY",
    )


def _read_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(payload, dict)
    return payload


def _file_bytes(directory: Path) -> dict[str, bytes]:
    return {name: (directory / name).read_bytes() for name in ARTIFACT_FILENAMES}


def _prepare(
    market_root: Path,
    *,
    configuration: ExplicitBacktestConfig | ValidatedBacktestConfiguration | None = None,
    metadata: InstrumentMetadata | None = None,
    run_id: str | None = None,
    created_at: datetime | None = None,
) -> PreparedSingleBacktest:
    store = MarketStore(market_root)
    try:
        return prepare_single_backtest(
            store,
            sample_a_config() if configuration is None else configuration,
            metadata=sample_metadata() if metadata is None else metadata,
            run_id=run_id,
            created_at=created_at,
        )
    finally:
        store.close()


@pytest.fixture
def cli_context(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Path, str]:
    market_root = tmp_path / "market"
    write_parent_spec_market(market_root)
    database_url = seed_database(tmp_path)
    install_settings(
        monkeypatch,
        database_url=database_url,
        market_root=market_root,
    )
    return market_root, database_url


# ------------------------------------------------------------------ CLI 基线对照


def test_shared_path_matches_cli_baseline_for_sample_a(
    cli_context: tuple[Path, str],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, _url = cli_context
    cli_root = tmp_path / "cli-results"
    shared_root = tmp_path / "shared-results"

    assert cli.main(sample_a_cli_args(market_root, cli_root)) == 0
    capsys.readouterr()
    cli_directory = next(iter(cli_root.iterdir()))

    metadata = InstrumentMetadata(
        tick_size=Decimal("0.01"),
        lot_size=None,
        currency="CNY",
    )
    store = MarketStore(market_root)
    try:
        prepared = prepare_single_backtest(
            store,
            sample_a_config(),
            metadata=metadata,
            run_id="shared-sample-a-001",
            created_at=FIXED_CREATED_AT,
        )
    finally:
        store.close()
    assert isinstance(prepared, PreparedSingleBacktest)
    assert isinstance(prepared.configuration, ValidatedBacktestConfiguration)
    assert prepared.package.run_id == "shared-sample-a-001"
    assert prepared.result.context.instrument_spec == prepared.resolved_spec.spec
    assert prepared.result.context.session_count == 24

    shared_directory = publish_prepared_single_backtest(prepared, shared_root)

    for directory in (cli_directory, shared_directory):
        assert sorted(path.name for path in directory.iterdir()) == sorted(
            ARTIFACT_FILENAMES
        )

    cli_manifest = _read_json(cli_directory / MANIFEST_FILENAME)
    shared_manifest = _read_json(shared_directory / MANIFEST_FILENAME)
    assert shared_manifest["run_id"] == "shared-sample-a-001"
    assert shared_manifest["created_at"] == FIXED_CREATED_AT.isoformat()
    for manifest in (cli_manifest, shared_manifest):
        assert manifest["schema_version"] == 3
        assert manifest["strategy"] == {
            "id": DUAL_MA_LONG_STRATEGY_ID,
            "version": DUAL_MA_LONG_STRATEGY_VERSION,
            "parameters": {"fast_period": 5, "slow_period": 20},
        }
        assert manifest["actual_sessions"]["session_count"] == 24
        assert manifest["lookback_bars"] == 21
        assert manifest["instrument_spec"]["price_tick"] == "0.01"
        assert manifest["instrument_spec"]["min_trade_unit"] == 100
        assert manifest["instrument_spec"]["slippage"] == "0"
        assert manifest["instrument_spec"]["fee_per_unit"] == "0"
        manifest.pop("run_id")
        manifest.pop("created_at")
    assert shared_manifest == cli_manifest
    assert (
        prepared.result.context.data_snapshot_id
        == cli_manifest["market_data"]["snapshot_id"]
    )
    for name in (
        DAILY_FILENAME,
        POSITION_FILENAME,
        EXECUTION_FILENAME,
        TRADE_FILENAME,
        METRICS_FILENAME,
    ):
        assert (shared_directory / name).read_bytes() == (
            cli_directory / name
        ).read_bytes()
    # 样例 A 首次开仓事件确实来自同一份执行账本。
    executions = [
        json.loads(line)
        for line in (shared_directory / EXECUTION_FILENAME)
        .read_text(encoding="utf-8")
        .splitlines()
        if line
    ]
    assert len(executions) == 1
    assert executions[0]["kind"] == "open"
    assert executions[0]["price"] == "102"
    assert executions[0]["qty"] == 400


# ------------------------------------------------------------------ 发布前完整包与指定标识


def test_prepared_package_is_complete_before_publish_and_uses_specified_run_id(
    tmp_path: Path,
) -> None:
    market_root = tmp_path / "market"
    write_parent_spec_market(market_root)
    output_root = tmp_path / "results"
    requested_created_at = datetime(
        2024, 2, 1, 8, 30, 15, 123456, tzinfo=timezone(timedelta(hours=8))
    )

    prepared = _prepare(
        market_root,
        run_id="run-sample-a-fixed",
        created_at=requested_created_at,
    )

    assert not output_root.exists()
    assert tuple(prepared.package.files) == ARTIFACT_FILENAMES
    assert prepared.package.run_id == "run-sample-a-fixed"
    assert prepared.package.created_at == datetime(
        2024, 2, 1, 0, 30, 15, 123456, tzinfo=UTC
    )
    package_manifest = json.loads(prepared.package.files[MANIFEST_FILENAME])
    assert package_manifest["run_id"] == "run-sample-a-fixed"
    assert package_manifest["created_at"] == "2024-02-01T00:30:15.123456+00:00"

    directory = publish_prepared_single_backtest(prepared, output_root)

    assert directory.parent == output_root
    assert "run-sample-a-fixed" in directory.name
    assert sorted(path.name for path in directory.iterdir()) == sorted(
        ARTIFACT_FILENAMES
    )
    for name in ARTIFACT_FILENAMES:
        assert (directory / name).read_text(encoding="utf-8") == (
            prepared.package.files[name]
        )

    # 同一份完整包重复发布不覆盖已有目录，而是原子发布到下一个唯一目录。
    first_bytes = _file_bytes(directory)
    second_directory = publish_prepared_single_backtest(prepared, output_root)
    assert second_directory != directory
    assert sorted(path.name for path in output_root.iterdir()) == sorted(
        [directory.name, second_directory.name]
    )
    assert _file_bytes(directory) == first_bytes
    assert _file_bytes(second_directory) == first_bytes


def test_prepared_package_rejects_invalid_identity_before_market_read(
    tmp_path: Path,
) -> None:
    market_root = tmp_path / "market"
    market_root.mkdir()
    store = MarketStore(market_root)
    try:
        with pytest.raises(ValueError, match="run_id"):
            prepare_single_backtest(
                store,
                sample_a_config(),
                metadata=sample_metadata(),
                run_id="   ",
            )
        with pytest.raises(ValueError, match="created_at"):
            prepare_single_backtest(
                store,
                sample_a_config(),
                metadata=sample_metadata(),
                created_at=datetime(2024, 2, 1, 0, 0),
            )
    finally:
        store.close()


# ------------------------------------------------------------------ 失败不留半包、不覆盖


def test_shared_path_missing_attribution_fails_without_publishing(
    tmp_path: Path,
) -> None:
    valid_market = tmp_path / "valid-market"
    write_parent_spec_market(valid_market)
    output_root = tmp_path / "results"
    baseline = _prepare(
        valid_market,
        run_id="baseline-run",
        created_at=FIXED_CREATED_AT,
    )
    baseline_directory = publish_prepared_single_backtest(baseline, output_root)
    baseline_bytes = _file_bytes(baseline_directory)

    invalid_market = tmp_path / "invalid-market"
    write_unattributed_market(invalid_market)
    store = MarketStore(invalid_market)
    try:
        with pytest.raises(ValueError, match="归属"):
            prepare_single_backtest(
                store,
                sample_a_config(),
                metadata=sample_metadata(),
                run_id="must-not-publish",
            )
    finally:
        store.close()

    assert sorted(path.name for path in output_root.iterdir()) == [
        baseline_directory.name
    ]
    assert _file_bytes(baseline_directory) == baseline_bytes


def test_shared_path_publish_failure_leaves_no_half_package_or_overwrite(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    market_root = tmp_path / "market"
    write_parent_spec_market(market_root)
    output_root = tmp_path / "results"
    baseline = _prepare(
        market_root,
        run_id="baseline-run",
        created_at=FIXED_CREATED_AT,
    )
    baseline_directory = publish_prepared_single_backtest(baseline, output_root)
    baseline_bytes = _file_bytes(baseline_directory)
    candidate = _prepare(
        market_root,
        run_id="candidate-run",
        created_at=FIXED_CREATED_AT + timedelta(seconds=1),
    )

    real_write = publish_module._write_artifact
    calls = 0

    def failing_write(path: Path, content: str) -> None:
        nonlocal calls
        calls += 1
        if calls == 3:
            raise OSError("模拟原子发布前的写入失败")
        real_write(path, content)

    monkeypatch.setattr(publish_module, "_write_artifact", failing_write)
    with pytest.raises(OSError, match="模拟原子发布前的写入失败"):
        publish_prepared_single_backtest(candidate, output_root)

    assert calls == 3
    assert sorted(path.name for path in output_root.iterdir()) == [
        baseline_directory.name
    ]
    assert _file_bytes(baseline_directory) == baseline_bytes

    # 失败后准备好的完整包仍可重新发布，且不覆盖原有结果。
    monkeypatch.setattr(publish_module, "_write_artifact", real_write)
    published = publish_prepared_single_backtest(candidate, output_root)
    assert published != baseline_directory
    assert sorted(path.name for path in output_root.iterdir()) == sorted(
        [baseline_directory.name, published.name]
    )
    assert _file_bytes(baseline_directory) == baseline_bytes
    assert _file_bytes(published) == {
        name: candidate.package.files[name].encode("utf-8")
        for name in ARTIFACT_FILENAMES
    }


def test_shared_path_rejects_invalid_config_and_spec_before_market_read(
    tmp_path: Path,
) -> None:
    market_root = tmp_path / "empty-market"
    market_root.mkdir()
    store = MarketStore(market_root)
    try:
        with pytest.raises(ValueError, match="未知策略版本"):
            prepare_single_backtest(
                store,
                sample_a_config(strategy_version="9"),
                metadata=sample_metadata(),
            )
        with pytest.raises(ValueError, match="最小滚动观察窗口 21"):
            prepare_single_backtest(
                store,
                sample_a_config(lookback_bars=20),
                metadata=sample_metadata(),
            )
        with pytest.raises(ValueError, match="price_tick 冲突"):
            prepare_single_backtest(
                store,
                sample_a_config(),
                metadata=InstrumentMetadata(
                    tick_size=Decimal("0.02"),
                    lot_size=None,
                    currency="CNY",
                ),
            )
    finally:
        store.close()
    assert list(market_root.iterdir()) == []
