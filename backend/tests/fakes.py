"""测试用的网关替身。

只实现 :class:`~app.integrations.gateway.Gateway` 的必需方法：记录收到的调用，
并按需把委托状态推回运行时。真实网关的线程、网络与重连行为不在替身范围内。
"""

from __future__ import annotations

from collections.abc import Mapping

from app.domain.enums import Status
from app.domain.market import SubscribeRequest
from app.domain.orders import CancelRequest, OrderRequest
from app.integrations.gateway import EventSink, Gateway, SettingValue

__all__ = ["FakeGateway"]


class FakeGateway(Gateway):
    """记录调用、按需回报委托状态的最小网关。"""

    gateway_name = "FAKE"
    default_setting = {"user_id": "", "password": ""}

    def __init__(
        self,
        event_sink: EventSink,
        *,
        push_status: Status | None = Status.SUBMITTING,
    ) -> None:
        super().__init__(event_sink)
        self.push_status = push_status
        self.sent: list[OrderRequest] = []
        self.cancelled: list[CancelRequest] = []
        self.subscriptions: list[SubscribeRequest] = []
        self.unsubscriptions: list[SubscribeRequest] = []
        self.connected_settings: list[Mapping[str, SettingValue]] = []
        self.closed = False
        self._seq = 0

    async def connect(self, setting: Mapping[str, SettingValue]) -> None:
        self.connected_settings.append(setting)

    async def close(self) -> None:
        self.closed = True

    async def subscribe(self, request: SubscribeRequest) -> None:
        self.subscriptions.append(request)

    async def unsubscribe(self, request: SubscribeRequest) -> None:
        self.unsubscriptions.append(request)

    async def send_order(self, request: OrderRequest) -> str:
        self._seq += 1
        self.sent.append(request)
        order = request.create_order_data(f"{self._seq:04d}", self.gateway_name)
        if self.push_status is not None:
            order.status = self.push_status
            await self.event_sink.on_order(order)

        return order.order_key

    async def cancel_order(self, request: CancelRequest) -> None:
        self.cancelled.append(request)

    async def query_account(self) -> None:
        pass

    async def query_position(self) -> None:
        pass
