"""回测任务后台执行、发布核对与客户端断开查询验收测试（issue #121，BT08）。

通过真实应用生命周期下的 HTTP 客户端验证：

- 开启任务写入时应用自动启动后台执行器，不再要求测试注入：提交 A 在受理记录
  原子落盘并取得执行名额后返回 ``202``、任务详情与 ``Location``；提交客户端
  立即断开后，另一个客户端按 ``task_id`` 轮询可查到终态，未知任务返回 ``404``；
- 后台执行器不依赖请求作用域依赖：即使把请求层数据库 / 行情库依赖替换为一访问
  就失败，仍能独立创建数据库引擎读取合约元数据、独立打开并关闭行情库完成回测；
- 发布前状态文件保存预分配运行标识、预期 manifest 摘要与解析后的实际交易规格；
  原子发布并核对唯一完整 v3 结果包后才返回 ``succeeded`` 与 ``run_id``；成功结果
  可从原只读结果接口查到六类产物，以及第 22 个交易会话（2024-01-22）以 102
  开仓的唯一执行事件；
- 执行失败与发布失败均保留脱敏错误、不暴露 ``run_id`` 且释放名额；发布结果
  无法唯一核对（摘要被改 / 重复标识）时保持 ``publishing`` 与恢复标记，不暴露
  运行标识、不删除或覆盖原包；发布调用抛错但结果包已完整可核对时仍按成功处理。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import threading
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.deps import get_db, get_market_store
from app.core.config import get_settings
from app.main import create_app, lifespan
from app.services.backtest import task_execution as task_execution_module
from app.services.backtest.package import ARTIFACT_FILENAMES, MANIFEST_FILENAME
from app.services.backtest.task_execution import (
    PublishVerificationStatus,
    verify_published_package,
)
from app.services.backtest.task_service import (
    BACKTEST_TASK_EXECUTION_FAILED,
    BACKTEST_TASK_NOT_FOUND,
    BACKTEST_TASK_PUBLISH_FAILED,
    BACKTEST_TASK_PUBLISH_UNCONFIRMED,
    BACKTEST_TASK_RECOVERY_REQUIRED,
)
from app.services.backtest.task_store import (
    TASK_STATE_FILENAME,
    BacktestTaskPublishIntent,
    BacktestTaskStore,
)
from app.services.market_store import MarketStore
from tests.test_cli_backtest import seed_database
from tests.test_cli_backtest_p0_acceptance import write_parent_spec_market

SUBMIT_URL = "/api/v1/backtest-tasks"
RESULTS_URL = "/api/v1/backtests"
HEADER = "Idempotency-Key"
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
        "slippage": "0",
        "fee_per_unit": "0",
    }
    payload.update(overrides)
    return payload


@asynccontextmanager
async def _workflow_app(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    seed_metadata: bool = True,
    seed_market: Callable[[Path], None] = write_parent_spec_market,
) -> AsyncIterator[tuple[Any, Path, Path]]:
    market_root = tmp_path / "market"
    seed_market(market_root)
    database_url = await asyncio.to_thread(
        seed_database, tmp_path, insert=seed_metadata
    )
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
        raise AssertionError("任务提交与结果查询请求不应使用请求作用域行情库")

    application.dependency_overrides[get_db] = forbidden_db
    application.dependency_overrides[get_market_store] = forbidden_market_store

    try:
        async with lifespan(application):
            yield application, market_root, result_root
    finally:
        get_settings.cache_clear()


def _client(application: Any) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=application),
        base_url="http://testserver",
    )


def _visible_entries(root: Path) -> list[str]:
    return sorted(p.name for p in root.iterdir() if not p.name.startswith("."))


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


def _read_state(root: Path) -> dict[str, Any]:
    payload = json.loads((root / TASK_STATE_FILENAME).read_text(encoding="utf-8"))
    assert isinstance(payload, dict)
    return payload


async def test_http_submit_disconnect_poll_and_result_api_artifacts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stores: list[MarketStore] = []
    closed: list[MarketStore] = []

    class TrackingMarketStore(MarketStore):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            stores.append(self)

        def close(self) -> None:
            closed.append(self)
            super().close()

    monkeypatch.setattr(task_execution_module, "MarketStore", TrackingMarketStore)

    async with _workflow_app(tmp_path, monkeypatch) as (
        application,
        _market_root,
        result_root,
    ):
        async with _client(application) as submit_client:
            response = await submit_client.post(
                SUBMIT_URL,
                json=_sample_a(),
                headers={HEADER: "bt08-disconnect"},
            )
        # 提交客户端已立即关闭，不再参与后续轮询。
        assert response.status_code == 202
        accepted = response.json()
        task_id = accepted["task_id"]
        assert accepted["status"] == "accepted"
        assert accepted["stage"] is None
        assert accepted["run_id"] is None
        assert accepted["progress"] == {
            "completed_sessions": 0,
            "total_sessions": None,
        }
        assert response.headers["Location"] == f"/api/v1/backtest-tasks/{task_id}"
        assert "publish_intent" not in accepted

        async with _client(application) as poll_client:
            unknown = await poll_client.get(f"{SUBMIT_URL}/{'f' * 32}")
            assert unknown.status_code == 404
            assert unknown.json()["error"]["code"] == BACKTEST_TASK_NOT_FOUND

            terminal = await _poll_terminal(poll_client, task_id)
            assert terminal["status"] == "succeeded"
            assert terminal["stage"] == "publishing"
            assert terminal["run_id"]
            assert terminal["error"] is None
            assert terminal["recovery_required"] is False
            assert terminal["can_cancel"] is False
            assert terminal["started_at"] is not None
            assert terminal["finished_at"] is not None
            assert terminal["progress"] == {
                "completed_sessions": 24,
                "total_sessions": 24,
            }
            assert "publish_intent" not in terminal
            run_id = terminal["run_id"]

            visible = _visible_entries(result_root)
            assert len(visible) == 1
            package_dir = result_root / visible[0]
            assert sorted(p.name for p in package_dir.iterdir()) == sorted(
                ARTIFACT_FILENAMES
            )

            detail = await poll_client.get(f"{RESULTS_URL}/{run_id}")
            assert detail.status_code == 200
            detail_body = detail.json()
            assert detail_body["run_id"] == run_id
            assert detail_body["schema_version"] == 3
            assert detail_body["instrument_key"] == "600000.XSHG"
            assert detail_body["instrument_spec"]["price_tick"] == "0.01"
            assert (
                detail_body["instrument_spec"]["sources"]["price_tick"]
                == "metadata"
            )
            assert detail_body["actual_sessions"]["session_count"] == 24

            for suffix in ("daily", "positions", "executions", "trades"):
                response_suffix = await poll_client.get(
                    f"{RESULTS_URL}/{run_id}/{suffix}",
                    params={"page": 1, "page_size": 50},
                )
                assert response_suffix.status_code == 200
                assert response_suffix.json()["page"] == 1

            executions = await poll_client.get(
                f"{RESULTS_URL}/{run_id}/executions",
                params={"page": 1, "page_size": 50},
            )
            items = executions.json()["items"]
            assert len(items) == 1
            opened = items[0]
            assert opened["kind"] == "open"
            assert opened["session_ts"].startswith("2024-01-22T07:00:00")
            assert opened["price"] == "102"
            assert opened["instrument_key"] == "600000.XSHG"

            listing = await poll_client.get(RESULTS_URL, params={"page": 1, "page_size": 20})
            assert listing.status_code == 200
            assert [item["run_id"] for item in listing.json()["items"]] == [run_id]

        assert len(stores) == 1
        assert closed == stores

        state = _read_state(result_root)
        assert TASK_STATE_FILENAME not in visible
        record = state["tasks"][task_id]
        intent = record["publish_intent"]
        assert intent["run_id"] == run_id
        manifest_bytes = (package_dir / MANIFEST_FILENAME).read_bytes()
        assert intent["manifest_digest"] == hashlib.sha256(manifest_bytes).hexdigest()
        manifest = json.loads(manifest_bytes.decode("utf-8"))
        assert intent["instrument_spec"] == manifest["instrument_spec"]

        parsed_intent = BacktestTaskPublishIntent.from_payload(intent)
        matched = verify_published_package(result_root, parsed_intent)
        assert matched.status == PublishVerificationStatus.MATCHED

        duplicate = result_root / f"copy-{package_dir.name}"
        shutil.copytree(package_dir, duplicate)
        duplicated = verify_published_package(result_root, parsed_intent)
        assert duplicated.status == PublishVerificationStatus.UNCONFIRMED
        assert duplicated.reason is not None
        assert str(result_root) not in duplicated.reason
        shutil.rmtree(duplicate)

        manifest_path = package_dir / MANIFEST_FILENAME
        original_manifest = manifest_path.read_bytes()
        manifest_path.write_bytes(original_manifest + b" ")
        tampered = verify_published_package(result_root, parsed_intent)
        assert tampered.status == PublishVerificationStatus.UNCONFIRMED
        manifest_path.write_bytes(original_manifest)

        shutil.rmtree(package_dir)
        missing = verify_published_package(result_root, parsed_intent)
        assert missing.status == PublishVerificationStatus.NOT_FOUND


async def test_publish_intent_is_persisted_before_atomic_publish(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entered = threading.Event()
    release = threading.Event()
    real_publish = task_execution_module.publish_prepared_single_backtest

    def blocking_publish(prepared: Any, output_root: Path) -> Path:
        entered.set()
        if not release.wait(15):
            raise RuntimeError("等待测试释放发布阻塞超时")
        return real_publish(prepared, output_root)

    monkeypatch.setattr(
        task_execution_module,
        "publish_prepared_single_backtest",
        blocking_publish,
    )

    async with _workflow_app(tmp_path, monkeypatch) as (
        application,
        _market_root,
        result_root,
    ):
        try:
            async with _client(application) as client:
                response = await client.post(
                    SUBMIT_URL,
                    json=_sample_a(),
                    headers={HEADER: "bt08-publish-intent"},
                )
                assert response.status_code == 202
                task_id = response.json()["task_id"]
                assert await asyncio.to_thread(entered.wait, 10)

                task = await client.get(f"{SUBMIT_URL}/{task_id}")
                assert task.status_code == 200
                body = task.json()
                assert body["status"] == "publishing"
                assert body["stage"] == "publishing"
                assert body["run_id"] is None
                assert body["recovery_required"] is False
                assert body["error"] is None
                assert body["finished_at"] is None

                state = _read_state(result_root)
                intent = state["tasks"][task_id]["publish_intent"]
                assert intent is not None
                assert intent["run_id"]
                assert len(intent["manifest_digest"]) == 64
                spec = intent["instrument_spec"]
                assert spec["instrument_key"] == "600000.XSHG"
                assert spec["price_tick"] == "0.01"
                assert spec["min_trade_unit"] == 100
                assert spec["sources"] == {
                    "price_tick": "metadata",
                    "min_trade_unit": "preset",
                    "slippage": "preset",
                    "fee_per_unit": "preset",
                }
                assert _visible_entries(result_root) == []

                release.set()
                terminal = await _poll_terminal(client, task_id)
                assert terminal["status"] == "succeeded"
                assert terminal["run_id"] == intent["run_id"]
                visible = _visible_entries(result_root)
                assert len(visible) == 1
                package_dir = result_root / visible[0]
                manifest_bytes = (package_dir / MANIFEST_FILENAME).read_bytes()
                assert (
                    hashlib.sha256(manifest_bytes).hexdigest()
                    == intent["manifest_digest"]
                )
                manifest = json.loads(manifest_bytes.decode("utf-8"))
                assert manifest["instrument_spec"] == spec
        finally:
            release.set()


async def test_execution_failure_hides_run_id_and_releases_slot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _workflow_app(tmp_path, monkeypatch, seed_metadata=False) as (
        application,
        _market_root,
        result_root,
    ), _client(application) as client:
        # 省略 price_tick 且数据库无该标的元数据：运行时无法组装规格。
        failed_response = await client.post(
            SUBMIT_URL,
            json=_sample_a(),
            headers={HEADER: "bt08-exec-fail"},
        )
        assert failed_response.status_code == 202
        failed_task_id = failed_response.json()["task_id"]
        failed = await _poll_terminal(client, failed_task_id)
        assert failed["status"] == "failed"
        assert failed["stage"] == "preparing"
        assert failed["run_id"] is None
        assert failed["recovery_required"] is False
        assert failed["finished_at"] is not None
        assert failed["error"]["code"] == BACKTEST_TASK_EXECUTION_FAILED
        serialized = json.dumps(failed, ensure_ascii=False)
        assert str(tmp_path) not in serialized
        assert _visible_entries(result_root) == []

        # 名额已释放：显式给出 price_tick 的合法任务可以继续成功执行。
        success_response = await client.post(
            SUBMIT_URL,
            json=_sample_a(price_tick="0.01"),
            headers={HEADER: "bt08-after-failure"},
        )
        assert success_response.status_code == 202
        success_task_id = success_response.json()["task_id"]
        succeeded = await _poll_terminal(client, success_task_id)
        assert succeeded["status"] == "succeeded"
        assert succeeded["run_id"]
        assert len(_visible_entries(result_root)) == 1


async def test_publish_failure_without_package_is_failed_and_confirmed_package_succeeds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_publish = task_execution_module.publish_prepared_single_backtest

    async with _workflow_app(tmp_path, monkeypatch) as (
        application,
        _market_root,
        result_root,
    ), _client(application) as client:
        def raise_before_publish(prepared: Any, output_root: Path) -> Path:
            raise OSError("simulated publish failure")

        monkeypatch.setattr(
            task_execution_module,
            "publish_prepared_single_backtest",
            raise_before_publish,
        )
        response = await client.post(
            SUBMIT_URL,
            json=_sample_a(),
            headers={HEADER: "bt08-publish-fail"},
        )
        assert response.status_code == 202
        task_id = response.json()["task_id"]
        failed = await _poll_terminal(client, task_id)
        assert failed["status"] == "failed"
        assert failed["stage"] == "publishing"
        assert failed["run_id"] is None
        assert failed["recovery_required"] is False
        assert failed["error"]["code"] == BACKTEST_TASK_PUBLISH_FAILED
        assert "simulated publish failure" not in json.dumps(
            failed, ensure_ascii=False
        )
        assert _visible_entries(result_root) == []

        def publish_then_raise(prepared: Any, output_root: Path) -> Path:
            real_publish(prepared, output_root)
            raise OSError("simulated error after atomic publish")

        monkeypatch.setattr(
            task_execution_module,
            "publish_prepared_single_backtest",
            publish_then_raise,
        )
        response2 = await client.post(
            SUBMIT_URL,
            json=_sample_a(),
            headers={HEADER: "bt08-publish-confirmed"},
        )
        assert response2.status_code == 202
        task_id2 = response2.json()["task_id"]
        succeeded = await _poll_terminal(client, task_id2)
        assert succeeded["status"] == "succeeded"
        assert succeeded["run_id"]
        assert succeeded["error"] is None
        assert len(_visible_entries(result_root)) == 1


async def test_unconfirmed_publish_keeps_publishing_recovery_without_run_id(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_publish = task_execution_module.publish_prepared_single_backtest

    def publish_and_tamper(prepared: Any, output_root: Path) -> Path:
        directory = real_publish(prepared, output_root)
        manifest = directory / MANIFEST_FILENAME
        manifest.write_bytes(manifest.read_bytes() + b"\n")
        return directory

    monkeypatch.setattr(
        task_execution_module,
        "publish_prepared_single_backtest",
        publish_and_tamper,
    )

    result_root_holder: list[Path] = []
    async with _workflow_app(tmp_path, monkeypatch) as (
        application,
        _market_root,
        result_root,
    ):
        result_root_holder.append(result_root)
        async with _client(application) as client:
            response = await client.post(
                SUBMIT_URL,
                json=_sample_a(),
                headers={HEADER: "bt08-publish-unconfirmed"},
            )
            assert response.status_code == 202
            task_id = response.json()["task_id"]
            deadline = time.monotonic() + 20
            body: dict[str, Any] = {}
            while time.monotonic() < deadline:
                current = await client.get(f"{SUBMIT_URL}/{task_id}")
                assert current.status_code == 200
                body = current.json()
                if body["recovery_required"]:
                    break
                await asyncio.sleep(0.02)
            else:
                raise AssertionError(f"任务未进入发布待核对状态：{body!r}")

            assert body["status"] == "publishing"
            assert body["stage"] == "publishing"
            assert body["run_id"] is None
            assert body["recovery_required"] is True
            assert body["finished_at"] is None
            assert body["error"]["code"] == BACKTEST_TASK_PUBLISH_UNCONFIRMED
            assert body["error"]["details"]["reason"]
            assert str(result_root) not in json.dumps(body, ensure_ascii=False)

            state = _read_state(result_root)
            record = state["tasks"][task_id]
            assert record["publish_intent"] is not None
            assert record["run_id"] is None
            visible = _visible_entries(result_root)
            assert len(visible) == 1
            package_dir = result_root / visible[0]
            assert sorted(p.name for p in package_dir.iterdir()) == sorted(
                ARTIFACT_FILENAMES
            )
            assert (package_dir / MANIFEST_FILENAME).read_bytes().endswith(b"\n")

            blocked = await client.post(
                SUBMIT_URL,
                json=_sample_a(),
                headers={HEADER: "bt08-while-unconfirmed"},
            )
            assert blocked.status_code == 503
            assert blocked.json()["error"]["code"] == BACKTEST_TASK_RECOVERY_REQUIRED
            assert (
                blocked.json()["error"]["details"]["active_task_id"]
                == task_id
            )

    # 应用关闭后工作线程停止并释放为待核对任务保留的本地名额。
    slot = BacktestTaskStore(result_root_holder[0]).try_acquire_execution_slot()
    assert slot is not None
    slot.release()
