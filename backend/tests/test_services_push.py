"""推送服务（``EventPushService`` / ``PushChannel``）单元测试。

覆盖：

- 事件按连接过滤，只缓存已订阅的 topic；
- 同一业务键合并为最新一条（控制事件是全量快照）；
- 控制帧优先于业务事件；
- 事件经总线到达（范围主题 → 不带范围的订阅）；
- 缓冲有界：事件数超过上限时丢最旧，控制帧同理；
- 退订后不再投递，``stop`` 清空连接表。
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.core.events import EventBus, Topics
from app.domain.enums import Direction, Exchange, Offset, OrderType, Status
from app.domain.orders import OrderData
from app.services.trading.push import _MAX_CONTROL, _MAX_PENDING, EventPushService


def make_order(order_id: str = "0001", *, status: Status = Status.SUBMITTING) -> OrderData:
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
        status=status,
        datetime=datetime(2024, 1, 2, 1, 30, tzinfo=UTC),
    )


@pytest.fixture
def bus() -> EventBus:
    return EventBus()


@pytest.fixture
def service(bus: EventBus) -> EventPushService:
    return EventPushService(bus)


async def test_offer_requires_subscription(service: EventPushService) -> None:
    channel = service.attach()

    channel.offer("order", make_order())

    assert channel.pending_count == 0
    assert await channel.next_frame(timeout=0.01) is None


async def test_offer_returns_event_frame(service: EventPushService) -> None:
    channel = service.attach()
    channel.subscribe(["order"])
    order = make_order()

    channel.offer("order", order)
    frame = await channel.next_frame(timeout=0.01)

    assert frame is not None
    assert frame.kind == "event"
    assert frame.topic == "order"
    assert frame.data is order


async def test_same_business_key_is_conflated(service: EventPushService) -> None:
    channel = service.attach()
    channel.subscribe(["order"])

    channel.offer("order", make_order(status=Status.SUBMITTING))
    latest = make_order(status=Status.ALLTRADED)
    channel.offer("order", latest)

    assert channel.pending_count == 1
    frame = await channel.next_frame(timeout=0.01)
    assert frame is not None
    assert frame.data is latest
    assert await channel.next_frame(timeout=0.01) is None


async def test_control_frames_come_first(service: EventPushService) -> None:
    channel = service.attach()
    channel.subscribe(["order"])
    channel.offer("order", make_order())
    channel.push_control({"type": "subscription", "topics": ["order"]})

    first = await channel.next_frame(timeout=0.01)
    second = await channel.next_frame(timeout=0.01)

    assert first is not None and first.kind == "control"
    assert first.data == {"type": "subscription", "topics": ["order"]}
    assert second is not None and second.kind == "event"


async def test_bus_publishes_scoped_topic_to_channel(
    bus: EventBus,
    service: EventPushService,
) -> None:
    channel = service.attach()
    channel.subscribe(["order"])

    await bus.publish(Topics.ORDER.scoped("FAKE.0001"), make_order())

    frame = await channel.next_frame(timeout=0.01)
    assert frame is not None
    assert frame.topic == "order"
    assert frame.data.order_key == "FAKE.0001"


async def test_unsubscribe_stops_delivery(service: EventPushService) -> None:
    channel = service.attach()
    channel.subscribe(["order", "trade"])
    channel.unsubscribe(["order"])

    channel.offer("order", make_order())

    assert channel.topics == frozenset({"trade"})
    assert channel.pending_count == 0


async def test_pending_buffer_is_bounded(service: EventPushService) -> None:
    channel = service.attach()
    channel.subscribe(["order"])

    for index in range(_MAX_PENDING + 5):
        channel.offer("order", make_order(f"{index:06d}"))

    assert channel.pending_count == _MAX_PENDING


async def test_control_buffer_is_bounded(service: EventPushService) -> None:
    channel = service.attach()

    for index in range(_MAX_CONTROL + 5):
        channel.push_control({"type": "error", "code": str(index), "message": ""})

    drained = 0
    while await channel.next_frame(timeout=0.01) is not None:
        drained += 1

    assert drained == _MAX_CONTROL


async def test_channel_is_registered_and_detached(service: EventPushService) -> None:
    first = service.attach()
    second = service.attach()

    assert service.connection_count == 2
    assert first.connection_id != second.connection_id

    service.detach(first)
    assert service.connection_count == 1

    service.detach(first)  # 重复调用安全
    assert service.connection_count == 1


async def test_stop_unsubscribes_and_clears(
    bus: EventBus,
    service: EventPushService,
) -> None:
    channel = service.attach()
    channel.subscribe(["order"])

    await service.stop()
    await bus.publish(Topics.ORDER, make_order())

    assert service.connection_count == 0
    assert channel.pending_count == 0
