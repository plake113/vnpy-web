"""回测任务离线复盘与任务 / 结果区分验收测试（issue #122，BT09）。

通过真实应用生命周期下的 HTTP 客户端验证：

- 成功任务返回的 ``run_id`` 可直接定位原只读结果接口的列表、详情、逐日、持仓、
  执行与平仓交易明细；断开数据库元数据与行情库后仍能完成复盘，六类结果产物
  在全部查询前后逐字节不变，隐藏任务状态文件不会被结果发现当作结果包；
- 由 CLI 发布的历史结果包保持纯结果语义：原结果接口可读且不补造任务记录，
  不存在的任务标识与路径形式标识返回 404，不会把标识解释成文件路径；
- 在结果根临时副本中移走或损坏已发布结果包后，原结果查询保留既有错误
  （缺失 404 / 损坏 409），任务记录仍保留曾经成功的 ``run_id``；
- 失败任务没有 ``run_id`` 与结果入口，不能从结果列表或按任务标识的结果接口
  查到；任务标识与结果标识都只做精确匹配，不会读取路径指向的文件。
"""

from __future__ import annotations

import asyncio
import json
import shutil
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.deps import get_db, get_market_store
from app.cli import backtest as cli
from app.core.config import get_settings
from app.domain.dual_ma_strategy import (
    DUAL_MA_LONG_STRATEGY_ID,
    DUAL_MA_LONG_STRATEGY_VERSION,
)
from app.main import create_app, lifespan
from app.services.backtest.package import (
    ARTIFACT_FILENAMES,
    MANIFEST_FILENAME,
)
from app.services.backtest.query import (
    BACKTEST_RESULT_CORRUPT,
    BACKTEST_RESULT_NOT_FOUND,
)
from app.services.backtest.task_service import (
    BACKTEST_TASK_EXECUTION_FAILED,
    BACKTEST_TASK_NOT_FOUND,
)
from app.services.backtest.task_store import TASK_STATE_FILENAME
from tests.test_cli_backtest import (
    _run_args,
    install_settings,
    seed_database,
)
from tests.test_cli_backtest_p0_acceptance import write_parent_spec_market

SUBMIT_URL = "/api/v1/backtest-tasks"
RESULTS_URL = "/api/v1/backtests"
HEADER = "Idempotency-Key"
TERMINAL = {"succeeded", "failed", "cancelled", "interrupted"}

_RESULT_DETAIL_SUFFIXES: tuple[tuple[str, dict[str, int] | None], ...] = (
    ("", None),
    ("/daily", {"page": 1, "page_size": 50}),
    ("/positions", {"page": 1, "page_size": 50}),
    ("/executions", {"page": 1, "page_size": 50}),
    ("/trades", {"page": 1, "page_size": 50}),
)


def _sample_a(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "strategy_id": "dual-ma-long",
        "strategy_version": "1",
        "strategy_parameters": {"fast_period": 5, "slow_period": 20},
        "instrument_key": "600000.XSHG",
        "start_date": "2024-01-01",
        "end_date": "2024-01-24",
        "initial_capital": "100000",
        "lookback_bars": 21,
        "risk_free_rate_annual": "0",
        "min_trade_unit": 100,
        "slippage": "0",
        "fee_per_unit": "0",
    }
    payload.update(overrides)
    return payload


def _cli_run_args(market_root: Path, output_root: Path) -> list[str]:
    return [
        *_run_args(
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
            price_tick="0.01",
            strategy_id=DUAL_MA_LONG_STRATEGY_ID,
            strategy_version=DUAL_MA_LONG_STRATEGY_VERSION,
        ),
        "--strategy-param",
        "fast_period=5",
        "--strategy-param",
        "slow_period=20",
    ]


