"""下单 / 撤单 HTTP 接口集成测试（``/api/v1/orders`` 的写操作）。

覆盖：

- 下单返回 ``order_keys``，网关收到领域请求并回报委托状态；
- 开平转换把一条请求展开成多条时，全部键都返回；
- 网关未注册 → 404、转换后为空 → 409；
- 撤单只凭 ``order_key``：网关名从键解析，合约从 OMS 取，未命中回落 DB；
- 键格式非法 → 400、委托不存在 → 404；
- 请求体校验（数量、网关名）。
"""

from __future__ import annotations

from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.crud.trading import save_orders
from app.domain.enums import (
    Direction,
    Exchange,
    Offset,
    OrderType,
    Status,
)
from app.domain.orders import OrderData, OrderRequest
from app.services.trading.runtime import TradingRuntime
from tests.fakes import FakeGateway


def order_payload(**overrides: object) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "gateway_name": "FAKE",
        "symbol": "rb2410",
        "exchange": "SHFE",
        "direction": "LONG",
        "type": "LIMIT",
        "volume": 2,
        "price": 3500,
        "offset": "OPEN",
    }
    payload.update(overrides)
    return payload


def make_order(order_id: str = "0007") -> OrderData:
    return OrderData(
        gateway_name="FAKE",
        symbol="rb2410",
        exchange=Exchange.SHFE,
        order_id=order_id,
        type=OrderType.LIMIT,
        direction=Direction.LONG,
        offset=Offset.OPEN,
        price=3500,
        volume=2,
        status=Status.NOTTRADED,
    )


@pytest.fixture
def gateway(runtime: TradingRuntime) -> FakeGateway:
    fake = FakeGateway(runtime)
    runtime.add_gateway(fake)
    return fake


async def test_create_order_returns_order_key_and_pushes_status(
    client: AsyncClient,
    runtime: TradingRuntime,
    gateway: FakeGateway,
) -> None:
    response = await client.post("/api/v1/orders", json=order_payload(volume=3, price=3499))

    assert response.status_code == 201
    assert response.json() == {"gateway_name": "FAKE", "order_keys": ["FAKE.0001"]}

    assert len(gateway.sent) == 1
    sent = gateway.sent[0]
    assert sent.instrument_key == "rb2410.SHFE"
    assert sent.volume == 3
    assert sent.price == 3499

    cached = runtime.oms.get_order("FAKE.0001")
    assert cached is not None
    assert cached.status is Status.SUBMITTING


async def test_create_order_returns_all_converted_keys(
    client: AsyncClient,
    runtime: TradingRuntime,
    gateway: FakeGateway,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def split(request: OrderRequest, gateway_name: str) -> list[OrderRequest]:
        assert gateway_name == "FAKE"
        return [request, request]

    monkeypatch.setattr(runtime.oms, "convert_order_request", split)

    response = await client.post("/api/v1/orders", json=order_payload(offset="CLOSE"))

    assert response.status_code == 201
    assert response.json()["order_keys"] == ["FAKE.0001", "FAKE.0002"]
    assert len(gateway.sent) == 2


async def test_create_order_rejects_empty_conversion(
    client: AsyncClient,
    runtime: TradingRuntime,
    gateway: FakeGateway,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(runtime.oms, "convert_order_request", lambda request, name: [])

    response = await client.post("/api/v1/orders", json=order_payload(offset="CLOSE"))

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "INSUFFICIENT_POSITION"
    assert gateway.sent == []


async def test_create_order_unknown_gateway(
    client: AsyncClient,
    runtime: TradingRuntime,
) -> None:
    response = await client.post("/api/v1/orders", json=order_payload())

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "GATEWAY_NOT_FOUND"


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"volume": 0}, "volume"),
        ({"price": -1}, "price"),
        ({"gateway_name": "FA.KE"}, "gateway_name"),
        ({"direction": "SIDEWAYS"}, "direction"),
    ],
)
async def test_create_order_validates_payload(
    client: AsyncClient,
    gateway: FakeGateway,
    overrides: dict[str, object],
    field: str,
) -> None:
    response = await client.post("/api/v1/orders", json=order_payload(**overrides))

    assert response.status_code == 422
    body = response.json()
    assert body["error"]["code"] == "VALIDATION_ERROR"
    assert any(field in detail["loc"] for detail in body["error"]["details"])
    assert gateway.sent == []


async def test_cancel_order_uses_oms_snapshot(
    client: AsyncClient,
    runtime: TradingRuntime,
    gateway: FakeGateway,
) -> None:
    runtime.oms.update_order(make_order("0001"))

    response = await client.delete("/api/v1/orders/FAKE.0001")

    assert response.status_code == 204
    assert response.content == b""
    assert len(gateway.cancelled) == 1
    cancel = gateway.cancelled[0]
    assert cancel.order_id == "0001"
    assert cancel.instrument_key == "rb2410.SHFE"


async def test_cancel_order_falls_back_to_database(
    client: AsyncClient,
    gateway: FakeGateway,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        await save_orders(session, [make_order("0007")])
        await session.commit()

    response = await client.delete("/api/v1/orders/FAKE.0007")

    assert response.status_code == 204
    assert gateway.cancelled[0].order_id == "0007"


async def test_cancel_order_not_found_and_invalid_key(
    client: AsyncClient,
    gateway: FakeGateway,
) -> None:
    missing = await client.delete("/api/v1/orders/FAKE.9999")
    invalid = await client.delete("/api/v1/orders/nope")

    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "ORDER_NOT_FOUND"
    assert invalid.status_code == 400
    assert invalid.json()["error"]["code"] == "INVALID_ORDER_KEY"
    assert gateway.cancelled == []
