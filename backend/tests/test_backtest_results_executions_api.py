"""回测结果执行事件账本 API 契约测试（issue #87）。

用真实发布出的结果包与隔离的临时结果根目录，通过 HTTP 接口验证：

- 按运行标识分页返回 ``executions.jsonl`` 执行事件账本，按 ``seq`` 升序，同一会话
  保留原始执行次序，跨页不重排，沿用统一 ``Page`` 契约；
- 覆盖开仓、平仓、保护性止损、调止损、跳过、过期、批次已结束与整批拒绝，保留
  序号、会话时刻、类型、原因、标的、批次及适用的价格、数量、费用和已实现盈亏；
- 非成交事件缺失值保持 ``null``，不补零、不构造成交，十进制保持原包精度；
- 空账本返回正常空页，并可区分未知运行与损坏结果；
- 非法分页、非法运行标识、根目录错误与损坏 / 重复 / 不支持版本等错误场景；
- 只读查询前后原包字节与修改时间不变，错误沿用统一结构与请求标识。
"""

from __future__ import annotations

import json
import shutil
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.deps import get_backtest_result_query_service
from app.cli import backtest as cli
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

EXECUTION_FIELDS = (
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
)

DAY1 = "2024-01-16T07:00:00+00:00"
DAY2 = "2024-01-17T07:00:00+00:00"
DAY3 = "2024-01-18T07:00:00+00:00"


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


def _assert_matches_published_row(
    item: dict[str, Any],
    record: dict[str, Any],
) -> None:
    assert set(item) == set(EXECUTION_FIELDS)
    assert _parse_utc(item["session_ts"]) == _parse_utc(record["session_ts"])
    for field in EXECUTION_FIELDS:
        if field == "session_ts":
            continue
        assert item[field] == record[field], field


def _execution_row(**overrides: Any) -> dict[str, Any]:
    record: dict[str, Any] = {
        "schema": "backtest.execution",
        "schema_version": 3,
        "seq": 1,
        "session_ts": DAY1,
        "kind": "open",
        "reason": None,
        "instrument_key": "600000.XSHG",
        "lot_id": 1,
        "price": "11.501",
        "qty": 1900,
        "fee": "0.57",
        "realized_pnl": None,
    }
    record.update(overrides)
    return record


def _sample_execution_records() -> list[dict[str, Any]]:
    return [
        _execution_row(
            seq=1,
            session_ts=DAY1,
            kind="open",
            reason=None,
            lot_id=1,
            price="11.501",
            qty=1900,
            fee="0.57",
            realized_pnl=None,
        ),
        _execution_row(
            seq=2,
            session_ts=DAY2,
            kind="close",
            reason="策略全量平仓",
            lot_id=1,
            price="11.7",
            qty=1900,
            fee="0.57",
            realized_pnl="0",
        ),
    ]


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


def _set_execution_count(directory: Path, count: int) -> None:
    manifest_path = directory / MANIFEST_FILENAME
    manifest = _read_json(manifest_path)
    manifest["artifacts"][EXECUTION_FILENAME]["record_count"] = count
    _write_json(manifest_path, manifest)


def _write_executions(directory: Path, records: list[dict[str, Any]]) -> None:
    _write_jsonl(directory / EXECUTION_FILENAME, records)
    _set_execution_count(directory, len(records))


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


# ------------------------------------------------------------------ 成功路径与分页


