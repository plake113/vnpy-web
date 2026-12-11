"""行情订阅 HTTP 接口集成测试（``/api/v1/market/subscriptions``）。

覆盖：

- 订阅把 ``SubscribeRequest`` 送到网关，``instrument_key`` 由三元组派生；
- 重复订阅不拦截，幂等性由网关端口保证（两次调用都会到达网关）；
- 退订按路径里的 ``instrument_key`` 解析出合约与交易所；
- 网关未注册 → 404、合约键非法 → 400、请求体非法 → 422。
"""

from __future__ import annotations

import pytest
from httpx import AsyncClient

from app.services.trading.runtime import TradingRuntime
from tests.fakes import FakeGateway


@pytest.fixture
def gateway(runtime: TradingRuntime) -> FakeGateway:
    fake = FakeGateway(runtime)
    runtime.add_gateway(fake)
    return fake


async def test_subscribe_sends_request_to_gateway(
    client: AsyncClient,
    gateway: FakeGateway,
) -> None:
    response = await client.post(
        "/api/v1/market/subscriptions",
        json={"gateway_name": "FAKE", "symbol": "rb2410", "exchange": "SHFE"},
    )

    assert response.status_code == 204
    assert response.content == b""
    assert [item.instrument_key for item in gateway.subscriptions] == ["rb2410.SHFE"]


async def test_subscribe_is_not_deduplicated_by_service(
    client: AsyncClient,
    gateway: FakeGateway,
) -> None:
    payload = {"gateway_name": "FAKE", "symbol": "rb2410", "exchange": "SHFE"}

    first = await client.post("/api/v1/market/subscriptions", json=payload)
    second = await client.post("/api/v1/market/subscriptions", json=payload)

    assert first.status_code == second.status_code == 204
    assert len(gateway.subscriptions) == 2


async def test_subscribe_unknown_gateway(client: AsyncClient) -> None:
    response = await client.post(
        "/api/v1/market/subscriptions",
        json={"gateway_name": "NOPE", "symbol": "rb2410", "exchange": "SHFE"},
    )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "GATEWAY_NOT_FOUND"


@pytest.mark.parametrize(
    ("payload", "field"),
    [
        ({"gateway_name": "FA.KE", "symbol": "rb2410", "exchange": "SHFE"}, "gateway_name"),
        ({"gateway_name": "FAKE", "symbol": "", "exchange": "SHFE"}, "symbol"),
        ({"gateway_name": "FAKE", "symbol": "rb2410", "exchange": "UNKNOWN"}, "exchange"),
    ],
)
async def test_subscribe_validates_payload(
    client: AsyncClient,
    gateway: FakeGateway,
    payload: dict[str, str],
    field: str,
) -> None:
    response = await client.post("/api/v1/market/subscriptions", json=payload)

    assert response.status_code == 422
    body = response.json()
    assert body["error"]["code"] == "VALIDATION_ERROR"
    assert any(field in detail["loc"] for detail in body["error"]["details"])
    assert gateway.subscriptions == []


async def test_unsubscribe_parses_instrument_key(
    client: AsyncClient,
    gateway: FakeGateway,
) -> None:
    response = await client.delete(
        "/api/v1/market/subscriptions/rb2410.SHFE",
        params={"gateway_name": "FAKE"},
    )

    assert response.status_code == 204
    assert [item.instrument_key for item in gateway.unsubscriptions] == ["rb2410.SHFE"]


async def test_unsubscribe_invalid_instrument_key(
    client: AsyncClient,
    gateway: FakeGateway,
) -> None:
    response = await client.delete(
        "/api/v1/market/subscriptions/rb2410",
        params={"gateway_name": "FAKE"},
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "INVALID_INSTRUMENT_KEY"
    assert gateway.unsubscriptions == []


async def test_unsubscribe_unknown_gateway(client: AsyncClient) -> None:
    response = await client.delete(
        "/api/v1/market/subscriptions/rb2410.SHFE",
        params={"gateway_name": "NOPE"},
    )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "GATEWAY_NOT_FOUND"
