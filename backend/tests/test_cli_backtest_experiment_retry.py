"""回测 CLI ``experiment retry`` / ``retry-history`` 失败重试与历史保留测试（issue #96）。

隔离命令行实验覆盖：

- 按实验、阶段与原尝试定位失败项，重试保留原参数、固定运行条件与原失败原因；
- 重试追加独立不可变记录并关联前一次尝试，不覆盖旧记录或已完成组合结果；
- 样本外重试复用冻结候选与原样本外区间，缺少有效冻结或配置被更改时拒绝；
- 连续失败后成功时逐次保留状态与关联、成功结果包唯一、历史结果与选择依据不变；
- 成功重试产生独立运行标识与结果引用，失败重试仍保留原因且不留下结果包；
- 样本内重试继续遵守已完成组合的行情快照一致性限制。
"""

from __future__ import annotations

import copy
import json
import multiprocessing
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import duckdb
import pytest

from app.cli import backtest as cli
from app.domain.enums import Interval
from app.domain.strategy import Action, Observation
from app.domain.strategy_registry import (
    StrategyDescriptor,
    StrategyParameterSpec,
    StrategyParameterType,
    StrategyRegistry,
)
from tests.test_cli_backtest import install_settings, seed_database
from tests.test_cli_backtest_experiment_freeze import _freeze_args, _freeze_directories
from tests.test_cli_backtest_experiment_oos import (
    _null_candidate_attribution,
    _oos_args,
    _oos_directories,
    _prepare_probe_freeze,
)
from tests.test_cli_backtest_experiment_preview import (
    _preview_args,
    write_preview_fixture,
)
from tests.test_cli_backtest_experiment_rank import _rank_args
from tests.test_cli_backtest_experiment_report import _report_args
from tests.test_cli_backtest_experiment_run import (
    _experiment_run_args,
    _run_record_directories,
    _tree_snapshot,
)

RETRY_ID = "retry-probe"
RETRY_VERSION = "1"


@dataclass
class _RetryState:
    failing_modes: set[int]


class _TogglePolicy:
    """按可切换的失败模式模拟连续失败后恢复成功。"""

    def __init__(self, mode: int, state: _RetryState) -> None:
        self.mode = mode
        self.state = state

    def __call__(self, observation: Observation) -> Action:
        assert isinstance(observation, Observation)
        if self.mode in self.state.failing_modes:
            raise RuntimeError("模拟策略运行失败")
        return Action()


def _retry_registry(state: _RetryState) -> StrategyRegistry:
    descriptor = StrategyDescriptor(
        strategy_id=RETRY_ID,
        version=RETRY_VERSION,
        purpose="测试：可切换失败模式的实验重试策略",
        interval=Interval.DAILY,
        minimum_lookback_bars=1,
        parameters=(
            StrategyParameterSpec(
                name="mode",
                value_type=StrategyParameterType.INTEGER,
                required=True,
                description="模式整数；命中失败集合时抛出策略异常",
                minimum=1,
                maximum=3,
            ),
        ),
    )

    def factory(context: Any) -> _TogglePolicy:
        mode = context.parameters["mode"]
        assert isinstance(mode, int)
        return _TogglePolicy(mode, state)

    registry = StrategyRegistry()
    registry.register(descriptor, factory=factory)
    return registry


def _retry_args(
    experiment_root: Path,
    output_root: Path,
    *,
    stage: str,
    attempt_id: str,
    market_root: Path | None = None,
    combination_ordinal: int | None = None,
) -> list[str]:
    args = [
        "experiment",
        "retry",
        "--stage",
        stage,
        "--attempt-id",
        attempt_id,
        "--experiment-root",
        str(experiment_root),
        "--output-root",
        str(output_root),
    ]
    if combination_ordinal is not None:
        args.extend(["--combination-ordinal", str(combination_ordinal)])
    if market_root is not None:
        args.extend(["--market-root", str(market_root)])
    return args


def _retry_history_args(
    experiment_root: Path,
    *,
    stage: str,
    attempt_id: str,
    combination_ordinal: int | None = None,
) -> list[str]:
    args = [
        "experiment",
        "retry-history",
        "--stage",
        stage,
        "--attempt-id",
        attempt_id,
        "--experiment-root",
        str(experiment_root),
    ]
    if combination_ordinal is not None:
        args.extend(["--combination-ordinal", str(combination_ordinal)])
    return args


def _retry_directories(
    experiment_root: Path,
) -> list[tuple[Path, dict[str, Any]]]:
    entries: list[tuple[Path, dict[str, Any]]] = []
    if not experiment_root.exists():
        return entries
    for entry in sorted(experiment_root.iterdir()):
        if entry.name.startswith(".") or not entry.is_dir():
            continue
        record_path = entry / "experiment-retry.json"
        if not record_path.is_file():
            continue
        payload = json.loads(record_path.read_text(encoding="utf-8"))
        assert isinstance(payload, dict)
        entries.append((entry, payload))
    return entries


def _find_retry(
    experiment_root: Path,
    *,
    previous_attempt_id: str | None = None,
    status: str | None = None,
) -> dict[str, Any]:
    matches = [
        payload
        for _, payload in _retry_directories(experiment_root)
        if (
            previous_attempt_id is None
            or payload["previous_attempt_id"] == previous_attempt_id
        )
        and (status is None or payload["status"] == status)
    ]
    assert len(matches) == 1, matches
    return matches[0]


def _rewrite_in_sample_prices(market_root: Path) -> None:
    """只改写样本内（2024-01-10 及之前）候选标的价格列，保留批次归属。"""
    path = market_root / "d" / "ts_major" / "data.parquet"
    temp = market_root / "d" / "ts_major" / "data.in-sample.parquet"
    connection = duckdb.connect()
    try:
        connection.execute(
            "CREATE TABLE rows AS SELECT * FROM read_parquet(?)",
            [str(path)],
        )
        connection.execute(
            """
            UPDATE rows
            SET close = 200.25,
                open = 200.15,
                high = 200.55,
                low = 200.05,
                amount = 200.25 * volume
            WHERE symbol = '600000'
              AND ts <= TIMESTAMP '2024-01-10 00:00:00'
            """
        )
        connection.execute(
            "COPY rows TO ? (FORMAT PARQUET)", [str(temp)]
        )
    finally:
        connection.close()
    temp.replace(path)


