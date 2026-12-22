"""应用组合根接线测试。

HTTP 测试用依赖覆盖注入测试运行时；这里单独验证真实 ``lifespan`` 会创建
``EventBus`` / ``TradingRuntime`` / ``PersistenceService``，并检查 OpenAPI 已注册
行情与交易路径。
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

import app.main as main_module
from app.main import create_app, lifespan
from app.services.trading.persistence import PersistenceService
from app.services.trading.push import EventPushService
from app.services.trading.runtime import TradingRuntime


async def test_lifespan_creates_runtime_and_persistence() -> None:
    app = create_app()

    async with lifespan(app):
        runtime = app.state.runtime
        assert isinstance(runtime, TradingRuntime)
        assert isinstance(app.state.persistence, PersistenceService)
        assert app.state.event_bus is runtime.event_bus


def test_openapi_contains_market_and_trading_paths() -> None:
    paths = create_app().openapi()["paths"]

    assert "/api/v1/market/bars" in paths
    assert "/api/v1/market/overview" in paths
    assert "/api/v1/backtests/compare" in paths
    assert "/api/v1/backtests/{run_id}" in paths
    assert "/api/v1/backtests/{run_id}/daily" in paths
    assert "/api/v1/backtests/{run_id}/positions" in paths
    assert "/api/v1/backtests/{run_id}/executions" in paths
    assert "/api/v1/backtests/{run_id}/trades" in paths
    assert "/api/v1/orders" in paths
    assert "/api/v1/orders/{order_key}" in paths
    for resource in ("trades", "positions", "accounts", "contracts", "quotes"):
        assert f"/api/v1/{resource}" in paths


async def test_unhandled_error_keeps_trace_headers() -> None:
    """兜底 500 由最外层 ServerErrorMiddleware 生成，也必须带追踪头与 request_id。"""
    app = create_app()

    @app.get("/boom", include_in_schema=False)
    async def boom() -> None:
        raise RuntimeError("boom")

    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.get("/boom", headers={"X-Request-ID": "trace-boom"})

    assert response.status_code == 500
    assert response.headers["X-Request-ID"] == "trace-boom"
    assert float(response.headers["X-Process-Time"]) >= 0

    body = response.json()
    assert body["error"]["code"] == "INTERNAL_SERVER_ERROR"
    assert body["request_id"] == "trace-boom"


async def test_lifespan_cleanup_runs_all_steps_when_persistence_stop_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    async def failing_persistence_stop(self: PersistenceService) -> None:
        calls.append("persistence")
        raise RuntimeError("persistence flush failed")

    async def ok_push_stop(self: EventPushService) -> None:
        calls.append("push")

    async def ok_runtime_close(self: TradingRuntime) -> None:
        calls.append("runtime")

    async def ok_dispose_engine() -> None:
        calls.append("engine")

    monkeypatch.setattr(PersistenceService, "stop", failing_persistence_stop)
    monkeypatch.setattr(EventPushService, "stop", ok_push_stop)
    monkeypatch.setattr(TradingRuntime, "close", ok_runtime_close)
    monkeypatch.setattr(main_module, "dispose_engine", ok_dispose_engine)

    app = create_app()
    with pytest.raises(RuntimeError, match="persistence flush failed"):
        async with lifespan(app):
            pass

    assert calls == ["persistence", "push", "runtime", "engine"]


async def test_lifespan_cleanup_preserves_first_error_and_runs_rest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    async def ok_stop(self: object) -> None:
        calls.append("persistence")

    async def failing_push_stop(self: EventPushService) -> None:
        calls.append("push")
        raise RuntimeError("push stop failed")

    async def failing_runtime_close(self: TradingRuntime) -> None:
        calls.append("runtime")
        raise ValueError("runtime close failed")

    async def ok_dispose_engine() -> None:
        calls.append("engine")

    monkeypatch.setattr(PersistenceService, "stop", ok_stop)
    monkeypatch.setattr(EventPushService, "stop", failing_push_stop)
    monkeypatch.setattr(TradingRuntime, "close", failing_runtime_close)
    monkeypatch.setattr(main_module, "dispose_engine", ok_dispose_engine)

    app = create_app()
    with pytest.raises(RuntimeError, match="push stop failed"):
        async with lifespan(app):
            pass

    assert calls == ["persistence", "push", "runtime", "engine"]