async def test_executions_returns_published_rows_in_order_across_pages_and_is_read_only(
    published_result: tuple[Path, Path, str],
) -> None:
    root, directory, run_id = published_result
    expected = _read_jsonl(directory / EXECUTION_FILENAME)
    assert [record["kind"] for record in expected] == ["open", "close"]
    before = _snapshot_tree(root)

    collected: list[dict[str, Any]] = []
    async with _api_client(root) as client:
        for page in (1, 2):
            response = await client.get(
                f"/api/v1/backtests/{run_id}/executions",
                params={"page": page, "page_size": 1},
                headers={"X-Request-ID": f"trace-executions-{page}"},
            )
            assert response.status_code == 200
            assert (
                response.headers["X-Request-ID"] == f"trace-executions-{page}"
            )
            body = response.json()
            assert set(body) == {
                "items",
                "total",
                "page",
                "page_size",
                "pages",
            }
            assert body["total"] == 2
            assert body["page"] == page
            assert body["page_size"] == 1
            assert body["pages"] == 2
            assert len(body["items"]) == 1
            collected.extend(body["items"])
            assert str(root) not in response.text
            assert str(directory) not in response.text
            assert directory.name not in response.text

        beyond = await client.get(
            f"/api/v1/backtests/{run_id}/executions",
            params={"page": 99, "page_size": 1},
            headers={"X-Request-ID": "trace-executions-beyond"},
        )

    assert beyond.status_code == 200
    assert beyond.json() == {
        "items": [],
        "total": 2,
        "page": 99,
        "page_size": 1,
        "pages": 2,
    }
    assert len(collected) == 2
    assert [item["seq"] for item in collected] == [1, 2]
    for item, record in zip(collected, expected, strict=True):
        _assert_matches_published_row(item, record)
    # 成交事件保留原包字段，非适用字段保持 null。
    assert collected[0]["kind"] == "open"
    assert collected[0]["reason"] is None
    assert collected[0]["instrument_key"] == "600000.XSHG"
    assert collected[0]["lot_id"] == 1
    assert collected[0]["qty"] > 0
    assert collected[0]["price"] == expected[0]["price"]
    assert collected[0]["fee"] == expected[0]["fee"]
    assert collected[0]["realized_pnl"] is None
    assert collected[1]["kind"] == "close"
    assert collected[1]["reason"] == "策略全量平仓"
    assert collected[1]["lot_id"] == collected[0]["lot_id"]
    assert collected[1]["realized_pnl"] == expected[1]["realized_pnl"]
    assert _snapshot_tree(root) == before


