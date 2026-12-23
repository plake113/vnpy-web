"""回测任务按交易会话报告进度验收测试（issue #130，BT17）。

通过真实应用生命周期下的 HTTP 客户端验证：

- 交易日历确定前 ``progress.total_sessions`` 为空；日历确定后总数已知，已完成计数
  按逐日快照单调推进，包含末个不调用策略的会话；阶段切换时刷新进度；
- 24 根合成行情最终到达 24/24；无交易、预热与短区间也按实际会话数正确计数；
- 计算完成到发布之间（打包 / 发布阶段）仍不暴露公开 ``run_id``，成功后才给出；
- 打开 / 轮询进度报告不改变观察、成交、净值或 CLI 结果，查询前后状态文件字节
  不变；服务层拒绝进度倒退与总数改变。
"""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from typing import Any

import pytest

from app.cli import backtest as cli
from app.domain.dual_ma_strategy import (
    DUAL_MA_LONG_STRATEGY_ID,
    DUAL_MA_LONG_STRATEGY_VERSION,
)
from app.services.backtest import run as run_module
from app.services.backtest import single_run as single_run_module
from app.services.backtest import task_execution as task_execution_module
from app.services.backtest.package import ARTIFACT_FILENAMES, MANIFEST_FILENAME
from app.services.backtest.task_service import (
    BacktestTaskService,
    TaskTransitionError,
)
from app.services.backtest.task_store import (
    TASK_STATE_FILENAME,
    BacktestTaskProgress,
    BacktestTaskStore,
    TaskStage,
)
from app.services.backtest.task_submission import validate_task_submission
from tests.test_backtest_tasks_workflow_api import (
    HEADER,
    RESULTS_URL,
    SUBMIT_URL,
    _client,
    _poll_terminal,
    _sample_a,
    _workflow_app,
)
from tests.test_cli_backtest import _run_args

STAGES = ("preparing", "loading", "simulating", "packaging", "publishing")


class _StageGate:
    """在指定执行阶段暂停后台线程，等待测试查询后显式放行。"""

    def __init__(self, stage: str) -> None:
        self.stage = stage
        self.entered = threading.Event()
        self.release = threading.Event()
        self.calls = 0

    def pause(self) -> None:
        self.calls += 1
        self.entered.set()
        if not self.release.wait(20):
            raise RuntimeError(f"等待测试释放 {self.stage} 阶段超时")


def _install_stage_gates(
    monkeypatch: pytest.MonkeyPatch,
    gates: dict[str, _StageGate],
) -> None:
    real_validated = task_execution_module.validated_configuration_from_task_request

    def paused_validated(request: Any) -> Any:
        gates["preparing"].pause()
        return real_validated(request)

    real_load = run_module.load_validated_daily_input

    def paused_load(*args: Any, **kwargs: Any) -> Any:
        gates["loading"].pause()
        return real_load(*args, **kwargs)

    real_run = run_module.run_backtest

    def paused_run(*args: Any, **kwargs: Any) -> Any:
        gates["simulating"].pause()
        return real_run(*args, **kwargs)

    real_build = single_run_module.build_result_package

    def paused_build(*args: Any, **kwargs: Any) -> Any:
        gates["packaging"].pause()
        return real_build(*args, **kwargs)

    real_publish = task_execution_module.publish_prepared_single_backtest

    def paused_publish(*args: Any, **kwargs: Any) -> Any:
        gates["publishing"].pause()
        return real_publish(*args, **kwargs)

    monkeypatch.setattr(
        task_execution_module,
        "validated_configuration_from_task_request",
        paused_validated,
    )
    monkeypatch.setattr(run_module, "load_validated_daily_input", paused_load)
    monkeypatch.setattr(run_module, "run_backtest", paused_run)
    monkeypatch.setattr(single_run_module, "build_result_package", paused_build)
    monkeypatch.setattr(
        task_execution_module,
        "publish_prepared_single_backtest",
        paused_publish,
    )


def _progress(body: dict[str, Any]) -> dict[str, Any]:
    progress = body["progress"]
    assert isinstance(progress, dict)
    return progress


