"""回测结果只读查询 API 契约测试（issue #82）。

用真实发布出的结果包与隔离的临时结果根目录，通过 HTTP 接口验证：

- 按运行标识返回运行身份、策略与参数、请求/实际区间、交易规格及来源、假设、
  数据快照、归属摘要、指标值及单位、无定义原因与短样本标记；十进制保持字符串，
  时间带 UTC 时区，响应不含任何本机绝对路径；
- 旧 v1 / v2 结果包与缺少可选字段的包保持可读，未记录内容保持 ``null`` 并说明原因；
- 隐藏临时目录、符号链接与越界目录不可见，运行标识不会被拼入文件路径；
- 根目录未配置或不可用时 503，未知运行 404，重复标识 / 损坏 / 版本不支持分别
  返回可区分的 409 错误码，且全部错误沿用统一错误结构与请求标识；
- 只读查询前后结果包文件字节与 mtime 不变，不访问数据库、行情库或重算指标。
"""

from __future__ import annotations

import json
import shutil
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.deps import get_backtest_result_query_service
from app.cli import backtest as cli
from app.core.config import Settings, get_settings
from app.main import create_app
from app.services.backtest import (
    DAILY_FILENAME,
    EXECUTION_FILENAME,
    MANIFEST_FILENAME,
    METRICS_FILENAME,
    POSITION_FILENAME,
    TRADE_FILENAME,
)
from app.services.backtest.query import (
    BACKTEST_RESULT_CORRUPT,
    BACKTEST_RESULT_DUPLICATE,
    BACKTEST_RESULT_NOT_FOUND,
    BACKTEST_RESULT_ROOT_NOT_CONFIGURED,
    BACKTEST_RESULT_ROOT_UNAVAILABLE,
    BACKTEST_RESULT_SCHEMA_UNSUPPORTED,
    BacktestResultQueryService,
)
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
    """记录结果根下所有文件的相对路径、内容与 mtime，用于断言只读。"""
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
    assert isinstance(value, str)
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    assert parsed.utcoffset() is not None
    assert parsed.utcoffset() == timedelta(0)
    return parsed


@asynccontextmanager
async def _api_client(
    root: Path | str | None, market: Path | None = None
) -> AsyncIterator[AsyncClient]:
    """不启动数据库 / 交易运行时 / 行情库，只注入结果根目录的隔离 HTTP 客户端。"""
    application = create_app()
    if market is not None:
        application.dependency_overrides[get_settings] = lambda: Settings(market_root=market)
    service = BacktestResultQueryService(root)
    application.dependency_overrides[get_backtest_result_query_service] = lambda: service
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


def _copy_package(source: Path, target: Path) -> Path:
    shutil.copytree(source, target)
    return target


def _isolated_root_with_copy(
    tmp_path: Path,
    source: Path,
    name: str,
) -> tuple[Path, Path]:
    root = tmp_path / name
    root.mkdir()
    directory = _copy_package(source, root / source.name)
    return root, directory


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


# ------------------------------------------------------------------ 成功路径


