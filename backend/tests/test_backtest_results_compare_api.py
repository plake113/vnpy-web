"""回测结果对比 API 契约测试（issue #89）。

用真实发布出的结果包与隔离的临时结果根目录，通过 HTTP 接口与 CLI ``compare``
交叉核对：

- 按基准 A、候选 B 的次序提交两个运行标识，返回两侧身份、输入条件差异、策略
  变化、可比性及逐项原因、六项核心指标原值 / 差值与单位、短样本标记，以及首次
  执行差异；不返回本机路径；
- 同条件按 B 减 A 计算差值，条件不同或信息不足时保留两侧原值并抑制差值，保留
  无定义原因与真实零值；交换 A / B 后两侧原值与差值正确互换；
- 执行序列一致、字段差异与单侧缺少事件分别明确标注，只依据账本记录；
- 旧包、重复标识、损坏包、不支持 schema 版本、隐藏临时目录、越界输入、非法参数
  与根目录错误沿用详情接口约定，统一错误结构与请求标识，正常结果仍可查询；
- 只读查询前后原包字节与修改时间不变。
"""

from __future__ import annotations

import asyncio
import json
import shutil
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.deps import get_backtest_result_query_service
from app.cli import backtest as cli
from app.core.exceptions import ConflictError
from app.main import create_app
from app.services.backtest import (
    CONDITION_FIELDS,
    DAILY_FILENAME,
    EXECUTION_FILENAME,
    MANIFEST_FILENAME,
    METRICS_FILENAME,
    POSITION_FILENAME,
    SHORT_SAMPLE_KEY,
    TRADE_FILENAME,
)
from app.services.backtest import query as query_module
from app.services.backtest.query import (
    BACKTEST_RESULT_CORRUPT,
    BACKTEST_RESULT_DUPLICATE,
    BACKTEST_RESULT_NOT_FOUND,
    BACKTEST_RESULT_ROOT_NOT_CONFIGURED,
    BACKTEST_RESULT_ROOT_UNAVAILABLE,
    BACKTEST_RESULT_SCHEMA_UNSUPPORTED,
    BacktestResultQueryService,
)
from app.services.backtest.view import ResultView
from tests.test_cli_backtest import (
    _run_args,
    install_settings,
    seed_database,
    write_market_fixture,
)

RECORD_FILES = (
    DAILY_FILENAME,
    POSITION_FILENAME,
    EXECUTION_FILENAME,
    TRADE_FILENAME,
)

SESSION_1 = "2024-01-16T07:00:00+00:00"
SESSION_2 = "2024-01-17T07:00:00+00:00"

A_VALUES: dict[str, Any] = {
    "nav_total_return": "0.05",
    "max_asset_drawdown_pct": "0.02",
    "trade_count": 1,
    "win_rate": "0.5",
    "payoff_ratio": "1.5",
    "sharpe": "1.2",
}
B_VALUES: dict[str, Any] = {
    "nav_total_return": "0.07",
    "max_asset_drawdown_pct": "0.035",
    "trade_count": 3,
    "win_rate": "0.625",
    "payoff_ratio": "2.25",
    "sharpe": "0.9",
}
EXPECTED_DIFFERENCES: dict[str, Any] = {
    "nav_total_return": "2",
    "max_asset_drawdown_pct": "1.5",
    "trade_count": 2,
    "win_rate": "12.5",
    "payoff_ratio": "0.75",
    "sharpe": "-0.3",
}


def _read_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(payload, dict)
    return payload


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(
        json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            indent=2,
            allow_nan=False,
        )
        + "\n",
        encoding="utf-8",
    )


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            record = json.loads(line)
            assert isinstance(record, dict)
            records.append(record)
    return records


def _write_jsonl(path: Path, records: list[dict[str, Any]]) -> None:
    path.write_text(
        "".join(
            json.dumps(
                record,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            )
            + "\n"
            for record in records
        ),
        encoding="utf-8",
    )


def _snapshot_tree(root: Path) -> list[tuple[str, bytes, int]]:
    return sorted(
        (
            str(path.relative_to(root)),
            path.read_bytes(),
            path.stat().st_mtime_ns,
        )
        for path in root.rglob("*")
        if path.is_file()
    )


