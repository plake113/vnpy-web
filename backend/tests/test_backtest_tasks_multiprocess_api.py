"""回测任务跨进程争用与名额一致性验收测试（issue #125，BT12）。

通过两个独立进程各自启动真实应用生命周期与 HTTP 客户端，共享同一临时结果根，
用同步屏障同时提交，只凭公开 HTTP 接口与可见结果验证：

- 同键同参并发提交只有一个 ``202``、另一个 ``200``，两者指向同一任务；
- 任务活动期间，同键同参重放返回 ``200``（重放优先于忙），同键异参返回
  ``409 BACKTEST_IDEMPOTENCY_CONFLICT``，异键返回 ``409 BACKTEST_TASK_BUSY`` 且
  带 ``error.details.active_task_id``；
- 计算期间另一进程能读取任务与阶段；释放后两进程都观察到同一 ``succeeded``
  终态、进度与运行标识，最终只有一个任务记录和一份结果包；
- 同一物理结果根的等价路径（真实目录与目录符号链接）共享状态文件、执行名额与
  跨进程判定结果。
"""

from __future__ import annotations

import asyncio
import json
import multiprocessing
import os
import tempfile
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.deps import get_db, get_market_store
from app.core.config import get_settings
from app.main import create_app, lifespan
from app.services.backtest import task_execution as task_execution_module
from app.services.backtest.package import ARTIFACT_FILENAMES
from app.services.backtest.task_service import (
    BACKTEST_IDEMPOTENCY_CONFLICT,
    BACKTEST_TASK_BUSY,
    BacktestTaskService,
    TaskExecutionHandle,
    TaskSubmissionOutcome,
)
from app.services.backtest.task_store import (
    TASK_STATE_FILENAME,
    BacktestTaskProgress,
    BacktestTaskPublishIntent,
    BacktestTaskRecord,
    BacktestTaskState,
    BacktestTaskStore,
    TaskStatus,
)
from tests.test_backtest_tasks_admission import _normalized, _prepared
from tests.test_backtest_tasks_workflow_api import _sample_a
from tests.test_cli_backtest import seed_database
from tests.test_cli_backtest_p0_acceptance import write_parent_spec_market

SUBMIT_URL = "/api/v1/backtest-tasks"
RESULTS_URL = "/api/v1/backtests"
HEADER = "Idempotency-Key"
TERMINAL = {"succeeded", "failed", "cancelled", "interrupted"}


def _sample_b() -> dict[str, Any]:
    payload = _sample_a()
    payload["strategy_parameters"] = {"fast_period": 10, "slow_period": 20}
    return payload


def _configure_worker_environment(spec: dict[str, Any]) -> None:
    os.chdir(spec["workdir"])
    os.environ["DATABASE_URL"] = spec["database_url"]
    os.environ["MARKET_ROOT"] = spec["market_root"]
    os.environ["BACKTEST_RESULT_ROOT"] = spec["result_root"]
    os.environ["BACKTEST_TASKS_ENABLED"] = "true"
    get_settings.cache_clear()


