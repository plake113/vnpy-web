"""回测任务复制成功任务并复跑验收测试（issue #140，BT27）。

通过真实应用生命周期下的 HTTP 客户端验证：

- 成功任务可用原 ``Idempotency-Key`` 重放返回原任务且不新增任务或结果包；复制任务
  详情中的完整 ``request``（含提交时省略 ``price_tick`` 的情形），以新键和
  ``source_task_id`` 原样复跑或只改快周期，得到新任务与新运行，任务请求只保存本次
  直接来源，不覆盖原任务记录或原结果包字节；
- 来源配置不隐式合并：缺少必填字段仍返回 ``422``；新任务从受理、进度到错误均独立，
  不继承来源任务的账户、持仓、反馈、旧错误或更早来源；同键修改或移除来源返回
  ``409 BACKTEST_IDEMPOTENCY_CONFLICT``，重放原配置仍返回原任务；
- 复跑按当下合约元数据与行情重新校验：元数据变化反映到新结果规格，旧规格与当前
  元数据冲突时任务在执行阶段失败且不产生结果包，行情变化反映到新运行快照与执行价，
  原任务与原结果保持逐字节不变；
- 显式来源必须是已存在的终态任务：未知来源返回 ``404``，尚未结束的来源返回
  ``409 BACKTEST_SOURCE_NOT_TERMINAL``；拒绝不写任务、不消耗提交键、不占执行名额，
  来源结束后可用被拒的键再次提交。
"""

from __future__ import annotations

import asyncio
import copy
import json
import threading
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import create_async_engine

from app.models.market_data import InstrumentRecord
from app.services.backtest import task_execution as task_execution_module
from app.services.backtest.task_service import (
    BACKTEST_IDEMPOTENCY_CONFLICT,
    BACKTEST_SOURCE_NOT_TERMINAL,
    BACKTEST_TASK_EXECUTION_FAILED,
    BACKTEST_TASK_NOT_FOUND,
)
from tests.market_seed import write_daily_attributed
from tests.test_backtest_tasks_workflow_api import (
    _client,
    _poll_terminal,
    _read_state,
    _sample_a,
    _visible_entries,
    _workflow_app,
)
from tests.test_cli_backtest_p0_acceptance import (
    PARENT_SPEC_CLOSES,
    close_naive,
)

SUBMIT_URL = "/api/v1/backtest-tasks"
RESULTS_URL = "/api/v1/backtests"
HEADER = "Idempotency-Key"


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


async def _result_executions(client: Any, run_id: str) -> list[dict[str, Any]]:
    response = await client.get(
        f"{RESULTS_URL}/{run_id}/executions",
        params={"page": 1, "page_size": 50},
    )
    assert response.status_code == 200
    items = response.json()["items"]
    assert isinstance(items, list)
    return items


def _write_changed_parent_spec_market(root: Path) -> None:
    """把最后四个交易日收盘改为 104，验证复跑读取当下行情而非来源快照。"""
    rows: list[tuple[Any, ...]] = []
    for index, close in enumerate(PARENT_SPEC_CLOSES):
        adjusted = 104.0 if index >= 20 else close
        day = index + 1
        for symbol in ("000300", "600000"):
            rows.append(
                (
                    "XSHG",
                    symbol,
                    close_naive(day),
                    adjusted,
                    adjusted + 1.0,
                    adjusted - 1.0,
                    adjusted,
                    10000,
                    adjusted * 10000,
                    3,
                )
            )
    write_daily_attributed(root, rows)


async def _update_tick_size(database_path: Path, tick_size: Decimal) -> None:
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{database_path.as_posix()}"
    )
    try:
        async with engine.begin() as connection:
            await connection.execute(
                update(InstrumentRecord)
                .where(
                    InstrumentRecord.mic == "XSHG",
                    InstrumentRecord.symbol == "600000",
                )
                .values(tick_size=tick_size)
            )
    finally:
        await engine.dispose()


