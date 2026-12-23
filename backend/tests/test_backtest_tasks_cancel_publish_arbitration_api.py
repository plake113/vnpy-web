"""回测任务取消与发布、异常先后裁决验收测试（issue #133，BT20）。

通过真实应用生命周期下的 HTTP 客户端与独立进程验证：

- 在进入发布前用屏障先持久化取消（``cancel_requested``），放行后工作单元在
  发布意图处确认状态已不再是 ``running``，不调用发布、不产生任何可见结果包，
  最终只留下 ``cancelled`` 终态；
- 先持久化发布意图并完成原子发布后，再以屏障安排取消到达：取消返回
  ``409 BACKTEST_CANCEL_TOO_LATE``，已发布六类产物逐字节不变，随后任务仍按
  唯一匹配包记为 ``succeeded``；
- 取消已受理后引擎抛错只保留诊断日志，不把任务改成 ``failed``；反过来计算异常
  先把 ``failed`` 落盘时，随后到达的取消返回 ``409 BACKTEST_CANCEL_TOO_LATE``，
  已落盘终态保持不变；终态记录拒绝迟到的取消、失败、成功与阶段回调，状态文件
  字节保持不变；
- 从不同进程分别执行发布与取消，两种先后顺序都只以公开 HTTP 查询结果与可见
  包数量验收，不依赖固定等待时间。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import multiprocessing
import os
import threading
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.deps import get_db, get_market_store
from app.core.config import get_settings
from app.core.exceptions import ConflictError
from app.main import create_app, lifespan
from app.services.backtest import run as run_module
from app.services.backtest import task_execution as task_execution_module
from app.services.backtest.package import ARTIFACT_FILENAMES
from app.services.backtest.task_service import (
    BACKTEST_CANCEL_TOO_LATE,
    BACKTEST_TASK_EXECUTION_FAILED,
    BacktestTaskService,
    TaskTransitionError,
)
from app.services.backtest.task_store import (
    TASK_STATE_FILENAME,
    BacktestTaskError,
    BacktestTaskProgress,
    BacktestTaskPublishIntent,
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
from tests.test_cli_backtest import seed_database
from tests.test_cli_backtest_p0_acceptance import write_parent_spec_market


class _Gate:
    """在发布意图 / 发布核对边界暂停后台工作线程，等待测试放行。"""

    def __init__(self) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()

    def pause(self) -> None:
        self.entered.set()
        if not self.release.wait(20):
            raise RuntimeError("等待测试释放仲裁屏障超时")


def _package_fingerprint(root: Path) -> dict[str, str]:
    """按可见目录记录相对路径与文件内容摘要，用于核对结果包逐字节不变。"""
    snapshot: dict[str, str] = {}
    if not root.is_dir():
        return snapshot
    for entry in sorted(root.iterdir(), key=lambda path: path.name):
        if entry.name.startswith("."):
            continue
        if not entry.is_dir():
            continue
        for path in sorted(entry.rglob("*")):
            if path.is_file():
                relative = path.relative_to(root).as_posix()
                snapshot[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    return snapshot


@pytest.mark.asyncio
async def test_cancel_persisted_before_publish_intent_leaves_no_package(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate = _Gate()
    real_build = task_execution_module.build_publish_intent
    publish_calls: list[int] = []

    def gated_build(prepared: Any) -> Any:
        gate.pause()
        return real_build(prepared)

    real_publish = task_execution_module.publish_prepared_single_backtest

    def spied_publish(*args: Any, **kwargs: Any) -> Any:
        publish_calls.append(1)
        return real_publish(*args, **kwargs)

    monkeypatch.setattr(task_execution_module, "build_publish_intent", gated_build)
    monkeypatch.setattr(
        task_execution_module,
        "publish_prepared_single_backtest",
        spied_publish,
    )
    state_path = tmp_path / "results" / TASK_STATE_FILENAME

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
                    headers={HEADER: "bt20-cancel-first"},
                )
                assert submitted.status_code == 202, submitted.text
                task_id = submitted.json()["task_id"]
                assert await asyncio.to_thread(gate.entered.wait, 10)

                running = await client.get(f"{SUBMIT_URL}/{task_id}")
                assert running.status_code == 200
                assert running.json()["status"] == "running"
                assert running.json()["stage"] == "packaging"
                assert running.json()["progress"] == {
                    "completed_sessions": 24,
                    "total_sessions": 24,
                }
                assert _visible_entries(result_root) == []

                cancel = await client.post(f"{SUBMIT_URL}/{task_id}/cancel")
                assert cancel.status_code == 202, cancel.text
                assert cancel.json()["status"] == "cancel_requested"
                requested_state = _read_state(result_root)["tasks"][task_id]
                assert requested_state["status"] == "cancel_requested"
                assert requested_state["publish_intent"] is None
                state_cancel_requested = state_path.read_bytes()

                gate.release.set()
                terminal = await _poll_terminal(client, task_id)
                assert terminal["status"] == "cancelled"
                assert terminal["stage"] == "packaging"
                assert terminal["progress"] == {
                    "completed_sessions": 24,
                    "total_sessions": 24,
                }
                assert terminal["run_id"] is None
                assert terminal["error"] is None
                assert terminal["can_cancel"] is False
                assert terminal["finished_at"] is not None
                assert state_path.read_bytes() != state_cancel_requested
                assert publish_calls == []
                assert _visible_entries(result_root) == []
                listing = await client.get(
                    RESULTS_URL, params={"page": 1, "page_size": 20}
                )
                assert listing.status_code == 200
                assert listing.json()["items"] == []
                assert listing.json()["total"] == 0

                stored_terminal = _read_state(result_root)["tasks"][task_id]
                assert stored_terminal["status"] == "cancelled"
                assert stored_terminal["publish_intent"] is None
                assert stored_terminal["error"] is None
                assert _read_state(result_root)["active_task_id"] is None

                state_terminal = state_path.read_bytes()
                repeated = await client.post(f"{SUBMIT_URL}/{task_id}/cancel")
                assert repeated.status_code == 200
                assert repeated.json() == terminal
                assert state_path.read_bytes() == state_terminal
        finally:
            gate.release.set()


@pytest.mark.asyncio
async def test_publish_intent_persisted_first_rejects_cancel_and_preserves_package(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate = _Gate()
    real_verify = task_execution_module.verify_published_package

    def gated_verify(root: Path, intent: Any) -> Any:
        gate.pause()
        return real_verify(root, intent)

    monkeypatch.setattr(
        task_execution_module,
        "verify_published_package",
        gated_verify,
    )
    state_path = tmp_path / "results" / TASK_STATE_FILENAME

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
                    headers={HEADER: "bt20-publish-first"},
                )
                assert submitted.status_code == 202, submitted.text
                task_id = submitted.json()["task_id"]
                assert await asyncio.to_thread(gate.entered.wait, 10)

                publishing = await client.get(f"{SUBMIT_URL}/{task_id}")
                assert publishing.status_code == 200
                publishing_body = publishing.json()
                assert publishing_body["status"] == "publishing"
                assert publishing_body["stage"] == "publishing"
                assert publishing_body["can_cancel"] is False
                assert publishing_body["run_id"] is None
                assert publishing_body["progress"] == {
                    "completed_sessions": 24,
                    "total_sessions": 24,
                }
                stored_publishing = _read_state(result_root)["tasks"][task_id]
                assert stored_publishing["status"] == "publishing"
                assert stored_publishing["publish_intent"] is not None

                visible = _visible_entries(result_root)
                assert len(visible) == 1
                package_dir = result_root / visible[0]
                assert sorted(path.name for path in package_dir.iterdir()) == sorted(
                    ARTIFACT_FILENAMES
                )
                fingerprint = _package_fingerprint(result_root)
                assert len(fingerprint) == len(ARTIFACT_FILENAMES)
                state_before_cancel = state_path.read_bytes()

                cancel = await client.post(f"{SUBMIT_URL}/{task_id}/cancel")
                assert cancel.status_code == 409, cancel.text
                error = cancel.json()["error"]
                assert error["code"] == BACKTEST_CANCEL_TOO_LATE
                assert error["details"] == {"status": "publishing"}
                assert state_path.read_bytes() == state_before_cancel
                assert _visible_entries(result_root) == visible
                assert _package_fingerprint(result_root) == fingerprint

                gate.release.set()
                terminal = await _poll_terminal(client, task_id)
                assert terminal["status"] == "succeeded"
                assert terminal["stage"] == "publishing"
                assert terminal["run_id"]
                assert terminal["error"] is None
                assert terminal["progress"] == {
                    "completed_sessions": 24,
                    "total_sessions": 24,
                }
                assert _visible_entries(result_root) == visible
                assert _package_fingerprint(result_root) == fingerprint
                result_detail = await client.get(
                    f"{RESULTS_URL}/{terminal['run_id']}"
                )
                assert result_detail.status_code == 200

                state_after_success = state_path.read_bytes()
                late_cancel = await client.post(f"{SUBMIT_URL}/{task_id}/cancel")
                assert late_cancel.status_code == 409, late_cancel.text
                late_error = late_cancel.json()["error"]
                assert late_error["code"] == BACKTEST_CANCEL_TOO_LATE
                assert late_error["details"] == {"status": "succeeded"}
                assert state_path.read_bytes() == state_after_success
                assert _package_fingerprint(result_root) == fingerprint
        finally:
            gate.release.set()


def test_cancel_requested_rejects_failure_and_terminal_callbacks_are_immutable(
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
    outcome = service.submit(validate_task_submission(payload, "bt20-service"))
    task_id = outcome.record.task_id
    failure = BacktestTaskError(
        code=BACKTEST_TASK_EXECUTION_FAILED,
        message="回测任务执行失败",
    )
    try:
        service.start_task(task_id)
        progressed = service.advance_task(
            task_id,
            stage=TaskStage.PACKAGING,
            progress=BacktestTaskProgress(
                completed_sessions=24,
                total_sessions=24,
            ),
        )
        requested = service.cancel_task(task_id)
        assert requested.status is TaskStatus.CANCEL_REQUESTED
        state_requested = state_path.read_bytes()

        with pytest.raises(TaskTransitionError):
            service.mark_failed(task_id, failure)
        with pytest.raises(TaskTransitionError):
            service.mark_succeeded(task_id, "not-published")
        with pytest.raises(TaskTransitionError):
            service.advance_task(
                task_id,
                stage=TaskStage.PACKAGING,
                progress=BacktestTaskProgress(
                    completed_sessions=24,
                    total_sessions=24,
                ),
            )
        with pytest.raises(TaskTransitionError):
            service.begin_publishing(task_id, _offered_intent())
        assert state_path.read_bytes() == state_requested
        assert service.get_task(task_id) == requested

        cancelled = service.mark_cancelled(task_id)
        assert cancelled.status is TaskStatus.CANCELLED
        assert cancelled.stage == progressed.stage
        assert cancelled.progress == progressed.progress
        assert cancelled.error is None
        assert cancelled.run_id is None
        assert captured[0].slot.released is True
        state_cancelled = state_path.read_bytes()

        with pytest.raises(TaskTransitionError):
            service.mark_failed(task_id, failure)
        with pytest.raises(TaskTransitionError):
            service.mark_succeeded(task_id, "not-published")
        with pytest.raises(TaskTransitionError):
            service.mark_cancelled(task_id)
        with pytest.raises(TaskTransitionError):
            service.mark_publish_unconfirmed(
                task_id,
                failure,
            )
        with pytest.raises(TaskTransitionError):
            service.advance_task(task_id, stage=TaskStage.PACKAGING)
        with pytest.raises(TaskTransitionError):
            service.start_task(task_id)
        assert state_path.read_bytes() == state_cancelled
        assert service.cancel_task(task_id) == cancelled
        assert state_path.read_bytes() == state_cancelled
    finally:
        captured[0].slot.release()


def test_succeeded_terminal_rejects_late_callbacks_without_rewriting(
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
    outcome = service.submit(validate_task_submission(payload, "bt20-succeeded"))
    task_id = outcome.record.task_id
    intent = _offered_intent()
    try:
        service.start_task(task_id)
        service.advance_task(task_id, stage=TaskStage.PACKAGING)
        service.begin_publishing(task_id, intent)
        succeeded = service.mark_succeeded(task_id, intent.run_id)
        assert succeeded.status is TaskStatus.SUCCEEDED
        assert succeeded.run_id == intent.run_id
        state_succeeded = state_path.read_bytes()

        with pytest.raises(ConflictError) as exc_info:
            service.cancel_task(task_id)
        assert exc_info.value.code == BACKTEST_CANCEL_TOO_LATE
        with pytest.raises(TaskTransitionError):
            service.mark_failed(
                task_id,
                BacktestTaskError(
                    code=BACKTEST_TASK_EXECUTION_FAILED,
                    message="回测任务执行失败",
                ),
                publishing=True,
            )
        with pytest.raises(TaskTransitionError):
            service.mark_cancelled(task_id)
        with pytest.raises(TaskTransitionError):
            service.mark_succeeded(task_id, intent.run_id)
        with pytest.raises(TaskTransitionError):
            service.advance_task(task_id, stage=TaskStage.PACKAGING)
        assert state_path.read_bytes() == state_succeeded
        assert service.get_task(task_id) == succeeded
    finally:
        captured[0].slot.release()


@pytest.mark.asyncio
async def test_cancel_accepted_during_error_finalization_still_finishes_cancelled(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate = _Gate()

    def failing_engine(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("simulated engine failure")

    monkeypatch.setattr(run_module, "run_backtest", failing_engine)
    real_mark_failed = BacktestTaskService.mark_failed

    def gated_mark_failed(
        self: BacktestTaskService,
        task_id: str,
        error: BacktestTaskError,
        **kwargs: Any,
    ) -> Any:
        if error.code == BACKTEST_TASK_EXECUTION_FAILED:
            gate.pause()
        return real_mark_failed(self, task_id, error, **kwargs)

    monkeypatch.setattr(BacktestTaskService, "mark_failed", gated_mark_failed)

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
                    headers={HEADER: "bt20-error-cancel-race"},
                )
                assert submitted.status_code == 202, submitted.text
                task_id = submitted.json()["task_id"]
                assert await asyncio.to_thread(gate.entered.wait, 10)

                before_cancel = await client.get(f"{SUBMIT_URL}/{task_id}")
                assert before_cancel.status_code == 200
                assert before_cancel.json()["status"] == "running"
                assert before_cancel.json()["stage"] == "simulating"
                assert before_cancel.json()["can_cancel"] is True

                # 引擎已经报错并准备记为 failed，此时取消先持久化。
                cancel = await client.post(f"{SUBMIT_URL}/{task_id}/cancel")
                assert cancel.status_code == 202, cancel.text
                assert cancel.json()["status"] == "cancel_requested"

                gate.release.set()
                terminal = await _poll_terminal(client, task_id)
                assert terminal["status"] == "cancelled"
                assert terminal["stage"] == "simulating"
                assert terminal["run_id"] is None
                assert terminal["error"] is None
                assert terminal["finished_at"] is not None
                assert _visible_entries(result_root) == []
                listing = await client.get(
                    RESULTS_URL, params={"page": 1, "page_size": 20}
                )
                assert listing.status_code == 200
                assert listing.json()["items"] == []
                assert listing.json()["total"] == 0
                stored = _read_state(result_root)["tasks"][task_id]
                assert stored["status"] == "cancelled"
                assert stored["error"] is None
                assert _read_state(result_root)["active_task_id"] is None
        finally:
            gate.release.set()


@pytest.mark.asyncio
async def test_error_finalized_before_cancel_keeps_failed_terminal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    after_failed = _Gate()

    def failing_engine(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("simulated engine failure")

    monkeypatch.setattr(run_module, "run_backtest", failing_engine)
    real_mark_failed = BacktestTaskService.mark_failed

    def gated_after_failed(
        self: BacktestTaskService,
        task_id: str,
        error: BacktestTaskError,
        **kwargs: Any,
    ) -> Any:
        record = real_mark_failed(self, task_id, error, **kwargs)
        if error.code == BACKTEST_TASK_EXECUTION_FAILED:
            after_failed.pause()
        return record

    monkeypatch.setattr(BacktestTaskService, "mark_failed", gated_after_failed)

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
                    headers={HEADER: "bt20-error-before-cancel"},
                )
                assert submitted.status_code == 202, submitted.text
                task_id = submitted.json()["task_id"]
                assert await asyncio.to_thread(after_failed.entered.wait, 10)

                # 计算异常已先持久化为 failed，此时再取消只能得到 409。
                detail = await client.get(f"{SUBMIT_URL}/{task_id}")
                assert detail.status_code == 200
                failed = detail.json()
                assert failed["status"] == "failed"
                assert failed["stage"] == "simulating"
                assert failed["run_id"] is None
                assert failed["can_cancel"] is False
                assert failed["error"]["code"] == BACKTEST_TASK_EXECUTION_FAILED
                state_path = result_root / TASK_STATE_FILENAME
                state_before = state_path.read_bytes()

                cancel = await client.post(f"{SUBMIT_URL}/{task_id}/cancel")
                assert cancel.status_code == 409
                assert cancel.json()["error"]["code"] == BACKTEST_CANCEL_TOO_LATE
                assert cancel.json()["error"]["details"] == {"status": "failed"}
                assert state_path.read_bytes() == state_before

                after_failed.release.set()
                terminal = await _poll_terminal(client, task_id)
                assert terminal == failed
                assert _visible_entries(result_root) == []
                assert _read_state(result_root)["active_task_id"] is None
        finally:
            after_failed.release.set()


def _offered_intent() -> BacktestTaskPublishIntent:
    return BacktestTaskPublishIntent(
        run_id="bt20-run-id",
        manifest_digest="0" * 64,
        instrument_spec={
            "instrument_key": "600000.XSHG",
            "price_tick": "0.01",
            "min_trade_unit": 100,
            "slippage": "0",
            "fee_per_unit": "0",
            "sources": {
                "price_tick": "metadata",
                "min_trade_unit": "metadata",
                "slippage": "metadata",
                "fee_per_unit": "metadata",
            },
        },
    )


def _configure_worker_environment(spec: dict[str, Any]) -> None:
    os.chdir(spec["workdir"])
    os.environ["DATABASE_URL"] = spec["database_url"]
    os.environ["MARKET_ROOT"] = spec["market_root"]
    os.environ["BACKTEST_RESULT_ROOT"] = spec["result_root"]
    os.environ["BACKTEST_TASKS_ENABLED"] = "true"
    get_settings.cache_clear()


async def _executor_async(
    spec: dict[str, Any],
    application: Any,
    submitted: Any,
    paused: Any,
    proceed: Any,
    finished: Any,
    shared: Any,
) -> None:
    async def forbidden_db() -> AsyncIterator[None]:
        raise AssertionError("任务受理与查询不应访问请求级数据库")
        yield  # pragma: no cover

    def forbidden_market_store() -> object:
        raise AssertionError("任务受理与查询不应访问请求级行情库")

    application.dependency_overrides[get_db] = forbidden_db
    application.dependency_overrides[get_market_store] = forbidden_market_store
    async with lifespan(application), AsyncClient(
        transport=ASGITransport(app=application),
        base_url="http://testserver",
    ) as client:
        response = await client.post(
            SUBMIT_URL,
            json=_sample_a(),
            headers={HEADER: spec["submit_key"]},
        )
        body = response.json()
        task_id = body.get("task_id")
        shared["submit"] = {
            "status": response.status_code,
            "body": body,
            "location": response.headers.get("location"),
        }
        assert isinstance(task_id, str) and task_id
        shared["task_id"] = task_id
        submitted.set()

        terminal = await _poll_terminal(client, task_id, timeout=60)
        shared["executor_terminal"] = terminal
        if not await asyncio.to_thread(finished.wait, 60):
            raise AssertionError("等待取消进程完成观察超时")


async def _canceller_async(
    spec: dict[str, Any],
    application: Any,
    submitted: Any,
    paused: Any,
    proceed: Any,
    finished: Any,
    shared: Any,
) -> None:
    result_root = Path(spec["result_root"])
    async with lifespan(application), AsyncClient(
        transport=ASGITransport(app=application),
        base_url="http://testserver",
    ) as client:
        try:
            if not await asyncio.to_thread(submitted.wait, 60):
                raise AssertionError("等待提交响应超时")
            if not await asyncio.to_thread(paused.wait, 60):
                raise AssertionError("等待执行屏障超时")
            task_id = shared["task_id"]
            detail = await client.get(f"{SUBMIT_URL}/{task_id}")
            shared["detail_before_cancel"] = {
                "status": detail.status_code,
                "body": detail.json(),
            }
            fingerprint_before = _package_fingerprint(result_root)
            visible_before = sorted(
                path.name for path in result_root.iterdir()
                if not path.name.startswith(".")
            )
            cancel = await client.post(f"{SUBMIT_URL}/{task_id}/cancel")
            shared["cancel"] = {
                "status": cancel.status_code,
                "body": cancel.json(),
            }
            shared["fingerprint_at_cancel"] = fingerprint_before
            shared["visible_at_cancel"] = visible_before
            shared["fingerprint_after_cancel"] = _package_fingerprint(result_root)
            shared["visible_after_cancel"] = sorted(
                path.name for path in result_root.iterdir()
                if not path.name.startswith(".")
            )
            proceed.set()

            terminal = await _poll_terminal(client, task_id, timeout=60)
            shared["canceller_terminal"] = terminal
            listing = await client.get(
                RESULTS_URL, params={"page": 1, "page_size": 20}
            )
            shared["listing"] = {
                "status": listing.status_code,
                "body": listing.json(),
            }
            run_id = terminal.get("run_id")
            if isinstance(run_id, str) and run_id:
                result = await client.get(f"{RESULTS_URL}/{run_id}")
                shared["result_status"] = result.status_code
            late = await client.post(f"{SUBMIT_URL}/{task_id}/cancel")
            shared["late_cancel"] = {
                "status": late.status_code,
                "body": late.json(),
            }
            shared["fingerprint_after"] = _package_fingerprint(result_root)
        finally:
            proceed.set()
            finished.set()


def _worker_entry(
    spec: dict[str, Any],
    submitted: Any,
    paused: Any,
    proceed: Any,
    finished: Any,
    shared: Any,
) -> None:
    try:
        _configure_worker_environment(spec)
        if spec["role"] == "executor":
            if spec["point"] == "before_publish_intent":
                real_build = task_execution_module.build_publish_intent

                def gated_build(prepared: Any) -> Any:
                    paused.set()
                    if not proceed.wait(60):
                        raise RuntimeError("等待测试释放发布意图屏障超时")
                    return real_build(prepared)

                task_execution_module.build_publish_intent = gated_build
            elif spec["point"] == "after_publish":
                real_verify = task_execution_module.verify_published_package

                def gated_verify(root: Path, intent: Any) -> Any:
                    paused.set()
                    if not proceed.wait(60):
                        raise RuntimeError("等待测试释放发布核对屏障超时")
                    return real_verify(root, intent)

                task_execution_module.verify_published_package = gated_verify
            else:  # pragma: no cover - 参数化已覆盖全部屏障
                raise ValueError(f"未知屏障点：{spec['point']!r}")
            application = create_app()
            asyncio.run(
                _executor_async(
                    spec,
                    application,
                    submitted,
                    paused,
                    proceed,
                    finished,
                    shared,
                )
            )
        else:
            application = create_app()
            asyncio.run(
                _canceller_async(
                    spec,
                    application,
                    submitted,
                    paused,
                    proceed,
                    finished,
                    shared,
                )
            )
    except BaseException as exc:  # noqa: BLE001 - 把子进程失败回传给父进程断言
        shared["error"] = f"{type(exc).__name__}: {exc}"
        raise


def _run_arbitration(
    tmp_path: Path,
    *,
    point: str,
    submit_key: str,
) -> dict[str, Any]:
    market_root = tmp_path / "market"
    write_parent_spec_market(market_root)
    database_url = seed_database(tmp_path)
    result_root = tmp_path / "results"
    result_root.mkdir()
    base = {
        "workdir": str(tmp_path),
        "database_url": database_url,
        "market_root": str(market_root),
        "result_root": str(result_root),
        "submit_key": submit_key,
    }
    specs = [
        {**base, "role": "executor", "point": point},
        {**base, "role": "canceller", "point": point},
    ]
    context = multiprocessing.get_context("spawn")
    with context.Manager() as manager:
        submitted = manager.Event()
        paused = manager.Event()
        proceed = manager.Event()
        finished = manager.Event()
        shared = manager.dict()
        processes = [
            context.Process(
                target=_worker_entry,
                args=(spec, submitted, paused, proceed, finished, shared),
            )
            for spec in specs
        ]
        for process in processes:
            process.start()
        try:
            for process in processes:
                process.join(timeout=90)
                if process.is_alive():
                    process.terminate()
                    process.join(timeout=10)
                    raise AssertionError("跨进程取消 / 发布仲裁子进程超时")
                assert process.exitcode == 0, (
                    f"跨进程取消 / 发布仲裁子进程失败 exitcode={process.exitcode}"
                )
        finally:
            for process in processes:
                if process.is_alive():
                    process.terminate()
                    process.join(timeout=10)
        payload = dict(shared)
        payload["result_root"] = str(result_root)
        return payload


def _assert_common_terminal_match(payload: dict[str, Any]) -> dict[str, Any]:
    assert "error" not in payload, payload.get("error")
    executor_terminal = payload["executor_terminal"]
    canceller_terminal = payload["canceller_terminal"]
    assert executor_terminal == canceller_terminal
    assert payload["submit"]["status"] == 202
    assert payload["submit"]["body"]["status"] == "accepted"
    assert payload["submit"]["location"] == (
        f"/api/v1/backtest-tasks/{payload['task_id']}"
    )
    listing = payload["listing"]
    assert listing["status"] == 200
    state = _read_state(Path(payload["result_root"]))
    assert set(state["tasks"]) == {payload["task_id"]}
    assert state["active_task_id"] is None
    return executor_terminal


def test_two_processes_cancel_persisted_before_publish_intent_leaves_no_package(
    tmp_path: Path,
) -> None:
    payload = _run_arbitration(
        tmp_path,
        point="before_publish_intent",
        submit_key="bt20-process-cancel-first",
    )
    terminal = _assert_common_terminal_match(payload)
    assert terminal["status"] == "cancelled"
    assert terminal["stage"] == "packaging"
    assert terminal["progress"] == {
        "completed_sessions": 24,
        "total_sessions": 24,
    }
    assert terminal["run_id"] is None
    assert terminal["error"] is None
    assert terminal["finished_at"] is not None

    detail = payload["detail_before_cancel"]
    assert detail["status"] == 200
    assert detail["body"]["status"] == "running"
    assert detail["body"]["stage"] == "packaging"
    assert detail["body"]["can_cancel"] is True
    assert payload["cancel"]["status"] == 202
    assert payload["cancel"]["body"]["status"] == "cancel_requested"
    assert payload["cancel"]["body"]["stage"] == "packaging"
    assert payload["visible_at_cancel"] == []
    assert payload["visible_after_cancel"] == []
    assert payload["fingerprint_at_cancel"] == {}
    assert payload["fingerprint_after_cancel"] == {}
    assert payload["fingerprint_after"] == {}
    assert payload["listing"]["body"]["items"] == []
    assert payload["listing"]["body"]["total"] == 0
    assert payload["late_cancel"]["status"] == 200
    assert payload["late_cancel"]["body"] == terminal

    result_root = Path(payload["result_root"])
    assert _visible_entries(result_root) == []
    state = _read_state(result_root)
    task_id = payload["task_id"]
    assert state["tasks"][task_id]["status"] == "cancelled"
    assert state["tasks"][task_id]["publish_intent"] is None
    assert state["tasks"][task_id]["error"] is None


def test_two_processes_publish_intent_persisted_first_rejects_cancel_and_keeps_package(
    tmp_path: Path,
) -> None:
    payload = _run_arbitration(
        tmp_path,
        point="after_publish",
        submit_key="bt20-process-publish-first",
    )
    terminal = _assert_common_terminal_match(payload)
    assert terminal["status"] == "succeeded"
    assert terminal["stage"] == "publishing"
    assert terminal["run_id"]
    assert terminal["error"] is None
    assert terminal["progress"] == {
        "completed_sessions": 24,
        "total_sessions": 24,
    }

    detail = payload["detail_before_cancel"]
    assert detail["status"] == 200
    assert detail["body"]["status"] == "publishing"
    assert detail["body"]["stage"] == "publishing"
    assert detail["body"]["can_cancel"] is False
    assert detail["body"]["run_id"] is None

    assert payload["cancel"]["status"] == 409
    cancel_error = payload["cancel"]["body"]["error"]
    assert cancel_error["code"] == BACKTEST_CANCEL_TOO_LATE
    assert cancel_error["details"] == {"status": "publishing"}
    assert len(payload["visible_at_cancel"]) == 1
    fingerprint = payload["fingerprint_at_cancel"]
    assert len(fingerprint) == len(ARTIFACT_FILENAMES)
    assert payload["visible_after_cancel"] == payload["visible_at_cancel"]
    assert payload["fingerprint_after_cancel"] == fingerprint
    assert payload["fingerprint_after"] == fingerprint
    assert payload["result_status"] == 200

    listing = payload["listing"]["body"]
    assert [item["run_id"] for item in listing["items"]] == [terminal["run_id"]]
    assert payload["late_cancel"]["status"] == 409
    assert payload["late_cancel"]["body"]["error"]["code"] == BACKTEST_CANCEL_TOO_LATE
    assert payload["late_cancel"]["body"]["error"]["details"] == {
        "status": "succeeded"
    }

    result_root = Path(payload["result_root"])
    visible = _visible_entries(result_root)
    assert len(visible) == 1
    package_dir = result_root / visible[0]
    assert sorted(path.name for path in package_dir.iterdir()) == sorted(
        ARTIFACT_FILENAMES
    )
    assert _package_fingerprint(result_root) == fingerprint
    state = _read_state(result_root)
    task_id = payload["task_id"]
    assert state["tasks"][task_id]["status"] == "succeeded"
    assert state["tasks"][task_id]["run_id"] == terminal["run_id"]
    assert state["tasks"][task_id]["publish_intent"]["run_id"] == terminal["run_id"]