async def _poll_terminal(
    client: AsyncClient,
    task_id: str,
    *,
    timeout: float = 30.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        response = await client.get(f"{SUBMIT_URL}/{task_id}")
        assert response.status_code == 200
        payload = response.json()
        assert isinstance(payload, dict)
        last = payload
        if payload["status"] in TERMINAL:
            return payload
        await asyncio.sleep(0.02)
    raise AssertionError(f"任务未在超时内进入终态：{last!r}")


async def _worker_async(
    spec: dict[str, Any],
    application: Any,
    start_barrier: Any,
    phase_barrier: Any,
    computing: Any,
    release: Any,
    outputs: Any,
) -> None:
    async def forbidden_db() -> AsyncIterator[None]:
        raise AssertionError("任务受理、查询与跨进程观察不应访问请求级数据库")
        yield  # pragma: no cover

    def forbidden_market_store() -> object:
        raise AssertionError("任务受理、查询与跨进程观察不应访问请求级行情库")

    application.dependency_overrides[get_db] = forbidden_db
    application.dependency_overrides[get_market_store] = forbidden_market_store

    async with lifespan(application), AsyncClient(
        transport=ASGITransport(app=application),
        base_url="http://testserver",
    ) as client:
        start_barrier.wait(timeout=60)
        submitted = await client.post(
            SUBMIT_URL,
            json=spec["submit_payload"],
            headers={HEADER: spec["submit_key"]},
        )
        submit_payload = submitted.json()
        task_id = submit_payload.get("task_id")
        submit_view = {
            "status": submitted.status_code,
            "body": submit_payload,
            "location": submitted.headers.get("location"),
        }
        if not isinstance(task_id, str) or not task_id:
            outputs[spec["worker_id"]] = {"submit": submit_view}
            release.set()
            return

        if not computing.wait(60):
            raise AssertionError("任务未进入计算检查点")

        active = await client.get(f"{SUBMIT_URL}/{task_id}")
        active_replay = await client.post(
            SUBMIT_URL,
            json=spec["submit_payload"],
            headers={HEADER: spec["submit_key"]},
        )
        second = await client.post(
            SUBMIT_URL,
            json=spec["action_payload"],
            headers={HEADER: spec["action_key"]},
        )

        phase_barrier.wait(timeout=60)
        release.set()

        terminal = await _poll_terminal(client, task_id)
        listing = await client.get(RESULTS_URL, params={"page": 1, "page_size": 20})
        terminal_replay = await client.post(
            SUBMIT_URL,
            json=spec["submit_payload"],
            headers={HEADER: spec["submit_key"]},
        )
        outputs[spec["worker_id"]] = {
            "submit": submit_view,
            "active": {
                "status": active.status_code,
                "body": active.json(),
            },
            "active_replay": {
                "status": active_replay.status_code,
                "body": active_replay.json(),
            },
            "action": {
                "label": spec["action_label"],
                "status": second.status_code,
                "body": second.json(),
            },
            "terminal": terminal,
            "listing": {
                "status": listing.status_code,
                "body": listing.json(),
            },
            "terminal_replay": {
                "status": terminal_replay.status_code,
                "body": terminal_replay.json(),
            },
        }


def _worker_entry(
    spec: dict[str, Any],
    start_barrier: Any,
    phase_barrier: Any,
    computing: Any,
    release: Any,
    outputs: Any,
) -> None:
    try:
        # R01：同一结果根的各进程使用不同临时目录，不能借此获得第二把锁。
        tmp = Path(spec["workdir"]) / f"tmp-{spec['worker_id']}"
        tmp.mkdir(exist_ok=True)
        for key in ("TMPDIR", "TMP", "TEMP"):
            os.environ[key] = str(tmp)
        tempfile.tempdir = None
        assert Path(tempfile.gettempdir()).samefile(tmp)
        _configure_worker_environment(spec)
        real_prepare = task_execution_module.prepare_single_backtest

        def blocking_prepare(*args: Any, **kwargs: Any) -> Any:
            computing.set()
            if not release.wait(60):
                raise RuntimeError("等待测试释放计算阻塞超时")
            return real_prepare(*args, **kwargs)

        task_execution_module.prepare_single_backtest = blocking_prepare
        application = create_app()
        asyncio.run(
            _worker_async(
                spec,
                application,
                start_barrier,
                phase_barrier,
                computing,
                release,
                outputs,
            )
        )
    except BaseException as exc:  # noqa: BLE001 - 把子进程失败回传给父进程断言
        outputs[spec["worker_id"]] = {
            "error": f"{type(exc).__name__}: {exc}",
        }
        raise


def _run_workers(
    specs: list[dict[str, Any]],
) -> dict[int, dict[str, Any]]:
    context = multiprocessing.get_context("spawn")
    with context.Manager() as manager:
        start_barrier = manager.Barrier(len(specs))
        phase_barrier = manager.Barrier(len(specs))
        computing = manager.Event()
        release = manager.Event()
        outputs = manager.dict()
        processes = [
            context.Process(
                target=_worker_entry,
                args=(
                    spec,
                    start_barrier,
                    phase_barrier,
                    computing,
                    release,
                    outputs,
                ),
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
                    raise AssertionError("跨进程验收子进程未在超时内结束")
                assert process.exitcode == 0, (
                    f"跨进程验收子进程失败 exitcode={process.exitcode}"
                )
        finally:
            for process in processes:
                if process.is_alive():
                    process.terminate()
                    process.join(timeout=10)
        return {
            worker_id: outputs.get(worker_id)
            for worker_id in range(len(specs))
        }


def _prepare_workspace(tmp_path: Path) -> tuple[Path, str, Path]:
    market_root = tmp_path / "market"
    write_parent_spec_market(market_root)
    database_url = seed_database(tmp_path)
    result_root = tmp_path / "results"
    result_root.mkdir()
    return market_root, database_url, result_root


def _base_specs(
    tmp_path: Path,
    market_root: Path,
    database_url: str,
    roots: list[Path],
    *,
    submit_key: str,
) -> list[dict[str, Any]]:
    conflict_spec = {
        "worker_id": 0,
        "workdir": str(tmp_path),
        "database_url": database_url,
        "market_root": str(market_root),
        "result_root": str(roots[0]),
        "submit_payload": _sample_a(),
        "submit_key": submit_key,
        "action_payload": _sample_b(),
        "action_key": submit_key,
        "action_label": "conflict",
    }
    busy_spec = {
        "worker_id": 1,
        "workdir": str(tmp_path),
        "database_url": database_url,
        "market_root": str(market_root),
        "result_root": str(roots[1]),
        "submit_payload": _sample_a(),
        "submit_key": submit_key,
        "action_payload": _sample_a(),
        "action_key": f"{submit_key}-other",
        "action_label": "busy",
    }
    return [conflict_spec, busy_spec]


def _assert_cross_process_outcome(
    outputs: dict[int, dict[str, Any]],
    result_root: Path,
    *,
    submit_key: str,
) -> str:
    for output in outputs.values():
        assert isinstance(output, dict)
        assert "error" not in output, output.get("error")

    first, second = outputs[0], outputs[1]
    submits = [first["submit"], second["submit"]]
    assert sorted(item["status"] for item in submits) == [200, 202]
    task_ids = {item["body"]["task_id"] for item in submits}
    assert len(task_ids) == 1
    task_id = task_ids.pop()
    for item in submits:
        assert item["location"] == f"/api/v1/backtest-tasks/{task_id}"

    for output in (first, second):
        active = output["active"]
        assert active["status"] == 200
        active_body = active["body"]
        assert active_body["task_id"] == task_id
        assert active_body["status"] == "running"
        assert active_body["stage"] == "preparing"
        assert active_body["run_id"] is None

        active_replay = output["active_replay"]
        assert active_replay["status"] == 200
        assert active_replay["body"]["task_id"] == task_id

    conflict = first["action"]
    assert conflict["label"] == "conflict"
    assert conflict["status"] == 409
    assert conflict["body"]["error"]["code"] == BACKTEST_IDEMPOTENCY_CONFLICT

    busy = second["action"]
    assert busy["label"] == "busy"
    assert busy["status"] == 409
    assert busy["body"]["error"]["code"] == BACKTEST_TASK_BUSY
    assert busy["body"]["error"]["details"] == {"active_task_id": task_id}

    run_ids: set[str] = set()
    for output in (first, second):
        terminal = output["terminal"]
        assert terminal["status"] == "succeeded"
        assert terminal["stage"] == "publishing"
        assert terminal["progress"] == {
            "completed_sessions": 24,
            "total_sessions": 24,
        }
        assert terminal["run_id"]
        assert terminal["finished_at"] is not None
        run_ids.add(terminal["run_id"])
    assert len(run_ids) == 1
    run_id = run_ids.pop()

    for output in (first, second):
        listing = output["listing"]
        assert listing["status"] == 200
        assert [item["run_id"] for item in listing["body"]["items"]] == [run_id]
        replay = output["terminal_replay"]
        assert replay["status"] == 200
        assert replay["body"]["task_id"] == task_id

    visible = sorted(
        path.name for path in result_root.iterdir() if not path.name.startswith(".")
    )
    assert len(visible) == 1
    package_dir = result_root / visible[0]
    assert sorted(path.name for path in package_dir.iterdir()) == sorted(
        ARTIFACT_FILENAMES
    )

    state = json.loads(
        (result_root / TASK_STATE_FILENAME).read_text(encoding="utf-8")
    )
    assert set(state["tasks"]) == {task_id}
    assert state["submissions"] == {submit_key: task_id}
    assert state["active_task_id"] is None
    assert state["tasks"][task_id]["status"] == "succeeded"
    assert state["tasks"][task_id]["run_id"] == run_id
    return task_id


def test_two_processes_concurrent_submit_accept_once_and_arbitrate_conflict_busy(
    tmp_path: Path,
) -> None:
    market_root, database_url, result_root = _prepare_workspace(tmp_path)
    specs = _base_specs(
        tmp_path,
        market_root,
        database_url,
        [result_root, result_root],
        submit_key="bt12-race-key",
    )

    outputs = _run_workers(specs)

    _assert_cross_process_outcome(
        outputs,
        result_root,
        submit_key="bt12-race-key",
    )


def _alias(root: Path, *, symlink: bool) -> Path:
    alias = root.parent / "results-alias"
    if not symlink:
        alias.mkdir()
        return alias / ".." / root.name
    try:
        alias.symlink_to(root, target_is_directory=True)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("当前 Windows 用户缺少创建目录符号链接的权限")
        raise
    return alias


@pytest.mark.parametrize("initial", [b"", b"\0"], ids=["empty", "legacy"])
def test_locks_do_not_write_before_acquisition(tmp_path: Path, initial: bytes) -> None:
    """新锁和旧版锁均直接锁定首字节范围，避免两个进程同时初始化空文件。"""
    store = BacktestTaskStore(tmp_path)
    state_path = tmp_path / ".backtest-tasks.state.lock"
    slot_path = tmp_path / ".backtest-tasks.execution.0.lock"
    for path in (state_path, slot_path):
        path.write_bytes(initial)

    with store.state_lock():
        slot = store.try_acquire_execution_slot(store.load_state_locked())
        assert slot is not None
        slot.release()
    assert store.load_state().active_task_id is None
    assert state_path.read_bytes() == initial
    assert slot_path.read_bytes() == initial


@pytest.mark.parametrize("symlink", [False, True], ids=["dotdot", "symlink"])
def test_two_processes_equivalent_result_root_paths_share_state_and_slot(
    tmp_path: Path, symlink: bool,
) -> None:
    market_root, database_url, result_root = _prepare_workspace(tmp_path)
    alias_root = _alias(result_root, symlink=symlink)
    specs = _base_specs(
        tmp_path,
        market_root,
        database_url,
        [result_root, alias_root],
        submit_key="bt12-alias-key",
    )

    outputs = _run_workers(specs)

    _assert_cross_process_outcome(
        outputs,
        result_root,
        submit_key="bt12-alias-key",
    )
    assert sorted(
        path.name for path in alias_root.iterdir() if not path.name.startswith(".")
    ) == sorted(
        path.name for path in result_root.iterdir() if not path.name.startswith(".")
    )


@pytest.mark.parametrize("symlink", [False, True], ids=["dotdot", "symlink"])
def test_equivalent_root_paths_share_execution_slot_and_state_directly(
    tmp_path: Path, symlink: bool,
) -> None:
    real_root = tmp_path / "results"
    real_root.mkdir()
    alias_root = _alias(real_root, symlink=symlink)
    real_store = BacktestTaskStore(real_root)
    alias_store = BacktestTaskStore(alias_root)

    slot = real_store.try_acquire_execution_slot()
    assert slot is not None
    try:
        assert alias_store.try_acquire_execution_slot() is None
    finally:
        slot.release()

    alias_slot = alias_store.try_acquire_execution_slot()
    assert alias_slot is not None
    try:
        assert real_store.try_acquire_execution_slot() is None
    finally:
        alias_slot.release()
    assert real_store.state_path.resolve() == alias_store.state_path.resolve()


def _task_record(
    task_id: str,
    key: str,
    status: TaskStatus,
    *,
    now: datetime,
    publish_intent: BacktestTaskPublishIntent | None = None,
) -> BacktestTaskRecord:
    prepared = _prepared(key)
    terminal = status in {
        TaskStatus.SUCCEEDED,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
        TaskStatus.INTERRUPTED,
    }
    return BacktestTaskRecord(
        task_id=task_id,
        submission_key=key,
        request_id="trace-task-record",
        status=status,
        stage=None,
        request=dict(_normalized(prepared)),
        progress=BacktestTaskProgress(),
        created_at=now,
        updated_at=now,
        finished_at=now if terminal else None,
        publish_intent=publish_intent,
    )


def _publish_intent(run_id: str) -> BacktestTaskPublishIntent:
    return BacktestTaskPublishIntent(
        run_id=run_id,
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


def _inject_second_load(
    store: BacktestTaskStore,
    monkeypatch: pytest.MonkeyPatch,
    second_state: BacktestTaskState,
) -> None:
    original = store.load_state_locked
    calls = 0

    def load_state_locked() -> BacktestTaskState:
        nonlocal calls
        calls += 1
        if calls == 1:
            return original()
        return second_state

    monkeypatch.setattr(store, "load_state_locked", load_state_locked)


def test_post_acquire_recheck_replays_existing_without_overwriting(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """取得名额后复核最新记录：同键同参命中原任务，重放优先于忙且不改写。"""
    root = tmp_path / "results"
    root.mkdir()
    now = datetime.now(UTC)
    existing = _task_record("existing-task", "key-replay", TaskStatus.CANCELLED, now=now)
    stored = BacktestTaskState().with_task(existing, active_task_id=None)
    store = BacktestTaskStore(root)
    store.save_state(stored)
    before = (root / TASK_STATE_FILENAME).read_bytes()

    _inject_second_load(store, monkeypatch, stored)
    captured: list[TaskExecutionHandle] = []
    service = BacktestTaskService(store, lambda handle: captured.append(handle))
    outcome = service.submit(_prepared("key-replay"))
    assert isinstance(outcome, TaskSubmissionOutcome)
    assert outcome.created is False
    assert outcome.record == existing
    assert captured == []
    assert (root / TASK_STATE_FILENAME).read_bytes() == before

    reacquired = store.try_acquire_execution_slot()
    assert reacquired is not None
    reacquired.release()


def test_post_acquire_recheck_recovers_publishing_without_overwriting_history(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """取得名额后复核最新记录：无包的中断发布记为 interrupted，不覆盖原记录。"""
    root = tmp_path / "results"
    root.mkdir()
    now = datetime.now(UTC)
    active = _task_record(
        "active-task",
        "key-active",
        TaskStatus.PUBLISHING,
        now=now,
        publish_intent=_publish_intent("active-run"),
    )
    stored = BacktestTaskState().with_task(active, active_task_id=active.task_id)
    store = BacktestTaskStore(root)
    store.save_state(stored)

    _inject_second_load(store, monkeypatch, stored)
    captured: list[TaskExecutionHandle] = []
    service = BacktestTaskService(store, lambda handle: captured.append(handle))
    outcome = service.submit(_prepared("key-other"))
    assert outcome.created is True
    assert outcome.record.task_id != active.task_id
    assert len(captured) == 1

    state = BacktestTaskStore(root).load_state()
    recovered = state.tasks[active.task_id]
    assert recovered.status is TaskStatus.INTERRUPTED
    assert recovered.submission_key == active.submission_key
    assert recovered.request_id == active.request_id
    assert recovered.request == active.request
    assert recovered.created_at == active.created_at
    assert recovered.stage is active.stage
    assert recovered.publish_intent == active.publish_intent
    assert recovered.run_id is None
    assert recovered.finished_at is not None
    assert recovered.error is not None
    assert recovered.error.code == "BACKTEST_TASK_INTERRUPTED"
    assert state.tasks[outcome.record.task_id].status is TaskStatus.ACCEPTED
    assert state.active_task_id == outcome.record.task_id

    reacquired = store.try_acquire_execution_slot()
    assert reacquired is None
    captured[0].slot.release()


def test_abandoned_active_task_recovered_before_accepting_next_submission(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """取得名额后发现原执行者已退出：收尾旧任务后再受理新任务并复核幂等。"""
    root = tmp_path / "results"
    root.mkdir()
    now = datetime.now(UTC)
    abandoned = _task_record("abandoned-task", "key-abandoned", TaskStatus.RUNNING, now=now)
    stored = BacktestTaskState().with_task(
        abandoned,
        active_task_id=abandoned.task_id,
    )
    store = BacktestTaskStore(root)
    store.save_state(stored)

    _inject_second_load(store, monkeypatch, stored)
    captured: list[TaskExecutionHandle] = []
    service = BacktestTaskService(
        store,
        lambda handle: captured.append(handle),
        clock=lambda: now,
    )
    outcome = service.submit(_prepared("key-next"))
    assert outcome.created is True
    assert outcome.record.task_id != abandoned.task_id
    assert len(captured) == 1

    state = BacktestTaskStore(root).load_state()
    old = state.tasks[abandoned.task_id]
    assert old.status is TaskStatus.INTERRUPTED
    assert old.error is not None
    assert old.error.code == "BACKTEST_TASK_INTERRUPTED"
    assert old.finished_at == now
    assert old.run_id is None
    assert state.tasks[outcome.record.task_id].status is TaskStatus.ACCEPTED
    assert state.active_task_id == outcome.record.task_id

    captured[0].slot.release()
