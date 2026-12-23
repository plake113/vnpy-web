"""回测任务幂等重放与同键冲突验收测试（issue #123，BT10）。

通过真实应用生命周期下的 HTTP 客户端验证：

- 模拟回执丢失：运行中与终态使用同一 ``Idempotency-Key`` 重放均返回 ``200`` 与同一
  任务，不再次执行或发布，结果至多一份；
- 对象键顺序、十进制尾零不影响规范化配置相等性；同键改用另一合法参数，或将显式
  ``price_tick`` 改为省略，返回 ``409 BACKTEST_IDEMPOTENCY_CONFLICT``；
- 已受理请求的重放不要求原策略仍可用：即使本地策略登记表不再包含该策略 / 版本，
  同键同配置仍返回原任务，同键异参仍返回冲突，而新键请求继续按未知策略返回 ``422``。
"""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from typing import Any

import pytest

from app.domain.strategy_registry import StrategyRegistry
from app.services.backtest import preflight as preflight_module
from app.services.backtest import task_execution as task_execution_module
from app.services.backtest.task_service import (
    BACKTEST_IDEMPOTENCY_CONFLICT,
    BACKTEST_TASK_START_FAILED,
)
from tests.test_backtest_tasks_admission import _admission_client
from tests.test_backtest_tasks_admission import _sample_a as _admission_sample_a
from tests.test_backtest_tasks_workflow_api import (
    _client,
    _poll_terminal,
    _read_state,
    _sample_a,
    _visible_entries,
    _workflow_app,
)

SUBMIT_URL = "/api/v1/backtest-tasks"
VALIDATE_URL = "/api/v1/backtest-tasks/validate"
HEADER = "Idempotency-Key"


def _equivalent_payload() -> dict[str, Any]:
    """与 ``_sample_a(price_tick="0.01")`` 等价但键顺序与十进制写法不同。"""
    return {
        "fee_per_unit": "0.000",
        "slippage": "0.0",
        "price_tick": "0.010",
        "min_trade_unit": 100,
        "risk_free_rate_annual": "0.00",
        "lookback_bars": 21,
        "initial_capital": "100000.000",
        "end_date": "2024-01-24",
        "start_date": "2024-01-01",
        "instrument_key": "600000.XSHG",
        "strategy_parameters": {"slow_period": 20, "fast_period": 5},
        "strategy_version": "1",
        "strategy_id": "dual-ma-long",
    }


def _error(response: Any) -> dict[str, Any]:
    payload = response.json()
    assert isinstance(payload, dict)
    error = payload["error"]
    assert isinstance(error, dict)
    return error


async def test_replay_while_running_and_terminal_returns_same_task_and_single_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entered = threading.Event()
    release = threading.Event()
    prepare_calls: list[str] = []
    real_prepare = task_execution_module.prepare_single_backtest

    def blocking_prepare(*args: Any, **kwargs: Any) -> Any:
        prepare_calls.append("prepare")
        entered.set()
        if not release.wait(15):
            raise RuntimeError("等待测试释放执行阻塞超时")
        return real_prepare(*args, **kwargs)

    monkeypatch.setattr(
        task_execution_module,
        "prepare_single_backtest",
        blocking_prepare,
    )

    original_payload = _sample_a(price_tick="0.01")
    key = "bt10-replay"

    async with _workflow_app(tmp_path, monkeypatch) as (
        application,
        _market_root,
        result_root,
    ):
        try:
            async with _client(application) as client:
                submitted = await client.post(
                    SUBMIT_URL,
                    json=original_payload,
                    headers={HEADER: key},
                )
                assert submitted.status_code == 202
                task_id = submitted.json()["task_id"]
                assert await asyncio.to_thread(entered.wait, 10)

                running = await client.get(f"{SUBMIT_URL}/{task_id}")
                assert running.status_code == 200
                assert running.json()["status"] == "running"

                with monkeypatch.context() as unavailable:
                    unavailable.setattr(
                        preflight_module,
                        "builtin_strategy_registry",
                        lambda: StrategyRegistry(),
                    )
                    replay_running = await client.post(
                        SUBMIT_URL,
                        content=json.dumps(
                            _equivalent_payload(), ensure_ascii=False
                        ),
                        headers={
                            "Content-Type": "application/json",
                            HEADER: key,
                        },
                    )
                assert replay_running.status_code == 200
                assert replay_running.json() == running.json()
                assert (
                    replay_running.headers["Location"]
                    == f"/api/v1/backtest-tasks/{task_id}"
                )
                assert len(prepare_calls) == 1

                release.set()
                terminal = await _poll_terminal(client, task_id)
                assert terminal["status"] == "succeeded"
                run_id = terminal["run_id"]
                assert run_id
                visible = _visible_entries(result_root)
                assert len(visible) == 1
                package_dir = result_root / visible[0]
                before_bytes = {
                    path.name: path.read_bytes()
                    for path in sorted(package_dir.iterdir())
                }

                replay_terminal = await client.post(
                    SUBMIT_URL,
                    content=json.dumps(_equivalent_payload(), ensure_ascii=False),
                    headers={
                        "Content-Type": "application/json",
                        HEADER: key,
                    },
                )
                assert replay_terminal.status_code == 200
                assert replay_terminal.json() == terminal
                assert (
                    replay_terminal.headers["Location"]
                    == f"/api/v1/backtest-tasks/{task_id}"
                )
                assert len(prepare_calls) == 1
                assert _visible_entries(result_root) == visible
                assert {
                    path.name: path.read_bytes()
                    for path in sorted(package_dir.iterdir())
                } == before_bytes

                changed_parameter = await client.post(
                    SUBMIT_URL,
                    json=_sample_a(
                        price_tick="0.01",
                        strategy_parameters={"fast_period": 10, "slow_period": 20},
                    ),
                    headers={HEADER: key},
                )
                assert changed_parameter.status_code == 409
                assert (
                    _error(changed_parameter)["code"]
                    == BACKTEST_IDEMPOTENCY_CONFLICT
                )

                omitted_tick = await client.post(
                    SUBMIT_URL,
                    json=_sample_a(),
                    headers={HEADER: key},
                )
                assert omitted_tick.status_code == 409
                assert (
                    _error(omitted_tick)["code"]
                    == BACKTEST_IDEMPOTENCY_CONFLICT
                )

                with monkeypatch.context() as unavailable:
                    unavailable.setattr(
                        preflight_module,
                        "builtin_strategy_registry",
                        lambda: StrategyRegistry(),
                    )
                    final_replay = await client.post(
                        SUBMIT_URL,
                        json=original_payload,
                        headers={HEADER: key},
                    )
                assert final_replay.status_code == 200
                assert final_replay.json()["task_id"] == task_id
                assert final_replay.json()["run_id"] == run_id
                assert len(prepare_calls) == 1
                assert _visible_entries(result_root) == visible

                state = _read_state(result_root)
                assert list(state["tasks"]) == [task_id]
                assert state["submissions"] == {key: task_id}
        finally:
            release.set()


