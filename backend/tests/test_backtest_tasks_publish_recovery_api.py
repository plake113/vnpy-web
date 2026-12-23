"""发布中断恢复验收测试（issue #136，BT23）。

通过独立进程共享同一临时结果根，只以公开 HTTP 接口、任务记录与可见结果验证：

- 写入发布意图后、原子改名之前强制退出，完整扫描确认无对应结果包时恢复为
  ``interrupted``（与进程仍在且明确发布失败的 ``failed`` 区分），不产生旧任务
  结果包、不暴露运行标识，名额释放后新提交可正常完成；
- 原子改名之后、成功记录写回之前强制退出，按发布意图校验唯一匹配的六类产物与
  清单摘要后补记 ``succeeded`` 并沿用原 ``run_id``，重复恢复不改变终态，原结果包
  仍只有一份且逐字节不变；
- 原执行者仍存活持有名额时另一进程启动不接管；原执行者退出后只读查询与只读
  重放不触发恢复，下一次提交在取得名额后先按实际结果收尾旧发布再受理新任务。
"""

from __future__ import annotations

import asyncio
import json
import multiprocessing
import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from httpx import ASGITransport, AsyncClient

from app.api.deps import get_db, get_market_store
from app.core.config import get_settings
from app.main import create_app, lifespan
from app.services.backtest.package import ARTIFACT_FILENAMES
from app.services.backtest.task_service import (
    BACKTEST_CANCEL_TOO_LATE,
    BACKTEST_TASK_INTERRUPTED,
)
from app.services.backtest.task_store import TASK_STATE_FILENAME
from tests.test_backtest_tasks_workflow_api import _sample_a
from tests.test_cli_backtest import seed_database
from tests.test_cli_backtest_p0_acceptance import write_parent_spec_market

SUBMIT_URL = "/api/v1/backtest-tasks"
RESULTS_URL = "/api/v1/backtests"
HEADER = "Idempotency-Key"
TERMINAL = {"succeeded", "failed", "cancelled", "interrupted"}
INTERRUPTED_REASON = "EXECUTION_PROCESS_EXITED"
EXIT_BEFORE_RENAME = 41
EXIT_AFTER_RENAME = 42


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


def _read_state(root: Path) -> dict[str, Any]:
    payload = json.loads((root / TASK_STATE_FILENAME).read_text(encoding="utf-8"))
    assert isinstance(payload, dict)
    return payload


def _state_bytes(root: Path) -> bytes:
    return (root / TASK_STATE_FILENAME).read_bytes()


def _visible_entries(root: Path) -> list[str]:
    return sorted(
        path.name for path in root.iterdir() if not path.name.startswith(".")
    )


def _snapshot_packages(root: Path) -> dict[str, dict[str, bytes]]:
    snapshot: dict[str, dict[str, bytes]] = {}
    for name in _visible_entries(root):
        package_dir = root / name
        snapshot[name] = {
            path.name: path.read_bytes()
            for path in sorted(package_dir.iterdir())
        }
    return snapshot


def _configure_worker_environment(spec: dict[str, Any]) -> None:
    os.chdir(spec["workdir"])
    os.environ["DATABASE_URL"] = spec["database_url"]
    os.environ["MARKET_ROOT"] = spec["market_root"]
    os.environ["BACKTEST_RESULT_ROOT"] = spec["result_root"]
    os.environ["BACKTEST_TASKS_ENABLED"] = "true"
    get_settings.cache_clear()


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
    deadline = asyncio.get_running_loop().time() + timeout
    last: dict[str, Any] | None = None
    while asyncio.get_running_loop().time() < deadline:
        response = await client.get(f"{SUBMIT_URL}/{task_id}")
        assert response.status_code == 200
        payload = response.json()
        assert isinstance(payload, dict)
        last = payload
        if payload["status"] in TERMINAL:
            return payload
        await asyncio.sleep(0.02)
    raise AssertionError(f"任务未在超时内进入终态：{last!r}")


def _patch_publish_boundary(
    crash_point: str,
    controls: Any,
    *,
    exit_code: int | None,
) -> None:
    """在原子发布边界注入强制退出（或暂停）点。"""
    from app.services.backtest import publish as publish_module

    def wait_then_die() -> None:
        controls["at_boundary"].set()
        if exit_code is None:
            # 暂停在边界等待外部终止，保持原始进程与执行名额存活。
            controls["owner_release"].wait(180)
            raise RuntimeError("边界暂停被意外释放")
        if not controls["crash_now"].wait(120):
            raise RuntimeError("等待强制退出指令超时")
        os._exit(exit_code)

    if crash_point == "before_rename":
        def paused_rename(source: Path, target: Path) -> None:
            wait_then_die()

        publish_module._rename_noreplace = paused_rename
        return

    real_publish_directory = publish_module._publish_directory

    def paused_publish_directory(
        temp_dir: Path,
        root: Path,
        package: Any,
    ) -> Path:
        target = real_publish_directory(temp_dir, root, package)
        wait_then_die()
        return target

    publish_module._publish_directory = paused_publish_directory


