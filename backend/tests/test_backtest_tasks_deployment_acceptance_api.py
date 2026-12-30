"""只读部署与显式写入部署 HTTP 验收测试（issue #145，BT32）。

通过真实应用生命周期下的 HTTP 客户端验收两套启动配置：

- 默认只读部署（``BACKTEST_TASKS_ENABLED=false``、结果卷与行情卷只读）下，
  离线策略目录、配置预检与原七类只读结果查询仍可用，任务提交返回
  ``503 BACKTEST_TASKS_DISABLED`` 且不写任何文件，行情与结果目录内容及权限不变；
- 显式写入部署（``BACKTEST_TASKS_ENABLED=true``、仅结果卷可写、行情卷只读）下，
  任务可经 HTTP 提交并完成发布，结果包可由原只读接口复盘；正常停服后后台执行
  线程、工作数据库引擎、``MarketStore`` 与执行名额全部释放，行情目录保持只读
  且未被改写；
- OpenAPI 暴露任务工作流六个入口，配置说明、``.env.example`` 与 Compose 部署
  示例（默认只读与显式写入覆盖）与运行配置一致。
"""

from __future__ import annotations

import asyncio
import json
import stat
import threading
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

import app.main as main_module
from app.api.deps import get_db, get_market_store
from app.cli import backtest as cli
from app.core.config import Settings, get_settings
from app.domain.dual_ma_strategy import (
    DUAL_MA_LONG_STRATEGY_ID,
    DUAL_MA_LONG_STRATEGY_VERSION,
)
from app.main import create_app, lifespan
from app.services.backtest import task_execution as task_execution_module
from app.services.backtest.task_service import process_owned_task_ids
from app.services.backtest.task_store import (
    TASK_STATE_FILENAME,
    BacktestTaskStore,
)
from app.services.backtest.task_submission import (
    BACKTEST_TASKS_DISABLED,
    IDEMPOTENCY_KEY_HEADER,
)
from app.services.market_store import MarketStore
from tests.test_cli_backtest import _run_args, install_settings, seed_database
from tests.test_cli_backtest_p0_acceptance import write_parent_spec_market

SUBMIT_URL = "/api/v1/backtest-tasks"
VALIDATE_URL = "/api/v1/backtest-tasks/validate"
STRATEGIES_URL = "/api/v1/backtest-strategies"
RESULTS_URL = "/api/v1/backtests"
TERMINAL = {"succeeded", "failed", "cancelled", "interrupted"}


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
        "price_tick": "0.01",
        "slippage": "0",
        "fee_per_unit": "0",
    }
    payload.update(overrides)
    return payload


def _cli_args(market_root: Path, output_root: Path) -> list[str]:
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


def _tree_snapshot(root: Path) -> dict[str, tuple[int, bytes | None]]:
    """记录目录及其下所有条目的权限与字节内容（不写入任何文件）。"""
    snapshot: dict[str, tuple[int, bytes | None]] = {
        ".": (stat.S_IMODE(root.stat().st_mode), None)
    }
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        mode = stat.S_IMODE(path.stat().st_mode)
        content = None if path.is_dir() else path.read_bytes()
        snapshot[relative] = (mode, content)
    return snapshot


def _error(response: Any) -> dict[str, Any]:
    payload = response.json()
    assert isinstance(payload, dict)
    error = payload["error"]
    assert isinstance(error, dict)
    return error


def _visible_entries(root: Path) -> list[str]:
    return sorted(path.name for path in root.iterdir() if not path.name.startswith("."))


@asynccontextmanager
async def _deployment_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    tasks_enabled: bool,
    result_root: Path,
    market_root: Path,
    database_url: str,
) -> AsyncIterator[tuple[Any, AsyncClient]]:
    """按给定启动配置运行真实应用生命周期，并禁止请求作用域访问数据库 / 行情。"""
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
        raise AssertionError("部署验收请求不应使用请求作用域数据库会话")
        yield  # pragma: no cover

    def forbidden_market_store() -> object:
        raise AssertionError("部署验收请求不应使用请求作用域行情库")

    application.dependency_overrides[get_db] = forbidden_db
    application.dependency_overrides[get_market_store] = forbidden_market_store
    try:
        async with lifespan(application):
            transport = ASGITransport(app=application)
            async with AsyncClient(
                transport=transport,
                base_url="http://testserver",
            ) as client:
                yield application, client
    finally:
        get_settings.cache_clear()


