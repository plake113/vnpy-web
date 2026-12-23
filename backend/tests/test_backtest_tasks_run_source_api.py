"""从无任务记录的 CLI v3 结果启动新研究并核对可比性验收测试（issue #142，BT29）。

通过真实应用生命周期下的 HTTP 客户端验证：

- 先用命令行在同一结果根发布一份没有任务记录的 v3 结果包，再从结果详情显式
  还原策略、参数、请求区间、资金、利率、窗口和交易规格，以新键附
  ``source_run_id`` 提交，创建独立的新任务与新运行；任务请求只保留这一直接
  来源（无 ``source_task_id``），原 CLI 运行仍无对应任务记录，原结果包字节不变；
- 同一条件的 CLI 结果与新 API 运行可直接对比为 ``comparable``（条件、快照与
  交易规格一致，无参数变化）；
- 仅改变交易规格（滑点）或仅改变行情快照时，对比返回 ``conditions_differ``、
  列出具体条件差异原因，指标差值为 ``not_comparable`` 而不是纯参数收益差异，
  且不产生实验冻结或验证记录；
- 未知 ``source_run_id`` 返回沿用结果接口的 ``404 BACKTEST_RESULT_NOT_FOUND``
  且不写状态、不消耗提交键；同键同参重放返回原任务，同键改源返回
  ``409 BACKTEST_IDEMPOTENCY_CONFLICT``，双来源返回 ``422``。
"""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
from typing import Any

import pytest

from app.cli import backtest as cli
from app.services.backtest.query import BACKTEST_RESULT_NOT_FOUND
from app.services.backtest.task_service import (
    BACKTEST_IDEMPOTENCY_CONFLICT,
    BACKTEST_TASK_NOT_FOUND,
)
from app.services.backtest.task_store import TASK_STATE_FILENAME
from tests.market_seed import write_daily_attributed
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
    _visible_entries,
)
from tests.test_cli_backtest import install_settings, seed_database
from tests.test_cli_backtest_p0_acceptance import (
    PARENT_SPEC_CLOSES,
    close_naive,
    write_parent_spec_market,
)

TASK_LIST_URL = SUBMIT_URL
TERMINAL = {"succeeded", "failed", "cancelled", "interrupted"}


def _rewrite_market_with_changed_closes(market_root: Path) -> None:
    """把最后四个交易日收盘改为 104，改变行情快照以验证不可比原因。"""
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
    write_daily_attributed(market_root, rows)


def _request_from_detail(
    detail: dict[str, Any],
    *,
    source_run_id: str,
) -> dict[str, Any]:
    """从结果详情显式还原一份可提交的完整配置与直接来源运行标识。"""
    assert detail["schema_version"] == 3
    strategy = detail["strategy"]
    parameters = strategy["parameters"]
    assert isinstance(parameters, dict)
    period = detail["requested_date_range"]
    spec = detail["instrument_spec"]
    assert spec is not None
    return {
        "strategy_id": strategy["id"],
        "strategy_version": strategy["version"],
        "strategy_parameters": copy.deepcopy(parameters),
        "instrument_key": detail["instrument_key"],
        "start_date": period["start_date"],
        "end_date": period["end_date"],
        "initial_capital": detail["initial_capital"],
        "lookback_bars": detail["lookback_bars"],
        "risk_free_rate_annual": detail["risk_free_rate_annual"],
        "min_trade_unit": spec["min_trade_unit"],
        "price_tick": spec["price_tick"],
        "slippage": spec["slippage"],
        "fee_per_unit": spec["fee_per_unit"],
        "source_run_id": source_run_id,
    }


def _artifact_bytes(package_dir: Path) -> dict[str, bytes]:
    return {
        path.name: path.read_bytes()
        for path in sorted(package_dir.iterdir(), key=lambda item: item.name)
        if path.is_file()
    }


def _assert_all_metrics_not_comparable(comparison: dict[str, Any]) -> None:
    items = comparison["metrics"]["items"]
    assert items, "对比结果应包含六项指标"
    for item in items:
        assert item["difference"] is None
        assert item["difference_status"] == "not_comparable"
        assert item["difference_reason"] is not None
        assert "运行条件不同" in item["difference_reason"]


def _condition(comparison: dict[str, Any], field: str) -> dict[str, Any]:
    for item in comparison["conditions"]:
        if item["field"] == field:
            return item
    raise AssertionError(f"对比结果缺少条件字段 {field!r}")


