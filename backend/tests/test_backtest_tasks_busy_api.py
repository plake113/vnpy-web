"""回测任务忙时拒绝、名额隔离与调度边界验收测试（issue #124，BT11）。

通过真实应用生命周期下的 HTTP 客户端验证：

- 同一物理结果根已有活动任务时，不同提交键返回 ``409 BACKTEST_TASK_BUSY`` 与
  ``error.details.active_task_id``，不排队、不写入任务记录或结果包、不消耗提交键；
  原任务结束后不会自动补跑被拒请求，刚被拒的键可重新提交为独立新任务；
- 独立结果根各自持有执行名额与状态文件，互不占位：一个根忙碌时另一个根仍可受理，
  一个根仍占用名额时另一个根已结束的任务可继续提交；
- 既有 CLI ``run`` 与实验 ``preview`` / ``run`` 命令不参与 API 调度：API 任务忙碌时
  仍可独立发布结果，不读取或改写任务状态文件，也不占用或释放 API 名额。
"""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from typing import Any

import pytest

from app.api.deps import get_db, get_market_store
from app.cli import backtest as cli
from app.core.config import Settings, get_settings
from app.main import create_app, lifespan
from app.services.backtest import task_execution as task_execution_module
from app.services.backtest.task_service import (
    BACKTEST_TASK_BUSY,
    TaskExecutionHandle,
)
from app.services.backtest.task_store import TASK_STATE_FILENAME
from tests.test_backtest_tasks_admission import _sample_b
from tests.test_backtest_tasks_workflow_api import (
    _client,
    _poll_terminal,
    _read_state,
    _sample_a,
    _visible_entries,
    _workflow_app,
)
from tests.test_cli_backtest import _run_args, install_settings, seed_database
from tests.test_cli_backtest_experiment_preview import _preview_args
from tests.test_cli_backtest_p0_acceptance import write_parent_spec_market

SUBMIT_URL = "/api/v1/backtest-tasks"
HEADER = "Idempotency-Key"


def _error(response: Any) -> dict[str, Any]:
    payload = response.json()
    assert isinstance(payload, dict)
    error = payload["error"]
    assert isinstance(error, dict)
    return error


def _state_bytes(root: Path) -> bytes:
    return (root / TASK_STATE_FILENAME).read_bytes()


async def test_busy_returns_active_task_without_queue_and_rejected_key_can_retry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entered = threading.Event()
    release = threading.Event()
    real_publish = task_execution_module.publish_prepared_single_backtest

    def blocking_publish(prepared: Any, output_root: Path) -> Path:
        entered.set()
        if not release.wait(15):
            raise RuntimeError("等待测试释放发布阻塞超时")
        return real_publish(prepared, output_root)

    monkeypatch.setattr(
        task_execution_module,
        "publish_prepared_single_backtest",
        blocking_publish,
    )

    try:
        async with _workflow_app(tmp_path, monkeypatch) as (
            application,
            _market_root,
            result_root,
        ), _client(application) as client:
            first = await client.post(
                SUBMIT_URL,
                json=_sample_a(),
                headers={HEADER: "bt11-first"},
            )
            assert first.status_code == 202
            first_task_id = first.json()["task_id"]
            assert await asyncio.to_thread(entered.wait, 10)

            active = await client.get(f"{SUBMIT_URL}/{first_task_id}")
            assert active.status_code == 200
            active_body = active.json()
            assert active_body["status"] == "publishing"
            assert active_body["stage"] == "publishing"
            assert active_body["run_id"] is None

            before_busy = _state_bytes(result_root)
            before_state = _read_state(result_root)
            assert before_state["active_task_id"] == first_task_id
            assert set(before_state["tasks"]) == {first_task_id}
            assert before_state["submissions"] == {"bt11-first": first_task_id}

            for key, payload in (
                ("bt11-rejected", _sample_b()),
                ("bt11-other", _sample_a()),
            ):
                busy = await client.post(
                    SUBMIT_URL,
                    json=payload,
                    headers={HEADER: key},
                )
                assert busy.status_code == 409
                error = _error(busy)
                assert error["code"] == BACKTEST_TASK_BUSY
                assert error["details"] == {"active_task_id": first_task_id}
                assert str(result_root) not in busy.text
            # 被拒请求不写状态、不落任务记录、不消耗提交键，也不排队。
            assert _state_bytes(result_root) == before_busy
            assert _visible_entries(result_root) == []

            release.set()
            terminal = await _poll_terminal(client, first_task_id)
            assert terminal["status"] == "succeeded"
            first_run_id = terminal["run_id"]
            assert first_run_id
            assert len(_visible_entries(result_root)) == 1

            finished_state = _read_state(result_root)
            assert finished_state["active_task_id"] is None
            assert set(finished_state["tasks"]) == {first_task_id}
            assert finished_state["submissions"] == {"bt11-first": first_task_id}
            # 原任务结束不会自动补跑此前被拒的请求。
            assert _visible_entries(result_root) == [
                _visible_entries(result_root)[0]
            ]
            assert len(_visible_entries(result_root)) == 1

            # 刚被拒的键未被消耗，原任务结束后再次提交得到独立新任务。
            retried = await client.post(
                SUBMIT_URL,
                json=_sample_b(),
                headers={HEADER: "bt11-rejected"},
            )
            assert retried.status_code == 202
            retried_body = retried.json()
            retry_task_id = retried_body["task_id"]
            assert retry_task_id != first_task_id
            second = await _poll_terminal(client, retry_task_id)
            assert second["status"] == "succeeded"
            assert second["run_id"]
            assert second["run_id"] != first_run_id

            final_state = _read_state(result_root)
            assert final_state["active_task_id"] is None
            assert set(final_state["tasks"]) == {first_task_id, retry_task_id}
            assert final_state["submissions"] == {
                "bt11-first": first_task_id,
                "bt11-rejected": retry_task_id,
            }
            assert "bt11-other" not in final_state["submissions"]
            assert len(_visible_entries(result_root)) == 2
    finally:
        release.set()


