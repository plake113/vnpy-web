"""回测结果只读列表 API 契约测试（issue #83 / #84）。

用真实发布出的结果包副本与隔离的临时结果根目录，通过 HTTP 接口验证：

- 列表按创建时间降序、同时间按运行标识升序稳定排列，沿用统一 ``Page`` 分页契约；
- 列表项返回运行标识、创建时间、策略标识与版本、标的、请求 / 实际区间与结果摘要；
- 可按策略标识、策略版本、标的与运行创建时间单独或组合筛选，组合取交集，时间区间
  左闭右开并按带时区 UTC 时刻比较，先筛选再分页；
- 非法时间、无时区输入、逆序范围与非法分页返回 422，根目录未配置或不可用返回 503；
- 隐藏临时目录不可见；损坏、未知 schema 版本与运行标识冲突的条目被隔离，
  总数只统计有效条目，服务日志按请求标识记录异常，响应不泄露本机路径或目录名；
- 旧 v1 / v2 结果包可读，只读查询前后结果包字节与修改时间不变，不访问行情库或数据库。
"""

from __future__ import annotations

import json
import shutil
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.deps import get_backtest_result_query_service
from app.cli import backtest as cli
from app.core.config import get_settings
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
    BACKTEST_RESULT_ROOT_NOT_CONFIGURED,
    BACKTEST_RESULT_ROOT_UNAVAILABLE,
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