async def test_detail_returns_published_fields_without_recomputing_or_modifying(
    published_result: tuple[Path, Path, str],
) -> None:
    root, directory, run_id = published_result
    manifest = _read_json(directory / MANIFEST_FILENAME)
    metrics = _read_json(directory / METRICS_FILENAME)
    before_tree = _snapshot_tree(root)
    before_entries = sorted(path.name for path in root.iterdir())

    async with _api_client(root) as client:
        response = await client.get(
            f"/api/v1/backtests/{run_id}",
            headers={"X-Request-ID": "trace-result-detail"},
        )

    assert response.status_code == 200
    assert response.headers["X-Request-ID"] == "trace-result-detail"
    body = response.json()
    assert _snapshot_tree(root) == before_tree
    assert sorted(path.name for path in root.iterdir()) == before_entries

    assert body["run_id"] == run_id
    assert body["schema_version"] == manifest["schema_version"] == 3
    assert body["formula_version"] == manifest["formula_version"] == "1"
    assert _parse_utc(body["created_at"]) == _parse_utc(manifest["created_at"])
    assert body["engine"] == manifest["engine"]
    assert body["strategy"] == {
        "id": "smoke-long",
        "version": "1",
        "parameters": {},
        "parameters_unavailable_reason": None,
    }
    assert body["instrument_key"] == manifest["instrument_key"] == "600000.XSHG"
    assert body["requested_date_range"] == {
        "start_date": "2024-01-01",
        "end_date": "2024-01-18",
        "timezone": "Asia/Shanghai",
    }
    assert _parse_utc(body["actual_sessions"]["first_session"]) == _parse_utc(
        manifest["actual_sessions"]["first_session"]
    )
    assert _parse_utc(body["actual_sessions"]["last_session"]) == _parse_utc(
        manifest["actual_sessions"]["last_session"]
    )
    assert (
        body["actual_sessions"]["session_count"]
        == manifest["actual_sessions"]["session_count"]
        == 18
    )
    assert body["initial_capital"] == manifest["initial_capital"] == "100000"
    assert body["lookback_bars"] == manifest["lookback_bars"] == 15
    assert body["risk_free_rate_annual"] == manifest["risk_free_rate_annual"] == "0"
    assert body["currency"] == manifest["currency"] == "CNY"
    assert body["currency_unavailable_reason"] is None

    assert body["instrument_spec"] == manifest["instrument_spec"]
    assert body["instrument_spec"]["sources"] == {
        "price_tick": "metadata",
        "min_trade_unit": "preset",
        "slippage": "preset",
        "fee_per_unit": "preset",
    }
    assert body["assumptions"]["tradability"] == manifest["tradability"]
    assert body["assumptions"]["price_adjustment"] == manifest["price_adjustment"]
    assert (
        body["assumptions"]["unexecuted_validations"]
        == manifest["unexecuted_validations"]
    )
    assert body["risk_constants"] == manifest["risk_constants"]
    assert body["market_data"] == manifest["market_data"]

    validation = manifest["validation"]
    assert body["attribution"] == {
        "recorded": True,
        "rule_version": validation["rule_version"],
        "checked_rows": validation["checked_rows"],
        "sources": validation["sources"],
        "evidence_types": validation["evidence_types"],
        "batch_count": len(validation["batches"]),
        "batches": validation["batches"],
        "unavailable_reason": None,
    }
    assert body["unrecorded_fields"] == []

    assert body["metrics"]["formula_version"] == "1"
    assert body["metrics"]["values"] == metrics["metrics"]
    assert body["metrics"]["monthly_returns"] == metrics["monthly_returns"]
    assert body["metrics"]["drawdown_details"] == metrics["drawdown_details"]
    assert body["metrics"]["monthly_return_units"] == metrics["monthly_return_units"]
    assert body["metrics"]["unavailable"] == metrics["unavailable"]
    assert body["metrics"]["inapplicable"] == metrics["inapplicable"]
    assert body["metrics"]["units"] == metrics["units"]
    assert body["metrics"]["metric_units"] == metrics["metric_units"]
    assert body["metrics"]["notes"] == metrics["notes"]
    assert body["metrics"]["rounding"] == metrics["rounding"]
    assert body["metrics"]["short_sample"] == metrics["short_sample"]
    assert body["metrics"]["short_sample"]["threshold_days"] == 365

    # 响应不得泄露本机绝对路径或结果目录名。
    text = response.text
    assert str(root) not in text
    assert str(directory) not in text
    assert directory.name not in text


async def test_detail_returns_explicit_strategy_parameters_with_decimal_precision(
    published_result: tuple[Path, Path, str],
    tmp_path: Path,
) -> None:
    _, source, run_id = published_result
    root, directory = _isolated_root_with_copy(
        tmp_path, source, "parameter-results"
    )
    manifest_path = directory / MANIFEST_FILENAME
    manifest = _read_json(manifest_path)
    manifest["strategy"] = {
        "id": "dual-ma-long",
        "version": "1",
        "parameters": {"fast_period": 2, "slow_period": 10, "ratio": "0.015"},
    }
    _write_json(manifest_path, manifest)
    before = _snapshot_tree(root)

    async with _api_client(root) as client:
        response = await client.get(f"/api/v1/backtests/{run_id}")

    assert response.status_code == 200
    body = response.json()
    assert _snapshot_tree(root) == before
    assert body["strategy"] == {
        "id": "dual-ma-long",
        "version": "1",
        "parameters": {
            "fast_period": 2,
            "ratio": "0.015",
            "slow_period": 10,
        },
        "parameters_unavailable_reason": None,
    }
    assert body["unrecorded_fields"] == []


