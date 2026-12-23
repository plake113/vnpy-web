"""回测任务失败阶段与可修正原因验收测试（issue #126，BT13）。

通过应用生命周期下的 HTTP 客户端注入四类失败并验证：

- 价格最小变动冲突在 ``preparing`` 阶段失败，返回可修正字段 ``price_tick``；
- 参考日历不符、候选日线缺行与无有效批次归属在 ``loading`` 阶段失败，返回稳定
  原因及标的区间；
- 均为 HTTP 200、``failed``，不产生结果包；修正后用新提交键可正常成功，
  原失败记录仍可按任务标识查询且内容不变。
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.deps import get_db, get_market_store
from app.core.config import get_settings
from app.main import create_app, lifespan
from app.services.backtest.rejections import (
    ATTRIBUTION_REJECTED,
    CANDIDATE_BARS_MISSING,
    PRICE_TICK_CONFLICT,
    REFERENCE_CALENDAR_MISMATCH,
    REJECTION_PUBLIC_MESSAGES,
)
from app.services.backtest.task_service import BACKTEST_TASK_EXECUTION_FAILED
from tests.market_seed import write_daily_attributed
from tests.test_backtest_tasks_workflow_api import _sample_a
from tests.test_cli_backtest import seed_database
from tests.test_cli_backtest_p0_acceptance import (
    write_market_with_missing_attribution_row,
)

SUBMIT_URL = "/api/v1/backtest-tasks"
HEADER = "Idempotency-Key"
TERMINAL = {"succeeded", "failed", "cancelled", "interrupted"}
CLOSES = [100.0] * 10 + [98.0] * 5 + [99.0] * 5 + [102.0] * 4


def _close_naive(day: int) -> datetime:
    return datetime(2024, 1, day, 7, 0)


def _market_rows(
    *,
    drop: Iterable[tuple[str, int]] = (),
) -> list[tuple[Any, ...]]:
    dropped = set(drop)
    rows: list[tuple[Any, ...]] = []
    for index, close in enumerate(CLOSES):
        day = index + 1
        for symbol in ("000300", "600000"):
            if (symbol, day) in dropped:
                continue
            rows.append(
                (
                    "XSHG",
                    symbol,
                    _close_naive(day),
                    close,
                    close + 1.0,
                    close - 1.0,
                    close,
                    10000,
                    close * 10000,
                    3,
                )
            )
    return rows


@asynccontextmanager
async def _task_app(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    market_root: Path,
    database_url: str,
) -> AsyncIterator[tuple[Any, Path]]:
    result_root = tmp_path / "results"
    result_root.mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("MARKET_ROOT", str(market_root))
    monkeypatch.setenv("BACKTEST_RESULT_ROOT", str(result_root))
    monkeypatch.setenv("BACKTEST_TASKS_ENABLED", "true")
    get_settings.cache_clear()

    application = create_app()

    async def forbidden_db() -> AsyncIterator[None]:
        raise AssertionError("任务提交与查询请求不应使用请求作用域数据库会话")
        yield  # pragma: no cover

    def forbidden_market_store() -> object:
        raise AssertionError("任务提交与查询请求不应使用请求作用域行情库")

    application.dependency_overrides[get_db] = forbidden_db
    application.dependency_overrides[get_market_store] = forbidden_market_store
    try:
        async with lifespan(application):
            yield application, result_root
    finally:
        get_settings.cache_clear()


def _client(application: Any) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=application),
        base_url="http://testserver",
    )


def _visible_entries(root: Path) -> list[str]:
    return sorted(path.name for path in root.iterdir() if not path.name.startswith("."))


async def _submit(client: AsyncClient, payload: dict[str, Any], key: str) -> str:
    response = await client.post(
        SUBMIT_URL,
        json=payload,
        headers={HEADER: key},
    )
    assert response.status_code == 202, response.text
    task_id = response.json()["task_id"]
    assert isinstance(task_id, str) and task_id
    return task_id


async def _poll_terminal(
    client: AsyncClient,
    task_id: str,
    *,
    timeout: float = 20.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        response = await client.get(f"{SUBMIT_URL}/{task_id}")
        assert response.status_code == 200
        payload = response.json()
        assert isinstance(payload, dict)
        last = payload
        if payload["status"] in TERMINAL:
            return payload
        await asyncio.sleep(0.02)
    raise AssertionError(f"任务未在超时内进入终态：{last!r}")


async def _assert_failed_task(
    client: AsyncClient,
    *,
    task_id: str,
    stage: str,
    reason: str,
    fields: list[str] | None,
    start_date: str,
    end_date: str,
    result_root: Path,
    tmp_path: Path,
) -> dict[str, Any]:
    failed = await _poll_terminal(client, task_id)
    assert failed["status"] == "failed"
    assert failed["stage"] == stage
    assert failed["run_id"] is None
    assert failed["recovery_required"] is False
    error = failed["error"]
    assert error["code"] == BACKTEST_TASK_EXECUTION_FAILED
    assert error["message"] == REJECTION_PUBLIC_MESSAGES[reason]
    details = error["details"]
    assert details["reason"] == reason
    if fields is None:
        assert "fields" not in details
    else:
        assert details["fields"] == fields
    assert details["instrument_key"] == "600000.XSHG"
    assert details["start_date"] == start_date
    assert details["end_date"] == end_date
    serialized = json.dumps(failed, ensure_ascii=False)
    assert str(tmp_path) not in serialized
    assert "候选日线归属校验失败" not in serialized
    assert _visible_entries(result_root) == []
    return failed


async def _assert_fix_succeeds_and_history_kept(
    client: AsyncClient,
    *,
    failed_task_id: str,
    failed_body: dict[str, Any],
    fixed_payload: dict[str, Any],
    key: str,
    result_root: Path,
) -> dict[str, Any]:
    fixed_task_id = await _submit(client, fixed_payload, key)
    succeeded = await _poll_terminal(client, fixed_task_id)
    assert succeeded["status"] == "succeeded"
    assert succeeded["run_id"]
    assert succeeded["error"] is None
    assert len(_visible_entries(result_root)) == 1

    history = await client.get(f"{SUBMIT_URL}/{failed_task_id}")
    assert history.status_code == 200
    assert history.json() == failed_body
    return succeeded


@pytest.mark.asyncio
async def test_price_tick_conflict_fails_preparing_with_field_and_retry_succeeds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    market_root = tmp_path / "market"
    write_daily_attributed(market_root, _market_rows())
    database_url = await asyncio.to_thread(
        seed_database, tmp_path, tick_size=Decimal("0.02")
    )
    payload = _sample_a(price_tick="0.01")

    async with _task_app(
        tmp_path,
        monkeypatch,
        market_root=market_root,
        database_url=database_url,
    ) as (application, result_root), _client(application) as client:
        task_id = await _submit(client, payload, "bt13-price-conflict")
        failed = await _assert_failed_task(
            client,
            task_id=task_id,
            stage="preparing",
            reason=PRICE_TICK_CONFLICT,
            fields=["price_tick"],
            start_date="2024-01-01",
            end_date="2024-01-24",
            result_root=result_root,
            tmp_path=tmp_path,
        )
        await _assert_fix_succeeds_and_history_kept(
            client,
            failed_task_id=task_id,
            failed_body=failed,
            fixed_payload=_sample_a(price_tick="0.02"),
            key="bt13-price-conflict-fixed",
            result_root=result_root,
        )


@pytest.mark.asyncio
async def test_reference_calendar_mismatch_fails_loading_and_fixed_date_succeeds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    market_root = tmp_path / "market"
    write_daily_attributed(market_root, _market_rows(drop={("000300", 1)}))
    database_url = await asyncio.to_thread(seed_database, tmp_path)

    async with _task_app(
        tmp_path,
        monkeypatch,
        market_root=market_root,
        database_url=database_url,
    ) as (application, result_root), _client(application) as client:
        task_id = await _submit(client, _sample_a(), "bt13-reference-mismatch")
        failed = await _assert_failed_task(
            client,
            task_id=task_id,
            stage="loading",
            reason=REFERENCE_CALENDAR_MISMATCH,
            fields=["start_date"],
            start_date="2024-01-01",
            end_date="2024-01-24",
            result_root=result_root,
            tmp_path=tmp_path,
        )
        await _assert_fix_succeeds_and_history_kept(
            client,
            failed_task_id=task_id,
            failed_body=failed,
            fixed_payload=_sample_a(start_date="2024-01-02"),
            key="bt13-reference-mismatch-fixed",
            result_root=result_root,
        )


@pytest.mark.asyncio
async def test_candidate_missing_row_fails_loading_and_market_fix_succeeds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    market_root = tmp_path / "market"
    write_daily_attributed(market_root, _market_rows(drop={("600000", 12)}))
    database_url = await asyncio.to_thread(seed_database, tmp_path)

    async with _task_app(
        tmp_path,
        monkeypatch,
        market_root=market_root,
        database_url=database_url,
    ) as (application, result_root), _client(application) as client:
        task_id = await _submit(client, _sample_a(), "bt13-candidate-missing")
        failed = await _assert_failed_task(
            client,
            task_id=task_id,
            stage="loading",
            reason=CANDIDATE_BARS_MISSING,
            fields=None,
            start_date="2024-01-01",
            end_date="2024-01-24",
            result_root=result_root,
            tmp_path=tmp_path,
        )
        write_daily_attributed(market_root, _market_rows())
        await _assert_fix_succeeds_and_history_kept(
            client,
            failed_task_id=task_id,
            failed_body=failed,
            fixed_payload=_sample_a(),
            key="bt13-candidate-missing-fixed",
            result_root=result_root,
        )


@pytest.mark.asyncio
async def test_missing_attribution_fails_loading_and_market_fix_succeeds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    market_root = tmp_path / "market"
    write_market_with_missing_attribution_row(market_root)
    database_url = await asyncio.to_thread(seed_database, tmp_path)

    async with _task_app(
        tmp_path,
        monkeypatch,
        market_root=market_root,
        database_url=database_url,
    ) as (application, result_root), _client(application) as client:
        task_id = await _submit(client, _sample_a(), "bt13-missing-attribution")
        failed = await _assert_failed_task(
            client,
            task_id=task_id,
            stage="loading",
            reason=ATTRIBUTION_REJECTED,
            fields=None,
            start_date="2024-01-01",
            end_date="2024-01-24",
            result_root=result_root,
            tmp_path=tmp_path,
        )
        write_daily_attributed(market_root, _market_rows())
        await _assert_fix_succeeds_and_history_kept(
            client,
            failed_task_id=task_id,
            failed_body=failed,
            fixed_payload=_sample_a(),
            key="bt13-missing-attribution-fixed",
            result_root=result_root,
        )