async def test_executions_preserves_same_session_order_all_kinds_and_nulls_across_pages(
    published_result: tuple[Path, Path, str],
    tmp_path: Path,
) -> None:
    _, source, run_id = published_result
    root = tmp_path / "executions-multi"
    directory = _copy_package(source, root, source.name)
    records = [
        _execution_row(
            seq=1,
            session_ts=DAY1,
            kind="stop_update",
            reason="止损收紧",
            instrument_key="600000.XSHG",
            lot_id=1,
            price="11.2",
            qty=None,
            fee=None,
            realized_pnl=None,
        ),
        _execution_row(
            seq=2,
            session_ts=DAY1,
            kind="skipped",
            reason="未知批次",
            instrument_key=None,
            lot_id=9,
            price=None,
            qty=None,
            fee=None,
            realized_pnl=None,
        ),
        _execution_row(
            seq=3,
            session_ts=DAY1,
            kind="open",
            reason=None,
            instrument_key="600000.XSHG",
            lot_id=2,
            price="11.501",
            qty=1900,
            fee="0.57",
            realized_pnl=None,
        ),
        _execution_row(
            seq=4,
            session_ts=DAY2,
            kind="expired",
            reason="下一根不可买入，开仓意图过期",
            instrument_key="600000.XSHG",
            lot_id=None,
            price=None,
            qty=None,
            fee=None,
            realized_pnl=None,
        ),
        _execution_row(
            seq=5,
            session_ts=DAY2,
            kind="rejected",
            reason="整批拒绝：开仓止损价必须为正数",
            instrument_key="600000.XSHG",
            lot_id=None,
            price=None,
            qty=None,
            fee=None,
            realized_pnl=None,
        ),
        _execution_row(
            seq=6,
            session_ts=DAY3,
            kind="stop_loss",
            reason="开盘跳空触发保护性止损",
            instrument_key="600000.XSHG",
            lot_id=2,
            price="10.5",
            qty=1900,
            fee="0.57",
            realized_pnl="-1900.57",
        ),
        _execution_row(
            seq=7,
            session_ts=DAY3,
            kind="ended",
            reason="批次已结束",
            instrument_key=None,
            lot_id=2,
            price=None,
            qty=None,
            fee=None,
            realized_pnl=None,
        ),
        _execution_row(
            seq=8,
            session_ts=DAY3,
            kind="close",
            reason="策略全量平仓",
            instrument_key="600000.XSHG",
            lot_id=1,
            price="11.7",
            qty=400,
            fee="0.12",
            realized_pnl="0",
        ),
    ]
    _write_executions(directory, records)
    before = _snapshot_tree(root)

    collected: list[dict[str, Any]] = []
    async with _api_client(root) as client:
        for page, expected_length in ((1, 2), (2, 2), (3, 2), (4, 2)):
            response = await client.get(
                f"/api/v1/backtests/{run_id}/executions",
                params={"page": page, "page_size": 2},
                headers={"X-Request-ID": f"trace-executions-multi-{page}"},
            )
            assert response.status_code == 200
            body = response.json()
            assert body["total"] == 8
            assert body["pages"] == 4
            assert len(body["items"]) == expected_length
            collected.extend(body["items"])

    assert [item["seq"] for item in collected] == list(range(1, 9))
    assert [item["kind"] for item in collected] == [
        "stop_update",
        "skipped",
        "open",
        "expired",
        "rejected",
        "stop_loss",
        "ended",
        "close",
    ]
    for item, record in zip(collected, records, strict=True):
        _assert_matches_published_row(item, record)
    # 同一会话多个事件跨页仍按原执行次序返回。
    assert _parse_utc(collected[0]["session_ts"]) == _parse_utc(DAY1)
    assert _parse_utc(collected[1]["session_ts"]) == _parse_utc(DAY1)
    assert _parse_utc(collected[2]["session_ts"]) == _parse_utc(DAY1)
    # 非成交事件缺失的成交字段保持 null，不补零、不构造成交。
    for index in (0, 1, 3, 4, 6):
        item = collected[index]
        assert item["qty"] is None
        assert item["fee"] is None
        assert item["realized_pnl"] is None
    for index in (1, 3, 4, 6):
        assert collected[index]["price"] is None
    assert collected[0]["price"] == "11.2"
    assert collected[1]["reason"] == "未知批次"
    assert collected[4]["reason"].startswith("整批拒绝：")
    # 真实零值保持 "0"，不被当成缺失。
    assert collected[7]["realized_pnl"] == "0"
    assert _snapshot_tree(root) == before


# ------------------------------------------------------------------ 空账本与只读


async def test_executions_empty_returns_empty_page_and_distinguishes_unknown_run(
    published_result: tuple[Path, Path, str],
    tmp_path: Path,
) -> None:
    _, source, run_id = published_result
    root = tmp_path / "executions-empty"
    directory = _copy_package(source, root, source.name)
    _write_executions(directory, [])
    before = _snapshot_tree(root)

    async with _api_client(root) as client:
        empty = await client.get(
            f"/api/v1/backtests/{run_id}/executions",
            headers={"X-Request-ID": "trace-executions-empty"},
        )
        detail = await client.get(
            f"/api/v1/backtests/{run_id}",
            headers={"X-Request-ID": "trace-executions-empty-detail"},
        )
        unknown = await client.get(
            "/api/v1/backtests/no-such-run/executions",
            headers={"X-Request-ID": "trace-executions-unknown"},
        )

    assert empty.status_code == 200
    assert empty.json() == {
        "items": [],
        "total": 0,
        "page": 1,
        "page_size": 20,
        "pages": 0,
    }
    assert detail.status_code == 200
    assert detail.json()["run_id"] == run_id
    _assert_error(
        unknown,
        status_code=404,
        code=BACKTEST_RESULT_NOT_FOUND,
        request_id="trace-executions-unknown",
    )
    assert _snapshot_tree(root) == before


