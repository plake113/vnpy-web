"""实时推送 WebSocket 端点：控制事件的传输与帧契约。

对照 vnpy 4.5.0 ``vnpy/rpc/server.py`` 的 ``publish`` 与 ``vnpy/rpc/client.py`` 的
``subscribe_topic`` / heartbeat（MIT License，© Xiaoyou Chen）：原版是一条 ZeroMQ PUB
流 + 前缀订阅 + 10s 心跳；Web 端换成「一条连接一条 WS」，订阅用 JSON 消息表达。

帧契约（JSON，字段 snake_case）：

服务端 → 客户端::

    {"type": "ready", "connection_id": "…", "topics": [],
     "topics_available": ["order", "trade", …],
     "heartbeat_interval": 10.0, "server_time": "2026-12-09T13:42:25+00:00"}
    {"type": "subscription", "topics": ["order", "trade"]}
    {"type": "event", "topic": "order", "data": {…}, "sent_at": "…"}
    {"type": "heartbeat", "server_time": "…"}
    {"type": "error", "code": "UNKNOWN_TOPIC", "message": "…"}

客户端 → 服务端::

    {"action": "subscribe", "topics": ["order"]}
    {"action": "unsubscribe", "topics": ["trade"]}

设计取舍：

- **只推控制事件**（委托 / 成交 / 持仓 / 账户 / 合约 / 报价）。tick / bar 属于行情数据平面，
  且 tick 当前根本不进事件总线（``TradingRuntime.on_ticks`` 只写 OMS）。
- **断线不补发**：控制事件是全量快照，重连后走 HTTP 拉一次全量即可；补发需要序号与离线缓冲，
  当前没有可靠投递需求。心跳只用来判活。
- **单发送任务**：接收循环只改订阅状态、把控制帧排进缓冲，所有 ``send`` 都发生在发送循环里，
  避免两个协程并发写同一条连接。
- **心跳不挂事件总线**：慢连接若经总线广播会拖住所有订阅者；这里由发送循环自己按超时发。
- **错误不外泄**：只回 ``code`` + ``message``，不带 traceback，与 HTTP 错误信封一致。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, WebSocket
from pydantic import BaseModel
from starlette.websockets import WebSocketDisconnect

from app.schemas.trading import (
    AccountRead,
    ContractRead,
    OrderRead,
    PositionRead,
    QuoteRead,
    TradeRead,
)
from app.services.trading.push import TOPIC_NAMES, EventPushService, PushChannel

__all__ = ["router"]

logger = logging.getLogger(__name__)

router = APIRouter()

#: 心跳间隔（秒）。与 vnpy 的 ``HEARTBEAT_INTERVAL = 10`` 一致；客户端按 3 倍容忍判死。
HEARTBEAT_INTERVAL = 10.0

#: topic 名 → 响应契约。领域对象在传输层才转成 JSON，服务层只递领域对象。
_EVENT_SCHEMAS: dict[str, type[BaseModel]] = {
    "order": OrderRead,
    "trade": TradeRead,
    "position": PositionRead,
    "account": AccountRead,
    "contract": ContractRead,
    "quote": QuoteRead,
}

_SUPPORTED_ACTIONS = ("subscribe", "unsubscribe")


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _error(code: str, message: str) -> dict[str, Any]:
    return {"type": "error", "code": code, "message": message}


def _ready_frame(channel: PushChannel) -> dict[str, Any]:
    return {
        "type": "ready",
        "connection_id": channel.connection_id,
        "topics": sorted(channel.topics),
        "topics_available": list(TOPIC_NAMES),
        "heartbeat_interval": HEARTBEAT_INTERVAL,
        "server_time": _now(),
    }


def _subscription_frame(channel: PushChannel) -> dict[str, Any]:
    return {"type": "subscription", "topics": sorted(channel.topics)}


def _event_frame(topic: str, data: object) -> dict[str, Any]:
    schema = _EVENT_SCHEMAS[topic]
    return {
        "type": "event",
        "topic": topic,
        "data": schema.model_validate(data).model_dump(mode="json"),
        "sent_at": _now(),
    }


def _apply_command(payload: object, channel: PushChannel) -> dict[str, Any] | None:
    """解析一条客户端命令；成功时直接改订阅状态，失败时返回错误帧。"""
    if not isinstance(payload, dict):
        return _error("BAD_FRAME", "消息必须是 JSON 对象")

    action = payload.get("action")
    if action not in _SUPPORTED_ACTIONS:
        return _error(
            "UNKNOWN_ACTION",
            f"未知 action：{action!r}；支持 {list(_SUPPORTED_ACTIONS)}",
        )

    topics = payload.get("topics")
    if (
        not isinstance(topics, list)
        or not topics
        or not all(isinstance(item, str) for item in topics)
    ):
        return _error("BAD_FRAME", "topics 必须是非空字符串数组")

    unknown = [item for item in topics if item not in TOPIC_NAMES]
    if unknown:
        return _error(
            "UNKNOWN_TOPIC",
            f"未知 topic：{unknown}；可用 {list(TOPIC_NAMES)}",
        )

    if action == "subscribe":
        channel.subscribe(topics)
    else:
        channel.unsubscribe(topics)

    return _subscription_frame(channel)


async def _send_loop(websocket: WebSocket, channel: PushChannel) -> None:
    """唯一负责 ``send`` 的协程：控制帧优先，事件其次，超时发心跳。"""
    while True:
        frame = await channel.next_frame(timeout=HEARTBEAT_INTERVAL)
        if frame is None:
            await websocket.send_json({"type": "heartbeat", "server_time": _now()})
        elif frame.kind == "control":
            await websocket.send_json(frame.data)
        else:
            await websocket.send_json(_event_frame(frame.topic, frame.data))


async def _receive_loop(websocket: WebSocket, channel: PushChannel) -> None:
    """接收客户端命令；只改状态、排控制帧，从不直接发送。"""
    while True:
        try:
            payload = await websocket.receive_json()
        except WebSocketDisconnect:
            return
        except ValueError:
            channel.push_control(_error("BAD_FRAME", "消息不是合法 JSON"))
            continue

        failure = _apply_command(payload, channel)
        if failure is not None:
            channel.push_control(failure)


@router.websocket("/ws")
async def trading_stream(websocket: WebSocket) -> None:
    """实时推送主端点：先发 ``ready``，之后等待客户端订阅控制事件。"""
    push: EventPushService | None = getattr(websocket.app.state, "push", None)
    if push is None:
        # 组合根没起来（例如测试漏注入）：1013 = 稍后重试
        await websocket.close(code=1013)
        return

    await websocket.accept()
    channel = push.attach()
    channel.push_control(_ready_frame(channel))

    sender = asyncio.create_task(
        _send_loop(websocket, channel),
        name=f"ws-send-{channel.connection_id}",
    )
    receiver = asyncio.create_task(
        _receive_loop(websocket, channel),
        name=f"ws-recv-{channel.connection_id}",
    )

    try:
        done, pending = await asyncio.wait(
            {sender, receiver},
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        for task in done:
            task.result()
    except (WebSocketDisconnect, RuntimeError):
        # 客户端已断开：正常收尾，不当作错误
        pass
    except Exception:  # noqa: BLE001 - 连接级异常不能影响进程
        logger.exception("WS 连接异常：connection=%s", channel.connection_id)
        with contextlib.suppress(Exception):
            await websocket.close(code=1011)
    finally:
        push.detach(channel)
        logger.info("WS 连接关闭：connection=%s", channel.connection_id)
