"""回测结果逐日净值与双曲线回撤 API 契约测试（issue #85）。

用真实发布出的结果包与隔离的临时结果根目录，通过 HTTP 接口验证：

- 按运行标识分页返回逐日落盘记录，按会话时间升序，沿用统一 ``Page`` 契约；
- 每行保留原包的净值、已实现权益、逐日盈亏、收益率、敞口，以及盯市净值与
  已实现权益两条曲线各自独立的峰值、回撤金额和回撤幅度；
- 数值保持字符串精度，不重算收益或调整精度；UTC 会话时间带时区可定位原记录；
- 收益率 / 回撤无定义时保留原因，真实零值（含零回撤）正常显示，两条曲线不混用；
- 跨页、首日、两条曲线不同、空页、非法分页、非法运行标识、根目录错误与
  损坏 / 重复 / 不支持版本等错误场景；
- 只读查询前后原包字节与修改时间不变，错误沿用统一结构与请求标识。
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

DAILY_FIELDS = (
    "as_of",
    "initial_capital",
    "realized_equity",
    "available_funds",
    "month_start_equity",
    "monthly_limit",
    "month_realized_loss",
    "month_reserved_risk",
    "unrealized_pnl",
    "unamortized_open_fee",
    "nav",
    "daily_pnl",
    "daily_return",
    "daily_return_unavailable_reason",
    "position_qty",
    "market_value",
    "gross_exposure",
    "net_exposure",
    "nav_peak",
    "nav_drawdown_amount",
    "nav_drawdown_pct",
    "nav_drawdown_pct_unavailable_reason",
    "realized_equity_peak",
    "realized_equity_drawdown_amount",
    "realized_equity_drawdown_pct",
    "realized_equity_drawdown_pct_unavailable_reason",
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
    assert set(item) == set(DAILY_FIELDS)
    assert _parse_utc(item["as_of"]) == _parse_utc(record["as_of"])
    for field in DAILY_FIELDS:
        if field == "as_of":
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


async def test_daily_returns_published_rows_in_order_across_pages_and_is_read_only(
    published_result: tuple[Path, Path, str],
) -> None:
    root, directory, run_id = published_result
    expected = _read_jsonl(directory / DAILY_FILENAME)
    assert len(expected) == 18
    before = _snapshot_tree(root)

    collected: list[dict[str, Any]] = []
    async with _api_client(root) as client:
        for page in (1, 2, 3):
            response = await client.get(
                f"/api/v1/backtests/{run_id}/daily",
                params={"page": page, "page_size": 7},
                headers={"X-Request-ID": f"trace-daily-{page}"},
            )
            assert response.status_code == 200
            assert response.headers["X-Request-ID"] == f"trace-daily-{page}"
            body = response.json()
            assert set(body) == {
                "items",
                "total",
                "page",
                "page_size",
                "pages",
            }
            assert body["total"] == 18
            assert body["page"] == page
            assert body["page_size"] == 7
            assert body["pages"] == 3
            expected_length = 7 if page < 3 else 4
            assert len(body["items"]) == expected_length
            collected.extend(body["items"])
            assert str(root) not in response.text
            assert str(directory) not in response.text
            assert directory.name not in response.text

        beyond = await client.get(
            f"/api/v1/backtests/{run_id}/daily",
            params={"page": 99, "page_size": 7},
            headers={"X-Request-ID": "trace-daily-beyond"},
        )

    assert beyond.status_code == 200
    beyond_body = beyond.json()
    assert beyond_body == {
        "items": [],
        "total": 18,
        "page": 99,
        "page_size": 7,
        "pages": 3,
    }
    assert len(collected) == 18
    assert [
        _parse_utc(item["as_of"]) for item in collected
    ] == sorted(_parse_utc(item["as_of"]) for item in collected)
    for item, record in zip(collected, expected, strict=True):
        _assert_matches_published_row(item, record)
    assert _snapshot_tree(root) == before


# ------------------------------------------------------------------ 双曲线与无定义值


async def test_daily_keeps_two_drawdown_curves_distinct_and_preserves_reasons(
    published_result: tuple[Path, Path, str],
    tmp_path: Path,
) -> None:
    _, source, run_id = published_result
    root = tmp_path / "curve-results"
    directory = _copy_package(source, root, source.name)
    daily_path = directory / DAILY_FILENAME
    rows = _read_jsonl(daily_path)

    rows[0].update(
        {
            "realized_equity": "100000",
            "unrealized_pnl": "0",
            "unamortized_open_fee": "0",
            "nav": "100000",
            "daily_pnl": "0",
            "daily_return": "0",
            "daily_return_unavailable_reason": None,
            "position_qty": 0,
            "market_value": "0",
            "gross_exposure": "0",
            "net_exposure": "0",
            "nav_peak": "100000",
            "nav_drawdown_amount": "0",
            "nav_drawdown_pct": "0",
            "nav_drawdown_pct_unavailable_reason": None,
            "realized_equity_peak": "100000",
            "realized_equity_drawdown_amount": "0",
            "realized_equity_drawdown_pct": "0",
            "realized_equity_drawdown_pct_unavailable_reason": None,
        }
    )
    rows[1].update(
        {
            "realized_equity": "100000",
            "unrealized_pnl": "1234.5",
            "unamortized_open_fee": "0",
            "nav": "101234.5",
            "daily_pnl": "1234.5",
            "daily_return": "0.012345",
            "daily_return_unavailable_reason": None,
            "position_qty": 100,
            "market_value": "12345.67",
            "gross_exposure": "12345.67",
            "net_exposure": "12345.67",
            "nav_peak": "101234.5",
            "nav_drawdown_amount": "0",
            "nav_drawdown_pct": "0",
            "nav_drawdown_pct_unavailable_reason": None,
            "realized_equity_peak": "100000",
            "realized_equity_drawdown_amount": "0",
            "realized_equity_drawdown_pct": "0",
            "realized_equity_drawdown_pct_unavailable_reason": None,
        }
    )
    rows[2].update(
        {
            "realized_equity": "90000",
            "unrealized_pnl": "500",
            "unamortized_open_fee": "0",
            "nav": "90500",
            "daily_pnl": "-10734.5",
            "daily_return": "-0.1060410696234895",
            "daily_return_unavailable_reason": None,
            "position_qty": 100,
            "market_value": "5000",
            "gross_exposure": "5000",
            "net_exposure": "5000",
            "nav_peak": "101234.5",
            "nav_drawdown_amount": "10734.5",
            "nav_drawdown_pct": "0.1060359245800579",
            "nav_drawdown_pct_unavailable_reason": None,
            "realized_equity_peak": "100000",
            "realized_equity_drawdown_amount": "10000",
            "realized_equity_drawdown_pct": "0.1",
            "realized_equity_drawdown_pct_unavailable_reason": None,
        }
    )
    rows[3].update(
        {
            "realized_equity": "-50",
            "unrealized_pnl": "0",
            "unamortized_open_fee": "0",
            "nav": "-50",
            "daily_pnl": "-90550",
            "daily_return": None,
            "daily_return_unavailable_reason": "前值为非正数（-10），当日收益率无定义",
            "position_qty": 0,
            "market_value": "0",
            "gross_exposure": "0",
            "net_exposure": "0",
            "nav_peak": "0",
            "nav_drawdown_amount": "50",
            "nav_drawdown_pct": None,
            "nav_drawdown_pct_unavailable_reason": (
                "盯市净值历史峰值非正数（0），回撤幅度无定义"
            ),
            "realized_equity_peak": "0",
            "realized_equity_drawdown_amount": "50",
            "realized_equity_drawdown_pct": None,
            "realized_equity_drawdown_pct_unavailable_reason": (
                "已实现权益历史峰值非正数（0），回撤幅度无定义"
            ),
        }
    )
    _write_jsonl(daily_path, rows)
    before = _snapshot_tree(root)

    async with _api_client(root) as client:
        response = await client.get(
            f"/api/v1/backtests/{run_id}/daily",
            params={"page": 1, "page_size": 4},
            headers={"X-Request-ID": "trace-daily-curves"},
        )

    assert response.status_code == 200
    items = response.json()["items"]
    assert len(items) == 4
    # 首日：零盈亏、零收益与零回撤正常显示，无原因。
    assert items[0]["daily_pnl"] == "0"
    assert items[0]["daily_return"] == "0"
    assert items[0]["daily_return_unavailable_reason"] is None
    assert items[0]["nav_drawdown_pct"] == "0"
    assert items[0]["nav_drawdown_pct_unavailable_reason"] is None
    assert items[0]["realized_equity_drawdown_pct"] == "0"
    assert items[0]["realized_equity_drawdown_pct_unavailable_reason"] is None
    # 浮盈使盯市净值高于已实现权益，但两条曲线回撤仍分别为 0。
    assert items[1]["unrealized_pnl"] == "1234.5"
    assert items[1]["nav"] == "101234.5"
    assert items[1]["realized_equity"] == "100000"
    assert items[1]["nav_peak"] == "101234.5"
    assert items[1]["realized_equity_peak"] == "100000"
    assert items[1]["nav_drawdown_amount"] == "0"
    assert items[1]["realized_equity_drawdown_amount"] == "0"
    # 两条曲线的峰值、回撤金额和幅度彼此独立，不被混用。
    assert items[2]["nav"] == "90500"
    assert items[2]["nav_peak"] == "101234.5"
    assert items[2]["nav_drawdown_amount"] == "10734.5"
    assert items[2]["nav_drawdown_pct"] == "0.1060359245800579"
    assert items[2]["realized_equity"] == "90000"
    assert items[2]["realized_equity_peak"] == "100000"
    assert items[2]["realized_equity_drawdown_amount"] == "10000"
    assert items[2]["realized_equity_drawdown_pct"] == "0.1"
    assert (
        items[2]["daily_return"]
        == "-0.1060410696234895"
    )
    # 无定义值保持 null 并原样保留原因，回撤金额仍取原值。
    assert items[3]["daily_return"] is None
    assert (
        items[3]["daily_return_unavailable_reason"]
        == "前值为非正数（-10），当日收益率无定义"
    )
    assert items[3]["nav_drawdown_pct"] is None
    assert (
        items[3]["nav_drawdown_pct_unavailable_reason"]
        == "盯市净值历史峰值非正数（0），回撤幅度无定义"
    )
    assert items[3]["realized_equity_drawdown_pct"] is None
    assert (
        items[3]["realized_equity_drawdown_pct_unavailable_reason"]
        == "已实现权益历史峰值非正数（0），回撤幅度无定义"
    )
    assert _snapshot_tree(root) == before


# ------------------------------------------------------------------ 旧包与只读


@pytest.mark.parametrize("old_version", [1, 2])
async def test_daily_reads_old_packages_without_modification(
    published_result: tuple[Path, Path, str],
    tmp_path: Path,
    old_version: int,
) -> None:
    _, source, run_id = published_result
    root = tmp_path / f"daily-v{old_version}"
    directory = _copy_package(source, root, source.name)
    _downgrade_package(directory, old_version)
    expected = _read_jsonl(directory / DAILY_FILENAME)
    before = _snapshot_tree(root)

    async with _api_client(root) as client:
        response = await client.get(
            f"/api/v1/backtests/{run_id}/daily",
            params={"page": 1, "page_size": 100},
        )

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == len(expected) == 18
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
async def test_daily_invalid_pagination_returns_422_with_request_id(
    published_result: tuple[Path, Path, str],
    params: dict[str, Any],
) -> None:
    root, _, run_id = published_result
    async with _api_client(root) as client:
        response = await client.get(
            f"/api/v1/backtests/{run_id}/daily",
            params=params,
            headers={"X-Request-ID": "trace-daily-pagination"},
        )

    body = _assert_error(
        response,
        status_code=422,
        code="VALIDATION_ERROR",
        request_id="trace-daily-pagination",
    )
    assert str(root) not in response.text
    assert isinstance(body["error"]["details"], list)


async def test_daily_unknown_run_and_path_like_identifiers_return_404(
    published_result: tuple[Path, Path, str],
) -> None:
    root, directory, _ = published_result
    async with _api_client(root) as client:
        unknown = await client.get(
            "/api/v1/backtests/no-such-run/daily",
            headers={"X-Request-ID": "trace-daily-unknown"},
        )
        dot = await client.get(
            "/api/v1/backtests/%2E%2E/daily",
            headers={"X-Request-ID": "trace-daily-dot"},
        )
        absolute = await client.get(
            f"/api/v1/backtests/{quote(str(directory), safe='')}/daily",
            headers={"X-Request-ID": "trace-daily-absolute"},
        )

    for response, request_id in (
        (unknown, "trace-daily-unknown"),
        (dot, "trace-daily-dot"),
    ):
        _assert_error(
            response,
            status_code=404,
            code=BACKTEST_RESULT_NOT_FOUND,
            request_id=request_id,
        )
    # 编码后的绝对路径被路由解码成多段后同样无法访问任何结果文件。
    assert absolute.status_code == 404
    assert absolute.headers["X-Request-ID"] == "trace-daily-absolute"
    assert absolute.json()["request_id"] == "trace-daily-absolute"
    for response in (unknown, dot, absolute):
        assert str(root) not in response.text
        assert str(directory) not in response.text


async def test_daily_root_unconfigured_or_unavailable_returns_503(
    tmp_path: Path,
) -> None:
    async with _api_client(None) as client:
        unconfigured = await client.get(
            "/api/v1/backtests/any-run/daily",
            headers={"X-Request-ID": "trace-daily-root-unconfigured"},
        )
    _assert_error(
        unconfigured,
        status_code=503,
        code=BACKTEST_RESULT_ROOT_NOT_CONFIGURED,
        request_id="trace-daily-root-unconfigured",
    )
    assert "BACKTEST_RESULT_ROOT" in unconfigured.json()["error"]["message"]

    missing = tmp_path / "missing-results"
    async with _api_client(missing) as client:
        unavailable = await client.get(
            "/api/v1/backtests/any-run/daily",
            headers={"X-Request-ID": "trace-daily-root-missing"},
        )
    _assert_error(
        unavailable,
        status_code=503,
        code=BACKTEST_RESULT_ROOT_UNAVAILABLE,
        request_id="trace-daily-root-missing",
    )
    assert str(missing) not in unavailable.text


async def test_daily_duplicate_corrupt_and_unsupported_packages_return_distinct_409(
    published_result: tuple[Path, Path, str],
    tmp_path: Path,
) -> None:
    _, source, run_id = published_result

    duplicate_root = tmp_path / "daily-duplicate"
    _copy_package(source, duplicate_root, "first-copy")
    _copy_package(source, duplicate_root, "second-copy")
    async with _api_client(duplicate_root) as client:
        duplicate = await client.get(
            f"/api/v1/backtests/{run_id}/daily",
            headers={"X-Request-ID": "trace-daily-duplicate"},
        )
    duplicate_body = _assert_error(
        duplicate,
        status_code=409,
        code=BACKTEST_RESULT_DUPLICATE,
        request_id="trace-daily-duplicate",
    )
    assert duplicate_body["error"]["details"] == {"candidate_count": 2}
    assert str(duplicate_root) not in duplicate.text

    corrupt_root = tmp_path / "daily-corrupt"
    corrupt_dir = _copy_package(source, corrupt_root, "corrupt-copy")
    daily_path = corrupt_dir / DAILY_FILENAME
    rows = _read_jsonl(daily_path)
    rows[1].pop("nav_peak")
    _write_jsonl(daily_path, rows)
    async with _api_client(corrupt_root) as client:
        corrupt = await client.get(
            f"/api/v1/backtests/{run_id}/daily",
            headers={"X-Request-ID": "trace-daily-corrupt"},
        )
    corrupt_body = _assert_error(
        corrupt,
        status_code=409,
        code=BACKTEST_RESULT_CORRUPT,
        request_id="trace-daily-corrupt",
    )
    assert "nav_peak" in corrupt_body["error"]["message"]
    assert str(corrupt_root) not in corrupt.text
    assert str(corrupt_dir) not in corrupt.text

    unordered_root = tmp_path / "daily-unordered"
    unordered_dir = _copy_package(source, unordered_root, "unordered-copy")
    unordered_path = unordered_dir / DAILY_FILENAME
    rows = _read_jsonl(unordered_path)
    rows[1], rows[2] = rows[2], rows[1]
    _write_jsonl(unordered_path, rows)
    async with _api_client(unordered_root) as client:
        unordered = await client.get(
            f"/api/v1/backtests/{run_id}/daily",
            headers={"X-Request-ID": "trace-daily-unordered"},
        )
    unordered_body = _assert_error(
        unordered,
        status_code=409,
        code=BACKTEST_RESULT_CORRUPT,
        request_id="trace-daily-unordered",
    )
    assert "严格递增" in unordered_body["error"]["message"]
    assert str(unordered_root) not in unordered.text
    assert str(unordered_dir) not in unordered.text

    unsupported_root = tmp_path / "daily-unsupported"
    unsupported_dir = _copy_package(source, unsupported_root, "unsupported-copy")
    manifest_path = unsupported_dir / MANIFEST_FILENAME
    manifest = _read_json(manifest_path)
    manifest["schema_version"] = 99
    _write_json(manifest_path, manifest)
    async with _api_client(unsupported_root) as client:
        unsupported = await client.get(
            f"/api/v1/backtests/{run_id}/daily",
            headers={"X-Request-ID": "trace-daily-unsupported"},
        )
    unsupported_body = _assert_error(
        unsupported,
        status_code=409,
        code=BACKTEST_RESULT_SCHEMA_UNSUPPORTED,
        request_id="trace-daily-unsupported",
    )
    assert unsupported_body["error"]["details"]["schema_version"] == 99
    assert str(unsupported_root) not in unsupported.text
    assert str(unsupported_dir) not in unsupported.text
