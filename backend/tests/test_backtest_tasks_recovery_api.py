"""回测任务原执行者退出与重启恢复验收测试（issue #135，BT22）。

通过独立进程共享同一临时结果根，只凭公开 HTTP 接口、任务记录与可见结果验证：

- 其他进程仍持有执行名额时应用启动不接管活动任务，只读查询与只读重放不改写状态；
- 原执行者异常退出后，已启动的应用在只读查询时仍不触发恢复，只有下次接单前才
  核对执行名额并收尾旧任务；
- 新进程启动时确认原执行者已退出，``accepted`` / ``running`` 记为 ``interrupted``
  并保留失败原因，``cancel_requested`` 收尾为 ``cancelled``；不自动续跑、不产生旧
  任务结果包，不凭超时或进程号推断；
- 相同提交键在重启后仍指向原任务，重复启动恢复不改变终态；
- 另一个进程可以取消仍在运行的任务，工作单元在检查点停止后释放名额，后续任务
  可正常受理。
"""

from __future__ import annotations

import asyncio
import json
import multiprocessing
import os
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from httpx import ASGITransport, AsyncClient

from app.api.deps import get_db, get_market_store
from app.core.config import get_settings
from app.main import create_app, lifespan
from app.services.backtest import run as run_module
from app.services.backtest.package import ARTIFACT_FILENAMES
from app.services.backtest.task_service import (
    BACKTEST_TASK_BUSY,
    BACKTEST_TASK_INTERRUPTED,
    BacktestTaskService,
)
from app.services.backtest.task_store import TASK_STATE_FILENAME
from tests.test_backtest_tasks_workflow_api import _sample_a
from tests.test_cli_backtest import seed_database
from tests.test_cli_backtest_p0_acceptance import write_parent_spec_market

SUBMIT_URL = "/api/v1/backtest-tasks"
RESULTS_URL = "/api/v1/backtests"
HEADER = "Idempotency-Key"
SESSION_PAUSE_COMPLETED = 12
TERMINAL = {"succeeded", "failed", "cancelled", "interrupted"}
INTERRUPTED_REASON = "EXECUTION_PROCESS_EXITED"


def _sample_b() -> dict[str, Any]:
    payload = _sample_a()
    payload["strategy_parameters"] = {"fast_period": 10, "slow_period": 20}
    return payload


def _prepare_workspace(tmp_path: Path) -> tuple[Path, str, Path]:
    market_root = tmp_path / "market"
    write_parent_spec_market(market_root)
    database_url = seed_database(tmp_path, insert=True)
    result_root = tmp_path / "results"
    result_root.mkdir()
    return market_root, database_url, result_root


def _state_bytes(root: Path) -> bytes:
    return (root / TASK_STATE_FILENAME).read_bytes()


def _read_state(root: Path) -> dict[str, Any]:
    payload = json.loads((root / TASK_STATE_FILENAME).read_text(encoding="utf-8"))
    assert isinstance(payload, dict)
    return payload


def _visible_entries(root: Path) -> list[str]:
    return sorted(
        path.name for path in root.iterdir() if not path.name.startswith(".")
    )


def _configure_worker_environment(spec: dict[str, Any]) -> None:
    os.chdir(spec["workdir"])
    os.environ["DATABASE_URL"] = spec["database_url"]
    os.environ["MARKET_ROOT"] = spec["market_root"]
    os.environ["BACKTEST_RESULT_ROOT"] = spec["result_root"]
    os.environ["BACKTEST_TASKS_ENABLED"] = "true"
    get_settings.cache_clear()


def _base_spec(
    mode: str,
    worker_id: str,
    tmp_path: Path,
    market_root: Path,
    database_url: str,
    result_root: Path,
    **extra: Any,
) -> dict[str, Any]:
    spec: dict[str, Any] = {
        "mode": mode,
        "worker_id": worker_id,
        "workdir": str(tmp_path),
        "database_url": database_url,
        "market_root": str(market_root),
        "result_root": str(result_root),
    }
    spec.update(extra)
    return spec


def _build_app() -> Any:
    application = create_app()

    async def forbidden_db() -> AsyncIterator[None]:
        raise AssertionError("任务受理、查询与取消请求不应访问请求级数据库")
        yield  # pragma: no cover

    def forbidden_market_store() -> object:
        raise AssertionError("任务受理、查询与取消请求不应访问请求级行情库")

    application.dependency_overrides[get_db] = forbidden_db
    application.dependency_overrides[get_market_store] = forbidden_market_store
    return application


def _client(application: Any) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=application),
        base_url="http://testserver",
    )


def _http(response: Any) -> dict[str, Any]:
    payload = response.json()
    assert isinstance(payload, dict)
    return {"status": response.status_code, "body": payload}