@pytest.mark.parametrize("old_version", [1, 2])
async def test_detail_reads_old_packages_with_unknown_fields_null(
    published_result: tuple[Path, Path, str],
    tmp_path: Path,
    old_version: int,
) -> None:
    _, source, run_id = published_result
    root, directory = _isolated_root_with_copy(
        tmp_path, source, f"history-v{old_version}"
    )
    _downgrade_package(directory, old_version)
    before = _snapshot_tree(root)

    async with _api_client(root) as client:
        response = await client.get(f"/api/v1/backtests/{run_id}")

    assert response.status_code == 200
    body = response.json()
    assert _snapshot_tree(root) == before
    assert body["schema_version"] == old_version
    assert body["strategy"]["id"] == "smoke-long"
    assert body["strategy"]["version"] == "1"
    assert body["strategy"]["parameters"] is None
    assert "当时未记录" in body["strategy"]["parameters_unavailable_reason"]
    assert f"v{old_version}" in body["strategy"]["parameters_unavailable_reason"]

    if old_version == 1:
        assert body["attribution"]["recorded"] is False
        assert body["attribution"]["unavailable_reason"] is not None
        assert "当时未记录" in body["attribution"]["unavailable_reason"]
        assert "validation" in body["unrecorded_fields"]
    else:
        assert body["attribution"]["recorded"] is True
        assert body["attribution"]["unavailable_reason"] is None
        assert "validation" not in body["unrecorded_fields"]
    assert "strategy.parameters" in body["unrecorded_fields"]
    assert "schema v" not in json.dumps(
        {
            key: value
            for key, value in body.items()
            if key not in ("strategy", "attribution")
        },
        ensure_ascii=False,
    )
    assert str(root) not in response.text
    assert str(directory) not in response.text


async def test_detail_missing_optional_blocks_stay_null_and_listed_unrecorded(
    published_result: tuple[Path, Path, str],
    tmp_path: Path,
) -> None:
    _, source, run_id = published_result
    root, directory = _isolated_root_with_copy(
        tmp_path, source, "partial-results"
    )
    manifest_path = directory / MANIFEST_FILENAME
    manifest = _read_json(manifest_path)
    for key in (
        "instrument_spec",
        "tradability",
        "risk_constants",
        "market_data",
        "currency",
        "price_adjustment",
        "unexecuted_validations",
        "lookback_bars",
        "risk_free_rate_annual",
    ):
        manifest.pop(key, None)
    _write_json(manifest_path, manifest)

    metrics_path = directory / METRICS_FILENAME
    metrics = _read_json(metrics_path)
    for key in (
        "units", "metric_units", "notes", "rounding", "short_sample",
        "monthly_returns", "monthly_return_units",
    ):
        metrics.pop(key, None)
    _write_json(metrics_path, metrics)

    async with _api_client(root) as client:
        response = await client.get(f"/api/v1/backtests/{run_id}")

    assert response.status_code == 200
    body = response.json()
    assert body["instrument_spec"] is None
    assert body["assumptions"]["tradability"] is None
    assert body["assumptions"]["price_adjustment"] is None
    assert body["assumptions"]["unexecuted_validations"] is None
    assert body["risk_constants"] is None
    assert body["market_data"] is None
    assert body["currency"] is None
    assert body["lookback_bars"] is None
    assert body["risk_free_rate_annual"] is None
    assert body["metrics"]["units"] is None
    assert body["metrics"]["metric_units"] is None
    assert body["metrics"]["notes"] is None
    assert body["metrics"]["rounding"] is None
    assert body["metrics"]["short_sample"] is None
    assert body["metrics"]["monthly_returns"] is None
    assert body["metrics"]["monthly_return_units"] is None
    for field in (
        "lookback_bars",
        "risk_free_rate_annual",
        "instrument_spec",
        "tradability",
        "risk_constants",
        "market_data",
        "currency",
        "price_adjustment",
        "unexecuted_validations",
        "metrics.units",
        "metrics.metric_units",
        "metrics.notes",
        "metrics.rounding",
        "metrics.short_sample",
        "metrics.monthly_returns",
        "metrics.monthly_return_units",
    ):
        assert field in body["unrecorded_fields"]
    assert "strategy.parameters" not in body["unrecorded_fields"]
    assert "validation" not in body["unrecorded_fields"]
    # 原有数值指标与无定义原因仍保留，不因缺少辅助说明而丢失。
    assert body["metrics"]["values"] == metrics["metrics"]
    assert body["metrics"]["unavailable"] == metrics["unavailable"]


