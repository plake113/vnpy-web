"""回测任务启动前取消验收测试（issue #131，BT18）。

通过应用生命周期下的 HTTP 客户端验证：

- 任务停在 ``accepted`` 时首次取消直接变为 ``cancelled`` 并返回 ``200``，
  ``started_at`` 为空、``finished_at`` 有值、无运行标识与错误、无结果包；
- 重复取消仍返回 ``200`` 且不改写状态文件；未知标识返回 ``404`` 且不写状态；
- 放行迟到的执行器回调后原任务不再迁移，也不会覆盖取消终态或产生结果包；
- 取消释放执行名额，后续任务可立即受理并正常执行发布；
- 已成功、失败等不可取消状态返回 ``409 BACKTEST_CANCEL_TOO_LATE``，不改写记录。
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.core.config import get_settings
from app.services.backtest.task_execution import BacktestTaskBackgroundExecutor
from app.services.backtest.task_service import (
    BACKTEST_CANCEL_TOO_LATE,
    BACKTEST_TASK_NOT_FOUND,
    BacktestTaskService,
    TaskExecutionHandle,
    TaskTransitionError,
)
from app.services.backtest.task_store import (
    TASK_STATE_FILENAME,
    BacktestTaskStore,
)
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


def _parse_utc(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    assert parsed.tzinfo is not None
    assert parsed.utcoffset() == UTC.utcoffset(parsed)
    return parsed.astimezone(UTC)


@pytest.mark.asyncio
async def test_cancel_accepted_task_is_terminal_and_blocks_late_callback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state_path = tmp_path / "results" / TASK_STATE_FILENAME

    async with _workflow_app(tmp_path, monkeypatch) as (
        application,
        _market_root,
        result_root,
    ), _client(application) as client:
        # 注入受控执行器：受理后停在 accepted，不立即开始后台执行。
        captured: list[TaskExecutionHandle] = []
        application.state.backtest_task_executor = captured.append

        # 尚无任务状态文件时取消未知任务返回 404，且不写任何文件。
        missing = await client.post(f"{SUBMIT_URL}/does-not-exist/cancel")
        assert missing.status_code == 404
        assert missing.json()["error"]["code"] == BACKTEST_TASK_NOT_FOUND
        assert not state_path.exists()
        assert _visible_entries(result_root) == []

        accepted_response = await client.post(
            SUBMIT_URL,
            json=_sample_a(),
            headers={HEADER: "bt18-accepted"},
        )
        assert accepted_response.status_code == 202, accepted_response.text
        accepted = accepted_response.json()
        task_id = accepted["task_id"]
        assert accepted["status"] == "accepted"
        assert accepted["stage"] is None
        assert accepted["started_at"] is None
        assert accepted["finished_at"] is None
        assert accepted["can_cancel"] is True
        assert accepted["run_id"] is None
        assert len(captured) == 1
        handle = captured[0]
        assert handle.record.task_id == task_id

        cancel_response = await client.post(f"{SUBMIT_URL}/{task_id}/cancel")
        assert cancel_response.status_code == 200, cancel_response.text
        cancelled = cancel_response.json()
        assert cancelled["task_id"] == task_id
        assert cancelled["status"] == "cancelled"
        assert cancelled["stage"] is None
        assert cancelled["started_at"] is None
        assert cancelled["finished_at"] is not None
        assert cancelled["can_cancel"] is False
        assert cancelled["recovery_required"] is False
        assert cancelled["run_id"] is None
        assert cancelled["error"] is None
        created_at = _parse_utc(accepted["created_at"])
        finished_at = _parse_utc(cancelled["finished_at"])
        updated_at = _parse_utc(cancelled["updated_at"])
        assert created_at <= finished_at == updated_at

        # 终态已持久化且无结果包、结果列表为空；旧记录可按标识只读查回。
        assert _visible_entries(result_root) == []
        listing = await client.get(RESULTS_URL, params={"page": 1, "page_size": 20})
        assert listing.status_code == 200
        assert listing.json()["items"] == []
        assert listing.json()["total"] == 0
        detail = await client.get(f"{SUBMIT_URL}/{task_id}")
        assert detail.status_code == 200
        assert detail.json() == cancelled
        state_after_cancel = state_path.read_bytes()
        stored_cancelled = _read_state(result_root)["tasks"][task_id]
        assert stored_cancelled["status"] == "cancelled"
        assert stored_cancelled["started_at"] is None
        assert stored_cancelled["finished_at"] is not None
        assert stored_cancelled["run_id"] is None

        # 重复取消仍返回 200，记录与状态文件字节不变。
        repeated = await client.post(f"{SUBMIT_URL}/{task_id}/cancel")
        assert repeated.status_code == 200
        assert repeated.json() == cancelled
        assert state_path.read_bytes() == state_after_cancel

        # 取消后执行名额已释放：无需等待迟到回调即可受理后续任务。
        second_response = await client.post(
            SUBMIT_URL,
            json=_sample_a(),
            headers={HEADER: "bt18-next"},
        )
        assert second_response.status_code == 202, second_response.text
        second = second_response.json()
        assert second["task_id"] != task_id
        assert second["status"] == "accepted"
        assert len(captured) == 2
        second_handle = captured[1]

        service = BacktestTaskService(BacktestTaskStore(result_root))
        with pytest.raises(TaskTransitionError):
            service.start_task(task_id)
        assert _read_state(result_root)["tasks"][task_id] == stored_cancelled

        # 放行迟到回调（原任务先入队，随后新任务）：原任务不再迁移，新任务正常发布。
        background = BacktestTaskBackgroundExecutor(get_settings())
        background.start()
        try:
            assert handle.record.task_id == task_id
            background(handle)
            background(second_handle)
            second_terminal = await _poll_terminal(client, second["task_id"])
        finally:
            await asyncio.to_thread(background.stop)

        assert second_terminal["status"] == "succeeded"
        assert second_terminal["run_id"]
        assert _read_state(result_root)["tasks"][task_id] == stored_cancelled
        late_detail = await client.get(f"{SUBMIT_URL}/{task_id}")
        assert late_detail.status_code == 200
        assert late_detail.json() == cancelled

        visible = _visible_entries(result_root)
        assert len(visible) == 1
        results = await client.get(RESULTS_URL, params={"page": 1, "page_size": 20})
        assert results.status_code == 200
        result_body = results.json()
        assert [item["run_id"] for item in result_body["items"]] == [
            second_terminal["run_id"]
        ]
        assert result_body["total"] == 1

        # 已成功任务不可取消：返回 409 BACKTEST_CANCEL_TOO_LATE，不改写状态。
        state_before_late = state_path.read_bytes()
        too_late = await client.post(
            f"{SUBMIT_URL}/{second['task_id']}/cancel"
        )
        assert too_late.status_code == 409
        assert too_late.json()["error"]["code"] == BACKTEST_CANCEL_TOO_LATE
        assert state_path.read_bytes() == state_before_late
        second_detail = await client.get(f"{SUBMIT_URL}/{second['task_id']}")
        assert second_detail.json() == second_terminal

        # 已失败任务同样不可取消，记录保持原样。
        def failing_executor(handle: TaskExecutionHandle) -> None:
            raise RuntimeError("simulated startup failure")

        application.state.backtest_task_executor = failing_executor
        failed_response = await client.post(
            SUBMIT_URL,
            json=_sample_a(),
            headers={HEADER: "bt18-failed"},
        )
        assert failed_response.status_code == 202
        failed = failed_response.json()
        assert failed["status"] == "failed"
        assert failed["can_cancel"] is False
        failed_state_before = state_path.read_bytes()
        failed_cancel = await client.post(
            f"{SUBMIT_URL}/{failed['task_id']}/cancel"
        )
        assert failed_cancel.status_code == 409
        assert failed_cancel.json()["error"]["code"] == BACKTEST_CANCEL_TOO_LATE
        assert state_path.read_bytes() == failed_state_before
        failed_detail = await client.get(f"{SUBMIT_URL}/{failed['task_id']}")
        assert failed_detail.json() == failed
        assert len(_visible_entries(result_root)) == 1