@pytest.mark.parametrize("old_version", [1, 2])
async def test_executions_reads_old_packages_without_modification(
    published_result: tuple[Path, Path, str],
    tmp_path: Path,
    old_version: int,
) -> None:
    _, source, run_id = published_result
    root = tmp_path / f"executions-v{old_version}"
    directory = _copy_package(source, root, source.name)
    _downgrade_package(directory, old_version)
    expected = _read_jsonl(directory / EXECUTION_FILENAME)
    before = _snapshot_tree(root)

    async with _api_client(root) as client:
        response = await client.get(
            f"/api/v1/backtests/{run_id}/executions",
            params={"page": 1, "page_size": 100},
        )

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == len(expected) == 2
    for item, record in zip(body["items"], expected, strict=True):
        _assert_matches_published_row(item, record)
    assert _snapshot_tree(root) == before


# ------------------------------------------------------------------ 错误与边界


@pytest.mark.parametrize(
    "params",
    [
        {"page": 0},
        {"page": -1},
        {"page": "abc"},
        {"page_size": 0},
        {"page_size": 101},
        {"page_size": "abc"},
        {"page": 1, "page_size": 0},
    ],
)
async def test_executions_invalid_pagination_returns_422_with_request_id(
    published_result: tuple[Path, Path, str],
    params: dict[str, Any],
) -> None:
    root, _, run_id = published_result
    async with _api_client(root) as client:
        response = await client.get(
            f"/api/v1/backtests/{run_id}/executions",
            params=params,
            headers={"X-Request-ID": "trace-executions-pagination"},
        )

    body = _assert_error(
        response,
        status_code=422,
        code="VALIDATION_ERROR",
        request_id="trace-executions-pagination",
    )
    assert str(root) not in response.text
    assert isinstance(body["error"]["details"], list)


async def test_executions_unknown_run_and_path_like_identifiers_return_404(
    published_result: tuple[Path, Path, str],
) -> None:
    root, directory, _ = published_result
    async with _api_client(root) as client:
        unknown = await client.get(
            "/api/v1/backtests/no-such-run/executions",
            headers={"X-Request-ID": "trace-executions-unknown"},
        )
        dot = await client.get(
            "/api/v1/backtests/%2E%2E/executions",
            headers={"X-Request-ID": "trace-executions-dot"},
        )
        absolute = await client.get(
            f"/api/v1/backtests/{quote(str(directory), safe='')}/executions",
            headers={"X-Request-ID": "trace-executions-absolute"},
        )

    for response, request_id in (
        (unknown, "trace-executions-unknown"),
        (dot, "trace-executions-dot"),
    ):
        _assert_error(
            response,
            status_code=404,
            code=BACKTEST_RESULT_NOT_FOUND,
            request_id=request_id,
        )
    assert absolute.status_code == 404
    assert absolute.headers["X-Request-ID"] == "trace-executions-absolute"
    assert absolute.json()["request_id"] == "trace-executions-absolute"
    for response in (unknown, dot, absolute):
        assert str(root) not in response.text
        assert str(directory) not in response.text


async def test_executions_root_unconfigured_or_unavailable_returns_503(
    tmp_path: Path,
) -> None:
    async with _api_client(None) as client:
        unconfigured = await client.get(
            "/api/v1/backtests/any-run/executions",
            headers={"X-Request-ID": "trace-executions-root-unconfigured"},
        )
    _assert_error(
        unconfigured,
        status_code=503,
        code=BACKTEST_RESULT_ROOT_NOT_CONFIGURED,
        request_id="trace-executions-root-unconfigured",
    )
    assert "BACKTEST_RESULT_ROOT" in unconfigured.json()["error"]["message"]

    missing = tmp_path / "missing-results"
    async with _api_client(missing) as client:
        unavailable = await client.get(
            "/api/v1/backtests/any-run/executions",
            headers={"X-Request-ID": "trace-executions-root-missing"},
        )
    _assert_error(
        unavailable,
        status_code=503,
        code=BACKTEST_RESULT_ROOT_UNAVAILABLE,
        request_id="trace-executions-root-missing",
    )
    assert str(missing) not in unavailable.text