async def _owner_publish_crash(
    spec: dict[str, Any],
    controls: Any,
    outputs: Any,
) -> dict[str, Any]:
    _patch_publish_boundary(
        spec["crash_point"],
        controls,
        exit_code=spec["exit_code"],
    )
    application = _build_app()
    async with lifespan(application), _client(application) as client:
        submitted = await client.post(
            SUBMIT_URL,
            json=spec["payload"],
            headers={HEADER: spec["key"]},
        )
        assert submitted.status_code == 202, submitted.text
        payload = {
            "task_id": submitted.json()["task_id"],
            "submitted": _http(submitted),
        }
        outputs["owner"] = payload
        controls["recorded"].set()
        await asyncio.to_thread(controls["stop"].wait, 180)
        return payload


async def _startup_recover_worker(
    spec: dict[str, Any],
    controls: Any,
    outputs: Any,
) -> dict[str, Any]:
    application = _build_app()
    async with lifespan(application), _client(application) as client:
        old_view = await client.get(f"{SUBMIT_URL}/{spec['task_id']}")
        old_replay = await client.post(
            SUBMIT_URL,
            json=spec["old_payload"],
            headers={HEADER: spec["old_key"]},
        )
        result: dict[str, Any] = {
            "old_view": _http(old_view),
            "old_replay": _http(old_replay),
        }
        if spec.get("fetch_run_id"):
            result_detail = await client.get(
                f"{RESULTS_URL}/{spec['fetch_run_id']}"
            )
            result["result_detail"] = _http(result_detail)
        if spec.get("submit_new"):
            new_submit = await client.post(
                SUBMIT_URL,
                json=spec["new_payload"],
                headers={HEADER: spec["new_key"]},
            )
            assert new_submit.status_code == 202, new_submit.text
            new_id = new_submit.json()["task_id"]
            result["new_submit"] = _http(new_submit)
            result["new_terminal"] = await _poll_terminal(client, new_id)
            old_after = await client.get(f"{SUBMIT_URL}/{spec['task_id']}")
            old_replay_after = await client.post(
                SUBMIT_URL,
                json=spec["old_payload"],
                headers={HEADER: spec["old_key"]},
            )
            result["old_after"] = _http(old_after)
            result["old_replay_after"] = _http(old_replay_after)
            listing = await client.get(
                RESULTS_URL,
                params={"page": 1, "page_size": 20},
            )
            result["listing"] = _http(listing)
        return result


async def _observer_next_submit(
    spec: dict[str, Any],
    controls: Any,
    outputs: Any,
) -> dict[str, Any]:
    root = Path(spec["result_root"])
    application = _build_app()
    async with lifespan(application), _client(application) as client:
        before = await client.get(f"{SUBMIT_URL}/{spec['task_id']}")
        replay_before = await client.post(
            SUBMIT_URL,
            json=spec["old_payload"],
            headers={HEADER: spec["old_key"]},
        )
        cancel_before = await client.post(
            f"{SUBMIT_URL}/{spec['task_id']}/cancel"
        )
        outputs["observer"] = {
            "before": _http(before),
            "replay_before": _http(replay_before),
            "cancel_before": _http(cancel_before),
        }
        state_at_start = _state_bytes(root)
        controls["observer_ready"].set()
        assert await asyncio.to_thread(controls["owner_gone"].wait, 180)

        after_death = await client.get(f"{SUBMIT_URL}/{spec['task_id']}")
        replay_after_death = await client.post(
            SUBMIT_URL,
            json=spec["old_payload"],
            headers={HEADER: spec["old_key"]},
        )
        state_unchanged_after_queries = _state_bytes(root) == state_at_start

        new_submit = await client.post(
            SUBMIT_URL,
            json=spec["new_payload"],
            headers={HEADER: spec["new_key"]},
        )
        assert new_submit.status_code == 202, new_submit.text
        new_id = new_submit.json()["task_id"]
        new_terminal = await _poll_terminal(client, new_id)
        old_after = await client.get(f"{SUBMIT_URL}/{spec['task_id']}")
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
            "before": _http(before),
            "replay_before": _http(replay_before),
            "cancel_before": _http(cancel_before),
            "after_death": _http(after_death),
            "replay_after_death": _http(replay_after_death),
            "state_unchanged_after_queries": state_unchanged_after_queries,
            "new_submit": _http(new_submit),
            "new_terminal": new_terminal,
            "old_after_submit": _http(old_after),
            "old_replay_after_submit": _http(old_replay_after),
            "listing": _http(listing),
        }


