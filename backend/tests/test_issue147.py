"""#147 的跨进程互斥、发布核对、只读响应与复制复跑回归。"""

from __future__ import annotations

import asyncio
import json
import multiprocessing
import os
import tempfile
import threading
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from app.core.exceptions import ConflictError, ValidationFailedError
from app.services.backtest import task_execution as execution
from app.services.backtest.task_service import (
    BACKTEST_TASK_BUSY,
    BacktestTaskService,
    TaskExecutionHandle,
    TaskTransitionError,
)
from app.services.backtest.task_store import BacktestTaskStore, TaskStatus
from tests.test_backtest_tasks_admission import _admission_client, _prepared
from tests.test_backtest_tasks_workflow_api import (
    HEADER,
    SUBMIT_URL,
    _client,
    _poll_terminal,
    _sample_a,
    _workflow_app,
)


def _observer(root: Path, task_id: str, cancel: bool, ready: Any, resume: Any) -> None:
    if not cancel:
        temp = root.parent / "observer-temp"
        temp.mkdir()
        for key in ("TMPDIR", "TMP", "TEMP"):
            os.environ[key] = str(temp)
        tempfile.tempdir = None
        assert Path(tempfile.gettempdir()).samefile(temp)
    store = BacktestTaskStore(root)
    handles: list[TaskExecutionHandle] = []
    service = BacktestTaskService(store, handles.append)
    assert service.recover_abandoned_task() is None
    assert service.submit(_prepared("first")).record.task_id == task_id
    if not cancel:
        with pytest.raises(ConflictError) as busy:
            service.submit(_prepared("second"))
        assert busy.value.code == BACKTEST_TASK_BUSY
        assert busy.value.details == {"active_task_id": task_id}
        assert not handles
        return
    assert service.cancel_task(task_id).status is TaskStatus.CANCELLED
    second = service.submit(_prepared("second")).record
    ready.set()
    try:
        assert resume.wait(20)
        assert service.start_task(second.task_id).status is TaskStatus.RUNNING
    finally:
        handles[0].release()


@pytest.mark.parametrize("cancel", [False, True], ids=["different-temp", "remote-cancel"])
def test_slot_owner_and_late_callback(tmp_path: Path, cancel: bool) -> None:
    """R01 / R05：父进程停留在运行中或启动前，子进程尝试接管或取消。"""
    root = tmp_path / "results"
    root.mkdir()
    store = BacktestTaskStore(root)
    handles: list[TaskExecutionHandle] = []
    service = BacktestTaskService(store, handles.append)
    first = service.submit(_prepared("first")).record
    if not cancel:
        service.start_task(first.task_id)
    ctx = multiprocessing.get_context("spawn")
    ready, resume = ctx.Event(), ctx.Event()
    child = ctx.Process(target=_observer, args=(root, first.task_id, cancel, ready, resume))
    child.start()
    try:
        if cancel:
            assert ready.wait(20)
            with pytest.raises(TaskTransitionError):
                service.start_task(first.task_id)
            handles[0].release()
            second_id = store.load_state().active_task_id
            assert second_id and second_id != first.task_id
            with pytest.raises(ConflictError) as busy:
                service.submit(_prepared("third"))
            assert busy.value.details == {"active_task_id": second_id}
            resume.set()
        child.join(30)
        assert child.exitcode == 0
        expected = TaskStatus.CANCELLED if cancel else TaskStatus.RUNNING
        assert service.get_task(first.task_id).status is expected
    finally:
        resume.set()
        handles[0].release()
        if child.is_alive():
            child.terminate()
            child.join(10)


