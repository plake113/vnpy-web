"""回测 CLI ``experiment run-out-of-sample`` 独立样本外回测测试（issue #94）。

隔离命令行实验覆盖：

- 仅从有效冻结记录启动，禁止临时覆盖版本、参数或环境条件；冻结、来源记录、
  策略声明或结果包校验失败时停止且不自动换参；
- 样本外运行从相同初始资金与空仓开始，独立重置指标、观察窗口、账户与风险状态，
  只使用本区间日线预热，不继承样本内持仓、ATR14、执行反馈或观察历史；
- 复用行情归属校验与日线执行规则，独立发布结果包并追加不可变样本外运行记录，
  记录冻结候选与来源运行引用；与相同配置下单独运行后段的结果逐文件一致；
- 覆盖样本内末尾持仓、样本外历史不足、无交易、归属失败、发布失败与重复追加；
  样本外结果不改写样本内记录、结果包、排序或冻结内容。
"""

from __future__ import annotations

import copy
import json
import shutil
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb
import pytest

import app.services.backtest.experiment_store as experiment_store_module
import app.services.backtest.publish as publish_module
from app.cli import backtest as cli
from app.domain.enums import Interval
from app.domain.strategy import Action, Observation, Open
from app.domain.strategy_catalog import builtin_strategy_registry
from app.domain.strategy_registry import (
    StrategyDescriptor,
    StrategyRegistry,
)
from app.services.backtest.experiment_out_of_sample import (
    EXPERIMENT_OUT_OF_SAMPLE_RUN_SCHEMA,
    EXPERIMENT_OUT_OF_SAMPLE_RUN_SCHEMA_VERSION,
    parse_experiment_out_of_sample_run_payload,
)
from app.services.backtest.experiment_store import (
    find_experiment_out_of_sample_run,
)
from tests.test_cli_backtest import (
    KEY,
    _run_args,
    install_settings,
    seed_database,
)
from tests.test_cli_backtest_experiment_freeze import (
    _freeze_args,
    _freeze_directories,
)
from tests.test_cli_backtest_experiment_preview import (
    DUAL_MA_ID,
    DUAL_MA_VERSION,
    RESULT_FILES,
    _preview_args,
    write_preview_fixture,
)
from tests.test_cli_backtest_experiment_rank import (
    PROBE_ID,
    PROBE_VERSION,
    _rank_registry,
    _RankPolicy,
    _rewrite_out_of_sample_prices,
)
from tests.test_cli_backtest_experiment_run import (
    _experiment_run_args,
    _result_directories,
    _run_record_directories,
    _tree_snapshot,
)

HOLD_ID = "hold-probe"
HOLD_VERSION = "1"


def _oos_args(
    experiment_root: Path,
    output_root: Path,
    *,
    freeze_id: str,
    market_root: Path | None = None,
) -> list[str]:
    args = [
        "experiment",
        "run-out-of-sample",
        "--freeze-id",
        freeze_id,
        "--experiment-root",
        str(experiment_root),
        "--output-root",
        str(output_root),
    ]
    if market_root is not None:
        args.extend(["--market-root", str(market_root)])
    return args


def _oos_directories(
    experiment_root: Path,
) -> list[tuple[Path, dict[str, Any]]]:
    entries: list[tuple[Path, dict[str, Any]]] = []
    if not experiment_root.exists():
        return entries
    for entry in sorted(experiment_root.iterdir()):
        if entry.name.startswith(".") or not entry.is_dir():
            continue
        record_path = entry / "experiment-out-of-sample-run.json"
        if not record_path.is_file():
            continue
        payload = json.loads(record_path.read_text(encoding="utf-8"))
        assert isinstance(payload, dict)
        entries.append((entry, payload))
    return entries


def _preview_directories(experiment_root: Path) -> list[Path]:
    return [
        entry
        for entry in sorted(experiment_root.iterdir())
        if entry.is_dir()
        and not entry.name.startswith(".")
        and (entry / "experiment.json").is_file()
    ]


def _standalone_args(
    market_root: Path,
    output_root: Path,
    *,
    start_date: str,
    end_date: str,
    lookback_bars: str,
    strategy_id: str,
    strategy_version: str,
    strategy_params: tuple[str, ...] = (),
) -> list[str]:
    args = _run_args(
        market_root,
        output_root,
        start_date=start_date,
        end_date=end_date,
        lookback_bars=lookback_bars,
        strategy_id=strategy_id,
        strategy_version=strategy_version,
    )
    for item in strategy_params:
        args.extend(["--strategy-param", item])
    return args


def _package_by_run_id(
    output_root: Path, run_id: str
) -> tuple[Path, dict[str, Any], dict[str, Any]]:
    for directory in _result_directories(output_root):
        manifest = json.loads(
            (directory / "manifest.json").read_text(encoding="utf-8")
        )
        if manifest["run_id"] == run_id:
            metrics = json.loads(
                (directory / "metrics.json").read_text(encoding="utf-8")
            )
            return directory, manifest, metrics
    raise AssertionError(f"未找到运行 {run_id} 的结果包")


def _assert_package_matches_standalone(
    first_directory: Path, second_directory: Path
) -> None:
    assert sorted(item.name for item in first_directory.iterdir()) == sorted(
        RESULT_FILES
    )
    assert sorted(item.name for item in second_directory.iterdir()) == sorted(
        RESULT_FILES
    )
    first_manifest = json.loads(
        (first_directory / "manifest.json").read_text(encoding="utf-8")
    )
    second_manifest = json.loads(
        (second_directory / "manifest.json").read_text(encoding="utf-8")
    )
    for key in ("run_id", "created_at"):
        first_manifest.pop(key)
        second_manifest.pop(key)
    assert first_manifest == second_manifest
    for name in RESULT_FILES:
        if name == "manifest.json":
            continue
        assert (first_directory / name).read_bytes() == (
            second_directory / name
        ).read_bytes(), name


