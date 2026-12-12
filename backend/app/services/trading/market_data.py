"""行情订阅用例 service。

来源：vnpy 4.5.0 ``vnpy/trader/engine.py`` 的 ``MainEngine.subscribe`` /
``MainEngine.unsubscribe``（MIT License，© Xiaoyou Chen）。

与桌面端的差异（按 Web 边界重切，不照搬）：

- 桌面端订阅是 UI 的副作用——行情窗口打开就订阅、关闭就退订，订阅关系隐含在控件生命周期里；
  Web 端没有窗口生命周期，订阅必须能被客户端**显式表达**并重复调用，因此独立成接口。
- 桌面端 ``subscribe`` 顺手写日志；这里不产生业务日志，记录交给 runtime 与网关适配器。
- **不维护引用计数**：幂等性由端口契约保证（``Gateway.subscribe`` 要求重复订阅同一合约
  不重复推送）。等连接级订阅（WS 的 ``subscribe`` 叠加在服务端订阅之上）落地时，
  再引入按连接的 registry；现在多一层计数只会变成与网关状态不同步的第二事实来源。

行情查询在 ``services/trading/queries.py``（``MarketQueryService``），查询的是
PostgreSQL 里的在线 / 增量数据；1 分钟全历史已迁到 Parquet，不在本模块范围。
"""

from __future__ import annotations

import logging

from app.core.exceptions import BadRequestError
from app.domain.market import SubscribeRequest
from app.domain.symbols import parse_instrument_key
from app.services.trading.runtime import TradingRuntime

__all__ = ["MarketDataService"]

logger = logging.getLogger(__name__)


class MarketDataService:
    """行情订阅 / 退订的路由层；网关状态由端口持有，本 service 不存副本。"""

    def __init__(self, runtime: TradingRuntime) -> None:
        self._runtime = runtime

    async def subscribe(self, request: SubscribeRequest, *, gateway_name: str) -> None:
        """订阅行情。

        :raises GatewayNotFoundError: 网关未注册
        """
        await self._runtime.subscribe(gateway_name, request)
        logger.info("行情订阅：%s %s", gateway_name, request.instrument_key)

    async def unsubscribe(self, request: SubscribeRequest, *, gateway_name: str) -> None:
        """取消行情订阅；未订阅时由网关静默返回。

        :raises GatewayNotFoundError: 网关未注册
        """
        await self._runtime.unsubscribe(gateway_name, request)
        logger.info("行情退订：%s %s", gateway_name, request.instrument_key)

    async def unsubscribe_instrument(self, instrument_key: str, *, gateway_name: str) -> None:
        """按 ``instrument_key`` 退订，供 ``DELETE`` 的路径参数使用。

        :raises BadRequestError: 合约键不是 ``symbol.exchange`` 格式
        :raises GatewayNotFoundError: 网关未注册
        """
        try:
            symbol, exchange = parse_instrument_key(instrument_key)
        except ValueError as exc:
            raise BadRequestError(
                f"合约键格式非法：{instrument_key!r}",
                code="INVALID_INSTRUMENT_KEY",
            ) from exc

        await self.unsubscribe(
            SubscribeRequest(symbol=symbol, exchange=exchange),
            gateway_name=gateway_name,
        )
