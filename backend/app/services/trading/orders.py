"""下单 / 撤单用例 service。

来源：vnpy 4.5.0 ``vnpy/trader/engine.py`` 的 ``MainEngine.send_order`` /
``MainEngine.cancel_order``（MIT License，© Xiaoyou Chen）。

与桌面端的三处差异（按 Web 边界重切，不照搬）：

- **开平转换收到服务端**：桌面端由调用方（UI / 策略）先调 ``convert_order_request``
  再逐条发单；HTTP 调用方不该知道转换器存在。这里先转换、再逐条走
  :meth:`TradingRuntime.send_order`，返回全部 ``order_key``——SHFE 平今平昨、锁仓、
  净仓都可能把一条请求拆成多条，所以结果是列表而不是单个键。
- **失败用异常表达**：桌面端网关缺失时返回空字符串，这里由 runtime 抛
  ``GATEWAY_NOT_FOUND``，错误信封与 request_id 由全局处理器统一补齐。
- **撤单只认 ``order_key``**：网关名从键解析、合约从 OMS 快照（未命中再回落 DB）取，
  前端不必重复传合约与网关；桌面端 UI 手里本来就有完整的 ``OrderData``。

刻意不做的事：风控前置、资金校验、撤单前状态预判、权限。它们不是 rpc 通道的语义，
需要时作为独立用例叠加；尤其**不预判** ``is_active``——实时缓存可能落后于交易所，
撤单的权威判断属于网关 / 交易所，这里只负责把指令送到正确的网关。
"""

from __future__ import annotations

import logging

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import BadRequestError, ConflictError, NotFoundError
from app.crud.trading import get_order as get_order_record
from app.domain.orders import OrderRequest
from app.domain.symbols import parse_gateway_key
from app.services.trading.runtime import TradingRuntime

__all__ = ["TradingOrderService"]

logger = logging.getLogger(__name__)


class TradingOrderService:
    """把 HTTP 侧的委托指令翻译成运行时调用。

    依赖 ``TradingRuntime``（网关路由 + OMS）与一个数据库会话（撤单时回落查历史委托）。
    本 service 不提交事务：下单 / 撤单都不改数据库，落库由持久化订阅负责。
    """

    def __init__(self, session: AsyncSession, runtime: TradingRuntime) -> None:
        self._session = session
        self._runtime = runtime

    async def send_order(
        self,
        request: OrderRequest,
        *,
        gateway_name: str,
    ) -> list[str]:
        """转换开平并逐条发送委托，返回全部 ``order_key``。

        :param request: 不含网关名的下单指令（``OrderRequest`` 本身不带网关）
        :param gateway_name: 目标网关；用于路由与选择开平转换器
        :returns: 至少一条 ``order_key``；顺序与转换结果一致
        :raises GatewayNotFoundError: 网关未注册
        :raises ConflictError: 转换后没有可发送的请求（如可用持仓不足）
        """
        # 先校验网关，避免为未注册的网关分配转换器
        self._runtime.get_gateway(gateway_name)

        requests = self._runtime.oms.convert_order_request(request, gateway_name)
        if not requests:
            raise ConflictError(
                f"{request.instrument_key} 可用持仓不足，无法生成可发送的委托",
                code="INSUFFICIENT_POSITION",
            )

        order_keys = [
            await self._runtime.send_order(gateway_name, converted) for converted in requests
        ]
        logger.info("委托已提交：%s %s", gateway_name, order_keys)
        return order_keys

    async def cancel_order(self, order_key: str) -> None:
        """按 ``order_key`` 撤销委托。

        合约与网关都从现有委托推导；委托在 OMS 里不存在时回落数据库，
        两处都没有则视为不存在（不向网关发送无效撤单）。

        :raises BadRequestError: ``order_key`` 不是合法的 ``gateway_name.local_id``
        :raises NotFoundError: 委托不存在
        :raises GatewayNotFoundError: 网关未注册
        """
        try:
            gateway_name, _ = parse_gateway_key(order_key)
        except ValueError as exc:
            raise BadRequestError(
                f"委托键格式非法：{order_key!r}",
                code="INVALID_ORDER_KEY",
            ) from exc

        order = self._runtime.oms.get_order(order_key)
        if order is None:
            order = await get_order_record(self._session, order_key)

        if order is None:
            raise NotFoundError(f"委托 {order_key!r} 不存在", code="ORDER_NOT_FOUND")

        await self._runtime.cancel_order(gateway_name, order.create_cancel_request())
        logger.info("撤单已提交：%s", order_key)