def _prepare_probe_freeze(
    market_root: Path,
    experiment_root: Path,
    output_root: Path,
    *,
    candidates: tuple[str, ...] = ("mode=1,2,5,6",),
    ordinal: int = 2,
    in_sample_start: str = "2024-01-01",
    in_sample_end: str = "2024-01-10",
    out_of_sample_start: str = "2024-01-11",
    out_of_sample_end: str = "2024-01-22",
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    assert (
        cli.main(
            _preview_args(
                market_root,
                experiment_root,
                strategy_id=PROBE_ID,
                strategy_version=PROBE_VERSION,
                candidates=candidates,
                lookback_bars="1",
                in_sample_start=in_sample_start,
                in_sample_end=in_sample_end,
                out_of_sample_start=out_of_sample_start,
                out_of_sample_end=out_of_sample_end,
                target_metric="trade_count",
                sort_direction="desc",
            )
        )
        == 0
    )
    preview_directories = _preview_directories(experiment_root)
    assert len(preview_directories) == 1
    preview_payload = json.loads(
        (preview_directories[0] / "experiment.json").read_text(
            encoding="utf-8"
        )
    )
    run_code = cli.main(
        _experiment_run_args(
            market_root,
            experiment_root,
            output_root,
            experiment_id=preview_payload["experiment_id"],
        )
    )
    assert run_code in (0, 1)
    run_entries = _run_record_directories(experiment_root)
    assert len(run_entries) == 1
    run_payload = run_entries[0][1]
    assert (
        cli.main(
            _freeze_args(
                experiment_root,
                output_root,
                experiment_run_id=run_payload["experiment_run_id"],
                ordinal=ordinal,
            )
        )
        == 0
    )
    freeze_entries = _freeze_directories(experiment_root)
    assert len(freeze_entries) == 1
    return preview_payload, run_payload, freeze_entries[0][1]


@pytest.fixture
def oos_context(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Path, Path, Path]:
    market_root = tmp_path / "market"
    write_preview_fixture(market_root)
    url = seed_database(tmp_path)
    install_settings(monkeypatch, database_url=url, market_root=market_root)
    registry = _rank_registry()
    monkeypatch.setattr(cli, "builtin_strategy_registry", lambda: registry)
    return market_root, tmp_path / "experiments", tmp_path / "results"


def _null_candidate_attribution(root: Path, day: int) -> None:
    path = root / "d" / "ts_major" / "data.parquet"
    temp = root / "d" / "ts_major" / "data.null-attribution.parquet"
    connection = duckdb.connect()
    try:
        connection.execute(
            "CREATE TABLE rows AS SELECT * FROM read_parquet(?)",
            [str(path)],
        )
        connection.execute(
            "UPDATE rows SET ingest_batch_id = NULL "
            "WHERE symbol = '600000' AND ts = ?",
            [datetime(2024, 1, day, 7, 0)],
        )
        connection.execute(
            "COPY rows TO ? (FORMAT PARQUET)", [str(temp)]
        )
    finally:
        connection.close()
    temp.replace(path)


class _HoldPolicy:
    """始终在空仓时开多并长期持有，用于验证独立账户与观察窗口。"""

    def __init__(self, observations: list[dict[str, Any]]) -> None:
        self.observations = observations

    def __call__(self, observation: Observation) -> Action:
        assert isinstance(observation, Observation)
        window = observation.features.get(KEY)
        self.observations.append(
            {
                "as_of": observation.as_of,
                "position_count": len(observation.positions),
                "last_execution": observation.last_execution,
                "bars": (
                    tuple(bar.ts for bar in window.bars)
                    if window is not None
                    else ()
                ),
                "atr14": None if window is None else window.atr14,
                "initial_capital": observation.account.initial_capital,
                "available_funds": observation.account.available_funds,
                "realized_equity": observation.account.realized_equity,
                "month_reserved_risk": observation.account.month_reserved_risk,
            }
        )
        if observation.positions:
            return Action()
        return Action(opens=(Open(KEY, Decimal("90")),))


def _hold_registry(instances: list[_HoldPolicy]) -> StrategyRegistry:
    descriptor = StrategyDescriptor(
        strategy_id=HOLD_ID,
        version=HOLD_VERSION,
        purpose="测试：空仓开多并持有，记录观察快照",
        interval=Interval.DAILY,
        minimum_lookback_bars=1,
    )

    def factory(context: Any) -> _HoldPolicy:
        policy = _HoldPolicy([])
        instances.append(policy)
        return policy

    registry = StrategyRegistry()
    registry.register(descriptor, factory=factory)
    return registry


# ------------------------------------------------------------------ 成功路径


def test_oos_success_references_package_and_matches_standalone(
    oos_context: tuple[Path, Path, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, output_root = oos_context
    preview_payload, run_payload, freeze_payload = _prepare_probe_freeze(
        market_root, experiment_root, output_root
    )
    freeze_id = freeze_payload["freeze_id"]
    before_experiment = _tree_snapshot(experiment_root)
    before_output = _tree_snapshot(output_root)
    capsys.readouterr()

    exit_code = cli.main(
        _oos_args(
            experiment_root,
            output_root,
            freeze_id=freeze_id,
            market_root=market_root,
        )
    )

    assert exit_code == 0
    output = capsys.readouterr().out
    assert "独立样本外回测" in output
    assert f"冻结标识：{freeze_id}" in output
    assert "状态：已完成" in output
    assert "运行标识：" in output
    assert "行情快照：sha256:" in output
    assert "样本内运行记录标识：" in output

    oos_entries = _oos_directories(experiment_root)
    assert len(oos_entries) == 1
    oos_directory, record = oos_entries[0]
    assert [item.name for item in oos_directory.iterdir()] == [
        "experiment-out-of-sample-run.json"
    ]
    assert record["schema"] == EXPERIMENT_OUT_OF_SAMPLE_RUN_SCHEMA
    assert (
        record["schema_version"] == EXPERIMENT_OUT_OF_SAMPLE_RUN_SCHEMA_VERSION
    )
    assert len(record["out_of_sample_run_id"]) == 32
    assert record["stage"] == "out_of_sample"
    assert record["freeze_id"] == freeze_id
    assert record["experiment_run_id"] == run_payload["experiment_run_id"]
    assert (
        record["preview_experiment_id"] == preview_payload["experiment_id"]
    )
    assert record["strategy"] == freeze_payload["strategy"]
    assert record["parameters"] == freeze_payload["parameters"] == {"mode": 2}
    assert record["conditions"] == freeze_payload["conditions"]
    assert record["interval"] == freeze_payload["intervals"]["out_of_sample"]
    assert record["ranking"] == freeze_payload["ranking"]
    assert record["status"] == "completed"
    assert len(record["run_id"]) == 32
    assert record["data_snapshot_id"].startswith("sha256:")
    assert record["failure_reason"] is None
    assert record["metrics"]["metrics"]["trade_count"] == 1

    package_directory, manifest, metrics = _package_by_run_id(
        output_root, record["run_id"]
    )
    assert manifest["run_id"] == record["run_id"]
    assert manifest["strategy"] == {
        "id": PROBE_ID,
        "version": PROBE_VERSION,
        "parameters": {"mode": 2},
    }
    assert manifest["requested_date_range"] == {
        "start_date": "2024-01-11",
        "end_date": "2024-01-22",
        "timezone": "Asia/Shanghai",
    }
    assert manifest["actual_sessions"]["session_count"] == 12
    assert manifest["market_data"]["snapshot_id"] == record["data_snapshot_id"]
    assert metrics == record["metrics"]
    assert manifest["unexecuted_validations"]["out_of_sample"] == {
        "status": "not_executed",
        "description": "未执行",
    }

    # 既有预览、样本内运行记录、冻结记录和样本内结果包字节保持不变；
    # 样本内运行记录中失败 / 未执行状态完好保留。
    after_experiment = _tree_snapshot(experiment_root)
    for name, files in before_experiment.items():
        assert after_experiment[name] == files
    after_output = _tree_snapshot(output_root)
    for name, files in before_output.items():
        assert after_output[name] == files
    statuses = [
        (item["parameters"], item["status"])
        for item in run_payload["combinations"]
    ]
    assert ({"mode": 5}, "failed") in statuses
    assert ({"mode": 6}, "not_executed") in statuses

    # 样本外运行记录可严格解析并按标识唯一发现。
    parsed = parse_experiment_out_of_sample_run_payload(record)
    assert parsed.to_payload() == record
    found_directory, found_payload = find_experiment_out_of_sample_run(
        experiment_root, record["out_of_sample_run_id"]
    )
    assert found_directory == oos_directory
    assert found_payload == record

    # 与相同配置下单独运行样本外区间的结果除运行身份外逐文件一致。
    standalone_root = output_root.parent / "standalone-results"
    assert (
        cli.main(
            _standalone_args(
                market_root,
                standalone_root,
                start_date="2024-01-11",
                end_date="2024-01-22",
                lookback_bars="1",
                strategy_id=PROBE_ID,
                strategy_version=PROBE_VERSION,
                strategy_params=("mode=2",),
            )
        )
        == 0
    )
    capsys.readouterr()
    standalone_directories = _result_directories(standalone_root)
    assert len(standalone_directories) == 1
    _assert_package_matches_standalone(
        package_directory, standalone_directories[0]
    )


def test_oos_starts_flat_resets_state_and_ignores_in_sample_holdings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root = tmp_path / "market"
    write_preview_fixture(market_root)
    url = seed_database(tmp_path)
    install_settings(monkeypatch, database_url=url, market_root=market_root)
    experiment_root = tmp_path / "experiments"
    output_root = tmp_path / "results"
    instances: list[_HoldPolicy] = []
    registry = _hold_registry(instances)
    monkeypatch.setattr(cli, "builtin_strategy_registry", lambda: registry)

    assert (
        cli.main(
            _preview_args(
                market_root,
                experiment_root,
                strategy_id=HOLD_ID,
                strategy_version=HOLD_VERSION,
                candidates=(),
                lookback_bars="6",
                target_metric="trade_count",
                sort_direction="desc",
            )
        )
        == 0
    )
    preview_payload = json.loads(
        (_preview_directories(experiment_root)[0] / "experiment.json").read_text(
            encoding="utf-8"
        )
    )
    assert (
        cli.main(
            _experiment_run_args(
                market_root,
                experiment_root,
                output_root,
                experiment_id=preview_payload["experiment_id"],
            )
        )
        == 0
    )
    run_payload = _run_record_directories(experiment_root)[0][1]
    assert (
        cli.main(
            _freeze_args(
                experiment_root,
                output_root,
                experiment_run_id=run_payload["experiment_run_id"],
                ordinal=1,
            )
        )
        == 0
    )
    freeze_payload = _freeze_directories(experiment_root)[0][1]
    assert len(instances) == 1
    in_sample_policy = instances[0]

    # 样本内确实以持仓状态结束。
    in_sample_combination = run_payload["combinations"][0]
    in_sample_package, _, _ = _package_by_run_id(
        output_root, in_sample_combination["run_id"]
    )
    in_sample_daily = [
        json.loads(line)
        for line in (in_sample_package / "daily.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    assert in_sample_daily[-1]["position_qty"] > 0
    assert in_sample_policy.observations[-1]["position_count"] == 1
    capsys.readouterr()

    exit_code = cli.main(
        _oos_args(
            experiment_root,
            output_root,
            freeze_id=freeze_payload["freeze_id"],
            market_root=market_root,
        )
    )

    assert exit_code == 0
    capsys.readouterr()
    assert len(instances) == 2
    oos_policy = instances[1]
    assert oos_policy is not in_sample_policy
    first_oos = oos_policy.observations[0]
    assert first_oos["as_of"].astimezone(UTC).date().isoformat() == "2024-01-11"
    assert first_oos["position_count"] == 0
    assert first_oos["last_execution"] is None
    assert len(first_oos["bars"]) == 1
    assert {moment.astimezone(UTC).date().isoformat() for moment in first_oos["bars"]} == {
        "2024-01-11"
    }
    assert first_oos["atr14"] is None
    assert first_oos["available_funds"] == Decimal("100000")
    assert first_oos["realized_equity"] == Decimal("100000")
    assert first_oos["month_reserved_risk"] == Decimal("0")
    all_oos_bars = {
        moment.astimezone(UTC).date()
        for observation in oos_policy.observations
        for moment in observation["bars"]
    }
    assert min(all_oos_bars).isoformat() >= "2024-01-11"
    assert len(all_oos_bars) == 11
    assert max(
        len(observation["bars"])
        for observation in oos_policy.observations
    ) == 6

    record = _oos_directories(experiment_root)[0][1]
    assert record["status"] == "completed"
    oos_package, manifest, _ = _package_by_run_id(
        output_root, record["run_id"]
    )
    oos_daily = [
        json.loads(line)
        for line in (oos_package / "daily.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    assert len(oos_daily) == 12
    assert oos_daily[0]["position_qty"] == 0
    assert oos_daily[0]["initial_capital"] == "100000"
    assert oos_daily[0]["available_funds"] == "100000"
    assert oos_daily[0]["realized_equity"] == "100000"
    assert manifest["requested_date_range"]["start_date"] == "2024-01-11"
    assert manifest["actual_sessions"]["session_count"] == 12

    standalone_root = tmp_path / "standalone-results"
    assert (
        cli.main(
            _standalone_args(
                market_root,
                standalone_root,
                start_date="2024-01-11",
                end_date="2024-01-22",
                lookback_bars="6",
                strategy_id=HOLD_ID,
                strategy_version=HOLD_VERSION,
            )
        )
        == 0
    )
    capsys.readouterr()
    standalone_directories = _result_directories(standalone_root)
    assert len(standalone_directories) == 1
    _assert_package_matches_standalone(
        oos_package, standalone_directories[0]
    )


def test_oos_short_history_and_no_trades_match_standalone(
    oos_context: tuple[Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, output_root = oos_context
    monkeypatch.setattr(
        cli, "builtin_strategy_registry", builtin_strategy_registry
    )
    assert (
        cli.main(
            _preview_args(
                market_root,
                experiment_root,
                strategy_id=DUAL_MA_ID,
                strategy_version=DUAL_MA_VERSION,
                candidates=("fast_period=2", "slow_period=3"),
                lookback_bars="6",
                in_sample_end="2024-01-10",
                out_of_sample_start="2024-01-21",
                out_of_sample_end="2024-01-22",
                target_metric="trade_count",
                sort_direction="desc",
            )
        )
        == 0
    )
    preview_payload = json.loads(
        (_preview_directories(experiment_root)[0] / "experiment.json").read_text(
            encoding="utf-8"
        )
    )
    assert (
        cli.main(
            _experiment_run_args(
                market_root,
                experiment_root,
                output_root,
                experiment_id=preview_payload["experiment_id"],
            )
        )
        == 0
    )
    run_payload = _run_record_directories(experiment_root)[0][1]
    assert (
        cli.main(
            _freeze_args(
                experiment_root,
                output_root,
                experiment_run_id=run_payload["experiment_run_id"],
                ordinal=1,
            )
        )
        == 0
    )
    freeze_payload = _freeze_directories(experiment_root)[0][1]
    capsys.readouterr()

    exit_code = cli.main(
        _oos_args(
            experiment_root,
            output_root,
            freeze_id=freeze_payload["freeze_id"],
            market_root=market_root,
        )
    )

    assert exit_code == 0
    capsys.readouterr()
    record = _oos_directories(experiment_root)[0][1]
    assert record["status"] == "completed"
    assert record["interval"] == {
        "start_date": "2024-01-21",
        "end_date": "2024-01-22",
        "timezone": "Asia/Shanghai",
        "first_session": "2024-01-21T07:00:00+00:00",
        "last_session": "2024-01-22T07:00:00+00:00",
        "session_count": 2,
    }
    assert record["metrics"]["metrics"]["trade_count"] == 0
    oos_package, manifest, _ = _package_by_run_id(
        output_root, record["run_id"]
    )
    assert manifest["requested_date_range"] == {
        "start_date": "2024-01-21",
        "end_date": "2024-01-22",
        "timezone": "Asia/Shanghai",
    }
    assert manifest["actual_sessions"]["session_count"] == 2
    assert manifest["lookback_bars"] == 6
    assert len(
        (oos_package / "daily.jsonl").read_text(encoding="utf-8").splitlines()
    ) == 2
    assert (oos_package / "trades.jsonl").read_text(encoding="utf-8") == ""
    assert (oos_package / "positions.jsonl").read_text(encoding="utf-8") == ""

    standalone_root = output_root.parent / "standalone-short"
    assert (
        cli.main(
            _standalone_args(
                market_root,
                standalone_root,
                start_date="2024-01-21",
                end_date="2024-01-22",
                lookback_bars="6",
                strategy_id=DUAL_MA_ID,
                strategy_version=DUAL_MA_VERSION,
                strategy_params=("fast_period=2", "slow_period=3"),
            )
        )
        == 0
    )
    capsys.readouterr()
    standalone_directories = _result_directories(standalone_root)
    assert len(standalone_directories) == 1
    _assert_package_matches_standalone(
        oos_package, standalone_directories[0]
    )


# ------------------------------------------------------------------ 失败路径


def test_oos_attribution_failure_records_failed_attempt_and_preserves_results(
    oos_context: tuple[Path, Path, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, output_root = oos_context
    _, _, freeze_payload = _prepare_probe_freeze(
        market_root, experiment_root, output_root
    )
    _null_candidate_attribution(market_root, 12)
    before_experiment = _tree_snapshot(experiment_root)
    before_output = _tree_snapshot(output_root)
    capsys.readouterr()

    exit_code = cli.main(
        _oos_args(
            experiment_root,
            output_root,
            freeze_id=freeze_payload["freeze_id"],
            market_root=market_root,
        )
    )

    assert exit_code == 1
    output = capsys.readouterr().out
    assert "状态：失败" in output
    assert "失败原因：" in output
    record_entries = _oos_directories(experiment_root)
    assert len(record_entries) == 1
    _, record = record_entries[0]
    assert record["status"] == "failed"
    assert "ingest_batch_id" in record["failure_reason"]
    assert record["run_id"] is None
    assert record["data_snapshot_id"] is None
    assert record["metrics"] is None
    assert record["parameters"] == freeze_payload["parameters"]
    assert record["freeze_id"] == freeze_payload["freeze_id"]

    # 不留下半成品或新结果包，既有样本内记录与结果包保持不变。
    assert _tree_snapshot(output_root) == before_output
    after_experiment = _tree_snapshot(experiment_root)
    for name, files in before_experiment.items():
        assert after_experiment[name] == files
    assert not [
        item.name
        for item in output_root.iterdir()
        if item.name.startswith(".tmp-backtest-result-")
    ]
    assert not [
        item.name
        for item in experiment_root.iterdir()
        if item.name.startswith(
            ".tmp-backtest-experiment-out-of-sample-run-"
        )
    ]


def test_oos_rejects_invalid_freeze_sources_and_override_flags_without_writes(
    oos_context: tuple[Path, Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, output_root = oos_context
    _, run_payload, freeze_payload = _prepare_probe_freeze(
        market_root, experiment_root, output_root
    )
    freeze_id = freeze_payload["freeze_id"]
    freeze_directory = _freeze_directories(experiment_root)[0][0]
    freeze_path = freeze_directory / "experiment-freeze.json"
    before_experiment = _tree_snapshot(experiment_root)
    before_output = _tree_snapshot(output_root)

    # 未知冻结标识：停止且不写入。
    assert (
        cli.main(
            _oos_args(
                experiment_root,
                output_root,
                freeze_id="0" * 32,
                market_root=market_root,
            )
        )
        == 1
    )
    assert "未知冻结标识" in capsys.readouterr().err

    # 缺少冻结策略版本：不自动回退其他版本。
    original_registry = _rank_registry()
    base_descriptor = original_registry.select(
        PROBE_ID, PROBE_VERSION
    ).descriptor
    other_version = StrategyRegistry()
    other_version.register(
        replace(base_descriptor, version="2"),
        factory=lambda context: _RankPolicy(1),
    )
    monkeypatch.setattr(
        cli, "builtin_strategy_registry", lambda: other_version
    )
    assert (
        cli.main(
            _oos_args(
                experiment_root,
                output_root,
                freeze_id=freeze_id,
                market_root=market_root,
            )
        )
        == 1
    )
    error = capsys.readouterr().err
    assert PROBE_VERSION in error or "版本" in error

    # 当前策略声明与冻结参数不一致：停止且不替换参数。
    monkeypatch.setattr(
        cli,
        "builtin_strategy_registry",
        lambda: _registry_with_maximum(1),
    )
    assert (
        cli.main(
            _oos_args(
                experiment_root,
                output_root,
                freeze_id=freeze_id,
                market_root=market_root,
            )
        )
        == 1
    )
    assert capsys.readouterr().err != ""

    # 缺少行情库目录：预检停止。
    monkeypatch.setattr(cli, "builtin_strategy_registry", lambda: original_registry)
    missing_market = tmp_path / "missing-market"
    assert (
        cli.main(
            _oos_args(
                experiment_root,
                output_root,
                freeze_id=freeze_id,
                market_root=missing_market,
            )
        )
        == 1
    )
    assert "行情库目录不存在" in capsys.readouterr().err

    # 冻结记录被篡改为其他参数：来源复核拒绝。
    tampered_experiment = tmp_path / "tampered-experiment"
    shutil.copytree(experiment_root, tampered_experiment)
    tampered_freeze_path = (
        _freeze_directories(tampered_experiment)[0][0]
        / "experiment-freeze.json"
    )
    tampered = copy.deepcopy(freeze_payload)
    tampered["parameters"]["mode"] = 1
    tampered_freeze_path.write_text(
        json.dumps(tampered, ensure_ascii=False, sort_keys=True, indent=2)
        + "\n",
        encoding="utf-8",
    )
    assert (
        cli.main(
            _oos_args(
                tampered_experiment,
                output_root,
                freeze_id=freeze_id,
                market_root=market_root,
            )
        )
        == 1
    )
    assert capsys.readouterr().err != ""
    assert _oos_directories(tampered_experiment) == []

    # 冻结记录未知 schema 版本：拒绝解析。
    corrupt_experiment = tmp_path / "corrupt-experiment"
    shutil.copytree(experiment_root, corrupt_experiment)
    corrupt_path = (
        _freeze_directories(corrupt_experiment)[0][0]
        / "experiment-freeze.json"
    )
    corrupt = copy.deepcopy(freeze_payload)
    corrupt["schema_version"] = 2
    corrupt_path.write_text(
        json.dumps(corrupt, ensure_ascii=False, sort_keys=True, indent=2)
        + "\n",
        encoding="utf-8",
    )
    assert (
        cli.main(
            _oos_args(
                corrupt_experiment,
                output_root,
                freeze_id=freeze_id,
                market_root=market_root,
            )
        )
        == 1
    )
    assert "不支持的冻结记录 schema_version" in capsys.readouterr().err
    assert _oos_directories(corrupt_experiment) == []

    # 冻结标识重复冲突：拒绝任取。
    duplicate_experiment = tmp_path / "duplicate-experiment"
    shutil.copytree(experiment_root, duplicate_experiment)
    duplicate_source = _freeze_directories(duplicate_experiment)[0][0]
    shutil.copytree(
        duplicate_source, duplicate_experiment / "duplicate-freeze"
    )
    assert (
        cli.main(
            _oos_args(
                duplicate_experiment,
                output_root,
                freeze_id=freeze_id,
                market_root=market_root,
            )
        )
        == 1
    )
    assert "冻结标识冲突" in capsys.readouterr().err
    assert _oos_directories(duplicate_experiment) == []

    # 样本内结果包快照被篡改：排序来源复核发现异常并停止。
    tampered_output = tmp_path / "tampered-output"
    shutil.copytree(output_root, tampered_output)
    selected_run_id = freeze_payload["in_sample_result"]["run_id"]
    package_directory, manifest, _ = _package_by_run_id(
        tampered_output, selected_run_id
    )
    manifest["market_data"]["snapshot_id"] = "tampered-snapshot"
    (package_directory / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2)
        + "\n",
        encoding="utf-8",
    )
    tampered_output_before = _tree_snapshot(tampered_output)
    assert (
        cli.main(
            _oos_args(
                experiment_root,
                tampered_output,
                freeze_id=freeze_id,
                market_root=market_root,
            )
        )
        == 1
    )
    error = capsys.readouterr().err
    assert "异常" in error
    assert _tree_snapshot(tampered_output) == tampered_output_before
    assert _oos_directories(experiment_root) == []

    # 禁止通过命令行临时覆盖版本、参数或环境条件。
    before_args = _oos_args(
        experiment_root,
        output_root,
        freeze_id=freeze_id,
        market_root=market_root,
    )
    for flag, value in (
        ("--strategy-version", "2"),
        ("--strategy-id", PROBE_ID),
        ("--strategy-param", "mode=1"),
        ("--start-date", "2024-01-11"),
        ("--end-date", "2024-01-22"),
        ("--initial-capital", "1"),
        ("--lookback-bars", "1"),
        ("--risk-free-rate-annual", "0"),
        ("--instrument-key", KEY),
        ("--price-tick", "0.01"),
    ):
        with pytest.raises(SystemExit) as excinfo:
            cli.build_parser().parse_args(
                [*before_args, flag, value]
            )
        assert excinfo.value.code == 2

    assert _tree_snapshot(experiment_root) == before_experiment
    assert _tree_snapshot(output_root) == before_output
    assert run_payload["combinations"]
    assert freeze_path.read_bytes() == (
        freeze_directory / "experiment-freeze.json"
    ).read_bytes()


def _registry_with_maximum(maximum: int) -> StrategyRegistry:
    base_descriptor = _rank_registry().select(
        PROBE_ID, PROBE_VERSION
    ).descriptor
    parameter = replace(base_descriptor.parameters[0], maximum=maximum)
    descriptor = replace(base_descriptor, parameters=(parameter,))
    registry = StrategyRegistry()
    registry.register(
        descriptor,
        factory=lambda context: _RankPolicy(int(context.parameters["mode"])),
    )
    return registry


def test_oos_result_publish_failure_records_failed_attempt(
    oos_context: tuple[Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, output_root = oos_context
    _, _, freeze_payload = _prepare_probe_freeze(
        market_root, experiment_root, output_root
    )
    before_experiment = _tree_snapshot(experiment_root)
    before_output = _tree_snapshot(output_root)
    capsys.readouterr()

    def fail_write(path: Path, content: str) -> None:
        raise OSError("模拟样本外结果包写入失败")

    monkeypatch.setattr(publish_module, "_write_artifact", fail_write)
    exit_code = cli.main(
        _oos_args(
            experiment_root,
            output_root,
            freeze_id=freeze_payload["freeze_id"],
            market_root=market_root,
        )
    )

    assert exit_code == 1
    output = capsys.readouterr().out
    assert "状态：失败" in output
    assert "模拟样本外结果包写入失败" in output
    _, record = _oos_directories(experiment_root)[0]
    assert record["status"] == "failed"
    assert record["failure_reason"] == "模拟样本外结果包写入失败"
    assert record["run_id"] is None
    assert record["data_snapshot_id"] is None
    assert record["metrics"] is None
    assert _tree_snapshot(output_root) == before_output
    after_experiment = _tree_snapshot(experiment_root)
    for name, files in before_experiment.items():
        assert after_experiment[name] == files
    assert not [
        item.name
        for item in output_root.iterdir()
        if item.name.startswith(".tmp-backtest-result-")
    ]
    assert not [
        item.name
        for item in experiment_root.iterdir()
        if item.name.startswith(".tmp-backtest-experiment-")
        and item.is_dir()
    ]


def test_oos_record_publish_failure_cleans_temp_and_preserves_existing(
    oos_context: tuple[Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, output_root = oos_context
    _, _, freeze_payload = _prepare_probe_freeze(
        market_root, experiment_root, output_root
    )
    before_experiment = _tree_snapshot(experiment_root)
    before_output = _tree_snapshot(output_root)
    capsys.readouterr()

    def fail_write(path: Path, content: str) -> None:
        raise OSError("模拟样本外运行记录发布失败")

    monkeypatch.setattr(experiment_store_module, "_write_artifact", fail_write)
    exit_code = cli.main(
        _oos_args(
            experiment_root,
            output_root,
            freeze_id=freeze_payload["freeze_id"],
            market_root=market_root,
        )
    )

    assert exit_code == 1
    assert "模拟样本外运行记录发布失败" in capsys.readouterr().err
    assert _oos_directories(experiment_root) == []
    assert _tree_snapshot(experiment_root) == before_experiment
    assert not [
        item.name
        for item in experiment_root.iterdir()
        if item.name.startswith(
            ".tmp-backtest-experiment-out-of-sample-run-"
        )
    ]
    # 已成功发布的样本外结果包保留完整六文件，既有样本内结果包不变。
    after_output = _tree_snapshot(output_root)
    for name, files in before_output.items():
        assert after_output[name] == files
    new_directories = [
        directory
        for directory in _result_directories(output_root)
        if directory.name not in before_output
    ]
    assert len(new_directories) == 1
    assert sorted(item.name for item in new_directories[0].iterdir()) == sorted(
        RESULT_FILES
    )
    assert not [
        item.name
        for item in output_root.iterdir()
        if item.name.startswith(".tmp-backtest-result-")
    ]


# ------------------------------------------------------------------ 隔离与追加


def test_oos_append_is_independent_and_does_not_change_in_sample_rank_or_freeze(
    oos_context: tuple[Path, Path, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, output_root = oos_context
    _preview_payload, run_payload, freeze_payload = _prepare_probe_freeze(
        market_root, experiment_root, output_root
    )
    run_id = run_payload["experiment_run_id"]
    freeze_id = freeze_payload["freeze_id"]
    capsys.readouterr()
    rank_before = cli.main(
        [
            "experiment",
            "rank",
            "--experiment-run-id",
            run_id,
            "--experiment-root",
            str(experiment_root),
            "--output-root",
            str(output_root),
        ]
    )
    assert rank_before == 0
    rank_output_before = capsys.readouterr().out
    experiment_before = _tree_snapshot(experiment_root)
    output_before = _tree_snapshot(output_root)

    assert (
        cli.main(
            _oos_args(
                experiment_root,
                output_root,
                freeze_id=freeze_id,
                market_root=market_root,
            )
        )
        == 0
    )
    capsys.readouterr()
    first_directory, first_record = _oos_directories(experiment_root)[0]
    first_record_bytes = (
        first_directory / "experiment-out-of-sample-run.json"
    ).read_bytes()
    first_package, _, _ = _package_by_run_id(
        output_root, first_record["run_id"]
    )
    first_package_before = _tree_snapshot(output_root)[first_package.name]
    freeze_bytes_before = (
        _freeze_directories(experiment_root)[0][0] / "experiment-freeze.json"
    ).read_bytes()

    # 仅改写样本外价格后再次运行：冻结与样本内排序完全不变，旧样本外文件保留。
    _rewrite_out_of_sample_prices(market_root)
    assert (
        cli.main(
            _oos_args(
                experiment_root,
                output_root,
                freeze_id=freeze_id,
                market_root=market_root,
            )
        )
        == 0
    )
    capsys.readouterr()
    oos_entries = _oos_directories(experiment_root)
    assert len(oos_entries) == 2
    second_directory, second_record = next(
        entry for entry in oos_entries if entry[0] != first_directory
    )
    assert second_record["out_of_sample_run_id"] != first_record[
        "out_of_sample_run_id"
    ]
    assert second_record["run_id"] != first_record["run_id"]
    assert second_record["data_snapshot_id"] != first_record["data_snapshot_id"]
    assert second_record["freeze_id"] == freeze_id
    assert second_record["parameters"] == freeze_payload["parameters"]
    assert (
        first_directory / "experiment-out-of-sample-run.json"
    ).read_bytes() == first_record_bytes
    assert _tree_snapshot(output_root)[first_package.name] == first_package_before
    second_package, _, _ = _package_by_run_id(
        output_root, second_record["run_id"]
    )
    assert second_package != first_package
    assert sorted(item.name for item in second_package.iterdir()) == sorted(
        RESULT_FILES
    )

    # 样本内预览、运行、冻结与结果包字节保持不变。
    after_experiment = _tree_snapshot(experiment_root)
    for name, files in experiment_before.items():
        assert after_experiment[name] == files
    after_output = _tree_snapshot(output_root)
    for name, files in output_before.items():
        assert after_output[name] == files
    assert (
        _freeze_directories(experiment_root)[0][0] / "experiment-freeze.json"
    ).read_bytes() == freeze_bytes_before

    # 样本内排序不受样本外结果与样本外价格变化影响。
    assert (
        cli.main(
            [
                "experiment",
                "rank",
                "--experiment-run-id",
                run_id,
                "--experiment-root",
                str(experiment_root),
                "--output-root",
                str(output_root),
            ]
        )
        == 0
    )
    assert capsys.readouterr().out == rank_output_before

    # 再次显式冻结同一候选：除标识与时间外内容与首次冻结完全一致。
    assert (
        cli.main(
            _freeze_args(
                experiment_root,
                output_root,
                experiment_run_id=run_id,
                ordinal=2,
            )
        )
        == 0
    )
    capsys.readouterr()
    freeze_entries = _freeze_directories(experiment_root)
    assert len(freeze_entries) == 2
    second_freeze_payload = next(
        payload
        for directory, payload in freeze_entries
        if payload["freeze_id"] != freeze_id
    )
    assert second_freeze_payload["freeze_id"] != freeze_payload["freeze_id"]
    normalized_first = copy.deepcopy(freeze_payload)
    normalized_second = copy.deepcopy(second_freeze_payload)
    for payload in (normalized_first, normalized_second):
        payload.pop("freeze_id")
        payload.pop("created_at")
    assert normalized_second == normalized_first
    assert _oos_directories(experiment_root) == sorted(
        oos_entries, key=lambda item: item[0].name
    )
    assert not [
        entry.name
        for entry in experiment_root.iterdir()
        if entry.name.startswith(".tmp-backtest-experiment-")
    ]


# ------------------------------------------------------------------ 记录校验


def test_oos_record_parser_and_finder_reject_unknown_corrupt_and_duplicates(
    oos_context: tuple[Path, Path, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, output_root = oos_context
    _, _, freeze_payload = _prepare_probe_freeze(
        market_root, experiment_root, output_root
    )
    assert (
        cli.main(
            _oos_args(
                experiment_root,
                output_root,
                freeze_id=freeze_payload["freeze_id"],
                market_root=market_root,
            )
        )
        == 0
    )
    capsys.readouterr()
    oos_directory, payload = _oos_directories(experiment_root)[0]
    record = parse_experiment_out_of_sample_run_payload(payload)
    assert record.to_payload() == payload

    bad_version = copy.deepcopy(payload)
    bad_version["schema_version"] = 2
    with pytest.raises(ValueError, match="schema_version"):
        parse_experiment_out_of_sample_run_payload(bad_version)

    bad_schema = copy.deepcopy(payload)
    bad_schema["schema"] = "other"
    with pytest.raises(ValueError, match="schema"):
        parse_experiment_out_of_sample_run_payload(bad_schema)

    missing_metrics = copy.deepcopy(payload)
    missing_metrics["metrics"] = None
    with pytest.raises(ValueError, match="metrics"):
        parse_experiment_out_of_sample_run_payload(missing_metrics)

    failed_with_run = copy.deepcopy(payload)
    failed_with_run["status"] = "failed"
    failed_with_run["failure_reason"] = "模拟失败"
    with pytest.raises(ValueError, match="失败样本外运行"):
        parse_experiment_out_of_sample_run_payload(failed_with_run)

    extra_key = copy.deepcopy(payload)
    extra_key["unexpected"] = True
    with pytest.raises(ValueError, match="字段不符合约定"):
        parse_experiment_out_of_sample_run_payload(extra_key)

    with pytest.raises(ValueError, match="32 位小写十六进制"):
        find_experiment_out_of_sample_run(experiment_root, "not-a-uuid")
    with pytest.raises(ValueError, match="未知样本外运行记录标识"):
        find_experiment_out_of_sample_run(experiment_root, "0" * 32)

    # 隐藏临时目录与损坏 JSON 目录被跳过，不干扰唯一记录发现。
    hidden = experiment_root / ".tmp-backtest-experiment-out-of-sample-run-stale"
    hidden.mkdir()
    (hidden / "experiment-out-of-sample-run.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )
    corrupt = experiment_root / "corrupt-entry"
    corrupt.mkdir()
    (corrupt / "experiment-out-of-sample-run.json").write_text(
        "{not-json", encoding="utf-8"
    )
    found_directory, found_payload = find_experiment_out_of_sample_run(
        experiment_root, payload["out_of_sample_run_id"]
    )
    assert found_directory == oos_directory
    assert found_payload == payload

    # 重复样本外运行标识目录造成冲突时拒绝任取。
    duplicate = experiment_root / f"{oos_directory.name}-copy"
    shutil.copytree(oos_directory, duplicate)
    with pytest.raises(ValueError, match="样本外运行记录标识冲突"):
        find_experiment_out_of_sample_run(
            experiment_root, payload["out_of_sample_run_id"]
        )
    shutil.rmtree(duplicate)
    assert oos_directory.is_dir()
