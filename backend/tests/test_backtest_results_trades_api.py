"""回测结果平仓交易明细 API 契约测试（issue #88）。

用真实发布出的结果包与隔离的临时结果根目录，通过 HTTP 接口验证：

- 按运行标识分页返回 ``trades.jsonl`` 平仓交易明细，保持原始平仓顺序，沿用统一
  ``Page`` 契约；同一批次多次部分平仓逐笔返回、不合并，也不把开仓计作平仓；
- 返回原记录的批次、标的、方向、入场与出场时刻及价格、数量、分摊开仓费、平仓费、
  已实现净盈亏、结果分类（``WIN`` / ``LOSS`` / ``BREAKEVEN``）与持仓交易会话数 /
  自然日数；十进制保持原包精度，不重新分摊费用；
- 空交易（未平仓或无交易）返回正常空页，明细总数与结果包记录数一致，并可区分
  未知运行与损坏结果；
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

TRADE_FIELDS = (
    "lot_id",
    "instrument_key",
    "direction",
    "entry_time",
    "entry_price",
    "exit_time",
    "exit_price",
    "qty",
    "allocated_open_fee",
    "close_fee",
    "realized_pnl",
    "outcome",
    "holding_sessions",
    "holding_calendar_days",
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
    assert set(item) == set(TRADE_FIELDS)
    assert _parse_utc(item["entry_time"]) == _parse_utc(record["entry_time"])
    assert _parse_utc(item["exit_time"]) == _parse_utc(record["exit_time"])
    for field in TRADE_FIELDS:
        if field in ("entry_time", "exit_time"):
            continue
        assert item[field] == record[field], field


def _trade_row(**overrides: Any) -> dict[str, Any]:
    record: dict[str, Any] = {
        "schema": "backtest.trade",
        "schema_version": 3,
        "lot_id": 1,
        "instrument_key": "600000.XSHG",
        "direction": "LONG",
        "entry_time": DAY1,
        "entry_price": "11.501",
        "exit_time": DAY2,
        "exit_price": "11.7",
        "qty": 400,
        "allocated_open_fee": "0.171",
        "close_fee": "0.12",
        "realized_pnl": "0",
        "outcome": "BREAKEVEN",
        "holding_sessions": 1,
        "holding_calendar_days": 1,
    }
    record.update(overrides)
    return record


def _sample_trade_records() -> list[dict[str, Any]]:
    return [
        _trade_row(
            lot_id=1,
            entry_time=DAY1,
            exit_time=DAY2,
            qty=400,
            exit_price="11.7",
            allocated_open_fee="0.171",
            close_fee="0.12",
            realized_pnl="0",
            outcome="BREAKEVEN",
            holding_sessions=1,
            holding_calendar_days=1,
        ),
        _trade_row(
            lot_id=1,
            entry_time=DAY1,
            exit_time=DAY3,
            qty=600,
            exit_price="12.345",
            allocated_open_fee="0.2565",
            close_fee="0.18",
            realized_pnl="334.63",
            outcome="WIN",
            holding_sessions=2,
            holding_calendar_days=2,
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


def _set_trade_count(directory: Path, count: int) -> None:
    manifest_path = directory / MANIFEST_FILENAME
    manifest = _read_json(manifest_path)
    manifest["artifacts"][TRADE_FILENAME]["record_count"] = count
    _write_json(manifest_path, manifest)


def _write_trades(directory: Path, records: list[dict[str, Any]]) -> None:
    _write_jsonl(directory / TRADE_FILENAME, records)
    _set_trade_count(directory, len(records))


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


async def test_trades_returns_published_rows_in_order_across_pages_and_is_read_only(
    published_result: tuple[Path, Path, str],
) -> None:
    root, directory, run_id = published_result
    expected = _read_jsonl(directory / TRADE_FILENAME)
    assert len(expected) == 1
    before = _snapshot_tree(root)

    collected: list[dict[str, Any]] = []
    async with _api_client(root) as client:
        total_pages = len(expected)
        for page in range(1, total_pages + 1):
            response = await client.get(
                f"/api/v1/backtests/{run_id}/trades",
                params={"page": page, "page_size": 1},
                headers={"X-Request-ID": f"trace-trades-{page}"},
            )
            assert response.status_code == 200
            assert (
                response.headers["X-Request-ID"] == f"trace-trades-{page}"
            )
            body = response.json()
            assert set(body) == {
                "items",
                "total",
                "page",
                "page_size",
                "pages",
            }
            assert body["total"] == len(expected)
            assert body["page"] == page
            assert body["page_size"] == 1
            assert body["pages"] == total_pages
            assert len(body["items"]) == 1
            collected.extend(body["items"])
            assert str(root) not in response.text
            assert str(directory) not in response.text
            assert directory.name not in response.text

        beyond = await client.get(
            f"/api/v1/backtests/{run_id}/trades",
            params={"page": total_pages + 1, "page_size": 1},
            headers={"X-Request-ID": "trace-trades-beyond"},
        )

    assert beyond.status_code == 200
    assert beyond.json() == {
        "items": [],
        "total": len(expected),
        "page": total_pages + 1,
        "page_size": 1,
        "pages": total_pages,
    }
    assert len(collected) == len(expected)
    for item, record in zip(collected, expected, strict=True):
        _assert_matches_published_row(item, record)
    # 原包字段、结果编码、费用与持仓跨度原样返回。
    assert collected[0]["lot_id"] == expected[0]["lot_id"]
    assert collected[0]["direction"] == expected[0]["direction"]
    assert collected[0]["outcome"] in {"WIN", "LOSS", "BREAKEVEN"}
    assert collected[0]["entry_price"] == expected[0]["entry_price"]
    assert collected[0]["exit_price"] == expected[0]["exit_price"]
    assert collected[0]["allocated_open_fee"] == expected[0][
        "allocated_open_fee"
    ]
    assert collected[0]["close_fee"] == expected[0]["close_fee"]
    assert collected[0]["realized_pnl"] == expected[0]["realized_pnl"]
    assert _snapshot_tree(root) == before


async def test_trades_preserves_partial_closes_order_outcomes_and_span_across_pages(
    published_result: tuple[Path, Path, str],
    tmp_path: Path,
) -> None:
    _, source, run_id = published_result
    root = tmp_path / "trades-multi"
    directory = _copy_package(source, root, source.name)
    records = [
        _trade_row(
            lot_id=1,
            instrument_key="600000.XSHG",
            direction="LONG",
            entry_time=DAY1,
            entry_price="11.501",
            exit_time=DAY2,
            exit_price="11.7",
            qty=400,
            allocated_open_fee="0.171",
            close_fee="0.12",
            realized_pnl="0",
            outcome="BREAKEVEN",
            holding_sessions=1,
            holding_calendar_days=1,
        ),
        _trade_row(
            lot_id=1,
            instrument_key="600000.XSHG",
            direction="LONG",
            entry_time=DAY1,
            entry_price="11.501",
            exit_time=DAY2,
            exit_price="11.6",
            qty=600,
            allocated_open_fee="0.2565",
            close_fee="0.18",
            realized_pnl="-0.12",
            outcome="LOSS",
            holding_sessions=1,
            holding_calendar_days=1,
        ),
        _trade_row(
            lot_id=1,
            instrument_key="600000.XSHG",
            direction="LONG",
            entry_time=DAY1,
            entry_price="11.501",
            exit_time=DAY3,
            exit_price="12.345",
            qty=900,
            allocated_open_fee="0.38475",
            close_fee="0.27",
            realized_pnl="334.63",
            outcome="WIN",
            holding_sessions=2,
            holding_calendar_days=2,
        ),
        _trade_row(
            lot_id=2,
            instrument_key="600000.XSHG",
            direction="SHORT",
            entry_time=DAY1,
            entry_price="11.9",
            exit_time=DAY3,
            exit_price="11.8",
            qty=500,
            allocated_open_fee="0.15",
            close_fee="0.15",
            realized_pnl="49.7",
            outcome="WIN",
            holding_sessions=2,
            holding_calendar_days=2,
        ),
    ]
    _write_trades(directory, records)
    before = _snapshot_tree(root)

    collected: list[dict[str, Any]] = []
    async with _api_client(root) as client:
        for page in (1, 2):
            response = await client.get(
                f"/api/v1/backtests/{run_id}/trades",
                params={"page": page, "page_size": 2},
                headers={"X-Request-ID": f"trace-trades-multi-{page}"},
            )
            assert response.status_code == 200
            body = response.json()
            assert body["total"] == 4
            assert body["pages"] == 2
            assert len(body["items"]) == 2
            collected.extend(body["items"])

    assert len(collected) == 4
    for item, record in zip(collected, records, strict=True):
        _assert_matches_published_row(item, record)
    # 同一批次多次部分平仓逐笔返回、不合并，并保持原始平仓顺序。
    assert [item["lot_id"] for item in collected] == [1, 1, 1, 2]
    assert [item["qty"] for item in collected] == [400, 600, 900, 500]
    assert _parse_utc(collected[0]["exit_time"]) == _parse_utc(
        collected[1]["exit_time"]
    )
    assert _parse_utc(collected[2]["exit_time"]) == _parse_utc(DAY3)
    assert _parse_utc(collected[3]["exit_time"]) == _parse_utc(DAY3)
    # 保本、亏损、盈利分类与真实零值原样保留，费用不重新分摊。
    assert [item["outcome"] for item in collected] == [
        "BREAKEVEN",
        "LOSS",
        "WIN",
        "WIN",
    ]
    assert collected[0]["realized_pnl"] == "0"
    assert collected[1]["realized_pnl"] == "-0.12"
    assert collected[0]["allocated_open_fee"] == "0.171"
    assert collected[0]["close_fee"] == "0.12"
    assert collected[2]["exit_price"] == "12.345"
    # 持仓交易会话数与自然日数同时保留，方向包含多空。
    assert [item["holding_sessions"] for item in collected] == [1, 1, 2, 2]
    assert [item["holding_calendar_days"] for item in collected] == [1, 1, 2, 2]
    assert collected[3]["direction"] == "SHORT"
    assert _snapshot_tree(root) == before


# ------------------------------------------------------------------ 空交易与只读


async def test_trades_empty_returns_empty_page_and_distinguishes_unknown_run(
    published_result: tuple[Path, Path, str],
    tmp_path: Path,
) -> None:
    _, source, run_id = published_result
    root = tmp_path / "trades-empty"
    directory = _copy_package(source, root, source.name)
    _write_trades(directory, [])
    before = _snapshot_tree(root)

    async with _api_client(root) as client:
        empty = await client.get(
            f"/api/v1/backtests/{run_id}/trades",
            headers={"X-Request-ID": "trace-trades-empty"},
        )
        detail = await client.get(
            f"/api/v1/backtests/{run_id}",
            headers={"X-Request-ID": "trace-trades-empty-detail"},
        )
        unknown = await client.get(
            "/api/v1/backtests/no-such-run/trades",
            headers={"X-Request-ID": "trace-trades-unknown"},
        )

    assert empty.status_code == 200
    assert empty.json() == {
        "items": [],
        "total": 0,
        "page": 1,
        "page_size": 20,
        "pages": 0,
    }
    # 未平仓 / 无交易是合法空页，不是损坏：同一结果包详情仍可查询。
    assert detail.status_code == 200
    assert detail.json()["run_id"] == run_id
    _assert_error(
        unknown,
        status_code=404,
        code=BACKTEST_RESULT_NOT_FOUND,
        request_id="trace-trades-unknown",
    )
    assert _snapshot_tree(root) == before


@pytest.mark.parametrize("old_version", [1, 2])
async def test_trades_reads_old_packages_without_modification(
    published_result: tuple[Path, Path, str],
    tmp_path: Path,
    old_version: int,
) -> None:
    _, source, run_id = published_result
    root = tmp_path / f"trades-v{old_version}"
    directory = _copy_package(source, root, source.name)
    _downgrade_package(directory, old_version)
    expected = _read_jsonl(directory / TRADE_FILENAME)
    before = _snapshot_tree(root)

    async with _api_client(root) as client:
        response = await client.get(
            f"/api/v1/backtests/{run_id}/trades",
            params={"page": 1, "page_size": 100},
        )

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == len(expected) == 1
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
async def test_trades_invalid_pagination_returns_422_with_request_id(
    published_result: tuple[Path, Path, str],
    params: dict[str, Any],
) -> None:
    root, _, run_id = published_result
    async with _api_client(root) as client:
        response = await client.get(
            f"/api/v1/backtests/{run_id}/trades",
            params=params,
            headers={"X-Request-ID": "trace-trades-pagination"},
        )

    body = _assert_error(
        response,
        status_code=422,
        code="VALIDATION_ERROR",
        request_id="trace-trades-pagination",
    )
    assert str(root) not in response.text
    assert isinstance(body["error"]["details"], list)


async def test_trades_unknown_run_and_path_like_identifiers_return_404(
    published_result: tuple[Path, Path, str],
) -> None:
    root, directory, _ = published_result
    async with _api_client(root) as client:
        unknown = await client.get(
            "/api/v1/backtests/no-such-run/trades",
            headers={"X-Request-ID": "trace-trades-unknown"},
        )
        dot = await client.get(
            "/api/v1/backtests/%2E%2E/trades",
            headers={"X-Request-ID": "trace-trades-dot"},
        )
        absolute = await client.get(
            f"/api/v1/backtests/{quote(str(directory), safe='')}/trades",
            headers={"X-Request-ID": "trace-trades-absolute"},
        )

    for response, request_id in (
        (unknown, "trace-trades-unknown"),
        (dot, "trace-trades-dot"),
    ):
        _assert_error(
            response,
            status_code=404,
            code=BACKTEST_RESULT_NOT_FOUND,
            request_id=request_id,
        )
    assert absolute.status_code == 404
    assert absolute.headers["X-Request-ID"] == "trace-trades-absolute"
    assert absolute.json()["request_id"] == "trace-trades-absolute"
    for response in (unknown, dot, absolute):
        assert str(root) not in response.text
        assert str(directory) not in response.text


async def test_trades_root_unconfigured_or_unavailable_returns_503(
    tmp_path: Path,
) -> None:
    async with _api_client(None) as client:
        unconfigured = await client.get(
            "/api/v1/backtests/any-run/trades",
            headers={"X-Request-ID": "trace-trades-root-unconfigured"},
        )
    _assert_error(
        unconfigured,
        status_code=503,
        code=BACKTEST_RESULT_ROOT_NOT_CONFIGURED,
        request_id="trace-trades-root-unconfigured",
    )
    assert "BACKTEST_RESULT_ROOT" in unconfigured.json()["error"]["message"]

    missing = tmp_path / "missing-results"
    async with _api_client(missing) as client:
        unavailable = await client.get(
            "/api/v1/backtests/any-run/trades",
            headers={"X-Request-ID": "trace-trades-root-missing"},
        )
    _assert_error(
        unavailable,
        status_code=503,
        code=BACKTEST_RESULT_ROOT_UNAVAILABLE,
        request_id="trace-trades-root-missing",
    )
    assert str(missing) not in unavailable.text


async def test_trades_duplicate_corrupt_and_unsupported_packages_return_distinct_409(
    published_result: tuple[Path, Path, str],
    tmp_path: Path,
) -> None:
    _, source, run_id = published_result

    duplicate_root = tmp_path / "trades-duplicate"
    _copy_package(source, duplicate_root, "first-copy")
    _copy_package(source, duplicate_root, "second-copy")
    async with _api_client(duplicate_root) as client:
        duplicate = await client.get(
            f"/api/v1/backtests/{run_id}/trades",
            headers={"X-Request-ID": "trace-trades-duplicate"},
        )
    duplicate_body = _assert_error(
        duplicate,
        status_code=409,
        code=BACKTEST_RESULT_DUPLICATE,
        request_id="trace-trades-duplicate",
    )
    assert duplicate_body["error"]["details"] == {"candidate_count": 2}
    assert str(duplicate_root) not in duplicate.text

    corrupt_root = tmp_path / "trades-corrupt"
    corrupt_dir = _copy_package(source, corrupt_root, "corrupt-copy")
    rows = _read_jsonl(corrupt_dir / TRADE_FILENAME)
    rows[0].pop("exit_time")
    _write_jsonl(corrupt_dir / TRADE_FILENAME, rows)
    async with _api_client(corrupt_root) as client:
        corrupt = await client.get(
            f"/api/v1/backtests/{run_id}/trades",
            headers={"X-Request-ID": "trace-trades-corrupt"},
        )
    corrupt_body = _assert_error(
        corrupt,
        status_code=409,
        code=BACKTEST_RESULT_CORRUPT,
        request_id="trace-trades-corrupt",
    )
    assert "exit_time" in corrupt_body["error"]["message"]
    assert str(corrupt_root) not in corrupt.text
    assert str(corrupt_dir) not in corrupt.text

    unsupported_root = tmp_path / "trades-unsupported"
    unsupported_dir = _copy_package(
        source, unsupported_root, "unsupported-copy"
    )
    manifest_path = unsupported_dir / MANIFEST_FILENAME
    manifest = _read_json(manifest_path)
    manifest["schema_version"] = 99
    _write_json(manifest_path, manifest)
    async with _api_client(unsupported_root) as client:
        unsupported = await client.get(
            f"/api/v1/backtests/{run_id}/trades",
            headers={"X-Request-ID": "trace-trades-unsupported"},
        )
    unsupported_body = _assert_error(
        unsupported,
        status_code=409,
        code=BACKTEST_RESULT_SCHEMA_UNSUPPORTED,
        request_id="trace-trades-unsupported",
    )
    assert unsupported_body["error"]["details"]["schema_version"] == 99
    assert str(unsupported_root) not in unsupported.text
    assert str(unsupported_dir) not in unsupported.text


def _mutate_missing_instrument_key(rows: list[dict[str, Any]]) -> None:
    rows[0].pop("instrument_key")


def _mutate_missing_exit_time(rows: list[dict[str, Any]]) -> None:
    rows[0].pop("exit_time")


def _mutate_missing_entry_time(rows: list[dict[str, Any]]) -> None:
    rows[0].pop("entry_time")


def _mutate_invalid_decimal(rows: list[dict[str, Any]]) -> None:
    rows[0]["entry_price"] = "abc"


def _mutate_non_finite_decimal(rows: list[dict[str, Any]]) -> None:
    rows[0]["close_fee"] = "NaN"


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


def _mutate_invalid_direction(rows: list[dict[str, Any]]) -> None:
    rows[0]["direction"] = "NET"


def _mutate_invalid_outcome(rows: list[dict[str, Any]]) -> None:
    rows[0]["outcome"] = "OPEN"


def _mutate_negative_holding_sessions(rows: list[dict[str, Any]]) -> None:
    rows[0]["holding_sessions"] = -1


def _mutate_bool_holding_sessions(rows: list[dict[str, Any]]) -> None:
    rows[0]["holding_sessions"] = True


def _mutate_negative_holding_calendar_days(
    rows: list[dict[str, Any]],
) -> None:
    rows[0]["holding_calendar_days"] = -1


def _mutate_naive_entry_time(rows: list[dict[str, Any]]) -> None:
    rows[0]["entry_time"] = "2024-01-16T07:00:00"


def _mutate_naive_exit_time(rows: list[dict[str, Any]]) -> None:
    rows[0]["exit_time"] = "2024-01-17T07:00:00"


def _mutate_descending_exit_times(rows: list[dict[str, Any]]) -> None:
    rows[0], rows[1] = rows[1], rows[0]


def _mutate_exit_before_entry(rows: list[dict[str, Any]]) -> None:
    rows[0]["entry_time"] = DAY3
    rows[0]["exit_time"] = DAY2
    rows[1]["entry_time"] = DAY3


def _mutate_empty_instrument_key(rows: list[dict[str, Any]]) -> None:
    rows[0]["instrument_key"] = ""


def _mutate_non_string_instrument_key(rows: list[dict[str, Any]]) -> None:
    rows[0]["instrument_key"] = 123


@pytest.mark.parametrize(
    ("mutate", "expected_fragment"),
    [
        (_mutate_missing_instrument_key, "instrument_key"),
        (_mutate_missing_exit_time, "exit_time"),
        (_mutate_missing_entry_time, "entry_time"),
        (_mutate_invalid_decimal, "entry_price"),
        (_mutate_non_finite_decimal, "close_fee"),
        (_mutate_invalid_realized_pnl, "realized_pnl"),
        (_mutate_non_positive_qty, "qty"),
        (_mutate_bool_qty, "qty"),
        (_mutate_invalid_lot_id, "lot_id"),
        (_mutate_bool_lot_id, "lot_id"),
        (_mutate_invalid_direction, "direction"),
        (_mutate_invalid_outcome, "outcome"),
        (_mutate_negative_holding_sessions, "holding_sessions"),
        (_mutate_bool_holding_sessions, "holding_sessions"),
        (_mutate_negative_holding_calendar_days, "holding_calendar_days"),
        (_mutate_naive_entry_time, "entry_time"),
        (_mutate_naive_exit_time, "exit_time"),
        (_mutate_descending_exit_times, "exit_time"),
        (_mutate_exit_before_entry, "entry_time"),
        (_mutate_empty_instrument_key, "instrument_key"),
        (_mutate_non_string_instrument_key, "instrument_key"),
    ],
    ids=[
        "missing-instrument-key",
        "missing-exit-time",
        "missing-entry-time",
        "invalid-decimal",
        "non-finite-decimal",
        "invalid-realized-pnl",
        "non-positive-qty",
        "bool-qty",
        "invalid-lot-id",
        "bool-lot-id",
        "invalid-direction",
        "invalid-outcome",
        "negative-holding-sessions",
        "bool-holding-sessions",
        "negative-holding-calendar-days",
        "naive-entry-time",
        "naive-exit-time",
        "descending-exit-times",
        "exit-before-entry",
        "empty-instrument-key",
        "non-string-instrument-key",
    ],
)
async def test_trades_rejects_corrupt_rows_with_409(
    published_result: tuple[Path, Path, str],
    tmp_path: Path,
    mutate: Callable[[list[dict[str, Any]]], None],
    expected_fragment: str,
) -> None:
    _, source, run_id = published_result
    root = tmp_path / f"trades-corrupt-{expected_fragment}"
    directory = _copy_package(source, root, source.name)
    rows = _sample_trade_records()
    mutate(rows)
    _write_trades(directory, rows)
    before = _snapshot_tree(root)

    async with _api_client(root) as client:
        response = await client.get(
            f"/api/v1/backtests/{run_id}/trades",
            headers={"X-Request-ID": "trace-trades-bad-row"},
        )

    body = _assert_error(
        response,
        status_code=409,
        code=BACKTEST_RESULT_CORRUPT,
        request_id="trace-trades-bad-row",
    )
    assert expected_fragment in body["error"]["message"]
    assert str(root) not in response.text
    assert str(directory) not in response.text
    assert _snapshot_tree(root) == before
