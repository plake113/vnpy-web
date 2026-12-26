"""任务状态记录损坏保护与原子刷新边界验收测试（issue #138，BT25）。

以独立进程共享同一临时结果根、经公开 HTTP 接口与可见结果验证：

- 任务状态文件损坏、未知 schema / 版本、重复键或非法状态路径（目录 / 符号链接）
  时，新提交、旧键重放与任务查询均返回 ``503 BACKTEST_TASK_STORAGE_UNAVAILABLE``，
  不把原内容覆盖为空集合，不回退其他目录，原只读结果接口仍可使用；
- 在状态临时文件刷新（``fsync``）后与原子替换（``os.replace``）后的边界强制退出
  进程：恢复后只能观察到完整旧版或完整新版，不出现半截状态；已受理提交键与任务
  保持对应，终态与去重记录不丢失，崩溃键未被确认时可按新任务重新受理。
"""

from __future__ import annotations

import asyncio
import copy
import json
import multiprocessing
import os
import shutil
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.deps import get_db, get_market_store
from app.core.config import get_settings
from app.main import create_app, lifespan
from app.services.backtest import task_store as task_store_module
from app.services.backtest.task_service import BACKTEST_TASK_INTERRUPTED
from app.services.backtest.task_store import (
    TASK_STATE_FILENAME,
    TASK_STATE_TEMP_PREFIX,
    BacktestTaskState,
    BacktestTaskStore,
    TaskStatus,
    TaskStoreError,
)
from app.services.backtest.task_submission import (
    BACKTEST_TASK_STORAGE_UNAVAILABLE,
)
from tests.test_cli_backtest import seed_database
from tests.test_cli_backtest_p0_acceptance import write_parent_spec_market

SUBMIT_URL = "/api/v1/backtest-tasks"
RESULTS_URL = "/api/v1/backtests"
HEADER = "Idempotency-Key"
TERMINAL = {"succeeded", "failed", "cancelled", "interrupted"}
BASELINE_KEY = "bt25-baseline-key"
NEW_KEY = "bt25-new-key"
AFTER_FLUSH_EXIT = 51
AFTER_REPLACE_EXIT = 52
STATE_TREE_SENTINEL = b"bt25-sentinel-state-directory"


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
        "slippage": "0",
        "fee_per_unit": "0",
    }
    payload.update(overrides)
    return payload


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
        raise AssertionError("任务与结果请求不应访问请求级数据库")
        yield  # pragma: no cover

    def forbidden_market_store() -> object:
        raise AssertionError("任务与结果请求不应访问请求级行情库")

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


def _page_summary(response: Any) -> dict[str, Any]:
    payload = response.json()
    assert isinstance(payload, dict)
    return {
        "status": response.status_code,
        "total": payload.get("total"),
        "items_count": len(payload.get("items", []))
        if isinstance(payload.get("items"), list)
        else None,
    }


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
        assert response.status_code == 200, response.text
        payload = response.json()
        assert isinstance(payload, dict)
        last = payload
        if payload["status"] in TERMINAL:
            return payload
        await asyncio.sleep(0.02)
    raise AssertionError(f"任务未在超时内进入终态：{last!r}")


def _install_controlled_executor(application: Any) -> None:
    """注入不执行计算的执行器，固定受理边界并避免额外结果包。"""
    application.state.backtest_task_executor = lambda handle: None


async def _baseline_worker(spec: dict[str, Any]) -> dict[str, Any]:
    application = _build_app()
    async with lifespan(application), _client(application) as client:
        submitted = await client.post(
            SUBMIT_URL,
            json=spec["payload"],
            headers={HEADER: spec["key"]},
        )
        assert submitted.status_code == 202, submitted.text
        task_id = submitted.json()["task_id"]
        terminal = await _poll_terminal(client, task_id)
        listing = await client.get(
            RESULTS_URL,
            params={"page": 1, "page_size": 20},
        )
        return {
            "submit": _http(submitted),
            "task_id": task_id,
            "terminal": terminal,
            "listing": _page_summary(listing),
        }