async def test_executions_duplicate_corrupt_and_unsupported_packages_return_distinct_409(
    published_result: tuple[Path, Path, str],
    tmp_path: Path,
) -> None:
    _, source, run_id = published_result

    duplicate_root = tmp_path / "executions-duplicate"
    _copy_package(source, duplicate_root, "first-copy")
    _copy_package(source, duplicate_root, "second-copy")
    async with _api_client(duplicate_root) as client:
        duplicate = await client.get(
            f"/api/v1/backtests/{run_id}/executions",
            headers={"X-Request-ID": "trace-executions-duplicate"},
        )
    duplicate_body = _assert_error(
        duplicate,
        status_code=409,
        code=BACKTEST_RESULT_DUPLICATE,
        request_id="trace-executions-duplicate",
    )
    assert duplicate_body["error"]["details"] == {"candidate_count": 2}
    assert str(duplicate_root) not in duplicate.text

    corrupt_root = tmp_path / "executions-corrupt"
    corrupt_dir = _copy_package(source, corrupt_root, "corrupt-copy")
    rows = _read_jsonl(corrupt_dir / EXECUTION_FILENAME)
    rows[1].pop("session_ts")
    _write_jsonl(corrupt_dir / EXECUTION_FILENAME, rows)
    async with _api_client(corrupt_root) as client:
        corrupt = await client.get(
            f"/api/v1/backtests/{run_id}/executions",
            headers={"X-Request-ID": "trace-executions-corrupt"},
        )
    corrupt_body = _assert_error(
        corrupt,
        status_code=409,
        code=BACKTEST_RESULT_CORRUPT,
        request_id="trace-executions-corrupt",
    )
    assert "session_ts" in corrupt_body["error"]["message"]
    assert str(corrupt_root) not in corrupt.text
    assert str(corrupt_dir) not in corrupt.text

    unsupported_root = tmp_path / "executions-unsupported"
    unsupported_dir = _copy_package(
        source, unsupported_root, "unsupported-copy"
    )
    manifest_path = unsupported_dir / MANIFEST_FILENAME
    manifest = _read_json(manifest_path)
    manifest["schema_version"] = 99
    _write_json(manifest_path, manifest)
    async with _api_client(unsupported_root) as client:
        unsupported = await client.get(
            f"/api/v1/backtests/{run_id}/executions",
            headers={"X-Request-ID": "trace-executions-unsupported"},
        )
    unsupported_body = _assert_error(
        unsupported,
        status_code=409,
        code=BACKTEST_RESULT_SCHEMA_UNSUPPORTED,
        request_id="trace-executions-unsupported",
    )
    assert unsupported_body["error"]["details"]["schema_version"] == 99
    assert str(unsupported_root) not in unsupported.text
    assert str(unsupported_dir) not in unsupported.text


def _mutate_missing_kind(rows: list[dict[str, Any]]) -> None:
    rows[0].pop("kind")


def _mutate_missing_session_ts(rows: list[dict[str, Any]]) -> None:
    rows[0].pop("session_ts")


def _mutate_invalid_decimal(rows: list[dict[str, Any]]) -> None:
    rows[0]["price"] = "abc"


def _mutate_non_finite_decimal(rows: list[dict[str, Any]]) -> None:
    rows[0]["fee"] = "NaN"


def _mutate_invalid_realized_pnl(rows: list[dict[str, Any]]) -> None:
    rows[1]["realized_pnl"] = "abc"


def _mutate_non_positive_qty(rows: list[dict[str, Any]]) -> None:
    rows[0]["qty"] = 0


def _mutate_bool_qty(rows: list[dict[str, Any]]) -> None:
    rows[0]["qty"] = True


def _mutate_invalid_lot_id(rows: list[dict[str, Any]]) -> None:
    rows[0]["lot_id"] = 0


def _mutate_bool_lot_id(rows: list[dict[str, Any]]) -> None:
    rows[0]["lot_id"] = True


