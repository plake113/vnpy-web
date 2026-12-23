"""回测任务阶段与时刻查询验收测试（issue #129，BT16）。

通过真实应用生命周期下的 HTTP 客户端验证：

- 在可受控暂停的准备 / 读取 / 计算 / 打包 / 发布阶段分别查询任务，``stage``、
  ``status``、``can_cancel`` 与实际执行位置一致；受理前不留下任务记录，终态后
  重复查询与同键重放不重新计算、不重新发布也不改写记录；
- 持久记录创建、开始、最近更新与结束时刻，未开始 / 未结束的时间字段保持为空，
  各时间统一使用 UTC，且 API 与状态文件记录一致；
- 后台重计算期间健康检查、任务查询与历史结果读取仍可响应；查询不触发恢复、
  发布或重新计算，状态文件与已有结果包字节保持不变。
"""

from __future__ import annotations

import asyncio
import json
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from app.services.backtest import run as run_module
from app.services.backtest import single_run as single_run_module
from app.services.backtest import task_execution as task_execution_module
from app.services.backtest.task_service import (
    BacktestTaskService,
    TaskTransitionError,
)
from app.services.backtest.task_store import (
    TASK_STATE_FILENAME,
    BacktestTaskStore,
    TaskStage,
)
from tests.test_backtest_tasks_workflow_api import (
    HEADER,
    RESULTS_URL,
    SUBMIT_URL,
    _client,
    _poll_terminal,
    _sample_a,
    _visible_entries,
    _workflow_app,
)

STAGES = ("preparing", "loading", "simulating", "packaging", "publishing")


class _StageGate:
    """在指定执行阶段暂停后台线程，等待测试查询后显式放行。"""

    def __init__(self, stage: str) -> None:
        self.stage = stage
        self.entered = threading.Event()
        self.release = threading.Event()
        self.calls = 0

    def pause(self) -> None:
        self.calls += 1
        self.entered.set()
        if not self.release.wait(20):
            raise RuntimeError(f"等待测试释放 {self.stage} 阶段超时")


