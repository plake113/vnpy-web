"""回测任务正常停服验收测试（issue #134，BT21）。

通过真实应用生命周期下的 HTTP 客户端分别验证：

- 任务停在 ``accepted``（未启动）时停服：按取消规则收尾为 ``cancelled``
  （``started_at`` 为空、``finished_at`` 有值、无结果、无错误），迟到启动回调
  不再改写终态；
- 任务处于 ``running``（计算中）时停服：受理取消为 ``cancel_requested``，工作
  单元在检查点安全停止为 ``cancelled``，保留最后阶段与进度、不产生可见结果；
- 任务已进入 ``publishing`` 时停服：不取消，等待发布核对完成并记为 ``succeeded``，
  已发布六类产物逐字节不变；
- 停服开始后立即停止受理新任务（新键返回 ``503 BACKTEST_TASK_STORAGE_UNAVAILABLE``
  且不写状态、不占名额；原键只读重放仍返回原任务），退出后数据库引擎、行情读取
  资源、后台执行器与执行名额均释放；
- 重新启动后能读回原终态，并可提交下一次研究正常完成。
"""

from __future__ import annotations

import asyncio
import hashlib
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

import app.main as main_module
from app.api.deps import get_db, get_market_store
from app.core.config import get_settings
from app.main import create_app, lifespan
from app.services.backtest import run as run_module
from app.services.backtest import task_execution as task_execution_module
from app.services.backtest.package import ARTIFACT_FILENAMES
from app.services.backtest.task_service import (
    BACKTEST_TASK_STORAGE_UNAVAILABLE,
    BacktestTaskService,
    process_owned_task_ids,
)
from app.services.backtest.task_store import (
    TASK_STATE_FILENAME,
    BacktestTaskStore,
)
from app.services.market_store import MarketStore
from tests.test_backtest_tasks_workflow_api import (
    HEADER,
    RESULTS_URL,
    SUBMIT_URL,
    _client,
    _poll_terminal,
    _read_state,
    _sample_a,
    _visible_entries,
)
from tests.test_cli_backtest import seed_database
from tests.test_cli_backtest_p0_acceptance import write_parent_spec_market

SESSION_PAUSE_COMPLETED = 12


class _Gate:
    """在受控执行检查点暂停后台线程，等待测试放行。"""

    def __init__(self) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()

    def pause(self) -> None:
        self.entered.set()
        if not self.release.wait(20):
            raise RuntimeError("等待测试释放停服检查点超时")


class _Lifecycle:
    """可显式在测试中途触发停服的 lifespan 包装。"""

    def __init__(self, application: Any) -> None:
        self.application = application
        self._cm = lifespan(application)
        self._exit_task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        await self._cm.__aenter__()

    def begin_shutdown(self) -> asyncio.Task[None]:
        if self._exit_task is not None:
            raise AssertionError("停服已开始")
        self._exit_task = asyncio.create_task(
            self._cm.__aexit__(None, None, None)
        )
        return self._exit_task

    async def close(self) -> None:
        if self._exit_task is not None:
            await self._exit_task
        else:
            await self._cm.__aexit__(None, None, None)