_FILL_KINDS = {"open", "close", "stop_loss"}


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
def source_package(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> Path:
    """用真实 CLI 运行发布一个结果包，返回结果目录。"""
    market_root = tmp_path / "market"
    write_market_fixture(market_root)
    url = seed_database(tmp_path)
    install_settings(
        monkeypatch, database_url=url, market_root=market_root
    )
    output_root = tmp_path / "source-results"
    assert cli.main(_run_args(market_root, output_root)) == 0
    capsys.readouterr()
    directories = list(output_root.iterdir())
    assert len(directories) == 1
    return directories[0]


def _clone_package(
    source: Path,
    root: Path,
    name: str,
    *,
    run_id: str | None = None,
    created_at: str | None = None,
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    target = root / name
    shutil.copytree(source, target)
    if run_id is not None or created_at is not None:
        manifest_path = target / MANIFEST_FILENAME
        manifest = _read_json(manifest_path)
        if run_id is not None:
            manifest["run_id"] = run_id
        if created_at is not None:
            manifest["created_at"] = created_at
        _write_json(manifest_path, manifest)
    return target


def _clone_variant(
    source: Path,
    root: Path,
    name: str,
    *,
    run_id: str,
    created_at: str,
    strategy_id: str | None = None,
    strategy_version: str | None = None,
    instrument_key: str | None = None,
) -> Path:
    """复制结果包并改写清单中的运行标识、创建时间、策略身份或标的。"""
    target = _clone_package(
        source, root, name, run_id=run_id, created_at=created_at
    )
    manifest_path = target / MANIFEST_FILENAME
    manifest = _read_json(manifest_path)
    if strategy_id is not None:
        manifest["strategy"]["id"] = strategy_id
    if strategy_version is not None:
        manifest["strategy"]["version"] = strategy_version
    if instrument_key is not None:
        manifest["instrument_key"] = instrument_key
    _write_json(manifest_path, manifest)
    return target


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


# ------------------------------------------------------------------ 成功路径与排序


async def test_list_returns_sorted_page_contract_and_read_only(
    source_package: Path,
    tmp_path: Path,
) -> None:
    root = tmp_path / "listed-results"
    created = {
        "run-c": "2024-03-01T00:00:00+00:00",
        "run-a": "2024-02-01T00:00:00+00:00",
        "run-b": "2024-02-01T00:00:00+00:00",
        "run-0": "2024-01-01T00:00:00+00:00",
    }
    directories: dict[str, Path] = {}
    for index, (run_id, created_at) in enumerate(created.items()):
        directories[run_id] = _clone_package(
            source_package,
            root,
            f"dir-{index}",
            run_id=run_id,
            created_at=created_at,
        )
    source_manifest = _read_json(source_package / MANIFEST_FILENAME)
    source_daily = _read_jsonl(source_package / DAILY_FILENAME)
    source_executions = _read_jsonl(source_package / EXECUTION_FILENAME)
    source_trades = _read_jsonl(source_package / TRADE_FILENAME)
    expected_summary = {
        "initial_capital": source_manifest["initial_capital"],
        "final_nav": source_daily[-1]["nav"],
        "closed_trade_count": len(source_trades),
        "fill_count": sum(
            1
            for event in source_executions
            if event["kind"] in _FILL_KINDS
        ),
    }
    before = _snapshot_tree(root)

    async with _api_client(root) as client:
        response = await client.get(
            "/api/v1/backtests",
            headers={"X-Request-ID": "trace-list"},
        )

    assert response.status_code == 200
    assert response.headers["X-Request-ID"] == "trace-list"
    assert _snapshot_tree(root) == before
    body = response.json()
    assert set(body) == {"items", "total", "page", "page_size", "pages"}
    assert body["total"] == 4
    assert body["page"] == 1
    assert body["page_size"] == 20
    assert body["pages"] == 1
    assert [item["run_id"] for item in body["items"]] == [
        "run-c",
        "run-a",
        "run-b",
        "run-0",
    ]

    first = body["items"][0]
    assert set(first) == {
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
    assert _parse_utc(first["created_at"]) == _parse_utc(created["run-c"])
    assert first["schema_version"] == 3
    assert first["formula_version"] == source_manifest["formula_version"] == "1"
    assert first["strategy"] == {"id": "smoke-long", "version": "1"}
    assert first["instrument_key"] == "600000.XSHG"
    assert first["requested_date_range"] == {
        "start_date": "2024-01-01",
        "end_date": "2024-01-18",
        "timezone": "Asia/Shanghai",
    }
    assert _parse_utc(first["actual_sessions"]["first_session"]) == _parse_utc(
        source_manifest["actual_sessions"]["first_session"]
    )
    assert _parse_utc(first["actual_sessions"]["last_session"]) == _parse_utc(
        source_manifest["actual_sessions"]["last_session"]
    )
    assert (
        first["actual_sessions"]["session_count"]
        == source_manifest["actual_sessions"]["session_count"]
        == 18
    )
    assert first["summary"] == expected_summary

    for item in body["items"][1:]:
        assert item["summary"] == expected_summary
        assert item["requested_date_range"] == first["requested_date_range"]

    # 响应不得泄露本机绝对路径或结果目录名。
    text = response.text
    assert str(root) not in text
    assert str(source_package) not in text
    for directory in directories.values():
        assert directory.name not in text
    assert str(tmp_path) not in text


async def test_list_pagination_stable_across_page_sizes_and_same_timestamp(
    source_package: Path,
    tmp_path: Path,
) -> None:
    root = tmp_path / "paged-results"
    entries = {
        "run-1": "2024-02-01T00:00:00+00:00",
        "run-2": "2024-02-01T00:00:00+00:00",
        "run-3": "2024-03-01T00:00:00+00:00",
        "run-4": "2024-03-01T00:00:00+00:00",
        "run-5": "2024-01-01T00:00:00+00:00",
    }
    for index, (run_id, created_at) in enumerate(entries.items()):
        _clone_package(
            source_package,
            root,
            f"item-{index}",
            run_id=run_id,
            created_at=created_at,
        )
    expected = ["run-3", "run-4", "run-1", "run-2", "run-5"]
    before = _snapshot_tree(root)

    async with _api_client(root) as client:
        collected: list[str] = []
        for page in (1, 2, 3):
            response = await client.get(
                "/api/v1/backtests",
                params={"page": page, "page_size": 2},
            )
            assert response.status_code == 200
            body = response.json()
            assert body["total"] == 5
            assert body["page"] == page
            assert body["page_size"] == 2
            assert body["pages"] == 3
            collected.extend(item["run_id"] for item in body["items"])

        single_page = await client.get(
            "/api/v1/backtests",
            params={"page": 1, "page_size": 5},
        )
        beyond = await client.get(
            "/api/v1/backtests",
            params={"page": 4, "page_size": 2},
        )

    assert collected == expected
    assert single_page.status_code == 200
    single_body = single_page.json()
    assert single_body["total"] == 5
    assert single_body["pages"] == 1
    assert [item["run_id"] for item in single_body["items"]] == expected
    assert beyond.status_code == 200
    beyond_body = beyond.json()
    assert beyond_body["items"] == []
    assert beyond_body["total"] == 5
    assert beyond_body["page"] == 4
    assert beyond_body["page_size"] == 2
    assert beyond_body["pages"] == 3
    assert _snapshot_tree(root) == before


async def test_list_empty_root_and_beyond_page_return_empty_page(
    tmp_path: Path,
) -> None:
    root = tmp_path / "empty-results"
    root.mkdir()
    async with _api_client(root) as client:
        response = await client.get("/api/v1/backtests")
        beyond = await client.get(
            "/api/v1/backtests",
            params={"page": 3, "page_size": 10},
        )
    assert response.status_code == 200
    assert response.json() == {
        "items": [],
        "total": 0,
        "page": 1,
        "page_size": 20,
        "pages": 0,
    }
    assert beyond.status_code == 200
    assert beyond.json() == {
        "items": [],
        "total": 0,
        "page": 3,
        "page_size": 10,
        "pages": 0,
    }


@pytest.mark.parametrize(
    ("params", "request_id"),
    [
        ({"page": 0}, "trace-page-zero"),
        ({"page": -1}, "trace-page-negative"),
        ({"page_size": 0}, "trace-size-zero"),
        ({"page_size": 101}, "trace-size-too-large"),
        ({"page": "abc"}, "trace-page-text"),
        ({"page_size": "abc"}, "trace-size-text"),
    ],
)
async def test_list_invalid_pagination_returns_422(
    tmp_path: Path,
    params: dict[str, Any],
    request_id: str,
) -> None:
    root = tmp_path / "invalid-page-results"
    root.mkdir()
    async with _api_client(root) as client:
        response = await client.get(
            "/api/v1/backtests",
            params=params,
            headers={"X-Request-ID": request_id},
        )
    body = _assert_error(
        response,
        status_code=422,
        code="VALIDATION_ERROR",
        request_id=request_id,
    )
    assert body["error"]["details"]
    assert str(root) not in response.text


# ------------------------------------------------------------------ 根目录与错误语义


async def test_list_unconfigured_result_root_returns_503(tmp_path: Path) -> None:
    async with _api_client(None) as client:
        response = await client.get(
            "/api/v1/backtests",
            headers={"X-Request-ID": "trace-list-unconfigured"},
        )
    body = _assert_error(
        response,
        status_code=503,
        code=BACKTEST_RESULT_ROOT_NOT_CONFIGURED,
        request_id="trace-list-unconfigured",
    )
    assert "BACKTEST_RESULT_ROOT" in body["error"]["message"]
    assert str(tmp_path) not in response.text


async def test_list_missing_or_non_directory_root_returns_503(
    tmp_path: Path,
) -> None:
    missing = tmp_path / "missing-results"
    async with _api_client(missing) as client:
        missing_response = await client.get(
            "/api/v1/backtests",
            headers={"X-Request-ID": "trace-list-missing-root"},
        )
    _assert_error(
        missing_response,
        status_code=503,
        code=BACKTEST_RESULT_ROOT_UNAVAILABLE,
        request_id="trace-list-missing-root",
    )
    assert str(missing) not in missing_response.text

    not_directory = tmp_path / "results-file"
    not_directory.write_text("not a directory", encoding="utf-8")
    async with _api_client(not_directory) as client:
        file_response = await client.get(
            "/api/v1/backtests",
            headers={"X-Request-ID": "trace-list-file-root"},
        )
    _assert_error(
        file_response,
        status_code=503,
        code=BACKTEST_RESULT_ROOT_UNAVAILABLE,
        request_id="trace-list-file-root",
    )
    assert str(not_directory) not in file_response.text


# ------------------------------------------------------------------ 异常隔离与日志


async def test_list_isolates_corrupt_unsupported_and_duplicate_results(
    source_package: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = tmp_path / "isolated-results"
    _clone_package(
        source_package,
        root,
        "dir-valid-new",
        run_id="valid-1",
        created_at="2024-01-02T00:00:00+00:00",
    )
    _clone_package(
        source_package,
        root,
        "dir-valid-old",
        run_id="valid-2",
        created_at="2024-01-01T00:00:00+00:00",
    )
    # 隐藏临时目录与有效条目同 run_id，但必须不可见、不构成冲突。
    _clone_package(
        source_package,
        root,
        ".tmp-backtest-result-hidden",
        run_id="valid-1",
        created_at="2024-01-02T00:00:00+00:00",
    )
    # 缺少必需产物：已定位但损坏。
    corrupt_missing = _clone_package(
        source_package,
        root,
        "dir-corrupt-missing",
        run_id="corrupt-missing",
        created_at="2024-01-05T00:00:00+00:00",
    )
    (corrupt_missing / DAILY_FILENAME).unlink()
    # manifest 无法解析的损坏目录。
    broken = root / "dir-broken-manifest"
    broken.mkdir()
    (broken / MANIFEST_FILENAME).write_text(
        "{not valid json", encoding="utf-8"
    )
    # 未知 schema 版本。
    unsupported = _clone_package(
        source_package,
        root,
        "dir-unsupported",
        run_id="unsupported-run",
        created_at="2024-01-06T00:00:00+00:00",
    )
    manifest_path = unsupported / MANIFEST_FILENAME
    manifest = _read_json(manifest_path)
    manifest["schema_version"] = 99
    _write_json(manifest_path, manifest)
    # 同一运行标识出现在两个可见目录：两份都隔离，不任意选取。
    _clone_package(
        source_package,
        root,
        "dir-dup-a",
        run_id="dup-run",
        created_at="2024-01-07T00:00:00+00:00",
    )
    _clone_package(
        source_package,
        root,
        "dir-dup-b",
        run_id="dup-run",
        created_at="2024-01-07T00:00:00+00:00",
    )
    before = _snapshot_tree(root)
    capsys.readouterr()

    async with _api_client(root) as client:
        response = await client.get(
            "/api/v1/backtests",
            headers={"X-Request-ID": "trace-list-isolate"},
        )
    logs = capsys.readouterr().out

    assert response.status_code == 200
    assert response.headers["X-Request-ID"] == "trace-list-isolate"
    body = response.json()
    assert body["total"] == 2
    assert body["pages"] == 1
    assert [item["run_id"] for item in body["items"]] == [
        "valid-1",
        "valid-2",
    ]
    text = response.text
    assert str(root) not in text
    assert str(tmp_path) not in text
    for name in (
        ".tmp-backtest-result-hidden",
        "dir-corrupt-missing",
        "dir-broken-manifest",
        "dir-unsupported",
        "dir-dup-a",
        "dir-dup-b",
        "dir-valid-new",
        "dir-valid-old",
    ):
        assert name not in text

    skip_lines = [line for line in logs.splitlines() if "跳过" in line]
    assert skip_lines
    assert all("[trace-list-isolate]" in line for line in skip_lines)
    assert all(str(root) not in line for line in skip_lines)
    joined = "\n".join(skip_lines)
    assert "dir-corrupt-missing" in joined
    assert "dir-broken-manifest" in joined
    assert "schema 版本 99" in joined
    assert "dup-run" in joined
    assert ".tmp-backtest-result-hidden" not in joined
    assert _snapshot_tree(root) == before


async def test_list_reads_old_v1_v2_packages_without_modification(
    source_package: Path,
    tmp_path: Path,
) -> None:
    root = tmp_path / "old-results"
    old_dirs: dict[int, Path] = {}
    for version in (1, 2):
        directory = _clone_package(
            source_package,
            root,
            f"dir-v{version}",
            run_id=f"old-v{version}",
            created_at=f"2024-0{version}-01T00:00:00+00:00",
        )
        _downgrade_package(directory, version)
        old_dirs[version] = directory
    before = _snapshot_tree(root)

    async with _api_client(root) as client:
        response = await client.get("/api/v1/backtests")

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 2
    items = body["items"]
    assert [item["run_id"] for item in items] == ["old-v2", "old-v1"]
    assert [item["schema_version"] for item in items] == [2, 1]
    for item in items:
        assert item["strategy"] == {"id": "smoke-long", "version": "1"}
        assert item["instrument_key"] == "600000.XSHG"
        assert item["requested_date_range"]["start_date"] == "2024-01-01"
        assert item["summary"]["initial_capital"] == "100000"
        assert item["summary"]["final_nav"]
    assert str(root) not in response.text
    assert _snapshot_tree(root) == before


# ------------------------------------------------------------------ 多条件筛选


async def test_list_filters_by_strategy_version_instrument_intersection(
    source_package: Path,
    tmp_path: Path,
) -> None:
    root = tmp_path / "filtered-results"
    entries = [
        ("run-a", "double-ma", "1", "600000.XSHG", "2024-01-01T00:00:00+00:00"),
        ("run-b", "double-ma", "2", "600000.XSHG", "2024-01-02T00:00:00+00:00"),
        ("run-c", "smoke-long", "1", "600000.XSHG", "2024-01-03T00:00:00+00:00"),
        ("run-d", "double-ma", "1", "rb2410.XSGE", "2024-01-04T00:00:00+00:00"),
        ("run-e", "smoke-long", "2", "rb2410.XSGE", "2024-01-05T00:00:00+00:00"),
    ]
    for index, (
        run_id,
        strategy_id,
        version,
        instrument_key,
        created_at,
    ) in enumerate(entries):
        _clone_variant(
            source_package,
            root,
            f"filter-dir-{index}",
            run_id=run_id,
            created_at=created_at,
            strategy_id=strategy_id,
            strategy_version=version,
            instrument_key=instrument_key,
        )
    before = _snapshot_tree(root)

    async with _api_client(root) as client:
        unfiltered = await client.get("/api/v1/backtests")
        by_strategy = await client.get(
            "/api/v1/backtests", params={"strategy_id": "double-ma"}
        )
        by_version = await client.get(
            "/api/v1/backtests", params={"strategy_version": "2"}
        )
        by_instrument = await client.get(
            "/api/v1/backtests", params={"instrument_key": "rb2410.XSGE"}
        )
        combined = await client.get(
            "/api/v1/backtests",
            params={
                "strategy_id": "double-ma",
                "strategy_version": "1",
                "instrument_key": "600000.XSHG",
            },
        )
        empty = await client.get(
            "/api/v1/backtests",
            params={
                "strategy_id": "double-ma",
                "instrument_key": "600000.XSGE",
            },
        )

    def _assert_ids(response: Any, expected: list[str]) -> dict[str, Any]:
        assert response.status_code == 200
        body = response.json()
        assert body["total"] == len(expected)
        assert [item["run_id"] for item in body["items"]] == expected
        return body

    _assert_ids(
        unfiltered,
        ["run-e", "run-d", "run-c", "run-b", "run-a"],
    )
    _assert_ids(by_strategy, ["run-d", "run-b", "run-a"])
    _assert_ids(by_version, ["run-e", "run-b"])
    _assert_ids(by_instrument, ["run-e", "run-d"])
    combined_body = _assert_ids(combined, ["run-a"])
    item = combined_body["items"][0]
    assert item["strategy"] == {"id": "double-ma", "version": "1"}
    assert item["instrument_key"] == "600000.XSHG"
    assert empty.status_code == 200
    assert empty.json() == {
        "items": [],
        "total": 0,
        "page": 1,
        "page_size": 20,
        "pages": 0,
    }
    assert str(root) not in combined.text
    assert str(tmp_path) not in combined.text
    assert _snapshot_tree(root) == before


async def test_list_created_at_filter_left_closed_right_open_and_timezones(
    source_package: Path,
    tmp_path: Path,
) -> None:
    root = tmp_path / "time-filtered-results"
    entries = [
        ("run-before", "2024-01-31T23:59:59.999999Z", "smoke-long"),
        ("run-start", "2024-02-01T08:00:00+08:00", "smoke-long"),
        ("run-between", "2024-02-01T12:00:00+08:00", "other-strategy"),
        ("run-end", "2024-02-02T08:00:00+08:00", "smoke-long"),
        ("run-after", "2024-02-02T00:00:00.000001Z", "smoke-long"),
    ]
    for index, (run_id, created_at, strategy_id) in enumerate(entries):
        _clone_variant(
            source_package,
            root,
            f"time-dir-{index}",
            run_id=run_id,
            created_at=created_at,
            strategy_id=strategy_id,
        )
    before = _snapshot_tree(root)
    utc_range = {
        "created_from": "2024-02-01T00:00:00Z",
        "created_to": "2024-02-02T00:00:00Z",
    }

    async with _api_client(root) as client:
        utc_response = await client.get("/api/v1/backtests", params=utc_range)
        offset_response = await client.get(
            "/api/v1/backtests",
            params={
                "created_from": "2024-02-01T08:00:00+08:00",
                "created_to": "2024-02-02T08:00:00+08:00",
            },
        )
        from_only = await client.get(
            "/api/v1/backtests",
            params={"created_from": "2024-02-01T00:00:00Z"},
        )
        to_only = await client.get(
            "/api/v1/backtests",
            params={"created_to": "2024-02-02T00:00:00Z"},
        )
        equal_bounds = await client.get(
            "/api/v1/backtests",
            params={
                "created_from": "2024-02-01T00:00:00Z",
                "created_to": "2024-02-01T00:00:00Z",
            },
        )
        combined_other = await client.get(
            "/api/v1/backtests",
            params={**utc_range, "strategy_id": "other-strategy"},
        )
        combined_smoke = await client.get(
            "/api/v1/backtests",
            params={**utc_range, "strategy_id": "smoke-long"},
        )

    for response in (utc_response, offset_response):
        assert response.status_code == 200
        body = response.json()
        assert body["total"] == 2
        assert body["pages"] == 1
        assert [item["run_id"] for item in body["items"]] == [
            "run-between",
            "run-start",
        ]
    start_item = offset_response.json()["items"][1]
    assert _parse_utc(start_item["created_at"]) == _parse_utc(
        "2024-02-01T00:00:00Z"
    )

    assert from_only.status_code == 200
    assert [item["run_id"] for item in from_only.json()["items"]] == [
        "run-after",
        "run-end",
        "run-between",
        "run-start",
    ]
    assert to_only.status_code == 200
    assert [item["run_id"] for item in to_only.json()["items"]] == [
        "run-between",
        "run-start",
        "run-before",
    ]
    assert equal_bounds.status_code == 200
    assert equal_bounds.json() == {
        "items": [],
        "total": 0,
        "page": 1,
        "page_size": 20,
        "pages": 0,
    }
    assert combined_other.status_code == 200
    assert [
        item["run_id"] for item in combined_other.json()["items"]
    ] == ["run-between"]
    assert combined_other.json()["total"] == 1
    assert combined_smoke.status_code == 200
    assert [
        item["run_id"] for item in combined_smoke.json()["items"]
    ] == ["run-start"]
    assert combined_smoke.json()["total"] == 1
    assert _snapshot_tree(root) == before


async def test_list_filtered_pagination_and_clearing_filters(
    source_package: Path,
    tmp_path: Path,
) -> None:
    root = tmp_path / "filtered-page-results"
    entries = [
        ("run-5", "2024-02-27T00:00:00Z", "double-ma", "600000.XSHG"),
        ("run-4", "2024-02-28T00:00:00Z", "double-ma", "600000.XSHG"),
        ("run-1", "2024-03-01T00:00:00Z", "double-ma", "600000.XSHG"),
        ("run-3", "2024-03-01T00:00:00Z", "double-ma", "600000.XSHG"),
        ("run-2", "2024-03-02T00:00:00Z", "double-ma", "600000.XSHG"),
        ("run-x", "2024-04-01T00:00:00Z", "other", "600000.XSHG"),
        ("run-y", "2024-04-02T00:00:00Z", "double-ma", "rb2410.XSGE"),
    ]
    for index, (run_id, created_at, strategy_id, instrument_key) in enumerate(
        entries
    ):
        _clone_variant(
            source_package,
            root,
            f"page-dir-{index}",
            run_id=run_id,
            created_at=created_at,
            strategy_id=strategy_id,
            strategy_version="1",
            instrument_key=instrument_key,
        )
    before = _snapshot_tree(root)
    filter_params = {
        "strategy_id": "double-ma",
        "strategy_version": "1",
        "instrument_key": "600000.XSHG",
    }
    expected_filtered = ["run-2", "run-1", "run-3", "run-4", "run-5"]
    expected_all = [
        "run-y",
        "run-x",
        "run-2",
        "run-1",
        "run-3",
        "run-4",
        "run-5",
    ]

    async with _api_client(root) as client:
        collected: list[str] = []
        for page in (1, 2, 3):
            response = await client.get(
                "/api/v1/backtests",
                params={**filter_params, "page": page, "page_size": 2},
            )
            assert response.status_code == 200
            body = response.json()
            assert body["total"] == 5
            assert body["page"] == page
            assert body["page_size"] == 2
            assert body["pages"] == 3
            collected.extend(item["run_id"] for item in body["items"])

        beyond = await client.get(
            "/api/v1/backtests",
            params={**filter_params, "page": 4, "page_size": 2},
        )
        unfiltered = await client.get(
            "/api/v1/backtests",
            params={"page": 1, "page_size": 20},
        )

    assert collected == expected_filtered
    assert beyond.status_code == 200
    beyond_body = beyond.json()
    assert beyond_body["items"] == []
    assert beyond_body["total"] == 5
    assert beyond_body["page"] == 4
    assert beyond_body["page_size"] == 2
    assert beyond_body["pages"] == 3
    assert unfiltered.status_code == 200
    unfiltered_body = unfiltered.json()
    assert unfiltered_body["total"] == 7
    assert [item["run_id"] for item in unfiltered_body["items"]] == expected_all
    assert _snapshot_tree(root) == before


@pytest.mark.parametrize(
    ("params", "request_id"),
    [
        ({"created_from": "not-a-time"}, "trace-filter-bad-from"),
        ({"created_to": "2024-13-01T00:00:00Z"}, "trace-filter-bad-to"),
        ({"created_from": "2024-02-01T00:00:00"}, "trace-filter-naive-from"),
        ({"created_to": "2024-02-01T00:00:00"}, "trace-filter-naive-to"),
        ({"created_from": "2024-02-01"}, "trace-filter-date-only"),
        (
            {
                "created_from": "2024-02-02T00:00:00Z",
                "created_to": "2024-02-01T00:00:00Z",
            },
            "trace-filter-reversed",
        ),
        (
            {
                "created_from": "2024-02-01T09:00:00+08:00",
                "created_to": "2024-02-01T00:00:00Z",
            },
            "trace-filter-reversed-offset",
        ),
        ({"strategy_id": ""}, "trace-filter-empty-strategy"),
        ({"instrument_key": ""}, "trace-filter-empty-instrument"),
    ],
)
async def test_list_invalid_filters_return_422(
    tmp_path: Path,
    params: dict[str, str],
    request_id: str,
) -> None:
    root = tmp_path / "invalid-filter-results"
    root.mkdir()
    async with _api_client(root) as client:
        response = await client.get(
            "/api/v1/backtests",
            params=params,
            headers={"X-Request-ID": request_id},
        )
    body = _assert_error(
        response,
        status_code=422,
        code="VALIDATION_ERROR",
        request_id=request_id,
    )
    assert body["error"]["details"]
    assert str(root) not in response.text


# ------------------------------------------------------------------ 配置接入


async def test_list_endpoint_uses_settings_backtest_result_root(
    source_package: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "configured-results"
    _clone_package(
        source_package,
        root,
        "configured-dir",
        run_id="configured-run",
        created_at="2024-01-01T00:00:00+00:00",
    )
    monkeypatch.setenv("BACKTEST_RESULT_ROOT", str(root))
    get_settings.cache_clear()
    try:
        application = create_app()
        transport = ASGITransport(app=application)
        async with AsyncClient(
            transport=transport,
            base_url="http://testserver",
        ) as client:
            response = await client.get("/api/v1/backtests")
    finally:
        get_settings.cache_clear()

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 1
    assert body["items"][0]["run_id"] == "configured-run"
    assert str(root) not in response.text