async def test_monthly_values_keep_zero_undefined_and_missing_months(
    published_result: tuple[Path, Path, str], tmp_path: Path
) -> None:
    _, source, run_id = published_result
    root, directory = _isolated_root_with_copy(tmp_path, source, "monthly-results")
    path = directory / METRICS_FILENAME
    metrics = _read_json(path)
    entry = metrics["monthly_returns"][0]
    metrics["monthly_returns"] = [
        {**entry, "month": "2024-01", "month_return": "0", "unavailable": {}},
        {**entry, "month": "2024-03", "month_return": None,
         "unavailable": {"month_return": "前值净值非正"}},
    ]
    _write_json(path, metrics)
    before = path.read_bytes()
    async with _api_client(root) as client:
        response = await client.get(f"/api/v1/backtests/{run_id}")
    assert response.status_code == 200
    assert response.json()["metrics"]["monthly_returns"] == metrics["monthly_returns"]
    assert path.read_bytes() == before


# ------------------------------------------------------------------ 根目录与错误语义


async def test_unconfigured_result_root_returns_503_with_unified_error(
    tmp_path: Path,
) -> None:
    async with _api_client(None) as client:
        response = await client.get(
            "/api/v1/backtests/any-run",
            headers={"X-Request-ID": "trace-root-unconfigured"},
        )

    body = _assert_error(
        response,
        status_code=503,
        code=BACKTEST_RESULT_ROOT_NOT_CONFIGURED,
        request_id="trace-root-unconfigured",
    )
    assert "BACKTEST_RESULT_ROOT" in body["error"]["message"]
    assert str(tmp_path) not in response.text


async def test_missing_or_non_directory_root_returns_503_without_path(
    tmp_path: Path,
) -> None:
    missing = tmp_path / "missing-results"
    async with _api_client(missing) as client:
        missing_response = await client.get(
            "/api/v1/backtests/any-run",
            headers={"X-Request-ID": "trace-root-missing"},
        )
    _assert_error(
        missing_response,
        status_code=503,
        code=BACKTEST_RESULT_ROOT_UNAVAILABLE,
        request_id="trace-root-missing",
    )
    assert str(missing) not in missing_response.text

    not_directory = tmp_path / "results-file"
    not_directory.write_text("not a directory", encoding="utf-8")
    async with _api_client(not_directory) as client:
        file_response = await client.get(
            "/api/v1/backtests/any-run",
            headers={"X-Request-ID": "trace-root-file"},
        )
    _assert_error(
        file_response,
        status_code=503,
        code=BACKTEST_RESULT_ROOT_UNAVAILABLE,
        request_id="trace-root-file",
    )
    assert str(not_directory) not in file_response.text


async def test_unknown_run_returns_404_and_run_id_is_only_a_lookup_key(
    published_result: tuple[Path, Path, str],
    tmp_path: Path,
) -> None:
    root, directory, run_id = published_result
    async with _api_client(root) as client:
        unknown_response = await client.get(
            "/api/v1/backtests/no-such-run",
            headers={"X-Request-ID": "trace-unknown-run"},
        )
        dot_response = await client.get(
            "/api/v1/backtests/%2E%2E",
            headers={"X-Request-ID": "trace-dot-run"},
        )
        absolute_response = await client.get(
            f"/api/v1/backtests/{quote(str(directory), safe='')}",
            headers={"X-Request-ID": "trace-absolute-run"},
        )

    _assert_error(
        unknown_response,
        status_code=404,
        code=BACKTEST_RESULT_NOT_FOUND,
        request_id="trace-unknown-run",
    )
    _assert_error(
        dot_response,
        status_code=404,
        code=BACKTEST_RESULT_NOT_FOUND,
        request_id="trace-dot-run",
    )
    assert absolute_response.status_code == 404
    assert absolute_response.headers["X-Request-ID"] == "trace-absolute-run"
    assert absolute_response.json()["request_id"] == "trace-absolute-run"
    for response in (unknown_response, dot_response, absolute_response):
        assert str(root) not in response.text
        assert str(directory) not in response.text
    assert run_id