async def test_recheck_without_restart(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """R02 / R03：发布成功但清单身份冲突，修复后由下次提交重新核对。"""
    publish = execution.publish_prepared_single_backtest
    original: dict[Path, bytes] = {}

    def mismatch(*args: Any, **kwargs: Any) -> Path:
        directory = publish(*args, **kwargs)
        path = directory / "manifest.json"
        original[path] = path.read_bytes()
        manifest = json.loads(original[path])
        manifest["run_id"] = "different-id"
        path.write_text(json.dumps(manifest), encoding="utf-8")
        return directory

    async with _workflow_app(tmp_path, monkeypatch) as (app, _, root), _client(app) as client:
        store = BacktestTaskStore(root)
        first_headers = {HEADER: "first"}
        next_headers = {HEADER: "retry"}
        payload = _sample_a()
        with monkeypatch.context() as scoped:
            scoped.setattr(execution, "publish_prepared_single_backtest", mismatch)
            response = await client.post(SUBMIT_URL, json=payload, headers=first_headers)
            assert response.status_code == 202
            task_id = response.json()["task_id"]
            url = f"{SUBMIT_URL}/{task_id}"
            async with asyncio.timeout(20):
                while True:
                    record = (await client.get(url)).json()
                    assert record["status"] not in ("failed", "interrupted", "succeeded")
                    if record["recovery_required"]:
                        break
                    await asyncio.sleep(0.02)
        assert record["status"] == "publishing" and record["run_id"] is None
        blocked = await client.post(SUBMIT_URL, json=payload, headers=next_headers)
        assert blocked.status_code == 503
        assert blocked.json()["error"]["code"] == "BACKTEST_TASK_RECOVERY_REQUIRED"
        assert "retry" not in store.load_state().submissions
        path, raw = next(iter(original.items()))
        path.write_bytes(raw)
        assert (await client.get(url)).json()["recovery_required"]
        replay = await client.post(SUBMIT_URL, json=payload, headers=first_headers)
        assert replay.status_code == 200 and replay.json()["recovery_required"]
        second = await client.post(SUBMIT_URL, json=payload, headers=next_headers)
        assert second.status_code == 202
        restored = (await client.get(url)).json()
        assert restored["status"] == "succeeded"
        assert restored["run_id"] == json.loads(raw)["run_id"]
        assert (await _poll_terminal(client, second.json()["task_id"]))["status"] == "succeeded"
        assert path.read_bytes() == raw
        assert len(list(root.glob("*/manifest.json"))) == 2


async def test_corrupt_request_blocks_task_reads_and_writes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R04：历史请求损坏后，列表、详情、取消、重放与新提交一致拒绝。"""
    handles: list[TaskExecutionHandle] = []
    async with _admission_client(tmp_path, monkeypatch, tmp_path, executor=handles.append) as (
        client,
        _,
    ):
        headers = {HEADER: "first"}
        response = await client.post(SUBMIT_URL, json=_sample_a(), headers=headers)
        assert response.status_code == 202
        task_id = response.json()["task_id"]
        url = f"{SUBMIT_URL}/{task_id}"
        assert (await client.post(f"{url}/cancel")).status_code == 200
        path = handles[0].store.state_path
        state = json.loads(path.read_bytes())
        del state["tasks"][task_id]["request"]["strategy_id"]
        corrupt = json.dumps(state).encode()
        path.write_bytes(corrupt)
        for result in (
            await client.get(SUBMIT_URL),
            await client.get(url),
            await client.post(f"{url}/cancel"),
            await client.post(SUBMIT_URL, json=_sample_a(), headers=headers),
            await client.post(SUBMIT_URL, json=_sample_a(), headers={HEADER: "other"}),
        ):
            assert result.status_code == 503
            assert result.json()["error"]["code"] == "BACKTEST_TASK_STORAGE_UNAVAILABLE"
            assert str(tmp_path) not in result.text
        assert path.read_bytes() == corrupt
        assert len(handles) == 1


@pytest.mark.parametrize("operation", ["list", "detail", "submit", "cancel"])
async def test_slow_task_io_does_not_block_other_routes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
) -> None:
    """R06：任务接口持锁读盘未返回时，策略目录仍可响应。"""
    entered = asyncio.Event()
    resume = threading.Event()
    loop = asyncio.get_running_loop()
    real_load = BacktestTaskStore.load_state_locked

    def blocked(store: BacktestTaskStore) -> Any:
        loop.call_soon_threadsafe(entered.set)
        assert resume.wait(10)
        return real_load(store)

    handles: list[TaskExecutionHandle] = []
    async with _admission_client(tmp_path, monkeypatch, tmp_path, executor=handles.append) as (
        client,
        _,
    ):
        url = SUBMIT_URL
        if operation in ("cancel", "detail"):
            first = await client.post(SUBMIT_URL, json=_sample_a(), headers={HEADER: "first"})
            assert first.status_code == 202
            url = first.headers["Location"]
        monkeypatch.setattr(BacktestTaskStore, "load_state_locked", blocked)
        if operation == "submit":
            request = client.post(url, json=_sample_a(), headers={HEADER: "submit"})
        elif operation == "cancel":
            request = client.post(f"{url}/cancel")
        else:
            request = client.get(url)
        pending = asyncio.create_task(request)
        try:
            async with asyncio.timeout(5):
                await entered.wait()
                assert (await client.get("/api/v1/backtest-strategies")).status_code == 200
                assert not pending.done()
        finally:
            resume.set()
            assert (await pending).status_code == (202 if operation == "submit" else 200)
    if operation == "list":
        assert not list(tmp_path.glob(".backtest-tasks*"))


async def test_decimal_roundtrip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """R07：规范输出可重放、可复跑，且不舍入。"""
    raw = "1." + "2" * 35 + "e-100"
    async with _workflow_app(tmp_path, monkeypatch) as (app, _, _), _client(app) as client:
        first = await client.post(
            SUBMIT_URL, json=_sample_a(fee_per_unit=raw), headers={HEADER: "a"}
        )
        assert first.status_code == 202
        record = await _poll_terminal(client, first.json()["task_id"])
        assert record["status"] == "succeeded"
        copied = record["request"]
        assert len(copied["fee_per_unit"]) == 137
        assert Decimal(copied["fee_per_unit"]) == Decimal(raw)
        same = await client.post(SUBMIT_URL, json=copied, headers={HEADER: "a"})
        assert same.status_code == 200 and same.json()["task_id"] == record["task_id"]
        second = await client.post(SUBMIT_URL, json=copied, headers={HEADER: "b"})
        assert second.status_code == 202
        assert (await _poll_terminal(client, second.json()["task_id"]))["status"] == "succeeded"


@pytest.mark.parametrize("bad", ["1e-101", "1e101", "0." + "1" * 129, "0" * 129])
def test_decimal_limits(bad: str) -> None:
    with pytest.raises(ValidationFailedError):
        _prepared("bad", _sample_a(fee_per_unit=bad))