@pytest.mark.asyncio
async def test_cli_v3_result_as_source_run_and_condition_comparability(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    market_root = tmp_path / "market"
    write_parent_spec_market(market_root)
    database_url = await asyncio.to_thread(seed_database, tmp_path)
    result_root = tmp_path / "results"
    result_root.mkdir()

    # 先用 CLI 发布没有任务记录的 v3 结果包。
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
    cli_package_dir = result_root / visible[0]
    cli_manifest = json.loads(
        (cli_package_dir / "manifest.json").read_text(encoding="utf-8")
    )
    cli_run_id = cli_manifest["run_id"]
    assert isinstance(cli_run_id, str) and cli_run_id
    cli_package_before = _artifact_bytes(cli_package_dir)

    async with _running_app(
        tmp_path,
        monkeypatch,
        result_root=result_root,
        market_root=market_root,
        database_url=database_url,
        tasks_enabled=True,
    ) as application, _client(application) as client:
        # 原结果只读接口可查看 CLI v3 详情，但 CLI 运行没有任务记录。
        cli_detail_response = await client.get(f"{RESULTS_URL}/{cli_run_id}")
        assert cli_detail_response.status_code == 200, cli_detail_response.text
        cli_detail = cli_detail_response.json()
        assert cli_detail["lookback_bars"] == 21
        assert cli_detail["risk_free_rate_annual"] == "0"
        assert cli_detail["instrument_spec"]["price_tick"] == "0.01"
        assert cli_detail["instrument_spec"]["min_trade_unit"] == 100

        missing_task = await client.get(f"{SUBMIT_URL}/{cli_run_id}")
        assert missing_task.status_code == 404
        assert missing_task.json()["error"]["code"] == BACKTEST_TASK_NOT_FOUND

        request_a = _request_from_detail(
            cli_detail,
            source_run_id=cli_run_id,
        )
        assert "source_task_id" not in request_a

        # 未知来源运行沿用结果查询 404，不写状态也不消耗提交键。
        unknown = await client.post(
            SUBMIT_URL,
            json={**_request_from_detail(cli_detail, source_run_id="f" * 32)},
            headers={HEADER: "bt29-unknown-source"},
        )
        assert unknown.status_code == 404, unknown.text
        unknown_body = unknown.json()
        assert unknown_body["error"]["code"] == BACKTEST_RESULT_NOT_FOUND
        assert unknown_body["error"]["details"] == {"source_run_id": "f" * 32}
        state_path = result_root / TASK_STATE_FILENAME
        assert not state_path.exists()
        assert _visible_entries(result_root) == visible

        # 双来源与缺必填配置在预检阶段返回 422，不创建任务。
        dual_source = await client.post(
            SUBMIT_URL,
            json={**request_a, "source_task_id": "task-previous"},
            headers={HEADER: "bt29-dual-source"},
        )
        assert dual_source.status_code == 422, dual_source.text
        assert any(
            item["loc"] == ["body", "source_run_id"]
            for item in dual_source.json()["error"]["details"]
        )

        # 被拒绝的未知来源键未被消耗：同一新键改为合法来源可正常受理。
        submitted_a = await client.post(
            SUBMIT_URL,
            json=request_a,
            headers={HEADER: "bt29-unknown-source"},
        )
        assert submitted_a.status_code == 202, submitted_a.text
        accepted_a = submitted_a.json()
        task_a = accepted_a["task_id"]
        assert accepted_a["request"] == request_a
        assert "source_task_id" not in accepted_a["request"]
        assert accepted_a["request"]["source_run_id"] == cli_run_id

        done_a = await _poll_terminal(client, task_a)
        assert done_a["status"] == "succeeded", done_a
        run_a = done_a["run_id"]
        assert isinstance(run_a, str) and run_a != cli_run_id
        assert done_a["request"] == request_a

        # 同键同参重放返回原任务；同键改源返回冲突；不新增结果包。
        packages_after_a = set(_visible_entries(result_root))
        replay = await client.post(
            SUBMIT_URL,
            json=request_a,
            headers={HEADER: "bt29-unknown-source"},
        )
        assert replay.status_code == 200, replay.text
        assert replay.json()["task_id"] == task_a
        assert set(_visible_entries(result_root)) == packages_after_a

        conflict = await client.post(
            SUBMIT_URL,
            json={**request_a, "source_run_id": run_a},
            headers={HEADER: "bt29-unknown-source"},
        )
        assert conflict.status_code == 409, conflict.text
        assert conflict.json()["error"]["code"] == BACKTEST_IDEMPOTENCY_CONFLICT

        # 原 CLI 运行仍无对应任务；任务列表仅有本次 API 任务。
        cli_task_lookup = await client.get(f"{SUBMIT_URL}/{cli_run_id}")
        assert cli_task_lookup.status_code == 404
        listing = await client.get(
            TASK_LIST_URL, params={"page": 1, "page_size": 20}
        )
        assert listing.status_code == 200, listing.text
        assert [item["task_id"] for item in listing.json()["items"]] == [task_a]

        # 同一条件允许对比：条件全部一致、没有参数变化、指标差值已计算。
        comparable_response = await client.get(
            f"{RESULTS_URL}/compare",
            params={"base_run_id": cli_run_id, "candidate_run_id": run_a},
        )
        assert comparable_response.status_code == 200, comparable_response.text
        comparable = comparable_response.json()
        assert comparable["status"] == "comparable"
        assert comparable["reasons"] == []
        for item in comparable["conditions"]:
            assert item["status"] == "same", item
        assert comparable["strategy"]["parameter_changes"] == []
        assert comparable["strategy"]["single_parameter_control"] is False
        snapshot_condition = _condition(comparable, "market_data.snapshot_id")
        assert snapshot_condition["a_value"] == snapshot_condition["b_value"]
        slippage_condition = _condition(
            comparable, "instrument_spec.slippage"
        )
        assert slippage_condition["a_value"] == slippage_condition["b_value"]

        # 仅改变交易规格（滑点）：对比显示条件不可比且不计算指标差值。
        request_spec = {**request_a, "slippage": "0.001"}
        submitted_spec = await client.post(
            SUBMIT_URL,
            json=request_spec,
            headers={HEADER: "bt29-spec-changed"},
        )
        assert submitted_spec.status_code == 202, submitted_spec.text
        done_spec = await _poll_terminal(
            client, submitted_spec.json()["task_id"]
        )
        assert done_spec["status"] == "succeeded", done_spec
        run_spec = done_spec["run_id"]
        assert isinstance(run_spec, str) and run_spec not in (cli_run_id, run_a)

        spec_compare_response = await client.get(
            f"{RESULTS_URL}/compare",
            params={"base_run_id": cli_run_id, "candidate_run_id": run_spec},
        )
        assert spec_compare_response.status_code == 200
        spec_compare = spec_compare_response.json()
        assert spec_compare["status"] == "conditions_differ"
        assert spec_compare["strategy"]["parameter_changes"] == []
        assert spec_compare["strategy"]["single_parameter_control"] is False
        spec_condition = _condition(
            spec_compare, "instrument_spec.slippage"
        )
        assert spec_condition["status"] == "different"
        assert spec_condition["a_value"] == "0"
        assert spec_condition["b_value"] == "0.001"
        assert any(
            "instrument_spec.slippage" in reason
            for reason in spec_compare["reasons"]
        )
        assert _condition(
            spec_compare, "market_data.snapshot_id"
        )["status"] == "same"
        _assert_all_metrics_not_comparable(spec_compare)

        # 仅改变行情快照：同样显示条件不可比并指明行情快照不同。
        _rewrite_market_with_changed_closes(market_root)
        submitted_snapshot = await client.post(
            SUBMIT_URL,
            json=request_a,
            headers={HEADER: "bt29-snapshot-changed"},
        )
        assert submitted_snapshot.status_code == 202, submitted_snapshot.text
        done_snapshot = await _poll_terminal(
            client, submitted_snapshot.json()["task_id"]
        )
        assert done_snapshot["status"] == "succeeded", done_snapshot
        run_snapshot = done_snapshot["run_id"]
        assert isinstance(run_snapshot, str) and run_snapshot not in (
            cli_run_id,
            run_a,
            run_spec,
        )

        snapshot_compare_response = await client.get(
            f"{RESULTS_URL}/compare",
            params={
                "base_run_id": cli_run_id,
                "candidate_run_id": run_snapshot,
            },
        )
        assert snapshot_compare_response.status_code == 200
        snapshot_compare = snapshot_compare_response.json()
        assert snapshot_compare["status"] == "conditions_differ"
        assert snapshot_compare["strategy"]["parameter_changes"] == []
        assert snapshot_compare["strategy"]["single_parameter_control"] is False
        changed_snapshot = _condition(
            snapshot_compare, "market_data.snapshot_id"
        )
        assert changed_snapshot["status"] == "different"
        assert changed_snapshot["a_value"] != changed_snapshot["b_value"]
        assert any(
            "market_data.snapshot_id" in reason
            for reason in snapshot_compare["reasons"]
        )
        assert _condition(
            snapshot_compare, "instrument_spec.slippage"
        )["status"] == "same"
        _assert_all_metrics_not_comparable(snapshot_compare)

        # 不新增实验冻结或验证记录：结果根仅含 CLI 包与三次 API 结果包。
        visible_after = _visible_entries(result_root)
        assert len(visible_after) == 4
        assert not any(
            "experiment" in name or "freeze" in name or "validation" in name
            for name in visible_after
        )
        # 原 CLI 结果包逐字节不变。
        assert _artifact_bytes(cli_package_dir) == cli_package_before
