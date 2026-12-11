"""WebSocket 推送端点的传输层测试。

为什么不用 ``starlette.testclient`` 的 ``websocket_connect``：starlette 1.10 的
``WebSocketTestSession`` 在退出时先发 ``websocket.disconnect``、紧接着取消应用任务，
应用来不及处理缓冲中的 disconnect 就被取消（实测：极简 echo 应用能过，本端点会收到
``CancelledError``）。为避免测试脚手架本身的竞态，这里用一个按剧本投递消息的假 socket
直接驱动 ``trading_stream``，并另有一条路由注册断言盯着真实应用。

覆盖：

- ``ready`` 帧字段（连接号、可用 topic、心跳间隔、UTC 时间）；
- 订阅后收到事件帧，``data`` 是完整委托快照；
- 未知 topic / 未知 action / 非法 JSON 各回错误帧且连接继续可用；
- 退订后不再推事件；
- 空闲时按 ``heartbeat_interval`` 发心跳；
- 连接结束从推送服务注销；组合根缺失时用 1013 拒绝。
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from starlette.routing import WebSocketRoute
from starlette.websockets import WebSocketDisconnect

from app.api.v1.endpoints import ws as ws_module
from app.core.events import EventBus, Topics
from app.domain.enums import Direction, Exchange, Offset, OrderType, Status
from app.domain.orders import OrderData
from app.services.trading.push import EventPushService


class FakeWebSocket:
    """按剧本投递消息的 WebSocket 替身：记录发出的帧，不做真实 IO。

    每个剧本项之间留一点间隔，让发送循环有机会把上一帧发出；否则接收循环可以
    一口气跑完（``Queue.get`` 不必然让出控制权），连接在 ready 发出前就结束。
    """

    #: 剧本项之间的间隔（秒）
    DELAY = 0.02

    def __init__(self, push: EventPushService | None, *incoming: object) -> None:
        self.app = SimpleNamespace(state=SimpleNamespace(push=push))
        self.sent: list[dict[str, Any]] = []
        self.accepted = False
        self.closed_with: int | None = None
        self._inbox: asyncio.Queue[object] = asyncio.Queue()
        for item in incoming:
            self._inbox.put_nowait(item)

    async def accept(self) -> None:
        self.accepted = True

    async def receive_json(self) -> Any:
        await asyncio.sleep(self.DELAY)
        item = await self._inbox.get()
        if isinstance(item, BaseException):
            raise item
        return item

    async def send_json(self, data: dict[str, Any]) -> None:
        self.sent.append(data)

    async def close(self, code: int = 1000) -> None:
        self.closed_with = code

    def frames(self, frame_type: str) -> list[dict[str, Any]]:
        return [frame for frame in self.sent if frame["type"] == frame_type]


async def until(predicate: Callable[[], bool], timeout: float = 2.0) -> None:
    """轮询等待条件成立（避免依赖固定 sleep 时长）。"""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError("等待条件超时")
        await asyncio.sleep(0.005)


def make_order(order_id: str = "0001") -> OrderData:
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
        status=Status.SUBMITTING,
        datetime=datetime(2024, 1, 2, 1, 30, tzinfo=UTC),
        reference="test",
    )


@pytest.fixture
def bus() -> EventBus:
    return EventBus()


@pytest.fixture
def push(bus: EventBus) -> EventPushService:
    return EventPushService(bus)


async def test_ready_subscribe_event_and_cleanup(
    bus: EventBus,
    push: EventPushService,
) -> None:
    socket = FakeWebSocket(
        push,
        {"action": "subscribe", "topics": ["order"]},
        WebSocketDisconnect(),
    )
    task = asyncio.create_task(ws_module.trading_stream(socket))

    await until(lambda: bool(socket.frames("subscription")))
    assert socket.accepted
    ready = socket.sent[0]
    assert ready["type"] == "ready"
    assert ready["topics"] == []
    assert "order" in ready["topics_available"]
    assert ready["server_time"].endswith("+00:00")
    assert ready["connection_id"]
    assert socket.frames("subscription")[0] == {"type": "subscription", "topics": ["order"]}

    await bus.publish(Topics.ORDER.scoped("FAKE.0001"), make_order())
    await until(lambda: bool(socket.frames("event")))

    await task
    assert push.connection_count == 0


async def test_event_frame_carries_full_snapshot(
    bus: EventBus,
    push: EventPushService,
) -> None:
    socket = FakeWebSocket(
        push,
        {"action": "subscribe", "topics": ["order"]},
        WebSocketDisconnect(),
    )
    task = asyncio.create_task(ws_module.trading_stream(socket))
    await until(lambda: bool(socket.frames("subscription")))

    await bus.publish(Topics.ORDER, make_order("0002"))
    await until(lambda: bool(socket.frames("event")))
    await task

    frame = socket.frames("event")[0]
    assert frame["topic"] == "order"
    assert frame["data"]["order_key"] == "FAKE.0002"
    assert frame["data"]["instrument_key"] == "rb2410.SHFE"
    assert frame["data"]["status"] == "SUBMITTING"
    assert frame["data"]["reference"] == "test"
    assert frame["sent_at"].endswith("+00:00")


async def test_error_frames_keep_connection_usable(push: EventPushService) -> None:
    socket = FakeWebSocket(
        push,
        {"action": "subscribe", "topics": ["nope"]},
        {"action": "ping"},
        ValueError("bad json"),
        {"action": "subscribe", "topics": ["order"]},
        WebSocketDisconnect(),
    )
    task = asyncio.create_task(ws_module.trading_stream(socket))

    await until(lambda: bool(socket.frames("subscription")))
    await task

    assert [frame["code"] for frame in socket.frames("error")] == [
        "UNKNOWN_TOPIC",
        "UNKNOWN_ACTION",
        "BAD_FRAME",
    ]
    assert socket.frames("subscription")[-1] == {"type": "subscription", "topics": ["order"]}
    assert socket.closed_with is None


async def test_unsubscribe_stops_event_delivery(
    bus: EventBus,
    push: EventPushService,
) -> None:
    socket = FakeWebSocket(
        push,
        {"action": "subscribe", "topics": ["order"]},
        {"action": "unsubscribe", "topics": ["order"]},
        WebSocketDisconnect(),
    )
    task = asyncio.create_task(ws_module.trading_stream(socket))

    def unsubscribed() -> bool:
        subscriptions = socket.frames("subscription")
        return bool(subscriptions) and subscriptions[-1]["topics"] == []

    await until(unsubscribed)
    await bus.publish(Topics.ORDER, make_order("0003"))
    await asyncio.sleep(0.05)
    await task

    assert socket.frames("event") == []


async def test_heartbeat_when_idle(
    push: EventPushService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ws_module, "HEARTBEAT_INTERVAL", 0.01)
    socket = FakeWebSocket(push, WebSocketDisconnect())
    task = asyncio.create_task(ws_module.trading_stream(socket))

    await until(lambda: bool(socket.frames("heartbeat")))
    await task

    assert socket.sent[0]["heartbeat_interval"] == 0.01
    assert socket.frames("heartbeat")[0]["server_time"].endswith("+00:00")


async def test_missing_push_closes_with_1013() -> None:
    socket = FakeWebSocket(None)

    await ws_module.trading_stream(socket)

    assert socket.accepted is False
    assert socket.closed_with == 1013


def test_ws_route_declares_websocket_path() -> None:
    ws_routes = [route for route in ws_module.router.routes if isinstance(route, WebSocketRoute)]

    assert [route.path for route in ws_routes] == ["/ws"]