def _prepare_in_sample_failure(
    market_root: Path,
    experiment_root: Path,
    output_root: Path,
    state: _RetryState,
    *,
    candidates: tuple[str, ...] = ("mode=1,2",),
) -> tuple[dict[str, Any], dict[str, Any]]:
    state.failing_modes = {2}
    assert (
        cli.main(
            _preview_args(
                market_root,
                experiment_root,
                strategy_id=RETRY_ID,
                strategy_version=RETRY_VERSION,
                candidates=candidates,
                lookback_bars="1",
                target_metric="trade_count",
                sort_direction="desc",
            )
        )
        == 0
    )
    preview_entries = [
        entry
        for entry in sorted(experiment_root.iterdir())
        if entry.is_dir()
        and not entry.name.startswith(".")
        and (entry / "experiment.json").is_file()
    ]
    assert len(preview_entries) == 1
    preview_payload = json.loads(
        (preview_entries[0] / "experiment.json").read_text(encoding="utf-8")
    )
    exit_code = cli.main(
        _experiment_run_args(
            market_root,
            experiment_root,
            output_root,
            experiment_id=preview_payload["experiment_id"],
        )
    )
    assert exit_code == 1
    run_entries = _run_record_directories(experiment_root)
    assert len(run_entries) == 1
    return preview_payload, run_entries[0][1]


@pytest.fixture
def retry_context(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Path, Path, Path, _RetryState]:
    market_root = tmp_path / "market"
    write_preview_fixture(market_root)
    url = seed_database(tmp_path)
    install_settings(monkeypatch, database_url=url, market_root=market_root)
    state = _RetryState(failing_modes=set())
    registry = _retry_registry(state)
    monkeypatch.setattr(cli, "builtin_strategy_registry", lambda: registry)
    return (
        market_root,
        tmp_path / "experiments",
        tmp_path / "results",
        state,
    )