def _parse_utc(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    assert parsed.tzinfo is not None
    assert parsed.utcoffset() == UTC.utcoffset(parsed)
    return parsed.astimezone(UTC)


def _read_state(root: Path) -> dict[str, Any]:
    payload = json.loads((root / TASK_STATE_FILENAME).read_text(encoding="utf-8"))
    assert isinstance(payload, dict)
    return payload


def _snapshot_packages(root: Path) -> dict[str, dict[str, bytes]]:
    return {
        name: {
            path.name: path.read_bytes()
            for path in sorted((root / name).iterdir())
        }
        for name in _visible_entries(root)
    }


def _install_stage_gates(
    monkeypatch: pytest.MonkeyPatch,
    gates: dict[str, _StageGate],
) -> None:
    real_validated = task_execution_module.validated_configuration_from_task_request

    def paused_validated(request: Any) -> Any:
        gates["preparing"].pause()
        return real_validated(request)

    real_load = run_module.load_validated_daily_input

    def paused_load(*args: Any, **kwargs: Any) -> Any:
        gates["loading"].pause()
        return real_load(*args, **kwargs)

    real_run = run_module.run_backtest

    def paused_run(*args: Any, **kwargs: Any) -> Any:
        gates["simulating"].pause()
        return real_run(*args, **kwargs)

    real_build = single_run_module.build_result_package

    def paused_build(*args: Any, **kwargs: Any) -> Any:
        gates["packaging"].pause()
        return real_build(*args, **kwargs)

    real_publish = task_execution_module.publish_prepared_single_backtest

    def paused_publish(*args: Any, **kwargs: Any) -> Any:
        gates["publishing"].pause()
        return real_publish(*args, **kwargs)

    monkeypatch.setattr(
        task_execution_module,
        "validated_configuration_from_task_request",
        paused_validated,
    )
    monkeypatch.setattr(run_module, "load_validated_daily_input", paused_load)
    monkeypatch.setattr(run_module, "run_backtest", paused_run)
    monkeypatch.setattr(single_run_module, "build_result_package", paused_build)
    monkeypatch.setattr(
        task_execution_module,
        "publish_prepared_single_backtest",
        paused_publish,
    )


@pytest.mark.asyncio
async def test_stage_pauses_record_timestamps_and_terminal_immutability(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gates = {stage: _StageGate(stage) for stage in STAGES}
    _install_stage_gates(monkeypatch, gates)
    state_path = tmp_path / "results" / TASK_STATE_FILENAME

    async with _workflow_app(tmp_path, monkeypatch) as (
        application,
        _market_root,
        result_root,
    ), _client(application) as client:
        try:
            # 受理前没有任务记录；被拒绝的提交与未知标识查询都不写状态。
            assert not state_path.exists()
            assert _visible_entries(result_root) == []
            rejected = await client.post(
                SUBMIT_URL,
                json=_sample_a(start_date="2024-01-25", end_date="2024-01-01"),
                headers={HEADER: "bt16-rejected"},
            )
            assert rejected.status_code == 422
            unknown = await client.get(f"{SUBMIT_URL}/{'a' * 32}")
            assert unknown.status_code == 404
            assert not state_path.exists()

            key = "bt16-stage-pauses"
            response = await client.post(
                SUBMIT_URL,
                json=_sample_a(),
                headers={HEADER: key},
            )
            assert response.status_code == 202, response.text
            accepted = response.json()
            task_id = accepted["task_id"]
            assert accepted["status"] == "accepted"
            assert accepted["stage"] is None
            assert accepted["started_at"] is None
            assert accepted["finished_at"] is None
            assert accepted["can_cancel"] is True
            assert accepted["run_id"] is None
            assert accepted["error"] is None
            created_at = _parse_utc(accepted["created_at"])
            accepted_updated_at = _parse_utc(accepted["updated_at"])
            assert accepted_updated_at == created_at
            assert state_path.is_file()

            started_at: datetime | None = None
            previous_updated_at = accepted_updated_at
            for stage in STAGES:
                gate = gates[stage]
                assert await asyncio.to_thread(gate.entered.wait, 10), (
                    f"后台未到达 {stage} 阶段"
                )
                before_query = state_path.read_bytes()
                detail = await asyncio.wait_for(
                    client.get(f"{SUBMIT_URL}/{task_id}"),
                    timeout=5,
                )
                assert detail.status_code == 200
                body = detail.json()
                expected_status = "publishing" if stage == "publishing" else "running"
                assert body["status"] == expected_status
                assert body["stage"] == stage
                assert body["can_cancel"] is (stage != "publishing")
                assert body["run_id"] is None
                assert body["error"] is None
                assert body["recovery_required"] is False
                assert body["finished_at"] is None
                assert body["started_at"] is not None
                assert _parse_utc(body["created_at"]) == created_at
                if started_at is None:
                    started_at = _parse_utc(body["started_at"])
                else:
                    assert _parse_utc(body["started_at"]) == started_at
                updated_at = _parse_utc(body["updated_at"])
                assert created_at <= started_at <= updated_at
                assert updated_at >= previous_updated_at
                previous_updated_at = updated_at

                # 查询只读：状态文件字节与持久化阶段均未被改写。
                assert state_path.read_bytes() == before_query
                stored = _read_state(result_root)["tasks"][task_id]
                assert stored["status"] == expected_status
                assert stored["stage"] == stage
                assert _parse_utc(stored["created_at"]) == created_at
                assert _parse_utc(stored["started_at"]) == started_at
                assert _parse_utc(stored["updated_at"]) == updated_at
                assert stored["finished_at"] is None
                gate.release.set()

            terminal = await _poll_terminal(client, task_id)
            assert terminal["status"] == "succeeded"
            assert terminal["stage"] == "publishing"
            assert terminal["can_cancel"] is False
            assert terminal["run_id"]
            assert terminal["error"] is None
            assert terminal["finished_at"] is not None
            finished_at = _parse_utc(terminal["finished_at"])
            assert created_at <= started_at <= finished_at
            assert finished_at >= previous_updated_at
            stored_terminal = _read_state(result_root)["tasks"][task_id]
            assert stored_terminal["finished_at"] is not None
            assert _parse_utc(stored_terminal["finished_at"]) == finished_at
            assert _parse_utc(stored_terminal["updated_at"]) == _parse_utc(
                terminal["updated_at"]
            )
            visible_after_terminal = _visible_entries(result_root)
            assert len(visible_after_terminal) == 1

            # 终态后重复查询、同键重放均不改写记录、不重算、不重新发布。
            terminal_state_bytes = state_path.read_bytes()
            for _ in range(3):
                again = await asyncio.wait_for(
                    client.get(f"{SUBMIT_URL}/{task_id}"),
                    timeout=5,
                )
                assert again.status_code == 200
                assert again.json() == terminal
            replay = await client.post(
                SUBMIT_URL,
                json=_sample_a(),
                headers={HEADER: key},
            )
            assert replay.status_code == 200
            assert replay.json() == terminal
            assert state_path.read_bytes() == terminal_state_bytes
            assert _visible_entries(result_root) == visible_after_terminal
            assert gates["simulating"].calls == 1
            assert gates["packaging"].calls == 1
            assert gates["publishing"].calls == 1

            # 终态记录也不能被任何状态迁移改写。
            service = BacktestTaskService(BacktestTaskStore(result_root))
            with pytest.raises(TaskTransitionError):
                service.advance_task(task_id, stage=TaskStage.LOADING)
            with pytest.raises(TaskTransitionError):
                service.start_task(task_id)
            assert state_path.read_bytes() == terminal_state_bytes
        finally:
            for gate in gates.values():
                gate.release.set()


@pytest.mark.asyncio
async def test_queries_do_not_block_or_trigger_publication_during_simulation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _workflow_app(tmp_path, monkeypatch) as (
        application,
        _market_root,
        result_root,
    ), _client(application) as client:
        baseline_response = await client.post(
            SUBMIT_URL,
            json=_sample_a(),
            headers={HEADER: "bt16-baseline"},
        )
        assert baseline_response.status_code == 202
        baseline = await _poll_terminal(
            client,
            baseline_response.json()["task_id"],
        )
        assert baseline["status"] == "succeeded"
        baseline_run_id = baseline["run_id"]
        assert baseline_run_id
        snapshot_before = _snapshot_packages(result_root)
        visible_before = _visible_entries(result_root)
        assert len(visible_before) == 1

        gate = _StageGate("simulating")
        real_run = run_module.run_backtest

        def paused_run(*args: Any, **kwargs: Any) -> Any:
            gate.pause()
            return real_run(*args, **kwargs)

        monkeypatch.setattr(run_module, "run_backtest", paused_run)
        try:
            response = await client.post(
                SUBMIT_URL,
                json=_sample_a(),
                headers={HEADER: "bt16-nonblocking"},
            )
            assert response.status_code == 202
            task_id = response.json()["task_id"]
            assert await asyncio.to_thread(gate.entered.wait, 10)

            state_before = (result_root / TASK_STATE_FILENAME).read_bytes()
            stored = json.loads(state_before)["tasks"][task_id]
            assert stored["status"] == "running"
            assert stored["stage"] == "simulating"
            assert stored["run_id"] is None
            assert stored["finished_at"] is None
            created_at = _parse_utc(stored["created_at"])
            started_at = _parse_utc(stored["started_at"])
            updated_at = _parse_utc(stored["updated_at"])
            assert created_at <= started_at <= updated_at

            # 后台计算暂停期间：健康检查、任务查询与历史结果读取仍可响应。
            health = await asyncio.wait_for(
                client.get("/api/v1/health"),
                timeout=5,
            )
            assert health.status_code == 200
            for _ in range(3):
                detail = await asyncio.wait_for(
                    client.get(f"{SUBMIT_URL}/{task_id}"),
                    timeout=5,
                )
                assert detail.status_code == 200
                body = detail.json()
                assert body["status"] == "running"
                assert body["stage"] == "simulating"
                assert body["can_cancel"] is True
                assert body["run_id"] is None
                assert body["started_at"] is not None
                assert body["finished_at"] is None
                assert _parse_utc(body["created_at"]) == created_at
                assert _parse_utc(body["started_at"]) == started_at
                assert _parse_utc(body["updated_at"]) == updated_at

            listing = await asyncio.wait_for(
                client.get(
                    RESULTS_URL,
                    params={"page": 1, "page_size": 20},
                ),
                timeout=5,
            )
            assert listing.status_code == 200
            assert [item["run_id"] for item in listing.json()["items"]] == [
                baseline_run_id
            ]
            result_detail = await asyncio.wait_for(
                client.get(f"{RESULTS_URL}/{baseline_run_id}"),
                timeout=5,
            )
            assert result_detail.status_code == 200
            assert result_detail.json()["run_id"] == baseline_run_id
            daily = await asyncio.wait_for(
                client.get(
                    f"{RESULTS_URL}/{baseline_run_id}/daily",
                    params={"page": 1, "page_size": 10},
                ),
                timeout=5,
            )
            assert daily.status_code == 200

            # 查询不触发恢复、发布或重算：状态文件、可见结果与已有包字节不变。
            assert (result_root / TASK_STATE_FILENAME).read_bytes() == state_before
            assert _visible_entries(result_root) == visible_before
            assert _snapshot_packages(result_root) == snapshot_before
            still_running = _read_state(result_root)["tasks"][task_id]
            assert still_running["status"] == "running"
            assert still_running["stage"] == "simulating"

            gate.release.set()
            terminal = await _poll_terminal(client, task_id)
            assert terminal["status"] == "succeeded"
            assert terminal["run_id"]
            assert len(_visible_entries(result_root)) == 2
            after = _snapshot_packages(result_root)
            for name, files in snapshot_before.items():
                assert after[name] == files
        finally:
            gate.release.set()