async def _corrupt_probe_worker(spec: dict[str, Any]) -> dict[str, Any]:
    application = _build_app()
    _install_controlled_executor(application)
    run_id = spec["run_id"]
    async with lifespan(application), _client(application) as client:
        listing = await client.get(
            RESULTS_URL,
            params={"page": 1, "page_size": 20},
        )
        detail = await client.get(f"{RESULTS_URL}/{run_id}")
        daily = await client.get(
            f"{RESULTS_URL}/{run_id}/daily",
            params={"page": 1, "page_size": 50},
        )
        positions = await client.get(
            f"{RESULTS_URL}/{run_id}/positions",
            params={"page": 1, "page_size": 50},
        )
        executions = await client.get(
            f"{RESULTS_URL}/{run_id}/executions",
            params={"page": 1, "page_size": 50},
        )
        trades = await client.get(
            f"{RESULTS_URL}/{run_id}/trades",
            params={"page": 1, "page_size": 50},
        )
        comparison = await client.get(
            f"{RESULTS_URL}/compare",
            params={"base_run_id": run_id, "candidate_run_id": run_id},
        )
        new_submit = await client.post(
            SUBMIT_URL,
            json=spec["new_payload"],
            headers={HEADER: spec["new_key"]},
        )
        old_replay = await client.post(
            SUBMIT_URL,
            json=spec["old_payload"],
            headers={HEADER: spec["old_key"]},
        )
        old_task = await client.get(f"{SUBMIT_URL}/{spec['old_task_id']}")
        return {
            "listing": _page_summary(listing),
            "detail": _http(detail),
            "daily": _page_summary(daily),
            "positions": _page_summary(positions),
            "executions": _page_summary(executions),
            "trades": _page_summary(trades),
            "comparison": _http(comparison),
            "new_submit": _http(new_submit),
            "old_replay": _http(old_replay),
            "old_task": _http(old_task),
        }


async def _verify_baseline_worker(spec: dict[str, Any]) -> dict[str, Any]:
    application = _build_app()
    _install_controlled_executor(application)
    async with lifespan(application), _client(application) as client:
        detail = await client.get(f"{SUBMIT_URL}/{spec['old_task_id']}")
        replay = await client.post(
            SUBMIT_URL,
            json=spec["old_payload"],
            headers={HEADER: spec["old_key"]},
        )
        result = await client.get(f"{RESULTS_URL}/{spec['run_id']}")
        return {
            "detail": _http(detail),
            "replay": _http(replay),
            "result": _http(result),
        }


async def _crash_submit_worker(spec: dict[str, Any]) -> dict[str, Any]:
    application = _build_app()
    _install_controlled_executor(application)
    async with lifespan(application), _client(application) as client:
        baseline = await client.get(f"{SUBMIT_URL}/{spec['old_task_id']}")
        assert baseline.status_code == 200, baseline.text
        real_fsync = task_store_module.os.fsync
        real_replace = task_store_module.os.replace
        exit_code = spec["exit_code"]
        if spec["crash_point"] == "after_flush":

            def crashing_fsync(fd: int) -> None:
                real_fsync(fd)
                os._exit(exit_code)

            task_store_module.os.fsync = crashing_fsync
        else:

            def crashing_replace(src: Any, dst: Any) -> None:
                if Path(dst).name == TASK_STATE_FILENAME:
                    real_replace(src, dst)
                    os._exit(exit_code)
                real_replace(src, dst)

            task_store_module.os.replace = crashing_replace
        try:
            response = await client.post(
                SUBMIT_URL,
                json=spec["payload"],
                headers={HEADER: spec["key"]},
            )
        finally:
            task_store_module.os.fsync = real_fsync
            task_store_module.os.replace = real_replace
        raise AssertionError(f"强制退出点未触发：{response.status_code} {response.text}")