@asynccontextmanager
async def _running_app(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    result_root: Path,
    market_root: Path,
    database_url: str,
    tasks_enabled: bool = True,
) -> AsyncIterator[Any]:
    """启动真实应用生命周期，并禁止请求作用域访问数据库与行情库。"""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("MARKET_ROOT", str(market_root))
    monkeypatch.setenv("BACKTEST_RESULT_ROOT", str(result_root))
    monkeypatch.setenv(
        "BACKTEST_TASKS_ENABLED", "true" if tasks_enabled else "false"
    )
    get_settings.cache_clear()
    application = create_app()

    async def forbidden_db() -> AsyncIterator[None]:
        raise AssertionError("回测任务与结果查询请求不应使用请求作用域数据库会话")
        yield  # pragma: no cover

    def forbidden_market_store() -> object:
        raise AssertionError("回测任务与结果查询请求不应使用请求作用域行情库")

    application.dependency_overrides[get_db] = forbidden_db
    application.dependency_overrides[get_market_store] = forbidden_market_store
    try:
        async with lifespan(application):
            yield application
    finally:
        get_settings.cache_clear()


def _client(application: Any) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=application),
        base_url="http://testserver",
    )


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


def _visible_entries(root: Path) -> list[str]:
    return sorted(p.name for p in root.iterdir() if not p.name.startswith("."))


def _artifact_bytes(package_dir: Path) -> dict[str, bytes]:
    return {
        path.name: path.read_bytes()
        for path in sorted(package_dir.iterdir(), key=lambda item: item.name)
        if path.is_file()
    }


def _assert_error(
    response: Any,
    *,
    status_code: int,
    code: str,
    request_id: str | None = None,
) -> None:
    assert response.status_code == status_code, response.text
    body = response.json()
    assert set(body) == {"error", "request_id"}
    assert body["error"]["code"] == code
    if request_id is not None:
        assert body["request_id"] == request_id
        assert response.headers["X-Request-ID"] == request_id


async def _assert_result_error(
    client: AsyncClient,
    run_id: str,
    *,
    status_code: int,
    code: str,
) -> None:
    """逐个核对详情、逐日、持仓、执行与平仓交易查询的错误码。"""
    for suffix, params in _RESULT_DETAIL_SUFFIXES:
        response = await client.get(f"{RESULTS_URL}/{run_id}{suffix}", params=params)
        _assert_error(response, status_code=status_code, code=code)


def _assert_path_like_not_interpreted(
    response: Any,
    *paths: Path,
) -> None:
    """含斜杠的路径形式标识不得命中路由、读取文件或回显本机路径。"""
    assert response.status_code == 404, response.text
    body = response.json()
    assert set(body) == {"error", "request_id"}
    assert body["error"]["code"] in {
        BACKTEST_TASK_NOT_FOUND,
        BACKTEST_RESULT_NOT_FOUND,
        "HTTP_404",
    }
    for path in paths:
        assert str(path) not in response.text


