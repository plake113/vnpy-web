"""回测工作流 HTTP 双均线 A / B 复跑对照验收测试（issue #144，BT31）。

通过真实应用生命周期下的 HTTP 客户端验收：

- 离线策略目录可发现 ``dual-ma-long`` 版本 ``1`` 的参数声明与关联约束，离线预检
  对 A（5/20）与 B（10/20）均返回实际最小观察窗口 21；
- 经 HTTP 提交 A、轮询任务到终态取得运行标识，再从任务详情复制完整 ``request``，
  仅把 ``fast_period`` 改为 10 并附 ``source_task_id`` 以新键提交 B；两次运行均由
  API 实际执行并各自发布 v3 结果包，运行标识不同、行情快照相同；
- 打开两侧结果详情与逐日、持仓、执行、平仓明细：A 在第 22 个会话以 102 首次
  开仓，B 在第 24 个会话以 102 首次开仓，两侧均只有一次开仓、零笔平仓，期末净值
  100000、总收益率真实为零、胜率无定义并保留原因；
- ``GET /api/v1/backtests/compare`` 判定两侧可比且仅 ``fast_period`` 变化，首次
  执行差异落在第 22 个会话，差异类型为 ``b_missing``（B 当天无对应事件）；
- 另用同输入 CLI 分别运行 5/20 与 10/20，核对行情快照、执行事件、逐日结果、
  持仓、平仓交易与绩效产物与 HTTP 提交产生的对应结果一致，未用预制包替代 HTTP。
"""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
from typing import Any

import pytest

from app.cli import backtest as cli
from app.domain.dual_ma_strategy import (
    DUAL_MA_LONG_STRATEGY_ID,
    DUAL_MA_LONG_STRATEGY_VERSION,
)
from app.services.backtest.package import (
    DAILY_FILENAME,
    EXECUTION_FILENAME,
    MANIFEST_FILENAME,
    METRICS_FILENAME,
    POSITION_FILENAME,
    TRADE_FILENAME,
)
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
from tests.test_cli_backtest import _run_args

STRATEGIES_URL = "/api/v1/backtest-strategies"
VALIDATE_URL = "/api/v1/backtest-tasks/validate"
SESSION_A = "2024-01-22T07:00:00"
SESSION_B = "2024-01-24T07:00:00"
WIN_RATE_REASON = "没有平仓交易，胜率分母为 0"


def _cli_args(
    market_root: Path,
    output_root: Path,
    *,
    fast_period: int,
) -> list[str]:
    """构造与 HTTP 提交相同输入的 CLI ``run`` 参数（同样省略 ``price_tick``）。"""
    return _run_args(
        market_root,
        output_root,
        start_date="2024-01-01",
        end_date="2024-01-24",
        initial_capital="100000",
        lookback_bars="21",
        risk_free_rate_annual="0",
        min_trade_unit="100",
        slippage="0",
        fee_per_unit="0",
        strategy_id=DUAL_MA_LONG_STRATEGY_ID,
        strategy_version=DUAL_MA_LONG_STRATEGY_VERSION,
    ) + [
        "--strategy-param",
        f"fast_period={fast_period}",
        "--strategy-param",
        "slow_period=20",
    ]


def _read_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(payload, dict)
    return payload


def _package_dir(root: Path, run_id: str) -> Path:
    matches = [
        root / name
        for name in _visible_entries(root)
        if (root / name).is_dir()
        and _read_json(root / name / MANIFEST_FILENAME)["run_id"] == run_id
    ]
    assert len(matches) == 1, (run_id, matches)
    return matches[0]


