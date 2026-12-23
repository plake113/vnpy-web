"""历史回测任务列表筛选、分页与只读性验收测试（issue #139，BT26）。

通过真实应用生命周期下的 HTTP 客户端验证：

- 按状态、策略标识与标的复合键筛选任务，组合条件取交集；先筛选后分页，
  按创建时间降序、同刻按任务标识升序稳定排列；空结果、越界页与非法分页反馈
  正确；任务摘要包含身份、标的、策略版本、状态、阶段、进度、时间与成功运行
  标识，并可定位任务详情；
- 无结果任务（失败 / 取消 / 中断 / 未完成）不会进入结果列表；既有 CLI 结果包
  仍可被原只读结果接口查询，任务列表不会为此补造任务记录；
- 列表与筛选查询只读：不访问数据库或行情库，不触发恢复、发布或重算，查询前后
  状态文件与已有结果包逐字节不变；默认只读部署（写入开关关闭）仍可查询。
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ClassVar

import pytest

from app.cli import backtest as cli
from app.services.backtest import task_service as task_service_module
from app.services.backtest.task_service import (
    BACKTEST_TASK_INTERRUPTED,
    BACKTEST_TASK_NOT_FOUND,
    BACKTEST_TASK_START_FAILED,
    TaskExecutionHandle,
)
from app.services.backtest.task_store import TASK_STATE_FILENAME
from tests.test_backtest_tasks_review_api import (
    _cli_run_args,
    _running_app,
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
from tests.test_cli_backtest import install_settings, seed_database
from tests.test_cli_backtest_p0_acceptance import write_parent_spec_market

LIST_URL = SUBMIT_URL
SUMMARY_FIELDS = {
    "task_id",
    "request_id",
    "strategy_id",
    "strategy_version",
    "instrument_key",
    "status",
    "stage",
    "progress",
    "run_id",
    "created_at",
    "started_at",
    "updated_at",
    "finished_at",
}


class _FrozenDatetime(datetime):
    """可控 UTC 时钟：用于让多条 HTTP 任务具有相同创建时刻。"""

    frozen: ClassVar[datetime] = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)

    @classmethod
    def now(cls, tz: Any = None) -> _FrozenDatetime:
        value = cls.frozen
        if not isinstance(value, cls):
            value = cls(
                value.year,
                value.month,
                value.day,
                value.hour,
                value.minute,
                value.second,
                value.microsecond,
                tzinfo=value.tzinfo,
            )
        if tz is None:
            return value
        converted = value.astimezone(tz)
        assert isinstance(converted, cls)
        return converted


def _sample(
    *,
    strategy_id: str = "dual-ma-long",
    strategy_version: str = "1",
    strategy_parameters: dict[str, int | str] | None = None,
    instrument_key: str = "600000.XSHG",
) -> dict[str, Any]:
    payload = _sample_a(instrument_key=instrument_key)
    payload["strategy_id"] = strategy_id
    payload["strategy_version"] = strategy_version
    payload["strategy_parameters"] = (
        {"fast_period": 5, "slow_period": 20}
        if strategy_parameters is None
        else strategy_parameters
    )
    return payload


def _artifact_bytes(root: Path) -> dict[str, dict[str, bytes]]:
    return {
        name: {
            path.name: path.read_bytes()
            for path in sorted((root / name).iterdir(), key=lambda item: item.name)
        }
        for name in _visible_entries(root)
    }


async def _list_ids(
    client: Any,
    params: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    response = await client.get(LIST_URL, params=params or {})
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {"items", "total", "page", "page_size", "pages"}
    return body, [item["task_id"] for item in body["items"]]


@pytest.mark.asyncio
async def test_task_list_filters_orders_paginates_and_keeps_history_read_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(task_service_module, "datetime", _FrozenDatetime)
    t1 = _FrozenDatetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    t2 = _FrozenDatetime(2026, 1, 2, 5, 6, 7, tzinfo=UTC)
    _FrozenDatetime.frozen = t1

    async with _workflow_app(tmp_path, monkeypatch) as (
        application,
        _market_root,
        result_root,
    ), _client(application) as client:
        background = application.state.backtest_task_executor
        assert callable(background)

        # A：真实后台执行并成功发布，产生唯一结果包。
        submitted_a = await client.post(
            SUBMIT_URL,
            json=_sample(),
            headers={HEADER: "bt26-succeeded"},
        )
        assert submitted_a.status_code == 202, submitted_a.text
        task_a = submitted_a.json()["task_id"]
        terminal_a = await _poll_terminal(client, task_a)
        assert terminal_a["status"] == "succeeded"
        run_a = terminal_a["run_id"]
        assert isinstance(run_a, str) and run_a

        # B：执行器启动失败 -> failed（无开始时刻、无运行标识）。
        def failing_executor(handle: TaskExecutionHandle) -> None:
            raise RuntimeError("boom")

        application.state.backtest_task_executor = failing_executor
        submitted_b = await client.post(
            SUBMIT_URL,
            json=_sample(instrument_key="000300.XSHG"),
            headers={HEADER: "bt26-failed"},
        )
        assert submitted_b.status_code == 202, submitted_b.text
        body_b = submitted_b.json()
        assert body_b["status"] == "failed"
        assert body_b["error"]["code"] == BACKTEST_TASK_START_FAILED
        task_b = body_b["task_id"]

        captured: list[TaskExecutionHandle] = []
        application.state.backtest_task_executor = captured.append

        # C：受理后取消 -> cancelled（无结果包）。
        submitted_c = await client.post(
            SUBMIT_URL,
            json=_sample(
                strategy_id="smoke-long",
                strategy_parameters={},
                instrument_key="000300.XSHG",
            ),
            headers={HEADER: "bt26-cancelled-1"},
        )
        assert submitted_c.status_code == 202, submitted_c.text
        task_c = submitted_c.json()["task_id"]
        cancelled_c = await client.post(f"{SUBMIT_URL}/{task_c}/cancel")
        assert cancelled_c.status_code == 200, cancelled_c.text
        assert cancelled_c.json()["status"] == "cancelled"

        # D：模拟原执行者在受理后退出，由下一次受理前核对收尾为 interrupted。
        submitted_d = await client.post(
            SUBMIT_URL,
            json=_sample(),
            headers={HEADER: "bt26-interrupted"},
        )
        assert submitted_d.status_code == 202, submitted_d.text
        task_d = submitted_d.json()["task_id"]
        handle_d = next(
            handle
            for handle in captured
            if handle.record.task_id == task_d
        )
        handle_d.slot.release()

        # E：提交触发 D 的恢复核对，新任务随后直接取消 -> cancelled。
        submitted_e = await client.post(
            SUBMIT_URL,
            json=_sample(
                strategy_id="smoke-long",
                strategy_parameters={},
                instrument_key="600000.XSHG",
            ),
            headers={HEADER: "bt26-cancelled-2"},
        )
        assert submitted_e.status_code == 202, submitted_e.text
        task_e = submitted_e.json()["task_id"]
        cancelled_e = await client.post(f"{SUBMIT_URL}/{task_e}/cancel")
        assert cancelled_e.status_code == 200, cancelled_e.text
        assert cancelled_e.json()["status"] == "cancelled"

        # F：稍后创建的第二条 smoke-long / 600000.XSHG 取消任务，验证时间降序。
        _FrozenDatetime.frozen = t2
        submitted_f = await client.post(
            SUBMIT_URL,
            json=_sample(
                strategy_id="smoke-long",
                strategy_parameters={},
                instrument_key="600000.XSHG",
            ),
            headers={HEADER: "bt26-cancelled-3"},
        )
        assert submitted_f.status_code == 202, submitted_f.text
        task_f = submitted_f.json()["task_id"]
        cancelled_f = await client.post(f"{SUBMIT_URL}/{task_f}/cancel")
        assert cancelled_f.status_code == 200, cancelled_f.text
        assert cancelled_f.json()["status"] == "cancelled"

        state_path = result_root / TASK_STATE_FILENAME
        state_before = state_path.read_bytes()
        state_mtime_before = state_path.stat().st_mtime_ns
        packages_before = _artifact_bytes(result_root)
        visible_before = _visible_entries(result_root)

        # 任务详情：未产生结果的尝试可按任务标识只读查回。
        details: dict[str, dict[str, Any]] = {}
        for task_id in (task_a, task_b, task_c, task_d, task_e, task_f):
            detail = await client.get(f"{SUBMIT_URL}/{task_id}")
            assert detail.status_code == 200, detail.text
            details[task_id] = detail.json()
        assert details[task_a]["status"] == "succeeded"
        assert details[task_a]["run_id"] == run_a
        assert details[task_b]["status"] == "failed"
        assert details[task_b]["started_at"] is None
        assert details[task_b]["run_id"] is None
        assert details[task_d]["status"] == "interrupted"
        assert details[task_d]["error"]["code"] == BACKTEST_TASK_INTERRUPTED
        assert details[task_d]["run_id"] is None

        # 默认列表：先按创建时间降序，同刻按任务标识升序。
        first_page, ordered_ids = await _list_ids(client)
        tied_ids = sorted([task_a, task_b, task_c, task_d, task_e])
        expected_ids = [task_f, *tied_ids]
        assert ordered_ids == expected_ids
        assert first_page["total"] == 6
        assert first_page["page"] == 1
        assert first_page["page_size"] == 20
        assert first_page["pages"] == 1

        for item in first_page["items"]:
            detail = details[item["task_id"]]
            assert set(item) == SUMMARY_FIELDS
            assert item["request_id"] == detail["request_id"]
            assert item["strategy_id"] == detail["request"]["strategy_id"]
            assert item["strategy_version"] == detail["request"]["strategy_version"]
            assert item["instrument_key"] == detail["request"]["instrument_key"]
            assert item["status"] == detail["status"]
            assert item["stage"] == detail["stage"]
            assert item["progress"] == detail["progress"]
            assert item["run_id"] == detail["run_id"]
            for field in (
                "created_at",
                "started_at",
                "updated_at",
                "finished_at",
            ):
                assert item[field] == detail[field]

        summary_a = next(
            item for item in first_page["items"] if item["task_id"] == task_a
        )
        assert summary_a["strategy_id"] == "dual-ma-long"
        assert summary_a["strategy_version"] == "1"
        assert summary_a["instrument_key"] == "600000.XSHG"
        assert summary_a["status"] == "succeeded"
        assert summary_a["stage"] == "publishing"
        assert summary_a["progress"] == {
            "completed_sessions": 24,
            "total_sessions": 24,
        }
        assert summary_a["run_id"] == run_a
        assert summary_a["finished_at"] is not None
        summary_d = next(
            item for item in first_page["items"] if item["task_id"] == task_d
        )
        assert summary_d["status"] == "interrupted"
        assert summary_d["stage"] is None
        assert summary_d["progress"] == {
            "completed_sessions": 0,
            "total_sessions": None,
        }
        assert summary_d["run_id"] is None

        # 状态筛选。
        body, ids = await _list_ids(client, {"status": "succeeded"})
        assert ids == [task_a]
        assert body["total"] == 1
        body, ids = await _list_ids(client, {"status": "failed"})
        assert ids == [task_b]
        body, ids = await _list_ids(client, {"status": "interrupted"})
        assert ids == [task_d]
        body, ids = await _list_ids(client, {"status": "cancelled"})
        assert ids == [task_f, *sorted([task_c, task_e])]
        assert body["total"] == 3

        # 策略 / 标的筛选与交集。
        body, ids = await _list_ids(client, {"strategy_id": "dual-ma-long"})
        assert ids == sorted([task_a, task_b, task_d])
        body, ids = await _list_ids(client, {"instrument_key": "000300.XSHG"})
        assert ids == sorted([task_b, task_c])
        body, ids = await _list_ids(
            client,
            {
                "strategy_id": "dual-ma-long",
                "instrument_key": "000300.XSHG",
            },
        )
        assert ids == [task_b]
        assert body["total"] == 1
        body, ids = await _list_ids(
            client,
            {
                "status": "cancelled",
                "strategy_id": "smoke-long",
                "instrument_key": "600000.XSHG",
            },
        )
        assert ids == [task_f, task_e]
        assert body["total"] == 2
        body, ids = await _list_ids(client, {"strategy_id": "smoke-long"})
        assert ids == [task_f, *sorted([task_c, task_e])]

        # 空结果：无匹配任务时明确返回空页与 0 页。
        body, ids = await _list_ids(
            client,
            {"status": "succeeded", "strategy_id": "smoke-long"},
        )
        assert ids == []
        assert body["total"] == 0
        assert body["page"] == 1
        assert body["page_size"] == 20
        assert body["pages"] == 0

        # 先筛选后分页与越界页。
        for page, expected in (
            (1, expected_ids[0:2]),
            (2, expected_ids[2:4]),
            (3, expected_ids[4:6]),
        ):
            body, ids = await _list_ids(
                client, {"page": page, "page_size": 2}
            )
            assert ids == expected
            assert body["total"] == 6
            assert body["page"] == page
            assert body["page_size"] == 2
            assert body["pages"] == 3
        beyond, ids = await _list_ids(client, {"page": 4, "page_size": 2})
        assert ids == []
        assert beyond["total"] == 6
        assert beyond["page"] == 4
        assert beyond["page_size"] == 2
        assert beyond["pages"] == 3

        cancelled_order = [task_f, *sorted([task_c, task_e])]
        for page, expected in enumerate(cancelled_order, start=1):
            body, ids = await _list_ids(
                client,
                {"status": "cancelled", "page": page, "page_size": 1},
            )
            assert ids == [expected]
            assert body["total"] == 3
            assert body["pages"] == 3
            assert body["page"] == page
            assert body["page_size"] == 1
        filtered_beyond, ids = await _list_ids(
            client,
            {"status": "cancelled", "page": 4, "page_size": 1},
        )
        assert ids == []
        assert filtered_beyond["total"] == 3
        assert filtered_beyond["page"] == 4
        assert filtered_beyond["pages"] == 3
        empty_filtered, ids = await _list_ids(
            client,
            {"status": "succeeded", "page": 2, "page_size": 1},
        )
        assert ids == []
        assert empty_filtered["total"] == 1
        assert empty_filtered["page"] == 2
        assert empty_filtered["pages"] == 1

        # 非法筛选与分页参数返回统一 422 字段级错误，不泄露本机路径。
        for params, field in (
            ({"status": "unknown"}, "status"),
            ({"page": 0}, "page"),
            ({"page": -1}, "page"),
            ({"page": "abc"}, "page"),
            ({"page_size": 0}, "page_size"),
            ({"page_size": 101}, "page_size"),
            ({"strategy_id": ""}, "strategy_id"),
            ({"instrument_key": ""}, "instrument_key"),
        ):
            response = await client.get(LIST_URL, params=params)
            assert response.status_code == 422, (params, response.text)
            body = response.json()
            assert set(body) == {"error", "request_id"}
            assert body["error"]["code"] == "VALIDATION_ERROR"
            details = body["error"]["details"]
            assert isinstance(details, list)
            assert any(
                isinstance(entry, dict)
                and field in entry.get("loc", [])
                for entry in details
            ), body
            assert str(tmp_path) not in response.text

        # 无结果任务不进入结果列表；只有成功任务的结果包可查。
        results = await client.get(
            RESULTS_URL, params={"page": 1, "page_size": 20}
        )
        assert results.status_code == 200, results.text
        results_body = results.json()
        assert results_body["total"] == 1
        assert [item["run_id"] for item in results_body["items"]] == [run_a]

        # 所有查询均只读：状态文件与结果包字节 / 修改时间不变。
        assert state_path.read_bytes() == state_before
        assert state_path.stat().st_mtime_ns == state_mtime_before
        assert _artifact_bytes(result_root) == packages_before
        assert _visible_entries(result_root) == visible_before


@pytest.mark.asyncio
async def test_task_list_does_not_trigger_recovery_or_fabricate_cli_tasks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    market_root = tmp_path / "market"
    write_parent_spec_market(market_root)
    database_url = await asyncio.to_thread(seed_database, tmp_path)
    result_root = tmp_path / "results"
    result_root.mkdir()

    async with _running_app(
        tmp_path,
        monkeypatch,
        result_root=result_root,
        market_root=market_root,
        database_url=database_url,
        tasks_enabled=True,
    ) as application, _client(application) as client:
        captured: list[TaskExecutionHandle] = []
        application.state.backtest_task_executor = captured.append
        submitted = await client.post(
            SUBMIT_URL,
            json=_sample_a(),
            headers={HEADER: "bt26-no-recovery"},
        )
        assert submitted.status_code == 202, submitted.text
        task_id = submitted.json()["task_id"]
        assert len(captured) == 1
        # 模拟原执行者已退出（释放执行名额）但任务仍停在 accepted。
        captured[0].slot.release()

        state_path = result_root / TASK_STATE_FILENAME
        state_before = state_path.read_bytes()

        listing = await client.get(LIST_URL, params={"page": 1, "page_size": 20})
        assert listing.status_code == 200, listing.text
        body = listing.json()
        assert body["total"] == 1
        assert body["items"][0]["task_id"] == task_id
        assert body["items"][0]["status"] == "accepted"
        assert body["items"][0]["run_id"] is None

        detail = await client.get(f"{SUBMIT_URL}/{task_id}")
        assert detail.status_code == 200
        assert detail.json()["status"] == "accepted"
        # 只读列表与详情不触发恢复，不把 accepted 改写为 interrupted。
        assert state_path.read_bytes() == state_before

        # 收尾本任务，便于后续验证只读部署下的列表与历史回归。
        cancelled = await client.post(f"{SUBMIT_URL}/{task_id}/cancel")
        assert cancelled.status_code == 200, cancelled.text
        assert cancelled.json()["status"] == "cancelled"

    # 用同输入 CLI 发布一个没有任务记录的历史结果包。
    install_settings(
        monkeypatch,
        database_url=database_url,
        market_root=market_root,
    )
    exit_code = await asyncio.to_thread(
        cli.main, _cli_run_args(market_root, result_root)
    )
    assert exit_code == 0
    visible = _visible_entries(result_root)
    assert len(visible) == 1
    package_dir = result_root / visible[0]
    manifest = json.loads(
        (package_dir / "manifest.json").read_text(encoding="utf-8")
    )
    cli_run_id = manifest["run_id"]
    assert isinstance(cli_run_id, str) and cli_run_id

    state_path = result_root / TASK_STATE_FILENAME
    state_after_cli = state_path.read_bytes()
    packages_before = _artifact_bytes(result_root)

    # 默认只读部署（写入开关关闭）仍可查询任务列表与历史结果。
    async with _running_app(
        tmp_path,
        monkeypatch,
        result_root=result_root,
        market_root=market_root,
        database_url=database_url,
        tasks_enabled=False,
    ) as application, _client(application) as client:
        listing = await client.get(LIST_URL, params={"page": 1, "page_size": 20})
        assert listing.status_code == 200, listing.text
        body = listing.json()
        assert body["total"] == 1
        assert body["pages"] == 1
        assert [item["task_id"] for item in body["items"]] == [task_id]
        assert body["items"][0]["status"] == "cancelled"
        assert body["items"][0]["run_id"] is None
        assert body["items"][0]["stage"] is None
        assert body["items"][0]["progress"] == {
            "completed_sessions": 0,
            "total_sessions": None,
        }

        # 既有 CLI 结果仍可被原只读结果接口查询，且不会补造任务记录。
        results = await client.get(
            RESULTS_URL, params={"page": 1, "page_size": 20}
        )
        assert results.status_code == 200, results.text
        results_body = results.json()
        assert results_body["total"] == 1
        assert [item["run_id"] for item in results_body["items"]] == [cli_run_id]
        detail = await client.get(f"{RESULTS_URL}/{cli_run_id}")
        assert detail.status_code == 200, detail.text
        lookup = await client.get(f"{SUBMIT_URL}/{cli_run_id}")
        assert lookup.status_code == 404
        assert lookup.json()["error"]["code"] == BACKTEST_TASK_NOT_FOUND

        # 无结果任务不会进入结果列表；筛选也不会凭空包含 CLI 运行。
        assert task_id not in [
            item["run_id"] for item in results_body["items"]
        ]
        filtered, ids = await _list_ids(client, {"strategy_id": "smoke-long"})
        assert ids == []
        assert filtered["total"] == 0

        # 查询前后状态文件与结果包字节不变。
        assert state_path.read_bytes() == state_after_cli
        assert _artifact_bytes(result_root) == packages_before