async def test_hidden_temp_directory_is_invisible_and_does_not_confuse_lookup(
    published_result: tuple[Path, Path, str],
    tmp_path: Path,
) -> None:
    root, source, run_id = published_result
    hidden_name = ".tmp-backtest-result-hidden"
    _copy_package(source, root / hidden_name)

    async with _api_client(root) as client:
        visible_response = await client.get(f"/api/v1/backtests/{run_id}")

    assert visible_response.status_code == 200
    assert visible_response.json()["run_id"] == run_id
    assert hidden_name not in visible_response.text

    hidden_root = tmp_path / "hidden-only"
    hidden_root.mkdir()
    _copy_package(source, hidden_root / hidden_name)
    async with _api_client(hidden_root) as client:
        hidden_response = await client.get(
            f"/api/v1/backtests/{run_id}",
            headers={"X-Request-ID": "trace-hidden-only"},
        )
    _assert_error(
        hidden_response,
        status_code=404,
        code=BACKTEST_RESULT_NOT_FOUND,
        request_id="trace-hidden-only",
    )
    assert hidden_name not in hidden_response.text


async def test_symlink_directories_and_artifacts_are_not_followed(
    published_result: tuple[Path, Path, str],
    tmp_path: Path,
) -> None:
    _, source, run_id = published_result
    outside = _copy_package(source, tmp_path / "outside-package")
    link_root = tmp_path / "symlink-root"
    link_root.mkdir()
    link = link_root / "linked-package"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("当前平台无法创建符号链接")

    async with _api_client(link_root) as client:
        linked_response = await client.get(
            f"/api/v1/backtests/{run_id}",
            headers={"X-Request-ID": "trace-symlink-dir"},
        )
    _assert_error(
        linked_response,
        status_code=404,
        code=BACKTEST_RESULT_NOT_FOUND,
        request_id="trace-symlink-dir",
    )
    assert str(link_root) not in linked_response.text
    assert str(outside) not in linked_response.text

    # 已定位结果包内某个产物是符号链接时返回 409 损坏，不跟随读取。
    artifact_root, directory = _isolated_root_with_copy(
        tmp_path, source, "symlink-artifact-root"
    )
    daily_path = directory / DAILY_FILENAME
    external_daily = tmp_path / "external-daily.jsonl"
    shutil.copyfile(daily_path, external_daily)
    daily_path.unlink()
    daily_path.symlink_to(external_daily)
    async with _api_client(artifact_root) as client:
        artifact_response = await client.get(
            f"/api/v1/backtests/{run_id}",
            headers={"X-Request-ID": "trace-symlink-file"},
        )
    _assert_error(
        artifact_response,
        status_code=409,
        code=BACKTEST_RESULT_CORRUPT,
        request_id="trace-symlink-file",
    )
    assert "符号链接" in artifact_response.json()["error"]["message"]
    assert str(artifact_root) not in artifact_response.text
    assert str(directory) not in artifact_response.text


async def test_duplicate_run_id_returns_409_without_arbitrary_selection(
    published_result: tuple[Path, Path, str],
    tmp_path: Path,
) -> None:
    root, source, run_id = published_result
    duplicate_name = "duplicate-package"
    duplicate = _copy_package(source, root / duplicate_name)
    before = _snapshot_tree(root)

    async with _api_client(root) as client:
        response = await client.get(
            f"/api/v1/backtests/{run_id}",
            headers={"X-Request-ID": "trace-duplicate"},
        )

    body = _assert_error(
        response,
        status_code=409,
        code=BACKTEST_RESULT_DUPLICATE,
        request_id="trace-duplicate",
    )
    assert body["error"]["details"] == {"candidate_count": 2}
    assert _snapshot_tree(root) == before
    assert str(root) not in response.text
    assert str(source) not in response.text
    assert str(duplicate) not in response.text
    assert duplicate_name not in response.text


