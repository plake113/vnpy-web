"""回测任务运行中取消验收测试（issue #132，BT19）。

通过应用生命周期下的 HTTP 客户端验证：

- 在读取行情前后、交易会话边界与打包前后控制后台执行，运行中首次取消返回
  ``202`` 并转为 ``cancel_requested``，重复取消仍返回 ``202`` 且不改写状态；
  清理完成前任务仍占用名额，新提交返回 ``409 BACKTEST_TASK_BUSY`` 并给出
  活动任务标识；
- 另一客户端可观察 ``cancel_requested`` 到 ``cancelled``；同步读取行情期间
  可延迟到读取结束后退出；停止后重复取消返回 ``200``；
- 取消不产生截断报告、伪造交易或任何可见结果包，原任务与旧结果保持不变，
  执行名额恢复后后续任务可正常受理并发布唯一结果，被拒请求的提交键仍可复用。
"""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from typing import Any

import pytest

from app.services.backtest import run as run_module
from app.services.backtest import single_run as single_run_module
from app.services.backtest.task_service import (
    BACKTEST_TASK_BUSY,
    BacktestTaskService,
    TaskTransitionError,
)
from app.services.backtest.task_store import (
    TASK_STATE_FILENAME,
    BacktestTaskProgress,
    BacktestTaskStore,
    TaskStage,
    TaskStatus,
)
from app.services.backtest.task_submission import validate_task_submission
from tests.test_backtest_tasks_workflow_api import (
    HEADER,
    RESULTS_URL,
    SUBMIT_URL,
    _client,
    _poll_terminal,
    _read_state,
    _sample_a,
    _visible_entries,
    _workflow_app,
)

SESSION_PAUSE_COMPLETED = 12


class _Gate:
    """在受控执行检查点暂停后台工作线程，等待测试放行。"""

    def __init__(self) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()
        self.calls = 0

    def pause(self) -> None:
        self.calls += 1
        self.entered.set()
        if not self.release.wait(20):
            raise RuntimeError("等待测试释放取消检查点超时")