def _visible_entries(root: Path) -> list[str]:
    return sorted(path.name for path in root.iterdir() if not path.name.startswith("."))


def _read_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(payload, dict)
    return payload


def _normalized_manifest(directory: Path) -> dict[str, Any]:
    payload = _read_json(directory / MANIFEST_FILENAME)
    payload.pop("run_id")
    payload.pop("created_at")
    return payload


@pytest.mark.asyncio
async def test_total_null_until_calendar_and_progress_refreshes_on_stage_switches(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gates = {stage: _StageGate(stage) for stage in STAGES}
    _install_stage_gates(monkeypatch, gates)
    state_path = tmp_path / "results" / TASK_STATE_FILENAME

    async with _workflow_app(tmp_path, monkeypatch) as (
        application,
        _market_root,
        result_root,
    ), _client(application) as client:
        try:
            response = await client.post(
                SUBMIT_URL,
                json=_sample_a(),
                headers={HEADER: "bt17-stage-refresh"},
            )
            assert response.status_code == 202, response.text
            task_id = response.json()["task_id"]
            assert response.json()["progress"] == {
                "completed_sessions": 0,
                "total_sessions": None,
            }

            expectations: dict[str, dict[str, Any]] = {
                "preparing": {
                    "status": "running",
                    "stage": "preparing",
                    "progress": {"completed_sessions": 0, "total_sessions": None},
                },
                "loading": {
                    "status": "running",
                    "stage": "loading",
                    "progress": {"completed_sessions": 0, "total_sessions": None},
                },
                "simulating": {
                    "status": "running",
                    "stage": "simulating",
                    "progress": {"completed_sessions": 0, "total_sessions": 24},
                },
                "packaging": {
                    "status": "running",
                    "stage": "packaging",
                    "progress": {"completed_sessions": 24, "total_sessions": 24},
                },
                "publishing": {
                    "status": "publishing",
                    "stage": "publishing",
                    "progress": {"completed_sessions": 24, "total_sessions": 24},
                },
            }
            previous_updated_at: str | None = None
            for stage in STAGES:
                gate = gates[stage]
                assert await asyncio.to_thread(gate.entered.wait, 10), (
                    f"后台未到达 {stage} 阶段"
                )
                before_query = state_path.read_bytes()
                detail = await asyncio.wait_for(
                    client.get(f"{SUBMIT_URL}/{task_id}"),
                    timeout=5,
                )
                assert detail.status_code == 200
                body = detail.json()
                expected = expectations[stage]
                assert body["status"] == expected["status"]
                assert body["stage"] == expected["stage"]
                assert _progress(body) == expected["progress"]
                assert body["run_id"] is None
                assert body["error"] is None
                assert body["finished_at"] is None
                assert body["started_at"] is not None
                if previous_updated_at is not None:
                    assert body["updated_at"] >= previous_updated_at
                previous_updated_at = body["updated_at"]
                # 查询只读：不改写状态文件或阶段进度。
                assert state_path.read_bytes() == before_query
                gate.release.set()

            terminal = await _poll_terminal(client, task_id)
            assert terminal["status"] == "succeeded"
            assert terminal["stage"] == "publishing"
            assert terminal["run_id"]
            assert _progress(terminal) == {
                "completed_sessions": 24,
                "total_sessions": 24,
            }
            assert len(_visible_entries(result_root)) == 1
        finally:
            for gate in gates.values():
                gate.release.set()


@pytest.mark.asyncio
async def test_progress_increments_per_completed_snapshot_including_last_session(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    targets = (1, 12, 23, 24)
    entered = {count: threading.Event() for count in targets}
    release = {count: threading.Event() for count in targets}
    observed: list[tuple[int, int]] = []
    real_run = run_module.run_backtest

    def wrapped_run(*args: Any, **kwargs: Any) -> Any:
        original = kwargs.get("on_progress")
        assert callable(original)

        def spy(completed: int, total: int) -> None:
            original(completed, total)
            observed.append((completed, total))
            event = entered.get(completed)
            if event is not None:
                event.set()
                if not release[completed].wait(20):
                    raise RuntimeError(f"等待测试释放第 {completed} 个会话超时")

        kwargs["on_progress"] = spy
        return real_run(*args, **kwargs)

    monkeypatch.setattr(run_module, "run_backtest", wrapped_run)
    state_path = tmp_path / "results" / TASK_STATE_FILENAME

    async with _workflow_app(tmp_path, monkeypatch) as (
        application,
        _market_root,
        _result_root,
    ), _client(application) as client:
        try:
            response = await client.post(
                SUBMIT_URL,
                json=_sample_a(),
                headers={HEADER: "bt17-snapshot-progress"},
            )
            assert response.status_code == 202
            task_id = response.json()["task_id"]

            previous_completed = 0
            for count in targets:
                assert await asyncio.to_thread(entered[count].wait, 10), (
                    f"后台未完成第 {count} 个会话"
                )
                before_query = state_path.read_bytes()
                for _ in range(2):
                    detail = await asyncio.wait_for(
                        client.get(f"{SUBMIT_URL}/{task_id}"),
                        timeout=5,
                    )
                    assert detail.status_code == 200
                    body = detail.json()
                    assert body["status"] == "running"
                    assert body["stage"] == "simulating"
                    assert body["run_id"] is None
                    assert body["finished_at"] is None
                    assert _progress(body) == {
                        "completed_sessions": count,
                        "total_sessions": 24,
                    }
                assert count > previous_completed
                previous_completed = count
                assert state_path.read_bytes() == before_query
                release[count].set()

            terminal = await _poll_terminal(client, task_id)
            assert terminal["status"] == "succeeded"
            assert terminal["run_id"]
            assert _progress(terminal) == {
                "completed_sessions": 24,
                "total_sessions": 24,
            }
        finally:
            for event in release.values():
                event.set()

    assert observed == [(count, 24) for count in range(1, 25)]


@pytest.mark.asyncio
async def test_no_trade_warmup_and_short_ranges_report_exact_session_counts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _workflow_app(tmp_path, monkeypatch) as (
        application,
        _market_root,
        _result_root,
    ), _client(application) as client:
        for index, (end_date, expected_sessions) in enumerate(
            (("2024-01-03", 3), ("2024-01-20", 20))
        ):
            response = await client.post(
                SUBMIT_URL,
                json=_sample_a(end_date=end_date),
                headers={HEADER: f"bt17-range-{index}"},
            )
            assert response.status_code == 202, response.text
            task_id = response.json()["task_id"]
            terminal = await _poll_terminal(client, task_id)
            assert terminal["status"] == "succeeded"
            assert terminal["run_id"]
            assert _progress(terminal) == {
                "completed_sessions": expected_sessions,
                "total_sessions": expected_sessions,
            }
            detail = await client.get(f"{RESULTS_URL}/{terminal['run_id']}")
            assert detail.status_code == 200
            assert (
                detail.json()["actual_sessions"]["session_count"]
                == expected_sessions
            )
            executions = await client.get(
                f"{RESULTS_URL}/{terminal['run_id']}/executions",
                params={"page": 1, "page_size": 50},
            )
            assert executions.status_code == 200
            assert executions.json()["items"] == []


@pytest.mark.asyncio
async def test_progress_reporting_does_not_change_results_and_matches_cli(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pause_count = 12
    entered = threading.Event()
    release = threading.Event()
    real_run = run_module.run_backtest

    def wrapped_run(*args: Any, **kwargs: Any) -> Any:
        original = kwargs.get("on_progress")
        assert callable(original)

        def spy(completed: int, total: int) -> None:
            original(completed, total)
            if completed == pause_count:
                entered.set()
                if not release.wait(20):
                    raise RuntimeError("等待测试释放模拟会话超时")

        kwargs["on_progress"] = spy
        return real_run(*args, **kwargs)

    async with _workflow_app(tmp_path, monkeypatch) as (
        application,
        market_root,
        result_root,
    ), _client(application) as client:
        try:
            with monkeypatch.context() as scoped:
                scoped.setattr(run_module, "run_backtest", wrapped_run)
                response = await client.post(
                    SUBMIT_URL,
                    json=_sample_a(),
                    headers={HEADER: "bt17-cli-parity"},
                )
                assert response.status_code == 202
                task_id = response.json()["task_id"]
                assert await asyncio.to_thread(entered.wait, 10)
                state_path = result_root / TASK_STATE_FILENAME
                before_query = state_path.read_bytes()
                detail = await asyncio.wait_for(
                    client.get(f"{SUBMIT_URL}/{task_id}"),
                    timeout=5,
                )
                assert detail.status_code == 200
                body = detail.json()
                assert _progress(body) == {
                    "completed_sessions": pause_count,
                    "total_sessions": 24,
                }
                assert body["run_id"] is None
                assert state_path.read_bytes() == before_query
                release.set()
            terminal = await _poll_terminal(client, task_id)
            assert terminal["status"] == "succeeded"
            assert terminal["run_id"]
            api_directory = result_root / _visible_entries(result_root)[0]

            cli_output = tmp_path / "cli-results"
            args = _run_args(
                market_root,
                cli_output,
                start_date="2024-01-01",
                end_date="2024-01-24",
                initial_capital="100000",
                lookback_bars="21",
                risk_free_rate_annual="0",
                min_trade_unit="100",
                slippage="0",
                fee_per_unit="0",
                price_tick=None,
                strategy_id=DUAL_MA_LONG_STRATEGY_ID,
                strategy_version=DUAL_MA_LONG_STRATEGY_VERSION,
            ) + [
                "--strategy-param",
                "fast_period=5",
                "--strategy-param",
                "slow_period=20",
            ]
            assert await asyncio.to_thread(cli.main, args) == 0
            cli_directory = cli_output / _visible_entries(cli_output)[0]

            assert sorted(path.name for path in api_directory.iterdir()) == sorted(
                ARTIFACT_FILENAMES
            )
            assert _normalized_manifest(api_directory) == _normalized_manifest(
                cli_directory
            )
            for filename in ARTIFACT_FILENAMES:
                if filename == MANIFEST_FILENAME:
                    continue
                assert (api_directory / filename).read_bytes() == (
                    cli_directory / filename
                ).read_bytes()
        finally:
            release.set()


def test_advance_task_rejects_progress_regression_and_total_change(
    tmp_path: Path,
) -> None:
    root = tmp_path / "results"
    root.mkdir()
    captured: list[Any] = []
    service = BacktestTaskService(
        BacktestTaskStore(root),
        lambda handle: captured.append(handle),
    )
    payload = json.dumps(_sample_a()).encode("utf-8")
    outcome = service.submit(validate_task_submission(payload, "bt17-monotonic"))
    task_id = outcome.record.task_id
    try:
        service.start_task(task_id)
        advanced = service.advance_task(
            task_id,
            stage=TaskStage.SIMULATING,
            progress=BacktestTaskProgress(
                completed_sessions=10,
                total_sessions=24,
            ),
        )
        assert advanced.progress.completed_sessions == 10
        assert advanced.progress.total_sessions == 24
        state_path = root / TASK_STATE_FILENAME
        before = state_path.read_bytes()

        with pytest.raises(TaskTransitionError):
            service.advance_task(
                task_id,
                stage=TaskStage.SIMULATING,
                progress=BacktestTaskProgress(
                    completed_sessions=9,
                    total_sessions=24,
                ),
            )
        with pytest.raises(TaskTransitionError):
            service.advance_task(
                task_id,
                stage=TaskStage.SIMULATING,
                progress=BacktestTaskProgress(
                    completed_sessions=10,
                    total_sessions=25,
                ),
            )
        with pytest.raises(TaskTransitionError):
            service.advance_task(task_id, stage=TaskStage.LOADING)
        assert state_path.read_bytes() == before
        reloaded = service.get_task(task_id)
        assert reloaded.progress.completed_sessions == 10
        assert reloaded.progress.total_sessions == 24
    finally:
        captured[0].slot.release()