def test_in_sample_retry_failure_then_success_preserves_history_and_results(
    retry_context: tuple[Path, Path, Path, _RetryState],
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, output_root, state = retry_context
    preview_payload, run_payload = _prepare_in_sample_failure(
        market_root, experiment_root, output_root, state
    )
    capsys.readouterr()
    run_id = run_payload["experiment_run_id"]
    failed_combination = run_payload["combinations"][1]
    completed_combination = run_payload["combinations"][0]
    assert failed_combination["status"] == "failed"
    assert failed_combination["failure_reason"] == "模拟策略运行失败"
    assert completed_combination["status"] == "completed"
    before_experiment = _tree_snapshot(experiment_root)
    before_output = _tree_snapshot(output_root)
    original_run_path = _run_record_directories(experiment_root)[0][0] / (
        "experiment-run.json"
    )
    original_run_bytes = original_run_path.read_bytes()

    # 恢复策略后重试失败组合。
    state.failing_modes = set()
    exit_code = cli.main(
        _retry_args(
            experiment_root,
            output_root,
            stage="in_sample",
            attempt_id=run_id,
            market_root=market_root,
            combination_ordinal=2,
        )
    )

    assert exit_code == 0
    output = capsys.readouterr().out
    assert "状态：已完成" in output
    assert f"前一次失败原因：{failed_combination['failure_reason']}" in output
    retry_entries = _retry_directories(experiment_root)
    assert len(retry_entries) == 1
    retry_directory, retry_payload = retry_entries[0]
    assert retry_payload["stage"] == "in_sample"
    assert retry_payload["freeze_id"] is None
    assert retry_payload["experiment_run_id"] == run_id
    assert retry_payload["preview_experiment_id"] == preview_payload["experiment_id"]
    assert retry_payload["combination_ordinal"] == 2
    assert retry_payload["strategy"] == run_payload["strategy"]
    assert retry_payload["parameters"] == failed_combination["parameters"]
    assert retry_payload["conditions"] == run_payload["conditions"]
    assert retry_payload["interval"] == run_payload["interval"]
    assert retry_payload["ranking"] == run_payload["ranking"]
    assert retry_payload["previous_attempt_kind"] == "experiment_run_combination"
    assert retry_payload["previous_attempt_id"] == run_id
    assert (
        retry_payload["previous_failure_reason"]
        == failed_combination["failure_reason"]
    )
    assert retry_payload["status"] == "completed"
    assert retry_payload["run_id"] not in (
        None,
        completed_combination["run_id"],
    )
    assert (
        retry_payload["data_snapshot_id"]
        == completed_combination["data_snapshot_id"]
    )
    assert retry_payload["metrics"]["metrics"]["trade_count"] == 0
    assert retry_payload["failure_reason"] is None
    assert (retry_directory / "experiment-retry.json").is_file()

    # 原运行记录、已完成组合结果包与预览字节不变；只新增一个成功结果包。
    assert original_run_path.read_bytes() == original_run_bytes
    for name, files in before_experiment.items():
        assert _tree_snapshot(experiment_root)[name] == files
    after_output = _tree_snapshot(output_root)
    for name, files in before_output.items():
        assert after_output[name] == files
    new_output_names = sorted(set(after_output) - set(before_output))
    assert len(new_output_names) == 1
    new_package_directory = output_root / new_output_names[0]
    package_manifest = json.loads(
        (new_package_directory / "manifest.json").read_text(encoding="utf-8")
    )
    assert package_manifest["run_id"] == retry_payload["run_id"]
    assert (
        package_manifest["market_data"]["snapshot_id"]
        == retry_payload["data_snapshot_id"]
    )

    # 只读历史可追溯原失败记录、每次尝试与最终结果。
    before_history_experiment = _tree_snapshot(experiment_root)
    before_history_output = _tree_snapshot(output_root)
    assert (
        cli.main(
            _retry_history_args(
                experiment_root,
                stage="in_sample",
                attempt_id=run_id,
                combination_ordinal=2,
            )
        )
        == 0
    )
    history_output = capsys.readouterr().out
    assert "重试历史" in history_output
    assert f"原失败原因：{failed_combination['failure_reason']}" in history_output
    assert run_id in history_output
    assert retry_payload["retry_id"] in history_output
    assert "状态：失败" in history_output
    assert "状态：已完成" in history_output
    assert "固定运行条件：" in history_output
    assert f"运行标识：{retry_payload['run_id']}" in history_output
    assert _tree_snapshot(experiment_root) == before_history_experiment
    assert _tree_snapshot(output_root) == before_history_output

    # 已完成组合不能被重新运行；已有重试链的最新成功尝试也不能再重试。
    assert (
        cli.main(
            _retry_args(
                experiment_root,
                output_root,
                stage="in_sample",
                attempt_id=run_id,
                market_root=market_root,
                combination_ordinal=1,
            )
        )
        == 1
    )
    assert (
        cli.main(
            _retry_args(
                experiment_root,
                output_root,
                stage="in_sample",
                attempt_id=run_id,
                market_root=market_root,
                combination_ordinal=2,
            )
        )
        == 1
    )
    assert (
        cli.main(
            _retry_args(
                experiment_root,
                output_root,
                stage="in_sample",
                attempt_id=retry_payload["retry_id"],
                market_root=market_root,
                combination_ordinal=2,
            )
        )
        == 1
    )
    assert len(_retry_directories(experiment_root)) == 1
    assert _tree_snapshot(output_root) == after_output
    assert original_run_path.read_bytes() == original_run_bytes


def test_in_sample_consecutive_failures_then_success_append_chain(
    retry_context: tuple[Path, Path, Path, _RetryState],
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, output_root, state = retry_context
    preview_payload, run_payload = _prepare_in_sample_failure(
        market_root, experiment_root, output_root, state
    )
    capsys.readouterr()
    run_id = run_payload["experiment_run_id"]
    baseline_snapshot = run_payload["combinations"][0]["data_snapshot_id"]
    before_output = _tree_snapshot(output_root)
    original_run_path = _run_record_directories(experiment_root)[0][0] / (
        "experiment-run.json"
    )
    original_run_bytes = original_run_path.read_bytes()

    # 策略仍失败：第一次重试追加失败记录且不发布结果包。
    assert (
        cli.main(
            _retry_args(
                experiment_root,
                output_root,
                stage="in_sample",
                attempt_id=run_id,
                market_root=market_root,
                combination_ordinal=2,
            )
        )
        == 1
    )
    first_retry = _find_retry(
        experiment_root, previous_attempt_id=run_id, status="failed"
    )
    assert first_retry["status"] == "failed"
    assert first_retry["failure_reason"] == "模拟策略运行失败"
    assert first_retry["run_id"] is None
    assert first_retry["data_snapshot_id"] is None
    assert first_retry["metrics"] is None
    assert first_retry["previous_attempt_kind"] == "experiment_run_combination"
    assert first_retry["previous_attempt_id"] == run_id
    assert first_retry["previous_failure_reason"] == "模拟策略运行失败"
    assert _tree_snapshot(output_root) == before_output

    # 第二次重试仍失败：关联第一次失败重试记录。
    assert (
        cli.main(
            _retry_args(
                experiment_root,
                output_root,
                stage="in_sample",
                attempt_id=first_retry["retry_id"],
                market_root=market_root,
                combination_ordinal=2,
            )
        )
        == 1
    )
    second_retry = _find_retry(
        experiment_root,
        previous_attempt_id=first_retry["retry_id"],
        status="failed",
    )
    assert second_retry["retry_id"] != first_retry["retry_id"]
    assert second_retry["status"] == "failed"
    assert second_retry["previous_attempt_kind"] == "experiment_retry"
    assert second_retry["previous_attempt_id"] == first_retry["retry_id"]
    assert (
        second_retry["previous_failure_reason"]
        == first_retry["failure_reason"]
    )
    assert _tree_snapshot(output_root) == before_output

    # 策略恢复后第三次重试成功：独立运行标识、快照一致、唯一新增结果包。
    state.failing_modes = set()
    capsys.readouterr()
    assert (
        cli.main(
            _retry_args(
                experiment_root,
                output_root,
                stage="in_sample",
                attempt_id=second_retry["retry_id"],
                market_root=market_root,
                combination_ordinal=2,
            )
        )
        == 0
    )
    success_retry = _find_retry(
        experiment_root,
        previous_attempt_id=second_retry["retry_id"],
        status="completed",
    )
    assert success_retry["previous_attempt_kind"] == "experiment_retry"
    assert success_retry["previous_failure_reason"] == "模拟策略运行失败"
    assert success_retry["data_snapshot_id"] == baseline_snapshot
    assert success_retry["run_id"] is not None
    after_output = _tree_snapshot(output_root)
    new_output_names = sorted(set(after_output) - set(before_output))
    assert len(new_output_names) == 1
    package_manifest = json.loads(
        (output_root / new_output_names[0] / "manifest.json").read_text(
            encoding="utf-8"
        )
    )
    assert package_manifest["run_id"] == success_retry["run_id"]

    # 原记录与已完成组合包不变。
    assert original_run_path.read_bytes() == original_run_bytes
    for name, files in before_output.items():
        assert after_output[name] == files
    assert len(_retry_directories(experiment_root)) == 3
    assert (
        preview_payload["experiment_id"]
        == success_retry["preview_experiment_id"]
    )
    capsys.readouterr()

    assert (
        cli.main(
            _retry_history_args(
                experiment_root,
                stage="in_sample",
                attempt_id=run_id,
                combination_ordinal=2,
            )
        )
        == 0
    )
    history_output = capsys.readouterr().out
    positions = [
        history_output.index(identifier)
        for identifier in (
            run_id,
            first_retry["retry_id"],
            second_retry["retry_id"],
            success_retry["retry_id"],
        )
    ]
    assert positions == sorted(positions)
    assert history_output.count("状态：失败") == 3
    assert history_output.count("状态：已完成") == 1
    assert "成功结果包" not in history_output


def test_in_sample_retry_snapshot_mismatch_records_failure_without_package(
    retry_context: tuple[Path, Path, Path, _RetryState],
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, output_root, state = retry_context
    _, run_payload = _prepare_in_sample_failure(
        market_root, experiment_root, output_root, state
    )
    capsys.readouterr()
    run_id = run_payload["experiment_run_id"]
    before_output = _tree_snapshot(output_root)
    before_experiment = _tree_snapshot(experiment_root)

    # 样本内行情变化导致重试快照与已完成组合不一致：仍记录失败且不发布结果包。
    _rewrite_in_sample_prices(market_root)
    state.failing_modes = set()
    assert (
        cli.main(
            _retry_args(
                experiment_root,
                output_root,
                stage="in_sample",
                attempt_id=run_id,
                market_root=market_root,
                combination_ordinal=2,
            )
        )
        == 1
    )
    output = capsys.readouterr().out
    assert "状态：失败" in output
    assert "失败原因：" in output
    retry_payload = _retry_directories(experiment_root)[0][1]
    assert retry_payload["status"] == "failed"
    assert "行情快照" in retry_payload["failure_reason"]
    assert retry_payload["run_id"] is None
    assert retry_payload["data_snapshot_id"] is None
    assert retry_payload["metrics"] is None
    assert _tree_snapshot(output_root) == before_output
    for name, files in before_experiment.items():
        assert _tree_snapshot(experiment_root)[name] == files


def _recover_second_combination(
    context: tuple[Path, Path, Path, _RetryState],
) -> str:
    """两组首次均因归属缺失失败，先恢复序号 2，便于验证稍后发生的名次变化。"""
    market, experiments, results, state = context
    _null_candidate_attribution(market, 5)
    _, run = _prepare_in_sample_failure(market, experiments, results, state)
    assert [item["status"] for item in run["combinations"]] == ["failed", "failed"]
    write_preview_fixture(market)
    state.failing_modes.clear()
    run_id = run["experiment_run_id"]
    assert (
        cli.main(
            _retry_args(
                experiments,
                results,
                stage="in_sample",
                attempt_id=run_id,
                market_root=market,
                combination_ordinal=2,
            )
        )
        == 0
    )
    return run_id


def test_recovered_combinations_rank_freeze_and_validate_without_rewriting_history(
    retry_context: tuple[Path, Path, Path, _RetryState],
    capsys: pytest.CaptureFixture[str],
) -> None:
    market, experiments, results, _ = retry_context
    run_id = _recover_second_combination(retry_context)
    assert cli.main(_freeze_args(experiments, results, experiment_run_id=run_id, ordinal=2)) == 0
    old_freeze = _freeze_directories(experiments)[0][1]
    assert old_freeze["in_sample_result"]["rank"] == 1
    original_records = _tree_snapshot(experiments)
    original_packages = _tree_snapshot(results)
    assert (
        cli.main(
            _retry_args(
                experiments,
                results,
                stage="in_sample",
                attempt_id=run_id,
                market_root=market,
                combination_ordinal=1,
            )
        )
        == 0
    )
    retries = {item["combination_ordinal"]: item for _, item in _retry_directories(experiments)}
    capsys.readouterr()
    assert cli.main(_rank_args(experiments, results, experiment_run_id=run_id)) == 0
    ranking = capsys.readouterr().out
    assert "已完成 2 个；参与排序 2 个" in ranking
    for ordinal, retry in retries.items():
        assert ranking.count(retry["run_id"]) == 1
        assert (
            cli.main(
                _freeze_args(
                    experiments,
                    results,
                    experiment_run_id=run_id,
                    ordinal=ordinal,
                )
            )
            == 0
        )
        selected = next(
            item["in_sample_result"]
            for _, item in _freeze_directories(experiments)
            if item["freeze_id"] != old_freeze["freeze_id"]
            and item["in_sample_result"]["ordinal"] == ordinal
        )
        assert selected["rank"] == ordinal
        assert selected["run_id"] == retry["run_id"]
        assert selected["data_snapshot_id"] == retry["data_snapshot_id"]
        assert selected["target_metric_value"] == 0
    # 新旧冻结均可独立验证，过去的名次不受后续重试影响。
    assert len(_freeze_directories(experiments)) == 3
    for _, frozen in _freeze_directories(experiments):
        assert (
            cli.main(
                _oos_args(
                    experiments,
                    results,
                    freeze_id=frozen["freeze_id"],
                    market_root=market,
                )
            )
            == 0
        )
        assert cli.main(_report_args(experiments, results, freeze_id=frozen["freeze_id"])) == 0
    # 对旧冻结再执行一次样本外失败与恢复，重试启动也必须复核原名次。
    _null_candidate_attribution(market, 12)
    assert (
        cli.main(
            _oos_args(
                experiments,
                results,
                freeze_id=old_freeze["freeze_id"],
                market_root=market,
            )
        )
        == 1
    )
    failure = next(item for _, item in _oos_directories(experiments) if item["status"] == "failed")
    write_preview_fixture(market)
    assert (
        cli.main(
            _retry_args(
                experiments,
                results,
                stage="out_of_sample",
                attempt_id=failure["out_of_sample_run_id"],
                market_root=market,
            )
        )
        == 0
    )
    assert cli.main(_report_args(experiments, results, freeze_id=old_freeze["freeze_id"])) == 0
    for root, previous in ((experiments, original_records), (results, original_packages)):
        current = _tree_snapshot(root)
        assert all(current[name] == files for name, files in previous.items())
    capsys.readouterr()
    assert (
        cli.main(
            _retry_history_args(
                experiments,
                stage="in_sample",
                attempt_id=run_id,
                combination_ordinal=2,
            )
        )
        == 0
    )
    history = capsys.readouterr().out
    assert "状态：失败" in history and retries[2]["run_id"] in history


def test_first_successful_retry_sets_snapshot_for_all_remaining_combinations(
    retry_context: tuple[Path, Path, Path, _RetryState],
) -> None:
    market, experiments, results, _ = retry_context
    run_id = _recover_second_combination(retry_context)
    before = _tree_snapshot(results)
    _rewrite_in_sample_prices(market)
    assert (
        cli.main(
            _retry_args(
                experiments,
                results,
                stage="in_sample",
                attempt_id=run_id,
                market_root=market,
                combination_ordinal=1,
            )
        )
        == 1
    )
    failed = _find_retry(experiments, status="failed")
    assert "行情快照" in failed["failure_reason"]
    assert failed["run_id"] is None
    assert _tree_snapshot(results) == before


def test_conflicting_retry_snapshot_blocks_rank_and_freeze(
    retry_context: tuple[Path, Path, Path, _RetryState],
    capsys: pytest.CaptureFixture[str],
) -> None:
    market, experiments, results, _ = retry_context
    run_id = _recover_second_combination(retry_context)
    assert (
        cli.main(
            _retry_args(
                experiments,
                results,
                stage="in_sample",
                attempt_id=run_id,
                market_root=market,
                combination_ordinal=1,
            )
        )
        == 0
    )
    directory, retry = _retry_directories(experiments)[0]
    retry["data_snapshot_id"] = "sha256:" + "1" * 64
    (directory / "experiment-retry.json").write_text(json.dumps(retry), encoding="utf-8")
    before = _tree_snapshot(experiments), _tree_snapshot(results)
    capsys.readouterr()
    for args in (
        _rank_args(experiments, results, experiment_run_id=run_id),
        _freeze_args(experiments, results, experiment_run_id=run_id, ordinal=1),
    ):
        assert cli.main(args) == 1
        output = capsys.readouterr()
        assert "snapshot_conflict" in output.out + output.err
        assert retry["data_snapshot_id"] in output.out + output.err
    assert (_tree_snapshot(experiments), _tree_snapshot(results)) == before


def _prepare_oos_failure(
    market_root: Path,
    experiment_root: Path,
    output_root: Path,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    preview_payload, run_payload, freeze_payload = _prepare_probe_freeze(
        market_root, experiment_root, output_root
    )
    _null_candidate_attribution(market_root, 12)
    assert (
        cli.main(
            _oos_args(
                experiment_root,
                output_root,
                freeze_id=freeze_payload["freeze_id"],
                market_root=market_root,
            )
        )
        == 1
    )
    oos_entries = _oos_directories(experiment_root)
    assert len(oos_entries) == 1
    return preview_payload, run_payload, oos_entries[0][1]


def _paused_retry(args: list[str], entered: Any, release: Any) -> None:
    """在策略构建时暂停首个重试，让另一个调用竞争同一个失败尝试。"""
    from tests.test_cli_backtest_experiment_rank import PROBE_ID, PROBE_VERSION, _rank_registry

    parsed = cli.build_parser().parse_args(args)
    if parsed.stage == "in_sample":
        selection = _retry_registry(_RetryState(set())).select(RETRY_ID, RETRY_VERSION)
    else:
        selection = _rank_registry().select(PROBE_ID, PROBE_VERSION)

    def factory(context: Any) -> Any:
        entered.set()
        assert release.wait(30)
        return selection.factory(context)

    registry = StrategyRegistry()
    registry.register(selection.descriptor, factory=factory)
    assert cli.experiment_retry_command(parsed, registry=registry) == 0


@pytest.mark.parametrize(
    ("stage", "cross_process"),
    [("in_sample", False), ("in_sample", True), ("out_of_sample", True)],
)
def test_concurrent_retry_only_executes_once_and_preserves_linear_history(
    retry_context: tuple[Path, Path, Path, _RetryState],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    stage: str,
    cross_process: bool,
) -> None:
    from tests.test_cli_backtest_experiment_rank import _rank_registry

    market, experiments, results, state = retry_context
    if stage == "in_sample":
        _, run = _prepare_in_sample_failure(market, experiments, results, state)
        state.failing_modes.clear()
        parent = run["experiment_run_id"]
        ordinal = 2
    else:
        monkeypatch.setattr(cli, "builtin_strategy_registry", _rank_registry)
        _, _, run = _prepare_oos_failure(market, experiments, results)
        write_preview_fixture(market)
        parent = run["out_of_sample_run_id"]
        ordinal = None
    args = _retry_args(
        experiments, results, stage=stage, attempt_id=parent,
        combination_ordinal=ordinal, market_root=market,
    )
    history = _retry_history_args(
        experiments, stage=stage, attempt_id=parent, combination_ordinal=ordinal,
    )
    before = _tree_snapshot(results)
    capsys.readouterr()
    ctx = multiprocessing.get_context("spawn")
    entered = ctx.Event() if cross_process else threading.Event()
    release = ctx.Event() if cross_process else threading.Event()

    def contend() -> None:
        try:
            assert entered.wait(30)
            assert cli.main(history) == 0
            assert cli.main(args) == 1
            assert "正在重试" in capsys.readouterr().err
            assert not _retry_directories(experiments)
            assert _tree_snapshot(results) == before
        finally:
            release.set()

    if cross_process:
        worker = ctx.Process(target=_paused_retry, args=(args, entered, release))
        worker.start()
        try:
            contend()
        finally:
            worker.join(30)
            if worker.is_alive():
                worker.terminate()
                worker.join(10)
        assert worker.exitcode == 0
    else:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(_paused_retry, args, entered, release)
            contend()
            future.result(timeout=30)

    assert cli.main(args) == 1
    assert "已有后续重试记录" in capsys.readouterr().err
    assert cli.main(history) == 0
    [(_, record)] = _retry_directories(experiments)
    assert record["previous_attempt_id"] == parent
    assert record["status"] == "completed"
    after = _tree_snapshot(results)
    assert len(after) == len(before) + 1
    assert all(after[name] == files for name, files in before.items())


def test_oos_retry_reuses_frozen_candidate_and_keeps_history(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root = tmp_path / "market"
    write_preview_fixture(market_root)
    url = seed_database(tmp_path)
    install_settings(monkeypatch, database_url=url, market_root=market_root)
    from tests.test_cli_backtest_experiment_rank import _rank_registry

    registry = _rank_registry()
    monkeypatch.setattr(cli, "builtin_strategy_registry", lambda: registry)
    experiment_root = tmp_path / "experiments"
    output_root = tmp_path / "results"

    preview_payload, run_payload, oos_payload = _prepare_oos_failure(
        market_root, experiment_root, output_root
    )
    capsys.readouterr()
    freeze_payload = _freeze_directories(experiment_root)[0][1]
    assert oos_payload["status"] == "failed"
    assert "ingest_batch_id" in oos_payload["failure_reason"]
    before_experiment = _tree_snapshot(experiment_root)
    before_output = _tree_snapshot(output_root)

    # 恢复行情归属后按同一冻结记录与区间重试。
    write_preview_fixture(market_root)
    exit_code = cli.main(
        _retry_args(
            experiment_root,
            output_root,
            stage="out_of_sample",
            attempt_id=oos_payload["out_of_sample_run_id"],
            market_root=market_root,
        )
    )

    assert exit_code == 0
    output = capsys.readouterr().out
    assert "状态：已完成" in output
    assert f"前一次失败原因：{oos_payload['failure_reason']}" in output
    retry_entries = _retry_directories(experiment_root)
    assert len(retry_entries) == 1
    _, retry_payload = retry_entries[0]
    assert retry_payload["stage"] == "out_of_sample"
    assert retry_payload["freeze_id"] == freeze_payload["freeze_id"]
    assert (
        retry_payload["experiment_run_id"]
        == freeze_payload["experiment_run_id"]
    )
    assert (
        retry_payload["preview_experiment_id"]
        == preview_payload["experiment_id"]
    )
    assert retry_payload["combination_ordinal"] == 2
    assert retry_payload["strategy"] == freeze_payload["strategy"]
    assert retry_payload["parameters"] == freeze_payload["parameters"]
    assert retry_payload["conditions"] == freeze_payload["conditions"]
    assert (
        retry_payload["interval"]
        == freeze_payload["intervals"]["out_of_sample"]
    )
    assert retry_payload["ranking"] == freeze_payload["ranking"]
    assert retry_payload["previous_attempt_kind"] == "out_of_sample_run"
    assert (
        retry_payload["previous_attempt_id"]
        == oos_payload["out_of_sample_run_id"]
    )
    assert (
        retry_payload["previous_failure_reason"]
        == oos_payload["failure_reason"]
    )
    assert retry_payload["status"] == "completed"
    assert retry_payload["run_id"] is not None
    assert retry_payload["data_snapshot_id"] is not None
    assert retry_payload["metrics"] is not None
    assert retry_payload["failure_reason"] is None

    # 原冻结、样本内与失败样本外记录及结果包字节不变；只新增一个样本外结果包。
    after_experiment = _tree_snapshot(experiment_root)
    for name, files in before_experiment.items():
        assert after_experiment[name] == files
    after_output = _tree_snapshot(output_root)
    for name, files in before_output.items():
        assert after_output[name] == files
    new_output_names = sorted(set(after_output) - set(before_output))
    assert len(new_output_names) == 1
    new_manifest = json.loads(
        (output_root / new_output_names[0] / "manifest.json").read_text(
            encoding="utf-8"
        )
    )
    assert new_manifest["run_id"] == retry_payload["run_id"]
    assert (
        new_manifest["market_data"]["snapshot_id"]
        == retry_payload["data_snapshot_id"]
    )
    assert (
        freeze_payload["selection_rationale"]
        == "依据样本内交易次数与风险特征显式选择该候选"
    )
    assert run_payload["experiment_run_id"] == freeze_payload["experiment_run_id"]

    capsys.readouterr()
    assert (
        cli.main(
            _retry_history_args(
                experiment_root,
                stage="out_of_sample",
                attempt_id=oos_payload["out_of_sample_run_id"],
            )
        )
        == 0
    )
    history_output = capsys.readouterr().out
    assert "重试历史" in history_output
    assert oos_payload["out_of_sample_run_id"] in history_output
    assert retry_payload["retry_id"] in history_output
    assert "状态：失败" in history_output
    assert "状态：已完成" in history_output
    assert f"运行标识：{retry_payload['run_id']}" in history_output

    # 已成功的重试尝试与已重试的原尝试都不能再次重试。
    before_repeat = _tree_snapshot(experiment_root)
    before_repeat_output = _tree_snapshot(output_root)
    assert (
        cli.main(
            _retry_args(
                experiment_root,
                output_root,
                stage="out_of_sample",
                attempt_id=retry_payload["retry_id"],
                market_root=market_root,
            )
        )
        == 1
    )
    assert (
        cli.main(
            _retry_args(
                experiment_root,
                output_root,
                stage="out_of_sample",
                attempt_id=oos_payload["out_of_sample_run_id"],
                market_root=market_root,
            )
        )
        == 1
    )
    assert _tree_snapshot(experiment_root) == before_repeat
    assert _tree_snapshot(output_root) == before_repeat_output


def test_oos_consecutive_failures_then_success_append_chain(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root = tmp_path / "market"
    write_preview_fixture(market_root)
    url = seed_database(tmp_path)
    install_settings(monkeypatch, database_url=url, market_root=market_root)
    from tests.test_cli_backtest_experiment_rank import _rank_registry

    registry = _rank_registry()
    monkeypatch.setattr(cli, "builtin_strategy_registry", lambda: registry)
    experiment_root = tmp_path / "experiments"
    output_root = tmp_path / "results"

    _, _, oos_payload = _prepare_oos_failure(
        market_root, experiment_root, output_root
    )
    capsys.readouterr()
    before_output = _tree_snapshot(output_root)
    freeze_bytes = (
        _freeze_directories(experiment_root)[0][0] / "experiment-freeze.json"
    ).read_bytes()

    # 行情归属仍缺失：第一次样本外重试失败并关联原尝试。
    assert (
        cli.main(
            _retry_args(
                experiment_root,
                output_root,
                stage="out_of_sample",
                attempt_id=oos_payload["out_of_sample_run_id"],
                market_root=market_root,
            )
        )
        == 1
    )
    first_retry = _find_retry(
        experiment_root,
        previous_attempt_id=oos_payload["out_of_sample_run_id"],
        status="failed",
    )
    assert first_retry["status"] == "failed"
    assert "ingest_batch_id" in first_retry["failure_reason"]
    assert first_retry["run_id"] is None
    assert first_retry["data_snapshot_id"] is None
    assert first_retry["metrics"] is None
    assert first_retry["previous_attempt_kind"] == "out_of_sample_run"
    assert first_retry["previous_attempt_id"] == oos_payload["out_of_sample_run_id"]
    assert (
        first_retry["previous_failure_reason"]
        == oos_payload["failure_reason"]
    )
    assert _tree_snapshot(output_root) == before_output

    # 第二次重试仍失败：关联第一次失败重试。
    assert (
        cli.main(
            _retry_args(
                experiment_root,
                output_root,
                stage="out_of_sample",
                attempt_id=first_retry["retry_id"],
                market_root=market_root,
            )
        )
        == 1
    )
    second_retry = _find_retry(
        experiment_root,
        previous_attempt_id=first_retry["retry_id"],
        status="failed",
    )
    assert second_retry["previous_attempt_kind"] == "experiment_retry"
    assert (
        second_retry["previous_failure_reason"]
        == first_retry["failure_reason"]
    )
    assert _tree_snapshot(output_root) == before_output

    # 恢复归属后第三次重试成功：独立运行标识与唯一结果包。
    write_preview_fixture(market_root)
    assert (
        cli.main(
            _retry_args(
                experiment_root,
                output_root,
                stage="out_of_sample",
                attempt_id=second_retry["retry_id"],
                market_root=market_root,
            )
        )
        == 0
    )
    success_retry = _find_retry(
        experiment_root,
        previous_attempt_id=second_retry["retry_id"],
        status="completed",
    )
    assert success_retry["previous_attempt_kind"] == "experiment_retry"
    assert (
        success_retry["previous_failure_reason"]
        == second_retry["failure_reason"]
    )
    assert success_retry["run_id"] is not None
    after_output = _tree_snapshot(output_root)
    new_output_names = sorted(set(after_output) - set(before_output))
    assert len(new_output_names) == 1
    success_manifest = json.loads(
        (output_root / new_output_names[0] / "manifest.json").read_text(
            encoding="utf-8"
        )
    )
    assert success_manifest["run_id"] == success_retry["run_id"]
    assert (
        _freeze_directories(experiment_root)[0][0] / "experiment-freeze.json"
    ).read_bytes() == freeze_bytes

    capsys.readouterr()
    assert (
        cli.main(
            _retry_history_args(
                experiment_root,
                stage="out_of_sample",
                attempt_id=oos_payload["out_of_sample_run_id"],
            )
        )
        == 0
    )
    history_output = capsys.readouterr().out
    identifiers = (
        oos_payload["out_of_sample_run_id"],
        first_retry["retry_id"],
        second_retry["retry_id"],
        success_retry["retry_id"],
    )
    positions = [history_output.index(item) for item in identifiers]
    assert positions == sorted(positions)
    assert history_output.count("状态：失败") == 3
    assert history_output.count("状态：已完成") == 1

    before = _tree_snapshot(experiment_root), _tree_snapshot(output_root)
    assert (
        cli.main(
            _report_args(
                experiment_root,
                output_root,
                freeze_id=oos_payload["freeze_id"],
            )
        )
        == 0
    )
    report = capsys.readouterr().out.split("样本外验证尝试 ")[1:]
    assert len(report) == 4
    for block, identifier in zip(report, identifiers, strict=True):
        assert identifier in block
    for block in report[:3]:
        assert "状态：失败" in block and "ingest_batch_id" in block
    assert "状态：已完成" in report[-1]
    assert success_retry["run_id"] in report[-1]
    assert success_retry["data_snapshot_id"] in report[-1]
    assert "trade_count=" in report[-1]
    assert (_tree_snapshot(experiment_root), _tree_snapshot(output_root)) == before

    # 重试成功的结果包也必须与记录逐项核对，不能只展示成功标识。
    metrics = output_root / new_output_names[0] / "metrics.json"
    payload = json.loads(metrics.read_bytes())
    payload["metrics"]["trade_count"] += 1
    metrics.write_text(json.dumps(payload), encoding="utf-8")
    damaged = _tree_snapshot(output_root)
    assert (
        cli.main(
            _report_args(
                experiment_root,
                output_root,
                freeze_id=oos_payload["freeze_id"],
            )
        )
        == 1
    )
    assert "metrics.json" in capsys.readouterr().err
    assert _tree_snapshot(output_root) == damaged
    assert _tree_snapshot(experiment_root) == before[0]


def test_oos_retry_rejects_missing_or_tampered_freeze_and_config_changes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root = tmp_path / "market"
    write_preview_fixture(market_root)
    url = seed_database(tmp_path)
    install_settings(monkeypatch, database_url=url, market_root=market_root)
    from tests.test_cli_backtest_experiment_rank import _rank_registry

    registry = _rank_registry()
    monkeypatch.setattr(cli, "builtin_strategy_registry", lambda: registry)
    experiment_root = tmp_path / "experiments"
    output_root = tmp_path / "results"

    _, _, oos_payload = _prepare_oos_failure(
        market_root, experiment_root, output_root
    )
    capsys.readouterr()
    write_preview_fixture(market_root)
    oos_id = oos_payload["out_of_sample_run_id"]
    freeze_directory = _freeze_directories(experiment_root)[0][0]
    freeze_path = freeze_directory / "experiment-freeze.json"
    freeze_bytes = freeze_path.read_bytes()

    # 未知尝试标识与错误阶段拒绝且不写入。
    before_experiment = _tree_snapshot(experiment_root)
    before_output = _tree_snapshot(output_root)
    assert (
        cli.main(
            _retry_args(
                experiment_root,
                output_root,
                stage="out_of_sample",
                attempt_id="0" * 32,
                market_root=market_root,
            )
        )
        == 1
    )
    assert (
        cli.main(
            _retry_args(
                experiment_root,
                output_root,
                stage="in_sample",
                attempt_id=oos_id,
                market_root=market_root,
                combination_ordinal=2,
            )
        )
        == 1
    )
    assert _tree_snapshot(experiment_root) == before_experiment
    assert _tree_snapshot(output_root) == before_output

    # 禁止通过命令行覆盖策略版本、参数、区间或冻结标识。
    base_args = _retry_args(
        experiment_root,
        output_root,
        stage="out_of_sample",
        attempt_id=oos_id,
        market_root=market_root,
    )
    for flag, value in (
        ("--strategy-version", "2"),
        ("--strategy-param", "mode=1"),
        ("--start-date", "2024-01-11"),
        ("--end-date", "2024-01-22"),
        ("--freeze-id", oos_payload["freeze_id"]),
        ("--initial-capital", "1"),
    ):
        with pytest.raises(SystemExit) as excinfo:
            cli.build_parser().parse_args([*base_args, flag, value])
        assert excinfo.value.code == 2

    # 冻结参数被篡改：拒绝作为同一次验证重试，不自动切换候选。
    before_entries = set(experiment_root.iterdir())
    tampered = copy.deepcopy(_freeze_directories(experiment_root)[0][1])
    tampered["parameters"]["mode"] = 1
    freeze_path.write_text(
        json.dumps(tampered, ensure_ascii=False, sort_keys=True, indent=2)
        + "\n",
        encoding="utf-8",
    )
    tampered_tree = _tree_snapshot(experiment_root)
    assert (
        cli.main(
            _retry_args(
                experiment_root,
                output_root,
                stage="out_of_sample",
                attempt_id=oos_id,
                market_root=market_root,
            )
        )
        == 1
    )
    assert _tree_snapshot(experiment_root) == tampered_tree
    assert set(experiment_root.iterdir()) == before_entries
    assert _tree_snapshot(output_root) == before_output
    freeze_path.write_bytes(freeze_bytes)

    # 冻结样本外区间被篡改：同样拒绝。
    tampered = copy.deepcopy(_freeze_directories(experiment_root)[0][1])
    tampered["intervals"]["out_of_sample"]["end_date"] = "2024-01-19"
    freeze_path.write_text(
        json.dumps(tampered, ensure_ascii=False, sort_keys=True, indent=2)
        + "\n",
        encoding="utf-8",
    )
    tampered_tree = _tree_snapshot(experiment_root)
    assert (
        cli.main(
            _retry_args(
                experiment_root,
                output_root,
                stage="out_of_sample",
                attempt_id=oos_id,
                market_root=market_root,
            )
        )
        == 1
    )
    assert _tree_snapshot(experiment_root) == tampered_tree
    assert _tree_snapshot(output_root) == before_output
    freeze_path.write_bytes(freeze_bytes)

    # 原失败样本外记录配置被更改：拒绝关联为同一冻结验证重试。
    oos_directory, _ = _oos_directories(experiment_root)[0]
    original_oos_path = oos_directory / "experiment-out-of-sample-run.json"
    original_oos_bytes = original_oos_path.read_bytes()
    tampered_oos = copy.deepcopy(oos_payload)
    tampered_oos["parameters"]["mode"] = 1
    original_oos_path.write_text(
        json.dumps(
            tampered_oos, ensure_ascii=False, sort_keys=True, indent=2
        )
        + "\n",
        encoding="utf-8",
    )
    tampered_tree = _tree_snapshot(experiment_root)
    assert (
        cli.main(
            _retry_args(
                experiment_root,
                output_root,
                stage="out_of_sample",
                attempt_id=oos_id,
                market_root=market_root,
            )
        )
        == 1
    )
    assert _tree_snapshot(experiment_root) == tampered_tree
    assert _tree_snapshot(output_root) == before_output
    original_oos_path.write_bytes(original_oos_bytes)

    # 缺少冻结记录：拒绝且不写入，不自动选择其他候选。
    freeze_path.unlink()
    frozenless_tree = _tree_snapshot(experiment_root)
    assert (
        cli.main(
            _retry_args(
                experiment_root,
                output_root,
                stage="out_of_sample",
                attempt_id=oos_id,
                market_root=market_root,
            )
        )
        == 1
    )
    assert _tree_snapshot(experiment_root) == frozenless_tree
    assert _tree_snapshot(output_root) == before_output
    assert len(_retry_directories(experiment_root)) == 0


def test_retry_history_rejects_unknown_and_tampered_chains_without_writes(
    retry_context: tuple[Path, Path, Path, _RetryState],
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, output_root, state = retry_context
    _, run_payload = _prepare_in_sample_failure(
        market_root, experiment_root, output_root, state
    )
    capsys.readouterr()
    run_id = run_payload["experiment_run_id"]
    state.failing_modes = set()
    assert (
        cli.main(
            _retry_args(
                experiment_root,
                output_root,
                stage="in_sample",
                attempt_id=run_id,
                market_root=market_root,
                combination_ordinal=2,
            )
        )
        == 0
    )
    retry_directory, retry_payload = _retry_directories(experiment_root)[0]
    retry_path = retry_directory / "experiment-retry.json"
    retry_bytes = retry_path.read_bytes()
    before_experiment = _tree_snapshot(experiment_root)
    before_output = _tree_snapshot(output_root)

    assert (
        cli.main(
            _retry_history_args(
                experiment_root,
                stage="in_sample",
                attempt_id="0" * 32,
                combination_ordinal=2,
            )
        )
        == 1
    )
    assert (
        cli.main(
            _retry_history_args(
                experiment_root,
                stage="in_sample",
                attempt_id=run_id,
            )
        )
        == 1
    )
    assert _tree_snapshot(experiment_root) == before_experiment
    assert _tree_snapshot(output_root) == before_output

    # 篡改重试记录保留的前次失败原因：历史与重试都拒绝。
    tampered = copy.deepcopy(retry_payload)
    tampered["previous_failure_reason"] = "伪造的前次失败原因"
    retry_path.write_text(
        json.dumps(tampered, ensure_ascii=False, sort_keys=True, indent=2)
        + "\n",
        encoding="utf-8",
    )
    tampered_tree = _tree_snapshot(experiment_root)
    assert (
        cli.main(
            _retry_history_args(
                experiment_root,
                stage="in_sample",
                attempt_id=run_id,
                combination_ordinal=2,
            )
        )
        == 1
    )
    assert (
        cli.main(
            _retry_args(
                experiment_root,
                output_root,
                stage="in_sample",
                attempt_id=run_id,
                market_root=market_root,
                combination_ordinal=2,
            )
        )
        == 1
    )
    assert _tree_snapshot(experiment_root) == tampered_tree
    assert _tree_snapshot(output_root) == before_output
    retry_path.write_bytes(retry_bytes)

    # 篡改重试记录的固定配置（参数）：历史与重试都拒绝，不自动换参。
    tampered_config = copy.deepcopy(retry_payload)
    tampered_config["parameters"] = {"mode": 1}
    retry_path.write_text(
        json.dumps(
            tampered_config, ensure_ascii=False, sort_keys=True, indent=2
        )
        + "\n",
        encoding="utf-8",
    )
    tampered_config_tree = _tree_snapshot(experiment_root)
    assert (
        cli.main(
            _retry_history_args(
                experiment_root,
                stage="in_sample",
                attempt_id=run_id,
                combination_ordinal=2,
            )
        )
        == 1
    )
    assert (
        cli.main(
            _retry_args(
                experiment_root,
                output_root,
                stage="in_sample",
                attempt_id=run_id,
                market_root=market_root,
                combination_ordinal=2,
            )
        )
        == 1
    )
    assert _tree_snapshot(experiment_root) == tampered_config_tree
    assert _tree_snapshot(output_root) == before_output
    retry_path.write_bytes(retry_bytes)

    # 构造分叉的重试记录：同一失败原尝试出现两个子重试，拒绝读取。
    duplicate = copy.deepcopy(retry_payload)
    duplicate["retry_id"] = "f" * 32
    duplicate_dir = experiment_root / "duplicate-retry"
    duplicate_dir.mkdir()
    (duplicate_dir / "experiment-retry.json").write_text(
        json.dumps(duplicate, ensure_ascii=False, sort_keys=True, indent=2)
        + "\n",
        encoding="utf-8",
    )
    branched_tree = _tree_snapshot(experiment_root)
    assert (
        cli.main(
            _retry_history_args(
                experiment_root,
                stage="in_sample",
                attempt_id=run_id,
                combination_ordinal=2,
            )
        )
        == 1
    )
    assert _tree_snapshot(experiment_root) == branched_tree
    assert _tree_snapshot(output_root) == before_output
    (duplicate_dir / "experiment-retry.json").unlink()
    duplicate_dir.rmdir()

    # 已发布重试记录损坏为非法 JSON：历史与重试均拒绝，不静默跳过或允许分叉。
    retry_path.write_text("{not-json", encoding="utf-8")
    corrupt_tree = _tree_snapshot(experiment_root)
    assert (
        cli.main(
            _retry_history_args(
                experiment_root,
                stage="in_sample",
                attempt_id=run_id,
                combination_ordinal=2,
            )
        )
        == 1
    )
    assert (
        cli.main(
            _retry_args(
                experiment_root,
                output_root,
                stage="in_sample",
                attempt_id=run_id,
                market_root=market_root,
                combination_ordinal=2,
            )
        )
        == 1
    )
    assert _tree_snapshot(experiment_root) == corrupt_tree
    assert _tree_snapshot(output_root) == before_output
    retry_path.write_bytes(retry_bytes)
    assert _tree_snapshot(experiment_root) == before_experiment
    assert _tree_snapshot(output_root) == before_output