@pytest.mark.asyncio
async def test_successful_task_review_queries_are_offline_and_keep_artifacts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    market_root = tmp_path / "market"
    write_parent_spec_market(market_root)
    database_url = await asyncio.to_thread(seed_database, tmp_path)
    result_root = tmp_path / "results"
    result_root.mkdir()

    async with _running_app(
        tmp_path,
        monkeypatch,
        result_root=result_root,
        market_root=market_root,
        database_url=database_url,
    ) as application:
        async with _client(application) as client:
            submitted = await client.post(
                SUBMIT_URL,
                json=_sample_a(),
                headers={HEADER: "bt09-offline-review"},
            )
            assert submitted.status_code == 202
            accepted = submitted.json()
            task_id = accepted["task_id"]
            terminal = await _poll_terminal(client, task_id)
            assert terminal["status"] == "succeeded"
            run_id = terminal["run_id"]
            assert isinstance(run_id, str) and run_id

        visible = _visible_entries(result_root)
        assert len(visible) == 1
        package_dir = result_root / visible[0]
        artifacts_before = _artifact_bytes(package_dir)
        assert tuple(sorted(artifacts_before)) == tuple(sorted(ARTIFACT_FILENAMES))
        state_path = result_root / TASK_STATE_FILENAME
        assert state_path.is_file()
        state_before = state_path.read_bytes()

        # 断开元数据与行情：删除临时 SQLite 数据库与行情库后再只读复盘。
        database_path = tmp_path / "app.db"
        if database_path.exists():
            database_path.unlink()
        shutil.rmtree(market_root)

        async with _client(application) as client:
            listing = await client.get(
                RESULTS_URL, params={"page": 1, "page_size": 20}
            )
            assert listing.status_code == 200
            listing_body = listing.json()
            assert listing_body["total"] == 1
            assert [item["run_id"] for item in listing_body["items"]] == [run_id]

            detail = await client.get(f"{RESULTS_URL}/{run_id}")
            assert detail.status_code == 200
            detail_body = detail.json()
            assert detail_body["run_id"] == run_id
            assert detail_body["schema_version"] == 3
            assert detail_body["instrument_key"] == "600000.XSHG"
            assert detail_body["actual_sessions"]["session_count"] == 24

            daily = await client.get(
                f"{RESULTS_URL}/{run_id}/daily",
                params={"page": 1, "page_size": 50},
            )
            assert daily.status_code == 200
            daily_body = daily.json()
            assert daily_body["total"] == 24
            session_times = [item["as_of"] for item in daily_body["items"]]
            assert session_times == sorted(session_times)

            positions = await client.get(
                f"{RESULTS_URL}/{run_id}/positions",
                params={"page": 1, "page_size": 50},
            )
            assert positions.status_code == 200
            assert positions.json()["total"] >= 1

            executions = await client.get(
                f"{RESULTS_URL}/{run_id}/executions",
                params={"page": 1, "page_size": 50},
            )
            assert executions.status_code == 200
            execution_items = executions.json()["items"]
            assert len(execution_items) == 1
            opened = execution_items[0]
            assert opened["kind"] == "open"
            assert opened["price"] == "102"
            assert opened["session_ts"].startswith("2024-01-22T07:00:00")

            trades = await client.get(
                f"{RESULTS_URL}/{run_id}/trades",
                params={"page": 1, "page_size": 50},
            )
            assert trades.status_code == 200
            assert trades.json()["total"] == 0
            assert trades.json()["items"] == []

            task = await client.get(f"{SUBMIT_URL}/{task_id}")
            assert task.status_code == 200
            task_body = task.json()
            assert task_body["status"] == "succeeded"
            assert task_body["run_id"] == run_id
            assert task_body["error"] is None

        assert _artifact_bytes(package_dir) == artifacts_before
        assert state_path.read_bytes() == state_before
        assert _visible_entries(result_root) == visible


@pytest.mark.asyncio
async def test_cli_historical_package_is_reviewable_without_fabricating_tasks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root = tmp_path / "market"
    write_parent_spec_market(market_root)
    database_url = await asyncio.to_thread(seed_database, tmp_path)
    install_settings(
        monkeypatch,
        database_url=database_url,
        market_root=market_root,
    )
    result_root = tmp_path / "results"
    result_root.mkdir()

    exit_code = await asyncio.to_thread(
        cli.main, _cli_run_args(market_root, result_root)
    )
    assert exit_code == 0
    capsys.readouterr()

    visible = _visible_entries(result_root)
    assert len(visible) == 1
    package_dir = result_root / visible[0]
    manifest = json.loads(
        (package_dir / MANIFEST_FILENAME).read_text(encoding="utf-8")
    )
    run_id = manifest["run_id"]
    assert isinstance(run_id, str) and run_id
    artifacts_before = _artifact_bytes(package_dir)
    state_path = result_root / TASK_STATE_FILENAME
    assert not state_path.exists()

    # 断开行情与数据库后通过应用生命周期只读复盘 CLI 历史包。
    database_path = tmp_path / "app.db"
    if database_path.exists():
        database_path.unlink()
    shutil.rmtree(market_root)

    async with _running_app(
        tmp_path,
        monkeypatch,
        result_root=result_root,
        market_root=market_root,
        database_url=database_url,
    ) as application:
        async with _client(application) as client:
            listing = await client.get(
                RESULTS_URL, params={"page": 1, "page_size": 20}
            )
            assert listing.status_code == 200
            assert [item["run_id"] for item in listing.json()["items"]] == [run_id]

            for suffix, params in _RESULT_DETAIL_SUFFIXES:
                response = await client.get(
                    f"{RESULTS_URL}/{run_id}{suffix}", params=params
                )
                assert response.status_code == 200, response.text

            # 历史 CLI 结果没有任务记录：不会补造，也不把标识解释成路径。
            task_lookup = await client.get(
                f"{SUBMIT_URL}/{run_id}",
                headers={"X-Request-ID": "trace-cli-run-no-task"},
            )
            _assert_error(
                task_lookup,
                status_code=404,
                code=BACKTEST_TASK_NOT_FOUND,
                request_id="trace-cli-run-no-task",
            )
            assert str(tmp_path) not in task_lookup.text

            dot_response = await client.get(f"{SUBMIT_URL}/%2E%2E")
            _assert_error(
                dot_response,
                status_code=404,
                code=BACKTEST_TASK_NOT_FOUND,
            )

            absolute_response = await client.get(
                f"{SUBMIT_URL}/{quote(str(state_path), safe='')}"
            )
            _assert_path_like_not_interpreted(
                absolute_response, tmp_path, result_root, state_path
            )
            filename_response = await client.get(
                f"{SUBMIT_URL}/{TASK_STATE_FILENAME}"
            )
            _assert_error(
                filename_response,
                status_code=404,
                code=BACKTEST_TASK_NOT_FOUND,
            )

        assert not state_path.exists()
        assert _visible_entries(result_root) == visible
        assert _artifact_bytes(package_dir) == artifacts_before