def _install_gate(
    monkeypatch: pytest.MonkeyPatch,
    point: str,
    gate: _Gate,
) -> list[int]:
    """按验收检查点包装执行函数；返回已完成的真实行情读取次数列表。"""
    read_calls: list[int] = []
    real_load = run_module.load_validated_daily_input
    real_run = run_module.run_backtest
    real_build = single_run_module.build_result_package

    if point == "before_load":

        def paused_load(*args: Any, **kwargs: Any) -> Any:
            gate.pause()
            result = real_load(*args, **kwargs)
            read_calls.append(1)
            return result

        monkeypatch.setattr(
            run_module, "load_validated_daily_input", paused_load
        )
    elif point == "after_load":

        def paused_load(*args: Any, **kwargs: Any) -> Any:
            result = real_load(*args, **kwargs)
            read_calls.append(1)
            gate.pause()
            return result

        monkeypatch.setattr(
            run_module, "load_validated_daily_input", paused_load
        )
    elif point == "session_boundary":

        def paused_run(*args: Any, **kwargs: Any) -> Any:
            original = kwargs.get("on_progress")
            assert callable(original)

            def spy(completed: int, total: int) -> None:
                original(completed, total)
                if completed == SESSION_PAUSE_COMPLETED:
                    gate.pause()

            kwargs["on_progress"] = spy
            return real_run(*args, **kwargs)

        monkeypatch.setattr(run_module, "run_backtest", paused_run)
    elif point == "before_packaging":

        def paused_build(*args: Any, **kwargs: Any) -> Any:
            gate.pause()
            return real_build(*args, **kwargs)

        monkeypatch.setattr(
            single_run_module, "build_result_package", paused_build
        )
    elif point == "after_packaging":

        def paused_build(*args: Any, **kwargs: Any) -> Any:
            result = real_build(*args, **kwargs)
            gate.pause()
            return result

        monkeypatch.setattr(
            single_run_module, "build_result_package", paused_build
        )
    else:  # pragma: no cover - 参数化已覆盖全部检查点
        raise ValueError(f"未知检查点：{point!r}")
    return read_calls


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("point", "expected_stage", "expected_progress"),
    [
        (
            "before_load",
            "loading",
            {"completed_sessions": 0, "total_sessions": None},
        ),
        (
            "after_load",
            "loading",
            {"completed_sessions": 0, "total_sessions": None},
        ),
        (
            "session_boundary",
            "simulating",
            {
                "completed_sessions": SESSION_PAUSE_COMPLETED,
                "total_sessions": 24,
            },
        ),
        (
            "before_packaging",
            "packaging",
            {"completed_sessions": 24, "total_sessions": 24},
        ),
        (
            "after_packaging",
            "packaging",
            {"completed_sessions": 24, "total_sessions": 24},
        ),
    ],
)
async def test_running_cancel_stops_at_checkpoint_without_result_and_restores_slot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    point: str,
    expected_stage: str,
    expected_progress: dict[str, Any],
) -> None:
    gate = _Gate()
    read_calls = _install_gate(monkeypatch, point, gate)
    state_path = tmp_path / "results" / TASK_STATE_FILENAME

    async with _workflow_app(tmp_path, monkeypatch) as (
        application,
        _market_root,
        result_root,
    ):
        try:
            async with _client(application) as client, _client(
                application
            ) as observer:
                submitted = await client.post(
                    SUBMIT_URL,
                    json=_sample_a(),
                    headers={HEADER: f"bt19-{point}"},
                )
                assert submitted.status_code == 202, submitted.text
                task_id = submitted.json()["task_id"]
                assert await asyncio.to_thread(gate.entered.wait, 10), (
                    f"后台未到达 {point} 检查点"
                )

                detail = await asyncio.wait_for(
                    client.get(f"{SUBMIT_URL}/{task_id}"),
                    timeout=5,
                )
                assert detail.status_code == 200
                running = detail.json()
                assert running["status"] == "running"
                assert running["stage"] == expected_stage
                assert running["progress"] == expected_progress
                assert running["can_cancel"] is True
                assert running["started_at"] is not None
                assert running["finished_at"] is None
                assert running["run_id"] is None
                state_running = state_path.read_bytes()
                assert _read_state(result_root)["tasks"][task_id][
                    "status"
                ] == "running"

                first_cancel = await client.post(
                    f"{SUBMIT_URL}/{task_id}/cancel"
                )
                assert first_cancel.status_code == 202, first_cancel.text
                cancel_requested = first_cancel.json()
                assert cancel_requested["task_id"] == task_id
                assert cancel_requested["status"] == "cancel_requested"
                assert cancel_requested["stage"] == expected_stage
                assert cancel_requested["progress"] == expected_progress
                assert cancel_requested["can_cancel"] is False
                assert cancel_requested["recovery_required"] is False
                assert cancel_requested["started_at"] == running["started_at"]
                assert cancel_requested["finished_at"] is None
                assert cancel_requested["run_id"] is None
                assert cancel_requested["error"] is None
                state_cancel_requested = state_path.read_bytes()
                assert state_cancel_requested != state_running
                assert _read_state(result_root)["tasks"][task_id][
                    "status"
                ] == "cancel_requested"

                # 取消受理中的重复请求仍返回 202 且不改写状态文件。
                repeated_cancel = await observer.post(
                    f"{SUBMIT_URL}/{task_id}/cancel"
                )
                assert repeated_cancel.status_code == 202
                assert repeated_cancel.json() == cancel_requested
                assert state_path.read_bytes() == state_cancel_requested

                # 另一客户端可只读观察 cancel_requested，查询不写状态。
                observed = await observer.get(f"{SUBMIT_URL}/{task_id}")
                assert observed.status_code == 200
                assert observed.json() == cancel_requested
                assert state_path.read_bytes() == state_cancel_requested

                # 清理完成前仍占用名额：被拒提交不写状态、不消耗提交键。
                next_key = f"bt19-{point}-next"
                busy = await observer.post(
                    SUBMIT_URL,
                    json=_sample_a(),
                    headers={HEADER: next_key},
                )
                assert busy.status_code == 409, busy.text
                busy_error = busy.json()["error"]
                assert busy_error["code"] == BACKTEST_TASK_BUSY
                assert busy_error["details"]["active_task_id"] == task_id
                assert state_path.read_bytes() == state_cancel_requested
                assert _visible_entries(result_root) == []

                # 放行检查点：工作单元停止并收尾为 cancelled，无可见结果。
                gate.release.set()
                terminal = await _poll_terminal(observer, task_id)
                assert terminal["status"] == "cancelled"
                assert terminal["stage"] == expected_stage
                assert terminal["progress"] == expected_progress
                assert terminal["can_cancel"] is False
                assert terminal["recovery_required"] is False
                assert terminal["started_at"] == running["started_at"]
                assert terminal["finished_at"] is not None
                assert terminal["updated_at"] == terminal["finished_at"]
                assert terminal["updated_at"] >= cancel_requested["updated_at"]
                assert terminal["run_id"] is None
                assert terminal["error"] is None
                assert _visible_entries(result_root) == []
                results = await observer.get(
                    RESULTS_URL, params={"page": 1, "page_size": 20}
                )
                assert results.status_code == 200
                assert results.json()["items"] == []
                assert results.json()["total"] == 0
                stored_terminal = _read_state(result_root)["tasks"][task_id]
                assert stored_terminal["status"] == "cancelled"
                assert stored_terminal["stage"] == expected_stage
                assert stored_terminal["progress"] == expected_progress
                assert stored_terminal["run_id"] is None
                assert stored_terminal["error"] is None
                assert stored_terminal["can_cancel"] is False
                assert stored_terminal["finished_at"] == terminal[
                    "finished_at"
                ].replace("Z", "+00:00")
                assert stored_terminal["updated_at"] == terminal[
                    "updated_at"
                ].replace("Z", "+00:00")
                assert stored_terminal["started_at"] == terminal[
                    "started_at"
                ].replace("Z", "+00:00")
                if point in ("before_load", "after_load"):
                    # 取消受理后同步读取仍执行完毕，然后在读取后检查点退出。
                    assert read_calls == [1]

                # 停止后重复取消返回 200，不删除任务也不改写状态。
                state_terminal = state_path.read_bytes()
                stopped_repeat = await client.post(
                    f"{SUBMIT_URL}/{task_id}/cancel"
                )
                assert stopped_repeat.status_code == 200
                assert stopped_repeat.json() == terminal
                assert state_path.read_bytes() == state_terminal
                assert _read_state(result_root)["tasks"][task_id] == stored_terminal

                # 名额恢复：此前被拒的键可作为新任务重新提交并正常发布。
                next_response = await client.post(
                    SUBMIT_URL,
                    json=_sample_a(),
                    headers={HEADER: next_key},
                )
                assert next_response.status_code == 202, next_response.text
                next_task_id = next_response.json()["task_id"]
                assert next_task_id != task_id
                next_terminal = await _poll_terminal(client, next_task_id)
                assert next_terminal["status"] == "succeeded"
                assert next_terminal["run_id"]
                assert len(_visible_entries(result_root)) == 1
                assert (
                    await client.get(
                        f"{RESULTS_URL}/{next_terminal['run_id']}"
                    )
                ).status_code == 200
                assert (
                    _read_state(result_root)["tasks"][task_id]
                    == stored_terminal
                )
        finally:
            gate.release.set()


