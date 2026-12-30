"""发布待核对隔离与重新核对验收测试（issue #137，BT24）。

以独立进程共享同一临时结果根、经公开 HTTP 接口与可见结果验证：

- 当原执行者在发布中断后留下重复运行标识、损坏结果包、清单摘要不符或存储暂时
  不可读时，恢复核对保留 ``publishing``、发布意图与待核对原因（不会删除、认领
  或补跑），新提交返回 ``503 BACKTEST_TASK_RECOVERY_REQUIRED``、不写状态也不
  消耗提交键，同键重放仍返回原任务；
- 待结果恢复为唯一可信的完整包后，单纯 GET 与只读重放都不触发修复；通过重启
  或下一次合法提交触发核对，自动认回原结果包、沿用原 ``run_id`` 解除阻塞，原包
  逐字节不变。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import multiprocessing
import shutil
from pathlib import Path
from typing import Any

import pytest

from app.main import lifespan
from app.services.backtest import task_execution as task_execution_module
from app.services.backtest.task_service import (
    BACKTEST_CANCEL_TOO_LATE,
    BACKTEST_TASK_PUBLISH_UNCONFIRMED,
    BACKTEST_TASK_RECOVERY_REQUIRED,
)
from app.services.backtest.task_store import TASK_STATE_FILENAME
from tests.test_backtest_tasks_publish_recovery_api import (
    EXIT_AFTER_RENAME,
    HEADER,
    RESULTS_URL,
    SUBMIT_URL,
    _base_spec,
    _build_app,
    _client,
    _configure_worker_environment,
    _http,
    _owner_publish_crash,
    _poll_terminal,
    _prepare_workspace,
    _read_state,
    _sample_b,
    _snapshot_packages,
    _terminate_if_alive,
    _visible_entries,
    _wait_crash,
    _wait_output,
)
from tests.test_backtest_tasks_workflow_api import _sample_a

STORAGE_SECRET = "bt24-storage-secret-value"
STORAGE_FAULT_MESSAGE = "simulated unreadable storage"


def _state_digest(root: Path) -> str:
    return hashlib.sha256(
        (root / TASK_STATE_FILENAME).read_bytes()
    ).hexdigest()


def _snapshot_digest(snapshot: dict[str, dict[str, bytes]]) -> str:
    digest = hashlib.sha256()
    for name, files in sorted(snapshot.items()):
        digest.update(name.encode("utf-8"))
        digest.update(b"\0")
        for filename, content in sorted(files.items()):
            digest.update(filename.encode("utf-8"))
            digest.update(b"\0")
            digest.update(content)
            digest.update(b"\0")
    return digest.hexdigest()


def _packages_digest(root: Path) -> str:
    return _snapshot_digest(_snapshot_packages(root))


def _install_storage_fault() -> Any:
    """模拟存储暂时不可读：保留原实现供恢复后还原。"""
    original = task_execution_module._visible_directories

    def failing(root: Path) -> list[Path]:
        raise OSError(
            f"{STORAGE_FAULT_MESSAGE} path={root} secret={STORAGE_SECRET}"
        )

    task_execution_module._visible_directories = failing
    return original


async def _probe_unconfirmed_worker(
    spec: dict[str, Any],
    controls: Any,
    outputs: Any,
) -> dict[str, Any]:
    root = Path(spec["result_root"])
    task_id = spec["task_id"]
    original_visible = None
    if spec.get("storage_fault"):
        original_visible = _install_storage_fault()

    application = _build_app()
    async with lifespan(application), _client(application) as client:
        initial_get = await client.get(f"{SUBMIT_URL}/{task_id}")
        initial_body = _http(initial_get)
        state_after_startup = _read_state(root)
        state_digest_startup = _state_digest(root)
        packages_digest_startup = _packages_digest(root)
        entries_startup = _visible_entries(root)
        record = state_after_startup["tasks"][task_id]
        publish_intent = record.get("publish_intent")
        state_summary = {
            "status": record["status"],
            "recovery_required": record["recovery_required"],
            "run_id": record["run_id"],
            "active_task_id": state_after_startup["active_task_id"],
            "has_publish_intent": publish_intent is not None,
            "publish_intent_run_id": (
                publish_intent.get("run_id")
                if isinstance(publish_intent, dict)
                else None
            ),
            "error": record["error"],
        }

        blocked = await client.post(
            SUBMIT_URL,
            json=spec["blocked_payload"],
            headers={HEADER: spec["blocked_key"]},
        )
        blocked_http = _http(blocked)
        state_digest_after_blocked = _state_digest(root)
        packages_digest_after_blocked = _packages_digest(root)
        entries_after_blocked = _visible_entries(root)
        state_after_blocked = _read_state(root)
        blocked_key_absent = spec["blocked_key"] not in state_after_blocked[
            "submissions"
        ]

        replay = await client.post(
            SUBMIT_URL,
            json=spec["old_payload"],
            headers={HEADER: spec["old_key"]},
        )
        replay_http = _http(replay)
        cancel = await client.post(f"{SUBMIT_URL}/{task_id}/cancel")
        cancel_http = _http(cancel)
        state_digest_after_readonly = _state_digest(root)
        packages_digest_after_readonly = _packages_digest(root)

        controls["initial_done"].set()
        if not await asyncio.to_thread(controls["restore_done"].wait, 180):
            raise AssertionError("等待恢复结果包超时")
        if original_visible is not None:
            task_execution_module._visible_directories = original_visible

        restored_get = await client.get(f"{SUBMIT_URL}/{task_id}")
        restored_replay = await client.post(
            SUBMIT_URL,
            json=spec["old_payload"],
            headers={HEADER: spec["old_key"]},
        )
        state_digest_after_restore = _state_digest(root)
        packages_digest_after_restore = _packages_digest(root)

        result: dict[str, Any] = {
            "initial_get": initial_body,
            "state_summary": state_summary,
            "blocked": blocked_http,
            "blocked_key_absent": blocked_key_absent,
            "replay": replay_http,
            "cancel": cancel_http,
            "restored_get": _http(restored_get),
            "restored_replay": _http(restored_replay),
            "state_digest_startup": state_digest_startup,
            "state_digest_after_blocked": state_digest_after_blocked,
            "state_digest_after_readonly": state_digest_after_readonly,
            "state_digest_after_restore": state_digest_after_restore,
            "packages_digest_startup": packages_digest_startup,
            "packages_digest_after_blocked": packages_digest_after_blocked,
            "packages_digest_after_readonly": packages_digest_after_readonly,
            "packages_digest_after_restore": packages_digest_after_restore,
            "entries_startup": entries_startup,
            "entries_after_blocked": entries_after_blocked,
        }

        if spec["trigger"] == "next_submit":
            new_submit = await client.post(
                SUBMIT_URL,
                json=spec["blocked_payload"],
                headers={HEADER: spec["blocked_key"]},
            )
            new_submit_http = _http(new_submit)
            new_terminal: dict[str, Any] | None = None
            if new_submit.status_code == 202:
                new_terminal = await _poll_terminal(
                    client,
                    new_submit.json()["task_id"],
                )
            old_after = await client.get(f"{SUBMIT_URL}/{task_id}")
            old_replay_after = await client.post(
                SUBMIT_URL,
                json=spec["old_payload"],
                headers={HEADER: spec["old_key"]},
            )
            detail = await client.get(
                f"{RESULTS_URL}/{spec['old_run_id']}"
            )
            listing = await client.get(
                RESULTS_URL,
                params={"page": 1, "page_size": 20},
            )
            result["next_submit"] = {
                "submitted": new_submit_http,
                "terminal": new_terminal,
                "old_after": _http(old_after),
                "old_replay_after": _http(old_replay_after),
                "result_detail": _http(detail),
                "listing": _http(listing),
                "entries_after": _visible_entries(root),
                "packages_digest_after": _packages_digest(root),
                "state_digest_after": _state_digest(root),
                "state_after": _read_state(root),
            }
        return result


async def _restart_check_worker(
    spec: dict[str, Any],
    controls: Any,
    outputs: Any,
) -> dict[str, Any]:
    root = Path(spec["result_root"])
    task_id = spec["task_id"]
    application = _build_app()
    async with lifespan(application), _client(application) as client:
        view = await client.get(f"{SUBMIT_URL}/{task_id}")
        replay = await client.post(
            SUBMIT_URL,
            json=spec["old_payload"],
            headers={HEADER: spec["old_key"]},
        )
        detail = await client.get(f"{RESULTS_URL}/{spec['old_run_id']}")
        listing = await client.get(
            RESULTS_URL,
            params={"page": 1, "page_size": 20},
        )
        state = _read_state(root)
        return {
            "view": _http(view),
            "replay": _http(replay),
            "result_detail": _http(detail),
            "listing": _http(listing),
            "entries": _visible_entries(root),
            "packages_digest": _packages_digest(root),
            "state_digest": _state_digest(root),
            "state_record": state["tasks"][task_id],
        }


async def _run_worker(
    spec: dict[str, Any],
    controls: Any,
    outputs: Any,
) -> dict[str, Any] | None:
    mode = spec["mode"]
    if mode == "owner_publish_crash":
        return await _owner_publish_crash(spec, controls, outputs)
    if mode == "probe_unconfirmed":
        return await _probe_unconfirmed_worker(spec, controls, outputs)
    if mode == "restart_check":
        return await _restart_check_worker(spec, controls, outputs)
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


def _spawn_worker(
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


def _crash_publishing_owner(
    context: Any,
    tmp_path: Path,
    market_root: Path,
    database_url: str,
    result_root: Path,
    *,
    key: str,
) -> tuple[str, dict[str, Any]]:
    with context.Manager() as manager:
        controls = {
            "at_boundary": manager.Event(),
            "crash_now": manager.Event(),
            "recorded": manager.Event(),
            "stop": manager.Event(),
        }
        outputs = manager.dict()
        owner = None
        try:
            owner = _spawn_worker(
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
                    key=key,
                ),
                controls,
                outputs,
            )
            assert controls["recorded"].wait(120)
            assert controls["at_boundary"].wait(120)
            owner_output = dict(outputs["owner"])
            controls["crash_now"].set()
            _wait_crash(owner, EXIT_AFTER_RENAME)
            owner = None
        finally:
            _terminate_if_alive(owner)
    task_id = owner_output["task_id"]
    assert isinstance(task_id, str)
    return task_id, owner_output


def _apply_evidence_fault(
    scenario: str,
    result_root: Path,
    package_dir: Path,
) -> dict[str, bytes]:
    """构造证据不足场景；返回需要还原的文件原始字节。"""
    if scenario == "duplicate_run_id":
        shutil.copytree(
            package_dir,
            result_root / f"duplicate-{package_dir.name}",
        )
        return {}
    if scenario == "corrupt_package":
        daily_path = package_dir / "daily.jsonl"
        original = daily_path.read_bytes()
        daily_path.write_bytes(b"{not-valid-json\n")
        return {"daily.jsonl": original}
    if scenario == "mismatched_trade_count":
        path = package_dir / "metrics.json"
        original = path.read_bytes()
        metrics = json.loads(original)
        metrics["metrics"]["trade_count"] += 1
        path.write_text(json.dumps(metrics), encoding="utf-8")
        return {path.name: original}
    if scenario in ("invalid_execution", "missing_execution_qty", "shifted_seq"):
        path = package_dir / "executions.jsonl"
        original = path.read_bytes()
        event = json.loads(original)
        if scenario == "missing_execution_qty":
            del event["qty"]
        else:
            event["seq"] = 2 if scenario == "shifted_seq" else 0
        path.write_text(json.dumps(event) + "\n", encoding="utf-8")
        return {path.name: original}
    if scenario == "identity_conflict":
        manifest_path = package_dir / "manifest.json"
        original = manifest_path.read_bytes()
        data = json.loads(original)
        data["run_id"] = "different-id"
        manifest_path.write_text(json.dumps(data), encoding="utf-8")
        return {"manifest.json": original}
    if scenario == "digest_mismatch":
        manifest_path = package_dir / "manifest.json"
        original = manifest_path.read_bytes()
        manifest_path.write_bytes(original + b"\n")
        return {"manifest.json": original}
    if scenario == "storage_unreadable":
        return {}
    raise AssertionError(f"未知场景：{scenario!r}")


def _restore_evidence_fault(
    scenario: str,
    result_root: Path,
    package_dir: Path,
    originals: dict[str, bytes],
) -> None:
    if scenario == "duplicate_run_id":
        shutil.rmtree(result_root / f"duplicate-{package_dir.name}")
        return
    for filename, content in originals.items():
        (package_dir / filename).write_bytes(content)
    if scenario not in (
        "storage_unreadable", "corrupt_package", "digest_mismatch", "identity_conflict",
        "invalid_execution", "missing_execution_qty", "shifted_seq", "mismatched_trade_count",
    ):
        raise AssertionError(f"未知场景：{scenario!r}")


def _api_timestamp(value: str | None) -> str | None:
    return None if value is None else value.replace("+00:00", "Z")


def _public_request(request: dict[str, Any]) -> dict[str, Any]:
    # 任务详情 request 可直接复制复用：省略提交的 price_tick 在详情中也省略。
    return {
        key: value
        for key, value in request.items()
        if not (key == "price_tick" and value is None)
    }


def _assert_unconfirmed_view(
    body: dict[str, Any],
    *,
    before: dict[str, Any],
    task_id: str,
) -> str:
    assert body["task_id"] == task_id
    assert body["status"] == "publishing"
    assert body["stage"] == before["stage"]
    assert body["progress"] == before["progress"]
    assert body["started_at"] == _api_timestamp(before["started_at"])
    assert body["finished_at"] is None
    assert body["run_id"] is None
    assert body["can_cancel"] is False
    assert body["recovery_required"] is True
    assert body["request"] == _public_request(before["request"])
    error = body["error"]
    assert isinstance(error, dict)
    assert error["code"] == BACKTEST_TASK_PUBLISH_UNCONFIRMED
    assert isinstance(error["message"], str) and error["message"].strip()
    details = error["details"]
    assert isinstance(details, dict)
    reason = details["reason"]
    assert isinstance(reason, str) and reason.strip()
    return reason


def _assert_succeeded_view(
    body: dict[str, Any],
    *,
    before: dict[str, Any],
    task_id: str,
    run_id: str,
) -> None:
    assert body["task_id"] == task_id
    assert body["status"] == "succeeded"
    assert body["stage"] == before["stage"]
    assert body["progress"] == before["progress"]
    assert body["started_at"] == _api_timestamp(before["started_at"])
    assert body["finished_at"] is not None
    assert body["run_id"] == run_id
    assert body["can_cancel"] is False
    assert body["recovery_required"] is False
    assert body["error"] is None
    assert body["request"] == _public_request(before["request"])


@pytest.mark.parametrize(
    ("scenario", "trigger", "storage_fault"),
    [
        ("duplicate_run_id", "restart", False),
        ("corrupt_package", "next_submit", False),
        ("invalid_execution", "restart", False),
        ("missing_execution_qty", "restart", False),
        ("shifted_seq", "restart", False),
        ("mismatched_trade_count", "restart", False),
        ("digest_mismatch", "restart", False),
        ("identity_conflict", "next_submit", False),
        ("storage_unreadable", "next_submit", True),
    ],
)
def test_unconfirmed_publish_result_blocks_until_rechecked(
    tmp_path: Path,
    scenario: str,
    trigger: str,
    storage_fault: bool,
) -> None:
    market_root, database_url, result_root = _prepare_workspace(tmp_path)
    context = multiprocessing.get_context("spawn")
    old_key = f"bt24-{scenario}-old"

    task_id, owner_output = _crash_publishing_owner(
        context,
        tmp_path,
        market_root,
        database_url,
        result_root,
        key=old_key,
    )
    entries_before = _visible_entries(result_root)
    assert len(entries_before) == 1
    original_dir_name = entries_before[0]
    package_dir = result_root / original_dir_name
    snapshot_before = _snapshot_packages(result_root)
    manifest = json.loads(
        (package_dir / "manifest.json").read_text(encoding="utf-8")
    )
    original_run_id = manifest["run_id"]
    assert isinstance(original_run_id, str) and original_run_id

    state_before = _read_state(result_root)
    record_before = state_before["tasks"][task_id]
    assert record_before["status"] == "publishing"
    assert record_before["run_id"] is None
    assert record_before["publish_intent"]["run_id"] == original_run_id
    assert state_before["active_task_id"] == task_id
    state_before_view = {
        "stage": record_before["stage"],
        "progress": record_before["progress"],
        "started_at": record_before["started_at"],
        "request": record_before["request"],
    }

    originals = _apply_evidence_fault(scenario, result_root, package_dir)
    snapshot_unconfirmed = _snapshot_packages(result_root)
    packages_digest_unconfirmed = _packages_digest(result_root)
    entries_unconfirmed = _visible_entries(result_root)

    with context.Manager() as manager:
        controls = {
            "initial_done": manager.Event(),
            "restore_done": manager.Event(),
        }
        outputs = manager.dict()
        probe = restart_check = None
        try:
            probe = _spawn_worker(
                context,
                _base_spec(
                    "probe_unconfirmed",
                    "probe",
                    tmp_path,
                    market_root,
                    database_url,
                    result_root,
                    task_id=task_id,
                    old_payload=_sample_a(),
                    old_key=old_key,
                    blocked_payload=_sample_b(),
                    blocked_key=f"bt24-{scenario}-blocked",
                    trigger=trigger,
                    old_run_id=original_run_id,
                    storage_fault=storage_fault,
                ),
                controls,
                outputs,
            )
            assert controls["initial_done"].wait(180)

            _restore_evidence_fault(
                scenario,
                result_root,
                package_dir,
                originals,
            )
            assert _snapshot_packages(result_root) == snapshot_before
            controls["restore_done"].set()

            result = _wait_output(probe, outputs, "probe")
            probe = None

            if trigger == "restart":
                restart_check = _spawn_worker(
                    context,
                    _base_spec(
                        "restart_check",
                        "restart",
                        tmp_path,
                        market_root,
                        database_url,
                        result_root,
                        task_id=task_id,
                        old_payload=_sample_a(),
                        old_key=old_key,
                        old_run_id=original_run_id,
                    ),
                    controls,
                    outputs,
                )
                restart_result = _wait_output(
                    restart_check,
                    outputs,
                    "restart",
                )
                restart_check = None
            else:
                restart_result = None
        finally:
            _terminate_if_alive(probe)
            _terminate_if_alive(restart_check)

    # 待核对期间：保留 publishing / 原因 / 发布意图，不删除、不认领、不补跑。
    initial_http = result["initial_get"]
    assert initial_http["status"] == 200
    initial_body = initial_http["body"]
    reason = _assert_unconfirmed_view(
        initial_body,
        before=state_before_view,
        task_id=task_id,
    )
    state_summary = result["state_summary"]
    assert state_summary["status"] == "publishing"
    assert state_summary["recovery_required"] is True
    assert state_summary["run_id"] is None
    assert state_summary["active_task_id"] == task_id
    assert state_summary["has_publish_intent"] is True
    assert state_summary["publish_intent_run_id"] == original_run_id
    assert state_summary["error"]["code"] == BACKTEST_TASK_PUBLISH_UNCONFIRMED
    serialized = json.dumps(initial_body, ensure_ascii=False)
    assert str(result_root) not in serialized
    assert str(tmp_path) not in serialized
    assert STORAGE_SECRET not in serialized
    assert STORAGE_FAULT_MESSAGE not in serialized

    blocked = result["blocked"]
    assert blocked["status"] == 503
    blocked_body = blocked["body"]
    assert blocked_body["error"]["code"] == BACKTEST_TASK_RECOVERY_REQUIRED
    assert blocked_body["error"]["message"]
    details = blocked_body["error"]["details"]
    assert details["active_task_id"] == task_id
    assert details["reason"] == reason
    blocked_serialized = json.dumps(blocked_body, ensure_ascii=False)
    assert str(result_root) not in blocked_serialized
    assert str(tmp_path) not in blocked_serialized
    assert STORAGE_SECRET not in blocked_serialized
    assert result["blocked_key_absent"] is True

    replay = result["replay"]
    assert replay["status"] == 200
    assert replay["body"] == initial_body
    cancel = result["cancel"]
    assert cancel["status"] == 409
    assert cancel["body"]["error"]["code"] == BACKTEST_CANCEL_TOO_LATE

    # 待核对与只读查询 / 重放 / 取消均不写状态、不改原包或新增目录。
    for key in (
        "state_digest_after_blocked",
        "state_digest_after_readonly",
        "state_digest_after_restore",
    ):
        assert result[key] == result["state_digest_startup"]
    for key in (
        "packages_digest_after_blocked",
        "packages_digest_after_readonly",
    ):
        assert result[key] == packages_digest_unconfirmed
    assert result["packages_digest_after_restore"] == _snapshot_digest(
        snapshot_before
    )
    assert result["entries_startup"] == entries_unconfirmed
    assert result["entries_after_blocked"] == entries_unconfirmed
    if scenario != "storage_unreadable":
        assert snapshot_unconfirmed != snapshot_before

    # 结果恢复后，单纯 GET 与只读重放仍不触发修复。
    restored_get = result["restored_get"]
    assert restored_get["status"] == 200
    assert restored_get["body"] == initial_body
    restored_replay = result["restored_replay"]
    assert restored_replay["status"] == 200
    assert restored_replay["body"] == initial_body

    if trigger == "next_submit":
        # 下一次合法提交先重新核对原发布，再受理新任务并解除阻塞。
        workflow = result["next_submit"]
        submitted = workflow["submitted"]
        assert submitted["status"] == 202
        new_task_id = submitted["body"]["task_id"]
        assert new_task_id != task_id
        terminal = workflow["terminal"]
        assert terminal["status"] == "succeeded"
        new_run_id = terminal["run_id"]
        assert isinstance(new_run_id, str) and new_run_id
        assert new_run_id != original_run_id

        old_after = workflow["old_after"]
        assert old_after["status"] == 200
        _assert_succeeded_view(
            old_after["body"],
            before=state_before_view,
            task_id=task_id,
            run_id=original_run_id,
        )
        old_replay_after = workflow["old_replay_after"]
        assert old_replay_after["status"] == 200
        assert old_replay_after["body"] == old_after["body"]
        detail = workflow["result_detail"]
        assert detail["status"] == 200
        assert detail["body"]["run_id"] == original_run_id
        listing = workflow["listing"]
        assert listing["status"] == 200
        listed = {item["run_id"] for item in listing["body"]["items"]}
        assert listed == {original_run_id, new_run_id}
        entries_after = workflow["entries_after"]
        assert len(entries_after) == 2
        assert original_dir_name in entries_after
        assert workflow["packages_digest_after"] != packages_digest_unconfirmed
        assert workflow["state_digest_after"] != result["state_digest_startup"]
        final_record = workflow["state_after"]["tasks"][task_id]
        assert final_record["status"] == "succeeded"
        assert final_record["run_id"] == original_run_id
        assert final_record["recovery_required"] is False
        assert final_record["publish_intent"]["run_id"] == original_run_id
    else:
        # 重启触发核对：启动恢复认回原包并解除阻塞，不生成新包。
        assert restart_result is not None
        view_http = restart_result["view"]
        assert view_http["status"] == 200
        _assert_succeeded_view(
            view_http["body"],
            before=state_before_view,
            task_id=task_id,
            run_id=original_run_id,
        )
        replay_http = restart_result["replay"]
        assert replay_http["status"] == 200
        assert replay_http["body"] == view_http["body"]
        detail = restart_result["result_detail"]
        assert detail["status"] == 200
        assert detail["body"]["run_id"] == original_run_id
        listing = restart_result["listing"]
        assert listing["status"] == 200
        assert [item["run_id"] for item in listing["body"]["items"]] == [
            original_run_id
        ]
        assert restart_result["entries"] == entries_before
        assert restart_result["packages_digest"] == _snapshot_digest(
            snapshot_before
        )
        record = restart_result["state_record"]
        assert record["status"] == "succeeded"
        assert record["run_id"] == original_run_id
        assert record["recovery_required"] is False
        assert record["publish_intent"]["run_id"] == original_run_id
        assert record["finished_at"] is not None

    # 无论哪种触发，原结果包逐字节不变。
    snapshot_after = _snapshot_packages(result_root)
    assert snapshot_after[original_dir_name] == snapshot_before[original_dir_name]