@pytest.mark.asyncio
async def test_temp_copy_missing_or_corrupt_package_keeps_result_errors_and_task(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    market_root = tmp_path / "market"
    write_parent_spec_market(market_root)
    database_url = await asyncio.to_thread(seed_database, tmp_path)
    result_root = tmp_path / "results"
    result_root.mkdir()

    async with _running_app(
        tmp_path,
        monkeypatch,
        result_root=result_root,
        market_root=market_root,
        database_url=database_url,
    ) as application, _client(application) as client:
        submitted = await client.post(
            SUBMIT_URL,
            json=_sample_a(),
            headers={HEADER: "bt09-temp-copy"},
        )
        assert submitted.status_code == 202
        task_id = submitted.json()["task_id"]
        terminal = await _poll_terminal(client, task_id)
        assert terminal["status"] == "succeeded"
        run_id = terminal["run_id"]
        assert isinstance(run_id, str) and run_id

    package_name = _visible_entries(result_root)[0]
    original_artifacts = _artifact_bytes(result_root / package_name)
    state_path = result_root / TASK_STATE_FILENAME
    original_state = state_path.read_bytes()

    # 复制整个结果根（含隐藏任务状态）到临时副本，后续破坏只作用于副本。
    copy_root = tmp_path / "results-copy"
    shutil.copytree(result_root, copy_root)
    copy_package = copy_root / package_name

    async with _running_app(
        tmp_path,
        monkeypatch,
        result_root=copy_root,
        market_root=tmp_path / "missing-market",
        database_url=database_url,
        tasks_enabled=False,
    ) as application, _client(application) as client:
        moved = tmp_path / "moved-package"
        shutil.move(str(copy_package), str(moved))
        try:
            # 移走结果包：原结果查询保持既有 404，全部组合不受影响。
            await _assert_result_error(
                client,
                run_id,
                status_code=404,
                code=BACKTEST_RESULT_NOT_FOUND,
            )
            listing = await client.get(
                RESULTS_URL, params={"page": 1, "page_size": 20}
            )
            assert listing.status_code == 200
            assert listing.json()["total"] == 0
            assert listing.json()["items"] == []

            task = await client.get(f"{SUBMIT_URL}/{task_id}")
            assert task.status_code == 200
            body = task.json()
            assert body["status"] == "succeeded"
            assert body["run_id"] == run_id
            assert body["error"] is None
            assert body["recovery_required"] is False
        finally:
            shutil.move(str(moved), str(copy_package))

        # 损坏结果清单：原结果查询保持既有 409 损坏错误。
        (copy_package / MANIFEST_FILENAME).write_bytes(b"{not valid json")
        await _assert_result_error(
            client,
            run_id,
            status_code=409,
            code=BACKTEST_RESULT_CORRUPT,
        )
        listing = await client.get(
            RESULTS_URL, params={"page": 1, "page_size": 20}
        )
        assert listing.status_code == 200
        assert listing.json()["total"] == 0

        task = await client.get(f"{SUBMIT_URL}/{task_id}")
        assert task.status_code == 200
        body = task.json()
        assert body["status"] == "succeeded"
        assert body["run_id"] == run_id
        assert body["error"] is None

    # 原结果根与隐藏任务状态未被临时副本中的操作修改。
    assert _artifact_bytes(result_root / package_name) == original_artifacts
    assert state_path.read_bytes() == original_state


@pytest.mark.asyncio
async def test_failed_task_has_no_result_entry_and_identifiers_are_not_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    market_root = tmp_path / "market"
    write_parent_spec_market(market_root)
    database_url = await asyncio.to_thread(
        seed_database, tmp_path, insert=False
    )
    result_root = tmp_path / "results"
    result_root.mkdir()

    async with _running_app(
        tmp_path,
        monkeypatch,
        result_root=result_root,
        market_root=market_root,
        database_url=database_url,
    ) as application, _client(application) as client:
        # 数据库无合约元数据且省略 price_tick：受理后执行失败，不发布结果包。
        submitted = await client.post(
            SUBMIT_URL,
            json=_sample_a(),
            headers={HEADER: "bt09-failed-no-result"},
        )
        assert submitted.status_code == 202
        task_id = submitted.json()["task_id"]
        failed = await _poll_terminal(client, task_id)
        assert failed["status"] == "failed"
        assert failed["run_id"] is None
        assert failed["error"]["code"] == BACKTEST_TASK_EXECUTION_FAILED
        assert _visible_entries(result_root) == []

        state_path = result_root / TASK_STATE_FILENAME
        assert state_path.is_file()
        state_before = state_path.read_bytes()

        listing = await client.get(
            RESULTS_URL, params={"page": 1, "page_size": 20}
        )
        assert listing.status_code == 200
        assert listing.json()["total"] == 0
        assert listing.json()["items"] == []

        # 失败任务没有结果入口：按任务标识查结果接口只会得到既有 404。
        await _assert_result_error(
            client,
            task_id,
            status_code=404,
            code=BACKTEST_RESULT_NOT_FOUND,
        )
        task_still = await client.get(f"{SUBMIT_URL}/{task_id}")
        assert task_still.status_code == 200
        task_body = task_still.json()
        assert task_body["status"] == "failed"
        assert task_body["run_id"] is None

        # 标识只作精确匹配，不解释为文件路径，也不泄露本机路径。
        dot_response = await client.get(f"{SUBMIT_URL}/%2E%2E")
        _assert_error(
            dot_response,
            status_code=404,
            code=BACKTEST_TASK_NOT_FOUND,
        )
        absolute_task = await client.get(
            f"{SUBMIT_URL}/{quote(str(state_path), safe='')}"
        )
        _assert_path_like_not_interpreted(
            absolute_task, tmp_path, result_root, state_path
        )
        filename_task = await client.get(
            f"{SUBMIT_URL}/{TASK_STATE_FILENAME}"
        )
        _assert_error(
            filename_task,
            status_code=404,
            code=BACKTEST_TASK_NOT_FOUND,
        )

        absolute_result = await client.get(
            f"{RESULTS_URL}/{quote(str(state_path), safe='')}"
        )
        _assert_path_like_not_interpreted(
            absolute_result, tmp_path, result_root, state_path
        )
        filename_result = await client.get(
            f"{RESULTS_URL}/{TASK_STATE_FILENAME}"
        )
        _assert_error(
            filename_result,
            status_code=404,
            code=BACKTEST_RESULT_NOT_FOUND,
        )

        assert state_path.read_bytes() == state_before