async def _paged_items(
    client: Any,
    run_id: str,
    suffix: str,
) -> list[dict[str, Any]]:
    response = await client.get(
        f"{RESULTS_URL}/{run_id}/{suffix}",
        params={"page": 1, "page_size": 100},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    items = body["items"]
    assert isinstance(items, list)
    return items


@pytest.mark.asyncio
async def test_http_dual_ma_submit_rerun_details_compare_and_cli_parity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _workflow_app(tmp_path, monkeypatch) as (
        application,
        market_root,
        result_root,
    ):
        async with _client(application) as client:
            # 策略发现：只有离线声明，明确双均线参数与关联约束。
            catalog_response = await client.get(STRATEGIES_URL)
            assert catalog_response.status_code == 200, catalog_response.text
            catalog = catalog_response.json()
            dual_ma = next(
                item
                for item in catalog["items"]
                if item["strategy_id"] == DUAL_MA_LONG_STRATEGY_ID
                and item["strategy_version"] == DUAL_MA_LONG_STRATEGY_VERSION
            )
            assert dual_ma["minimum_lookback_bars"] == 3
            assert [item["name"] for item in dual_ma["parameters"]] == [
                "fast_period",
                "slow_period",
            ]
            assert [item["code"] for item in dual_ma["constraints"]] == [
                "fast_lt_slow"
            ]

            # 离线预检：A（5/20）与 B（10/20）实际最小观察窗口均为 21。
            payload_a = _sample_a()
            assert payload_a["strategy_parameters"] == {
                "fast_period": 5,
                "slow_period": 20,
            }
            payload_b = copy.deepcopy(payload_a)
            payload_b["strategy_parameters"]["fast_period"] = 10
            for payload in (payload_a, payload_b):
                preflight = await client.post(VALIDATE_URL, json=payload)
                assert preflight.status_code == 200, preflight.text
                validated = preflight.json()
                assert validated["required_lookback_bars"] == 21
                assert validated["normalized_request"][
                    "strategy_parameters"
                ] == payload["strategy_parameters"]
                assert validated["runtime_checks_required"] == [
                    "contract_metadata",
                    "trading_calendar",
                    "market_data_integrity",
                    "batch_attribution",
                ]

            # HTTP 提交 A（5/20），受理后轮询至终态。
            submitted_a = await client.post(
                SUBMIT_URL,
                json=payload_a,
                headers={HEADER: "bt31-a"},
            )
            assert submitted_a.status_code == 202, submitted_a.text
            accepted_a = submitted_a.json()
            task_a = accepted_a["task_id"]
            assert accepted_a["status"] == "accepted"
            assert accepted_a["run_id"] is None
            assert accepted_a["request"] == payload_a
            assert (
                submitted_a.headers["Location"]
                == f"/api/v1/backtest-tasks/{task_a}"
            )
            done_a = await _poll_terminal(client, task_a)
            assert done_a["status"] == "succeeded", done_a
            assert done_a["error"] is None
            assert done_a["progress"] == {
                "completed_sessions": 24,
                "total_sessions": 24,
            }
            run_a = done_a["run_id"]
            assert isinstance(run_a, str) and run_a

            # 复制 A 的完整 request，仅改 fast_period 并附直接来源，以新键提交 B。
            payload_b_rerun = copy.deepcopy(done_a["request"])
            assert "price_tick" not in payload_b_rerun
            payload_b_rerun["strategy_parameters"]["fast_period"] = 10
            payload_b_rerun["source_task_id"] = task_a
            submitted_b = await client.post(
                SUBMIT_URL,
                json=payload_b_rerun,
                headers={HEADER: "bt31-b"},
            )
            assert submitted_b.status_code == 202, submitted_b.text
            accepted_b = submitted_b.json()
            task_b = accepted_b["task_id"]
            assert task_b != task_a
            assert accepted_b["status"] == "accepted"
            assert accepted_b["run_id"] is None
            assert accepted_b["request"] == payload_b_rerun
            done_b = await _poll_terminal(client, task_b)
            assert done_b["status"] == "succeeded", done_b
            assert done_b["error"] is None
            assert done_b["progress"] == {
                "completed_sessions": 24,
                "total_sessions": 24,
            }
            assert done_b["request"] == payload_b_rerun
            run_b = done_b["run_id"]
            assert isinstance(run_b, str) and run_b and run_b != run_a

            # 两次成功运行均由 API 发布，结果根仅有两个可见结果包与对应任务记录。
            visible = _visible_entries(result_root)
            assert len(visible) == 2
            state = _read_state(result_root)
            assert set(state["tasks"]) == {task_a, task_b}
            assert set(state["submissions"]) == {"bt31-a", "bt31-b"}

            # 详情与明细：两侧各只有一次开仓、零笔平仓、零收益与胜率无定义。
            details: dict[str, dict[str, Any]] = {}
            for run_id, fast_period, open_session in (
                (run_a, 5, SESSION_A),
                (run_b, 10, SESSION_B),
            ):
                detail_response = await client.get(f"{RESULTS_URL}/{run_id}")
                assert detail_response.status_code == 200, detail_response.text
                detail = detail_response.json()
                details[run_id] = detail
                assert detail["schema_version"] == 3
                assert detail["strategy"] == {
                    "id": DUAL_MA_LONG_STRATEGY_ID,
                    "version": DUAL_MA_LONG_STRATEGY_VERSION,
                    "parameters": {
                        "fast_period": fast_period,
                        "slow_period": 20,
                    },
                    "parameters_unavailable_reason": None,
                }
                assert detail["instrument_key"] == "600000.XSHG"
                assert detail["requested_date_range"] == {
                    "start_date": "2024-01-01",
                    "end_date": "2024-01-24",
                    "timezone": "Asia/Shanghai",
                }
                assert detail["actual_sessions"]["session_count"] == 24
                assert detail["actual_sessions"]["first_session"].startswith(
                    "2024-01-01T07:00:00"
                )
                assert detail["actual_sessions"]["last_session"].startswith(
                    "2024-01-24T07:00:00"
                )
                assert detail["initial_capital"] == "100000"
                assert detail["lookback_bars"] == 21
                assert detail["risk_free_rate_annual"] == "0"
                assert detail["instrument_spec"]["price_tick"] == "0.01"
                assert (
                    detail["instrument_spec"]["sources"]["price_tick"]
                    == "metadata"
                )
                metrics = detail["metrics"]
                assert metrics["values"]["trade_count"] == 0
                assert metrics["values"]["nav_total_return"] == "0"
                assert metrics["values"]["max_asset_drawdown_pct"] == "0"
                assert metrics["values"]["win_rate"] is None
                assert metrics["unavailable"]["win_rate"] == WIN_RATE_REASON

                executions = await _paged_items(client, run_id, "executions")
                assert len(executions) == 1
                opened = executions[0]
                assert opened["seq"] == 1
                assert opened["kind"] == "open"
                assert opened["session_ts"].startswith(open_session)
                assert opened["instrument_key"] == "600000.XSHG"
                assert opened["price"] == "102"
                assert isinstance(opened["qty"], int) and opened["qty"] > 0

                trades = await _paged_items(client, run_id, "trades")
                assert trades == []

                positions = await _paged_items(client, run_id, "positions")
                assert positions
                assert all(
                    item["instrument_key"] == "600000.XSHG"
                    and item["entry_price"] == "102"
                    for item in positions
                )
                assert all(
                    item["as_of"].startswith(open_session)
                    or item["as_of"] >= open_session
                    for item in positions
                )

                daily = await _paged_items(client, run_id, "daily")
                assert len(daily) == 24
                assert daily[0]["as_of"].startswith("2024-01-01T07:00:00")
                assert daily[-1]["as_of"].startswith("2024-01-24T07:00:00")
                assert daily[-1]["nav"] == "100000"
                assert all(row["nav"] == "100000" for row in daily)

            snapshot_a = details[run_a]["market_data"]["snapshot_id"]
            snapshot_b = details[run_b]["market_data"]["snapshot_id"]
            assert isinstance(snapshot_a, str) and snapshot_a
            assert snapshot_b == snapshot_a

            # 离线对比：单参数对照，首次执行差异在第 22 个会话且 B 当天无事件。
            compare_response = await client.get(
                f"{RESULTS_URL}/compare",
                params={"base_run_id": run_a, "candidate_run_id": run_b},
            )
            assert compare_response.status_code == 200, compare_response.text
            comparison = compare_response.json()
            assert comparison["base"]["run_id"] == run_a
            assert comparison["candidate"]["run_id"] == run_b
            assert comparison["status"] == "comparable"
            assert comparison["conditions"]
            assert all(
                item["status"] == "same"
                for item in comparison["conditions"]
            )
            assert comparison["strategy"]["strategy_id"]["status"] == "same"
            assert comparison["strategy"]["strategy_version"]["status"] == "same"
            assert comparison["strategy"]["parameter_changes"] == [
                {
                    "name": "fast_period",
                    "a_value": 5,
                    "b_value": 10,
                    "a_present": True,
                    "b_present": True,
                    "status": "changed",
                }
            ]
            assert comparison["strategy"]["single_parameter_control"] is True

            execution_comparison = comparison["executions"]
            assert execution_comparison["status"] == "different"
            assert execution_comparison["base_event_count"] == 1
            assert execution_comparison["candidate_event_count"] == 1
            difference = execution_comparison["first_difference"]
            assert difference["session_ts"].startswith(SESSION_A)
            assert difference["difference_kind"] == "b_missing"
            assert difference["b_event"] is None
            assert difference["field_differences"] == []
            a_event = difference["a_event"]
            assert a_event["side"] == "A"
            assert a_event["kind"] == "open"
            assert a_event["session_ts"].startswith(SESSION_A)
            assert a_event["instrument_key"] == "600000.XSHG"
            assert a_event["price"] == "102"

            metric_items = {
                item["metric"]: item
                for item in comparison["metrics"]["items"]
            }
            for name in ("nav_total_return", "trade_count"):
                item = metric_items[name]
                assert item["a"]["status"] == "defined"
                assert item["b"]["status"] == "defined"
                assert item["a"]["value"] == item["b"]["value"]
                assert item["difference"] in (0, "0")
                assert item["difference_status"] == "computed"
                assert item["difference_reason"] is None
            win_rate = metric_items["win_rate"]
            assert win_rate["a"] == {
                "side": "A",
                "status": "undefined",
                "value": None,
                "reason": WIN_RATE_REASON,
            }
            assert win_rate["b"] == {
                "side": "B",
                "status": "undefined",
                "value": None,
                "reason": WIN_RATE_REASON,
            }
            assert win_rate["difference"] is None
            assert win_rate["difference_status"] == "unavailable"
            assert WIN_RATE_REASON in (win_rate["difference_reason"] or "")

            # 只读查询不改变已发布结果包与任务状态文件。
            http_manifest_a = _read_json(
                _package_dir(result_root, run_a) / MANIFEST_FILENAME
            )
            http_manifest_b = _read_json(
                _package_dir(result_root, run_b) / MANIFEST_FILENAME
            )
            state_before_cli = (result_root / ".backtest-tasks.json").read_bytes()

        # 同输入 CLI 分别运行 5/20 与 10/20，核对快照、执行、逐日与绩效产物一致。
        for fast_period, run_id, http_manifest in (
            (5, run_a, http_manifest_a),
            (10, run_b, http_manifest_b),
        ):
            cli_root = tmp_path / f"cli-results-{fast_period}"
            exit_code = await asyncio.to_thread(
                cli.main,
                _cli_args(market_root, cli_root, fast_period=fast_period),
            )
            assert exit_code == 0
            cli_visible = _visible_entries(cli_root)
            assert len(cli_visible) == 1
            cli_dir = cli_root / cli_visible[0]
            cli_manifest = _read_json(cli_dir / MANIFEST_FILENAME)
            assert cli_manifest["run_id"] != run_id
            assert cli_manifest["market_data"] == http_manifest["market_data"]
            assert (
                cli_manifest["market_data"]["snapshot_id"]
                == http_manifest["market_data"]["snapshot_id"]
            )
            normalized_http = {
                key: value
                for key, value in http_manifest.items()
                if key not in {"run_id", "created_at"}
            }
            normalized_cli = {
                key: value
                for key, value in cli_manifest.items()
                if key not in {"run_id", "created_at"}
            }
            assert normalized_cli == normalized_http
            http_dir = _package_dir(result_root, run_id)
            for filename in (
                DAILY_FILENAME,
                POSITION_FILENAME,
                EXECUTION_FILENAME,
                TRADE_FILENAME,
                METRICS_FILENAME,
            ):
                assert (cli_dir / filename).read_bytes() == (
                    http_dir / filename
                ).read_bytes(), filename

        assert (
            result_root / ".backtest-tasks.json"
        ).read_bytes() == state_before_cli