async def _observer_after_crash_worker(spec: dict[str, Any]) -> dict[str, Any]:
    application = _build_app()
    _install_controlled_executor(application)
    run_id = spec["run_id"]
    async with lifespan(application), _client(application) as client:
        old_before = await client.get(f"{SUBMIT_URL}/{spec['old_task_id']}")
        old_replay = await client.post(
            SUBMIT_URL,
            json=spec["old_payload"],
            headers={HEADER: spec["old_key"]},
        )
        result = await client.get(f"{RESULTS_URL}/{run_id}")
        listing = await client.get(
            RESULTS_URL,
            params={"page": 1, "page_size": 20},
        )
        output: dict[str, Any] = {
            "old_before": _http(old_before),
            "old_replay": _http(old_replay),
            "result": _http(result),
            "listing": _page_summary(listing),
        }
        if spec["case"] == "after_flush":
            new_submit = await client.post(
                SUBMIT_URL,
                json=spec["new_payload"],
                headers={HEADER: spec["new_key"]},
            )
            new_body = new_submit.json()
            new_task_id = new_body.get("task_id")
            cancel: dict[str, Any] | None = None
            new_detail: dict[str, Any] | None = None
            if new_submit.status_code == 202 and isinstance(new_task_id, str):
                new_detail = _http(
                    await client.get(f"{SUBMIT_URL}/{new_task_id}")
                )
                cancel = _http(
                    await client.post(f"{SUBMIT_URL}/{new_task_id}/cancel")
                )
            output.update(
                {
                    "new_submit": _http(new_submit),
                    "new_detail": new_detail,
                    "cancel": cancel,
                }
            )
        else:
            new_replay = await client.post(
                SUBMIT_URL,
                json=spec["new_payload"],
                headers={HEADER: spec["new_key"]},
            )
            replay_body = new_replay.json()
            task_id = replay_body.get("task_id")
            new_detail: dict[str, Any] | None = None
            new_replay_again: dict[str, Any] | None = None
            if isinstance(task_id, str):
                new_detail = _http(
                    await client.get(f"{SUBMIT_URL}/{task_id}")
                )
                new_replay_again = _http(
                    await client.post(
                        SUBMIT_URL,
                        json=spec["new_payload"],
                        headers={HEADER: spec["new_key"]},
                    )
                )
            output.update(
                {
                    "new_replay": _http(new_replay),
                    "new_detail": new_detail,
                    "new_replay_again": new_replay_again,
                }
            )
        old_after = await client.get(f"{SUBMIT_URL}/{spec['old_task_id']}")
        output["old_after"] = _http(old_after)
        return output


def _worker_entry(spec: dict[str, Any], outputs: Any) -> None:
    try:
        _configure_worker_environment(spec)
        mode = spec["mode"]
        if mode == "baseline":
            result = asyncio.run(_baseline_worker(spec))
        elif mode == "corrupt_probe":
            result = asyncio.run(_corrupt_probe_worker(spec))
        elif mode == "verify_baseline":
            result = asyncio.run(_verify_baseline_worker(spec))
        elif mode == "crash_submit":
            result = asyncio.run(_crash_submit_worker(spec))
        elif mode == "observer_after_crash":
            result = asyncio.run(_observer_after_crash_worker(spec))
        else:
            raise AssertionError(f"未知 worker mode：{mode!r}")
        outputs[spec["worker_id"]] = result
    except BaseException as exc:  # noqa: BLE001 - 把子进程失败回传给父进程断言
        outputs[spec["worker_id"]] = {
            "error": f"{type(exc).__name__}: {exc}",
        }
        raise