async def test_corrupt_package_returns_409_corrupt_with_sanitized_reason(
    published_result: tuple[Path, Path, str],
    tmp_path: Path,
) -> None:
    _, source, run_id = published_result

    # 已定位包缺少必需产物。
    missing_root, missing_dir = _isolated_root_with_copy(
        tmp_path, source, "missing-artifact-root"
    )
    (missing_dir / DAILY_FILENAME).unlink()
    async with _api_client(missing_root) as client:
        missing_response = await client.get(
            f"/api/v1/backtests/{run_id}",
            headers={"X-Request-ID": "trace-corrupt-missing"},
        )
    missing_body = _assert_error(
        missing_response,
        status_code=409,
        code=BACKTEST_RESULT_CORRUPT,
        request_id="trace-corrupt-missing",
    )
    assert DAILY_FILENAME in missing_body["error"]["message"]
    assert str(missing_root) not in missing_response.text
    assert str(missing_dir) not in missing_response.text

    # manifest 本身损坏：目录仍按发布命名规则可定位，返回 409 而非 404。
    broken_root, broken_dir = _isolated_root_with_copy(
        tmp_path, source, "broken-manifest-root"
    )
    (broken_dir / MANIFEST_FILENAME).write_text(
        "{not valid json",
        encoding="utf-8",
    )
    async with _api_client(broken_root) as client:
        broken_response = await client.get(
            f"/api/v1/backtests/{run_id}",
            headers={"X-Request-ID": "trace-corrupt-manifest"},
        )
    broken_body = _assert_error(
        broken_response,
        status_code=409,
        code=BACKTEST_RESULT_CORRUPT,
        request_id="trace-corrupt-manifest",
    )
    assert "manifest" in broken_body["error"]["message"]
    assert str(broken_root) not in broken_response.text
    assert str(broken_dir) not in broken_response.text

    # v3 缺少生效策略参数属于契约损坏，不是 404 或 500。
    invalid_root, invalid_dir = _isolated_root_with_copy(
        tmp_path, source, "missing-parameters-root"
    )
    manifest_path = invalid_dir / MANIFEST_FILENAME
    manifest = _read_json(manifest_path)
    manifest["strategy"].pop("parameters")
    _write_json(manifest_path, manifest)
    async with _api_client(invalid_root) as client:
        invalid_response = await client.get(
            f"/api/v1/backtests/{run_id}",
            headers={"X-Request-ID": "trace-corrupt-params"},
        )
    invalid_body = _assert_error(
        invalid_response,
        status_code=409,
        code=BACKTEST_RESULT_CORRUPT,
        request_id="trace-corrupt-params",
    )
    assert "parameters" in invalid_body["error"]["message"]
    assert str(invalid_root) not in invalid_response.text
    assert str(invalid_dir) not in invalid_response.text


async def test_unsupported_schema_version_returns_distinct_409_code(
    published_result: tuple[Path, Path, str],
    tmp_path: Path,
) -> None:
    _, source, run_id = published_result

    manifest_root, manifest_dir = _isolated_root_with_copy(
        tmp_path, source, "unsupported-manifest-root"
    )
    manifest_path = manifest_dir / MANIFEST_FILENAME
    manifest = _read_json(manifest_path)
    manifest["schema_version"] = 99
    _write_json(manifest_path, manifest)
    async with _api_client(manifest_root) as client:
        manifest_response = await client.get(
            f"/api/v1/backtests/{run_id}",
            headers={"X-Request-ID": "trace-unsupported-manifest"},
        )
    manifest_body = _assert_error(
        manifest_response,
        status_code=409,
        code=BACKTEST_RESULT_SCHEMA_UNSUPPORTED,
        request_id="trace-unsupported-manifest",
    )
    assert manifest_body["error"]["code"] != BACKTEST_RESULT_CORRUPT
    assert manifest_body["error"]["details"]["schema_version"] == 99
    assert str(manifest_root) not in manifest_response.text
    assert str(manifest_dir) not in manifest_response.text

    artifact_root, artifact_dir = _isolated_root_with_copy(
        tmp_path, source, "unsupported-artifact-root"
    )
    metrics_path = artifact_dir / METRICS_FILENAME
    metrics = _read_json(metrics_path)
    metrics["schema_version"] = 99
    _write_json(metrics_path, metrics)
    async with _api_client(artifact_root) as client:
        artifact_response = await client.get(
            f"/api/v1/backtests/{run_id}",
            headers={"X-Request-ID": "trace-unsupported-artifact"},
        )
    artifact_body = _assert_error(
        artifact_response,
        status_code=409,
        code=BACKTEST_RESULT_SCHEMA_UNSUPPORTED,
        request_id="trace-unsupported-artifact",
    )
    assert artifact_body["error"]["details"]["schema_version"] == 99
    assert str(artifact_root) not in artifact_response.text
    assert str(artifact_dir) not in artifact_response.text


# ------------------------------------------------------------------ 配置接入