class _ResourceTracker:
    """记录后台任务创建的数据库引擎、行情库与生命周期释放调用。"""

    def __init__(self) -> None:
        self.market_stores: list[MarketStore] = []
        self.closed_market_stores: list[MarketStore] = []
        self.engines_created: list[Any] = []
        self.engines_disposed: list[Any] = []
        self.app_engine_disposals = 0

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        tracker = self

        class TrackingMarketStore(MarketStore):
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                super().__init__(*args, **kwargs)
                tracker.market_stores.append(self)

            def close(self) -> None:
                tracker.closed_market_stores.append(self)
                super().close()

        monkeypatch.setattr(task_execution_module, "MarketStore", TrackingMarketStore)
        real_create_engine = task_execution_module.create_async_engine

        def tracking_create_engine(*args: Any, **kwargs: Any) -> Any:
            engine = real_create_engine(*args, **kwargs)
            tracker.engines_created.append(engine)
            return engine

        monkeypatch.setattr(
            task_execution_module,
            "create_async_engine",
            tracking_create_engine,
        )
        real_dispose_engine = main_module.dispose_engine

        async def tracking_dispose_engine() -> None:
            tracker.app_engine_disposals += 1
            await real_dispose_engine()

        monkeypatch.setattr(main_module, "dispose_engine", tracking_dispose_engine)
        real_dispose = AsyncEngine.dispose

        async def tracking_dispose(
            engine_self: Any,
            *args: Any,
            **kwargs: Any,
        ) -> None:
            tracker.engines_disposed.append(engine_self)
            await real_dispose(engine_self, *args, **kwargs)

        monkeypatch.setattr(AsyncEngine, "dispose", tracking_dispose)

    def assert_market_stores_closed(self, *, expected: int | None = None) -> None:
        if expected is not None:
            assert len(self.market_stores) == expected
        assert {id(store) for store in self.market_stores} == {
            id(store) for store in self.closed_market_stores
        }

    def assert_engines_disposed(self) -> None:
        created = {id(engine) for engine in self.engines_created}
        disposed = {id(engine) for engine in self.engines_disposed}
        assert created <= disposed


async def _prepare_environment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Path:
    market_root = tmp_path / "market"
    write_parent_spec_market(market_root)
    database_url = await asyncio.to_thread(seed_database, tmp_path, insert=True)
    result_root = tmp_path / "results"
    result_root.mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("MARKET_ROOT", str(market_root))
    monkeypatch.setenv("BACKTEST_RESULT_ROOT", str(result_root))
    monkeypatch.setenv("BACKTEST_TASKS_ENABLED", "true")
    get_settings.cache_clear()
    return result_root


def _new_app() -> Any:
    get_settings.cache_clear()
    application = create_app()

    async def forbidden_db() -> AsyncIterator[None]:
        raise AssertionError("任务提交与查询请求不应使用请求作用域数据库会话")
        yield  # pragma: no cover

    def forbidden_market_store() -> object:
        raise AssertionError("任务提交与结果查询请求不应使用请求作用域行情库")

    application.dependency_overrides[get_db] = forbidden_db
    application.dependency_overrides[get_market_store] = forbidden_market_store
    return application


async def _wait_until(
    predicate: Callable[[], bool],
    message: str,
    *,
    timeout: float = 10.0,
) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError(message)


