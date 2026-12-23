"""从未出包的终态任务重新提交验收测试（issue #141，BT28）。

通过真实应用生命周期下的 HTTP 客户端验证：

- 分别从 ``failed``、``cancelled``、``interrupted`` 任务详情复制完整 ``request``，
  修正或改动配置、标注该任务为 ``source_task_id`` 并以新 ``Idempotency-Key`` 提交，
  新任务可独立执行并发布结果；旧任务记录、状态、阶段、进度、诊断与错误保持不变，
  旧任务没有运行标识也不需要伪造旧 ``run_id``；
- 来源未知返回 ``404 BACKTEST_TASK_NOT_FOUND``，非终态来源（``accepted``）返回
  ``409 BACKTEST_SOURCE_NOT_TERMINAL``，双来源或缺必填配置返回 ``422``；
- 来源校验拒绝不写状态、不占执行名额、不消耗提交键：被拒的键在来源有效后可按
  原配置重新提交，未知来源被拒后同一键也可用于合法的新任务；
- 同键重放已受理终态任务不重新解析来源：即使原直接来源记录已失效（从当前状态
  中移除），重发原请求仍返回原任务，不改写状态或结果包。
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from app.services.backtest import task_execution as task_execution_module
from app.services.backtest.task_service import (
    BACKTEST_SOURCE_NOT_TERMINAL,
    BACKTEST_TASK_EXECUTION_FAILED,
    BACKTEST_TASK_INTERRUPTED,
    BACKTEST_TASK_NOT_FOUND,
)
from app.services.backtest.task_store import TASK_STATE_FILENAME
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


class _SimulatedExecutorExit(BaseException):
    """模拟后台执行进程异常退出（绕过普通异常处理，触发恢复核对）。"""


def _visible_snapshot(root: Path) -> dict[str, bytes]:
    snapshot: dict[str, bytes] = {}
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        relative = path.relative_to(root)
        if any(part.startswith(".") for part in relative.parts):
            continue
        snapshot[relative.as_posix()] = path.read_bytes()
    return snapshot


async def _submit(
    client: Any,
    payload: dict[str, Any],
    key: str,
) -> Any:
    return await client.post(
        SUBMIT_URL,
        json=payload,
        headers={HEADER: key},
    )


async def _detail(client: Any, task_id: str) -> dict[str, Any]:
    response = await client.get(f"{SUBMIT_URL}/{task_id}")
    assert response.status_code == 200, response.text
    body = response.json()
    assert isinstance(body, dict)
    return body


async def _result_executions(client: Any, run_id: str) -> list[dict[str, Any]]:
    response = await client.get(
        f"{RESULTS_URL}/{run_id}/executions",
        params={"page": 1, "page_size": 50},
    )
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    assert isinstance(items, list)
    return items


def _remove_task_from_state(result_root: Path, task_id: str) -> None:
    """模拟来源任务记录已失效：从状态文件中移除该终态任务及其提交键映射。"""
    path = result_root / TASK_STATE_FILENAME
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(payload, dict)
    assert task_id in payload["tasks"]
    del payload["tasks"][task_id]
    payload["submissions"] = {
        key: value
        for key, value in payload["submissions"].items()
        if value != task_id
    }
    payload["active_task_id"] = None
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8",
    )


async def test_failed_task_request_can_be_copied_fixed_and_rerun(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _workflow_app(tmp_path, monkeypatch) as (
        application,
        _market_root,
        result_root,
    ), _client(application) as client:
        # 显式价格变动单位与合约元数据冲突：任务在 preparing 阶段失败且无结果包。
        conflict_payload = {**_sample_a(), "price_tick": "0.99"}
        submitted = await _submit(client, conflict_payload, "bt28-failed-a")
        assert submitted.status_code == 202, submitted.text
        task_failed = submitted.json()["task_id"]
        failed = await _poll_terminal(client, task_failed)
        assert failed["status"] == "failed"
        assert failed["stage"] == "preparing"
        assert failed["started_at"] is not None
        assert failed["finished_at"] is not None
        assert failed["run_id"] is None
        assert failed["can_cancel"] is False
        assert failed["recovery_required"] is False
        assert failed["error"]["code"] == BACKTEST_TASK_EXECUTION_FAILED
        assert failed["error"]["details"]["reason"] == "PRICE_TICK_CONFLICT"
        assert failed["error"]["details"]["fields"] == ["price_tick"]
        assert failed["request"] == conflict_payload
        assert failed["error"]["details"] == {
            "reason": "PRICE_TICK_CONFLICT",
            "fields": ["price_tick"],
            "instrument_key": "600000.XSHG",
            "start_date": "2024-01-01",
            "end_date": "2024-01-24",
        }
        assert await _detail(client, task_failed) == failed
        assert _visible_entries(result_root) == []
        assert _visible_snapshot(result_root) == {}
        old_record = _read_state(result_root)["tasks"][task_failed]

        # 复制失败任务 request，移除冲突的显式 price_tick 并标注直接来源。
        fixed = copy.deepcopy(failed["request"])
        assert fixed.pop("price_tick") == "0.99"
        fixed["source_task_id"] = task_failed
        submitted_b = await _submit(client, fixed, "bt28-failed-b")
        assert submitted_b.status_code == 202, submitted_b.text
        accepted_b = submitted_b.json()
        task_b = accepted_b["task_id"]
        assert task_b != task_failed
        assert accepted_b["status"] == "accepted"
        assert accepted_b["stage"] is None
        assert accepted_b["progress"] == {
            "completed_sessions": 0,
            "total_sessions": None,
        }
        assert accepted_b["run_id"] is None
        assert accepted_b["error"] is None
        assert accepted_b["request"] == fixed

        done_b = await _poll_terminal(client, task_b)
        assert done_b["status"] == "succeeded"
        assert done_b["error"] is None
        assert done_b["progress"] == {
            "completed_sessions": 24,
            "total_sessions": 24,
        }
        run_b = done_b["run_id"]
        assert isinstance(run_b, str) and run_b
        assert done_b["request"] == fixed
        assert done_b["request"]["source_task_id"] == task_failed
        assert "source_run_id" not in done_b["request"]
        assert "price_tick" not in done_b["request"]

        # 旧任务与诊断保持不变，无需伪造旧 run_id。
        assert await _detail(client, task_failed) == failed
        state = _read_state(result_root)
        assert state["tasks"][task_failed] == old_record
        assert state["submissions"] == {
            "bt28-failed-a": task_failed,
            "bt28-failed-b": task_b,
        }
        snapshot = _visible_snapshot(result_root)
        assert len(snapshot) == 6
        assert _visible_entries(result_root) == sorted(
            {path.split("/", 1)[0] for path in snapshot}
        )
        result = (await client.get(f"{RESULTS_URL}/{run_b}")).json()
        assert result["instrument_spec"]["price_tick"] == "0.01"
        assert (
            result["instrument_spec"]["sources"]["price_tick"] == "metadata"
        )
        listing = await client.get(
            RESULTS_URL, params={"page": 1, "page_size": 20}
        )
        assert listing.status_code == 200
        assert [item["run_id"] for item in listing.json()["items"]] == [run_b]


async def test_cancelled_task_request_can_be_copied_fixed_and_rerun(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _workflow_app(tmp_path, monkeypatch) as (
        application,
        _market_root,
        result_root,
    ), _client(application) as client:
        # 注入受控执行器：任务停在 accepted，取消后成为无结果的 cancelled 终态。
        real_executor = application.state.backtest_task_executor
        captured: list[Any] = []
        application.state.backtest_task_executor = captured.append
        submitted = await _submit(client, _sample_a(), "bt28-cancelled-a")
        assert submitted.status_code == 202, submitted.text
        task_cancelled = submitted.json()["task_id"]
        assert len(captured) == 1

        cancel_response = await client.post(
            f"{SUBMIT_URL}/{task_cancelled}/cancel"
        )
        assert cancel_response.status_code == 200, cancel_response.text
        cancelled = cancel_response.json()
        assert cancelled["status"] == "cancelled"
        assert cancelled["stage"] is None
        assert cancelled["started_at"] is None
        assert cancelled["finished_at"] is not None
        assert cancelled["run_id"] is None
        assert cancelled["error"] is None
        assert "price_tick" not in cancelled["request"]
        assert await _detail(client, task_cancelled) == cancelled
        assert _visible_snapshot(result_root) == {}
        old_record = _read_state(result_root)["tasks"][task_cancelled]

        # 复制取消任务 request，改动策略参数并标注直接来源后以新键提交。
        fixed = copy.deepcopy(cancelled["request"])
        fixed["strategy_parameters"] = {
            "fast_period": 10,
            "slow_period": 20,
        }
        fixed["source_task_id"] = task_cancelled
        application.state.backtest_task_executor = real_executor
        submitted_b = await _submit(client, fixed, "bt28-cancelled-b")
        assert submitted_b.status_code == 202, submitted_b.text
        accepted_b = submitted_b.json()
        task_b = accepted_b["task_id"]
        assert task_b != task_cancelled
        assert accepted_b["status"] == "accepted"
        assert accepted_b["stage"] is None
        assert accepted_b["started_at"] is None
        assert accepted_b["finished_at"] is None
        assert accepted_b["run_id"] is None
        assert accepted_b["error"] is None
        assert accepted_b["request"] == fixed

        done_b = await _poll_terminal(client, task_b)
        assert done_b["status"] == "succeeded"
        assert done_b["error"] is None
        run_b = done_b["run_id"]
        assert isinstance(run_b, str) and run_b
        assert done_b["request"] == fixed
        assert done_b["request"]["source_task_id"] == task_cancelled
        assert done_b["request"]["strategy_parameters"] == {
            "fast_period": 10,
            "slow_period": 20,
        }
        executions = await _result_executions(client, run_b)
        assert len(executions) == 1
        assert executions[0]["session_ts"].startswith("2024-01-24T07:00:00")
        assert executions[0]["price"] == "102"

        # 旧取消任务与诊断不变，不伪造旧 run_id；新运行独立发布六类产物。
        assert await _detail(client, task_cancelled) == cancelled
        assert _read_state(result_root)["tasks"][task_cancelled] == old_record
        snapshot = _visible_snapshot(result_root)
        assert len(snapshot) == 6
        listing = await client.get(
            RESULTS_URL, params={"page": 1, "page_size": 20}
        )
        assert listing.status_code == 200
        assert [item["run_id"] for item in listing.json()["items"]] == [run_b]


async def test_interrupted_task_request_can_be_copied_fixed_and_rerun(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_prepare = task_execution_module.prepare_single_backtest
    crashed = False

    def crash_once(*args: Any, **kwargs: Any) -> Any:
        nonlocal crashed
        if not crashed:
            crashed = True
            raise _SimulatedExecutorExit()
        return real_prepare(*args, **kwargs)

    monkeypatch.setattr(
        task_execution_module,
        "prepare_single_backtest",
        crash_once,
    )

    async with _workflow_app(tmp_path, monkeypatch) as (
        application,
        _market_root,
        result_root,
    ), _client(application) as client:
        # 后台执行进程在 preparing 阶段异常退出，恢复核对将任务记为 interrupted。
        submitted = await _submit(client, _sample_a(), "bt28-interrupted-a")
        assert submitted.status_code == 202, submitted.text
        task_interrupted = submitted.json()["task_id"]
        interrupted = await _poll_terminal(client, task_interrupted)
        assert interrupted["status"] == "interrupted"
        assert interrupted["stage"] == "preparing"
        assert interrupted["started_at"] is not None
        assert interrupted["finished_at"] is not None
        assert interrupted["run_id"] is None
        assert interrupted["can_cancel"] is False
        assert interrupted["recovery_required"] is False
        assert interrupted["error"]["code"] == BACKTEST_TASK_INTERRUPTED
        assert interrupted["error"]["details"] == {
            "reason": "EXECUTION_PROCESS_EXITED"
        }
        assert interrupted["progress"] == {
            "completed_sessions": 0,
            "total_sessions": None,
        }
        assert "price_tick" not in interrupted["request"]
        assert await _detail(client, task_interrupted) == interrupted
        assert _visible_snapshot(result_root) == {}
        old_record = _read_state(result_root)["tasks"][task_interrupted]

        # 复制中断任务 request，改动策略参数并标注直接来源后以新键提交。
        fixed = copy.deepcopy(interrupted["request"])
        fixed["strategy_parameters"] = {
            "fast_period": 10,
            "slow_period": 20,
        }
        fixed["source_task_id"] = task_interrupted
        submitted_b = await _submit(client, fixed, "bt28-interrupted-b")
        assert submitted_b.status_code == 202, submitted_b.text
        accepted_b = submitted_b.json()
        task_b = accepted_b["task_id"]
        assert task_b != task_interrupted
        assert accepted_b["status"] == "accepted"
        assert accepted_b["stage"] is None
        assert accepted_b["progress"] == {
            "completed_sessions": 0,
            "total_sessions": None,
        }
        assert accepted_b["run_id"] is None
        assert accepted_b["error"] is None
        assert accepted_b["request"] == fixed

        done_b = await _poll_terminal(client, task_b)
        assert done_b["status"] == "succeeded"
        assert done_b["error"] is None
        run_b = done_b["run_id"]
        assert isinstance(run_b, str) and run_b
        assert done_b["request"] == fixed
        assert done_b["request"]["source_task_id"] == task_interrupted
        assert done_b["request"]["strategy_parameters"] == {
            "fast_period": 10,
            "slow_period": 20,
        }
        executions = await _result_executions(client, run_b)
        assert len(executions) == 1
        assert executions[0]["session_ts"].startswith("2024-01-24T07:00:00")
        assert executions[0]["price"] == "102"

        # 旧中断任务记录、阶段、进度与错误诊断不变，不伪造旧 run_id。
        assert await _detail(client, task_interrupted) == interrupted
        state = _read_state(result_root)
        assert state["tasks"][task_interrupted] == old_record
        assert state["submissions"] == {
            "bt28-interrupted-a": task_interrupted,
            "bt28-interrupted-b": task_b,
        }
        snapshot = _visible_snapshot(result_root)
        assert len(snapshot) == 6
        listing = await client.get(
            RESULTS_URL, params={"page": 1, "page_size": 20}
        )
        assert listing.status_code == 200
        assert [item["run_id"] for item in listing.json()["items"]] == [run_b]


async def test_source_validation_rejections_and_replay_without_reparsing_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _workflow_app(tmp_path, monkeypatch) as (
        application,
        _market_root,
        result_root,
    ), _client(application) as client:
        state_path = result_root / TASK_STATE_FILENAME
        unknown_task_id = "f" * 32

        # 未知来源返回 404；拒绝不写状态、不占名额也不消耗提交键。
        unknown_payload = {
            **_sample_a(),
            "source_task_id": unknown_task_id,
        }
        unknown = await _submit(client, unknown_payload, "bt28-source-unknown")
        assert unknown.status_code == 404, unknown.text
        assert unknown.json()["error"]["code"] == BACKTEST_TASK_NOT_FOUND
        assert unknown.json()["error"]["details"] == {
            "source_task_id": unknown_task_id
        }
        assert not state_path.exists()
        assert _visible_entries(result_root) == []

        # 同一提交键改用于合法配置可正常受理并完成，证明拒绝未消耗键或名额。
        accepted_a = await _submit(client, _sample_a(), "bt28-source-unknown")
        assert accepted_a.status_code == 202, accepted_a.text
        task_a = accepted_a.json()["task_id"]
        done_a = await _poll_terminal(client, task_a)
        assert done_a["status"] == "succeeded"
        assert done_a["run_id"]
        state_after_a = state_path.read_bytes()

        # 双来源与缺必填配置均返回 422，不写状态也不消耗提交键。
        dual_payload = {
            **_sample_a(),
            "source_task_id": task_a,
            "source_run_id": "run-previous",
        }
        dual = await _submit(client, dual_payload, "bt28-source-dual")
        assert dual.status_code == 422, dual.text
        dual_error = dual.json()["error"]
        assert dual_error["code"] == "VALIDATION_ERROR"
        assert any(
            detail["loc"] == ["body", "source_run_id"]
            for detail in dual_error["details"]
        )
        assert state_path.read_bytes() == state_after_a

        missing = await _submit(
            client,
            {"source_task_id": task_a},
            "bt28-source-missing",
        )
        assert missing.status_code == 422, missing.text
        missing_error = missing.json()["error"]
        assert missing_error["code"] == "VALIDATION_ERROR"
        missing_locations = {
            tuple(detail["loc"]) for detail in missing_error["details"]
        }
        assert ("body", "strategy_id") in missing_locations
        assert ("body", "instrument_key") in missing_locations
        assert ("body", "initial_capital") in missing_locations
        assert state_path.read_bytes() == state_after_a
        state_after_rejections = _read_state(result_root)
        assert set(state_after_rejections["tasks"]) == {task_a}
        assert state_after_rejections["submissions"] == {
            "bt28-source-unknown": task_a
        }

        # 非终态（accepted）来源返回 409 BACKTEST_SOURCE_NOT_TERMINAL。
        real_executor = application.state.backtest_task_executor
        captured: list[Any] = []
        application.state.backtest_task_executor = captured.append
        active_response = await _submit(
            client, _sample_a(), "bt28-source-active"
        )
        assert active_response.status_code == 202, active_response.text
        task_active = active_response.json()["task_id"]
        assert len(captured) == 1
        state_before_nonterminal = state_path.read_bytes()
        source_payload = {
            **_sample_a(),
            "strategy_parameters": {"fast_period": 10, "slow_period": 20},
            "source_task_id": task_active,
        }
        nonterminal = await _submit(client, source_payload, "bt28-nonterminal")
        assert nonterminal.status_code == 409, nonterminal.text
        nonterminal_error = nonterminal.json()["error"]
        assert nonterminal_error["code"] == BACKTEST_SOURCE_NOT_TERMINAL
        assert nonterminal_error["details"] == {
            "source_task_id": task_active,
            "status": "accepted",
        }
        assert state_path.read_bytes() == state_before_nonterminal
        assert (
            "bt28-nonterminal"
            not in _read_state(result_root)["submissions"]
        )

        # 来源取消成为终态后，被拒的键与完整配置可重新提交并独立完成。
        cancelled_active = await client.post(
            f"{SUBMIT_URL}/{task_active}/cancel"
        )
        assert cancelled_active.status_code == 200, cancelled_active.text
        assert cancelled_active.json()["status"] == "cancelled"
        application.state.backtest_task_executor = real_executor
        retried = await _submit(client, source_payload, "bt28-nonterminal")
        assert retried.status_code == 202, retried.text
        task_b = retried.json()["task_id"]
        done_b = await _poll_terminal(client, task_b)
        assert done_b["status"] == "succeeded"
        assert done_b["request"]["source_task_id"] == task_active
        assert isinstance(done_b["run_id"], str) and done_b["run_id"]
        assert await _detail(client, task_b) == done_b
        snapshot_before_source_loss = _visible_snapshot(result_root)
        assert len(snapshot_before_source_loss) == 12

        # 模拟原直接来源任务记录失效后，同键重发原任务仍返回原任务，
        # 不重新解析来源、不改写状态或结果包。
        _remove_task_from_state(result_root, task_active)
        state_after_source_loss = state_path.read_bytes()
        replay = await _submit(client, source_payload, "bt28-nonterminal")
        assert replay.status_code == 200, replay.text
        assert replay.json() == done_b
        assert state_path.read_bytes() == state_after_source_loss
        assert _visible_snapshot(result_root) == snapshot_before_source_loss
        assert await _detail(client, task_b) == done_b

        # 新任务引用已失效来源返回 404，拒绝不写状态也不改写原任务。
        stale = await _submit(
            client,
            {**_sample_a(), "source_task_id": task_active},
            "bt28-stale-source",
        )
        assert stale.status_code == 404, stale.text
        assert stale.json()["error"]["code"] == BACKTEST_TASK_NOT_FOUND
        assert stale.json()["error"]["details"] == {
            "source_task_id": task_active
        }
        assert state_path.read_bytes() == state_after_source_loss
        assert _visible_snapshot(result_root) == snapshot_before_source_loss