@pytest.mark.asyncio
async def test_cancelled_task_with_engine_error_still_finishes_cancelled(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate = _Gate()
    real_run = run_module.run_backtest

    def failing_after_cancel(*args: Any, **kwargs: Any) -> Any:
        original = kwargs.get("on_progress")
        assert callable(original)

        def spy(completed: int, total: int) -> None:
            original(completed, total)
            if completed == SESSION_PAUSE_COMPLETED:
                gate.pause()
                raise RuntimeError("simulated engine failure after cancel")

        kwargs["on_progress"] = spy
        return real_run(*args, **kwargs)

    monkeypatch.setattr(run_module, "run_backtest", failing_after_cancel)

    async with _workflow_app(tmp_path, monkeypatch) as (
        application,
        _market_root,
        result_root,
    ):
        try:
            async with _client(application) as client:
                submitted = await client.post(
                    SUBMIT_URL,
                    json=_sample_a(),
                    headers={HEADER: "bt19-cancel-then-error"},
                )
                assert submitted.status_code == 202
                task_id = submitted.json()["task_id"]
                assert await asyncio.to_thread(gate.entered.wait, 10)
                cancel = await client.post(f"{SUBMIT_URL}/{task_id}/cancel")
                assert cancel.status_code == 202
                assert cancel.json()["status"] == "cancel_requested"
                gate.release.set()
                terminal = await _poll_terminal(client, task_id)
                assert terminal["status"] == "cancelled"
                assert terminal["error"] is None
                assert terminal["run_id"] is None
                assert terminal["finished_at"] is not None
                assert _visible_entries(result_root) == []
        finally:
            gate.release.set()


def test_mark_cancelled_requires_cancel_requested_and_releases_slot(
    tmp_path: Path,
) -> None:
    root = tmp_path / "results"
    root.mkdir()
    state_path = root / TASK_STATE_FILENAME
    captured: list[Any] = []
    service = BacktestTaskService(
        BacktestTaskStore(root),
        lambda handle: captured.append(handle),
    )
    payload = json.dumps(_sample_a()).encode("utf-8")
    outcome = service.submit(
        validate_task_submission(payload, "bt19-service")
    )
    task_id = outcome.record.task_id
    try:
        service.start_task(task_id)
        progressed = service.advance_task(
            task_id,
            stage=TaskStage.SIMULATING,
            progress=BacktestTaskProgress(
                completed_sessions=5,
                total_sessions=24,
            ),
        )
        before_cancel = state_path.read_bytes()
        with pytest.raises(TaskTransitionError):
            service.mark_cancelled(task_id)
        assert state_path.read_bytes() == before_cancel

        requested = service.cancel_task(task_id)
        assert requested.status is TaskStatus.CANCEL_REQUESTED
        assert requested.stage is TaskStage.SIMULATING
        assert requested.progress == progressed.progress
        with pytest.raises(TaskTransitionError):
            service.mark_succeeded(task_id, "not-published")

        cancelled = service.mark_cancelled(task_id)
        assert cancelled.status is TaskStatus.CANCELLED
        assert cancelled.stage is TaskStage.SIMULATING
        assert cancelled.progress == progressed.progress
        assert cancelled.started_at == progressed.started_at
        assert cancelled.finished_at is not None
        assert cancelled.updated_at == cancelled.finished_at
        assert cancelled.run_id is None
        assert cancelled.error is None
        assert cancelled.can_cancel is False
        stored = _read_state(root)
        assert stored["tasks"][task_id]["status"] == "cancelled"
        assert stored["active_task_id"] is None
        assert captured[0].slot.released is True

        after_cancel = state_path.read_bytes()
        with pytest.raises(TaskTransitionError):
            service.mark_cancelled(task_id)
        assert state_path.read_bytes() == after_cancel
    finally:
        captured[0].slot.release()