async def _run_worker(
    spec: dict[str, Any],
    controls: Any,
    outputs: Any,
) -> dict[str, Any] | None:
    mode = spec["mode"]
    if mode == "owner_publish_crash":
        return await _owner_publish_crash(spec, controls, outputs)
    if mode == "startup_recover":
        return await _startup_recover_worker(spec, controls, outputs)
    if mode == "observer_next_submit":
        return await _observer_next_submit(spec, controls, outputs)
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


def _wait_crash(process: Any, exit_code: int, *, timeout: float = 180.0) -> None:
    process.join(timeout)
    if process.is_alive():
        process.terminate()
        process.join(10)
        raise AssertionError("强制退出子进程未在超时内结束")
    assert process.exitcode == exit_code, (
        f"子进程未按预期强制退出 exitcode={process.exitcode}"
    )


def _terminate_if_alive(process: Any | None) -> None:
    if process is None or not process.is_alive():
        return
    process.terminate()
    process.join(10)


def _assert_interrupted(view: dict[str, Any], *, before: dict[str, Any]) -> None:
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


def test_forced_exit_before_rename_recovers_publishing_task_interrupted(
    tmp_path: Path,
) -> None:
    market_root, database_url, result_root = _prepare_workspace(tmp_path)
    context = multiprocessing.get_context("spawn")
    with context.Manager() as manager:
        controls = {
            "at_boundary": manager.Event(),
            "crash_now": manager.Event(),
            "recorded": manager.Event(),
            "stop": manager.Event(),
        }
        outputs = manager.dict()
        owner = recovery = None
        try:
            owner = _spawn(
                context,
                _base_spec(
                    "owner_publish_crash",
                    "owner",
                    tmp_path,
                    market_root,
                    database_url,
                    result_root,
                    crash_point="before_rename",
                    exit_code=EXIT_BEFORE_RENAME,
                    payload=_sample_a(),
                    key="bt23-before-rename",
                ),
                controls,
                outputs,
            )
            assert controls["recorded"].wait(120)
            assert controls["at_boundary"].wait(120)
            owner_output = dict(outputs["owner"])
            task_id = owner_output["task_id"]
            controls["crash_now"].set()
            _wait_crash(owner, EXIT_BEFORE_RENAME)
            owner = None

            # 强制退出发生在重命名前：没有可见结果包，最多留下隐藏临时目录。
            assert _visible_entries(result_root) == []
            state_before = _read_state(result_root)
            assert state_before["tasks"][task_id]["status"] == "publishing"
            assert state_before["tasks"][task_id]["run_id"] is None
            assert state_before["active_task_id"] == task_id

            recovery = _spawn(
                context,
                _base_spec(
                    "startup_recover",
                    "recovery",
                    tmp_path,
                    market_root,
                    database_url,
                    result_root,
                    task_id=task_id,
                    old_payload=_sample_a(),
                    old_key="bt23-before-rename",
                    submit_new=True,
                    new_payload=_sample_b(),
                    new_key="bt23-after-interrupted",
                ),
                controls,
                outputs,
            )
            recovered = _wait_output(recovery, outputs, "recovery")
            recovery = None
        finally:
            _terminate_if_alive(owner)
            _terminate_if_alive(recovery)

    old_view = recovered["old_view"]
    assert old_view["status"] == 200
    body = old_view["body"]
    assert body["task_id"] == task_id
    assert body["status"] == "interrupted"
    assert body["stage"] == "publishing"
    assert body["run_id"] is None
    assert body["can_cancel"] is False
    assert body["recovery_required"] is False
    assert body["started_at"] is not None
    assert body["finished_at"] is not None
    assert body["error"]["code"] == BACKTEST_TASK_INTERRUPTED
    assert body["error"]["details"] == {"reason": INTERRUPTED_REASON}
    assert body["request"] == owner_output["submitted"]["body"]["request"]

    old_replay = recovered["old_replay"]
    assert old_replay["status"] == 200
    assert old_replay["body"] == body

    new_submit = recovered["new_submit"]
    assert new_submit["status"] == 202
    new_terminal = recovered["new_terminal"]
    assert new_terminal["status"] == "succeeded"
    assert new_terminal["run_id"]
    old_after = recovered["old_after"]
    assert old_after["status"] == 200
    assert old_after["body"] == body
    old_replay_after = recovered["old_replay_after"]
    assert old_replay_after["status"] == 200
    assert old_replay_after["body"] == body

    listing = recovered["listing"]
    assert listing["status"] == 200
    item_ids = [item["run_id"] for item in listing["body"]["items"]]
    assert item_ids == [new_terminal["run_id"]]
    visible = _visible_entries(result_root)
    assert len(visible) == 1
    assert new_terminal["run_id"] in visible[0]


