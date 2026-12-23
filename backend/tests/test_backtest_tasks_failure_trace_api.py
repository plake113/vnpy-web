"""回测任务引擎 / 打包异常追踪验收测试（issue #127，BT14）。

通过应用生命周期下的 HTTP 客户端分别注入计算与打包异常并验证：

- 任务终态为 ``failed``，保留实际失败阶段（``simulating`` / ``packaging``）、
  结束时间、稳定错误码与脱敏说明；
- 任务关联初次提交的 ``request_id``，后续轮询与同键重放使用新的请求标识也不会
  覆盖；
- 响应不含本机路径、凭据或堆栈；日志带原提交 ``request_id``，且不含凭据或完整
  提交键；
- 失败后不产生半包、已有结果包逐字节不变，下一次合法提交可正常执行。
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from httpx import AsyncClient

from app.services.backtest import run as run_module
from app.services.backtest import single_run as single_run_module
from app.services.backtest.task_service import BACKTEST_TASK_EXECUTION_FAILED
from app.services.backtest.task_store import (
    TASK_STATE_FILENAME,
    TASK_STATE_SCHEMA_VERSION,
)
from tests.test_backtest_tasks_workflow_api import (
    HEADER,
    SUBMIT_URL,
    _client,
    _poll_terminal,
    _sample_a,
    _visible_entries,
    _workflow_app,
)

TRACE_HEADER = "X-Request-ID"
SECRET_CREDENTIAL = "bt14-super-secret-credential"
FORBIDDEN_LEAKS = ("Traceback", "RuntimeError", SECRET_CREDENTIAL)


class _CollectingHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.INFO)
        self.messages: list[str] = []
        self.setFormatter(logging.Formatter("%(levelname)s %(name)s %(message)s"))

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(self.format(record))


@contextmanager
def _capture_logs() -> Iterator[list[str]]:
    handler = _CollectingHandler()
    root_logger = logging.getLogger()
    root_logger.addHandler(handler)
    try:
        yield handler.messages
    finally:
        root_logger.removeHandler(handler)


def _snapshot_packages(root: Path) -> dict[str, dict[str, bytes]]:
    snapshot: dict[str, dict[str, bytes]] = {}
    for name in _visible_entries(root):
        package_dir = root / name
        snapshot[name] = {
            path.name: path.read_bytes()
            for path in sorted(package_dir.iterdir())
        }
    return snapshot


async def _poll_terminal_with_trace(
    client: AsyncClient,
    task_id: str,
    poll_trace: str,
    *,
    timeout: float = 20.0,
) -> dict[str, Any]:
    """用指定轮询请求标识查询到终态，确认任务自身 request_id 不被覆盖。"""
    import asyncio
    import time

    deadline = time.monotonic() + timeout
    last: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        response = await client.get(
            f"{SUBMIT_URL}/{task_id}",
            headers={TRACE_HEADER: poll_trace},
        )
        assert response.status_code == 200
        assert response.headers[TRACE_HEADER] == poll_trace
        payload = response.json()
        assert isinstance(payload, dict)
        last = payload
        if payload["status"] in {"succeeded", "failed", "cancelled", "interrupted"}:
            return payload
        await asyncio.sleep(0.02)
    raise AssertionError(f"任务未在超时内进入终态：{last!r}")


def _assert_sanitized_failure(
    failed: dict[str, Any],
    *,
    response_text: str,
    expected_stage: str,
    submit_trace: str,
    tmp_path: Path,
) -> None:
    assert failed["status"] == "failed"
    assert failed["stage"] == expected_stage
    assert failed["request_id"] == submit_trace
    assert failed["run_id"] is None
    assert failed["recovery_required"] is False
    assert failed["started_at"] is not None
    assert failed["finished_at"] is not None
    finished_at = datetime.fromisoformat(failed["finished_at"])
    assert finished_at.tzinfo is not None
    started_at = datetime.fromisoformat(failed["started_at"])
    assert finished_at >= started_at
    error = failed["error"]
    assert error["code"] == BACKTEST_TASK_EXECUTION_FAILED
    assert isinstance(error["message"], str) and error["message"]
    assert error.get("details") is None
    serialized = json.dumps(failed, ensure_ascii=False)
    for text in (serialized, response_text):
        assert str(tmp_path) not in text
        for forbidden in FORBIDDEN_LEAKS:
            assert forbidden not in text


async def _assert_next_submission_succeeds(
    client: AsyncClient,
    *,
    result_root: Path,
    snapshot_before: dict[str, dict[str, bytes]],
    key: str,
) -> None:
    response = await client.post(
        SUBMIT_URL,
        json=_sample_a(),
        headers={HEADER: key},
    )
    assert response.status_code == 202, response.text
    succeeded = await _poll_terminal(client, response.json()["task_id"])
    assert succeeded["status"] == "succeeded"
    assert succeeded["run_id"]
    snapshot_after = _snapshot_packages(result_root)
    assert len(snapshot_after) == len(snapshot_before) + 1
    for name, files in snapshot_before.items():
        assert snapshot_after[name] == files


@pytest.mark.asyncio
async def test_calculation_exception_keeps_trace_stage_and_old_packages(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    submit_trace = "bt14-calc-submit-trace"
    poll_trace = "bt14-calc-poll-trace"
    replay_trace = "bt14-calc-replay-trace"
    key = "bt14-calc-secret-idempotency-key-0123456789"
    secret_path = f"/tmp/private-engine-{SECRET_CREDENTIAL}"

    async with _workflow_app(tmp_path, monkeypatch) as (
        application,
        _market_root,
        result_root,
    ), _client(application) as client:
        baseline_response = await client.post(
            SUBMIT_URL,
            json=_sample_a(),
            headers={HEADER: "bt14-calc-baseline"},
        )
        assert baseline_response.status_code == 202
        baseline = await _poll_terminal(
            client,
            baseline_response.json()["task_id"],
        )
        assert baseline["status"] == "succeeded"
        snapshot_before = _snapshot_packages(result_root)
        assert len(snapshot_before) == 1

        def failing_run_backtest(*args: Any, **kwargs: Any) -> Any:
            raise RuntimeError(
                f"engine calculation exploded credential={SECRET_CREDENTIAL} "
                f"path={secret_path}"
            )

        with (
            _capture_logs() as log_messages,
            monkeypatch.context() as patch,
        ):
            patch.setattr(run_module, "run_backtest", failing_run_backtest)
            accepted_response = await client.post(
                SUBMIT_URL,
                json=_sample_a(),
                headers={HEADER: key, TRACE_HEADER: submit_trace},
            )
            assert accepted_response.status_code == 202
            accepted = accepted_response.json()
            assert accepted["request_id"] == submit_trace
            assert accepted_response.headers[TRACE_HEADER] == submit_trace
            task_id = accepted["task_id"]

            poll_response = await client.get(
                f"{SUBMIT_URL}/{task_id}",
                headers={TRACE_HEADER: poll_trace},
            )
            assert poll_response.status_code == 200
            assert poll_response.headers[TRACE_HEADER] == poll_trace
            assert poll_response.json()["request_id"] == submit_trace

            failed = await _poll_terminal_with_trace(client, task_id, poll_trace)
            final_response = await client.get(
                f"{SUBMIT_URL}/{task_id}",
                headers={TRACE_HEADER: poll_trace},
            )
            _assert_sanitized_failure(
                failed,
                response_text=final_response.text,
                expected_stage="simulating",
                submit_trace=submit_trace,
                tmp_path=tmp_path,
            )

        # 失败后无新增结果包，已有结果包逐字节不变。
        assert _snapshot_packages(result_root) == snapshot_before

        # 日志关联初次提交的 request_id，不含凭据与完整提交键。
        logs = "\n".join(log_messages)
        assert submit_trace in logs
        assert key not in logs
        assert SECRET_CREDENTIAL not in logs
        assert secret_path not in logs

        # 同键重放使用新的请求标识也返回原任务及原 request_id。
        replay_response = await client.post(
            SUBMIT_URL,
            json=_sample_a(),
            headers={HEADER: key, TRACE_HEADER: replay_trace},
        )
        assert replay_response.status_code == 200
        assert replay_response.headers[TRACE_HEADER] == replay_trace
        replay = replay_response.json()
        assert replay["task_id"] == task_id
        assert replay["request_id"] == submit_trace

        state = json.loads(
            (result_root / TASK_STATE_FILENAME).read_text(encoding="utf-8")
        )
        assert state["schema_version"] == TASK_STATE_SCHEMA_VERSION
        assert state["tasks"][task_id]["request_id"] == submit_trace
        assert state["tasks"][task_id]["status"] == "failed"

        await _assert_next_submission_succeeds(
            client,
            result_root=result_root,
            snapshot_before=snapshot_before,
            key="bt14-calc-next-valid",
        )


@pytest.mark.asyncio
async def test_packaging_exception_keeps_trace_stage_and_old_packages(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    submit_trace = "bt14-package-submit-trace"
    poll_trace = "bt14-package-poll-trace"
    key = "bt14-package-secret-idempotency-key-0123456789"
    secret_path = f"/tmp/private-package-{SECRET_CREDENTIAL}"

    async with _workflow_app(tmp_path, monkeypatch) as (
        application,
        _market_root,
        result_root,
    ), _client(application) as client:
        baseline_response = await client.post(
            SUBMIT_URL,
            json=_sample_a(),
            headers={HEADER: "bt14-package-baseline"},
        )
        assert baseline_response.status_code == 202
        baseline = await _poll_terminal(
            client,
            baseline_response.json()["task_id"],
        )
        assert baseline["status"] == "succeeded"
        snapshot_before = _snapshot_packages(result_root)
        assert len(snapshot_before) == 1

        def failing_build_result_package(*args: Any, **kwargs: Any) -> Any:
            raise RuntimeError(
                f"package build exploded credential={SECRET_CREDENTIAL} "
                f"path={secret_path}"
            )

        with (
            _capture_logs() as log_messages,
            monkeypatch.context() as patch,
        ):
            patch.setattr(
                single_run_module,
                "build_result_package",
                failing_build_result_package,
            )
            accepted_response = await client.post(
                SUBMIT_URL,
                json=_sample_a(),
                headers={HEADER: key, TRACE_HEADER: submit_trace},
            )
            assert accepted_response.status_code == 202
            accepted = accepted_response.json()
            assert accepted["request_id"] == submit_trace
            task_id = accepted["task_id"]

            failed = await _poll_terminal_with_trace(client, task_id, poll_trace)
            final_response = await client.get(
                f"{SUBMIT_URL}/{task_id}",
                headers={TRACE_HEADER: poll_trace},
            )
            _assert_sanitized_failure(
                failed,
                response_text=final_response.text,
                expected_stage="packaging",
                submit_trace=submit_trace,
                tmp_path=tmp_path,
            )

        assert _snapshot_packages(result_root) == snapshot_before
        logs = "\n".join(log_messages)
        assert submit_trace in logs
        assert key not in logs
        assert SECRET_CREDENTIAL not in logs
        assert secret_path not in logs

        state = json.loads(
            (result_root / TASK_STATE_FILENAME).read_text(encoding="utf-8")
        )
        assert state["tasks"][task_id]["request_id"] == submit_trace
        assert state["tasks"][task_id]["status"] == "failed"

        await _assert_next_submission_succeeds(
            client,
            result_root=result_root,
            snapshot_before=snapshot_before,
            key="bt14-package-next-valid",
        )