def _mutate_invalid_seq(rows: list[dict[str, Any]]) -> None:
    rows[0]["seq"] = 0


def _mutate_bool_seq(rows: list[dict[str, Any]]) -> None:
    rows[0]["seq"] = True


def _mutate_descending_seq(rows: list[dict[str, Any]]) -> None:
    rows[0], rows[1] = rows[1], rows[0]


def _mutate_naive_session_ts(rows: list[dict[str, Any]]) -> None:
    rows[0]["session_ts"] = "2024-01-16T07:00:00"


def _mutate_descending_sessions(rows: list[dict[str, Any]]) -> None:
    rows[1]["session_ts"] = "2024-01-15T07:00:00+00:00"


def _mutate_unknown_kind(rows: list[dict[str, Any]]) -> None:
    rows[0]["kind"] = "cancel"


def _mutate_empty_reason(rows: list[dict[str, Any]]) -> None:
    rows[0]["reason"] = ""


def _mutate_non_string_reason(rows: list[dict[str, Any]]) -> None:
    rows[0]["reason"] = 123


def _mutate_empty_instrument_key(rows: list[dict[str, Any]]) -> None:
    rows[0]["instrument_key"] = ""


def _mutate_non_string_instrument_key(rows: list[dict[str, Any]]) -> None:
    rows[0]["instrument_key"] = 123


@pytest.mark.parametrize(
    ("mutate", "expected_fragment"),
    [
        (_mutate_missing_kind, "kind"),
        (_mutate_missing_session_ts, "session_ts"),
        (_mutate_invalid_decimal, "price"),
        (_mutate_non_finite_decimal, "fee"),
        (_mutate_invalid_realized_pnl, "realized_pnl"),
        (_mutate_non_positive_qty, "qty"),
        (_mutate_bool_qty, "qty"),
        (_mutate_invalid_lot_id, "lot_id"),
        (_mutate_bool_lot_id, "lot_id"),
        (_mutate_invalid_seq, "seq"),
        (_mutate_bool_seq, "seq"),
        (_mutate_descending_seq, "seq"),
        (_mutate_naive_session_ts, "session_ts"),
        (_mutate_descending_sessions, "session_ts"),
        (_mutate_unknown_kind, "kind"),
        (_mutate_empty_reason, "reason"),
        (_mutate_non_string_reason, "reason"),
        (_mutate_empty_instrument_key, "instrument_key"),
        (_mutate_non_string_instrument_key, "instrument_key"),
    ],
    ids=[
        "missing-kind",
        "missing-session-ts",
        "invalid-decimal",
        "non-finite-decimal",
        "invalid-realized-pnl",
        "non-positive-qty",
        "bool-qty",
        "invalid-lot-id",
        "bool-lot-id",
        "invalid-seq",
        "bool-seq",
        "descending-seq",
        "naive-session-ts",
        "descending-sessions",
        "unknown-kind",
        "empty-reason",
        "non-string-reason",
        "empty-instrument-key",
        "non-string-instrument-key",
    ],
)
async def test_executions_rejects_corrupt_rows_with_409(
    published_result: tuple[Path, Path, str],
    tmp_path: Path,
    mutate: Callable[[list[dict[str, Any]]], None],
    expected_fragment: str,
) -> None:
    _, source, run_id = published_result
    root = tmp_path / f"executions-corrupt-{expected_fragment}"
    directory = _copy_package(source, root, source.name)
    rows = _sample_execution_records()
    mutate(rows)
    _write_executions(directory, rows)
    before = _snapshot_tree(root)

    async with _api_client(root) as client:
        response = await client.get(
            f"/api/v1/backtests/{run_id}/executions",
            headers={"X-Request-ID": "trace-executions-bad-row"},
        )

    body = _assert_error(
        response,
        status_code=409,
        code=BACKTEST_RESULT_CORRUPT,
        request_id="trace-executions-bad-row",
    )
    assert expected_fragment in body["error"]["message"]
    assert str(root) not in response.text
    assert str(directory) not in response.text
    assert _snapshot_tree(root) == before