def test_forced_exit_after_rename_recovers_publishing_task_succeeded_with_same_package(
    tmp_path: Path,
) -> None:
    market_root, database_url, result_root = _prepare_workspace(tmp_path)
    context = multiprocessing.get_context("spawn")
    with context.Manager() as manager:
        controls = {
            "at_boundary": manager.Event(),
            "crash_now": manager.Event(),
            "recorded": manager.Event(),
            "stop": manager.Event(),
        }
        outputs = manager.dict()
        owner = first_recovery = second_recovery = None
        try:
            owner = _spawn(
                context,
                _base_spec(
                    "owner_publish_crash",
                    "owner",
                    tmp_path,
                    market_root,
                    database_url,
                    result_root,
                    crash_point="after_rename",
                    exit_code=EXIT_AFTER_RENAME,
                    payload=_sample_a(),
                    key="bt23-after-rename",
                ),
                controls,
                outputs,
            )
            assert controls["recorded"].wait(120)
            assert controls["at_boundary"].wait(120)
            owner_output = dict(outputs["owner"])
            task_id = owner_output["task_id"]
            controls["crash_now"].set()
            _wait_crash(owner, EXIT_AFTER_RENAME)
            owner = None
        finally:
            _terminate_if_alive(owner)

    visible = _visible_entries(result_root)
    assert len(visible) == 1
    package_dir = result_root / visible[0]
    assert sorted(path.name for path in package_dir.iterdir()) == sorted(
        ARTIFACT_FILENAMES
    )
    manifest = json.loads(
        (package_dir / "manifest.json").read_text(encoding="utf-8")
    )
    original_run_id = manifest["run_id"]
    assert isinstance(original_run_id, str) and original_run_id
    snapshot_before_recovery = _snapshot_packages(result_root)

    state = _read_state(result_root)
    assert state["tasks"][task_id]["status"] == "publishing"
    assert state["tasks"][task_id]["run_id"] is None
    assert state["tasks"][task_id]["publish_intent"]["run_id"] == original_run_id
    assert state["active_task_id"] == task_id

    with context.Manager() as manager:
        controls = {
            "at_boundary": manager.Event(),
            "crash_now": manager.Event(),
            "recorded": manager.Event(),
            "stop": manager.Event(),
        }
        outputs = manager.dict()
        try:
            first_recovery = _spawn(
                context,
                _base_spec(
                    "startup_recover",
                    "first",
                    tmp_path,
                    market_root,
                    database_url,
                    result_root,
                    task_id=task_id,
                    old_payload=_sample_a(),
                    old_key="bt23-after-rename",
                    fetch_run_id=original_run_id,
                ),
                controls,
                outputs,
            )
            first = _wait_output(first_recovery, outputs, "first")
            first_recovery = None
        finally:
            _terminate_if_alive(first_recovery)

        first_view = first["old_view"]
        assert first_view["status"] == 200
        body = first_view["body"]
        assert body["task_id"] == task_id
        assert body["status"] == "succeeded"
        assert body["stage"] == "publishing"
        assert body["run_id"] == original_run_id
        assert body["error"] is None
        assert body["can_cancel"] is False
        assert body["recovery_required"] is False
        assert body["finished_at"] is not None
        assert body["request"] == owner_output["submitted"]["body"]["request"]
        assert first["old_replay"]["status"] == 200
        assert first["old_replay"]["body"] == body
        result_detail = first["result_detail"]
        assert result_detail["status"] == 200
        assert result_detail["body"]["run_id"] == original_run_id

        assert _snapshot_packages(result_root) == snapshot_before_recovery
        state_after_first = _state_bytes(result_root)

        try:
            second_recovery = _spawn(
                context,
                _base_spec(
                    "startup_recover",
                    "second",
                    tmp_path,
                    market_root,
                    database_url,
                    result_root,
                    task_id=task_id,
                    old_payload=_sample_a(),
                    old_key="bt23-after-rename",
                    fetch_run_id=original_run_id,
                ),
                controls,
                outputs,
            )
            second = _wait_output(second_recovery, outputs, "second")
            second_recovery = None
        finally:
            _terminate_if_alive(second_recovery)

        assert second["old_view"]["status"] == 200
        assert second["old_view"]["body"] == body
        assert second["old_replay"]["status"] == 200
        assert second["old_replay"]["body"] == body
        assert _state_bytes(result_root) == state_after_first
        assert _snapshot_packages(result_root) == snapshot_before_recovery
        assert _visible_entries(result_root) == visible