async def _poll_terminal(
    client: AsyncClient,
    task_id: str,
    *,
    timeout: float = 60.0,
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


async def _owner_running(
    spec: dict[str, Any],
    controls: Any,
    outputs: Any,
) -> dict[str, Any]:
    real_run = run_module.run_backtest

    def paused_run(*args: Any, **kwargs: Any) -> Any:
        original = kwargs.get("on_progress")
        assert callable(original)

        def spy(completed: int, total: int) -> None:
            original(completed, total)
            if completed == SESSION_PAUSE_COMPLETED:
                controls["computing"].set()
                if not controls["release"].wait(120):
                    raise RuntimeError("等待释放计算检查点超时")

        kwargs["on_progress"] = spy
        return real_run(*args, **kwargs)

    run_module.run_backtest = paused_run
    application = _build_app()
    async with lifespan(application), _client(application) as client:
        submitted = await client.post(
            SUBMIT_URL,
            json=spec["payload"],
            headers={HEADER: spec["key"]},
        )
        assert submitted.status_code == 202, submitted.text
        body = submitted.json()
        task_id = body["task_id"]
        assert await asyncio.to_thread(controls["computing"].wait, 60)
        running = await client.get(f"{SUBMIT_URL}/{task_id}")
        assert running.status_code == 200
        partial = {
            "submitted": _http(submitted),
            "running": running.json(),
        }
        outputs[spec["worker_id"]] = partial
        controls["owner_ready"].set()
        released = await asyncio.to_thread(controls["release"].wait, 120)
        if not released:
            return {**partial, "release_timeout": True}
        return {**partial, "terminal": await _poll_terminal(client, task_id)}


async def _owner_accepted(
    spec: dict[str, Any],
    controls: Any,
    outputs: Any,
) -> dict[str, Any]:
    real_start = BacktestTaskService.start_task

    def paused_start(self: BacktestTaskService, task_id: str) -> Any:
        controls["accepted_entered"].set()
        if not controls["release"].wait(120):
            raise RuntimeError("等待释放受理检查点超时")
        return real_start(self, task_id)

    BacktestTaskService.start_task = paused_start
    application = _build_app()
    async with lifespan(application), _client(application) as client:
        submitted = await client.post(
            SUBMIT_URL,
            json=spec["payload"],
            headers={HEADER: spec["key"]},
        )
        assert submitted.status_code == 202, submitted.text
        body = submitted.json()
        task_id = body["task_id"]
        assert await asyncio.to_thread(controls["accepted_entered"].wait, 60)
        pending = await client.get(f"{SUBMIT_URL}/{task_id}")
        assert pending.status_code == 200
        partial = {
            "submitted": _http(submitted),
            "pending": _http(pending),
        }
        outputs[spec["worker_id"]] = partial
        controls["owner_ready"].set()
        released = await asyncio.to_thread(controls["release"].wait, 120)
        if not released:
            return {**partial, "release_timeout": True}
        return {**partial, "terminal": await _poll_terminal(client, task_id)}


async def _probe_while_locked(
    spec: dict[str, Any],
    controls: Any,
    outputs: Any,
) -> dict[str, Any]:
    application = _build_app()
    async with lifespan(application), _client(application) as client:
        detail = await client.get(
            f"{SUBMIT_URL}/{spec['old_task_id']}"
        )
        replay = await client.post(
            SUBMIT_URL,
            json=spec["old_payload"],
            headers={HEADER: spec["old_key"]},
        )
        busy = await client.post(
            SUBMIT_URL,
            json=spec["new_payload"],
            headers={HEADER: spec["new_key"]},
        )
        return {
            "detail": _http(detail),
            "replay": _http(replay),
            "busy": _http(busy),
        }


async def _wait_then_submit(
    spec: dict[str, Any],
    controls: Any,
    outputs: Any,
) -> dict[str, Any]:
    application = _build_app()
    async with lifespan(application), _client(application) as client:
        before = await client.get(f"{SUBMIT_URL}/{spec['old_task_id']}")
        assert before.status_code == 200
        controls["probe_started"].set()
        assert await asyncio.to_thread(controls["submit_now"].wait, 90)
        queried = await client.get(f"{SUBMIT_URL}/{spec['old_task_id']}")
        replay = await client.post(
            SUBMIT_URL,
            json=spec["old_payload"],
            headers={HEADER: spec["old_key"]},
        )
        controls["queries_checked"].set()
        assert await asyncio.to_thread(controls["do_submit"].wait, 90)
        new_submit = await client.post(
            SUBMIT_URL,
            json=spec["new_payload"],
            headers={HEADER: spec["new_key"]},
        )
        assert new_submit.status_code == 202, new_submit.text
        new_id = new_submit.json()["task_id"]
        new_terminal = await _poll_terminal(client, new_id)
        old_after = await client.get(f"{SUBMIT_URL}/{spec['old_task_id']}")
        old_replay = await client.post(
            SUBMIT_URL,
            json=spec["old_payload"],
            headers={HEADER: spec["old_key"]},
        )
        listing = await client.get(
            RESULTS_URL,
            params={"page": 1, "page_size": 20},
        )
        return {
            "before": _http(before),
            "queried_after_death": _http(queried),
            "replay_after_death": _http(replay),
            "new_submit": _http(new_submit),
            "new_terminal": new_terminal,
            "old_after_submit": _http(old_after),
            "old_replay_after_submit": _http(old_replay),
            "listing": _http(listing),
        }


async def _cancel_other(
    spec: dict[str, Any],
    controls: Any,
    outputs: Any,
) -> dict[str, Any]:
    application = _build_app()
    async with lifespan(application), _client(application) as client:
        cancelled = await client.post(
            f"{SUBMIT_URL}/{spec['old_task_id']}/cancel"
        )
        detail = await client.get(f"{SUBMIT_URL}/{spec['old_task_id']}")
        return {
            "cancel": _http(cancelled),
            "detail": _http(detail),
        }


async def _startup_recover_and_submit(
    spec: dict[str, Any],
    controls: Any,
    outputs: Any,
) -> dict[str, Any]:
    application = _build_app()
    async with lifespan(application), _client(application) as client:
        old_view = await client.get(
            f"{SUBMIT_URL}/{spec['old_task_id']}"
        )
        old_replay = await client.post(
            SUBMIT_URL,
            json=spec["old_payload"],
            headers={HEADER: spec["old_key"]},
        )
        new_submit = await client.post(
            SUBMIT_URL,
            json=spec["new_payload"],
            headers={HEADER: spec["new_key"]},
        )
        assert new_submit.status_code == 202, new_submit.text
        new_id = new_submit.json()["task_id"]
        new_terminal = await _poll_terminal(client, new_id)
        old_after = await client.get(
            f"{SUBMIT_URL}/{spec['old_task_id']}"
        )
        old_replay_after = await client.post(
            SUBMIT_URL,
            json=spec["old_payload"],
            headers={HEADER: spec["old_key"]},
        )
        listing = await client.get(
            RESULTS_URL,
            params={"page": 1, "page_size": 20},
        )
        return {
            "old_view": _http(old_view),
            "old_replay": _http(old_replay),
            "new_submit": _http(new_submit),
            "new_terminal": new_terminal,
            "old_after": _http(old_after),
            "old_replay_after": _http(old_replay_after),
            "listing": _http(listing),
        }


async def _restart_check(
    spec: dict[str, Any],
    controls: Any,
    outputs: Any,
) -> dict[str, Any]:
    application = _build_app()
    async with lifespan(application), _client(application) as client:
        detail = await client.get(f"{SUBMIT_URL}/{spec['old_task_id']}")
        replay = await client.post(
            SUBMIT_URL,
            json=spec["old_payload"],
            headers={HEADER: spec["old_key"]},
        )
        return {
            "detail": _http(detail),
            "replay": _http(replay),
        }


async def _run_worker(
    spec: dict[str, Any],
    controls: Any,
    outputs: Any,
) -> dict[str, Any] | None:
    mode = spec["mode"]
    if mode == "owner_running":
        return await _owner_running(spec, controls, outputs)
    if mode == "owner_accepted":
        return await _owner_accepted(spec, controls, outputs)
    if mode == "probe_while_locked":
        return await _probe_while_locked(spec, controls, outputs)
    if mode == "wait_then_submit":
        return await _wait_then_submit(spec, controls, outputs)
    if mode == "cancel_other":
        return await _cancel_other(spec, controls, outputs)
    if mode == "startup_recover_and_submit":
        return await _startup_recover_and_submit(spec, controls, outputs)
    if mode == "restart_check":
        return await _restart_check(spec, controls, outputs)
    raise AssertionError(f"未知 worker mode：{mode!r}")


def _worker_entry(spec: dict[str, Any], controls: Any, outputs: Any) -> None:
    try:
        _configure_worker_environment(spec)
        result = asyncio.run(_run_worker(spec, controls, outputs))
        if result is not None:
            outputs[spec["worker_id"]] = result
    except BaseException as exc:  # noqa: BLE001 - 把子进程失败回传给父进程断言
        outputs[spec["worker_id"]] = {
            "error": f"{type(exc).__name__}: {exc}",
        }
        raise


def _spawn(
    context: Any,
    spec: dict[str, Any],
    controls: Any,
    outputs: Any,
) -> Any:
    process = context.Process(
        target=_worker_entry,
        args=(spec, controls, outputs),
    )
    process.start()
    return process


def _wait_output(
    process: Any,
    outputs: Any,
    worker_id: str,
    *,
    timeout: float = 180.0,
) -> dict[str, Any]:
    process.join(timeout)
    if process.is_alive():
        process.terminate()
        process.join(10)
        raise AssertionError(f"子进程未在超时内结束：{worker_id}")
    output = outputs.get(worker_id)
    if isinstance(output, dict) and "error" in output:
        raise AssertionError(f"子进程失败：{output['error']}")
    assert process.exitcode == 0, (
        f"子进程失败 worker={worker_id} exitcode={process.exitcode}"
    )
    assert isinstance(output, dict)
    return dict(output)


def _terminate_worker(process: Any) -> None:
    process.terminate()
    process.join(10)
    assert not process.is_alive()
    assert process.exitcode != 0


def _terminate_if_alive(process: Any | None) -> None:
    if process is None or not process.is_alive():
        return
    process.terminate()
    process.join(10)


def _assert_interrupted(
    view: dict[str, Any],
    *,
    before: dict[str, Any],
) -> None:
    assert view["task_id"] == before["task_id"]
    assert view["status"] == "interrupted"
    assert view["stage"] == before["stage"]
    assert view["progress"] == before["progress"]
    assert view["started_at"] == before["started_at"]
    assert view["finished_at"] is not None
    assert view["run_id"] is None
    assert view["can_cancel"] is False
    assert view["recovery_required"] is False
    assert view["request"] == before["request"]
    error = view["error"]
    assert isinstance(error, dict)
    assert error["code"] == BACKTEST_TASK_INTERRUPTED
    assert isinstance(error["message"], str) and error["message"].strip()
    assert error["details"] == {"reason": INTERRUPTED_REASON}


def _assert_cancelled(
    view: dict[str, Any],
    *,
    before: dict[str, Any],
) -> None:
    assert view["task_id"] == before["task_id"]
    assert view["status"] == "cancelled"
    assert view["stage"] == before["stage"]
    assert view["progress"] == before["progress"]
    assert view["started_at"] == before["started_at"]
    assert view["finished_at"] is not None
    assert view["run_id"] is None
    assert view["error"] is None
    assert view["can_cancel"] is False
    assert view["recovery_required"] is False
    assert view["request"] == before["request"]


def _assert_one_package(result_root: Path, run_id: str) -> None:
    visible = _visible_entries(result_root)
    assert len(visible) == 1, visible
    package_dir = result_root / visible[0]
    assert sorted(path.name for path in package_dir.iterdir()) == sorted(
        ARTIFACT_FILENAMES
    )
    assert run_id in visible[0]


def test_restart_recovers_running_task_after_lock_owner_exits(
    tmp_path: Path,
) -> None:
    market_root, database_url, result_root = _prepare_workspace(tmp_path)
    context = multiprocessing.get_context("spawn")
    with context.Manager() as manager:
        controls = {
            "computing": manager.Event(),
            "release": manager.Event(),
            "owner_ready": manager.Event(),
        }
        outputs = manager.dict()
        owner = probe = restart = again = None
        try:
            owner = _spawn(
                context,
                _base_spec(
                    "owner_running",
                    "owner",
                    tmp_path,
                    market_root,
                    database_url,
                    result_root,
                    payload=_sample_a(),
                    key="bt22-running",
                ),
                controls,
                outputs,
            )
            assert controls["owner_ready"].wait(90), "原执行者未到达受控检查点"
            partial = dict(outputs["owner"])
            before = partial["running"]
            assert before["status"] == "running"
            assert before["stage"] == "simulating"
            assert before["progress"] == {
                "completed_sessions": SESSION_PAUSE_COMPLETED,
                "total_sessions": 24,
            }
            assert before["started_at"] is not None
            assert before["finished_at"] is None
            assert before["run_id"] is None
            assert before["can_cancel"] is True
            old_task_id = before["task_id"]
            state_before_probe = _state_bytes(result_root)
            assert _visible_entries(result_root) == []

            probe = _spawn(
                context,
                _base_spec(
                    "probe_while_locked",
                    "probe",
                    tmp_path,
                    market_root,
                    database_url,
                    result_root,
                    old_task_id=old_task_id,
                    old_payload=_sample_a(),
                    old_key="bt22-running",
                    new_payload=_sample_b(),
                    new_key="bt22-other",
                ),
                controls,
                outputs,
            )
            probe_out = _wait_output(probe, outputs, "probe")
            detail = probe_out["detail"]
            assert detail["status"] == 200
            assert detail["body"]["task_id"] == old_task_id
            assert detail["body"]["status"] == "running"
            assert detail["body"]["progress"] == before["progress"]
            replay = probe_out["replay"]
            assert replay["status"] == 200
            assert replay["body"]["task_id"] == old_task_id
            assert replay["body"]["status"] == "running"
            busy = probe_out["busy"]
            assert busy["status"] == 409
            busy_error = busy["body"]["error"]
            assert busy_error["code"] == BACKTEST_TASK_BUSY
            assert busy_error["details"] == {"active_task_id": old_task_id}
            assert owner.is_alive()
            assert _state_bytes(result_root) == state_before_probe
            assert _visible_entries(result_root) == []

            _terminate_worker(owner)
            owner = None
            assert _read_state(result_root)["tasks"][old_task_id]["status"] == (
                "running"
            )

            restart = _spawn(
                context,
                _base_spec(
                    "startup_recover_and_submit",
                    "restart",
                    tmp_path,
                    market_root,
                    database_url,
                    result_root,
                    old_task_id=old_task_id,
                    old_payload=_sample_a(),
                    old_key="bt22-running",
                    new_payload=_sample_b(),
                    new_key="bt22-next",
                ),
                controls,
                outputs,
            )
            recovered = _wait_output(restart, outputs, "restart")
            old_view = recovered["old_view"]
            assert old_view["status"] == 200
            _assert_interrupted(old_view["body"], before=before)
            old_replay = recovered["old_replay"]
            assert old_replay["status"] == 200
            assert old_replay["body"] == old_view["body"]
            new_submit = recovered["new_submit"]
            assert new_submit["status"] == 202
            new_task_id = new_submit["body"]["task_id"]
            assert new_task_id != old_task_id
            assert new_submit["body"]["status"] == "accepted"
            new_terminal = recovered["new_terminal"]
            assert new_terminal["status"] == "succeeded"
            run_id = new_terminal["run_id"]
            assert isinstance(run_id, str) and run_id
            assert new_terminal["progress"] == {
                "completed_sessions": 24,
                "total_sessions": 24,
            }
            old_after = recovered["old_after"]
            assert old_after["status"] == 200
            assert old_after["body"] == old_view["body"]
            old_replay_after = recovered["old_replay_after"]
            assert old_replay_after["status"] == 200
            assert old_replay_after["body"] == old_view["body"]
            listing = recovered["listing"]
            assert listing["status"] == 200
            assert listing["body"]["total"] == 1
            assert [
                item["run_id"] for item in listing["body"]["items"]
            ] == [run_id]
            _assert_one_package(result_root, run_id)
            state = _read_state(result_root)
            assert state["active_task_id"] is None
            assert set(state["tasks"]) == {old_task_id, new_task_id}
            assert state["submissions"] == {
                "bt22-running": old_task_id,
                "bt22-next": new_task_id,
            }
            assert state["tasks"][old_task_id]["status"] == "interrupted"
            assert state["tasks"][old_task_id]["run_id"] is None
            assert state["tasks"][new_task_id]["status"] == "succeeded"
            state_after_restart = _state_bytes(result_root)

            again = _spawn(
                context,
                _base_spec(
                    "restart_check",
                    "again",
                    tmp_path,
                    market_root,
                    database_url,
                    result_root,
                    old_task_id=old_task_id,
                    old_payload=_sample_a(),
                    old_key="bt22-running",
                ),
                controls,
                outputs,
            )
            repeated = _wait_output(again, outputs, "again")
            assert repeated["detail"]["status"] == 200
            assert repeated["detail"]["body"] == old_view["body"]
            assert repeated["replay"]["status"] == 200
            assert repeated["replay"]["body"] == old_view["body"]
            assert _state_bytes(result_root) == state_after_restart
            _assert_one_package(result_root, run_id)
        finally:
            controls["release"].set()
            _terminate_if_alive(owner)
            _terminate_if_alive(probe)
            _terminate_if_alive(restart)
            _terminate_if_alive(again)


def test_query_does_not_recover_until_next_submission_checks_slot(
    tmp_path: Path,
) -> None:
    market_root, database_url, result_root = _prepare_workspace(tmp_path)
    context = multiprocessing.get_context("spawn")
    with context.Manager() as manager:
        controls = {
            "computing": manager.Event(),
            "release": manager.Event(),
            "owner_ready": manager.Event(),
            "probe_started": manager.Event(),
            "submit_now": manager.Event(),
            "queries_checked": manager.Event(),
            "do_submit": manager.Event(),
        }
        outputs = manager.dict()
        owner = probe = None
        try:
            owner = _spawn(
                context,
                _base_spec(
                    "owner_running",
                    "owner",
                    tmp_path,
                    market_root,
                    database_url,
                    result_root,
                    payload=_sample_a(),
                    key="bt22-next-check",
                ),
                controls,
                outputs,
            )
            assert controls["owner_ready"].wait(90), "原执行者未到达受控检查点"
            before = dict(outputs["owner"])["running"]
            old_task_id = before["task_id"]

            # 该进程在原执行者仍持锁时启动：启动核对不接管，仅保留只读观察入口。
            probe = _spawn(
                context,
                _base_spec(
                    "wait_then_submit",
                    "probe",
                    tmp_path,
                    market_root,
                    database_url,
                    result_root,
                    old_task_id=old_task_id,
                    old_payload=_sample_a(),
                    old_key="bt22-next-check",
                    new_payload=_sample_b(),
                    new_key="bt22-next-real",
                ),
                controls,
                outputs,
            )
            assert controls["probe_started"].wait(90), "观察进程未完成应用启动"
            state_before_kill = _state_bytes(result_root)

            _terminate_worker(owner)
            owner = None
            controls["submit_now"].set()
            assert controls["queries_checked"].wait(90), "只读查询未完成"

            # 原执行者已退出、执行锁已释放，但只读查询与只读重放不触发恢复。
            assert _state_bytes(result_root) == state_before_kill
            queried_state = _read_state(result_root)
            assert queried_state["active_task_id"] == old_task_id
            assert queried_state["tasks"][old_task_id]["status"] == "running"
            assert probe.is_alive()

            controls["do_submit"].set()
            output = _wait_output(probe, outputs, "probe")
            assert output["before"]["status"] == 200
            assert output["before"]["body"] == before
            queried = output["queried_after_death"]
            assert queried["status"] == 200
            assert queried["body"] == before
            replay_after_death = output["replay_after_death"]
            assert replay_after_death["status"] == 200
            assert replay_after_death["body"] == before

            new_submit = output["new_submit"]
            assert new_submit["status"] == 202
            new_task_id = new_submit["body"]["task_id"]
            assert new_task_id != old_task_id
            new_terminal = output["new_terminal"]
            assert new_terminal["status"] == "succeeded"
            run_id = new_terminal["run_id"]
            assert isinstance(run_id, str) and run_id

            old_after = output["old_after_submit"]
            assert old_after["status"] == 200
            _assert_interrupted(old_after["body"], before=before)
            old_replay = output["old_replay_after_submit"]
            assert old_replay["status"] == 200
            assert old_replay["body"] == old_after["body"]
            listing = output["listing"]
            assert listing["status"] == 200
            assert listing["body"]["total"] == 1
            assert [
                item["run_id"] for item in listing["body"]["items"]
            ] == [run_id]
            _assert_one_package(result_root, run_id)
            state = _read_state(result_root)
            assert state["active_task_id"] is None
            assert set(state["tasks"]) == {old_task_id, new_task_id}
            assert state["submissions"] == {
                "bt22-next-check": old_task_id,
                "bt22-next-real": new_task_id,
            }
            assert state["tasks"][old_task_id]["status"] == "interrupted"
            assert state["tasks"][old_task_id]["run_id"] is None
            assert state["tasks"][new_task_id]["status"] == "succeeded"
        finally:
            controls["release"].set()
            controls["submit_now"].set()
            controls["do_submit"].set()
            _terminate_if_alive(owner)
            _terminate_if_alive(probe)


def test_accepted_task_becomes_interrupted_after_executor_exit(
    tmp_path: Path,
) -> None:
    market_root, database_url, result_root = _prepare_workspace(tmp_path)
    context = multiprocessing.get_context("spawn")
    with context.Manager() as manager:
        controls = {
            "accepted_entered": manager.Event(),
            "release": manager.Event(),
            "owner_ready": manager.Event(),
        }
        outputs = manager.dict()
        owner = restart = None
        try:
            owner = _spawn(
                context,
                _base_spec(
                    "owner_accepted",
                    "owner",
                    tmp_path,
                    market_root,
                    database_url,
                    result_root,
                    payload=_sample_a(),
                    key="bt22-accepted",
                ),
                controls,
                outputs,
            )
            assert controls["owner_ready"].wait(90), "受理任务未停在启动前"
            partial = dict(outputs["owner"])
            before = partial["pending"]["body"]
            assert before["status"] == "accepted"
            assert before["stage"] is None
            assert before["started_at"] is None
            assert before["finished_at"] is None
            assert before["run_id"] is None
            assert before["can_cancel"] is True
            old_task_id = before["task_id"]
            assert _visible_entries(result_root) == []

            _terminate_worker(owner)
            owner = None

            restart = _spawn(
                context,
                _base_spec(
                    "startup_recover_and_submit",
                    "restart",
                    tmp_path,
                    market_root,
                    database_url,
                    result_root,
                    old_task_id=old_task_id,
                    old_payload=_sample_a(),
                    old_key="bt22-accepted",
                    new_payload=_sample_b(),
                    new_key="bt22-accepted-next",
                ),
                controls,
                outputs,
            )
            recovered = _wait_output(restart, outputs, "restart")
            old_view = recovered["old_view"]
            assert old_view["status"] == 200
            _assert_interrupted(old_view["body"], before=before)
            assert old_view["body"]["started_at"] is None
            assert old_view["body"]["stage"] is None
            old_replay = recovered["old_replay"]
            assert old_replay["status"] == 200
            assert old_replay["body"] == old_view["body"]

            new_submit = recovered["new_submit"]
            assert new_submit["status"] == 202
            new_task_id = new_submit["body"]["task_id"]
            assert new_task_id != old_task_id
            new_terminal = recovered["new_terminal"]
            assert new_terminal["status"] == "succeeded"
            run_id = new_terminal["run_id"]
            assert isinstance(run_id, str) and run_id
            old_after = recovered["old_after"]
            assert old_after["status"] == 200
            assert old_after["body"] == old_view["body"]
            listing = recovered["listing"]
            assert listing["status"] == 200
            assert [
                item["run_id"] for item in listing["body"]["items"]
            ] == [run_id]
            _assert_one_package(result_root, run_id)
            state = _read_state(result_root)
            assert state["active_task_id"] is None
            assert state["tasks"][old_task_id]["status"] == "interrupted"
            assert state["tasks"][old_task_id]["run_id"] is None
            assert state["tasks"][new_task_id]["status"] == "succeeded"
        finally:
            controls["release"].set()
            _terminate_if_alive(owner)
            _terminate_if_alive(restart)


def test_other_process_cancel_running_task_takes_effect(
    tmp_path: Path,
) -> None:
    market_root, database_url, result_root = _prepare_workspace(tmp_path)
    context = multiprocessing.get_context("spawn")
    with context.Manager() as manager:
        controls = {
            "computing": manager.Event(),
            "release": manager.Event(),
            "owner_ready": manager.Event(),
        }
        outputs = manager.dict()
        owner = canceller = restart = None
        try:
            owner = _spawn(
                context,
                _base_spec(
                    "owner_running",
                    "owner",
                    tmp_path,
                    market_root,
                    database_url,
                    result_root,
                    payload=_sample_a(),
                    key="bt22-cancel-live",
                ),
                controls,
                outputs,
            )
            assert controls["owner_ready"].wait(90), "原执行者未到达受控检查点"
            before = dict(outputs["owner"])["running"]
            old_task_id = before["task_id"]

            canceller = _spawn(
                context,
                _base_spec(
                    "cancel_other",
                    "canceller",
                    tmp_path,
                    market_root,
                    database_url,
                    result_root,
                    old_task_id=old_task_id,
                ),
                controls,
                outputs,
            )
            cancel_out = _wait_output(canceller, outputs, "canceller")
            cancel = cancel_out["cancel"]
            assert cancel["status"] == 202
            assert cancel["body"]["status"] == "cancel_requested"
            assert cancel["body"]["started_at"] == before["started_at"]
            assert cancel["body"]["stage"] == before["stage"]
            assert cancel["body"]["progress"] == before["progress"]
            assert cancel["body"]["can_cancel"] is False
            assert cancel["body"]["finished_at"] is None
            detail = cancel_out["detail"]
            assert detail["status"] == 200
            assert detail["body"] == cancel["body"]
            state = _read_state(result_root)
            assert state["active_task_id"] == old_task_id
            assert state["tasks"][old_task_id]["status"] == "cancel_requested"
            assert _visible_entries(result_root) == []

            controls["release"].set()
            owner_out = _wait_output(owner, outputs, "owner")
            owner = None
            terminal = owner_out["terminal"]
            assert terminal["status"] == "cancelled"
            assert terminal["error"] is None
            assert terminal["run_id"] is None
            assert terminal["stage"] == before["stage"]
            assert terminal["progress"] == before["progress"]
            assert terminal["started_at"] == before["started_at"]
            assert terminal["finished_at"] is not None
            assert terminal["can_cancel"] is False
            state = _read_state(result_root)
            assert state["active_task_id"] is None
            assert state["tasks"][old_task_id]["status"] == "cancelled"
            assert _visible_entries(result_root) == []

            restart = _spawn(
                context,
                _base_spec(
                    "startup_recover_and_submit",
                    "restart",
                    tmp_path,
                    market_root,
                    database_url,
                    result_root,
                    old_task_id=old_task_id,
                    old_payload=_sample_a(),
                    old_key="bt22-cancel-live",
                    new_payload=_sample_b(),
                    new_key="bt22-after-cancel",
                ),
                controls,
                outputs,
            )
            recovered = _wait_output(restart, outputs, "restart")
            old_view = recovered["old_view"]
            assert old_view["status"] == 200
            assert old_view["body"] == terminal
            old_replay = recovered["old_replay"]
            assert old_replay["status"] == 200
            assert old_replay["body"] == terminal
            new_submit = recovered["new_submit"]
            assert new_submit["status"] == 202
            new_task_id = new_submit["body"]["task_id"]
            assert new_task_id != old_task_id
            new_terminal = recovered["new_terminal"]
            assert new_terminal["status"] == "succeeded"
            run_id = new_terminal["run_id"]
            assert isinstance(run_id, str) and run_id
            listing = recovered["listing"]
            assert listing["status"] == 200
            assert [
                item["run_id"] for item in listing["body"]["items"]
            ] == [run_id]
            _assert_one_package(result_root, run_id)
            state = _read_state(result_root)
            assert state["active_task_id"] is None
            assert set(state["tasks"]) == {old_task_id, new_task_id}
            assert state["tasks"][old_task_id]["status"] == "cancelled"
            assert state["tasks"][new_task_id]["status"] == "succeeded"
        finally:
            controls["release"].set()
            _terminate_if_alive(owner)
            _terminate_if_alive(canceller)
            _terminate_if_alive(restart)


def test_cancel_requested_task_finalizes_cancelled_when_executor_exits(
    tmp_path: Path,
) -> None:
    market_root, database_url, result_root = _prepare_workspace(tmp_path)
    context = multiprocessing.get_context("spawn")
    with context.Manager() as manager:
        controls = {
            "computing": manager.Event(),
            "release": manager.Event(),
            "owner_ready": manager.Event(),
        }
        outputs = manager.dict()
        owner = canceller = restart = None
        try:
            owner = _spawn(
                context,
                _base_spec(
                    "owner_running",
                    "owner",
                    tmp_path,
                    market_root,
                    database_url,
                    result_root,
                    payload=_sample_a(),
                    key="bt22-cancel-requested",
                ),
                controls,
                outputs,
            )
            assert controls["owner_ready"].wait(90), "原执行者未到达受控检查点"
            before = dict(outputs["owner"])["running"]
            old_task_id = before["task_id"]

            canceller = _spawn(
                context,
                _base_spec(
                    "cancel_other",
                    "canceller",
                    tmp_path,
                    market_root,
                    database_url,
                    result_root,
                    old_task_id=old_task_id,
                ),
                controls,
                outputs,
            )
            cancel_out = _wait_output(canceller, outputs, "canceller")
            cancel = cancel_out["cancel"]
            assert cancel["status"] == 202
            assert cancel["body"]["status"] == "cancel_requested"
            state = _read_state(result_root)
            assert state["tasks"][old_task_id]["status"] == "cancel_requested"

            # 原执行者在取消受理后、检查点停止前异常退出，始终未处理取消。
            _terminate_worker(owner)
            owner = None
            assert _read_state(result_root)["tasks"][old_task_id]["status"] == (
                "cancel_requested"
            )

            restart = _spawn(
                context,
                _base_spec(
                    "startup_recover_and_submit",
                    "restart",
                    tmp_path,
                    market_root,
                    database_url,
                    result_root,
                    old_task_id=old_task_id,
                    old_payload=_sample_a(),
                    old_key="bt22-cancel-requested",
                    new_payload=_sample_b(),
                    new_key="bt22-cancel-requested-next",
                ),
                controls,
                outputs,
            )
            recovered = _wait_output(restart, outputs, "restart")
            old_view = recovered["old_view"]
            assert old_view["status"] == 200
            _assert_cancelled(old_view["body"], before=before)
            old_replay = recovered["old_replay"]
            assert old_replay["status"] == 200
            assert old_replay["body"] == old_view["body"]
            new_submit = recovered["new_submit"]
            assert new_submit["status"] == 202
            new_task_id = new_submit["body"]["task_id"]
            assert new_task_id != old_task_id
            new_terminal = recovered["new_terminal"]
            assert new_terminal["status"] == "succeeded"
            run_id = new_terminal["run_id"]
            assert isinstance(run_id, str) and run_id
            old_after = recovered["old_after"]
            assert old_after["status"] == 200
            assert old_after["body"] == old_view["body"]
            listing = recovered["listing"]
            assert listing["status"] == 200
            assert [
                item["run_id"] for item in listing["body"]["items"]
            ] == [run_id]
            _assert_one_package(result_root, run_id)
            state = _read_state(result_root)
            assert state["active_task_id"] is None
            assert set(state["tasks"]) == {old_task_id, new_task_id}
            assert state["tasks"][old_task_id]["status"] == "cancelled"
            assert state["tasks"][old_task_id]["run_id"] is None
            assert state["tasks"][new_task_id]["status"] == "succeeded"
        finally:
            controls["release"].set()
            _terminate_if_alive(owner)
            _terminate_if_alive(canceller)
            _terminate_if_alive(restart)
