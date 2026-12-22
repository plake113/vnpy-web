"""回测结果逐日持仓明细 API 契约测试（issue #86）。

用真实发布出的结果包与隔离的临时结果根目录，通过 HTTP 接口验证：

- 按运行标识分页返回 ``positions.jsonl`` 逐日持仓明细，按会话时间升序，同一会话
  保留原始批次顺序，同一标的多批次逐批保留、不合并，沿用统一 ``Page`` 契约；
- 返回会话时刻、标的、批次标识、方向、入场时刻与价格、剩余数量、初始 / 当前止损、
  有利极值、标记价、未实现盈亏与未摊销开仓费等已记录状态，十进制保持原包精度；
- 空仓日不虚构记录，全程空仓返回正常空页，与未知运行和损坏结果可区分；
- 覆盖同日多批次、跨日持有、部分平仓、跨页核对与分页汇总一致；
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

POSITION_FIELDS = (
    "as_of",
    "lot_id",
    "instrument_key",
    "direction",
    "entry_time",
    "entry_price",
    "remaining_qty",
    "initial_stop",
    "current_stop",
    "favorable_extreme",
    "mark_price",
    "unrealized_pnl",
    "unamortized_open_fee",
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
    assert set(item) == set(POSITION_FIELDS)
    for field in ("as_of", "entry_time"):
        assert _parse_utc(item[field]) == _parse_utc(record[field]), field
    for field in POSITION_FIELDS:
        if field in ("as_of", "entry_time"):
            continue
        assert item[field] == record[field], field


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


def _set_position_count(directory: Path, count: int) -> None:
    manifest_path = directory / MANIFEST_FILENAME
    manifest = _read_json(manifest_path)
    manifest["artifacts"][POSITION_FILENAME]["record_count"] = count
    _write_json(manifest_path, manifest)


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


async def test_positions_returns_published_rows_in_order_across_pages_and_is_read_only(
    published_result: tuple[Path, Path, str],
) -> None:
    root, directory, run_id = published_result
    expected = _read_jsonl(directory / POSITION_FILENAME)
    assert len(expected) == 2
    before = _snapshot_tree(root)

    collected: list[dict[str, Any]] = []
    async with _api_client(root) as client:
        for page in (1, 2):
            response = await client.get(
                f"/api/v1/backtests/{run_id}/positions",
                params={"page": page, "page_size": 1},
                headers={"X-Request-ID": f"trace-positions-{page}"},
            )
            assert response.status_code == 200
            assert (
                response.headers["X-Request-ID"] == f"trace-positions-{page}"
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
            f"/api/v1/backtests/{run_id}/positions",
            params={"page": 99, "page_size": 1},
            headers={"X-Request-ID": "trace-positions-beyond"},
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
    assert [
        _parse_utc(item["as_of"]) for item in collected
    ] == sorted(_parse_utc(item["as_of"]) for item in collected)
    for item, record in zip(collected, expected, strict=True):
        _assert_matches_published_row(item, record)
    # 原包字段与十进制精度原样返回。
    assert collected[0]["lot_id"] == 1
    assert collected[0]["direction"] == "LONG"
    assert collected[0]["entry_price"] == "11.501"
    assert collected[0]["remaining_qty"] == 1900
    assert collected[0]["initial_stop"] == "10.5"
    assert collected[0]["current_stop"] == "10.5"
    assert collected[0]["unamortized_open_fee"] == "0.57"
    assert collected[0]["unrealized_pnl"] == "188.1"
    assert _snapshot_tree(root) == before


async def test_positions_preserves_same_day_lots_partial_close_and_cross_day_order_across_pages(
    published_result: tuple[Path, Path, str],
    tmp_path: Path,
) -> None:
    _, source, run_id = published_result
    root = tmp_path / "positions-multi"
    directory = _copy_package(source, root, source.name)
    template = _read_jsonl(directory / POSITION_FILENAME)[0]
    day1 = "2024-01-16T07:00:00+00:00"
    day2 = "2024-01-17T07:00:00+00:00"
    day3 = "2024-01-18T07:00:00+00:00"

    def row(as_of: str, **overrides: Any) -> dict[str, Any]:
        record = dict(template)
        record.update({"as_of": as_of, "schema_version": 3})
        record.update(overrides)
        return record

    records = [
        row(
            day1,
            lot_id=1,
            instrument_key="600000.XSHG",
            direction="LONG",
            entry_time=day1,
            entry_price="11.501",
            remaining_qty=1000,
            initial_stop="10.5",
            current_stop="10.5",
            favorable_extreme="11.8",
            mark_price="11.6",
            unrealized_pnl="99",
            unamortized_open_fee="0.3",
        ),
        row(
            day1,
            lot_id=2,
            instrument_key="600000.XSHG",
            direction="SHORT",
            entry_time=day1,
            entry_price="11.7",
            remaining_qty=500,
            initial_stop="11.9",
            current_stop="11.9",
            favorable_extreme="11.4",
            mark_price="11.6",
            unrealized_pnl="50",
            unamortized_open_fee="0.15",
        ),
        row(
            day2,
            lot_id=1,
            instrument_key="600000.XSHG",
            direction="LONG",
            entry_time=day1,
            entry_price="11.501",
            remaining_qty=400,
            initial_stop="10.5",
            current_stop="11.2",
            favorable_extreme="11.9",
            mark_price="11.7",
            unrealized_pnl="79.6",
            unamortized_open_fee="0.12",
        ),
        row(
            day2,
            lot_id=2,
            instrument_key="600000.XSHG",
            direction="SHORT",
            entry_time=day1,
            entry_price="11.7",
            remaining_qty=500,
            initial_stop="11.9",
            current_stop="11.9",
            favorable_extreme="11.4",
            mark_price="11.7",
            unrealized_pnl="0",
            unamortized_open_fee="0.15",
        ),
        row(
            day3,
            lot_id=2,
            instrument_key="600000.XSHG",
            direction="SHORT",
            entry_time=day1,
            entry_price="11.7",
            remaining_qty=200,
            initial_stop="11.9",
            current_stop="11.6",
            favorable_extreme="11.4",
            mark_price="11.5",
            unrealized_pnl="40",
            unamortized_open_fee="0.06",
        ),
    ]
    _write_jsonl(directory / POSITION_FILENAME, records)
    _set_position_count(directory, len(records))
    before = _snapshot_tree(root)

    collected: list[dict[str, Any]] = []
    async with _api_client(root) as client:
        for page, expected_length in ((1, 2), (2, 2), (3, 1)):
            response = await client.get(
                f"/api/v1/backtests/{run_id}/positions",
                params={"page": page, "page_size": 2},
                headers={"X-Request-ID": f"trace-positions-multi-{page}"},
            )
            assert response.status_code == 200
            body = response.json()
            assert body["total"] == 5
            assert body["pages"] == 3
            assert len(body["items"]) == expected_length
            collected.extend(body["items"])

    assert len(collected) == 5
    for item, record in zip(collected, records, strict=True):
        _assert_matches_published_row(item, record)
    # 同日两个在场批次逐批保留、不合并，保持原始批次顺序。
    assert [item["lot_id"] for item in collected[:2]] == [1, 2]
    assert _parse_utc(collected[0]["as_of"]) == _parse_utc(
        collected[1]["as_of"]
    )
    assert collected[0]["direction"] == "LONG"
    assert collected[1]["direction"] == "SHORT"
    # 跨日持有：入场时刻与价格保持不变，会话时刻向前推进。
    assert _parse_utc(collected[2]["as_of"]) > _parse_utc(collected[0]["as_of"])
    assert _parse_utc(collected[2]["entry_time"]) == _parse_utc(day1)
    assert collected[2]["entry_price"] == "11.501"
    # 部分平仓：同一批次剩余数量随交易日减少，止损可调整。
    assert [item["remaining_qty"] for item in collected if item["lot_id"] == 1] == [
        1000,
        400,
    ]
    assert [item["remaining_qty"] for item in collected if item["lot_id"] == 2] == [
        500,
        500,
        200,
    ]
    assert collected[3]["current_stop"] == "11.9"
    assert collected[4]["current_stop"] == "11.6"
    assert collected[4]["unamortized_open_fee"] == "0.06"
    assert _snapshot_tree(root) == before


# ------------------------------------------------------------------ 空仓与只读


async def test_positions_empty_returns_empty_page_and_distinguishes_unknown_run(
    published_result: tuple[Path, Path, str],
    tmp_path: Path,
) -> None:
    _, source, run_id = published_result
    root = tmp_path / "positions-empty"
    directory = _copy_package(source, root, source.name)
    _write_jsonl(directory / POSITION_FILENAME, [])
    _set_position_count(directory, 0)
    before = _snapshot_tree(root)

    async with _api_client(root) as client:
        empty = await client.get(
            f"/api/v1/backtests/{run_id}/positions",
            headers={"X-Request-ID": "trace-positions-empty"},
        )
        detail = await client.get(
            f"/api/v1/backtests/{run_id}",
            headers={"X-Request-ID": "trace-positions-empty-detail"},
        )
        unknown = await client.get(
            "/api/v1/backtests/no-such-run/positions",
            headers={"X-Request-ID": "trace-positions-unknown"},
        )

    assert empty.status_code == 200
    assert empty.json() == {
        "items": [],
        "total": 0,
        "page": 1,
        "page_size": 20,
        "pages": 0,
    }
    # 同一结果包仍可正常查询详情，说明空持仓是合法空页而非损坏。
    assert detail.status_code == 200
    assert detail.json()["run_id"] == run_id
    _assert_error(
        unknown,
        status_code=404,
        code=BACKTEST_RESULT_NOT_FOUND,
        request_id="trace-positions-unknown",
    )
    assert _snapshot_tree(root) == before


@pytest.mark.parametrize("old_version", [1, 2])
async def test_positions_reads_old_packages_without_modification(
    published_result: tuple[Path, Path, str],
    tmp_path: Path,
    old_version: int,
) -> None:
    _, source, run_id = published_result
    root = tmp_path / f"positions-v{old_version}"
    directory = _copy_package(source, root, source.name)
    _downgrade_package(directory, old_version)
    expected = _read_jsonl(directory / POSITION_FILENAME)
    before = _snapshot_tree(root)

    async with _api_client(root) as client:
        response = await client.get(
            f"/api/v1/backtests/{run_id}/positions",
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
async def test_positions_invalid_pagination_returns_422_with_request_id(
    published_result: tuple[Path, Path, str],
    params: dict[str, Any],
) -> None:
    root, _, run_id = published_result
    async with _api_client(root) as client:
        response = await client.get(
            f"/api/v1/backtests/{run_id}/positions",
            params=params,
            headers={"X-Request-ID": "trace-positions-pagination"},
        )

    body = _assert_error(
        response,
        status_code=422,
        code="VALIDATION_ERROR",
        request_id="trace-positions-pagination",
    )
    assert str(root) not in response.text
    assert isinstance(body["error"]["details"], list)


async def test_positions_unknown_run_and_path_like_identifiers_return_404(
    published_result: tuple[Path, Path, str],
) -> None:
    root, directory, _ = published_result
    async with _api_client(root) as client:
        unknown = await client.get(
            "/api/v1/backtests/no-such-run/positions",
            headers={"X-Request-ID": "trace-positions-unknown"},
        )
        dot = await client.get(
            "/api/v1/backtests/%2E%2E/positions",
            headers={"X-Request-ID": "trace-positions-dot"},
        )
        absolute = await client.get(
            f"/api/v1/backtests/{quote(str(directory), safe='')}/positions",
            headers={"X-Request-ID": "trace-positions-absolute"},
        )

    for response, request_id in (
        (unknown, "trace-positions-unknown"),
        (dot, "trace-positions-dot"),
    ):
        _assert_error(
            response,
            status_code=404,
            code=BACKTEST_RESULT_NOT_FOUND,
            request_id=request_id,
        )
    # 编码后的绝对路径被路由解码成多段后同样无法访问任何结果文件。
    assert absolute.status_code == 404
    assert absolute.headers["X-Request-ID"] == "trace-positions-absolute"
    assert absolute.json()["request_id"] == "trace-positions-absolute"
    for response in (unknown, dot, absolute):
        assert str(root) not in response.text
        assert str(directory) not in response.text


async def test_positions_root_unconfigured_or_unavailable_returns_503(
    tmp_path: Path,
) -> None:
    async with _api_client(None) as client:
        unconfigured = await client.get(
            "/api/v1/backtests/any-run/positions",
            headers={"X-Request-ID": "trace-positions-root-unconfigured"},
        )
    _assert_error(
        unconfigured,
        status_code=503,
        code=BACKTEST_RESULT_ROOT_NOT_CONFIGURED,
        request_id="trace-positions-root-unconfigured",
    )
    assert "BACKTEST_RESULT_ROOT" in unconfigured.json()["error"]["message"]

    missing = tmp_path / "missing-results"
    async with _api_client(missing) as client:
        unavailable = await client.get(
            "/api/v1/backtests/any-run/positions",
            headers={"X-Request-ID": "trace-positions-root-missing"},
        )
    _assert_error(
        unavailable,
        status_code=503,
        code=BACKTEST_RESULT_ROOT_UNAVAILABLE,
        request_id="trace-positions-root-missing",
    )
    assert str(missing) not in unavailable.text


async def test_positions_duplicate_corrupt_and_unsupported_packages_return_distinct_409(
    published_result: tuple[Path, Path, str],
    tmp_path: Path,
) -> None:
    _, source, run_id = published_result

    duplicate_root = tmp_path / "positions-duplicate"
    _copy_package(source, duplicate_root, "first-copy")
    _copy_package(source, duplicate_root, "second-copy")
    async with _api_client(duplicate_root) as client:
        duplicate = await client.get(
            f"/api/v1/backtests/{run_id}/positions",
            headers={"X-Request-ID": "trace-positions-duplicate"},
        )
    duplicate_body = _assert_error(
        duplicate,
        status_code=409,
        code=BACKTEST_RESULT_DUPLICATE,
        request_id="trace-positions-duplicate",
    )
    assert duplicate_body["error"]["details"] == {"candidate_count": 2}
    assert str(duplicate_root) not in duplicate.text

    corrupt_root = tmp_path / "positions-corrupt"
    corrupt_dir = _copy_package(source, corrupt_root, "corrupt-copy")
    positions_path = corrupt_dir / POSITION_FILENAME
    rows = _read_jsonl(positions_path)
    rows[1].pop("current_stop")
    _write_jsonl(positions_path, rows)
    async with _api_client(corrupt_root) as client:
        corrupt = await client.get(
            f"/api/v1/backtests/{run_id}/positions",
            headers={"X-Request-ID": "trace-positions-corrupt"},
        )
    corrupt_body = _assert_error(
        corrupt,
        status_code=409,
        code=BACKTEST_RESULT_CORRUPT,
        request_id="trace-positions-corrupt",
    )
    assert "current_stop" in corrupt_body["error"]["message"]
    assert str(corrupt_root) not in corrupt.text
    assert str(corrupt_dir) not in corrupt.text

    unsupported_root = tmp_path / "positions-unsupported"
    unsupported_dir = _copy_package(
        source, unsupported_root, "unsupported-copy"
    )
    manifest_path = unsupported_dir / MANIFEST_FILENAME
    manifest = _read_json(manifest_path)
    manifest["schema_version"] = 99
    _write_json(manifest_path, manifest)
    async with _api_client(unsupported_root) as client:
        unsupported = await client.get(
            f"/api/v1/backtests/{run_id}/positions",
            headers={"X-Request-ID": "trace-positions-unsupported"},
        )
    unsupported_body = _assert_error(
        unsupported,
        status_code=409,
        code=BACKTEST_RESULT_SCHEMA_UNSUPPORTED,
        request_id="trace-positions-unsupported",
    )
    assert unsupported_body["error"]["details"]["schema_version"] == 99
    assert str(unsupported_root) not in unsupported.text
    assert str(unsupported_dir) not in unsupported.text


def _mutate_missing_field(rows: list[dict[str, Any]]) -> None:
    rows[0].pop("initial_stop")


def _mutate_invalid_decimal(rows: list[dict[str, Any]]) -> None:
    rows[0]["entry_price"] = "abc"


def _mutate_non_finite_decimal(rows: list[dict[str, Any]]) -> None:
    rows[0]["mark_price"] = "NaN"


def _mutate_non_positive_qty(rows: list[dict[str, Any]]) -> None:
    rows[0]["remaining_qty"] = 0


def _mutate_bool_qty(rows: list[dict[str, Any]]) -> None:
    rows[0]["remaining_qty"] = True


def _mutate_invalid_lot_id(rows: list[dict[str, Any]]) -> None:
    rows[0]["lot_id"] = 0


def _mutate_invalid_direction(rows: list[dict[str, Any]]) -> None:
    rows[0]["direction"] = "NET"


def _mutate_naive_entry_time(rows: list[dict[str, Any]]) -> None:
    rows[0]["entry_time"] = "2024-01-16T07:00:00"


def _mutate_descending_sessions(rows: list[dict[str, Any]]) -> None:
    rows[0], rows[1] = rows[1], rows[0]


@pytest.mark.parametrize(
    ("mutate", "expected_fragment"),
    [
        (_mutate_missing_field, "initial_stop"),
        (_mutate_invalid_decimal, "entry_price"),
        (_mutate_non_finite_decimal, "mark_price"),
        (_mutate_non_positive_qty, "remaining_qty"),
        (_mutate_bool_qty, "remaining_qty"),
        (_mutate_invalid_lot_id, "lot_id"),
        (_mutate_invalid_direction, "direction"),
        (_mutate_naive_entry_time, "entry_time"),
        (_mutate_descending_sessions, "升序"),
    ],
    ids=[
        "missing-field",
        "invalid-decimal",
        "non-finite-decimal",
        "non-positive-qty",
        "bool-qty",
        "invalid-lot-id",
        "invalid-direction",
        "naive-entry-time",
        "descending-sessions",
    ],
)
async def test_positions_rejects_corrupt_rows_with_409(
    published_result: tuple[Path, Path, str],
    tmp_path: Path,
    mutate: Callable[[list[dict[str, Any]]], None],
    expected_fragment: str,
) -> None:
    _, source, run_id = published_result
    root = tmp_path / f"positions-corrupt-{expected_fragment}"
    directory = _copy_package(source, root, source.name)
    positions_path = directory / POSITION_FILENAME
    rows = _read_jsonl(positions_path)
    mutate(rows)
    _write_jsonl(positions_path, rows)
    before = _snapshot_tree(root)

    async with _api_client(root) as client:
        response = await client.get(
            f"/api/v1/backtests/{run_id}/positions",
            headers={"X-Request-ID": "trace-positions-bad-row"},
        )

    body = _assert_error(
        response,
        status_code=409,
        code=BACKTEST_RESULT_CORRUPT,
        request_id="trace-positions-bad-row",
    )
    assert expected_fragment in body["error"]["message"]
    assert str(root) not in response.text
    assert str(directory) not in response.text
    assert _snapshot_tree(root) == before