async def _wait_status(
    client: AsyncClient,
    task_id: str,
    expected: set[str],
    *,
    timeout: float = 10.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last: Any = None
    while time.monotonic() < deadline:
        response = await client.get(f"{SUBMIT_URL}/{task_id}")
        assert response.status_code == 200
        payload = response.json()
        last = payload
        if payload["status"] in expected:
            return payload
        await asyncio.sleep(0.01)
    raise AssertionError(f"任务未进入 {sorted(expected)}：{last!r}")


def _package_fingerprint(root: Path) -> dict[str, str]:
    snapshot: dict[str, str] = {}
    if not root.is_dir():
        return snapshot
    for entry in sorted(root.iterdir(), key=lambda path: path.name):
        if entry.name.startswith(".") or not entry.is_dir():
            continue
        for path in sorted(entry.rglob("*")):
            if path.is_file():
                relative = path.relative_to(root).as_posix()
                snapshot[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    return snapshot


def _assert_slot_released(result_root: Path) -> None:
    assert process_owned_task_ids(result_root) == ()
    slot = BacktestTaskStore(result_root).try_acquire_execution_slot()
    assert slot is not None
    slot.release()


@pytest.fixture(autouse=True)
def _reset_settings_cache() -> Iterator[None]:
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _assert_executor_released(
    application: Any,
    executor: Any,
    tracker: _ResourceTracker,
    *,
    app_disposals: int,
) -> None:
    assert not hasattr(application.state, "backtest_task_executor")
    assert executor.accepting_submissions is False
    assert executor.is_stopping is True
    assert not any(
        thread.name == "backtest-task-executor" and thread.is_alive()
        for thread in threading.enumerate()
    )
    assert tracker.app_engine_disposals == app_disposals


@pytest.mark.asyncio
async def test_shutdown_cancels_accepted_task_and_restarts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result_root = await _prepare_environment(tmp_path, monkeypatch)
    tracker = _ResourceTracker()
    tracker.install(monkeypatch)
    gate = _Gate()
    real_start_task = BacktestTaskService.start_task

    def paused_start_task(self: BacktestTaskService, task_id: str) -> Any:
        gate.pause()
        return real_start_task(self, task_id)

    monkeypatch.setattr(BacktestTaskService, "start_task", paused_start_task)
    state_path = result_root / TASK_STATE_FILENAME

    life = _Lifecycle(_new_app())
    await life.start()
    executor = life.application.state.backtest_task_executor
    try:
        async with _client(life.application) as client:
            submitted = await client.post(
                SUBMIT_URL,
                json=_sample_a(),
                headers={HEADER: "bt21-accepted"},
            )
            assert submitted.status_code == 202, submitted.text
            accepted = submitted.json()
            task_id = accepted["task_id"]
            assert accepted["status"] == "accepted"
            assert await asyncio.to_thread(gate.entered.wait, 10)

            pending = await client.get(f"{SUBMIT_URL}/{task_id}")
            assert pending.status_code == 200
            assert pending.json()["status"] == "accepted"

            exit_task = life.begin_shutdown()
            cancelled = await _wait_status(client, task_id, {"cancelled"})
            assert cancelled["started_at"] is None
            assert cancelled["finished_at"] is not None
            assert cancelled["stage"] is None
            assert cancelled["run_id"] is None
            assert cancelled["error"] is None
            assert cancelled["can_cancel"] is False
            assert not exit_task.done()

            state_cancelled = state_path.read_bytes()
            replay = await client.post(
                SUBMIT_URL,
                json=_sample_a(),
                headers={HEADER: "bt21-accepted"},
            )
            assert replay.status_code == 200, replay.text
            assert replay.json()["status"] == "cancelled"
            assert state_path.read_bytes() == state_cancelled

            rejected = await client.post(
                SUBMIT_URL,
                json=_sample_a(),
                headers={HEADER: "bt21-accepted-next"},
            )
            assert rejected.status_code == 503, rejected.text
            assert (
                rejected.json()["error"]["code"]
                == BACKTEST_TASK_STORAGE_UNAVAILABLE
            )
            assert state_path.read_bytes() == state_cancelled
            assert len(_read_state(result_root)["tasks"]) == 1
            assert _visible_entries(result_root) == []

            gate.release.set()
            await asyncio.wait_for(exit_task, 10)
            assert state_path.read_bytes() == state_cancelled
    finally:
        gate.release.set()
        await life.close()

    assert _visible_entries(result_root) == []
    assert _read_state(result_root)["active_task_id"] is None
    assert _read_state(result_root)["tasks"][task_id]["status"] == "cancelled"
    tracker.assert_market_stores_closed(expected=0)
    tracker.assert_engines_disposed()
    _assert_executor_released(
        life.application,
        executor,
        tracker,
        app_disposals=1,
    )
    _assert_slot_released(result_root)

    restarted = _Lifecycle(_new_app())
    await restarted.start()
    restarted_executor = restarted.application.state.backtest_task_executor
    try:
        async with _client(restarted.application) as client:
            detail = await client.get(f"{SUBMIT_URL}/{task_id}")
            assert detail.status_code == 200
            assert detail.json()["status"] == "cancelled"
            assert detail.json()["started_at"] is None
            assert detail.json()["finished_at"] is not None
            assert detail.json()["run_id"] is None

            next_submit = await client.post(
                SUBMIT_URL,
                json=_sample_a(),
                headers={HEADER: "bt21-accepted-next"},
            )
            assert next_submit.status_code == 202, next_submit.text
            next_id = next_submit.json()["task_id"]
            terminal = await _poll_terminal(client, next_id)
            assert terminal["status"] == "succeeded"
            assert terminal["run_id"]
            assert len(_visible_entries(result_root)) == 1
    finally:
        await restarted.close()

    tracker.assert_market_stores_closed(expected=1)
    tracker.assert_engines_disposed()
    _assert_executor_released(
        restarted.application,
        restarted_executor,
        tracker,
        app_disposals=2,
    )
    _assert_slot_released(result_root)


@pytest.mark.asyncio
async def test_shutdown_reconciles_accepted_task_from_injected_executor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result_root = await _prepare_environment(tmp_path, monkeypatch)
    captured: list[Any] = []
    life = _Lifecycle(_new_app())
    life.application.state.backtest_task_executor = captured.append
    await life.start()
    try:
        async with _client(life.application) as client:
            submitted = await client.post(
                SUBMIT_URL,
                json=_sample_a(),
                headers={HEADER: "bt21-injected"},
            )
            assert submitted.status_code == 202, submitted.text
            task_id = submitted.json()["task_id"]
            assert submitted.json()["status"] == "accepted"
            assert len(captured) == 1
            assert captured[0].record.task_id == task_id

            exit_task = life.begin_shutdown()
            await asyncio.wait_for(exit_task, 10)
            assert not hasattr(life.application.state, "backtest_task_executor")

            detail = await client.get(f"{SUBMIT_URL}/{task_id}")
            assert detail.status_code == 200
            cancelled = detail.json()
            assert cancelled["status"] == "cancelled"
            assert cancelled["started_at"] is None
            assert cancelled["finished_at"] is not None
            assert cancelled["stage"] is None
            assert cancelled["run_id"] is None
            assert cancelled["error"] is None
            assert captured[0].slot.released is True
            assert _visible_entries(result_root) == []
    finally:
        await life.close()

    assert _read_state(result_root)["active_task_id"] is None
    _assert_slot_released(result_root)


@pytest.mark.asyncio
async def test_shutdown_cancels_running_task_at_checkpoint_and_restarts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result_root = await _prepare_environment(tmp_path, monkeypatch)
    tracker = _ResourceTracker()
    tracker.install(monkeypatch)
    gate = _Gate()
    real_run = run_module.run_backtest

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
    state_path = result_root / TASK_STATE_FILENAME

    life = _Lifecycle(_new_app())
    await life.start()
    executor = life.application.state.backtest_task_executor
    try:
        async with _client(life.application) as client:
            submitted = await client.post(
                SUBMIT_URL,
                json=_sample_a(),
                headers={HEADER: "bt21-running"},
            )
            assert submitted.status_code == 202, submitted.text
            task_id = submitted.json()["task_id"]
            assert await asyncio.to_thread(gate.entered.wait, 10)

            running = await client.get(f"{SUBMIT_URL}/{task_id}")
            assert running.status_code == 200
            running_body = running.json()
            assert running_body["status"] == "running"
            assert running_body["stage"] == "simulating"
            assert running_body["progress"] == {
                "completed_sessions": SESSION_PAUSE_COMPLETED,
                "total_sessions": 24,
            }

            exit_task = life.begin_shutdown()
            requested = await _wait_status(client, task_id, {"cancel_requested"})
            assert requested["stage"] == "simulating"
            assert requested["progress"] == {
                "completed_sessions": SESSION_PAUSE_COMPLETED,
                "total_sessions": 24,
            }
            assert not exit_task.done()

            state_requested = state_path.read_bytes()
            rejected = await client.post(
                SUBMIT_URL,
                json=_sample_a(),
                headers={HEADER: "bt21-running-next"},
            )
            assert rejected.status_code == 503, rejected.text
            assert (
                rejected.json()["error"]["code"]
                == BACKTEST_TASK_STORAGE_UNAVAILABLE
            )
            assert state_path.read_bytes() == state_requested
            assert len(_read_state(result_root)["tasks"]) == 1

            gate.release.set()
            await asyncio.wait_for(exit_task, 10)

            detail = await client.get(f"{SUBMIT_URL}/{task_id}")
            assert detail.status_code == 200
            cancelled = detail.json()
            assert cancelled["status"] == "cancelled"
            assert cancelled["stage"] == "simulating"
            assert cancelled["progress"] == {
                "completed_sessions": SESSION_PAUSE_COMPLETED,
                "total_sessions": 24,
            }
            assert cancelled["started_at"] is not None
            assert cancelled["finished_at"] is not None
            assert cancelled["run_id"] is None
            assert cancelled["error"] is None
            assert cancelled["can_cancel"] is False
            assert _visible_entries(result_root) == []
    finally:
        gate.release.set()
        await life.close()

    assert _read_state(result_root)["active_task_id"] is None
    tracker.assert_market_stores_closed(expected=1)
    tracker.assert_engines_disposed()
    _assert_executor_released(
        life.application,
        executor,
        tracker,
        app_disposals=1,
    )
    _assert_slot_released(result_root)

    restarted = _Lifecycle(_new_app())
    await restarted.start()
    restarted_executor = restarted.application.state.backtest_task_executor
    try:
        async with _client(restarted.application) as client:
            detail = await client.get(f"{SUBMIT_URL}/{task_id}")
            assert detail.status_code == 200
            assert detail.json()["status"] == "cancelled"

            next_submit = await client.post(
                SUBMIT_URL,
                json=_sample_a(),
                headers={HEADER: "bt21-running-next"},
            )
            assert next_submit.status_code == 202, next_submit.text
            next_id = next_submit.json()["task_id"]
            terminal = await _poll_terminal(client, next_id)
            assert terminal["status"] == "succeeded"
            assert terminal["run_id"]
            assert len(_visible_entries(result_root)) == 1
    finally:
        await restarted.close()

    tracker.assert_market_stores_closed(expected=2)
    tracker.assert_engines_disposed()
    _assert_executor_released(
        restarted.application,
        restarted_executor,
        tracker,
        app_disposals=2,
    )
    _assert_slot_released(result_root)


@pytest.mark.asyncio
async def test_shutdown_waits_for_publishing_task_and_preserves_package(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result_root = await _prepare_environment(tmp_path, monkeypatch)
    tracker = _ResourceTracker()
    tracker.install(monkeypatch)
    gate = _Gate()
    real_verify = task_execution_module.verify_published_package

    def gated_verify(root: Any, intent: Any) -> Any:
        gate.pause()
        return real_verify(root, intent)

    monkeypatch.setattr(
        task_execution_module,
        "verify_published_package",
        gated_verify,
    )

    life = _Lifecycle(_new_app())
    await life.start()
    executor = life.application.state.backtest_task_executor
    try:
        async with _client(life.application) as client:
            submitted = await client.post(
                SUBMIT_URL,
                json=_sample_a(),
                headers={HEADER: "bt21-publishing"},
            )
            assert submitted.status_code == 202, submitted.text
            task_id = submitted.json()["task_id"]
            assert await asyncio.to_thread(gate.entered.wait, 10)

            publishing = await client.get(f"{SUBMIT_URL}/{task_id}")
            assert publishing.status_code == 200
            publishing_body = publishing.json()
            assert publishing_body["status"] == "publishing"
            assert publishing_body["stage"] == "publishing"
            assert publishing_body["run_id"] is None
            assert publishing_body["progress"] == {
                "completed_sessions": 24,
                "total_sessions": 24,
            }
            visible = _visible_entries(result_root)
            assert len(visible) == 1
            package_dir = result_root / visible[0]
            assert sorted(path.name for path in package_dir.iterdir()) == sorted(
                ARTIFACT_FILENAMES
            )
            fingerprint = _package_fingerprint(result_root)
            assert len(fingerprint) == len(ARTIFACT_FILENAMES)
            state_publishing = state_path_bytes(result_root)

            exit_task = life.begin_shutdown()
            await _wait_until(
                lambda: not executor.accepting_submissions,
                "停服未停止受理新任务",
            )
            assert not exit_task.done()

            rejected = await client.post(
                SUBMIT_URL,
                json=_sample_a(),
                headers={HEADER: "bt21-publishing-next"},
            )
            assert rejected.status_code == 503, rejected.text
            assert (
                rejected.json()["error"]["code"]
                == BACKTEST_TASK_STORAGE_UNAVAILABLE
            )
            assert state_path_bytes(result_root) == state_publishing
            assert len(_read_state(result_root)["tasks"]) == 1
            assert not exit_task.done()

            gate.release.set()
            await asyncio.wait_for(exit_task, 10)

            detail = await client.get(f"{SUBMIT_URL}/{task_id}")
            assert detail.status_code == 200
            succeeded = detail.json()
            assert succeeded["status"] == "succeeded"
            assert succeeded["stage"] == "publishing"
            assert succeeded["run_id"]
            assert succeeded["error"] is None
            assert succeeded["recovery_required"] is False
            assert succeeded["finished_at"] is not None
            assert succeeded["progress"] == {
                "completed_sessions": 24,
                "total_sessions": 24,
            }
            run_id = succeeded["run_id"]
            assert _package_fingerprint(result_root) == fingerprint
            assert len(_visible_entries(result_root)) == 1
    finally:
        gate.release.set()
        await life.close()

    assert _read_state(result_root)["active_task_id"] is None
    tracker.assert_market_stores_closed(expected=1)
    tracker.assert_engines_disposed()
    _assert_executor_released(
        life.application,
        executor,
        tracker,
        app_disposals=1,
    )
    _assert_slot_released(result_root)

    restarted = _Lifecycle(_new_app())
    await restarted.start()
    restarted_executor = restarted.application.state.backtest_task_executor
    try:
        async with _client(restarted.application) as client:
            detail = await client.get(f"{SUBMIT_URL}/{task_id}")
            assert detail.status_code == 200
            assert detail.json()["status"] == "succeeded"
            assert detail.json()["run_id"] == run_id
            result_detail = await client.get(f"{RESULTS_URL}/{run_id}")
            assert result_detail.status_code == 200
            assert result_detail.json()["run_id"] == run_id
            assert _package_fingerprint(result_root) == fingerprint

            next_submit = await client.post(
                SUBMIT_URL,
                json=_sample_a(),
                headers={HEADER: "bt21-publishing-next"},
            )
            assert next_submit.status_code == 202, next_submit.text
            next_id = next_submit.json()["task_id"]
            terminal = await _poll_terminal(client, next_id)
            assert terminal["status"] == "succeeded"
            assert terminal["run_id"]
            assert terminal["run_id"] != run_id
            assert len(_visible_entries(result_root)) == 2
            restarted_fingerprint = _package_fingerprint(result_root)
            assert all(
                restarted_fingerprint.get(key) == value
                for key, value in fingerprint.items()
            )
    finally:
        await restarted.close()

    tracker.assert_market_stores_closed(expected=2)
    tracker.assert_engines_disposed()
    _assert_executor_released(
        restarted.application,
        restarted_executor,
        tracker,
        app_disposals=2,
    )
    _assert_slot_released(result_root)


def state_path_bytes(result_root: Path) -> bytes:
    return (result_root / TASK_STATE_FILENAME).read_bytes()