def test_next_submission_recovers_publishing_task_after_forced_exit(
    tmp_path: Path,
) -> None:
    market_root, database_url, result_root = _prepare_workspace(tmp_path)
    context = multiprocessing.get_context("spawn")
    with context.Manager() as manager:
        controls = {
            "at_boundary": manager.Event(),
            "crash_now": manager.Event(),
            "recorded": manager.Event(),
            "stop": manager.Event(),
            "owner_release": manager.Event(),
            "observer_ready": manager.Event(),
            "owner_gone": manager.Event(),
        }
        outputs = manager.dict()
        owner = observer = None
        try:
            owner = _spawn(
                context,
                _base_spec(
                    "owner_publish_crash",
                    "owner",
                    tmp_path,
                    market_root,
                    database_url,
                    result_root,
                    crash_point="before_rename",
                    exit_code=None,
                    payload=_sample_a(),
                    key="bt23-paused-before-rename",
                ),
                controls,
                outputs,
            )
            assert controls["recorded"].wait(120)
            assert controls["at_boundary"].wait(120)
            owner_output = dict(outputs["owner"])
            task_id = owner_output["task_id"]

            observer = _spawn(
                context,
                _base_spec(
                    "observer_next_submit",
                    "observer",
                    tmp_path,
                    market_root,
                    database_url,
                    result_root,
                    task_id=task_id,
                    old_payload=_sample_a(),
                    old_key="bt23-paused-before-rename",
                    new_payload=_sample_b(),
                    new_key="bt23-next-after-publishing-crash",
                ),
                controls,
                outputs,
            )
            assert controls["observer_ready"].wait(120)
            observer_partial = dict(outputs["observer"])
            state_while_owner_alive = _state_bytes(result_root)

            owner.terminate()
            owner.join(10)
            assert not owner.is_alive()
            assert owner.exitcode != 0
            owner = None
            assert _state_bytes(result_root) == state_while_owner_alive
            controls["owner_gone"].set()

            result = _wait_output(observer, outputs, "observer")
            observer = None
        finally:
            _terminate_if_alive(owner)
            _terminate_if_alive(observer)

    before_http = observer_partial["before"]
    assert before_http["status"] == 200
    before = before_http["body"]
    assert before["task_id"] == task_id
    assert before["status"] == "publishing"
    assert before["stage"] == "publishing"
    assert before["run_id"] is None
    assert before["can_cancel"] is False
    assert observer_partial["replay_before"]["status"] == 200
    assert observer_partial["replay_before"]["body"] == before
    cancel = observer_partial["cancel_before"]
    assert cancel["status"] == 409
    assert cancel["body"]["error"]["code"] == BACKTEST_CANCEL_TOO_LATE

    after_death = result["after_death"]
    assert after_death["status"] == 200
    assert after_death["body"] == before
    replay_after_death = result["replay_after_death"]
    assert replay_after_death["status"] == 200
    assert replay_after_death["body"] == before
    assert result["state_unchanged_after_queries"] is True

    assert result["new_submit"]["status"] == 202
    new_terminal = result["new_terminal"]
    assert new_terminal["status"] == "succeeded"
    assert new_terminal["run_id"]
    old_after = result["old_after_submit"]
    assert old_after["status"] == 200
    _assert_interrupted(old_after["body"], before=before)
    old_replay_after = result["old_replay_after_submit"]
    assert old_replay_after["status"] == 200
    assert old_replay_after["body"] == old_after["body"]

    listing = result["listing"]
    assert listing["status"] == 200
    assert [item["run_id"] for item in listing["body"]["items"]] == [
        new_terminal["run_id"]
    ]
    visible = _visible_entries(result_root)
    assert len(visible) == 1
    assert new_terminal["run_id"] in visible[0]
