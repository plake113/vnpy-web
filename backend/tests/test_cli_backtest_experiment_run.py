"""回测 CLI ``experiment run`` 样本内批量执行测试（issue #91）。

隔离命令行实验覆盖：

- 按预览顺序执行去重后的有效组合，每组独立运行并发布结果包；无效组合保留原因且
  不执行；成功但零笔平仓交易的组合正常发布指标与无定义原因；
- 每个有效组合独立初始化账户与策略实例；单个组合策略失败、归属校验失败、结果包
  发布中途失败只记录该组失败原因，不留下半成品，后续组合与其他已完成结果保留；
- 执行前只校验样本内参考日历；样本外区间数据缺失时仍能完成；
- 运行记录独立保留参数、阶段、状态、成功运行标识、行情快照、指标与失败原因，
  未执行与失败可区分，预览记录与已发布结果不被覆盖；
- 未知标识、重复标识、不支持版本与损坏预览记录拒绝执行且不写新记录或结果；
- 运行记录发布失败清理临时目录并保留已发布结果包。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

import app.services.backtest.experiment_store as experiment_store_module
import app.services.backtest.publish as publish_module
from app.cli import backtest as cli
from app.domain.enums import Interval
from app.domain.strategy import Action, Observation
from app.domain.strategy_registry import (
    StrategyDescriptor,
    StrategyParameterSpec,
    StrategyParameterType,
    StrategyRegistry,
)
from app.services.market_store import MarketStore
from tests.market_seed import write_daily, write_daily_attributed
from tests.test_cli_backtest import KEY, install_settings, seed_database
from tests.test_cli_backtest_experiment_preview import (
    DUAL_MA_ID,
    DUAL_MA_VERSION,
    RESULT_FILES,
    _preview_args,
    write_preview_fixture,
)

REFERENCE_KEY = "000300.XSHG"


def _utc_close(day: int) -> datetime:
    return datetime(2024, 1, day, 7, 0, tzinfo=UTC)


def _experiment_run_args(
    market_root: Path,
    experiment_root: Path,
    output_root: Path,
    *,
    experiment_id: str,
) -> list[str]:
    return [
        "experiment",
        "run",
        "--experiment-id",
        experiment_id,
        "--experiment-root",
        str(experiment_root),
        "--output-root",
        str(output_root),
        "--market-root",
        str(market_root),
    ]


def _preview_directories(experiment_root: Path) -> list[Path]:
    return [
        entry
        for entry in sorted(experiment_root.iterdir())
        if entry.is_dir()
        and not entry.name.startswith(".")
        and (entry / "experiment.json").is_file()
    ]


def _make_preview(
    market_root: Path,
    experiment_root: Path,
    **overrides: Any,
) -> tuple[Path, dict[str, Any]]:
    assert cli.main(_preview_args(market_root, experiment_root, **overrides)) == 0
    directories = _preview_directories(experiment_root)
    assert len(directories) == 1
    directory = directories[0]
    payload = json.loads(
        (directory / "experiment.json").read_text(encoding="utf-8")
    )
    assert isinstance(payload, dict)
    return directory, payload


def _run_record_directories(
    experiment_root: Path,
) -> list[tuple[Path, dict[str, Any]]]:
    entries: list[tuple[Path, dict[str, Any]]] = []
    for entry in sorted(experiment_root.iterdir()):
        if entry.name.startswith(".") or not entry.is_dir():
            continue
        record_path = entry / "experiment-run.json"
        if not record_path.is_file():
            continue
        payload = json.loads(record_path.read_text(encoding="utf-8"))
        assert isinstance(payload, dict)
        entries.append((entry, payload))
    return entries


def _result_directories(output_root: Path) -> list[Path]:
    if not output_root.exists():
        return []
    return [
        entry
        for entry in sorted(output_root.iterdir())
        if entry.is_dir() and not entry.name.startswith(".")
    ]


def _tree_snapshot(root: Path) -> dict[str, dict[str, bytes]]:
    return {
        entry.name: {
            item.name: item.read_bytes()
            for item in sorted(entry.iterdir())
            if item.is_file()
        }
        for entry in sorted(root.iterdir())
        if entry.is_dir()
    }


def _write_missing_attribution_market(root: Path) -> None:
    """写入带归属行情后，把候选标的第 5 个样本内交易日的批次置为 NULL。"""
    rows: list[tuple[Any, ...]] = []
    for day in range(1, 23):
        rows.append(
            (
                "XSHG",
                "000300",
                datetime(2024, 1, day, 7, 0),
                10.0,
                10.2,
                9.9,
                10.1,
                100,
                1010.0,
                3,
            )
        )
        close = 100.0 + 0.1 * (day - 1)
        rows.append(
            (
                "XSHG",
                "600000",
                datetime(2024, 1, day, 7, 0),
                close - 0.1,
                close + 0.3,
                close - 0.2,
                close,
                10000,
                close * 10000,
                3,
            )
        )
    write_daily_attributed(root, rows)
    batch_ids: dict[tuple[str, datetime], str | None] = {}
    store = MarketStore(root)
    try:
        for key in (REFERENCE_KEY, KEY):
            for item in store.bars_with_attribution(
                key,
                Interval.DAILY,
                _utc_close(1),
                _utc_close(23),
            ):
                batch_ids[(key, item.bar.datetime)] = item.ingest_batch_id
    finally:
        store.close()
    normalized: list[tuple[Any, ...]] = []
    for row in rows:
        key = f"{row[1]}.{row[0]}"
        moment = row[2].replace(tzinfo=UTC)
        batch_id = batch_ids[(key, moment)]
        if key == KEY and moment == _utc_close(5):
            batch_id = None
        normalized.append((*row, batch_id))
    write_daily(root, normalized)


@pytest.fixture
def run_context(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Path, Path, Path]:
    market_root = tmp_path / "market"
    write_preview_fixture(market_root)
    url = seed_database(tmp_path)
    install_settings(monkeypatch, database_url=url, market_root=market_root)
    return market_root, tmp_path / "experiments", tmp_path / "results"


class _ProbePolicy:
    def __init__(self, mode: int) -> None:
        self.mode = mode
        self.calls = 0

    def __call__(self, observation: Observation) -> Action:
        assert isinstance(observation, Observation)
        self.calls += 1
        if self.mode == 2:
            raise RuntimeError("模拟策略失败")
        return Action()


def _probe_registry(instances: list[_ProbePolicy]) -> StrategyRegistry:
    descriptor = StrategyDescriptor(
        strategy_id="probe",
        version="1",
        purpose="测试：按 mode 参数触发单组失败",
        interval=Interval.DAILY,
        minimum_lookback_bars=1,
        parameters=(
            StrategyParameterSpec(
                name="mode",
                value_type=StrategyParameterType.INTEGER,
                required=True,
                description="模式：2 触发失败",
                minimum=1,
                maximum=3,
            ),
        ),
    )

    def factory(context: Any) -> _ProbePolicy:
        mode = context.parameters["mode"]
        assert isinstance(mode, int)
        policy = _ProbePolicy(mode)
        instances.append(policy)
        return policy

    registry = StrategyRegistry()
    registry.register(descriptor, factory=factory)
    return registry


# ------------------------------------------------------------------ 成功路径


def test_run_success_records_all_combinations_and_publishes_valid_packages(
    run_context: tuple[Path, Path, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, output_root = run_context
    preview_dir, preview_payload = _make_preview(
        market_root,
        experiment_root,
        candidates=("fast_period=2,2,02,5", "slow_period=3,3,5"),
    )
    before_preview = _tree_snapshot(experiment_root)
    capsys.readouterr()

    exit_code = cli.main(
        _experiment_run_args(
            market_root,
            experiment_root,
            output_root,
            experiment_id=preview_payload["experiment_id"],
        )
    )

    assert exit_code == 0
    output = capsys.readouterr().out
    assert "实验运行（样本内批量执行；仅读取样本内参考日历与候选价格）" in output
    assert f"预览实验标识：{preview_payload['experiment_id']}" in output
    assert "阶段：in_sample" in output
    assert "组合统计：共 4 个；已完成 2 个，失败 0 个，未执行 2 个" in output
    assert "运行标识：" in output
    assert "行情快照：sha256:" in output
    assert "win_rate=null（没有平仓交易，胜率分母为 0）" in output
    assert "字段 fast_lt_slow" in output
    assert "实验运行记录：" in output

    run_entries = _run_record_directories(experiment_root)
    assert len(run_entries) == 1
    run_directory, record = run_entries[0]
    assert [item.name for item in run_directory.iterdir()] == [
        "experiment-run.json"
    ]
    assert record["schema"] == "backtest.experiment_run"
    assert record["schema_version"] == 1
    assert len(record["experiment_run_id"]) == 32
    assert record["preview_experiment_id"] == preview_payload["experiment_id"]
    assert record["stage"] == "in_sample"
    assert record["strategy"] == {
        "id": DUAL_MA_ID,
        "version": DUAL_MA_VERSION,
    }
    assert record["conditions"] == preview_payload["conditions"]
    assert record["interval"] == preview_payload["intervals"]["in_sample"]
    assert record["ranking"] == preview_payload["ranking"]
    assert record["summary"] == {
        "total_combinations": 4,
        "completed_count": 2,
        "failed_count": 0,
        "not_executed_count": 2,
    }

    combinations = record["combinations"]
    assert [item["ordinal"] for item in combinations] == [1, 2, 3, 4]
    assert [
        (item["ordinal"], item["parameters"])
        for item in combinations
    ] == [
        (1, {"fast_period": 2, "slow_period": 3}),
        (2, {"fast_period": 2, "slow_period": 5}),
        (3, {"fast_period": 5, "slow_period": 3}),
        (4, {"fast_period": 5, "slow_period": 5}),
    ]
    completed = [item for item in combinations if item["status"] == "completed"]
    not_executed = [
        item for item in combinations if item["status"] == "not_executed"
    ]
    assert len(completed) == 2 and len(not_executed) == 2
    assert [
        (item["ordinal"], item["status"])
        for item in combinations
    ] == [
        (1, "completed"),
        (2, "completed"),
        (3, "not_executed"),
        (4, "not_executed"),
    ]
    preview_invalid = preview_payload["preview"]["invalid_combinations"]
    for record_item, preview_item in zip(
        not_executed, preview_invalid, strict=True
    ):
        assert record_item["issues"] == preview_item["issues"]
        assert record_item["stage"] == "in_sample"
        assert record_item["run_id"] is None
        assert record_item["data_snapshot_id"] is None
        assert record_item["metrics"] is None
        assert record_item["failure_reason"] is None
    for item in completed:
        assert len(item["run_id"]) == 32
        assert item["data_snapshot_id"].startswith("sha256:")
        assert item["metrics"]["metrics"]["trade_count"] == 0
        assert "win_rate" in item["metrics"]["unavailable"]
        assert item["issues"] == []
        assert item["failure_reason"] is None

    result_dirs = _result_directories(output_root)
    assert len(result_dirs) == 2
    assert not [
        item.name
        for item in output_root.iterdir()
        if item.name.startswith(".tmp-backtest-result-")
    ]
    manifests: dict[str, tuple[Path, dict[str, Any], dict[str, Any]]] = {}
    for directory in result_dirs:
        assert sorted(item.name for item in directory.iterdir()) == sorted(
            RESULT_FILES
        )
        manifest = json.loads(
            (directory / "manifest.json").read_text(encoding="utf-8")
        )
        metrics = json.loads(
            (directory / "metrics.json").read_text(encoding="utf-8")
        )
        manifests[manifest["run_id"]] = (directory, manifest, metrics)
    assert sorted(manifests) == sorted(item["run_id"] for item in completed)
    for item in completed:
        _directory, manifest, metrics = manifests[item["run_id"]]
        assert manifest["strategy"]["id"] == DUAL_MA_ID
        assert manifest["strategy"]["version"] == DUAL_MA_VERSION
        assert manifest["strategy"]["parameters"] == item["parameters"]
        assert manifest["requested_date_range"]["start_date"] == "2024-01-01"
        assert manifest["requested_date_range"]["end_date"] == "2024-01-10"
        assert manifest["actual_sessions"]["session_count"] == 10
        assert manifest["market_data"]["snapshot_id"] == item["data_snapshot_id"]
        assert metrics == item["metrics"]

    assert _tree_snapshot(experiment_root)[preview_dir.name] == before_preview[
        preview_dir.name
    ]
    assert not [
        item.name
        for item in experiment_root.iterdir()
        if item.name.startswith(".tmp-backtest-experiment-run-")
    ]
    assert not [
        item.name
        for item in experiment_root.iterdir()
        if item.name.startswith(".tmp-backtest-experiment-") and item.is_dir()
    ]


def test_run_does_not_read_out_of_sample_calendar_or_candidate_prices(
    run_context: tuple[Path, Path, Path],
) -> None:
    market_root, experiment_root, output_root = run_context
    _preview_dir, preview_payload = _make_preview(market_root, experiment_root)

    in_sample_only = output_root.parent / "in-sample-only-market"
    write_preview_fixture(
        in_sample_only,
        reference_days=set(range(1, 11)),
        candidate_days=set(range(1, 11)),
    )

    exit_code = cli.main(
        _experiment_run_args(
            in_sample_only,
            experiment_root,
            output_root,
            experiment_id=preview_payload["experiment_id"],
        )
    )

    assert exit_code == 0
    _directory, record = _run_record_directories(experiment_root)[0]
    assert record["interval"] == preview_payload["intervals"]["in_sample"]
    completed = [
        item for item in record["combinations"] if item["status"] == "completed"
    ]
    assert len(completed) == 2
    for directory in _result_directories(output_root):
        manifest = json.loads(
            (directory / "manifest.json").read_text(encoding="utf-8")
        )
        assert manifest["requested_date_range"]["end_date"] == "2024-01-10"
        assert manifest["actual_sessions"]["session_count"] == 10
        daily_lines = (directory / "daily.jsonl").read_text(
            encoding="utf-8"
        ).splitlines()
        assert len(daily_lines) == 10


# ------------------------------------------------------------------ 失败隔离


def test_run_single_combination_failure_isolated_and_state_is_independent(
    run_context: tuple[Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, output_root = run_context
    instances: list[_ProbePolicy] = []
    registry = _probe_registry(instances)
    monkeypatch.setattr(
        cli, "builtin_strategy_registry", lambda: registry
    )
    _preview_dir, preview_payload = _make_preview(
        market_root,
        experiment_root,
        strategy_id="probe",
        strategy_version="1",
        candidates=("mode=1,2,3",),
        lookback_bars="1",
        target_metric="trade_count",
        sort_direction="asc",
    )
    before_preview = _tree_snapshot(experiment_root)
    capsys.readouterr()

    exit_code = cli.main(
        _experiment_run_args(
            market_root,
            experiment_root,
            output_root,
            experiment_id=preview_payload["experiment_id"],
        )
    )

    assert exit_code == 1
    output = capsys.readouterr().out
    assert "组合统计：共 3 个；已完成 2 个，失败 1 个，未执行 0 个" in output
    assert "失败原因：模拟策略失败" in output
    assert len(instances) == 3
    assert len({id(item) for item in instances}) == 3

    _run_directory, record = _run_record_directories(experiment_root)[0]
    statuses = [item["status"] for item in record["combinations"]]
    assert statuses == ["completed", "failed", "completed"]
    failed = record["combinations"][1]
    assert failed["ordinal"] == 2
    assert failed["parameters"] == {"mode": 2}
    assert failed["stage"] == "in_sample"
    assert failed["failure_reason"] == "模拟策略失败"
    assert failed["run_id"] is None
    assert failed["data_snapshot_id"] is None
    assert failed["metrics"] is None
    assert failed["issues"] == []
    assert record["summary"] == {
        "total_combinations": 3,
        "completed_count": 2,
        "failed_count": 1,
        "not_executed_count": 0,
    }

    result_dirs = _result_directories(output_root)
    assert len(result_dirs) == 2
    published_modes: set[int] = set()
    for directory in result_dirs:
        assert sorted(item.name for item in directory.iterdir()) == sorted(
            RESULT_FILES
        )
        manifest = json.loads(
            (directory / "manifest.json").read_text(encoding="utf-8")
        )
        assert manifest["strategy"]["parameters"]["mode"] in {1, 3}
        published_modes.add(manifest["strategy"]["parameters"]["mode"])
        daily = [
            json.loads(line)
            for line in (directory / "daily.jsonl").read_text(
                encoding="utf-8"
            ).splitlines()
        ]
        assert daily[0]["initial_capital"] == "100000"
    assert published_modes == {1, 3}
    assert not [
        item.name
        for item in output_root.iterdir()
        if item.name.startswith(".tmp-backtest-result-")
    ]
    assert _tree_snapshot(experiment_root)[_preview_dir.name] == before_preview[
        _preview_dir.name
    ]


def test_run_attribution_failure_records_failure_without_result_package(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root = tmp_path / "market-missing-attribution"
    _write_missing_attribution_market(market_root)
    url = seed_database(tmp_path)
    install_settings(monkeypatch, database_url=url, market_root=market_root)
    experiment_root = tmp_path / "experiments"
    output_root = tmp_path / "results"
    _preview_dir, preview_payload = _make_preview(
        market_root,
        experiment_root,
        candidates=("fast_period=2", "slow_period=3"),
        lookback_bars="4",
    )
    capsys.readouterr()

    exit_code = cli.main(
        _experiment_run_args(
            market_root,
            experiment_root,
            output_root,
            experiment_id=preview_payload["experiment_id"],
        )
    )

    assert exit_code == 1
    assert "ingest_batch_id" in capsys.readouterr().out
    assert _result_directories(output_root) == []
    assert not output_root.exists()
    _run_directory, record = _run_record_directories(experiment_root)[0]
    combination = record["combinations"][0]
    assert combination["status"] == "failed"
    assert combination["stage"] == "in_sample"
    assert "ingest_batch_id" in combination["failure_reason"]
    assert "第 5 行" in combination["failure_reason"]
    assert combination["run_id"] is None
    assert combination["data_snapshot_id"] is None
    assert combination["metrics"] is None
    assert record["summary"]["failed_count"] == 1


def test_run_publish_failure_mid_package_cleans_partial_and_keeps_others(
    run_context: tuple[Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, output_root = run_context
    _preview_dir, preview_payload = _make_preview(
        market_root,
        experiment_root,
        candidates=("fast_period=2,5", "slow_period=3,5"),
    )
    before_preview = _tree_snapshot(experiment_root)
    real_write = publish_module._write_artifact
    calls = {"count": 0}

    def flaky_write(path: Path, content: str) -> None:
        calls["count"] += 1
        if calls["count"] == 7:
            raise OSError("模拟结果包写入失败")
        real_write(path, content)

    monkeypatch.setattr(publish_module, "_write_artifact", flaky_write)
    capsys.readouterr()

    exit_code = cli.main(
        _experiment_run_args(
            market_root,
            experiment_root,
            output_root,
            experiment_id=preview_payload["experiment_id"],
        )
    )

    assert exit_code == 1
    assert "失败原因：模拟结果包写入失败" in capsys.readouterr().out
    result_dirs = _result_directories(output_root)
    assert len(result_dirs) == 1
    assert sorted(item.name for item in result_dirs[0].iterdir()) == sorted(
        RESULT_FILES
    )
    assert not [
        item.name
        for item in output_root.iterdir()
        if item.name.startswith(".tmp-backtest-result-")
    ]
    _run_directory, record = _run_record_directories(experiment_root)[0]
    assert [item["status"] for item in record["combinations"]] == [
        "completed",
        "failed",
        "not_executed",
        "not_executed",
    ]
    assert record["combinations"][1]["failure_reason"] == "模拟结果包写入失败"
    assert record["summary"] == {
        "total_combinations": 4,
        "completed_count": 1,
        "failed_count": 1,
        "not_executed_count": 2,
    }
    assert _tree_snapshot(experiment_root)[_preview_dir.name] == before_preview[
        _preview_dir.name
    ]


def test_run_record_publish_failure_cleans_temp_and_preserves_result_packages(
    run_context: tuple[Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, output_root = run_context
    preview_dir, preview_payload = _make_preview(
        market_root,
        experiment_root,
        candidates=("fast_period=2", "slow_period=3"),
        lookback_bars="4",
    )
    before_preview = _tree_snapshot(experiment_root)

    def fail_write(path: Path, content: str) -> None:
        raise OSError("模拟运行记录发布失败")

    monkeypatch.setattr(experiment_store_module, "_write_artifact", fail_write)
    capsys.readouterr()

    exit_code = cli.main(
        _experiment_run_args(
            market_root,
            experiment_root,
            output_root,
            experiment_id=preview_payload["experiment_id"],
        )
    )

    assert exit_code == 1
    assert "模拟运行记录发布失败" in capsys.readouterr().err
    result_dirs = _result_directories(output_root)
    assert len(result_dirs) == 1
    manifest = json.loads(
        (result_dirs[0] / "manifest.json").read_text(encoding="utf-8")
    )
    assert manifest["requested_date_range"]["start_date"] == "2024-01-01"
    assert manifest["requested_date_range"]["end_date"] == "2024-01-10"
    assert _tree_snapshot(experiment_root) == before_preview
    assert [entry.name for entry in experiment_root.iterdir()] == [
        preview_dir.name
    ]
    assert not [
        item.name
        for item in experiment_root.iterdir()
        if item.name.startswith(".tmp-backtest-experiment-run-")
    ]


# ------------------------------------------------------------------ 预览校验拒绝


def test_run_rejects_unknown_duplicate_and_corrupted_previews_without_writes(
    run_context: tuple[Path, Path, Path],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, output_root = run_context
    _preview_dir, preview_payload = _make_preview(market_root, experiment_root)
    experiment_id = preview_payload["experiment_id"]
    before_valid = _tree_snapshot(experiment_root)

    assert cli.main(
        _experiment_run_args(
            market_root,
            experiment_root,
            output_root,
            experiment_id="0" * 32,
        )
    ) == 1
    assert "未知实验标识" in capsys.readouterr().err
    assert not output_root.exists()
    assert _tree_snapshot(experiment_root) == before_valid

    bad_root = tmp_path / "bad-experiments"
    corrupt_dir = bad_root / "corrupt"
    corrupt_dir.mkdir(parents=True)
    corrupted = json.loads(json.dumps(preview_payload))
    corrupted["preview"]["valid_combinations"][0]["parameters"][
        "fast_period"
    ] = 99
    (corrupt_dir / "experiment.json").write_text(
        json.dumps(corrupted, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    before_corrupt = _tree_snapshot(bad_root)
    assert cli.main(
        _experiment_run_args(
            market_root,
            bad_root,
            output_root,
            experiment_id=experiment_id,
        )
    ) == 1
    assert "不一致或已损坏" in capsys.readouterr().err
    assert not output_root.exists()
    assert _tree_snapshot(bad_root) == before_corrupt

    future = json.loads(json.dumps(preview_payload))
    future["schema_version"] = 2
    future_root = tmp_path / "future-experiments"
    future_dir = future_root / "future"
    future_dir.mkdir(parents=True)
    (future_dir / "experiment.json").write_text(
        json.dumps(future, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    before_future = _tree_snapshot(future_root)
    assert cli.main(
        _experiment_run_args(
            market_root,
            future_root,
            output_root,
            experiment_id=experiment_id,
        )
    ) == 1
    assert "schema_version" in capsys.readouterr().err
    assert not output_root.exists()
    assert _tree_snapshot(future_root) == before_future

    conflict_root = tmp_path / "conflict-experiments"
    for name in ("first", "second"):
        directory = conflict_root / name
        directory.mkdir(parents=True)
        (directory / "experiment.json").write_text(
            json.dumps(preview_payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    before_conflict = _tree_snapshot(conflict_root)
    assert cli.main(
        _experiment_run_args(
            market_root,
            conflict_root,
            output_root,
            experiment_id=experiment_id,
        )
    ) == 1
    assert "实验标识冲突" in capsys.readouterr().err
    assert not output_root.exists()
    assert _tree_snapshot(conflict_root) == before_conflict


def test_run_ignores_hidden_experiment_temp_directories(
    run_context: tuple[Path, Path, Path],
) -> None:
    market_root, experiment_root, output_root = run_context
    _preview_dir, preview_payload = _make_preview(
        market_root,
        experiment_root,
        candidates=("fast_period=2", "slow_period=3"),
        lookback_bars="4",
    )
    hidden = experiment_root / ".tmp-backtest-experiment-orphan"
    hidden.mkdir()
    (hidden / "experiment.json").write_text(
        json.dumps(preview_payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    exit_code = cli.main(
        _experiment_run_args(
            market_root,
            experiment_root,
            output_root,
            experiment_id=preview_payload["experiment_id"],
        )
    )

    assert exit_code == 0
    assert len(_result_directories(output_root)) == 1
    assert len(_run_record_directories(experiment_root)) == 1