async def test_independent_result_roots_do_not_occupy_each_other(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entered = threading.Event()
    release = threading.Event()
    real_publish = task_execution_module.publish_prepared_single_backtest

    def blocking_publish(prepared: Any, output_root: Path) -> Path:
        entered.set()
        if not release.wait(15):
            raise RuntimeError("等待测试释放发布阻塞超时")
        return real_publish(prepared, output_root)

    monkeypatch.setattr(
        task_execution_module,
        "publish_prepared_single_backtest",
        blocking_publish,
    )

    market_root = tmp_path / "market"
    write_parent_spec_market(market_root)
    database_url = await asyncio.to_thread(seed_database, tmp_path)
    root_a = tmp_path / "results-a"
    root_b = tmp_path / "results-b"
    root_a.mkdir()
    root_b.mkdir()

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("MARKET_ROOT", str(market_root))
    monkeypatch.setenv("BACKTEST_RESULT_ROOT", str(root_a))
    monkeypatch.setenv("BACKTEST_TASKS_ENABLED", "true")
    get_settings.cache_clear()
    settings_a = get_settings()
    settings_b = Settings(
        database_url=database_url,
        market_root=market_root,
        backtest_result_root=root_b,
        backtest_tasks_enabled=True,
    )
    app_a = create_app()
    app_b = create_app()
    app_a.dependency_overrides[get_settings] = lambda: settings_a
    app_b.dependency_overrides[get_settings] = lambda: settings_b

    async def forbidden_db() -> Any:
        raise AssertionError("任务受理与忙时拒绝不应访问数据库")
        yield  # pragma: no cover

    def forbidden_market_store() -> object:
        raise AssertionError("任务受理与忙时拒绝不应访问行情库")

    for application in (app_a, app_b):
        application.dependency_overrides[get_db] = forbidden_db
        application.dependency_overrides[get_market_store] = forbidden_market_store

    captured_b: list[TaskExecutionHandle] = []
    app_b.state.backtest_task_executor = lambda handle: captured_b.append(handle)
    try:
        async with (
            lifespan(app_a), lifespan(app_b), _client(app_a) as client_a,
            _client(app_b) as client_b,
        ):
            first = await client_a.post(
                SUBMIT_URL,
                json=_sample_a(),
                headers={HEADER: "roots-a-first"},
            )
            assert first.status_code == 202
            task_a = first.json()["task_id"]
            assert await asyncio.to_thread(entered.wait, 10)
            assert _read_state(root_a)["active_task_id"] == task_a
            assert not (root_b / TASK_STATE_FILENAME).exists()

            # A 根忙碌时，B 根仍可独立受理并占用自己的名额。
            second = await client_b.post(
                SUBMIT_URL,
                json=_sample_b(),
                headers={HEADER: "roots-b-first"},
            )
            assert second.status_code == 202
            task_b = second.json()["task_id"]
            assert task_b != task_a
            assert len(captured_b) == 1
            state_b = _read_state(root_b)
            assert state_b["active_task_id"] == task_b
            assert set(state_b["tasks"]) == {task_b}
            assert state_b["submissions"] == {"roots-b-first": task_b}
            assert _read_state(root_a)["active_task_id"] == task_a

            busy_b = await client_b.post(
                SUBMIT_URL,
                json=_sample_a(),
                headers={HEADER: "roots-b-second"},
            )
            assert busy_b.status_code == 409
            busy_b_error = _error(busy_b)
            assert busy_b_error["code"] == BACKTEST_TASK_BUSY
            assert busy_b_error["details"] == {"active_task_id": task_b}
            assert _read_state(root_a)["active_task_id"] == task_a

            release.set()
            done_a = await _poll_terminal(client_a, task_a)
            assert done_a["status"] == "succeeded"

            # B 根仍占用名额时，A 根已结束并可继续受理全新任务。
            third = await client_a.post(
                SUBMIT_URL,
                json=_sample_a(),
                headers={HEADER: "roots-a-second"},
            )
            assert third.status_code == 202
            task_a2 = third.json()["task_id"]
            assert task_a2 not in (task_a, task_b)
            done_a2 = await _poll_terminal(client_a, task_a2)
            assert done_a2["status"] == "succeeded"

            state_a = _read_state(root_a)
            assert state_a["active_task_id"] is None
            assert set(state_a["tasks"]) == {task_a, task_a2}
            assert "roots-b-first" not in state_a["submissions"]
            state_b_after = _read_state(root_b)
            assert state_b_after["active_task_id"] == task_b
            assert set(state_b_after["tasks"]) == {task_b}
            assert _visible_entries(root_b) == []
            assert len(_visible_entries(root_a)) == 2
    finally:
        release.set()
        for handle in captured_b:
            handle.slot.release()
        get_settings.cache_clear()


async def test_cli_and_experiment_commands_do_not_join_api_scheduling(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entered = threading.Event()
    release = threading.Event()
    real_publish = task_execution_module.publish_prepared_single_backtest

    def blocking_publish(prepared: Any, output_root: Path) -> Path:
        entered.set()
        if not release.wait(15):
            raise RuntimeError("等待测试释放发布阻塞超时")
        return real_publish(prepared, output_root)

    monkeypatch.setattr(
        task_execution_module,
        "publish_prepared_single_backtest",
        blocking_publish,
    )

    try:
        async with _workflow_app(tmp_path, monkeypatch) as (
            application,
            market_root,
            result_root,
        ), _client(application) as client:
            app_settings = get_settings()
            install_settings(
                monkeypatch,
                database_url=app_settings.database_url,
                market_root=market_root,
            )
            experiment_root = tmp_path / "experiments"

            first = await client.post(
                SUBMIT_URL,
                json=_sample_a(),
                headers={HEADER: "bt11-api-active"},
            )
            assert first.status_code == 202
            task_id = first.json()["task_id"]
            assert await asyncio.to_thread(entered.wait, 10)
            before_state = _state_bytes(result_root)
            before_payload = _read_state(result_root)
            assert before_payload["active_task_id"] == task_id

            # CLI run 在 API 任务忙时可独立发布结果包。
            cli_exit = await asyncio.to_thread(
                cli.main,
                _run_args(market_root, result_root),
            )
            assert cli_exit == 0
            assert _state_bytes(result_root) == before_state
            assert len(_visible_entries(result_root)) == 1

            # 实验 preview / run 同样不读取或占用 API 名额。
            preview_exit = await asyncio.to_thread(
                cli.main,
                _preview_args(
                    market_root,
                    experiment_root,
                    strategy_id="smoke-long",
                    strategy_version="1",
                    candidates=(),
                    lookback_bars="3",
                    in_sample_start="2024-01-01",
                    in_sample_end="2024-01-18",
                    out_of_sample_start="2024-01-19",
                    out_of_sample_end="2024-01-24",
                ),
            )
            assert preview_exit == 0
            preview_directories = [
                entry
                for entry in sorted(experiment_root.iterdir())
                if entry.is_dir() and (entry / "experiment.json").is_file()
            ]
            assert len(preview_directories) == 1
            preview_payload = json.loads(
                (preview_directories[0] / "experiment.json").read_text(
                    encoding="utf-8"
                )
            )
            run_exit = await asyncio.to_thread(
                cli.main,
                [
                    "experiment",
                    "run",
                    "--experiment-id",
                    preview_payload["experiment_id"],
                    "--experiment-root",
                    str(experiment_root),
                    "--output-root",
                    str(result_root),
                    "--market-root",
                    str(market_root),
                ],
            )
            assert run_exit == 0

            assert _state_bytes(result_root) == before_state
            unchanged = _read_state(result_root)
            assert unchanged["active_task_id"] == task_id
            assert set(unchanged["tasks"]) == {task_id}
            assert unchanged["submissions"] == {"bt11-api-active": task_id}
            assert len(_visible_entries(result_root)) == 2

            # CLI / 实验命令既未释放也未占用 API 名额：其他键仍然忙且指向原任务。
            busy = await client.post(
                SUBMIT_URL,
                json=_sample_b(),
                headers={HEADER: "bt11-api-other"},
            )
            assert busy.status_code == 409
            busy_error = _error(busy)
            assert busy_error["code"] == BACKTEST_TASK_BUSY
            assert busy_error["details"] == {"active_task_id": task_id}
            assert _state_bytes(result_root) == before_state

            release.set()
            terminal = await _poll_terminal(client, task_id)
            assert terminal["status"] == "succeeded"
            assert terminal["run_id"]
            assert len(_visible_entries(result_root)) == 3
    finally:
        release.set()