def _parse_utc(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    assert parsed.utcoffset() == timedelta(0)
    return parsed


def _assert_error(
    response: Any,
    *,
    status_code: int,
    code: str,
    request_id: str,
) -> dict[str, Any]:
    assert response.status_code == status_code
    assert response.headers["X-Request-ID"] == request_id
    body = response.json()
    assert set(body) == {"error", "request_id"}
    assert body["request_id"] == request_id
    assert set(body["error"]) == {"code", "message", "details"}
    assert body["error"]["code"] == code
    assert isinstance(body["error"]["message"], str)
    assert body["error"]["message"]
    return body


@asynccontextmanager
async def _api_client(root: Path | str | None) -> AsyncIterator[AsyncClient]:
    application = create_app()
    service = BacktestResultQueryService(root)
    application.dependency_overrides[get_backtest_result_query_service] = (
        lambda: service
    )
    transport = ASGITransport(app=application)
    async with AsyncClient(
        transport=transport,
        base_url="http://testserver",
    ) as client:
        yield client


@pytest.fixture
def published_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> tuple[Path, Path, str]:
    """用真实 CLI 运行发布一个结果包，返回 (结果根, 结果目录, run_id)。"""
    market_root = tmp_path / "market"
    write_market_fixture(market_root)
    url = seed_database(tmp_path)
    install_settings(monkeypatch, database_url=url, market_root=market_root)
    output_root = tmp_path / "results"
    assert cli.main(_run_args(market_root, output_root)) == 0
    capsys.readouterr()
    directories = list(output_root.iterdir())
    assert len(directories) == 1
    directory = directories[0]
    manifest = _read_json(directory / MANIFEST_FILENAME)
    run_id = manifest["run_id"]
    assert isinstance(run_id, str) and run_id
    return output_root, directory, run_id


def _copy_package(source: Path, root: Path, name: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    target = root / name
    shutil.copytree(source, target)
    return target


def _make_candidate(
    root: Path,
    source: Path,
    *,
    run_id: str,
    name: str = "candidate-package",
) -> Path:
    target = _copy_package(source, root, name)
    manifest_path = target / MANIFEST_FILENAME
    manifest = _read_json(manifest_path)
    manifest["run_id"] = run_id
    _write_json(manifest_path, manifest)
    return target


def _set_parameters(directory: Path, parameters: dict[str, Any]) -> None:
    manifest_path = directory / MANIFEST_FILENAME
    manifest = _read_json(manifest_path)
    manifest["strategy"]["parameters"] = parameters
    _write_json(manifest_path, manifest)


def _update_metrics(
    directory: Path,
    mutate: Any,
) -> None:
    path = directory / METRICS_FILENAME
    payload = _read_json(path)
    mutate(payload)
    _write_json(path, payload)


def _set_metric(
    directory: Path,
    name: str,
    value: Any,
    *,
    reason: str | None = None,
) -> None:
    def mutate(payload: dict[str, Any]) -> None:
        payload["metrics"][name] = value
        unavailable = payload["unavailable"]
        if value is None:
            assert reason is not None
            unavailable[name] = reason
        else:
            unavailable.pop(name, None)

    _update_metrics(directory, mutate)


def _set_all_metrics(
    directory: Path,
    values: dict[str, Any],
    *,
    reasons: dict[str, str] | None = None,
) -> None:
    for name, value in values.items():
        _set_metric(
            directory,
            name,
            value,
            reason=None if reasons is None else reasons.get(name),
        )


def _set_short_sample(directory: Path, payload: dict[str, Any]) -> None:
    def mutate(metrics: dict[str, Any]) -> None:
        metrics[SHORT_SAMPLE_KEY] = payload

    _update_metrics(directory, mutate)


def _remove_short_sample(directory: Path) -> None:
    def mutate(metrics: dict[str, Any]) -> None:
        metrics.pop(SHORT_SAMPLE_KEY, None)

    _update_metrics(directory, mutate)


def _downgrade_package(directory: Path, version: int) -> None:
    manifest_path = directory / MANIFEST_FILENAME
    manifest = _read_json(manifest_path)
    manifest["schema_version"] = version
    manifest["strategy"] = {
        "id": manifest["strategy"]["id"],
        "version": manifest["strategy"]["version"],
    }
    if version == 1:
        manifest.pop("validation", None)
    for ref in manifest["artifacts"].values():
        ref["schema_version"] = version
    _write_json(manifest_path, manifest)

    metrics_path = directory / METRICS_FILENAME
    metrics = _read_json(metrics_path)
    metrics["schema_version"] = version
    _write_json(metrics_path, metrics)
    for filename in RECORD_FILES:
        records = _read_jsonl(directory / filename)
        for record in records:
            record["schema_version"] = version
        _write_jsonl(directory / filename, records)


def _write_executions(
    directory: Path,
    records: list[dict[str, Any]],
) -> None:
    _write_jsonl(directory / EXECUTION_FILENAME, records)
    manifest_path = directory / MANIFEST_FILENAME
    manifest = _read_json(manifest_path)
    manifest["artifacts"][EXECUTION_FILENAME]["record_count"] = len(records)
    _write_json(manifest_path, manifest)


def _event(
    template: dict[str, Any],
    *,
    seq: int,
    session_ts: str,
    kind: str,
    reason: Any = None,
    lot_id: Any = None,
    price: Any = None,
    qty: Any = None,
    fee: Any = None,
    realized_pnl: Any = None,
) -> dict[str, Any]:
    record = dict(template)
    record.update(
        {
            "seq": seq,
            "session_ts": session_ts,
            "kind": kind,
            "reason": reason,
            "lot_id": lot_id,
            "price": price,
            "qty": qty,
            "fee": fee,
            "realized_pnl": realized_pnl,
        }
    )
    return record


def _assert_no_package_paths(
    response: Any,
    root: Path,
    *directories: Path,
) -> None:
    text = response.text
    assert str(root) not in text
    for directory in directories:
        assert str(directory) not in text
        assert directory.name not in text


def _metric_items(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {item["metric"]: item for item in body["metrics"]["items"]}


def _forbid_offline_operations(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("离线对比不得访问行情库、数据库或重跑策略")

    monkeypatch.setattr(cli, "get_settings", forbidden)
    monkeypatch.setattr(cli, "MarketStore", forbidden)
    monkeypatch.setattr(cli, "prepare_single_backtest", forbidden)
    monkeypatch.setattr(cli, "publish_prepared_single_backtest", forbidden)
    monkeypatch.setattr(cli, "load_instrument_metadata", forbidden)


# ------------------------------------------------------------------ 成功路径与交叉核对


async def test_compare_matches_cli_and_returns_identity_conditions_metrics_and_executions(
    published_result: tuple[Path, Path, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _forbid_offline_operations(monkeypatch)
    root, base_directory, base_run_id = published_result
    candidate_run_id = "candidate-run-0002"
    candidate_directory = _make_candidate(
        root, base_directory, run_id=candidate_run_id
    )
    _set_parameters(base_directory, {"fast_window": 5, "slow_window": 20})
    _set_parameters(candidate_directory, {"fast_window": 8, "slow_window": 20})
    _set_all_metrics(base_directory, A_VALUES)
    _set_all_metrics(candidate_directory, B_VALUES)
    expected_base_executions = _read_jsonl(
        base_directory / EXECUTION_FILENAME
    )
    expected_candidate_executions = _read_jsonl(
        candidate_directory / EXECUTION_FILENAME
    )
    before = _snapshot_tree(root)

    capsys.readouterr()
    assert (
        await asyncio.to_thread(
            cli.main,
            [
                "compare",
                str(base_directory),
                str(candidate_directory),
            ],
        )
        == 0
    )
    cli_output = capsys.readouterr().out
    for expected_text in (
        f"运行标识：{base_run_id}",
        f"运行标识：{candidate_run_id}",
        "单参数对照：是",
        "可比性：可比较",
        "差值（B−A）=2（单位：百分点）",
        "差值（B−A）=2（单位：笔）",
        "差值（B−A）=12.5（单位：百分点）",
        "差值（B−A）=0.75（单位：数值差）",
        "差值（B−A）=-0.3（单位：数值差）",
        "未发现执行差异",
    ):
        assert expected_text in cli_output

    async with _api_client(root) as client:
        response = await client.get(
            "/api/v1/backtests/compare",
            params={
                "base_run_id": base_run_id,
                "candidate_run_id": candidate_run_id,
            },
            headers={"X-Request-ID": "trace-compare-ok"},
        )

    assert response.status_code == 200
    assert response.headers["X-Request-ID"] == "trace-compare-ok"
    body = response.json()
    assert set(body) == {
        "base",
        "candidate",
        "conditions",
        "strategy",
        "status",
        "reasons",
        "metrics",
        "executions",
    }
    assert _snapshot_tree(root) == before
    _assert_no_package_paths(
        response, root, base_directory, candidate_directory
    )
    assert "directory" not in response.text

    base_identity = body["base"]
    candidate_identity = body["candidate"]
    assert set(base_identity) == {
        "side",
        "run_id",
        "created_at",
        "schema_version",
        "formula_version",
        "strategy_id",
        "strategy_version",
        "strategy_parameters",
    }
    assert base_identity["side"] == "A"
    assert candidate_identity["side"] == "B"
    assert base_identity["run_id"] == base_run_id
    assert candidate_identity["run_id"] == candidate_run_id
    assert _parse_utc(base_identity["created_at"])
    assert _parse_utc(candidate_identity["created_at"])
    assert base_identity["schema_version"] == 3
    assert base_identity["formula_version"] == "1"
    assert base_identity["strategy_id"] == candidate_identity["strategy_id"]
    assert base_identity["strategy_version"] == candidate_identity[
        "strategy_version"
    ]
    assert base_identity["strategy_parameters"] == {
        "fast_window": 5,
        "slow_window": 20,
    }
    assert candidate_identity["strategy_parameters"] == {
        "fast_window": 8,
        "slow_window": 20,
    }

    assert len(body["conditions"]) == len(CONDITION_FIELDS)
    assert all(item["status"] == "same" for item in body["conditions"])
    assert all(
        item["a_missing"] is False and item["b_missing"] is False
        for item in body["conditions"]
    )
    assert all(item["reason"] is None for item in body["conditions"])

    strategy = body["strategy"]
    assert strategy["strategy_id"]["status"] == "same"
    assert strategy["strategy_version"]["status"] == "same"
    assert strategy["parameters"]["status"] == "different"
    assert strategy["parameters"]["a_value"] == {
        "fast_window": 5,
        "slow_window": 20,
    }
    assert strategy["parameters"]["b_value"] == {
        "fast_window": 8,
        "slow_window": 20,
    }
    assert strategy["strategy_id"]["field"] == "strategy.id"
    assert strategy["strategy_version"]["field"] == "strategy.version"
    assert strategy["parameters"]["field"] == "strategy.parameters"
    assert strategy["parameter_changes"] == [
        {
            "name": "fast_window",
            "a_value": 5,
            "b_value": 8,
            "a_present": True,
            "b_present": True,
            "status": "changed",
        }
    ]
    assert strategy["single_parameter_control"] is True

    assert body["status"] == "comparable"
    assert body["reasons"] == []

    metrics = body["metrics"]
    assert [item["metric"] for item in metrics["items"]] == [
        "nav_total_return",
        "max_asset_drawdown_pct",
        "trade_count",
        "win_rate",
        "payoff_ratio",
        "sharpe",
    ]
    items = _metric_items(body)
    expected_units = {
        "nav_total_return": ("return", "percentage_point"),
        "max_asset_drawdown_pct": ("ratio", "percentage_point"),
        "trade_count": ("count", "count"),
        "win_rate": ("ratio", "percentage_point"),
        "payoff_ratio": ("ratio", "numeric"),
        "sharpe": ("ratio", "numeric"),
    }
    for name, (value_unit, difference_unit) in expected_units.items():
        item = items[name]
        assert item["value_unit"] == value_unit
        assert item["difference_unit"] == difference_unit
        assert item["a"] == {
            "side": "A",
            "status": "defined",
            "value": A_VALUES[name],
            "reason": None,
        }
        assert item["b"] == {
            "side": "B",
            "status": "defined",
            "value": B_VALUES[name],
            "reason": None,
        }
        assert item["difference"] == EXPECTED_DIFFERENCES[name]
        assert type(item["difference"]) is type(
            EXPECTED_DIFFERENCES[name]
        )
        assert item["difference_status"] == "computed"
        assert item["difference_reason"] is None
    assert isinstance(items["trade_count"]["a"]["value"], int)
    assert isinstance(items["nav_total_return"]["a"]["value"], str)

    base_short = _read_json(base_directory / METRICS_FILENAME)[
        SHORT_SAMPLE_KEY
    ]
    candidate_short = _read_json(candidate_directory / METRICS_FILENAME)[
        SHORT_SAMPLE_KEY
    ]
    assert metrics["base_short_sample"] == {
        "side": "A",
        "recorded": True,
        "is_short_sample": base_short["is_short_sample"],
        "elapsed_days": base_short["elapsed_days"],
        "threshold_days": base_short["threshold_days"],
        "reason": base_short["reason"],
    }
    assert metrics["candidate_short_sample"] == {
        "side": "B",
        "recorded": True,
        "is_short_sample": candidate_short["is_short_sample"],
        "elapsed_days": candidate_short["elapsed_days"],
        "threshold_days": candidate_short["threshold_days"],
        "reason": candidate_short["reason"],
    }

    executions = body["executions"]
    assert executions == {
        "status": "identical",
        "first_difference": None,
        "base_event_count": len(expected_base_executions),
        "candidate_event_count": len(expected_candidate_executions),
    }


async def test_compare_swapping_a_and_b_swaps_sides_values_and_differences(
    published_result: tuple[Path, Path, str],
) -> None:
    root, base_directory, base_run_id = published_result
    candidate_run_id = "candidate-run-swap"
    candidate_directory = _make_candidate(
        root, base_directory, run_id=candidate_run_id
    )
    _set_parameters(base_directory, {"fast_window": 5, "slow_window": 20})
    _set_parameters(candidate_directory, {"fast_window": 8, "slow_window": 20})
    _set_all_metrics(base_directory, A_VALUES)
    _set_all_metrics(candidate_directory, B_VALUES)

    async with _api_client(root) as client:
        forward_response = await client.get(
            "/api/v1/backtests/compare",
            params={
                "base_run_id": base_run_id,
                "candidate_run_id": candidate_run_id,
            },
        )
        reverse_response = await client.get(
            "/api/v1/backtests/compare",
            params={
                "base_run_id": candidate_run_id,
                "candidate_run_id": base_run_id,
            },
        )

    assert forward_response.status_code == 200
    assert reverse_response.status_code == 200
    forward = forward_response.json()
    reverse = reverse_response.json()
    assert forward["base"]["run_id"] == base_run_id
    assert reverse["base"]["run_id"] == candidate_run_id
    assert forward["base"]["side"] == "A"
    assert forward["candidate"]["side"] == "B"
    assert reverse["base"]["side"] == "A"
    assert reverse["candidate"]["side"] == "B"
    assert reverse["base"]["strategy_parameters"] == {
        "fast_window": 8,
        "slow_window": 20,
    }
    assert reverse["candidate"]["strategy_parameters"] == {
        "fast_window": 5,
        "slow_window": 20,
    }
    assert reverse["strategy"]["parameter_changes"] == [
        {
            "name": "fast_window",
            "a_value": 8,
            "b_value": 5,
            "a_present": True,
            "b_present": True,
            "status": "changed",
        }
    ]
    assert reverse["strategy"]["single_parameter_control"] is True

    forward_items = _metric_items(forward)
    reverse_items = _metric_items(reverse)
    for name in EXPECTED_DIFFERENCES:
        assert reverse_items[name]["a"]["value"] == forward_items[name]["b"][
            "value"
        ]
        assert reverse_items[name]["a"]["status"] == forward_items[name]["b"][
            "status"
        ]
        assert reverse_items[name]["a"]["reason"] == forward_items[name]["b"][
            "reason"
        ]
        assert reverse_items[name]["b"]["value"] == forward_items[name]["a"][
            "value"
        ]
        assert reverse_items[name]["b"]["status"] == forward_items[name]["a"][
            "status"
        ]
        assert reverse_items[name]["b"]["reason"] == forward_items[name]["a"][
            "reason"
        ]
        forward_difference = forward_items[name]["difference"]
        reverse_difference = reverse_items[name]["difference"]
        assert reverse_items[name]["difference_status"] == "computed"
        assert Decimal(str(reverse_difference)) == -Decimal(
            str(forward_difference)
        )
    assert forward_items["trade_count"]["difference"] == 2
    assert reverse_items["trade_count"]["difference"] == -2


async def test_compare_conditions_differ_keeps_raw_values_and_suppresses_differences(
    published_result: tuple[Path, Path, str],
) -> None:
    root, base_directory, base_run_id = published_result
    candidate_run_id = "candidate-conditions"
    candidate_directory = _make_candidate(
        root, base_directory, run_id=candidate_run_id
    )
    _set_parameters(base_directory, {"fast_window": 5, "slow_window": 20})
    _set_parameters(candidate_directory, {"fast_window": 8, "slow_window": 20})
    _set_all_metrics(base_directory, A_VALUES)
    _set_all_metrics(candidate_directory, B_VALUES)
    manifest_path = candidate_directory / MANIFEST_FILENAME
    manifest = _read_json(manifest_path)
    manifest["initial_capital"] = "200000"
    _write_json(manifest_path, manifest)

    async with _api_client(root) as client:
        response = await client.get(
            "/api/v1/backtests/compare",
            params={
                "base_run_id": base_run_id,
                "candidate_run_id": candidate_run_id,
            },
        )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "conditions_differ"
    assert body["reasons"]
    assert any(
        "initial_capital" in reason and "运行条件不一致" in reason
        for reason in body["reasons"]
    )
    conditions = {item["field"]: item for item in body["conditions"]}
    assert conditions["initial_capital"]["status"] == "different"
    assert conditions["initial_capital"]["label"] == "初始资金"
    assert conditions["initial_capital"]["a_value"] == "100000"
    assert conditions["initial_capital"]["b_value"] == "200000"
    assert conditions["initial_capital"]["a_missing"] is False
    assert conditions["initial_capital"]["b_missing"] is False
    assert "initial_capital" in conditions["initial_capital"]["reason"]
    assert all(
        item["status"] == "same"
        for name, item in conditions.items()
        if name != "initial_capital"
    )
    assert body["strategy"]["single_parameter_control"] is False
    assert body["strategy"]["parameter_changes"][0]["name"] == "fast_window"

    items = _metric_items(body)
    for name, item in items.items():
        assert item["a"]["value"] == A_VALUES[name]
        assert item["b"]["value"] == B_VALUES[name]
        assert item["difference"] is None
        assert item["difference_status"] == "not_comparable"
        assert item["difference_reason"] == (
            "运行条件不同，不计算 B−A 差值（见输入差异与可比性）"
        )


@pytest.mark.parametrize("old_version", [1, 2])
async def test_compare_legacy_package_marks_insufficient_information_and_preserves_values(
    published_result: tuple[Path, Path, str],
    old_version: int,
) -> None:
    root, base_directory, base_run_id = published_result
    candidate_run_id = f"candidate-legacy-v{old_version}"
    candidate_directory = _make_candidate(
        root, base_directory, run_id=candidate_run_id
    )
    _set_parameters(base_directory, {"fast_window": 5, "slow_window": 20})
    _set_parameters(candidate_directory, {"fast_window": 5, "slow_window": 20})
    _set_all_metrics(base_directory, A_VALUES)
    _set_all_metrics(candidate_directory, B_VALUES)
    _downgrade_package(base_directory, old_version)

    async with _api_client(root) as client:
        response = await client.get(
            "/api/v1/backtests/compare",
            params={
                "base_run_id": base_run_id,
                "candidate_run_id": candidate_run_id,
            },
        )
        normal_detail = await client.get(
            f"/api/v1/backtests/{base_run_id}"
        )

    assert response.status_code == 200
    assert normal_detail.status_code == 200
    body = response.json()
    assert body["status"] == "insufficient_information"
    assert body["base"]["schema_version"] == old_version
    assert body["base"]["strategy_parameters"] is None
    assert body["candidate"]["schema_version"] == 3
    assert body["candidate"]["strategy_parameters"] == {
        "fast_window": 5,
        "slow_window": 20,
    }
    parameters = body["strategy"]["parameters"]
    assert parameters["status"] == "missing"
    assert parameters["a_value"] is None
    assert parameters["b_value"] == {"fast_window": 5, "slow_window": 20}
    assert parameters["a_missing"] is True
    assert parameters["b_missing"] is False
    assert parameters["reason"] == (
        f"A 结果包（schema v{old_version}）当时未记录生效策略参数，信息不足"
    )
    assert parameters["reason"] in body["reasons"]
    assert body["strategy"]["single_parameter_control"] is False
    assert body["strategy"]["parameter_changes"] == []

    items = _metric_items(body)
    for name, item in items.items():
        assert item["a"]["value"] == A_VALUES[name]
        assert item["b"]["value"] == B_VALUES[name]
        assert item["difference"] is None
        assert item["difference_status"] == "not_comparable"
        assert item["difference_reason"] == (
            "关键信息不足，不计算 B−A 差值（见输入差异与可比性）"
        )


async def test_compare_preserves_undefined_reasons_real_zeros_and_short_sample_markers(
    published_result: tuple[Path, Path, str],
) -> None:
    root, base_directory, base_run_id = published_result
    candidate_run_id = "candidate-metrics"
    candidate_directory = _make_candidate(
        root, base_directory, run_id=candidate_run_id
    )
    _set_parameters(base_directory, {"fast_window": 5, "slow_window": 20})
    _set_parameters(candidate_directory, {"fast_window": 5, "slow_window": 20})
    reason = "有效日收益样本数不足，夏普比率无定义"
    _set_all_metrics(
        base_directory,
        {
            "nav_total_return": "0.05",
            "max_asset_drawdown_pct": "0.02",
            "trade_count": 1,
            "win_rate": "0",
            "payoff_ratio": "0",
            "sharpe": None,
        },
        reasons={"sharpe": reason},
    )
    _set_all_metrics(
        candidate_directory,
        {
            "nav_total_return": "0.07",
            "max_asset_drawdown_pct": "0.035",
            "trade_count": 3,
            "win_rate": "0.625",
            "payoff_ratio": "0.5",
            "sharpe": "0.9",
        },
    )
    _set_short_sample(
        base_directory,
        {
            "is_short_sample": True,
            "elapsed_days": "17",
            "threshold_days": 365,
            "reason": "首末快照自然日间隔 17 天，不足 365 天，标记为短样本",
        },
    )
    _remove_short_sample(candidate_directory)

    async with _api_client(root) as client:
        response = await client.get(
            "/api/v1/backtests/compare",
            params={
                "base_run_id": base_run_id,
                "candidate_run_id": candidate_run_id,
            },
        )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "comparable"
    items = _metric_items(body)
    sharpe = items["sharpe"]
    assert sharpe["a"] == {
        "side": "A",
        "status": "undefined",
        "value": None,
        "reason": reason,
    }
    assert sharpe["difference"] is None
    assert sharpe["difference_status"] == "unavailable"
    assert sharpe["difference_reason"] == f"A 无定义：{reason}"
    assert sharpe["b"]["value"] == "0.9"

    assert items["payoff_ratio"]["a"]["status"] == "defined"
    assert items["payoff_ratio"]["a"]["value"] == "0"
    assert items["payoff_ratio"]["difference"] == "0.5"
    assert items["payoff_ratio"]["difference_status"] == "computed"
    assert items["win_rate"]["a"]["value"] == "0"
    assert items["win_rate"]["difference"] == "62.5"
    assert items["trade_count"]["a"]["value"] == 1
    assert items["trade_count"]["difference"] == 2

    assert body["metrics"]["base_short_sample"] == {
        "side": "A",
        "recorded": True,
        "is_short_sample": True,
        "elapsed_days": "17",
        "threshold_days": 365,
        "reason": "首末快照自然日间隔 17 天，不足 365 天，标记为短样本",
    }
    assert body["metrics"]["candidate_short_sample"] == {
        "side": "B",
        "recorded": False,
        "is_short_sample": None,
        "elapsed_days": None,
        "threshold_days": None,
        "reason": None,
    }


# ------------------------------------------------------------------ 首次执行差异


async def test_compare_execution_field_change_returns_first_difference_and_swaps_cleanly(
    published_result: tuple[Path, Path, str],
) -> None:
    root, base_directory, base_run_id = published_result
    candidate_run_id = "candidate-executions"
    candidate_directory = _make_candidate(
        root, base_directory, run_id=candidate_run_id
    )
    template = _read_jsonl(base_directory / EXECUTION_FILENAME)[0]
    common_open = _event(
        template,
        seq=1,
        session_ts=SESSION_1,
        kind="open",
        reason="策略开仓",
        lot_id=1,
        price="10.0",
        qty=100,
        fee="0",
    )
    _write_executions(
        base_directory,
        [
            common_open,
            _event(
                template,
                seq=2,
                session_ts=SESSION_2,
                kind="stop_update",
                reason="止损上调",
                lot_id=1,
                price="10.2",
            ),
        ],
    )
    _write_executions(
        candidate_directory,
        [
            common_open,
            _event(
                template,
                seq=2,
                session_ts=SESSION_2,
                kind="stop_update",
                reason="止损上调",
                lot_id=1,
                price="10.3",
            ),
        ],
    )

    async with _api_client(root) as client:
        response = await client.get(
            "/api/v1/backtests/compare",
            params={
                "base_run_id": base_run_id,
                "candidate_run_id": candidate_run_id,
            },
        )
        reverse_response = await client.get(
            "/api/v1/backtests/compare",
            params={
                "base_run_id": candidate_run_id,
                "candidate_run_id": base_run_id,
            },
        )

    assert response.status_code == 200
    assert reverse_response.status_code == 200
    body = response.json()
    reverse = reverse_response.json()
    assert body["status"] == "comparable"
    executions = body["executions"]
    assert executions["status"] == "different"
    assert executions["base_event_count"] == 2
    assert executions["candidate_event_count"] == 2
    difference = executions["first_difference"]
    assert _parse_utc(difference["session_ts"]) == _parse_utc(SESSION_2)
    assert difference["difference_kind"] == "field_change"
    assert difference["field_differences"] == [
        {
            "field": "price",
            "label": "价格",
            "a_value": "10.2",
            "b_value": "10.3",
        }
    ]
    a_event = difference["a_event"]
    b_event = difference["b_event"]
    assert a_event["side"] == "A"
    assert b_event["side"] == "B"
    assert set(a_event) == {
        "side",
        "seq",
        "session_ts",
        "kind",
        "reason",
        "instrument_key",
        "lot_id",
        "price",
        "qty",
        "fee",
        "realized_pnl",
    }
    assert a_event["seq"] == 2
    assert a_event["session_ts"] != ""
    assert _parse_utc(a_event["session_ts"]) == _parse_utc(SESSION_2)
    assert a_event["kind"] == "stop_update"
    assert a_event["reason"] == "止损上调"
    assert a_event["lot_id"] == 1
    assert a_event["price"] == "10.2"
    assert a_event["qty"] is None
    assert a_event["fee"] is None
    assert a_event["realized_pnl"] is None
    assert b_event["price"] == "10.3"

    reverse_difference = reverse["executions"]["first_difference"]
    assert reverse_difference["difference_kind"] == "field_change"
    assert reverse_difference["field_differences"] == [
        {
            "field": "price",
            "label": "价格",
            "a_value": "10.3",
            "b_value": "10.2",
        }
    ]
    assert reverse_difference["a_event"]["side"] == "A"
    assert reverse_difference["a_event"]["price"] == "10.3"
    assert reverse_difference["b_event"]["side"] == "B"
    assert reverse_difference["b_event"]["price"] == "10.2"


async def test_compare_execution_missing_event_marks_side_and_swaps_cleanly(
    published_result: tuple[Path, Path, str],
) -> None:
    root, base_directory, base_run_id = published_result
    candidate_run_id = "candidate-executions-missing"
    candidate_directory = _make_candidate(
        root, base_directory, run_id=candidate_run_id
    )
    template = _read_jsonl(base_directory / EXECUTION_FILENAME)[0]
    open_event = _event(
        template,
        seq=1,
        session_ts=SESSION_1,
        kind="open",
        reason="策略开仓",
        lot_id=1,
        price="10.0",
        qty=100,
        fee="0",
    )
    skipped_event = _event(
        template,
        seq=2,
        session_ts=SESSION_2,
        kind="skipped",
        reason="策略跳过",
    )
    _write_executions(base_directory, [open_event, skipped_event])
    _write_executions(candidate_directory, [open_event])

    async with _api_client(root) as client:
        response = await client.get(
            "/api/v1/backtests/compare",
            params={
                "base_run_id": base_run_id,
                "candidate_run_id": candidate_run_id,
            },
        )
        reverse_response = await client.get(
            "/api/v1/backtests/compare",
            params={
                "base_run_id": candidate_run_id,
                "candidate_run_id": base_run_id,
            },
        )

    assert response.status_code == 200
    assert reverse_response.status_code == 200
    body = response.json()
    reverse = reverse_response.json()
    assert body["executions"]["status"] == "different"
    assert body["executions"]["base_event_count"] == 2
    assert body["executions"]["candidate_event_count"] == 1
    difference = body["executions"]["first_difference"]
    assert _parse_utc(difference["session_ts"]) == _parse_utc(SESSION_2)
    assert difference["difference_kind"] == "b_missing"
    assert difference["b_event"] is None
    assert difference["field_differences"] == []
    assert difference["a_event"]["side"] == "A"
    assert difference["a_event"]["seq"] == 2
    assert difference["a_event"]["kind"] == "skipped"
    assert difference["a_event"]["reason"] == "策略跳过"
    assert difference["a_event"]["price"] is None
    assert difference["a_event"]["qty"] is None

    reverse_difference = reverse["executions"]["first_difference"]
    assert reverse_difference["difference_kind"] == "a_missing"
    assert reverse_difference["a_event"] is None
    assert reverse_difference["b_event"]["side"] == "B"
    assert reverse_difference["b_event"]["kind"] == "skipped"
    assert reverse_difference["field_differences"] == []


# ------------------------------------------------------------------ 错误约定与隔离


async def test_compare_unknown_traversal_and_invalid_inputs_follow_error_contract(
    published_result: tuple[Path, Path, str],
) -> None:
    root, base_directory, base_run_id = published_result
    candidate_run_id = "candidate-for-errors"
    candidate_directory = _make_candidate(
        root, base_directory, run_id=candidate_run_id
    )
    before = _snapshot_tree(root)

    async with _api_client(None) as client:
        configured_response = await client.get(
            "/api/v1/backtests/compare",
            params={
                "base_run_id": base_run_id,
                "candidate_run_id": candidate_run_id,
            },
            headers={"X-Request-ID": "trace-compare-unconfigured"},
        )
    _assert_error(
        configured_response,
        status_code=503,
        code=BACKTEST_RESULT_ROOT_NOT_CONFIGURED,
        request_id="trace-compare-unconfigured",
    )

    async with _api_client(root.parent / "missing-root") as client:
        unavailable_response = await client.get(
            "/api/v1/backtests/compare",
            params={
                "base_run_id": base_run_id,
                "candidate_run_id": candidate_run_id,
            },
            headers={"X-Request-ID": "trace-compare-unavailable"},
        )
    _assert_error(
        unavailable_response,
        status_code=503,
        code=BACKTEST_RESULT_ROOT_UNAVAILABLE,
        request_id="trace-compare-unavailable",
    )

    async with _api_client(root) as client:
        for _case, params, request_id in (
            (
                "unknown_base",
                {
                    "base_run_id": "missing-run-id",
                    "candidate_run_id": candidate_run_id,
                },
                "trace-compare-unknown-base",
            ),
            (
                "unknown_candidate",
                {
                    "base_run_id": base_run_id,
                    "candidate_run_id": "missing-run-id",
                },
                "trace-compare-unknown-candidate",
            ),
            (
                "traversal_base",
                {
                    "base_run_id": f"../{base_run_id}",
                    "candidate_run_id": candidate_run_id,
                },
                "trace-compare-traversal-base",
            ),
            (
                "absolute_path_base",
                {
                    "base_run_id": str(base_directory),
                    "candidate_run_id": candidate_run_id,
                },
                "trace-compare-absolute-base",
            ),
            (
                "traversal_candidate",
                {
                    "base_run_id": base_run_id,
                    "candidate_run_id": "../../etc/passwd",
                },
                "trace-compare-traversal-candidate",
            ),
        ):
            response = await client.get(
                "/api/v1/backtests/compare",
                params=params,
                headers={"X-Request-ID": request_id},
            )
            body = _assert_error(
                response,
                status_code=404,
                code=BACKTEST_RESULT_NOT_FOUND,
                request_id=request_id,
            )
            assert body["error"]["details"] is None
            assert str(root) not in response.text
            assert str(base_directory) not in response.text
            assert str(candidate_directory) not in response.text
            assert "missing-run-id" not in response.text
            assert "../" not in response.text
            assert "etc/passwd" not in response.text

        for _case, params, request_id in (
            (
                "empty_base",
                {"base_run_id": "", "candidate_run_id": candidate_run_id},
                "trace-compare-empty-base",
            ),
            (
                "empty_candidate",
                {"base_run_id": base_run_id, "candidate_run_id": ""},
                "trace-compare-empty-candidate",
            ),
            (
                "missing_candidate_param",
                {"base_run_id": base_run_id},
                "trace-compare-missing-candidate",
            ),
            (
                "too_long_base",
                {
                    "base_run_id": "x" * 257,
                    "candidate_run_id": candidate_run_id,
                },
                "trace-compare-too-long",
            ),
        ):
            response = await client.get(
                "/api/v1/backtests/compare",
                params=params,
                headers={"X-Request-ID": request_id},
            )
            body = _assert_error(
                response,
                status_code=422,
                code="VALIDATION_ERROR",
                request_id=request_id,
            )
            assert body["error"]["details"] is not None
            assert str(root) not in response.text

    assert _snapshot_tree(root) == before


async def test_compare_ignores_hidden_temp_directories_and_keeps_visible_results_usable(
    published_result: tuple[Path, Path, str],
    tmp_path: Path,
) -> None:
    root, base_directory, base_run_id = published_result
    candidate_run_id = "candidate-visible"
    candidate_directory = _make_candidate(
        root, base_directory, run_id=candidate_run_id
    )
    hidden_name = ".tmp-backtest-result-hidden"
    hidden_copy = _copy_package(base_directory, root, hidden_name)

    async with _api_client(root) as client:
        response = await client.get(
            "/api/v1/backtests/compare",
            params={
                "base_run_id": base_run_id,
                "candidate_run_id": candidate_run_id,
            },
        )
    assert response.status_code == 200
    assert response.json()["status"] == "comparable"
    assert hidden_name not in response.text
    assert str(hidden_copy) not in response.text

    hidden_root = tmp_path / "hidden-root"
    hidden_root.mkdir()
    base_copy = _copy_package(base_directory, hidden_root, "visible-base")
    hidden_candidate = _copy_package(
        candidate_directory, hidden_root, hidden_name
    )
    async with _api_client(hidden_root) as client:
        hidden_response = await client.get(
            "/api/v1/backtests/compare",
            params={
                "base_run_id": base_run_id,
                "candidate_run_id": candidate_run_id,
            },
            headers={"X-Request-ID": "trace-compare-hidden"},
        )
        base_detail = await client.get(f"/api/v1/backtests/{base_run_id}")
    _assert_error(
        hidden_response,
        status_code=404,
        code=BACKTEST_RESULT_NOT_FOUND,
        request_id="trace-compare-hidden",
    )
    assert hidden_name not in hidden_response.text
    assert base_detail.status_code == 200
    assert base_detail.json()["run_id"] == base_run_id
    assert str(base_copy) not in base_detail.text
    assert hidden_candidate.is_dir()


def test_compare_discovers_both_ids_once_and_rechecks_on_next_request(
    published_result: tuple[Path, Path, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root, source, run_id = published_result
    candidate = _make_candidate(root, source, run_id="candidate")
    service = BacktestResultQueryService(root)
    reads: list[Path] = []
    peek = query_module._peek_manifest

    def count_read(directory: Path) -> Mapping[str, Any] | None:
        reads.append(directory)
        return peek(directory)

    monkeypatch.setattr(query_module, "_peek_manifest", count_read)
    service.compare_results(base_run_id=run_id, candidate_run_id="candidate")
    assert sorted(reads) == sorted([source, candidate])

    duplicate = _copy_package(candidate, root, "candidate-copy")
    reads.clear()
    with pytest.raises(ConflictError) as exc:
        service.compare_results(base_run_id=run_id, candidate_run_id="candidate")
    assert exc.value.code == BACKTEST_RESULT_DUPLICATE
    assert sorted(reads) == sorted([source, candidate, duplicate])


def test_compare_rejects_candidate_identity_changed_after_discovery(
    published_result: tuple[Path, Path, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root, source, run_id = published_result
    candidate = _make_candidate(root, source, run_id="candidate")
    service = BacktestResultQueryService(root)
    load = query_module.load_result_view

    def replace_identity(directory: Path) -> ResultView:
        if directory == candidate:
            path = candidate / MANIFEST_FILENAME
            manifest = _read_json(path)
            manifest["run_id"] = "replacement"
            _write_json(path, manifest)
        return load(directory)

    monkeypatch.setattr(query_module, "load_result_view", replace_identity)
    with pytest.raises(ConflictError) as exc:
        service.compare_results(base_run_id=run_id, candidate_run_id="candidate")
    assert exc.value.code == BACKTEST_RESULT_CORRUPT


def test_compare_same_id_is_not_a_duplicate(
    published_result: tuple[Path, Path, str],
) -> None:
    root, _, run_id = published_result
    comparison = BacktestResultQueryService(root).compare_results(
        base_run_id=run_id, candidate_run_id=run_id
    )
    assert comparison.base.run_id == comparison.candidate.run_id == run_id


async def test_compare_duplicate_run_id_returns_409_without_paths(
    published_result: tuple[Path, Path, str],
) -> None:
    root, source, run_id = published_result
    candidate_run_id = "candidate-for-duplicate"
    candidate_directory = _make_candidate(
        root, source, run_id=candidate_run_id
    )
    duplicate_name = "duplicate-package"
    duplicate = _copy_package(source, root, duplicate_name)
    before = _snapshot_tree(root)

    async with _api_client(root) as client:
        response = await client.get(
            "/api/v1/backtests/compare",
            params={
                "base_run_id": run_id,
                "candidate_run_id": candidate_run_id,
            },
            headers={"X-Request-ID": "trace-compare-duplicate"},
        )
        candidate_detail = await client.get(
            f"/api/v1/backtests/{candidate_run_id}"
        )

    body = _assert_error(
        response,
        status_code=409,
        code=BACKTEST_RESULT_DUPLICATE,
        request_id="trace-compare-duplicate",
    )
    assert body["error"]["details"] == {"candidate_count": 2}
    assert _snapshot_tree(root) == before
    assert str(root) not in response.text
    assert str(source) not in response.text
    assert str(duplicate) not in response.text
    assert str(candidate_directory) not in response.text
    assert duplicate_name not in response.text
    assert candidate_detail.status_code == 200
    assert candidate_detail.json()["run_id"] == candidate_run_id


async def test_compare_corrupt_package_returns_409_and_normal_results_remain_queryable(
    published_result: tuple[Path, Path, str],
    tmp_path: Path,
) -> None:
    _, source, base_run_id = published_result
    candidate_run_id = "candidate-corrupt"

    corrupt_root = tmp_path / "corrupt-root"
    _copy_package(source, corrupt_root, "base-package")
    corrupt_candidate = _copy_package(
        source, corrupt_root, "corrupt-candidate"
    )
    manifest_path = corrupt_candidate / MANIFEST_FILENAME
    manifest = _read_json(manifest_path)
    manifest["run_id"] = candidate_run_id
    _write_json(manifest_path, manifest)
    (corrupt_candidate / DAILY_FILENAME).unlink()
    before = _snapshot_tree(corrupt_root)

    async with _api_client(corrupt_root) as client:
        response = await client.get(
            "/api/v1/backtests/compare",
            params={
                "base_run_id": base_run_id,
                "candidate_run_id": candidate_run_id,
            },
            headers={"X-Request-ID": "trace-compare-corrupt"},
        )
        normal_detail = await client.get(f"/api/v1/backtests/{base_run_id}")
        normal_list = await client.get("/api/v1/backtests")

    body = _assert_error(
        response,
        status_code=409,
        code=BACKTEST_RESULT_CORRUPT,
        request_id="trace-compare-corrupt",
    )
    assert DAILY_FILENAME in body["error"]["details"]["reason"]
    assert _snapshot_tree(corrupt_root) == before
    _assert_no_package_paths(response, corrupt_root, corrupt_candidate)
    assert "base-package" not in response.text
    assert normal_detail.status_code == 200
    assert normal_detail.json()["run_id"] == base_run_id
    assert normal_list.status_code == 200
    listed_ids = [item["run_id"] for item in normal_list.json()["items"]]
    assert listed_ids == [base_run_id]


async def test_compare_unsupported_schema_returns_409_and_corrupt_projection_is_sanitized(
    published_result: tuple[Path, Path, str],
    tmp_path: Path,
) -> None:
    _, source, base_run_id = published_result

    unsupported_root = tmp_path / "unsupported-root"
    _copy_package(source, unsupported_root, "base-package")
    unsupported_candidate = _copy_package(
        source, unsupported_root, "unsupported-candidate"
    )
    manifest_path = unsupported_candidate / MANIFEST_FILENAME
    manifest = _read_json(manifest_path)
    manifest["run_id"] = "candidate-unsupported"
    manifest["schema_version"] = 99
    _write_json(manifest_path, manifest)
    before = _snapshot_tree(unsupported_root)

    async with _api_client(unsupported_root) as client:
        response = await client.get(
            "/api/v1/backtests/compare",
            params={
                "base_run_id": base_run_id,
                "candidate_run_id": "candidate-unsupported",
            },
            headers={"X-Request-ID": "trace-compare-unsupported"},
        )
        normal_detail = await client.get(f"/api/v1/backtests/{base_run_id}")

    body = _assert_error(
        response,
        status_code=409,
        code=BACKTEST_RESULT_SCHEMA_UNSUPPORTED,
        request_id="trace-compare-unsupported",
    )
    assert body["error"]["details"]["schema_version"] == 99
    assert _snapshot_tree(unsupported_root) == before
    _assert_no_package_paths(
        response, unsupported_root, unsupported_candidate
    )
    assert normal_detail.status_code == 200

    projection_root = tmp_path / "projection-root"
    _copy_package(source, projection_root, "base-package")
    projection_candidate = _copy_package(
        source, projection_root, "projection-candidate"
    )
    manifest = _read_json(projection_candidate / MANIFEST_FILENAME)
    manifest["run_id"] = "candidate-bad-seq"
    _write_json(projection_candidate / MANIFEST_FILENAME, manifest)
    records = _read_jsonl(projection_candidate / EXECUTION_FILENAME)
    assert records
    records[0]["seq"] = 0
    _write_executions(projection_candidate, records)
    before_projection = _snapshot_tree(projection_root)

    async with _api_client(projection_root) as client:
        projection_response = await client.get(
            "/api/v1/backtests/compare",
            params={
                "base_run_id": base_run_id,
                "candidate_run_id": "candidate-bad-seq",
            },
            headers={"X-Request-ID": "trace-compare-bad-seq"},
        )

    projection_body = _assert_error(
        projection_response,
        status_code=409,
        code=BACKTEST_RESULT_CORRUPT,
        request_id="trace-compare-bad-seq",
    )
    assert "seq 必须是正整数" in projection_body["error"]["details"]["reason"]
    assert _snapshot_tree(projection_root) == before_projection
    _assert_no_package_paths(
        projection_response, projection_root, projection_candidate
    )