async def _poll_terminal(
    client: AsyncClient,
    task_id: str,
    *,
    timeout: float = 20.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last: Any = None
    while time.monotonic() < deadline:
        response = await client.get(f"{SUBMIT_URL}/{task_id}")
        assert response.status_code == 200
        payload = response.json()
        last = payload
        if payload["status"] in TERMINAL:
            return payload
        await asyncio.sleep(0.02)
    raise AssertionError(f"任务未在超时内进入终态：{last!r}")


async def _assert_seven_result_queries(client: AsyncClient, run_id: str) -> None:
    responses = [
        await client.get(RESULTS_URL),
        await client.get(f"{RESULTS_URL}/{run_id}"),
        await client.get(f"{RESULTS_URL}/{run_id}/daily"),
        await client.get(f"{RESULTS_URL}/{run_id}/positions"),
        await client.get(f"{RESULTS_URL}/{run_id}/executions"),
        await client.get(f"{RESULTS_URL}/{run_id}/trades"),
        await client.get(
            f"{RESULTS_URL}/compare",
            params={"base_run_id": run_id, "candidate_run_id": run_id},
        ),
    ]
    for response in responses:
        assert response.status_code == 200, response.text


class _ResourceTracker:
    """记录任务执行期间创建与释放的数据库引擎、行情库资源。"""

    def __init__(self) -> None:
        self.market_stores: list[MarketStore] = []
        self.closed_market_stores: list[MarketStore] = []
        self.engines: list[Any] = []
        self.disposed_engines: list[Any] = []
        self.app_engine_disposals = 0

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        tracker = self

        class TrackingMarketStore(MarketStore):
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                super().__init__(*args, **kwargs)
                tracker.market_stores.append(self)

            def close(self) -> None:
                tracker.closed_market_stores.append(self)
                super().close()

        monkeypatch.setattr(task_execution_module, "MarketStore", TrackingMarketStore)
        real_create_engine = task_execution_module.create_async_engine

        def tracking_create_engine(*args: Any, **kwargs: Any) -> Any:
            engine = real_create_engine(*args, **kwargs)
            tracker.engines.append(engine)
            return engine

        monkeypatch.setattr(
            task_execution_module,
            "create_async_engine",
            tracking_create_engine,
        )
        real_dispose_engine = main_module.dispose_engine

        async def tracking_dispose_engine() -> None:
            tracker.app_engine_disposals += 1
            await real_dispose_engine()

        monkeypatch.setattr(main_module, "dispose_engine", tracking_dispose_engine)
        real_dispose = AsyncEngine.dispose

        async def tracking_dispose(
            engine: Any,
            *args: Any,
            **kwargs: Any,
        ) -> None:
            tracker.disposed_engines.append(engine)
            await real_dispose(engine, *args, **kwargs)

        monkeypatch.setattr(AsyncEngine, "dispose", tracking_dispose)

    def assert_released(self) -> None:
        assert self.app_engine_disposals == 1
        assert {id(store) for store in self.market_stores} == {
            id(store) for store in self.closed_market_stores
        }
        assert {id(engine) for engine in self.engines} <= {
            id(engine) for engine in self.disposed_engines
        }


@pytest.fixture(autouse=True)
def _reset_settings_cache() -> Iterator[None]:
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_default_read_only_deployment_keeps_reads_and_rejects_submit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    market_root = tmp_path / "market"
    write_parent_spec_market(market_root)
    database_url = await asyncio.to_thread(seed_database, tmp_path, insert=True)
    result_root = tmp_path / "results"
    install_settings(monkeypatch, database_url=database_url, market_root=market_root)
    assert (
        await asyncio.to_thread(cli.main, _cli_args(market_root, result_root)) == 0
    )
    directories = list(result_root.iterdir())
    assert len(directories) == 1
    manifest = json.loads(
        (directories[0] / "manifest.json").read_text(encoding="utf-8")
    )
    run_id = manifest["run_id"]
    assert isinstance(run_id, str) and run_id

    market_root.chmod(0o555)
    result_root.chmod(0o555)
    try:
        before_market = _tree_snapshot(market_root)
        before_result = _tree_snapshot(result_root)
        async with _deployment_client(
            tmp_path,
            monkeypatch,
            tasks_enabled=False,
            result_root=result_root,
            market_root=market_root,
            database_url=database_url,
        ) as (application, client):
            strategies = await client.get(STRATEGIES_URL)
            valid_preflight = await client.post(VALIDATE_URL, json=_sample_a())
            invalid_preflight = await client.post(
                VALIDATE_URL,
                json=_sample_a(lookback_bars=20),
            )
            submit = await client.post(
                SUBMIT_URL,
                json=_sample_a(),
                headers={IDEMPOTENCY_KEY_HEADER: "bt32-readonly-submit"},
            )
            task_list = await client.get(SUBMIT_URL)
            await _assert_seven_result_queries(client, run_id)

        assert strategies.status_code == 200, strategies.text
        strategy_items = strategies.json()["items"]
        assert any(
            item["strategy_id"] == DUAL_MA_LONG_STRATEGY_ID
            and item["strategy_version"] == DUAL_MA_LONG_STRATEGY_VERSION
            for item in strategy_items
        )
        assert valid_preflight.status_code == 200, valid_preflight.text
        assert valid_preflight.json()["required_lookback_bars"] == 21
        assert invalid_preflight.status_code == 422
        assert submit.status_code == 503
        assert _error(submit)["code"] == BACKTEST_TASKS_DISABLED
        assert task_list.status_code == 200, task_list.text
        assert task_list.json()["total"] == 0
        assert not hasattr(application.state, "backtest_task_executor")
        assert _visible_entries(result_root) == [directories[0].name]
        assert not (result_root / TASK_STATE_FILENAME).exists()
        assert _tree_snapshot(result_root) == before_result
        assert _tree_snapshot(market_root) == before_market
    finally:
        market_root.chmod(0o755)
        result_root.chmod(0o755)


@pytest.mark.asyncio
async def test_explicit_write_deployment_completes_task_stops_and_releases_resources(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    market_root = tmp_path / "market"
    write_parent_spec_market(market_root)
    database_url = await asyncio.to_thread(seed_database, tmp_path, insert=True)
    result_root = tmp_path / "results"
    result_root.mkdir()
    tracker = _ResourceTracker()
    tracker.install(monkeypatch)

    # 导入进程在写 pending 前退出，回测读者也不能清理它的备份。
    backups = market_root / "_meta" / "ingest_txn" / "backups"
    backups.mkdir(parents=True)
    (backups / "previous.parquet").write_bytes(b"previous partition")
    market_root.chmod(0o555)
    try:
        before_market = _tree_snapshot(market_root)
        async with _deployment_client(
            tmp_path,
            monkeypatch,
            tasks_enabled=True,
            result_root=result_root,
            market_root=market_root,
            database_url=database_url,
        ) as (application, client):
            executor = application.state.backtest_task_executor
            assert executor.accepting_submissions is True
            submitted = await client.post(
                SUBMIT_URL,
                json=_sample_a(),
                headers={IDEMPOTENCY_KEY_HEADER: "bt32-write"},
            )
            assert submitted.status_code == 202, submitted.text
            task_id = submitted.json()["task_id"]
            terminal = await _poll_terminal(client, task_id)
            assert terminal["status"] == "succeeded", terminal
            assert terminal["progress"] == {
                "completed_sessions": 24,
                "total_sessions": 24,
            }
            run_id = terminal["run_id"]
            assert isinstance(run_id, str) and run_id
            await _assert_seven_result_queries(client, run_id)
            detail = await client.get(f"{RESULTS_URL}/{run_id}")
            assert detail.json()["run_id"] == run_id
            assert (result_root / TASK_STATE_FILENAME).is_file()
            assert len(_visible_entries(result_root)) == 1
            assert _tree_snapshot(market_root) == before_market

        assert not hasattr(application.state, "backtest_task_executor")
        assert executor.accepting_submissions is False
        assert executor.is_stopping is True
        assert not any(
            thread.name == "backtest-task-executor" and thread.is_alive()
            for thread in threading.enumerate()
        )
        tracker.assert_released()
        assert len(tracker.market_stores) == 1
        assert process_owned_task_ids(result_root) == ()
        slot = BacktestTaskStore(result_root).try_acquire_execution_slot()
        assert slot is not None
        slot.release()
        assert _tree_snapshot(market_root) == before_market
        assert (result_root / TASK_STATE_FILENAME).is_file()
        assert len(_visible_entries(result_root)) == 1
    finally:
        market_root.chmod(0o755)


def _compose_volume_lines(text: str) -> list[str]:
    return [
        line.strip()[2:]
        for line in text.splitlines()
        if line.strip().startswith("- ") and "/data/" in line
    ]


def test_openapi_and_docs_match_deployment_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths = create_app().openapi()["paths"]
    workflow_paths = {
        STRATEGIES_URL: {"get"},
        VALIDATE_URL: {"post"},
        SUBMIT_URL: {"get", "post"},
        f"{SUBMIT_URL}/{{task_id}}": {"get"},
        f"{SUBMIT_URL}/{{task_id}}/cancel": {"post"},
    }
    for path, methods in workflow_paths.items():
        assert path in paths
        assert set(paths[path]) == methods
    assert sum(len(methods) for methods in workflow_paths.values()) == 6
    submit_operation = paths[SUBMIT_URL]["post"]
    assert submit_operation["responses"].keys() >= {"200", "202", "409", "422", "503"}
    header_parameters = [
        parameter
        for parameter in submit_operation.get("parameters", [])
        if parameter.get("in") == "header"
        and parameter.get("name") == IDEMPOTENCY_KEY_HEADER
    ]
    assert len(header_parameters) == 1
    assert header_parameters[0]["required"] is True
    read_paths = {
        RESULTS_URL,
        f"{RESULTS_URL}/{{run_id}}",
        f"{RESULTS_URL}/{{run_id}}/daily",
        f"{RESULTS_URL}/{{run_id}}/positions",
        f"{RESULTS_URL}/{{run_id}}/executions",
        f"{RESULTS_URL}/{{run_id}}/trades",
        f"{RESULTS_URL}/compare",
    }
    for path in read_paths:
        assert path in paths
        assert set(paths[path]) == {"get"}

    root = Path(__file__).resolve().parents[2]
    readme = (root / "README.md").read_text(encoding="utf-8")
    for path in workflow_paths:
        assert path in readme
    for path in read_paths:
        assert path in readme
    assert "docker compose -f docker-compose.yml -f docker-compose.tasks.yml up" in readme
    assert "默认只读" in readme and "显式写入" in readme
    assert "仅结果卷可写" in readme
    assert "行情卷保持只读" in readme

    env_example = (root / "backend" / ".env.example").read_text(encoding="utf-8")
    assert "# MARKET_ROOT=" in env_example
    assert "# BACKTEST_RESULT_ROOT=" in env_example
    assert "# BACKTEST_TASKS_ENABLED=false" in env_example

    compose = (root / "docker-compose.yml").read_text(encoding="utf-8")
    compose_volumes = _compose_volume_lines(compose)
    assert len(compose_volumes) == 2
    assert all(volume.endswith(":ro") for volume in compose_volumes)
    assert any(":/data/market:ro" in volume for volume in compose_volumes)
    assert any(":/data/backtest-results:ro" in volume for volume in compose_volumes)
    assert "BACKTEST_TASKS_ENABLED: \"true\"" not in compose

    tasks_compose = (root / "docker-compose.tasks.yml").read_text(encoding="utf-8")
    assert 'BACKTEST_TASKS_ENABLED: "true"' in tasks_compose
    tasks_volumes = _compose_volume_lines(tasks_compose)
    assert len(tasks_volumes) == 2
    assert any(":/data/market:ro" in volume for volume in tasks_volumes)
    assert any(":/data/backtest-results:rw" in volume for volume in tasks_volumes)
    assert not any(":/data/backtest-results:ro" in volume for volume in tasks_volumes)

    monkeypatch.delenv("BACKTEST_TASKS_ENABLED", raising=False)
    monkeypatch.delenv("BACKTEST_RESULT_ROOT", raising=False)
    monkeypatch.delenv("MARKET_ROOT", raising=False)
    defaults = Settings(_env_file=None)
    assert defaults.backtest_tasks_enabled is False
    assert defaults.backtest_result_root is None
    assert defaults.market_root == Path("D:/data/market")
