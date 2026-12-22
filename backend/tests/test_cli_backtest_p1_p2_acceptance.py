"""父规格 #71 的 P1 只读 API 与 P2 样本外验证全量验收（issue #71）。

在既有 P0 验收之外，用真实发布结果包与命令行实验把 P1-A、P1-B、P2-A、
P2-B、P2-C 的验收清单串成端到端回归：

- P1-A：同一批结果包经 HTTP 覆盖空集合、同时间记录、跨页、组合筛选与四类
  明细分页，排序、时间、精度与已发布落盘记录一致，只读前后字节与修改时间不变；
- P1-B：HTTP 对比与 CLI 一致；旧包、损坏、重复标识、隐藏临时目录与越界 /
  非法输入沿用统一错误结构与请求标识，有效记录仍可查询且原文件不变；
- P2-A：重复候选规范化去重、无效组合保留字段原因、单组失败与未执行可区分，
  预览与执行可对账；排序排除无效 / 失败 / 目标指标无定义的组合并保留真实零值；
- P2-B：重叠 / 同日交界 / 逆序区间在执行前被拒绝；只改写样本外价格后重跑
  样本内预览、执行、排序与冻结，样本内指标、行情快照、排序和所选候选不变；
- P2-C：固定候选样本外失败后同配置重试成功、再改参复用同一区间；样本外独立
  空仓启动且只读历史可追溯，失败不标成功、复用有提示、既有记录字节不变。
"""

from __future__ import annotations

import asyncio
import hashlib
import re
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest

from app.cli import backtest as cli
from app.services.backtest import (
    DAILY_FILENAME,
    EXECUTION_FILENAME,
    MANIFEST_FILENAME,
    POSITION_FILENAME,
    TRADE_FILENAME,
)
from app.services.backtest.query import (
    BACKTEST_RESULT_CORRUPT,
    BACKTEST_RESULT_DUPLICATE,
    BACKTEST_RESULT_NOT_FOUND,
)
from tests.test_backtest_results_compare_api import (
    A_VALUES,
    B_VALUES,
    EXPECTED_DIFFERENCES,
    _metric_items,
    _set_all_metrics,
    _set_parameters,
)
from tests.test_backtest_results_daily_api import (
    _assert_matches_published_row as _assert_daily_row,
)
from tests.test_backtest_results_executions_api import (
    _assert_matches_published_row as _assert_execution_row,
)
from tests.test_backtest_results_list_api import (
    _api_client,
    _assert_error,
    _clone_package,
    _clone_variant,
    _downgrade_package,
    _parse_utc,
    _read_json,
    _read_jsonl,
    _snapshot_tree,
)
from tests.test_backtest_results_positions_api import (
    _assert_matches_published_row as _assert_position_row,
)
from tests.test_backtest_results_trades_api import (
    _assert_matches_published_row as _assert_trade_row,
)
from tests.test_cli_backtest import (
    KEY,
    _run_args,
    install_settings,
    seed_database,
    write_market_fixture,
)
from tests.test_cli_backtest_experiment_freeze import (
    _freeze_args,
    _freeze_directories,
)
from tests.test_cli_backtest_experiment_history import (
    _history_args,
    _prepare_probe_experiment,
    _run_oos_new,
)
from tests.test_cli_backtest_experiment_oos import (
    _package_by_run_id,
    _preview_directories,
)
from tests.test_cli_backtest_experiment_preview import (
    _preview_args,
    write_preview_fixture,
)
from tests.test_cli_backtest_experiment_rank import (
    PROBE_ID,
    PROBE_VERSION,
    _rank_args,
    _rank_registry,
    _ranked_modes,
    _rewrite_out_of_sample_prices,
)
from tests.test_cli_backtest_experiment_report import _report_args
from tests.test_cli_backtest_experiment_retry import (
    _find_retry,
    _prepare_oos_failure,
    _retry_args,
    _retry_history_args,
)
from tests.test_cli_backtest_experiment_run import (
    _experiment_run_args,
    _result_directories,
    _run_record_directories,
    _tree_snapshot,
)

DEFAULT_RATIONALE = "依据样本内交易次数与风险特征显式选择该候选"
LIST_ITEM_FIELDS = {
    "run_id",
    "created_at",
    "schema_version",
    "formula_version",
    "strategy",
    "instrument_key",
    "requested_date_range",
    "actual_sessions",
    "summary",
}
COMPARE_RESPONSE_FIELDS = {
    "base",
    "candidate",
    "conditions",
    "strategy",
    "status",
    "reasons",
    "metrics",
    "executions",
}
FILL_KINDS = {"open", "close", "stop_loss"}