async def test_copy_succeeded_request_reruns_with_direct_source_and_keeps_original(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _workflow_app(tmp_path, monkeypatch) as (
        application,
        _market_root,
        result_root,
    ), _client(application) as client:
        payload_a = _sample_a()
        submitted_a = await _submit(client, payload_a, "bt27-a")
        assert submitted_a.status_code == 202
        accepted_a = submitted_a.json()
        assert accepted_a["status"] == "accepted"
        assert accepted_a["progress"] == {
            "completed_sessions": 0,
            "total_sessions": None,
        }
        assert accepted_a["run_id"] is None
        assert accepted_a["error"] is None
        task_a = accepted_a["task_id"]

        done_a = await _poll_terminal(client, task_a)
        assert done_a["status"] == "succeeded"
        assert done_a["stage"] == "publishing"
        assert done_a["progress"] == {
            "completed_sessions": 24,
            "total_sessions": 24,
        }
        assert done_a["error"] is None
        run_a = done_a["run_id"]
        assert isinstance(run_a, str) and run_a
        # 提交时省略 price_tick：详情 request 也省略该字段，复制后可直接再提交。
        assert "price_tick" not in done_a["request"]
        detail_a = await client.get(f"{SUBMIT_URL}/{task_a}")
        assert detail_a.status_code == 200
        assert detail_a.json() == done_a
        state_a = _read_state(result_root)["tasks"][task_a]
        snapshot_a = _visible_snapshot(result_root)
        assert len(snapshot_a) == 6
        result_a_before = (
            await client.get(f"{RESULTS_URL}/{run_a}")
        ).json()
        assert result_a_before["instrument_spec"]["price_tick"] == "0.01"
        executions_a = await _result_executions(client, run_a)
        assert len(executions_a) == 1
        assert executions_a[0]["session_ts"].startswith("2024-01-22T07:00:00")
        assert executions_a[0]["price"] == "102"

        # 原键同参重放返回原任务，不新增任务、提交键或结果包。
        replay_a = await _submit(client, payload_a, "bt27-a")
        assert replay_a.status_code == 200
        assert replay_a.json() == done_a
        state_replay = _read_state(result_root)
        assert set(state_replay["tasks"]) == {task_a}
        assert list(state_replay["submissions"]) == ["bt27-a"]
        assert _visible_snapshot(result_root) == snapshot_a

        # 复制成功任务的完整 request，附直接来源并以新键原样复跑。
        copied_a = copy.deepcopy(done_a["request"])
        assert "source_task_id" not in copied_a
        assert "source_run_id" not in copied_a
        # 复制详情 request 后即使省略 price_tick，用原键重放仍命中原任务。
        replay_copied = await _submit(client, copied_a, "bt27-a")
        assert replay_copied.status_code == 200
        assert replay_copied.json() == done_a
        assert _visible_snapshot(result_root) == snapshot_a

        payload_b = {**copied_a, "source_task_id": task_a}
        submitted_b = await _submit(client, payload_b, "bt27-b")
        assert submitted_b.status_code == 202
        accepted_b = submitted_b.json()
        task_b = accepted_b["task_id"]
        assert task_b != task_a
        assert accepted_b["status"] == "accepted"
        assert accepted_b["progress"] == {
            "completed_sessions": 0,
            "total_sessions": None,
        }
        assert accepted_b["run_id"] is None
        assert accepted_b["error"] is None
        assert accepted_b["request_id"] != done_a["request_id"]
        assert accepted_b["request"] == payload_b

        done_b = await _poll_terminal(client, task_b)
        assert done_b["status"] == "succeeded"
        assert done_b["error"] is None
        assert done_b["progress"] == {
            "completed_sessions": 24,
            "total_sessions": 24,
        }
        run_b = done_b["run_id"]
        assert isinstance(run_b, str) and run_b != run_a
        assert done_b["request"] == payload_b
        assert done_b["request"]["source_task_id"] == task_a
        assert "source_run_id" not in done_b["request"]
        assert done_b["request"]["strategy_parameters"] == {
            "fast_period": 5,
            "slow_period": 20,
        }

        # 原任务记录与原结果包逐字节不变，新运行独立发布。
        state_b = _read_state(result_root)["tasks"]
        assert state_b[task_a] == state_a
        snapshot_b = _visible_snapshot(result_root)
        assert len(snapshot_b) == 12
        for path, content in snapshot_a.items():
            assert snapshot_b[path] == content
        detail_b_result = (await client.get(f"{RESULTS_URL}/{run_b}")).json()
        assert detail_b_result["run_id"] == run_b
        assert detail_b_result["strategy"]["parameters"] == {
            "fast_period": 5,
            "slow_period": 20,
        }
        assert (
            detail_b_result["market_data"]["snapshot_id"]
            == result_a_before["market_data"]["snapshot_id"]
        )
        executions_b = await _result_executions(client, run_b)
        assert len(executions_b) == 1
        assert executions_b[0]["session_ts"] == executions_a[0]["session_ts"]
        assert executions_b[0]["price"] == executions_a[0]["price"] == "102"
        compare_ab = await client.get(
            f"{RESULTS_URL}/compare",
            params={"base_run_id": run_a, "candidate_run_id": run_b},
        )
        assert compare_ab.status_code == 200
        compare_ab_body = compare_ab.json()
        assert compare_ab_body["status"] == "comparable"
        assert all(
            item["status"] == "same"
            for item in compare_ab_body["conditions"]
        )
        assert compare_ab_body["strategy"]["parameter_changes"] == []
        assert compare_ab_body["executions"]["status"] == "identical"

        # 不隐式合并来源配置：只给来源、缺少必填字段仍返回 422。
        missing = await _submit(
            client,
            {"source_task_id": task_a},
            "bt27-missing-fields",
        )
        assert missing.status_code == 422
        missing_body = missing.json()
        assert missing_body["error"]["code"] == "VALIDATION_ERROR"
        missing_locations = {
            tuple(detail["loc"])
            for detail in missing_body["error"]["details"]
        }
        assert ("body", "instrument_key") in missing_locations
        assert ("body", "strategy_id") in missing_locations
        assert ("body", "initial_capital") in missing_locations
        state_missing = _read_state(result_root)
        assert set(state_missing["tasks"]) == {task_a, task_b}
        assert "bt27-missing-fields" not in state_missing["submissions"]
        assert len(_visible_snapshot(result_root)) == 12

        # 复制上一次复跑的 request，只改快周期并把直接来源换成本次来源；
        # 更早来源不再出现在任务请求中。
        copied_b = copy.deepcopy(done_b["request"])
        assert copied_b["source_task_id"] == task_a
        copied_b["source_task_id"] = task_b
        copied_b["strategy_parameters"]["fast_period"] = 10
        submitted_c = await _submit(client, copied_b, "bt27-c")
        assert submitted_c.status_code == 202
        task_c = submitted_c.json()["task_id"]
        assert task_c not in {task_a, task_b}
        done_c = await _poll_terminal(client, task_c)
        assert done_c["status"] == "succeeded"
        assert done_c["error"] is None
        run_c = done_c["run_id"]
        assert isinstance(run_c, str) and run_c not in {run_a, run_b}
        assert done_c["request"] == copied_b
        assert done_c["request"]["source_task_id"] == task_b
        assert "source_run_id" not in done_c["request"]
        assert done_c["request"]["strategy_parameters"] == {
            "fast_period": 10,
            "slow_period": 20,
        }
        assert task_a not in json.dumps(
            done_c["request"], ensure_ascii=False, sort_keys=True
        )
        assert done_c["request_id"] != accepted_b["request_id"]

        state_c = _read_state(result_root)["tasks"]
        assert state_c[task_a] == state_a
        assert state_c[task_b] == state_b[task_b]
        snapshot_c = _visible_snapshot(result_root)
        assert len(snapshot_c) == 18
        for path, content in snapshot_b.items():
            assert snapshot_c[path] == content

        # 独立账户与持仓：快周期 10 只在第 24 个会话开仓，不继承来源的仓位。
        executions_c = await _result_executions(client, run_c)
        assert len(executions_c) == 1
        assert executions_c[0]["session_ts"].startswith("2024-01-24T07:00:00")
        assert executions_c[0]["price"] == "102"
        positions_c = await client.get(
            f"{RESULTS_URL}/{run_c}/positions",
            params={"page": 1, "page_size": 50},
        )
        assert positions_c.status_code == 200
        position_items = positions_c.json()["items"]
        assert position_items
        assert all(
            item["as_of"].startswith("2024-01-24T07:00:00")
            for item in position_items
        )
        compare_ac = await client.get(
            f"{RESULTS_URL}/compare",
            params={"base_run_id": run_a, "candidate_run_id": run_c},
        )
        assert compare_ac.status_code == 200
        compare_ac_body = compare_ac.json()
        assert compare_ac_body["status"] == "comparable"
        assert compare_ac_body["strategy"]["single_parameter_control"] is True
        assert compare_ac_body["strategy"]["parameter_changes"] == [
            {
                "name": "fast_period",
                "a_value": 5,
                "b_value": 10,
                "a_present": True,
                "b_present": True,
                "status": "changed",
            }
        ]
        assert compare_ac_body["executions"]["status"] == "different"
        assert (
            compare_ac_body["executions"]["first_difference"]["session_ts"]
            .startswith("2024-01-22T07:00:00")
        )

        listing = await client.get(
            RESULTS_URL, params={"page": 1, "page_size": 50}
        )
        assert listing.status_code == 200
        assert {item["run_id"] for item in listing.json()["items"]} == {
            run_a,
            run_b,
            run_c,
        }

        # 修改来源后误用原键返回 409；原配置重放仍返回原任务。
        changed_source = copy.deepcopy(payload_b)
        changed_source["source_task_id"] = task_c
        conflict = await _submit(client, changed_source, "bt27-b")
        assert conflict.status_code == 409
        assert conflict.json()["error"]["code"] == BACKTEST_IDEMPOTENCY_CONFLICT

        removed_source = copy.deepcopy(payload_b)
        removed_source.pop("source_task_id")
        conflict_removed = await _submit(client, removed_source, "bt27-b")
        assert conflict_removed.status_code == 409
        assert (
            conflict_removed.json()["error"]["code"]
            == BACKTEST_IDEMPOTENCY_CONFLICT
        )

        replay_b = await _submit(client, payload_b, "bt27-b")
        assert replay_b.status_code == 200
        assert replay_b.json() == done_b
        final_state = _read_state(result_root)
        assert set(final_state["tasks"]) == {task_a, task_b, task_c}
        assert set(final_state["submissions"]) == {
            "bt27-a",
            "bt27-b",
            "bt27-c",
        }
        assert _visible_snapshot(result_root) == snapshot_c


async def test_rerun_revalidates_current_market_and_metadata(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _workflow_app(tmp_path, monkeypatch) as (
        application,
        market_root,
        result_root,
    ), _client(application) as client:
        submitted_a = await _submit(client, _sample_a(), "bt27-reval-a")
        assert submitted_a.status_code == 202
        task_a = submitted_a.json()["task_id"]
        done_a = await _poll_terminal(client, task_a)
        assert done_a["status"] == "succeeded"
        run_a = done_a["run_id"]
        request_a = copy.deepcopy(done_a["request"])
        assert "price_tick" not in request_a
        state_a = _read_state(result_root)["tasks"][task_a]
        snapshot_a = _visible_snapshot(result_root)
        result_a_before = (
            await client.get(f"{RESULTS_URL}/{run_a}")
        ).json()
        assert result_a_before["instrument_spec"]["price_tick"] == "0.01"
        executions_a = await _result_executions(client, run_a)
        assert executions_a[0]["price"] == "102"

        # 来源成功后更新当前元数据与行情；复跑必须按当下事实重新校验。
        await _update_tick_size(tmp_path / "app.db", Decimal("0.02"))
        _write_changed_parent_spec_market(market_root)

        payload_b = {**request_a, "source_task_id": task_a}
        submitted_b = await _submit(client, payload_b, "bt27-reval-b")
        assert submitted_b.status_code == 202
        task_b = submitted_b.json()["task_id"]
        done_b = await _poll_terminal(client, task_b)
        assert done_b["status"] == "succeeded"
        assert done_b["error"] is None
        run_b = done_b["run_id"]
        assert isinstance(run_b, str) and run_b != run_a
        assert done_b["request"]["source_task_id"] == task_a
        result_b = (await client.get(f"{RESULTS_URL}/{run_b}")).json()
        assert result_b["instrument_spec"]["price_tick"] == "0.02"
        assert (
            result_b["instrument_spec"]["sources"]["price_tick"]
            == "metadata"
        )
        assert (
            result_b["market_data"]["snapshot_id"]
            != result_a_before["market_data"]["snapshot_id"]
        )
        executions_b = await _result_executions(client, run_b)
        assert len(executions_b) == 1
        assert executions_b[0]["session_ts"].startswith("2024-01-22T07:00:00")
        assert executions_b[0]["price"] == "104"

        # 原任务、原结果详情与原结果包保持原值。
        assert _read_state(result_root)["tasks"][task_a] == state_a
        assert (await client.get(f"{RESULTS_URL}/{run_a}")).json() == (
            result_a_before
        )
        snapshot_b = _visible_snapshot(result_root)
        assert len(snapshot_b) == 12
        for path, content in snapshot_a.items():
            assert snapshot_b[path] == content

        # 显式沿用来源时的旧价格变动单位，在当前元数据下应失败且不发布结果。
        conflict_payload = {
            **request_a,
            "price_tick": "0.01",
            "source_task_id": task_a,
        }
        submitted_conflict = await _submit(
            client, conflict_payload, "bt27-reval-conflict"
        )
        assert submitted_conflict.status_code == 202
        task_conflict = submitted_conflict.json()["task_id"]
        done_conflict = await _poll_terminal(client, task_conflict)
        assert done_conflict["status"] == "failed"
        assert done_conflict["stage"] == "preparing"
        assert done_conflict["run_id"] is None
        assert done_conflict["error"]["code"] == BACKTEST_TASK_EXECUTION_FAILED
        details = done_conflict["error"]["details"]
        assert details["reason"] == "PRICE_TICK_CONFLICT"
        assert details["fields"] == ["price_tick"]
        assert _read_state(result_root)["tasks"][task_a] == state_a
        snapshot_c = _visible_snapshot(result_root)
        assert set(snapshot_c) == set(snapshot_b)
        for path, content in snapshot_b.items():
            assert snapshot_c[path] == content
        assert _visible_entries(result_root) == sorted(
            {
                path.split("/", 1)[0]
                for path in snapshot_c
            }
        )


async def test_rerun_rejects_unknown_or_non_terminal_source_without_consuming_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entered = threading.Event()
    release = threading.Event()
    real_prepare = task_execution_module.prepare_single_backtest

    def blocking_prepare(*args: Any, **kwargs: Any) -> Any:
        if not entered.is_set():
            entered.set()
            if not release.wait(15):
                raise RuntimeError("等待测试释放执行阻塞超时")
        return real_prepare(*args, **kwargs)

    monkeypatch.setattr(
        task_execution_module,
        "prepare_single_backtest",
        blocking_prepare,
    )

    async with _workflow_app(tmp_path, monkeypatch) as (
        application,
        _market_root,
        result_root,
    ):
        try:
            async with _client(application) as client:
                submitted_a = await _submit(
                    client, _sample_a(), "bt27-source-a"
                )
                assert submitted_a.status_code == 202
                task_a = submitted_a.json()["task_id"]
                assert await asyncio.to_thread(entered.wait, 10)
                running_a = await client.get(f"{SUBMIT_URL}/{task_a}")
                assert running_a.status_code == 200
                assert running_a.json()["status"] == "running"

                active_payload = {
                    **_sample_a(),
                    "source_task_id": task_a,
                }
                active = await _submit(
                    client, active_payload, "bt27-source-active"
                )
                assert active.status_code == 409
                active_error = active.json()["error"]
                assert active_error["code"] == BACKTEST_SOURCE_NOT_TERMINAL
                assert active_error["details"]["source_task_id"] == task_a
                assert active_error["details"]["status"] == "running"

                unknown_payload = {
                    **_sample_a(),
                    "source_task_id": "f" * 32,
                }
                unknown = await _submit(
                    client, unknown_payload, "bt27-source-unknown"
                )
                assert unknown.status_code == 404
                unknown_error = unknown.json()["error"]
                assert unknown_error["code"] == BACKTEST_TASK_NOT_FOUND
                assert unknown_error["details"] == {
                    "source_task_id": "f" * 32
                }

                missing = await _submit(
                    client,
                    {"source_task_id": task_a},
                    "bt27-source-missing",
                )
                assert missing.status_code == 422

                state = _read_state(result_root)
                assert set(state["tasks"]) == {task_a}
                assert set(state["submissions"]) == {"bt27-source-a"}
                assert (
                    await client.get(f"{SUBMIT_URL}/{task_a}")
                ).json()["status"] == "running"

                release.set()
                done_a = await _poll_terminal(client, task_a)
                assert done_a["status"] == "succeeded"
                run_a = done_a["run_id"]

                # 来源结束后，被拒的键与完整配置可重新提交并独立完成。
                retried = await _submit(
                    client, active_payload, "bt27-source-active"
                )
                assert retried.status_code == 202
                task_b = retried.json()["task_id"]
                assert task_b != task_a
                done_b = await _poll_terminal(client, task_b)
                assert done_b["status"] == "succeeded"
                assert done_b["run_id"] != run_a
                assert done_b["request"]["source_task_id"] == task_a
                assert done_b["error"] is None
        finally:
            release.set()