async def test_accepted_replay_does_not_require_original_strategy_to_be_registered(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "results"
    root.mkdir()
    captured: list[Any] = []
    key = "bt10-unavailable-accepted"

    async with _admission_client(
        tmp_path,
        monkeypatch,
        root,
        executor=lambda handle: captured.append(handle),
    ) as (client, _application):
        submitted = await client.post(
            SUBMIT_URL,
            json=_admission_sample_a(),
            headers={HEADER: key},
        )
        assert submitted.status_code == 202
        body = submitted.json()
        task_id = body["task_id"]
        assert body["status"] == "accepted"

        monkeypatch.setattr(
            preflight_module,
            "builtin_strategy_registry",
            lambda: StrategyRegistry(),
        )
        rejected = await client.post(VALIDATE_URL, json=_admission_sample_a())
        assert rejected.status_code == 422

        replay = await client.post(
            SUBMIT_URL,
            json=_admission_sample_a(
                strategy_parameters={"slow_period": 20, "fast_period": 5},
                initial_capital="100000.00",
                risk_free_rate_annual="0.0",
                price_tick="0.010",
                slippage="0.000",
                fee_per_unit="0.0",
            ),
            headers={HEADER: key},
        )
        assert replay.status_code == 200
        assert replay.json() == body
        assert (
            replay.headers["Location"]
            == f"/api/v1/backtest-tasks/{task_id}"
        )

        conflict = await client.post(
            SUBMIT_URL,
            json=_admission_sample_a(
                strategy_parameters={"fast_period": 10, "slow_period": 20},
            ),
            headers={HEADER: key},
        )
        assert conflict.status_code == 409
        assert _error(conflict)["code"] == BACKTEST_IDEMPOTENCY_CONFLICT

        omitted_tick = _admission_sample_a()
        omitted_tick.pop("price_tick")
        tick_conflict = await client.post(
            SUBMIT_URL,
            json=omitted_tick,
            headers={HEADER: key},
        )
        assert tick_conflict.status_code == 409
        assert (
            _error(tick_conflict)["code"] == BACKTEST_IDEMPOTENCY_CONFLICT
        )

        new_key = await client.post(
            SUBMIT_URL,
            json=_admission_sample_a(),
            headers={HEADER: "bt10-unavailable-new"},
        )
        assert new_key.status_code == 422
        assert len(captured) == 1

        captured[0].slot.release()


async def test_terminal_replay_does_not_require_original_strategy_to_be_registered(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "results"
    root.mkdir()
    key = "bt10-unavailable-terminal"

    def failing_executor(handle: Any) -> None:
        raise RuntimeError("simulated startup failure")

    async with _admission_client(
        tmp_path,
        monkeypatch,
        root,
        executor=failing_executor,
    ) as (client, _application):
        submitted = await client.post(
            SUBMIT_URL,
            json=_admission_sample_a(),
            headers={HEADER: key},
        )
        assert submitted.status_code == 202
        body = submitted.json()
        assert body["status"] == "failed"
        assert body["started_at"] is None
        assert body["run_id"] is None
        assert body["error"]["code"] == BACKTEST_TASK_START_FAILED

        monkeypatch.setattr(
            preflight_module,
            "builtin_strategy_registry",
            lambda: StrategyRegistry(),
        )
        rejected = await client.post(VALIDATE_URL, json=_admission_sample_a())
        assert rejected.status_code == 422

        replay = await client.post(
            SUBMIT_URL,
            content=json.dumps(
                {
                    "fee_per_unit": "0.000",
                    "slippage": "0.0",
                    "price_tick": "0.010",
                    "min_trade_unit": 100,
                    "risk_free_rate_annual": "0.00",
                    "lookback_bars": 21,
                    "initial_capital": "100000.000",
                    "end_date": "2024-01-24",
                    "start_date": "2024-01-01",
                    "instrument_key": "600000.XSHG",
                    "strategy_parameters": {
                        "slow_period": 20,
                        "fast_period": 5,
                    },
                    "strategy_version": "1",
                    "strategy_id": "dual-ma-long",
                },
                ensure_ascii=False,
            ),
            headers={"Content-Type": "application/json", HEADER: key},
        )
        assert replay.status_code == 200
        assert replay.json() == body
        assert (
            replay.headers["Location"]
            == f"/api/v1/backtest-tasks/{body['task_id']}"
        )