def test_settings_reads_backtest_result_root_and_treats_blank_as_unset(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("BACKTEST_RESULT_ROOT", "   ")
    assert Settings(_env_file=None).backtest_result_root is None

    configured = tmp_path / "configured-results"
    monkeypatch.setenv("BACKTEST_RESULT_ROOT", str(configured))
    assert Settings(_env_file=None).backtest_result_root == configured


async def test_endpoint_uses_settings_backtest_result_root(
    published_result: tuple[Path, Path, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root, _, run_id = published_result
    monkeypatch.setenv("BACKTEST_RESULT_ROOT", str(root))
    get_settings.cache_clear()
    try:
        application = create_app()
        transport = ASGITransport(app=application)
        async with AsyncClient(
            transport=transport,
            base_url="http://testserver",
        ) as client:
            response = await client.get(f"/api/v1/backtests/{run_id}")
    finally:
        get_settings.cache_clear()

    assert response.status_code == 200
    assert response.json()["run_id"] == run_id
    assert str(root) not in response.text


async def test_replay_evidence_is_bound_to_served_bars(
    published_result: tuple[Path, Path, str], tmp_path: Path,
) -> None:
    from tests.test_cli_backtest_p0_acceptance import (
        write_market_with_missing_attribution_row,
        write_parent_spec_market,
    )

    root, directory, run_id = published_result
    path = f"/api/v1/backtests/{run_id}"
    original = _read_json(directory / MANIFEST_FILENAME)["market_data"]["snapshot_id"]
    before = _snapshot_tree(root)
    market = tmp_path / "market"
    untouched = _snapshot_tree(market)
    async with _api_client(root, market) as client:
        response = await client.get(path + "/replay")
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        match = response.json()
        assert match["status"] == "matched"
        assert match["snapshot_id"] == match["recorded_snapshot_id"] == original
        assert len(match["bars"]) == 18
        assert match["bars"][0]["close"] == "10.1"
        assert _snapshot_tree(market) == untouched
        assert (await client.get("/api/v1/backtests/unknown/replay")).status_code == 404

        market.rename(tmp_path / "original")
        write_market_fixture(market)
        reloaded = (await client.get(path + "/replay")).json()
        assert reloaded["bars"] == match["bars"]
        assert reloaded["snapshot_id"] != original
        assert reloaded["status"] == "different"
        market.rename(tmp_path / "reloaded")
        write_parent_spec_market(market)
        changed = (await client.get(path + "/replay")).json()
        assert changed["status"] == "different"
        assert changed["snapshot_id"] != original
        assert len(changed["bars"]) == 18
        assert changed["bars"] != match["bars"]

        market.rename(tmp_path / "other")
        write_market_with_missing_attribution_row(market)
        partial = (await client.get(path + "/replay")).json()
        assert partial["status"] == "unverified"
        assert partial["snapshot_id"] is None and len(partial["bars"]) == 18
        market.rename(tmp_path / "partial")
        missing = (await client.get(path + "/replay")).json()
        assert missing["status"] == "unavailable" and not missing["bars"]
        assert str(tmp_path) not in str(missing) and not market.exists()
        assert (await client.get(path)).status_code == 200
    assert _snapshot_tree(root) == before


@pytest.mark.parametrize(
    ("missing", "reason"),
    [("legacy", "快照"), ("algorithm", "算法"), ("basis", "依据"), ("batch", "批次")],
)
async def test_replay_without_known_snapshot_basis(
    published_result: tuple[Path, Path, str], tmp_path: Path, missing: str, reason: str,
) -> None:
    root, directory, run_id = published_result
    if missing == "legacy":
        _downgrade_package(directory, 1)
    path = directory / MANIFEST_FILENAME
    manifest = _read_json(path)
    if missing == "legacy":
        del manifest["market_data"]
    elif missing == "basis":
        del manifest["market_data"]["snapshot_id_basis"]
    elif missing == "batch":
        manifest["validation"]["batches"][0]["content_digest"] = "unknown"
    else:
        manifest["market_data"]["snapshot_id_algorithm"] = "unsupported"
    _write_json(path, manifest)
    before = _snapshot_tree(root)
    async with _api_client(root, tmp_path / "market") as client:
        replay = (await client.get(f"/api/v1/backtests/{run_id}/replay")).json()
        assert replay["status"] == "unverified"
        assert reason in replay["reason"]
        assert len(replay["bars"]) == 18
    assert _snapshot_tree(root) == before
