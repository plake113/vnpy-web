"""回测任务受理边界、持久化与启动失败契约测试（issue #120，BT07）。

覆盖验收标准：

- 在隔离结果根取得唯一执行名额，把任务标识、规范化请求、提交键、创建时间与状态
  一并原子写入隐藏普通状态文件；换一个 store / service 实例能读出同一记录及格式
  版本（``schema`` / ``schema_version``）；结果发现忽略该隐藏文件；
- 用受控执行器分别验证状态写入失败与受理后执行器启动失败：前者不确认受理、
  不留下状态 / 临时文件、不消耗提交键且释放名额；后者任务可查为 ``failed``、
  ``started_at`` 为空、无 ``run_id``、保留稳定错误码，名额可再次使用；
- 重复提交键同配置返回原任务、同键异参返回 ``409 BACKTEST_IDEMPOTENCY_CONFLICT``，
  活动名额被占返回 ``409 BACKTEST_TASK_BUSY`` 且不消费新键；
- HTTP 入口通过应用状态注入受控执行器时返回 ``202`` / ``200`` 与 ``Location``，
  任务详情 ``GET /api/v1/backtest-tasks/{task_id}`` 可查；生产未注入执行器时仍
  返回 ``503 BACKTEST_TASK_STORAGE_UNAVAILABLE``，不开放能接单却不能执行的生产入口。
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api.deps import get_db, get_market_store
from app.core.config import get_settings
from app.core.exceptions import (
    ConflictError,
    NotFoundError,
    ServiceUnavailableError,
)
from app.main import create_app, lifespan
from app.services.backtest.task_service import (
    BACKTEST_IDEMPOTENCY_CONFLICT,
    BACKTEST_TASK_BUSY,
    BACKTEST_TASK_NOT_FOUND,
    BACKTEST_TASK_START_FAILED,
    BacktestTaskService,
    TaskExecutionHandle,
    TaskExecutor,
)
from app.services.backtest.task_store import (
    TASK_STATE_FILENAME,
    TASK_STATE_SCHEMA,
    TASK_STATE_SCHEMA_VERSION,
    BacktestTaskStore,
    TaskStatus,
    TaskStoreError,
)
from app.services.backtest.task_submission import (
    BACKTEST_TASK_STORAGE_UNAVAILABLE,
    IDEMPOTENCY_KEY_HEADER,
    PreparedBacktestTaskSubmission,
    validate_task_submission,
)

SUBMIT_URL = "/api/v1/backtest-tasks"
LIST_URL = "/api/v1/backtests"


def _sample_a(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "strategy_id": "dual-ma-long",
        "strategy_version": "1",
        "strategy_parameters": {"fast_period": 5, "slow_period": 20},
        "instrument_key": "600000.XSHG",
        "start_date": "2024-01-01",
        "end_date": "2024-01-24",
        "initial_capital": "100000",
        "lookback_bars": 21,
        "risk_free_rate_annual": "0",
        "min_trade_unit": 100,
        "price_tick": "0.01",
        "slippage": "0",
        "fee_per_unit": "0",
    }
    payload.update(overrides)
    return payload


def _sample_b() -> dict[str, Any]:
    return _sample_a(
        strategy_parameters={"fast_period": 10, "slow_period": 20},
    )


def _prepared(
    key: str = "task-1",
    payload: dict[str, Any] | None = None,
) -> PreparedBacktestTaskSubmission:
    raw = json.dumps(_sample_a() if payload is None else payload).encode("utf-8")
    return validate_task_submission(raw, key)


def _normalized(prepared: PreparedBacktestTaskSubmission) -> dict[str, Any]:
    return dict(
        prepared.preflight.normalized_request.model_dump(
            mode="json",
            exclude_unset=True,
        )
    )


# 稳定锁属于结果根基础设施；失败时只能留下这两个锁文件。
_LOCKS = [".backtest-tasks.execution.0.lock", ".backtest-tasks.state.lock"]


def _snapshot(root: Path) -> list[tuple[str, bytes | None]]:
    if not root.exists():
        return []
    return sorted(
        (str(path.relative_to(root)), None if path.is_dir() else path.read_bytes())
        for path in root.rglob("*")
    )


def _error(response: Any) -> dict[str, Any]:
    payload = response.json()
    assert isinstance(payload, dict)
    error = payload["error"]
    assert isinstance(error, dict)
    return error


@asynccontextmanager
async def _admission_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    root: Path,
    *,
    executor: TaskExecutor | None = None,
    tasks_enabled: bool = True,
) -> AsyncIterator[tuple[AsyncClient, FastAPI]]:
    """启动真实应用生命周期并注入受控执行器；数据库 / 行情库被访问即失败。"""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(
        "BACKTEST_TASKS_ENABLED", "true" if tasks_enabled else "false"
    )
    monkeypatch.setenv("BACKTEST_RESULT_ROOT", str(root))
    get_settings.cache_clear()

    application = create_app()
    # 显式注入（包括 ``None``）以禁用生产后台执行器，固定受理边界测试的执行时机。
    application.state.backtest_task_executor = executor

    async def _forbidden_db() -> AsyncIterator[None]:
        raise AssertionError("任务受理与查询不应访问数据库")
        yield  # pragma: no cover

    def _forbidden_market_store() -> object:
        raise AssertionError("任务受理与查询不应访问行情库")

    application.dependency_overrides[get_db] = _forbidden_db
    application.dependency_overrides[get_market_store] = _forbidden_market_store

    try:
        async with lifespan(application):
            transport = ASGITransport(app=application)
            async with AsyncClient(
                transport=transport,
                base_url="http://testserver",
            ) as client:
                yield client, application
    finally:
        get_settings.cache_clear()


def test_execution_slot_is_exclusive_per_result_root_until_released(
    tmp_path: Path,
) -> None:
    root_a = tmp_path / "results-a"
    root_b = tmp_path / "results-b"
    root_a.mkdir()
    root_b.mkdir()
    store_a = BacktestTaskStore(root_a)
    store_a_again = BacktestTaskStore(root_a)
    store_b = BacktestTaskStore(root_b)

    first = store_a.try_acquire_execution_slot()
    assert first is not None
    assert store_a_again.try_acquire_execution_slot() is None
    other_root_slot = store_b.try_acquire_execution_slot()
    assert other_root_slot is not None
    other_root_slot.release()
    assert store_a.try_acquire_execution_slot() is None

    first.release()
    first.release()
    reacquired = store_a_again.try_acquire_execution_slot()
    assert reacquired is not None
    reacquired.release()


def test_accept_persists_task_record_and_new_instance_reads_same_state(
    tmp_path: Path,
) -> None:
    root = tmp_path / "results"
    root.mkdir()
    captured: list[TaskExecutionHandle] = []

    def executor(handle: TaskExecutionHandle) -> None:
        captured.append(handle)

    service = BacktestTaskService(BacktestTaskStore(root), executor)
    prepared = _prepared("key-accept")
    outcome = service.submit(prepared)

    assert outcome.created is True
    record = outcome.record
    assert record.task_id
    assert record.submission_key == "key-accept"
    assert record.status is TaskStatus.ACCEPTED
    assert record.stage is None
    assert dict(record.request) == _normalized(prepared)
    assert record.progress.completed_sessions == 0
    assert record.progress.total_sessions is None
    assert record.can_cancel is True
    assert record.recovery_required is False
    assert record.run_id is None
    assert record.error is None
    assert record.created_at.tzinfo is not None
    assert record.created_at.utcoffset().total_seconds() == 0  # type: ignore[union-attr]
    assert record.updated_at == record.created_at
    assert record.started_at is None
    assert record.finished_at is None
    assert len(captured) == 1
    assert captured[0].record == record

    state_path = root / TASK_STATE_FILENAME
    assert state_path.name.startswith(".")
    assert state_path.is_file()
    payload = json.loads(state_path.read_text(encoding="utf-8"))
    assert payload["schema"] == TASK_STATE_SCHEMA
    assert payload["schema_version"] == TASK_STATE_SCHEMA_VERSION
    assert payload["active_task_id"] == record.task_id
    assert payload["submissions"] == {"key-accept": record.task_id}
    stored = payload["tasks"][record.task_id]
    assert stored["task_id"] == record.task_id
    assert stored["submission_key"] == "key-accept"
    assert stored["request"] == _normalized(prepared)
    assert stored["created_at"] == record.created_at.isoformat()
    assert stored["status"] == "accepted"
    assert stored["run_id"] is None

    fresh_store = BacktestTaskStore(root)
    state = fresh_store.load_state()
    assert state.schema == TASK_STATE_SCHEMA
    assert state.schema_version == TASK_STATE_SCHEMA_VERSION
    assert state.active_task_id == record.task_id
    assert state.tasks[record.task_id] == record
    assert state.submissions == {"key-accept": record.task_id}
    assert state.find_submission("key-accept") == record

    other_executors: list[TaskExecutionHandle] = []
    fresh_service = BacktestTaskService(
        BacktestTaskStore(root),
        other_executors.append,  # type: ignore[arg-type]
    )
    assert fresh_service.get_task(record.task_id) == record
    replay = fresh_service.submit(_prepared("key-accept"))
    assert replay.created is False
    assert replay.record.task_id == record.task_id
    assert other_executors == []
    captured[0].slot.release()


def test_write_failure_does_not_confirm_acceptance_and_releases_slot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "results"
    root.mkdir()
    calls: list[TaskExecutionHandle] = []
    service = BacktestTaskService(
        BacktestTaskStore(root),
        lambda handle: calls.append(handle),
    )
    prepared = _prepared("key-write-fail")

    def failing_save(store: BacktestTaskStore, state: Any) -> None:
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(BacktestTaskStore, "save_state_locked", failing_save)
        with pytest.raises(ServiceUnavailableError) as exc_info:
            service.submit(prepared)

    error = exc_info.value
    assert error.code == BACKTEST_TASK_STORAGE_UNAVAILABLE
    assert error.status_code == 503
    assert str(root) not in error.message
    assert calls == []
    assert not (root / TASK_STATE_FILENAME).exists()
    assert [name for name, _ in _snapshot(root)] == _LOCKS

    accepted = service.submit(prepared)
    assert accepted.created is True
    assert accepted.record.status is TaskStatus.ACCEPTED
    assert len(calls) == 1
    assert (root / TASK_STATE_FILENAME).exists()
    calls[0].slot.release()


def test_atomic_replace_failure_cleans_temp_file_and_preserves_absent_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "results"
    root.mkdir()
    service = BacktestTaskService(BacktestTaskStore(root), lambda handle: None)
    prepared = _prepared("key-replace-fail")

    def failing_replace(src: Any, dst: Any) -> None:
        raise OSError("replace failed")

    with monkeypatch.context() as patch:
        patch.setattr(
            "app.services.backtest.task_store.os.replace",
            failing_replace,
        )
        with pytest.raises(ServiceUnavailableError) as exc_info:
            service.submit(prepared)

    assert exc_info.value.code == BACKTEST_TASK_STORAGE_UNAVAILABLE
    assert [name for name, _ in _snapshot(root)] == _LOCKS
    assert not (root / TASK_STATE_FILENAME).exists()
    accepted = service.submit(prepared)
    assert accepted.created is True
    assert accepted.record.task_id


def test_executor_startup_failure_marks_failed_and_frees_slot(
    tmp_path: Path,
) -> None:
    root = tmp_path / "results"
    root.mkdir()

    def failing_executor(handle: TaskExecutionHandle) -> None:
        raise RuntimeError("secret-local-path /tmp/do-not-leak")

    service = BacktestTaskService(BacktestTaskStore(root), failing_executor)
    prepared = _prepared("key-start-fail")
    outcome = service.submit(prepared)

    assert outcome.created is True
    failed = outcome.record
    assert failed.status is TaskStatus.FAILED
    assert failed.stage is None
    assert failed.started_at is None
    assert failed.finished_at is not None
    assert failed.finished_at.utcoffset().total_seconds() == 0  # type: ignore[union-attr]
    assert failed.run_id is None
    assert failed.can_cancel is False
    assert failed.error is not None
    assert failed.error.code == BACKTEST_TASK_START_FAILED
    assert "do-not-leak" not in failed.error.message
    assert str(root) not in failed.error.message
    assert dict(failed.request) == _normalized(prepared)
    assert sorted(path.name for path in root.iterdir()) == sorted([*_LOCKS, TASK_STATE_FILENAME])

    fresh_store = BacktestTaskStore(root)
    state = fresh_store.load_state()
    assert state.active_task_id is None
    assert state.tasks[failed.task_id] == failed
    assert state.find_submission("key-start-fail") == failed
    assert BacktestTaskService(fresh_store).get_task(failed.task_id) == failed

    next_calls: list[TaskExecutionHandle] = []
    next_service = BacktestTaskService(
        BacktestTaskStore(root),
        lambda handle: next_calls.append(handle),
    )
    next_outcome = next_service.submit(_prepared("key-after-fail", _sample_b()))
    assert next_outcome.created is True
    assert next_outcome.record.task_id != failed.task_id
    assert next_outcome.record.status is TaskStatus.ACCEPTED
    assert len(next_calls) == 1
    next_calls[0].slot.release()


def test_duplicate_key_replay_conflict_and_busy_protection(
    tmp_path: Path,
) -> None:
    root = tmp_path / "results"
    root.mkdir()
    captured: list[TaskExecutionHandle] = []
    service = BacktestTaskService(
        BacktestTaskStore(root),
        lambda handle: captured.append(handle),
    )
    base_payload = _sample_a()
    first = service.submit(_prepared("key-one", base_payload))
    assert first.created is True
    task_id = first.record.task_id

    # 等价规范化表示（参数顺序、十进制尾零）应视为同一配置。
    equivalent = _sample_a(
        strategy_parameters={"slow_period": 20, "fast_period": 5},
        initial_capital="100000.00",
        risk_free_rate_annual="0.0",
        price_tick="0.010",
        slippage="0.000",
        fee_per_unit="0.0",
    )
    replay = service.submit(_prepared("key-one", equivalent))
    assert replay.created is False
    assert replay.record.task_id == task_id
    assert len(captured) == 1

    with pytest.raises(ConflictError) as conflict_info:
        service.submit(_prepared("key-one", _sample_b()))
    assert conflict_info.value.code == BACKTEST_IDEMPOTENCY_CONFLICT
    assert conflict_info.value.status_code == 409

    explicit_price_tick_omitted = _sample_a()
    explicit_price_tick_omitted.pop("price_tick")
    with pytest.raises(ConflictError) as tick_conflict:
        service.submit(_prepared("key-one", explicit_price_tick_omitted))
    assert tick_conflict.value.code == BACKTEST_IDEMPOTENCY_CONFLICT

    with pytest.raises(ConflictError) as busy_info:
        service.submit(_prepared("key-two", _sample_b()))
    assert busy_info.value.code == BACKTEST_TASK_BUSY
    assert busy_info.value.status_code == 409
    assert busy_info.value.details == {"active_task_id": task_id}

    state = BacktestTaskStore(root).load_state()
    assert state.active_task_id == task_id
    assert set(state.submissions) == {"key-one"}
    assert len(captured) == 1
    captured[0].slot.release()


def test_corrupt_state_and_unknown_version_are_rejected_without_overwrite(
    tmp_path: Path,
) -> None:
    root = tmp_path / "results"
    root.mkdir()
    state_path = root / TASK_STATE_FILENAME
    corrupt_v1 = {
        "schema": TASK_STATE_SCHEMA,
        "schema_version": 999,
        "tasks": {},
        "submissions": {},
        "active_task_id": None,
    }
    state_path.write_text(json.dumps(corrupt_v1), encoding="utf-8")
    before = state_path.read_bytes()

    store = BacktestTaskStore(root)
    with pytest.raises(TaskStoreError):
        store.load_state()
    service = BacktestTaskService(store)
    with pytest.raises(ServiceUnavailableError) as get_info:
        service.get_task("any-task")
    assert get_info.value.code == BACKTEST_TASK_STORAGE_UNAVAILABLE
    assert state_path.read_bytes() == before

    state_path.write_text(
        '{"schema": "backtest.tasks", "schema": "dup"}',
        encoding="utf-8",
    )
    duplicate_bytes = state_path.read_bytes()
    with pytest.raises(TaskStoreError):
        store.load_state()
    assert state_path.read_bytes() == duplicate_bytes

    empty_root = tmp_path / "empty-results"
    empty_root.mkdir()
    with pytest.raises(NotFoundError) as missing_info:
        BacktestTaskService(BacktestTaskStore(empty_root)).get_task("x")
    assert missing_info.value.code == BACKTEST_TASK_NOT_FOUND


async def test_http_submit_and_query_with_controlled_executor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "results"
    root.mkdir()
    captured: list[TaskExecutionHandle] = []

    async with _admission_client(
        tmp_path,
        monkeypatch,
        root,
        executor=lambda handle: captured.append(handle),
    ) as (client, _application):
        response = await client.post(
            SUBMIT_URL,
            json=_sample_a(),
            headers={IDEMPOTENCY_KEY_HEADER: "http-key-1"},
        )
        assert response.status_code == 202
        body = response.json()
        task_id = body["task_id"]
        assert body["status"] == "accepted"
        assert body["stage"] is None
        assert body["can_cancel"] is True
        assert body["run_id"] is None
        assert body["error"] is None
        assert body["started_at"] is None
        assert body["finished_at"] is None
        assert body["created_at"].endswith(("+00:00", "Z"))
        assert body["request"]["strategy_id"] == "dual-ma-long"
        assert "source_task_id" not in body["request"]
        location = response.headers["location"]
        assert location == f"/api/v1/backtest-tasks/{task_id}"
        assert str(root) not in response.text

        detail = await client.get(location)
        assert detail.status_code == 200
        assert detail.json() == body

        replay = await client.post(
            SUBMIT_URL,
            json=_sample_a(initial_capital="100000.00"),
            headers={IDEMPOTENCY_KEY_HEADER: "http-key-1"},
        )
        assert replay.status_code == 200
        assert replay.json()["task_id"] == task_id
        assert replay.headers["location"] == location
        assert len(captured) == 1

        conflict = await client.post(
            SUBMIT_URL,
            json=_sample_b(),
            headers={IDEMPOTENCY_KEY_HEADER: "http-key-1"},
        )
        assert conflict.status_code == 409
        assert _error(conflict)["code"] == BACKTEST_IDEMPOTENCY_CONFLICT

        busy = await client.post(
            SUBMIT_URL,
            json=_sample_b(),
            headers={IDEMPOTENCY_KEY_HEADER: "http-key-2"},
        )
        assert busy.status_code == 409
        busy_error = _error(busy)
        assert busy_error["code"] == BACKTEST_TASK_BUSY
        assert busy_error["details"] == {"active_task_id": task_id}

        missing = await client.get("/api/v1/backtest-tasks/does-not-exist")
        assert missing.status_code == 404
        assert _error(missing)["code"] == BACKTEST_TASK_NOT_FOUND

        listing = await client.get(LIST_URL)
        assert listing.status_code == 200
        listing_body = listing.json()
        assert listing_body["items"] == []
        assert listing_body["total"] == 0
        assert sorted(path.name for path in root.iterdir()) == sorted(
            [*_LOCKS, TASK_STATE_FILENAME]
        )

        captured[0].slot.release()


async def test_http_startup_failure_is_queryable_and_slot_reusable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "results"
    root.mkdir()
    next_calls: list[TaskExecutionHandle] = []

    def failing_executor(handle: TaskExecutionHandle) -> None:
        raise RuntimeError("boom")

    async with _admission_client(
        tmp_path,
        monkeypatch,
        root,
        executor=failing_executor,
    ) as (client, application):
        response = await client.post(
            SUBMIT_URL,
            json=_sample_a(),
            headers={IDEMPOTENCY_KEY_HEADER: "http-start-fail"},
        )
        assert response.status_code == 202
        body = response.json()
        task_id = body["task_id"]
        assert body["status"] == "failed"
        assert body["started_at"] is None
        assert body["finished_at"] is not None
        assert body["run_id"] is None
        assert body["can_cancel"] is False
        assert body["error"]["code"] == BACKTEST_TASK_START_FAILED
        assert "boom" not in body["error"]["message"]

        detail = await client.get(f"/api/v1/backtest-tasks/{task_id}")
        assert detail.status_code == 200
        assert detail.json() == body

        replay = await client.post(
            SUBMIT_URL,
            json=_sample_a(),
            headers={IDEMPOTENCY_KEY_HEADER: "http-start-fail"},
        )
        assert replay.status_code == 200
        assert replay.json() == body

        application.state.backtest_task_executor = lambda handle: next_calls.append(
            handle
        )
        second = await client.post(
            SUBMIT_URL,
            json=_sample_b(),
            headers={IDEMPOTENCY_KEY_HEADER: "http-after-fail"},
        )
        assert second.status_code == 202
        second_body = second.json()
        assert second_body["status"] == "accepted"
        assert second_body["task_id"] != task_id
        assert len(next_calls) == 1
        next_calls[0].slot.release()


async def test_http_write_failure_does_not_confirm_acceptance_or_consume_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "results"
    root.mkdir()
    captured: list[TaskExecutionHandle] = []

    async with _admission_client(
        tmp_path,
        monkeypatch,
        root,
        executor=lambda handle: captured.append(handle),
    ) as (client, _application):

        def failing_save(store: BacktestTaskStore, state: Any) -> None:
            raise OSError("write failed")

        with monkeypatch.context() as patch:
            patch.setattr(BacktestTaskStore, "save_state_locked", failing_save)
            response = await client.post(
                SUBMIT_URL,
                json=_sample_a(),
                headers={IDEMPOTENCY_KEY_HEADER: "http-write-fail"},
            )
        assert response.status_code == 503
        error = _error(response)
        assert error["code"] == BACKTEST_TASK_STORAGE_UNAVAILABLE
        assert str(root) not in json.dumps(error, ensure_ascii=False)
        assert captured == []
        assert [name for name, _ in _snapshot(root)] == _LOCKS

        retry = await client.post(
            SUBMIT_URL,
            json=_sample_a(),
            headers={IDEMPOTENCY_KEY_HEADER: "http-write-fail"},
        )
        assert retry.status_code == 202
        assert retry.json()["status"] == "accepted"
        assert len(captured) == 1
        captured[0].slot.release()


async def test_http_submit_without_production_executor_stays_503_and_writes_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "results"
    root.mkdir()
    async with _admission_client(
        tmp_path,
        monkeypatch,
        root,
        executor=None,
    ) as (client, _application):
        response = await client.post(
            SUBMIT_URL,
            json=_sample_a(),
            headers={IDEMPOTENCY_KEY_HEADER: "http-no-executor"},
        )
        assert response.status_code == 503
        assert _error(response)["code"] == BACKTEST_TASK_STORAGE_UNAVAILABLE
        assert _snapshot(root) == []


async def test_http_get_task_does_not_require_write_switch_or_executor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "results"
    root.mkdir()
    captured: list[TaskExecutionHandle] = []
    service = BacktestTaskService(
        BacktestTaskStore(root),
        lambda handle: captured.append(handle),
    )
    accepted = service.submit(_prepared("read-only-key"))
    captured[0].slot.release()

    async with _admission_client(
        tmp_path,
        monkeypatch,
        root,
        executor=None,
        tasks_enabled=False,
    ) as (client, _application):
        response = await client.get(
            f"/api/v1/backtest-tasks/{accepted.record.task_id}"
        )
        assert response.status_code == 200
        assert response.json()["task_id"] == accepted.record.task_id
        assert response.json()["status"] == "accepted"