async def _fetch_all_pages(
    client: Any,
    path: str,
    page_size: int,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    items: list[dict[str, Any]] = []
    page = 1
    last_body: dict[str, Any] = {}
    while True:
        response = await client.get(
            path,
            params={"page": page, "page_size": page_size},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["page"] == page
        assert body["page_size"] == page_size
        items.extend(body["items"])
        last_body = body
        if page >= body["pages"]:
            break
        page += 1
    return items, last_body


def _published_directory_name(run_id: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", run_id).strip("-._")[:40] or "run"
    digest = hashlib.sha256(run_id.encode("utf-8")).hexdigest()[:8]
    return f"20240203T000000Z-{slug}-{digest}"


def _assert_existing_preserved(
    before: dict[str, dict[str, bytes]],
    root: Path,
) -> None:
    after = _tree_snapshot(root)
    for name, files in before.items():
        assert name in after, name
        assert after[name] == files, name


def _start_preview(
    market_root: Path,
    experiment_root: Path,
    *,
    candidates: tuple[str, ...],
    target_metric: str = "trade_count",
    sort_direction: str = "desc",
) -> tuple[dict[str, Any], Path]:
    before = (
        {path.name for path in _preview_directories(experiment_root)}
        if experiment_root.exists()
        else set()
    )
    assert (
        cli.main(
            _preview_args(
                market_root,
                experiment_root,
                strategy_id=PROBE_ID,
                strategy_version=PROBE_VERSION,
                candidates=candidates,
                lookback_bars="1",
                target_metric=target_metric,
                sort_direction=sort_direction,
            )
        )
        == 0
    )
    new_directories = [
        path
        for path in _preview_directories(experiment_root)
        if path.name not in before
    ]
    assert len(new_directories) == 1
    directory = new_directories[0]
    payload = _read_json(directory / "experiment.json")
    return payload, directory


def _run_experiment(
    market_root: Path,
    experiment_root: Path,
    output_root: Path,
    *,
    experiment_id: str,
) -> tuple[int, dict[str, Any]]:
    before = (
        {
            payload["experiment_run_id"]
            for _, payload in _run_record_directories(experiment_root)
        }
        if experiment_root.exists()
        else set()
    )
    code = cli.main(
        _experiment_run_args(
            market_root,
            experiment_root,
            output_root,
            experiment_id=experiment_id,
        )
    )
    new_records = [
        payload
        for _, payload in _run_record_directories(experiment_root)
        if payload["experiment_run_id"] not in before
    ]
    assert len(new_records) == 1
    return code, new_records[0]


def _select_candidate(
    experiment_root: Path,
    output_root: Path,
    *,
    experiment_run_id: str,
    ordinal: int = 2,
    rationale: str = DEFAULT_RATIONALE,
) -> dict[str, Any]:
    before = (
        {
            payload["freeze_id"]
            for _, payload in _freeze_directories(experiment_root)
        }
        if experiment_root.exists()
        else set()
    )
    assert (
        cli.main(
            _freeze_args(
                experiment_root,
                output_root,
                experiment_run_id=experiment_run_id,
                ordinal=ordinal,
                rationale=rationale,
            )
        )
        == 0
    )
    new_records = [
        payload
        for _, payload in _freeze_directories(experiment_root)
        if payload["freeze_id"] not in before
    ]
    assert len(new_records) == 1
    return new_records[0]


@pytest.fixture
def p1_source_package(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> Path:
    """用真实 CLI 运行发布一个结果包，作为 P1 各场景的复制源。"""
    market_root = tmp_path / "market"
    write_market_fixture(market_root)
    url = seed_database(tmp_path)
    install_settings(monkeypatch, database_url=url, market_root=market_root)
    source_root = tmp_path / "source-results"
    assert cli.main(_run_args(market_root, source_root)) == 0
    capsys.readouterr()
    directories = [path for path in source_root.iterdir() if path.is_dir()]
    assert len(directories) == 1
    return directories[0]


# ------------------------------------------------------------------ P1 只读 API 验收


async def test_p1_readonly_api_end_to_end_acceptance(
    p1_source_package: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source = p1_source_package
    root = tmp_path / "api-results"
    base_id = "accept-base-0001"
    candidate_id = "accept-cand-0002"
    other_id = "accept-other-0003"
    old_id = "accept-old-0004"
    hidden_id = "accept-hidden-0009"

    base_directory = _clone_variant(
        source,
        root,
        "accept-base-dir",
        run_id=base_id,
        created_at="2024-02-01T00:00:00+00:00",
        strategy_id="dual-ma-long",
        strategy_version="1",
        instrument_key=KEY,
    )
    candidate_directory = _clone_variant(
        source,
        root,
        "accept-cand-dir",
        run_id=candidate_id,
        created_at="2024-02-01T08:00:00+08:00",
        strategy_id="dual-ma-long",
        strategy_version="1",
        instrument_key=KEY,
    )
    _set_parameters(base_directory, {"fast_window": 5, "slow_window": 20})
    _set_parameters(candidate_directory, {"fast_window": 8, "slow_window": 20})
    _set_all_metrics(base_directory, A_VALUES)
    _set_all_metrics(candidate_directory, B_VALUES)
    other_directory = _clone_variant(
        source,
        root,
        "accept-other-dir",
        run_id=other_id,
        created_at="2024-02-02T08:00:00+08:00",
        strategy_id="smoke-long",
        strategy_version="2",
        instrument_key="000001.XSHE",
    )
    old_directory = _clone_package(
        base_directory,
        root,
        "accept-old-dir",
        run_id=old_id,
        created_at="2024-01-15T00:00:00+00:00",
    )
    _downgrade_package(old_directory, 2)
    hidden_directory = _clone_package(
        source,
        root,
        ".tmp-accept-hidden",
        run_id=hidden_id,
        created_at="2024-03-01T00:00:00+00:00",
    )

    base_manifest = _read_json(base_directory / MANIFEST_FILENAME)
    base_daily = _read_jsonl(base_directory / DAILY_FILENAME)
    base_executions = _read_jsonl(base_directory / EXECUTION_FILENAME)
    base_trades = _read_jsonl(base_directory / TRADE_FILENAME)
    expected_summary = {
        "initial_capital": base_manifest["initial_capital"],
        "final_nav": base_daily[-1]["nav"],
        "closed_trade_count": len(base_trades),
        "fill_count": sum(
            1 for event in base_executions if event["kind"] in FILL_KINDS
        ),
    }

    empty_root = tmp_path / "empty-results"
    empty_root.mkdir()
    async with _api_client(empty_root) as empty_client:
        empty_response = await empty_client.get("/api/v1/backtests")
    assert empty_response.status_code == 200
    assert empty_response.json() == {
        "items": [],
        "total": 0,
        "page": 1,
        "page_size": 20,
        "pages": 0,
    }

    # CLI 对比输出与 HTTP 对比共用同一套只读校验与计算。
    capsys.readouterr()
    assert (
        await asyncio.to_thread(
            cli.main,
            ["compare", str(base_directory), str(candidate_directory)],
        )
        == 0
    )
    cli_compare_output = capsys.readouterr().out
    for snippet in (
        base_id,
        candidate_id,
        "单参数对照：是",
        "可比性：可比较",
        "差值（B−A）=2（单位：百分点）",
        "差值（B−A）=2（单位：笔）",
        "差值（B−A）=12.5（单位：百分点）",
        "差值（B−A）=0.75（单位：数值差）",
        "差值（B−A）=-0.3（单位：数值差）",
        "未发现执行差异",
    ):
        assert snippet in cli_compare_output

    before = _snapshot_tree(root)
    async with _api_client(root) as client:
        # 列表分页、同时间排序与跨页收集。
        collected: list[dict[str, Any]] = []
        for page in (1, 2):
            list_response = await client.get(
                "/api/v1/backtests",
                params={"page": page, "page_size": 2},
                headers={"X-Request-ID": f"trace-accept-list-{page}"},
            )
            assert list_response.status_code == 200
            assert (
                list_response.headers["X-Request-ID"]
                == f"trace-accept-list-{page}"
            )
            list_body = list_response.json()
            assert set(list_body) == {
                "items",
                "total",
                "page",
                "page_size",
                "pages",
            }
            assert list_body["total"] == 4
            assert list_body["page"] == page
            assert list_body["page_size"] == 2
            assert list_body["pages"] == 2
            assert len(list_body["items"]) == 2
            collected.extend(list_body["items"])

        assert [item["run_id"] for item in collected] == [
            other_id,
            base_id,
            candidate_id,
            old_id,
        ]
        items_by_id = {item["run_id"]: item for item in collected}
        base_item = items_by_id[base_id]
        candidate_item = items_by_id[candidate_id]
        other_item = items_by_id[other_id]
        old_item = items_by_id[old_id]
        assert _parse_utc(base_item["created_at"]) == _parse_utc(
            "2024-02-01T00:00:00+00:00"
        )
        assert _parse_utc(candidate_item["created_at"]) == _parse_utc(
            "2024-02-01T00:00:00+00:00"
        )
        assert _parse_utc(other_item["created_at"]) == _parse_utc(
            "2024-02-02T00:00:00+00:00"
        )
        assert base_item["schema_version"] == 3
        assert candidate_item["schema_version"] == 3
        assert old_item["schema_version"] == 2
        assert base_item["formula_version"] == "1"
        assert base_item["strategy"] == {"id": "dual-ma-long", "version": "1"}
        assert candidate_item["strategy"] == {
            "id": "dual-ma-long",
            "version": "1",
        }
        assert other_item["strategy"] == {"id": "smoke-long", "version": "2"}
        assert other_item["instrument_key"] == "000001.XSHE"
        assert base_item["instrument_key"] == KEY
        assert base_item["requested_date_range"] == {
            "start_date": "2024-01-01",
            "end_date": "2024-01-18",
            "timezone": "Asia/Shanghai",
        }
        assert base_item["actual_sessions"]["session_count"] == 18
        for item in collected:
            assert set(item) == LIST_ITEM_FIELDS
            assert item["summary"] == expected_summary

        beyond = await client.get(
            "/api/v1/backtests",
            params={"page": 3, "page_size": 2},
            headers={"X-Request-ID": "trace-accept-list-beyond"},
        )
        assert beyond.status_code == 200
        assert beyond.json() == {
            "items": [],
            "total": 4,
            "page": 3,
            "page_size": 2,
            "pages": 2,
        }

        # 策略 / 版本 / 标的 / 创建时间组合筛选；时间左闭右开且按 UTC 比较。
        filtered = await client.get(
            "/api/v1/backtests",
            params={
                "strategy_id": "dual-ma-long",
                "strategy_version": "1",
                "instrument_key": KEY,
                "created_from": "2024-02-01T00:00:00Z",
                "created_to": "2024-02-02T00:00:00Z",
            },
            headers={"X-Request-ID": "trace-accept-filter"},
        )
        assert filtered.status_code == 200
        assert filtered.json()["total"] == 2
        assert [item["run_id"] for item in filtered.json()["items"]] == [
            base_id,
            candidate_id,
        ]
        offset_filtered = await client.get(
            "/api/v1/backtests",
            params={
                "strategy_id": "dual-ma-long",
                "strategy_version": "1",
                "instrument_key": KEY,
                "created_from": "2024-02-01T08:00:00+08:00",
                "created_to": "2024-02-02T08:00:00+08:00",
            },
        )
        assert offset_filtered.status_code == 200
        assert [
            item["run_id"] for item in offset_filtered.json()["items"]
        ] == [base_id, candidate_id]
        excluded_by_right_open = await client.get(
            "/api/v1/backtests",
            params={
                "strategy_id": "smoke-long",
                "strategy_version": "2",
                "instrument_key": "000001.XSHE",
                "created_to": "2024-02-02T00:00:00Z",
            },
        )
        assert excluded_by_right_open.status_code == 200
        assert excluded_by_right_open.json() == {
            "items": [],
            "total": 0,
            "page": 1,
            "page_size": 20,
            "pages": 0,
        }

        # 单次详情：v3 生效参数 / 指标、v2 旧包可读且不泄露路径。
        detail_response = await client.get(
            f"/api/v1/backtests/{base_id}",
            headers={"X-Request-ID": "trace-accept-detail"},
        )
        assert detail_response.status_code == 200
        assert (
            detail_response.headers["X-Request-ID"] == "trace-accept-detail"
        )
        detail = detail_response.json()
        assert detail["run_id"] == base_id
        assert detail["schema_version"] == 3
        assert detail["strategy"] == {
            "id": "dual-ma-long",
            "version": "1",
            "parameters": {"fast_window": 5, "slow_window": 20},
            "parameters_unavailable_reason": None,
        }
        for name, value in A_VALUES.items():
            assert detail["metrics"]["values"][name] == value
        assert detail["attribution"]["recorded"] is True
        assert detail["unrecorded_fields"] == []
        assert str(root) not in detail_response.text
        for directory in (
            base_directory,
            candidate_directory,
            other_directory,
            old_directory,
            hidden_directory,
        ):
            assert directory.name not in detail_response.text

        old_response = await client.get(
            f"/api/v1/backtests/{old_id}",
            headers={"X-Request-ID": "trace-accept-old-detail"},
        )
        assert old_response.status_code == 200
        old_detail = old_response.json()
        assert old_detail["schema_version"] == 2
        assert old_detail["strategy"]["id"] == "dual-ma-long"
        assert old_detail["strategy"]["version"] == "1"
        assert old_detail["strategy"]["parameters"] is None
        assert "当时未记录" in (
            old_detail["strategy"]["parameters_unavailable_reason"] or ""
        )
        assert "v2" in (
            old_detail["strategy"]["parameters_unavailable_reason"] or ""
        )
        assert "strategy.parameters" in old_detail["unrecorded_fields"]

        # 四类明细分页与落盘原记录逐行一致。
        daily_items, daily_last = await _fetch_all_pages(
            client,
            f"/api/v1/backtests/{base_id}/daily",
            7,
        )
        daily_records = _read_jsonl(base_directory / DAILY_FILENAME)
        assert len(daily_records) == 18
        assert len(daily_items) == 18
        assert daily_last["total"] == 18
        assert daily_last["pages"] == 3
        for item, record in zip(daily_items, daily_records, strict=True):
            _assert_daily_row(item, record)

        for endpoint, filename, matcher in (
            ("positions", POSITION_FILENAME, _assert_position_row),
            ("executions", EXECUTION_FILENAME, _assert_execution_row),
            ("trades", TRADE_FILENAME, _assert_trade_row),
        ):
            records = _read_jsonl(base_directory / filename)
            detail_items, last_body = await _fetch_all_pages(
                client,
                f"/api/v1/backtests/{base_id}/{endpoint}",
                2,
            )
            assert len(detail_items) == len(records)
            assert last_body["total"] == len(records)
            assert last_body["page_size"] == 2
            for item, record in zip(detail_items, records, strict=True):
                matcher(item, record)

        compare_response = await client.get(
            "/api/v1/backtests/compare",
            params={
                "base_run_id": base_id,
                "candidate_run_id": candidate_id,
            },
            headers={"X-Request-ID": "trace-accept-compare"},
        )
        assert compare_response.status_code == 200
        assert (
            compare_response.headers["X-Request-ID"] == "trace-accept-compare"
        )
        comparison = compare_response.json()
        assert set(comparison) == COMPARE_RESPONSE_FIELDS
        assert comparison["base"]["side"] == "A"
        assert comparison["candidate"]["side"] == "B"
        assert comparison["base"]["run_id"] == base_id
        assert comparison["candidate"]["run_id"] == candidate_id
        assert comparison["base"]["schema_version"] == 3
        assert comparison["base"]["strategy_parameters"] == {
            "fast_window": 5,
            "slow_window": 20,
        }
        assert comparison["candidate"]["strategy_parameters"] == {
            "fast_window": 8,
            "slow_window": 20,
        }
        assert all(
            item["status"] == "same" for item in comparison["conditions"]
        )
        assert (
            comparison["strategy"]["parameters"]["status"] == "different"
        )
        assert comparison["strategy"]["parameter_changes"] == [
            {
                "name": "fast_window",
                "a_value": 5,
                "b_value": 8,
                "a_present": True,
                "b_present": True,
                "status": "changed",
            }
        ]
        assert comparison["strategy"]["single_parameter_control"] is True
        assert comparison["status"] == "comparable"
        assert comparison["reasons"] == []
        metric_items = _metric_items(comparison)
        assert [item["metric"] for item in comparison["metrics"]["items"]] == [
            "nav_total_return",
            "max_asset_drawdown_pct",
            "trade_count",
            "win_rate",
            "payoff_ratio",
            "sharpe",
        ]
        for name in EXPECTED_DIFFERENCES:
            assert metric_items[name]["a"]["value"] == A_VALUES[name]
            assert metric_items[name]["b"]["value"] == B_VALUES[name]
            assert metric_items[name]["difference"] == EXPECTED_DIFFERENCES[
                name
            ]
        candidate_executions = _read_jsonl(
            candidate_directory / EXECUTION_FILENAME
        )
        assert comparison["executions"] == {
            "status": "identical",
            "first_difference": None,
            "base_event_count": len(base_executions),
            "candidate_event_count": len(candidate_executions),
        }
        assert str(root) not in compare_response.text
        assert base_directory.name not in compare_response.text
        assert candidate_directory.name not in compare_response.text

        old_compare_response = await client.get(
            "/api/v1/backtests/compare",
            params={
                "base_run_id": old_id,
                "candidate_run_id": candidate_id,
            },
            headers={"X-Request-ID": "trace-accept-compare-old"},
        )
        assert old_compare_response.status_code == 200
        old_compare = old_compare_response.json()
        assert old_compare["status"] == "insufficient_information"
        assert old_compare["base"]["strategy_parameters"] is None
        assert old_compare["strategy"]["parameters"]["status"] == "missing"
        assert old_compare["strategy"]["parameters"]["reason"] == (
            "A 结果包（schema v2）当时未记录生效策略参数，信息不足"
        )
        assert (
            old_compare["strategy"]["parameters"]["reason"]
            in old_compare["reasons"]
        )
        assert old_compare["strategy"]["single_parameter_control"] is False

        # 非法分页、未知 / 越界 / 绝对路径与隐藏目录查询统一错误结构。
        page_error = await client.get(
            "/api/v1/backtests",
            params={"page": 0},
            headers={"X-Request-ID": "trace-accept-page"},
        )
        _assert_error(
            page_error,
            status_code=422,
            code="VALIDATION_ERROR",
            request_id="trace-accept-page",
        )
        unknown = await client.get(
            "/api/v1/backtests/no-such-run",
            headers={"X-Request-ID": "trace-accept-unknown"},
        )
        _assert_error(
            unknown,
            status_code=404,
            code=BACKTEST_RESULT_NOT_FOUND,
            request_id="trace-accept-unknown",
        )
        dot = await client.get(
            "/api/v1/backtests/%2E%2E",
            headers={"X-Request-ID": "trace-accept-dot"},
        )
        _assert_error(
            dot,
            status_code=404,
            code=BACKTEST_RESULT_NOT_FOUND,
            request_id="trace-accept-dot",
        )
        absolute = await client.get(
            f"/api/v1/backtests/{quote(str(base_directory), safe='')}",
            headers={"X-Request-ID": "trace-accept-absolute"},
        )
        assert absolute.status_code == 404
        assert absolute.headers["X-Request-ID"] == "trace-accept-absolute"
        assert absolute.json()["request_id"] == "trace-accept-absolute"
        hidden_lookup = await client.get(
            f"/api/v1/backtests/{hidden_id}",
            headers={"X-Request-ID": "trace-accept-hidden"},
        )
        _assert_error(
            hidden_lookup,
            status_code=404,
            code=BACKTEST_RESULT_NOT_FOUND,
            request_id="trace-accept-hidden",
        )
        traversal_compare = await client.get(
            "/api/v1/backtests/compare",
            params={
                "base_run_id": f"../{base_id}",
                "candidate_run_id": candidate_id,
            },
            headers={"X-Request-ID": "trace-accept-compare-traversal"},
        )
        traversal_body = _assert_error(
            traversal_compare,
            status_code=404,
            code=BACKTEST_RESULT_NOT_FOUND,
            request_id="trace-accept-compare-traversal",
        )
        assert traversal_body["error"]["details"] is None
        for response in (
            unknown,
            dot,
            absolute,
            hidden_lookup,
            traversal_compare,
        ):
            assert str(root) not in response.text
            assert str(base_directory) not in response.text
            assert "../" not in response.text
            assert base_directory.name not in response.text

    assert _snapshot_tree(root) == before

    # 追加损坏 manifest 的可见目录：列表隔离且有效结果仍可查，详情 / 对比 409。
    corrupt_id = "accept-corrupt-0005"
    corrupt_directory = _clone_package(
        source,
        root,
        _published_directory_name(corrupt_id),
        run_id=corrupt_id,
        created_at="2024-02-03T00:00:00+00:00",
    )
    (corrupt_directory / MANIFEST_FILENAME).write_text(
        "{broken manifest",
        encoding="utf-8",
    )
    before_corrupt = _snapshot_tree(root)
    async with _api_client(root) as client:
        list_response = await client.get(
            "/api/v1/backtests",
            headers={"X-Request-ID": "trace-accept-list-corrupt"},
        )
        corrupt_response = await client.get(
            f"/api/v1/backtests/{corrupt_id}",
            headers={"X-Request-ID": "trace-accept-corrupt"},
        )
        compare_corrupt = await client.get(
            "/api/v1/backtests/compare",
            params={
                "base_run_id": base_id,
                "candidate_run_id": corrupt_id,
            },
            headers={"X-Request-ID": "trace-accept-compare-corrupt"},
        )
        valid_response = await client.get(
            f"/api/v1/backtests/{base_id}",
            headers={"X-Request-ID": "trace-accept-valid-after-corrupt"},
        )
    assert list_response.status_code == 200
    list_body = list_response.json()
    assert list_body["total"] == 4
    assert [item["run_id"] for item in list_body["items"]] == [
        other_id,
        base_id,
        candidate_id,
        old_id,
    ]
    _assert_error(
        corrupt_response,
        status_code=409,
        code=BACKTEST_RESULT_CORRUPT,
        request_id="trace-accept-corrupt",
    )
    _assert_error(
        compare_corrupt,
        status_code=409,
        code=BACKTEST_RESULT_CORRUPT,
        request_id="trace-accept-compare-corrupt",
    )
    assert valid_response.status_code == 200
    assert valid_response.json()["run_id"] == base_id
    assert str(root) not in corrupt_response.text
    assert corrupt_directory.name not in corrupt_response.text
    assert _snapshot_tree(root) == before_corrupt

    # 运行标识重复：两份都不被任意选中，列表隔离冲突项，其余有效记录可查。
    duplicate_root = tmp_path / "duplicate-results"
    _clone_package(
        source,
        duplicate_root,
        "dup-a",
        run_id="accept-dup",
        created_at="2024-02-01T00:00:00+00:00",
    )
    _clone_package(
        source,
        duplicate_root,
        "dup-b",
        run_id="accept-dup",
        created_at="2024-02-01T00:00:00+00:00",
    )
    _clone_package(
        source,
        duplicate_root,
        "dup-valid",
        run_id="accept-valid",
        created_at="2024-02-02T00:00:00+00:00",
    )
    before_duplicate = _snapshot_tree(duplicate_root)
    async with _api_client(duplicate_root) as duplicate_client:
        duplicate_response = await duplicate_client.get(
            "/api/v1/backtests/accept-dup",
            headers={"X-Request-ID": "trace-accept-duplicate"},
        )
        duplicate_list = await duplicate_client.get(
            "/api/v1/backtests",
            headers={"X-Request-ID": "trace-accept-dup-list"},
        )
        valid_lookup = await duplicate_client.get(
            "/api/v1/backtests/accept-valid",
            headers={"X-Request-ID": "trace-accept-dup-valid"},
        )
    duplicate_body = _assert_error(
        duplicate_response,
        status_code=409,
        code=BACKTEST_RESULT_DUPLICATE,
        request_id="trace-accept-duplicate",
    )
    assert duplicate_body["error"]["details"] == {"candidate_count": 2}
    assert duplicate_list.status_code == 200
    assert duplicate_list.json()["total"] == 1
    assert [
        item["run_id"] for item in duplicate_list.json()["items"]
    ] == ["accept-valid"]
    assert valid_lookup.status_code == 200
    assert valid_lookup.json()["run_id"] == "accept-valid"
    assert _snapshot_tree(duplicate_root) == before_duplicate


# ------------------------------------------------------------------ P2 样本内与价格隔离验收


def test_p2_preview_run_rank_freeze_and_oos_price_isolation_acceptance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root = tmp_path / "market"
    write_preview_fixture(market_root)
    url = seed_database(tmp_path)
    install_settings(monkeypatch, database_url=url, market_root=market_root)
    registry = _rank_registry()
    monkeypatch.setattr(cli, "builtin_strategy_registry", lambda: registry)
    experiment_root = tmp_path / "experiments"
    output_root = tmp_path / "results"

    # P2-B：重叠 / 同日交界 / 逆序区间在运行前即拒绝，且不写任何记录。
    for overrides, expected in (
        (
            {
                "in_sample_end": "2024-01-10",
                "out_of_sample_start": "2024-01-10",
            },
            "同日交界",
        ),
        (
            {
                "in_sample_end": "2024-01-12",
                "out_of_sample_start": "2024-01-11",
            },
            "重叠或逆序",
        ),
        (
            {
                "in_sample_start": "2024-01-10",
                "in_sample_end": "2024-01-05",
            },
            "样本内区间起止逆序",
        ),
    ):
        assert (
            cli.main(
                _preview_args(
                    market_root,
                    experiment_root,
                    strategy_id=PROBE_ID,
                    strategy_version=PROBE_VERSION,
                    candidates=("mode=1",),
                    lookback_bars="1",
                    target_metric="trade_count",
                    sort_direction="desc",
                    **overrides,
                )
            )
            == 1
        )
        assert expected in capsys.readouterr().err
    assert not experiment_root.exists()
    assert not output_root.exists()

    # P2-A：重复候选规范化去重；无效组合保留字段原因；单组失败不阻断其他组合。
    preview_payload, _preview_directory = _start_preview(
        market_root,
        experiment_root,
        candidates=("mode=1,1,2,3,4,5,6",),
    )
    preview_output = capsys.readouterr().out
    assert (
        "组合统计：去重前原始候选 7 个，规范化去重后 6 个；有效 5 个，无效 1 个"
        in preview_output
    )
    assert "mode=1（出现 2 次）" in preview_output
    assert preview_payload["duplicate_candidates"] == [
        {"parameter": "mode", "value": 1, "occurrences": 2}
    ]
    preview = preview_payload["preview"]
    assert preview["total_combinations_before_dedup"] == 7
    assert preview["total_combinations"] == 6
    assert preview["valid_count"] == 5
    assert preview["invalid_count"] == 1
    assert [item["parameters"] for item in preview["valid_combinations"]] == [
        {"mode": 1},
        {"mode": 2},
        {"mode": 3},
        {"mode": 4},
        {"mode": 5},
    ]
    invalid = preview["invalid_combinations"]
    assert len(invalid) == 1
    assert invalid[0]["ordinal"] == 6
    assert invalid[0]["parameters"] == {"mode": 6}
    assert [issue["field"] for issue in invalid[0]["issues"]] == ["mode"]
    assert "大于上限 5" in invalid[0]["issues"][0]["reason"]

    exit_code, run_payload = _run_experiment(
        market_root,
        experiment_root,
        output_root,
        experiment_id=preview_payload["experiment_id"],
    )
    assert exit_code == 1
    run_output = capsys.readouterr().out
    assert (
        "组合统计：共 6 个；已完成 4 个，失败 1 个，未执行 1 个" in run_output
    )
    assert "失败原因：模拟排序失败" in run_output
    assert run_payload["stage"] == "in_sample"
    assert run_payload["preview_experiment_id"] == (
        preview_payload["experiment_id"]
    )
    assert run_payload["conditions"] == preview_payload["conditions"]
    assert run_payload["interval"] == preview_payload["intervals"]["in_sample"]
    assert run_payload["ranking"] == preview_payload["ranking"]
    assert run_payload["summary"] == {
        "total_combinations": 6,
        "completed_count": 4,
        "failed_count": 1,
        "not_executed_count": 1,
    }
    combinations = run_payload["combinations"]
    assert [
        (item["ordinal"], item["parameters"], item["status"])
        for item in combinations
    ] == [
        (1, {"mode": 1}, "completed"),
        (2, {"mode": 2}, "completed"),
        (3, {"mode": 3}, "completed"),
        (4, {"mode": 4}, "completed"),
        (5, {"mode": 5}, "failed"),
        (6, {"mode": 6}, "not_executed"),
    ]
    failed = combinations[4]
    assert failed["failure_reason"] == "模拟排序失败"
    assert failed["run_id"] is None
    assert failed["data_snapshot_id"] is None
    assert failed["metrics"] is None
    assert failed["issues"] == []
    not_executed = combinations[5]
    assert not_executed["issues"] == invalid[0]["issues"]
    assert not_executed["run_id"] is None
    assert not_executed["failure_reason"] is None
    assert not_executed["metrics"] is None
    expected_trade_counts = {1: 0, 2: 1, 3: 1, 4: 2}
    for item in combinations[:4]:
        assert item["issues"] == []
        assert item["failure_reason"] is None
        assert len(item["run_id"]) == 32
        assert item["data_snapshot_id"].startswith("sha256:")
        assert (
            item["metrics"]["metrics"]["trade_count"]
            == expected_trade_counts[item["ordinal"]]
        )
    assert len(_result_directories(output_root)) == 4
    assert _read_json(_preview_directory / "experiment.json") == preview_payload

    # 排序：真实零值参与、失败与未执行保留状态与排除原因，只读不改写。
    before_rank_experiment = _tree_snapshot(experiment_root)
    before_rank_output = _tree_snapshot(output_root)
    assert (
        cli.main(
            _rank_args(
                experiment_root,
                output_root,
                experiment_run_id=run_payload["experiment_run_id"],
            )
        )
        == 0
    )
    rank_output = capsys.readouterr().out
    assert "样本内指标排序" in rank_output
    assert "目标指标：trade_count（单位 count）" in rank_output
    assert "排序方向：desc（降序）" in rank_output
    assert _ranked_modes(rank_output) == [4, 2, 3, 1]
    assert "mode=1；trade_count=0" in rank_output
    assert "序号 5：mode=5 → 失败" in rank_output
    assert "排除原因：模拟排序失败" in rank_output
    assert "序号 6：mode=6 → 未执行（预览判定无效）" in rank_output
    assert "字段 mode" in rank_output
    assert "没有可选组合" not in rank_output
    assert _tree_snapshot(experiment_root) == before_rank_experiment
    assert _tree_snapshot(output_root) == before_rank_output

    # 显式选择冻结：固定参数、条件、区间、排序与样本内结果引用。
    before_freeze_experiment = _tree_snapshot(experiment_root)
    before_freeze_output = _tree_snapshot(output_root)
    freeze_payload = _select_candidate(
        experiment_root,
        output_root,
        experiment_run_id=run_payload["experiment_run_id"],
        ordinal=2,
    )
    freeze_output = capsys.readouterr().out
    assert "候选参数选择与冻结" in freeze_output
    assert freeze_payload["experiment_run_id"] == (
        run_payload["experiment_run_id"]
    )
    assert freeze_payload["preview_experiment_id"] == (
        preview_payload["experiment_id"]
    )
    assert freeze_payload["strategy"] == preview_payload["strategy"]
    assert freeze_payload["parameters"] == {"mode": 2}
    assert freeze_payload["conditions"] == preview_payload["conditions"]
    assert freeze_payload["intervals"] == preview_payload["intervals"]
    assert freeze_payload["ranking"] == preview_payload["ranking"]
    assert freeze_payload["selection_rationale"] == DEFAULT_RATIONALE
    selected = freeze_payload["in_sample_result"]
    assert selected == {
        "run_id": combinations[1]["run_id"],
        "data_snapshot_id": combinations[1]["data_snapshot_id"],
        "ordinal": 2,
        "rank": 2,
        "target_metric_value": 1,
        "target_metric_unit": "count",
    }
    assert _assert_existing_preserved(
        before_freeze_experiment, experiment_root
    ) is None
    assert _assert_existing_preserved(before_freeze_output, output_root) is None

    # P2-B：只改写样本外价格后重跑样本内全流程，样本内结果与选择保持不变。
    before_repeat_experiment = _tree_snapshot(experiment_root)
    before_repeat_output = _tree_snapshot(output_root)
    _rewrite_out_of_sample_prices(market_root)

    repeated_preview, _repeated_preview_directory = _start_preview(
        market_root,
        experiment_root,
        candidates=("mode=1,1,2,3,4,5,6",),
    )
    capsys.readouterr()
    assert repeated_preview["conditions"] == preview_payload["conditions"]
    assert repeated_preview["intervals"] == preview_payload["intervals"]
    assert repeated_preview["ranking"] == preview_payload["ranking"]
    assert repeated_preview["preview"] == preview_payload["preview"]
    assert repeated_preview["duplicate_candidates"] == (
        preview_payload["duplicate_candidates"]
    )

    repeated_code, repeated_run = _run_experiment(
        market_root,
        experiment_root,
        output_root,
        experiment_id=repeated_preview["experiment_id"],
    )
    assert repeated_code == 1
    capsys.readouterr()
    assert repeated_run["summary"] == run_payload["summary"]
    assert repeated_run["conditions"] == run_payload["conditions"]
    assert repeated_run["interval"] == run_payload["interval"]
    assert repeated_run["ranking"] == run_payload["ranking"]
    for old_item, new_item in zip(
        run_payload["combinations"],
        repeated_run["combinations"],
        strict=True,
    ):
        assert new_item["ordinal"] == old_item["ordinal"]
        assert new_item["parameters"] == old_item["parameters"]
        assert new_item["status"] == old_item["status"]
        if old_item["status"] == "completed":
            assert new_item["data_snapshot_id"] == old_item["data_snapshot_id"]
            assert new_item["metrics"] == old_item["metrics"]
            assert new_item["run_id"] != old_item["run_id"]
        else:
            assert new_item["run_id"] is None
            assert new_item["failure_reason"] == old_item["failure_reason"]
            assert new_item["issues"] == old_item["issues"]

    assert (
        cli.main(
            _rank_args(
                experiment_root,
                output_root,
                experiment_run_id=repeated_run["experiment_run_id"],
            )
        )
        == 0
    )
    repeated_rank_output = capsys.readouterr().out
    assert _ranked_modes(repeated_rank_output) == [4, 2, 3, 1]
    assert "mode=1；trade_count=0" in repeated_rank_output
    assert "序号 5：mode=5 → 失败" in repeated_rank_output
    assert "序号 6：mode=6 → 未执行（预览判定无效）" in repeated_rank_output

    repeated_freeze = _select_candidate(
        experiment_root,
        output_root,
        experiment_run_id=repeated_run["experiment_run_id"],
        ordinal=2,
    )
    capsys.readouterr()
    repeated_selected = repeated_freeze["in_sample_result"]
    assert repeated_freeze["strategy"] == freeze_payload["strategy"]
    assert repeated_freeze["parameters"] == freeze_payload["parameters"] == {
        "mode": 2
    }
    assert repeated_freeze["conditions"] == freeze_payload["conditions"]
    assert repeated_freeze["intervals"] == freeze_payload["intervals"]
    assert repeated_freeze["ranking"] == freeze_payload["ranking"]
    assert repeated_freeze["selection_rationale"] == (
        freeze_payload["selection_rationale"]
    )
    assert repeated_selected["ordinal"] == selected["ordinal"] == 2
    assert repeated_selected["rank"] == selected["rank"] == 2
    assert repeated_selected["target_metric_value"] == (
        selected["target_metric_value"]
    ) == 1
    assert repeated_selected["target_metric_unit"] == (
        selected["target_metric_unit"]
    ) == "count"
    assert repeated_selected["data_snapshot_id"] == (
        selected["data_snapshot_id"]
    )
    assert repeated_selected["run_id"] == repeated_run["combinations"][1][
        "run_id"
    ]
    assert repeated_selected["run_id"] != selected["run_id"]
    _assert_existing_preserved(before_repeat_experiment, experiment_root)
    _assert_existing_preserved(before_repeat_output, output_root)

    # P2-A：目标指标无定义的已完成组合被排除并保留原因，不自动换参。
    before_undefined_experiment = _tree_snapshot(experiment_root)
    before_undefined_output = _tree_snapshot(output_root)
    undefined_preview, _undefined_preview_directory = _start_preview(
        market_root,
        experiment_root,
        candidates=("mode=1,2",),
        target_metric="win_rate",
    )
    capsys.readouterr()
    assert undefined_preview["ranking"] == {
        "target_metric": "win_rate",
        "sort_direction": "desc",
    }
    undefined_code, undefined_run = _run_experiment(
        market_root,
        experiment_root,
        output_root,
        experiment_id=undefined_preview["experiment_id"],
    )
    assert undefined_code == 0
    capsys.readouterr()
    assert undefined_run["summary"]["completed_count"] == 2
    assert (
        undefined_run["combinations"][0]["metrics"]["unavailable"]["win_rate"]
        == "没有平仓交易，胜率分母为 0"
    )
    before_undefined_rank_experiment = _tree_snapshot(experiment_root)
    before_undefined_rank_output = _tree_snapshot(output_root)
    assert (
        cli.main(
            _rank_args(
                experiment_root,
                output_root,
                experiment_run_id=undefined_run["experiment_run_id"],
            )
        )
        == 0
    )
    undefined_rank_output = capsys.readouterr().out
    assert "目标指标：win_rate" in undefined_rank_output
    assert _ranked_modes(undefined_rank_output) == [2]
    assert "序号 1：mode=1 → 已完成" in undefined_rank_output
    assert "排除原因：没有平仓交易，胜率分母为 0" in undefined_rank_output
    assert "没有可选组合" not in undefined_rank_output
    assert _tree_snapshot(experiment_root) == before_undefined_rank_experiment
    assert _tree_snapshot(output_root) == before_undefined_rank_output
    _assert_existing_preserved(before_undefined_experiment, experiment_root)
    _assert_existing_preserved(before_undefined_output, output_root)


# ------------------------------------------------------------------ P2 样本外失败重试与复用验收


def test_p2_oos_failure_retry_and_parameter_change_reuse_acceptance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root = tmp_path / "market"
    write_preview_fixture(market_root)
    url = seed_database(tmp_path)
    install_settings(monkeypatch, database_url=url, market_root=market_root)
    registry = _rank_registry()
    monkeypatch.setattr(cli, "builtin_strategy_registry", lambda: registry)
    experiment_root = tmp_path / "experiments"
    output_root = tmp_path / "results"

    preview_payload, run_payload, failed_oos = _prepare_oos_failure(
        market_root,
        experiment_root,
        output_root,
    )
    capsys.readouterr()
    freeze_entries = _freeze_directories(experiment_root)
    assert len(freeze_entries) == 1
    freeze_payload = freeze_entries[0][1]
    assert freeze_payload["parameters"] == {"mode": 2}
    assert freeze_payload["intervals"]["out_of_sample"]["start_date"] == (
        "2024-01-11"
    )
    assert freeze_payload["intervals"]["out_of_sample"]["end_date"] == (
        "2024-01-22"
    )
    assert freeze_payload["intervals"]["out_of_sample"]["session_count"] == 12

    # 样本外失败不标成功、不产生结果字段与结果包，失败原因可追溯。
    assert failed_oos["status"] == "failed"
    assert "ingest_batch_id" in failed_oos["failure_reason"]
    assert failed_oos["run_id"] is None
    assert failed_oos["data_snapshot_id"] is None
    assert failed_oos["metrics"] is None
    assert failed_oos["freeze_id"] == freeze_payload["freeze_id"]
    assert failed_oos["parameters"] == freeze_payload["parameters"]
    assert failed_oos["interval"] == (
        freeze_payload["intervals"]["out_of_sample"]
    )
    completed_in_sample_ids = {
        item["run_id"]
        for item in run_payload["combinations"]
        if item["status"] == "completed"
    }
    assert len(completed_in_sample_ids) == 2
    published_ids = {
        _read_json(directory / MANIFEST_FILENAME)["run_id"]
        for directory in _result_directories(output_root)
    }
    assert published_ids == completed_in_sample_ids

    # 失败记录的分段报告显式区分失败且不编造指标，只读前后字节不变。
    before_failed_report_experiment = _tree_snapshot(experiment_root)
    before_failed_report_output = _tree_snapshot(output_root)
    assert (
        cli.main(
            _report_args(
                experiment_root,
                output_root,
                freeze_id=freeze_payload["freeze_id"],
            )
        )
        == 0
    )
    failed_report_output = capsys.readouterr().out
    assert "样本内与样本外分段报告" in failed_report_output
    assert "样本内段" in failed_report_output
    assert "样本外验证段" in failed_report_output
    assert "样本外验证尝试 1/1" in failed_report_output
    assert "状态：失败" in failed_report_output
    assert f"失败原因：{failed_oos['failure_reason']}" in (
        failed_report_output
    )
    assert "结果：无（失败尝试不展示指标）" in failed_report_output
    for forbidden in ("差值", "通过", "淘汰", "资金曲线"):
        assert forbidden not in failed_report_output
    assert _tree_snapshot(experiment_root) == before_failed_report_experiment
    assert _tree_snapshot(output_root) == before_failed_report_output

    # 恢复行情归属后按同一冻结候选与区间重试成功，独立发布结果包。
    write_preview_fixture(market_root)
    before_retry_experiment = _tree_snapshot(experiment_root)
    before_retry_output = _tree_snapshot(output_root)
    assert (
        cli.main(
            _retry_args(
                experiment_root,
                output_root,
                stage="out_of_sample",
                attempt_id=failed_oos["out_of_sample_run_id"],
                market_root=market_root,
            )
        )
        == 0
    )
    retry_output = capsys.readouterr().out
    assert "状态：已完成" in retry_output
    assert f"前一次失败原因：{failed_oos['failure_reason']}" in retry_output
    retry_payload = _find_retry(
        experiment_root,
        previous_attempt_id=failed_oos["out_of_sample_run_id"],
        status="completed",
    )
    assert retry_payload["stage"] == "out_of_sample"
    assert retry_payload["freeze_id"] == freeze_payload["freeze_id"]
    assert retry_payload["experiment_run_id"] == (
        freeze_payload["experiment_run_id"]
    )
    assert retry_payload["preview_experiment_id"] == (
        preview_payload["experiment_id"]
    )
    assert retry_payload["combination_ordinal"] == 2
    assert retry_payload["strategy"] == freeze_payload["strategy"]
    assert retry_payload["parameters"] == freeze_payload["parameters"] == {
        "mode": 2
    }
    assert retry_payload["conditions"] == freeze_payload["conditions"]
    assert retry_payload["ranking"] == freeze_payload["ranking"]
    assert retry_payload["interval"] == (
        freeze_payload["intervals"]["out_of_sample"]
    )
    assert retry_payload["previous_attempt_kind"] == "out_of_sample_run"
    assert retry_payload["previous_attempt_id"] == (
        failed_oos["out_of_sample_run_id"]
    )
    assert retry_payload["previous_failure_reason"] == (
        failed_oos["failure_reason"]
    )
    assert retry_payload["status"] == "completed"
    assert len(retry_payload["run_id"]) == 32
    assert retry_payload["data_snapshot_id"].startswith("sha256:")
    assert retry_payload["failure_reason"] is None
    assert retry_payload["metrics"]["metrics"]["trade_count"] == 1

    oos_package, oos_manifest, oos_metrics = _package_by_run_id(
        output_root,
        retry_payload["run_id"],
    )
    assert oos_manifest["run_id"] == retry_payload["run_id"]
    assert oos_manifest["strategy"] == {
        "id": PROBE_ID,
        "version": PROBE_VERSION,
        "parameters": {"mode": 2},
    }
    assert oos_manifest["requested_date_range"] == {
        "start_date": "2024-01-11",
        "end_date": "2024-01-22",
        "timezone": "Asia/Shanghai",
    }
    assert oos_manifest["actual_sessions"]["session_count"] == 12
    assert oos_manifest["market_data"]["snapshot_id"] == (
        retry_payload["data_snapshot_id"]
    )
    assert oos_metrics == retry_payload["metrics"]
    oos_daily = _read_jsonl(oos_package / DAILY_FILENAME)
    assert len(oos_daily) == 12
    assert oos_daily[0]["as_of"].startswith("2024-01-11")
    assert oos_daily[0]["position_qty"] == 0
    assert oos_daily[0]["initial_capital"] == "100000"
    assert oos_daily[0]["available_funds"] == "100000"
    assert oos_daily[0]["realized_equity"] == "100000"
    _assert_existing_preserved(before_retry_experiment, experiment_root)
    _assert_existing_preserved(before_retry_output, output_root)
    after_retry_output_dirs = set(_tree_snapshot(output_root)) - set(
        before_retry_output
    )
    assert len(after_retry_output_dirs) == 1

    # 只读重试历史完整保留失败与成功关联，前后字节不变。
    before_retry_history_experiment = _tree_snapshot(experiment_root)
    before_retry_history_output = _tree_snapshot(output_root)
    assert (
        cli.main(
            _retry_history_args(
                experiment_root,
                stage="out_of_sample",
                attempt_id=failed_oos["out_of_sample_run_id"],
            )
        )
        == 0
    )
    retry_history_output = capsys.readouterr().out
    assert "重试历史" in retry_history_output
    assert failed_oos["out_of_sample_run_id"] in retry_history_output
    assert retry_payload["retry_id"] in retry_history_output
    assert "状态：失败" in retry_history_output
    assert "状态：已完成" in retry_history_output
    assert f"运行标识：{retry_payload['run_id']}" in retry_history_output
    assert _tree_snapshot(experiment_root) == before_retry_history_experiment
    assert _tree_snapshot(output_root) == before_retry_history_output

    # 看过样本外结果后改参：另记实验 / 冻结，复用同一区间并保留原记录。
    before_param_change_experiment = _tree_snapshot(experiment_root)
    before_param_change_output = _tree_snapshot(output_root)
    second_preview, _second_run, second_freeze = _prepare_probe_experiment(
        market_root,
        experiment_root,
        output_root,
        candidates=("mode=1,3,5,6",),
        ordinal=2,
    )
    capsys.readouterr()
    assert second_freeze["parameters"] == {"mode": 3}
    assert second_freeze["intervals"]["out_of_sample"] == (
        freeze_payload["intervals"]["out_of_sample"]
    )
    second_oos = _run_oos_new(
        experiment_root,
        output_root,
        market_root,
        freeze_id=second_freeze["freeze_id"],
    )
    capsys.readouterr()
    assert second_oos["status"] == "completed"
    assert second_oos["freeze_id"] == second_freeze["freeze_id"]
    assert second_oos["parameters"] == {"mode": 3}
    assert second_oos["interval"] == (
        freeze_payload["intervals"]["out_of_sample"]
    )
    assert second_oos["run_id"] != retry_payload["run_id"]
    assert second_oos["data_snapshot_id"].startswith("sha256:")
    assert second_oos["metrics"]["metrics"]["trade_count"] == 1
    second_package, second_manifest, _ = _package_by_run_id(
        output_root,
        second_oos["run_id"],
    )
    assert second_manifest["strategy"]["parameters"] == {"mode": 3}
    assert second_manifest["requested_date_range"] == {
        "start_date": "2024-01-11",
        "end_date": "2024-01-22",
        "timezone": "Asia/Shanghai",
    }
    assert second_manifest["actual_sessions"]["session_count"] == 12
    assert _read_json(second_package / MANIFEST_FILENAME)["run_id"] == (
        second_oos["run_id"]
    )
    _assert_existing_preserved(
        before_param_change_experiment, experiment_root
    )
    _assert_existing_preserved(before_param_change_output, output_root)

    # 只读追溯历史区分首次失败、同配置失败重试与看过结果后的改参复验。
    before_history_experiment = _tree_snapshot(experiment_root)
    before_history_output = _tree_snapshot(output_root)
    assert cli.main(_history_args(experiment_root)) == 0
    history_output = capsys.readouterr().out
    assert "验证区间复用与调参追溯" in history_output
    assert "区间复用标记：已复用" in history_output
    assert "是否已复用：是" in history_output
    assert (
        "冻结记录数：2；独立样本外验证次数：2；原配置失败重试次数：1"
        in history_output
    )
    assert preview_payload["experiment_id"] in history_output
    assert second_preview["experiment_id"] in history_output
    assert (
        "不自动禁止实验、不调整排序、不替研究者作出取舍" in history_output
    )
    attempts_text = history_output.split("样本外验证尝试记录")[1]
    attempt_blocks = attempts_text.split("  --- 尝试记录 ")[1:]
    assert len(attempt_blocks) == 3
    assert failed_oos["out_of_sample_run_id"] in attempt_blocks[0]
    assert "复验分类：首次验证" in attempt_blocks[0]
    assert "状态：失败" in attempt_blocks[0]
    assert f"失败原因：{failed_oos['failure_reason']}" in attempt_blocks[0]
    assert "运行标识：" not in attempt_blocks[0]
    assert retry_payload["retry_id"] in attempt_blocks[1]
    assert "复验分类：原配置失败重试" in attempt_blocks[1]
    assert "状态：已完成" in attempt_blocks[1]
    assert (
        f"前一次尝试标识：{failed_oos['out_of_sample_run_id']}"
        in attempt_blocks[1]
    )
    assert f"运行标识：{retry_payload['run_id']}" in attempt_blocks[1]
    assert second_oos["out_of_sample_run_id"] in attempt_blocks[2]
    assert "复验分类：看过样本外结果后的改参复验" in attempt_blocks[2]
    assert "参数 mode: 2 → 3" in attempt_blocks[2]
    assert "状态：已完成" in attempt_blocks[2]
    assert f"运行标识：{second_oos['run_id']}" in attempt_blocks[2]
    assert _tree_snapshot(experiment_root) == before_history_experiment
    assert _tree_snapshot(output_root) == before_history_output

    # 改参后的新冻结记录也可只读生成分段报告，不拼接曲线或作通过判断。
    before_second_report_experiment = _tree_snapshot(experiment_root)
    before_second_report_output = _tree_snapshot(output_root)
    assert (
        cli.main(
            _report_args(
                experiment_root,
                output_root,
                freeze_id=second_freeze["freeze_id"],
            )
        )
        == 0
    )
    second_report_output = capsys.readouterr().out
    assert "样本内与样本外分段报告" in second_report_output
    assert "样本外验证尝试 1/1" in second_report_output
    assert "状态：已完成（成功，有交易）" in second_report_output
    assert f"运行标识：{second_oos['run_id']}" in second_report_output
    for forbidden in ("差值", "通过", "淘汰", "资金曲线"):
        assert forbidden not in second_report_output
    assert _tree_snapshot(experiment_root) == before_second_report_experiment
    assert _tree_snapshot(output_root) == before_second_report_output