def _spec(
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


def _run_worker(
    context: Any,
    outputs: Any,
    spec: dict[str, Any],
    *,
    timeout: float = 180.0,
) -> dict[str, Any]:
    process = context.Process(target=_worker_entry, args=(spec, outputs))
    process.start()
    process.join(timeout)
    if process.is_alive():
        process.terminate()
        process.join(10)
        raise AssertionError(f"子进程未在超时内结束：{spec['worker_id']}")
    output = outputs.get(spec["worker_id"])
    if isinstance(output, dict) and "error" in output:
        raise AssertionError(f"子进程失败：{output['error']}")
    assert process.exitcode == 0, (
        f"子进程失败 worker={spec['worker_id']} exitcode={process.exitcode}"
    )
    assert isinstance(output, dict)
    return dict(output)


def _run_crash_worker(
    context: Any,
    outputs: Any,
    spec: dict[str, Any],
    *,
    timeout: float = 180.0,
) -> None:
    process = context.Process(target=_worker_entry, args=(spec, outputs))
    process.start()
    process.join(timeout)
    if process.is_alive():
        process.terminate()
        process.join(10)
        raise AssertionError("强制退出子进程未在超时内结束")
    if spec["worker_id"] in outputs:
        raise AssertionError(f"强制退出前子进程失败：{dict(outputs)[spec['worker_id']]!r}")
    assert process.exitcode == spec["exit_code"], (
        f"子进程未按预期强制退出 exitcode={process.exitcode} "
        f"expected={spec['exit_code']}"
    )


def _snapshot_packages(root: Path) -> dict[str, dict[str, bytes]]:
    snapshot: dict[str, dict[str, bytes]] = {}
    for path in sorted(root.iterdir(), key=lambda item: item.name):
        if path.name.startswith(".") or not path.is_dir():
            continue
        snapshot[path.name] = {
            child.name: child.read_bytes()
            for child in sorted(path.iterdir(), key=lambda item: item.name)
            if child.is_file()
        }
    return snapshot


def _tree_snapshot(root: Path) -> list[tuple[str, str, bytes | str]]:
    items: list[tuple[str, str, bytes | str]] = []
    for path in sorted(root.rglob("*"), key=lambda item: str(item)):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            items.append((relative, "symlink", os.readlink(path)))
        elif path.is_dir():
            items.append((relative, "dir", b""))
        else:
            items.append((relative, "file", path.read_bytes()))
    return items


def _top_level_entries(root: Path) -> list[str]:
    return sorted(path.name for path in root.iterdir())


def _state_variants(
    baseline_state: bytes,
    old_task_id: str,
) -> list[tuple[str, bytes]]:
    payload = json.loads(baseline_state.decode("utf-8"))
    assert isinstance(payload, dict)

    def dump(data: dict[str, Any]) -> bytes:
        return json.dumps(
            data,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        ).encode("utf-8")

    variants: list[tuple[str, bytes]] = [
        (
            "malformed_json",
            b'{"schema": "backtest.tasks", "schema_version": 2, "tasks": {',
        ),
    ]

    for field, bad_value in (("strategy_id", None), ("min_trade_unit", True)):
        invalid = copy.deepcopy(payload)
        request = invalid["tasks"][old_task_id]["request"]
        if bad_value is None:
            del request[field]
        else:
            request[field] = bad_value
        variants.append((f"invalid_request_{field}", dump(invalid)))

    unknown_version = copy.deepcopy(payload)
    unknown_version["schema_version"] = 999
    variants.append(("unknown_schema_version", dump(unknown_version)))

    unknown_schema = copy.deepcopy(payload)
    unknown_schema["schema"] = "backtest.tasks.future"
    variants.append(("unknown_schema", dump(unknown_schema)))

    baseline_text = baseline_state.decode("utf-8")
    needle = '"schema": "backtest.tasks"'
    assert baseline_text.count(needle) == 1
    duplicate_key_text = baseline_text.replace(
        needle,
        f'{needle},\n  "schema": "backtest.tasks"',
        1,
    )
    variants.append(("duplicate_json_key", duplicate_key_text.encode("utf-8")))

    duplicate_submission = copy.deepcopy(payload)
    duplicate_id = "bt25-duplicate-task-record"
    record = copy.deepcopy(duplicate_submission["tasks"][old_task_id])
    record["task_id"] = duplicate_id
    duplicate_submission["tasks"][duplicate_id] = record
    variants.append(
        ("duplicate_submission_key", dump(duplicate_submission))
    )
    return variants


def _assert_storage_unavailable(response: dict[str, Any]) -> None:
    assert response["status"] == 503, response
    body = response["body"]
    assert isinstance(body, dict)
    error = body.get("error")
    assert isinstance(error, dict)
    assert error.get("code") == BACKTEST_TASK_STORAGE_UNAVAILABLE, error


def _assert_corrupt_probe(
    worker: dict[str, Any],
    result_root: Path,
    run_id: str,
) -> None:
    assert worker["listing"]["status"] == 200, worker["listing"]
    assert worker["listing"]["items_count"] == 1, worker["listing"]
    assert worker["detail"]["status"] == 200, worker["detail"]
    assert worker["detail"]["body"]["run_id"] == run_id
    assert worker["daily"]["status"] == 200
    assert worker["daily"]["total"] == 24
    assert worker["positions"]["status"] == 200
    assert (worker["positions"]["total"] or 0) >= 1
    assert worker["executions"]["status"] == 200
    assert worker["executions"]["total"] == 1
    assert worker["trades"]["status"] == 200
    assert worker["trades"]["total"] == 0
    assert worker["comparison"]["status"] == 200, worker["comparison"]
    assert worker["comparison"]["body"]["status"] == "comparable"
    for key in ("new_submit", "old_replay", "old_task"):
        response = worker[key]
        _assert_storage_unavailable(response)
    serialized = json.dumps(worker, ensure_ascii=False)
    assert str(result_root) not in serialized


@pytest.fixture
def baseline_workspace(
    tmp_path: Path,
) -> dict[str, Any]:
    market_root, database_url, result_root = _prepare_workspace(tmp_path)
    context = multiprocessing.get_context("spawn")
    with context.Manager() as manager:
        outputs = manager.dict()
        worker = _run_worker(
            context,
            outputs,
            _spec(
                "baseline",
                "baseline",
                tmp_path,
                market_root,
                database_url,
                result_root,
                payload=_sample_a(),
                key=BASELINE_KEY,
            ),
        )
    assert worker["submit"]["status"] == 202
    terminal = worker["terminal"]
    assert terminal["status"] == "succeeded", terminal
    assert worker["listing"]["status"] == 200
    assert worker["listing"]["total"] == 1
    run_id = terminal["run_id"]
    assert isinstance(run_id, str) and run_id
    return {
        "tmp_path": tmp_path,
        "market_root": market_root,
        "database_url": database_url,
        "result_root": result_root,
        "task_id": worker["task_id"],
        "run_id": run_id,
        "state_bytes": (result_root / TASK_STATE_FILENAME).read_bytes(),
        "packages": _snapshot_packages(result_root),
    }


def test_corrupt_or_invalid_state_rejects_writes_and_keeps_results(
    baseline_workspace: dict[str, Any],
) -> None:
    tmp_path = baseline_workspace["tmp_path"]
    market_root = baseline_workspace["market_root"]
    database_url = baseline_workspace["database_url"]
    result_root = baseline_workspace["result_root"]
    old_task_id = baseline_workspace["task_id"]
    run_id = baseline_workspace["run_id"]
    baseline_state = baseline_workspace["state_bytes"]
    packages = baseline_workspace["packages"]
    state_path = result_root / TASK_STATE_FILENAME
    context = multiprocessing.get_context("spawn")

    with context.Manager() as manager:
        outputs = manager.dict()

        def probe() -> dict[str, Any]:
            return _run_worker(
                context,
                outputs,
                _spec(
                    "corrupt_probe",
                    "corrupt-probe",
                    tmp_path,
                    market_root,
                    database_url,
                    result_root,
                    run_id=run_id,
                    old_task_id=old_task_id,
                    old_key=BASELINE_KEY,
                    old_payload=_sample_a(),
                    new_key=NEW_KEY,
                    new_payload=_sample_b(),
                ),
            )

        for name, corrupt_bytes in _state_variants(baseline_state, old_task_id):
            state_path.write_bytes(corrupt_bytes)
            before_tree = _tree_snapshot(result_root)
            before_parent = _top_level_entries(tmp_path)
            worker = probe()
            _assert_corrupt_probe(worker, result_root, run_id)
            assert _tree_snapshot(result_root) == before_tree, name
            assert _top_level_entries(tmp_path) == before_parent, name
            state_path.write_bytes(baseline_state)

        # 非法状态路径：目录。
        state_path.unlink()
        state_path.mkdir()
        sentinel = state_path / "sentinel.bin"
        sentinel.write_bytes(STATE_TREE_SENTINEL)
        before_tree = _tree_snapshot(result_root)
        before_parent = _top_level_entries(tmp_path)
        worker = probe()
        _assert_corrupt_probe(worker, result_root, run_id)
        assert _tree_snapshot(result_root) == before_tree
        assert _top_level_entries(tmp_path) == before_parent
        assert sentinel.read_bytes() == STATE_TREE_SENTINEL
        shutil.rmtree(state_path)
        state_path.write_bytes(baseline_state)

        # 非法状态路径：指向结果根外的符号链接（不得跟随、替换或改写目标）。
        outside = tmp_path / "outside-state.json"
        outside.write_bytes(baseline_state)
        state_path.unlink()
        symlink_supported = True
        try:
            state_path.symlink_to(outside)
        except (OSError, NotImplementedError):
            symlink_supported = False
            state_path.write_bytes(baseline_state)
        if symlink_supported:
            before_tree = _tree_snapshot(result_root)
            before_parent = _top_level_entries(tmp_path)
            outside_before = outside.read_bytes()
            worker = probe()
            _assert_corrupt_probe(worker, result_root, run_id)
            assert _tree_snapshot(result_root) == before_tree
            assert _top_level_entries(tmp_path) == before_parent
            assert state_path.is_symlink()
            assert os.readlink(state_path) == str(outside)
            assert outside.read_bytes() == outside_before
            state_path.unlink()
            state_path.write_bytes(baseline_state)
        outside.unlink()

        # 恢复原状态后历史仍可查、原提交键仍指向原任务。
        verified = _run_worker(
            context,
            outputs,
            _spec(
                "verify_baseline",
                "verify-baseline",
                tmp_path,
                market_root,
                database_url,
                result_root,
                run_id=run_id,
                old_task_id=old_task_id,
                old_key=BASELINE_KEY,
                old_payload=_sample_a(),
            ),
        )
    assert verified["detail"]["status"] == 200
    assert verified["detail"]["body"]["task_id"] == old_task_id
    assert verified["detail"]["body"]["status"] == "succeeded"
    assert verified["detail"]["body"]["run_id"] == run_id
    assert verified["replay"]["status"] == 200
    assert verified["replay"]["body"]["task_id"] == old_task_id
    assert verified["replay"]["body"]["status"] == "succeeded"
    assert verified["result"]["status"] == 200
    assert verified["result"]["body"]["run_id"] == run_id
    assert state_path.read_bytes() == baseline_state
    assert _snapshot_packages(result_root) == packages


@pytest.mark.parametrize(
    ("case", "exit_code"),
    [
        ("after_flush", AFTER_FLUSH_EXIT),
        ("after_replace", AFTER_REPLACE_EXIT),
    ],
)
def test_forced_exit_at_state_boundaries_recovers_complete_version(
    baseline_workspace: dict[str, Any],
    case: str,
    exit_code: int,
) -> None:
    tmp_path = baseline_workspace["tmp_path"]
    market_root = baseline_workspace["market_root"]
    database_url = baseline_workspace["database_url"]
    result_root = baseline_workspace["result_root"]
    old_task_id = baseline_workspace["task_id"]
    run_id = baseline_workspace["run_id"]
    baseline_state = baseline_workspace["state_bytes"]
    packages = baseline_workspace["packages"]
    state_path = result_root / TASK_STATE_FILENAME
    context = multiprocessing.get_context("spawn")

    with context.Manager() as manager:
        outputs = manager.dict()
        _run_crash_worker(
            context,
            outputs,
            _spec(
                "crash_submit",
                "crasher",
                tmp_path,
                market_root,
                database_url,
                result_root,
                crash_point=case,
                exit_code=exit_code,
                old_task_id=old_task_id,
                key=NEW_KEY,
                payload=_sample_b(),
            ),
        )

        temp_files = sorted(
            result_root.glob(f"{TASK_STATE_TEMP_PREFIX}*.tmp")
        )
        if case == "after_flush":
            assert state_path.read_bytes() == baseline_state
            assert len(temp_files) == 1
            flushed = json.loads(temp_files[0].read_text(encoding="utf-8"))
            new_records = [
                record
                for record in flushed["tasks"].values()
                if record["submission_key"] == NEW_KEY
            ]
            assert len(new_records) == 1
            assert new_records[0]["status"] == "accepted"
            assert flushed["submissions"][NEW_KEY] == new_records[0]["task_id"]
            assert set(flushed["tasks"]) == {
                old_task_id,
                new_records[0]["task_id"],
            }
            visible_state = BacktestTaskStore(result_root).load_state()
            assert set(visible_state.tasks) == {old_task_id}
            assert visible_state.tasks[old_task_id].status is TaskStatus.SUCCEEDED
            assert NEW_KEY not in visible_state.submissions
        else:
            assert state_path.read_bytes() != baseline_state
            assert temp_files == []
            replaced = json.loads(state_path.read_text(encoding="utf-8"))
            new_records = [
                record
                for record in replaced["tasks"].values()
                if record["submission_key"] == NEW_KEY
            ]
            assert len(new_records) == 1
            crashed = new_records[0]
            assert crashed["status"] == "accepted"
            assert crashed["run_id"] is None
            assert replaced["active_task_id"] == crashed["task_id"]
            assert replaced["submissions"] == {
                BASELINE_KEY: old_task_id,
                NEW_KEY: crashed["task_id"],
            }
            parsed = BacktestTaskStore(result_root).load_state()
            assert set(parsed.tasks) == {old_task_id, crashed["task_id"]}
            assert parsed.tasks[old_task_id].status is TaskStatus.SUCCEEDED
        assert _snapshot_packages(result_root) == packages

        observer = _run_worker(
            context,
            outputs,
            _spec(
                "observer_after_crash",
                "observer",
                tmp_path,
                market_root,
                database_url,
                result_root,
                case=case,
                run_id=run_id,
                old_task_id=old_task_id,
                old_key=BASELINE_KEY,
                old_payload=_sample_a(),
                new_key=NEW_KEY,
                new_payload=_sample_b(),
            ),
        )

    assert observer["old_before"]["status"] == 200
    assert observer["old_before"]["body"]["task_id"] == old_task_id
    assert observer["old_before"]["body"]["status"] == "succeeded"
    assert observer["old_before"]["body"]["run_id"] == run_id
    assert observer["old_replay"]["status"] == 200
    assert observer["old_replay"]["body"] == observer["old_before"]["body"]
    assert observer["old_after"]["status"] == 200
    assert observer["old_after"]["body"]["task_id"] == old_task_id
    assert observer["old_after"]["body"]["status"] == "succeeded"
    assert observer["result"]["status"] == 200
    assert observer["result"]["body"]["run_id"] == run_id
    assert observer["listing"]["status"] == 200
    assert observer["listing"]["total"] == 1
    assert _snapshot_packages(result_root) == packages

    final_state = BacktestTaskStore(result_root).load_state()
    assert final_state.tasks[old_task_id].status is TaskStatus.SUCCEEDED
    assert final_state.submissions[BASELINE_KEY] == old_task_id
    if case == "after_flush":
        assert observer["new_submit"]["status"] == 202, observer["new_submit"]
        new_body = observer["new_submit"]["body"]
        assert new_body["status"] == "accepted"
        new_task_id = new_body["task_id"]
        assert new_task_id != old_task_id
        assert observer["new_detail"]["status"] == 200
        assert observer["new_detail"]["body"]["task_id"] == new_task_id
        assert observer["cancel"]["status"] == 200, observer["cancel"]
        assert observer["cancel"]["body"]["status"] == "cancelled"
        assert observer["cancel"]["body"]["run_id"] is None
        assert final_state.tasks[new_task_id].status is TaskStatus.CANCELLED
        assert final_state.submissions[NEW_KEY] == new_task_id
        assert final_state.active_task_id is None
        assert len(final_state.tasks) == 2
        temp_files = sorted(result_root.glob(f"{TASK_STATE_TEMP_PREFIX}*.tmp"))
        assert len(temp_files) == 1
        flushed = json.loads(temp_files[0].read_text(encoding="utf-8"))
        by_key = {
            record["submission_key"]: record
            for record in flushed["tasks"].values()
        }
        assert by_key[BASELINE_KEY]["task_id"] == old_task_id
        assert by_key[BASELINE_KEY]["status"] == "succeeded"
        assert by_key[NEW_KEY]["status"] == "accepted"
        assert flushed["submissions"][NEW_KEY] == by_key[NEW_KEY]["task_id"]
    else:
        crashed = json.loads(state_path.read_text(encoding="utf-8"))
        crashed_records = [
            record
            for record in crashed["tasks"].values()
            if record["submission_key"] == NEW_KEY
        ]
        assert len(crashed_records) == 1
        crashed_task_id = crashed_records[0]["task_id"]
        replay = observer["new_replay"]
        assert replay["status"] == 200, replay
        assert replay["body"]["task_id"] == crashed_task_id
        assert replay["body"]["status"] == "interrupted"
        assert replay["body"]["run_id"] is None
        assert replay["body"]["error"]["code"] == BACKTEST_TASK_INTERRUPTED
        assert observer["new_detail"]["status"] == 200
        assert observer["new_detail"]["body"] == replay["body"]
        assert observer["new_replay_again"]["status"] == 200
        assert observer["new_replay_again"]["body"] == replay["body"]
        assert final_state.tasks[crashed_task_id].status is TaskStatus.INTERRUPTED
        assert final_state.submissions[NEW_KEY] == crashed_task_id
        assert final_state.active_task_id is None
        assert len(final_state.tasks) == 2
        assert set(final_state.submissions) == {BASELINE_KEY, NEW_KEY}


def test_save_state_refuses_symlink(tmp_path: Path) -> None:
    root = tmp_path / "results"
    root.mkdir()
    state_path = root / TASK_STATE_FILENAME
    store = BacktestTaskStore(root)
    outside = tmp_path / "outside-state.json"
    outside.write_bytes(b"outside-content")

    try:
        state_path.symlink_to(outside)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("当前 Windows 用户缺少创建文件符号链接的权限")
        raise
    with pytest.raises(TaskStoreError):
        store.save_state(BacktestTaskState())
    assert outside.read_bytes() == b"outside-content"
    assert state_path.is_symlink()
    state_path.unlink()


def test_save_state_refuses_non_regular_state_paths(tmp_path: Path) -> None:
    root = tmp_path / "results"
    root.mkdir()
    store = BacktestTaskStore(root)
    state_path = store.state_path
    state_path.mkdir()
    marker = state_path / "marker.bin"
    marker.write_bytes(b"marker")
    with pytest.raises(TaskStoreError):
        store.save_state(BacktestTaskState())
    assert marker.read_bytes() == b"marker"
    assert sorted(path.name for path in state_path.iterdir()) == ["marker.bin"]
    assert list(root.glob(f"{TASK_STATE_TEMP_PREFIX}*.tmp")) == []
    assert sorted(path.name for path in root.iterdir()) == [
        TASK_STATE_FILENAME, ".backtest-tasks.state.lock"
    ]
