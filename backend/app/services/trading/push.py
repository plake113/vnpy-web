"""交易事件推送通道：把总线上的控制事件扇出到 WebSocket 连接。

来源：vnpy 4.5.0 ``vnpy/rpc/server.py`` 的 ``RpcServer.publish`` 与
``vnpy/rpc/client.py`` 的 ``subscribe_topic`` / ``callback``（MIT License，© Xiaoyou Chen）。
原版是 ZeroMQ PUB 的单向广播：一条 topic 一帧 pickle，订阅靠 ZMQ 前缀匹配。
Web 端保留语义（服务端推、客户端按 topic 订阅），实现按浏览器与 asyncio 的约束重写：

1. **不阻塞发布方**：``EventBus.publish`` 是内联 ``await``，订阅者若直接 ``await`` 慢客户端，
   下单回报就会等浏览器读完才继续。这里只写内存字典 + ``Event.set()``，从不 await 客户端。
2. **合并而不是排队**：控制事件都是**全量快照**（``OrderData`` 不是增量），因此同一业务键
   只保留最后一条；连接慢时自然收敛到最新状态，不会积压历史。
3. **有界**：待发缓冲超过上限时丢最旧的键并记 warning，避免离线连接吃满内存。
4. **按连接过滤**：订阅集合是连接级的（vnpy 的 PUB 是全局流，所有 client 收同一份），
   每个连接只缓存自己订阅的 topic。

刻意不做：ack / 重试 / 落盘队列 / 跨进程广播。单 worker 下都不需要；多 worker 会各推各的
（与 OMS 进程内缓存同一限制）。断线期间丢掉的帧不补发——控制事件是全量快照，
重连后走 HTTP 拉一次全量即可（见 ``docs`` 里的 WS 契约说明）。

本模块只管缓冲与扇出，**不碰 WebSocket、不做 JSON 序列化**：传输与契约在
``app/api/v1/endpoints/ws.py``，这里只交还领域对象。
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections import deque
from dataclasses import dataclass
from typing import Any, Literal

from app.core.events import Event, EventBus, EventTopic, Topics

__all__ = [
    "PushChannel",
    "PushFrame",
    "EventPushService",
    "TOPIC_KEYS",
    "TOPIC_NAMES",
]

logger = logging.getLogger(__name__)

#: 对外 topic 名 → 总线主题。对外用领域词（``order``），不暴露 ``eOrder`` 这类遗留前缀。
_TOPIC_NAMES: dict[EventTopic, str] = {
    Topics.ORDER: "order",
    Topics.TRADE: "trade",
    Topics.POSITION: "position",
    Topics.ACCOUNT: "account",
    Topics.CONTRACT: "contract",
    Topics.QUOTE: "quote",
}

#: 对外 topic 名 → 业务键属性名。用于同键合并：同一笔委托只保留最新快照。
TOPIC_KEYS: dict[str, str] = {
    "order": "order_key",
    "trade": "trade_key",
    "position": "position_key",
    "account": "account_key",
    "contract": "instrument_key",
    "quote": "quote_key",
}

#: 可订阅的 topic 名（顺序稳定，便于客户端展示）。
TOPIC_NAMES: tuple[str, ...] = tuple(TOPIC_KEYS)

#: 单连接待发事件上限（按「topic + 业务键」计）。控制事件量级下正常远达不到。
_MAX_PENDING = 5_000
#: 单连接待发控制帧上限；控制帧由客户端自己触发，正常不会堆积。
_MAX_CONTROL = 100


@dataclass(frozen=True, slots=True)
class PushFrame:
    """一帧待发内容。

    - ``kind="event"``：``topic`` 是领域 topic 名，``data`` 是领域对象（尚未序列化）；
    - ``kind="control"``：``data`` 是已成形的字典（ready / subscription / error / heartbeat），
      ``topic`` 为空。控制帧由连接自己产生，优先于业务事件发出。
    """

    kind: Literal["event", "control"]
    topic: str = ""
    data: Any = None


def _business_key(topic: str, data: object) -> str:
    """取业务键；拿不到属性时退回对象身份，保证合并逻辑不抛错。"""
    attr = TOPIC_KEYS[topic]
    value = getattr(data, attr, "")
    return str(value) if value else f"#{id(data)}"


class PushChannel:
    """单条 WebSocket 连接的待发缓冲。

    由 :meth:`EventPushService.attach` 创建；``offer`` 由推送服务在事件到达时调用，
    ``push_control`` / ``subscribe`` / ``unsubscribe`` 由传输层（WS 端点）调用。
    所有方法都在事件循环内执行，非线程安全。
    """

    def __init__(self, connection_id: str) -> None:
        self.connection_id = connection_id
        self._topics: set[str] = set()
        self._pending: dict[tuple[str, str], object] = {}
        self._control: deque[dict[str, Any]] = deque()
        self._wake = asyncio.Event()

    @property
    def topics(self) -> frozenset[str]:
        """当前订阅的 topic 名（只读快照）。"""
        return frozenset(self._topics)

    @property
    def pending_count(self) -> int:
        """待发事件数（按业务键去重后），用于观测与测试。"""
        return len(self._pending)

    def subscribe(self, names: list[str]) -> None:
        """增加订阅；不做去重之外的校验（校验在传输层按 ``TOPIC_NAMES`` 完成）。"""
        self._topics.update(names)

    def unsubscribe(self, names: list[str]) -> None:
        """取消订阅；已取消的静默忽略。"""
        self._topics.difference_update(names)

    def offer(self, topic: str, data: object) -> None:
        """接收一条领域事件；未订阅或已合并时只更新缓冲。"""
        if topic not in self._topics:
            return

        key = (topic, _business_key(topic, data))
        if key not in self._pending and len(self._pending) >= _MAX_PENDING:
            dropped = next(iter(self._pending))
            self._pending.pop(dropped)
            logger.warning(
                "推送缓冲已满，丢弃最旧事件：connection=%s topic=%s key=%s",
                self.connection_id,
                dropped[0],
                dropped[1],
            )

        self._pending[key] = data
        self._wake.set()

    def push_control(self, frame: dict[str, Any]) -> None:
        """排入一条控制帧；超出上限时丢最旧的一条（控制帧不承载状态）。"""
        if len(self._control) >= _MAX_CONTROL:
            self._control.popleft()
            logger.warning("控制帧缓冲已满，丢弃最旧帧：connection=%s", self.connection_id)

        self._control.append(frame)
        self._wake.set()

    async def next_frame(self, timeout: float | None = None) -> PushFrame | None:
        """取下一帧：控制帧优先，其次按到达顺序取一条业务事件。

        :param timeout: 最长等待秒数；``None`` 表示一直等。超时返回 ``None``，
            由调用方决定是否发心跳（心跳不走事件总线，避免慢连接拖累发布方）。
        """
        while True:
            frame = self._pop()
            if frame is not None:
                return frame

            try:
                if timeout is None:
                    await self._wake.wait()
                else:
                    await asyncio.wait_for(self._wake.wait(), timeout)
            except TimeoutError:
                return None
            finally:
                self._wake.clear()

    def _pop(self) -> PushFrame | None:
        if self._control:
            return PushFrame(kind="control", data=self._control.popleft())

        if self._pending:
            key = next(iter(self._pending))
            return PushFrame(
                kind="event",
                topic=key[0],
                data=self._pending.pop(key),
            )

        return None


class EventPushService:
    """把控制事件扇出到已连接的推送通道。

    用法（组合根在 lifespan 中创建）::

        push = EventPushService(event_bus)
        channel = push.attach()      # WS 连接建立时
        ...
        push.detach(channel)         # 连接关闭时
        await push.stop()            # 应用关闭时退订

    订阅在构造时登记（与 ``PersistenceService`` 一致，创建即生效）。
    """

    def __init__(self, event_bus: EventBus) -> None:
        self._event_bus = event_bus
        self._channels: dict[str, PushChannel] = {}
        self._stopped = False

        for topic in _TOPIC_NAMES:
            event_bus.subscribe(topic, self._on_event)

    @property
    def connection_count(self) -> int:
        """当前连接数（观测用）。"""
        return len(self._channels)

    def attach(self) -> PushChannel:
        """为一条新连接创建缓冲并登记。"""
        channel = PushChannel(uuid.uuid4().hex)
        if self._stopped:
            logger.warning("推送服务已停止，仍为连接创建了空缓冲：%s", channel.connection_id)
        self._channels[channel.connection_id] = channel
        return channel

    def detach(self, channel: PushChannel) -> None:
        """连接关闭时注销；重复调用安全。"""
        self._channels.pop(channel.connection_id, None)

    async def _on_event(self, event: Event) -> None:
        """事件入口：只写各连接的内存缓冲，从不 await 客户端。"""
        topic = _TOPIC_NAMES.get(event.topic.unscoped)
        if topic is None:
            return

        for channel in tuple(self._channels.values()):
            channel.offer(topic, event.data)

    async def stop(self) -> None:
        """退订事件并清空连接表；可重复调用。"""
        if not self._stopped:
            self._stopped = True
            for topic in _TOPIC_NAMES:
                self._event_bus.unsubscribe(topic, self._on_event)

        self._channels.clear()
