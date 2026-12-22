"""迅投研（XT / xtquant）数据源：K 线与 Tick 历史。

来源参考：``vnpy_xt``（MIT License，© Xiaoyou Chen）。
**不照搬**的部分：

- 原实现用 ``filelock`` 保证 xtquant 单进程单例；Web 端改用进程内 ``asyncio.Lock``，
  并明确「多 worker 需把 xtquant 放到独立进程」的约束（见 :meth:`init` 文档）；
- 原实现 ``init`` 失败只返回 ``False``；这里抛
  :class:`~app.integrations.datafeeds.errors.DataFeedQueryError`；
- 原实现 ``datetime.fromtimestamp(...)`` 依赖本机时区；这里显式按 UTC 解释再转构造参数
  指定的时区（默认取 ``Settings.datafeed_timezone``），跨时区部署不会整体偏移；
- 原实现读全局 ``SETTINGS["datafeed.username/password"]``；这里读
  ``Settings.xt_username`` / ``xt_password``（用户名 ``client`` 表示用本机客户端）。

保留的源特有知识：

- 两种连接模式：``client``（本机迅投客户端）与 token 模式（``xtdatacenter``）；
- K 线时间戳是毫秒且为**结束时刻**，保留源时刻；日线零点补成交易所本地 15:00；
- 未走完的当日日线要过滤；
- 集合竞价（09:29 / 08:59 / 20:59）那一根要合并进开盘后第一根；
- Tick 的 2–5 档只在买二价非零时才填充；
- 读取分钟 / 日线 K 线与 tick 时显式传复权参数 ``"none"``（不复权），
  保持原始 OHLC；不传等比前复权参数，也不依赖 SDK 默认值。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from app.core.config import get_settings
from app.domain.enums import Exchange, Interval
from app.domain.market import (
    AdjustmentEvidenceType,
    AdjustmentMode,
    BarData,
    BarHistoryEvidence,
    HistoryRequest,
    TickData,
)
from app.integrations.datafeed import BarHistoryResult, DataFeed
from app.integrations.datafeeds.common import (
    DAILY_CLOSE_TIME,
    as_float,
    bar_close,
    dedupe_bars,
    dedupe_ticks,
    ensure_aware,
)
from app.integrations.datafeeds.errors import (
    DataFeedConfigError,
    DataFeedQueryError,
    DataFeedUnavailableError,
)

__all__ = ["XtDataFeed"]

logger = logging.getLogger(__name__)

#: 集合竞价所在时刻（按交易所分）：股票 09:29，商品期货早盘 08:59、夜盘 20:59。
_STOCK_AUCTION_TIME: time = time(hour=9, minute=29)
_FUTURE_AUCTION_TIMES: frozenset[time] = frozenset(
    {time(hour=8, minute=59), time(hour=20, minute=59)}
)

#: xtquant ``get_local_data`` 的复权参数：显式不复权，保持原始 OHLC。
#: 分钟 / 日线 / tick 共用读取路径，不得改为等比前复权或省略该参数。
_XT_DIVIDEND_TYPE: str = "none"

class XtDataFeed(DataFeed):
    """迅投研的 K 线 / Tick 数据源。"""

    datafeed_name = "XT"

    #: 领域周期 → xtquant 周期码。
    INTERVAL_MAP: Mapping[Interval, str] = {
        Interval.MINUTE: "1m",
        Interval.DAILY: "1d",
        Interval.TICK: "tick",
    }

    #: 领域交易所 → xtquant 交易所码。
    EXCHANGE_MAP: Mapping[Exchange, str] = {
        Exchange.XSHG: "SH",
        Exchange.XSHE: "SZ",
        Exchange.BJSE: "BJ",
        Exchange.XSGE: "SF",
        Exchange.CCFX: "IF",
        Exchange.XINE: "INE",
        Exchange.XDCE: "DF",
        Exchange.XZCE: "ZF",
        Exchange.GFEX: "GF",
    }

    #: 股票类交易所（集合竞价时刻与资产后缀不同）。
    STOCK_EXCHANGES: frozenset[Exchange] = frozenset(
        {Exchange.XSHG, Exchange.XSHE, Exchange.BJSE}
    )

    def __init__(
        self,
        username: str | None = None,
        password: str | None = None,
        *,
        timezone: str | None = None,
        listen_port: int | None = None,
        vip_addresses: list[str] | None = None,
        now_provider: Callable[[], datetime] | None = None,
    ) -> None:
        """绑定凭证与时区；SDK 在 ``init`` 时懒加载。

        :param username: ``client`` 表示用本机迅投客户端；其他值走 token 模式
        :param password: token 模式下是迅投 token；``client`` 模式下不使用
        :param timezone: 时间列时区；为空时读 ``Settings.datafeed_timezone``
        :param now_provider: 取「当前时间」的函数，默认按 ``timezone`` 取系统时间；
            供测试固定「当日日线是否走完」的判断
        """
        settings = get_settings()
        self._username = username or settings.xt_username
        self._password = password or settings.xt_password
        self._listen_port = listen_port or settings.xt_listen_port
        addresses = vip_addresses if vip_addresses is not None else settings.xt_vip_address_list
        self._vip_addresses = list(addresses)

        self._tz = ZoneInfo(timezone or settings.datafeed_timezone)
        self._now = now_provider or (lambda: datetime.now(self._tz))
        self._xtdata: Any = None
        self._xtdc: Any = None
        self._init_lock = asyncio.Lock()
        self._inited = False

    # ------------------------------------------------------------------ 生命周期

    async def init(self) -> None:
        """连接讯投研行情服务；可重复调用。

        .. note::

            token 模式会在本进程内 ``xtdc.init`` 并 ``listen`` 一个端口。
            多 worker 部署时每个 worker 都会尝试监听，必须把 xtquant 放到独立进程，
            再由 API 进程通过 HTTP / 队列取数；当前按单 worker 设计。

        :raises DataFeedConfigError: token 模式未配置 token
        :raises DataFeedUnavailableError: 未安装 ``xtquant``
        :raises DataFeedQueryError: 初始化后连通性检查失败
        """
        if self._inited:
            return

        async with self._init_lock:
            if self._inited:
                return

            username = self._username
            if username != "client" and not self._password:
                raise DataFeedConfigError(
                    "未配置迅投研凭证：请设置 XT_USERNAME=client（本机客户端）"
                    " 或同时设置 XT_USERNAME / XT_PASSWORD（token 模式）"
                )

            self._xtdata, self._xtdc = await asyncio.to_thread(self._import_sdk)

            if username != "client":
                await asyncio.to_thread(self._init_datacenter)

            try:
                await asyncio.to_thread(self._xtdata.get_instrument_detail, "000001.SZ")
            except Exception as exc:  # noqa: BLE001 - SDK 异常类型不可枚举
                raise DataFeedQueryError(f"迅投研初始化失败：{exc}") from exc

            self._inited = True

    async def close(self) -> None:
        """不主动关闭 xtquant 进程（由运行环境管理），只标记为未初始化。"""
        self._inited = False

    @staticmethod
    def _import_sdk() -> tuple[Any, Any]:
        try:
            from xtquant import xtdata
        except ModuleNotFoundError as exc:  # pragma: no cover - 依赖安装后不会走到
            raise DataFeedUnavailableError(
                "未安装 xtquant：请按迅投文档安装 xtquant 后重试"
            ) from exc

        xtdata.enable_hello = False

        try:
            from xtquant import xtdatacenter as xtdc
        except ImportError:  # client 模式下不需要 datacenter
            xtdc = None

        return xtdata, xtdc

    def _init_datacenter(self) -> None:
        if self._xtdc is None:
            raise DataFeedUnavailableError(
                "token 模式需要 xtquant.xtdatacenter；可改用 XT_USERNAME=client 连接本机客户端"
            )

        xtdc = self._xtdc
        xtdc.set_token(self._password)
        if self._vip_addresses:
            xtdc.set_allow_optmize_address(self._vip_addresses)
        xtdc.set_future_realtime_mode(True)
        xtdc.init(False)
        xtdc.listen(port=self._listen_port)

    # ------------------------------------------------------------------ 查询

    def _bar_evidence(self, interval: Interval) -> BarHistoryEvidence:
        """按本次实际传给 SDK 的复权实参生成无复权证据（不依赖默认值）。"""
        actual = _XT_DIVIDEND_TYPE
        normalized = actual.strip().lower() if isinstance(actual, str) else actual
        mode = (
            AdjustmentMode.NONE
            if normalized == "none"
            else AdjustmentMode.ADJUSTED
        )
        return BarHistoryEvidence(
            source=self.datafeed_name,
            adjustment_mode=mode,
            evidence_type=AdjustmentEvidenceType.PROVIDER_PARAMETER,
            parameters={
                "api": "get_local_data",
                "period": self.INTERVAL_MAP[interval],
                "dividend_type": actual,
                "fill_data": False,
            },
        )

    async def query_bar_history(self, request: HistoryRequest) -> BarHistoryResult:
        """查询 K 线（分钟 / 日线），返回结构化批次（行 + 本次调用证据）。"""
        interval = request.interval
        if interval is None or interval is Interval.TICK:
            raise DataFeedConfigError("XT K 线查询需要分钟 / 日线周期")

        frame = await self._load_frame(request)
        evidence = self._bar_evidence(interval)
        if frame is None:
            return BarHistoryResult(bars=(), evidence=evidence)

        bars: list[BarData] = []
        auction_bar: BarData | None = None
        now = self._now()

        for row in frame.itertuples():
            moment = self._row_time(row)
            if moment is None:
                continue

            if interval is Interval.DAILY:
                # 当日 15:00 前的日线还没走完，丢弃
                if moment.date() == now.date() and now.time() < DAILY_CLOSE_TIME:
                    continue
            elif self._is_auction(request.exchange, moment):
                auction_bar = BarData(
                    gateway_name=self.datafeed_name,
                    symbol=request.symbol,
                    exchange=request.exchange,
                    datetime=bar_close(moment, interval),
                    interval=interval,
                    open_price=as_float(getattr(row, "open", None)),
                    volume=as_float(getattr(row, "volume", None)),
                    turnover=as_float(getattr(row, "amount", None)),
                )
                continue

            bar = BarData(
                gateway_name=self.datafeed_name,
                symbol=request.symbol,
                exchange=request.exchange,
                datetime=bar_close(moment, interval),
                interval=interval,
                volume=as_float(getattr(row, "volume", None)),
                turnover=as_float(getattr(row, "amount", None)),
                open_interest=as_float(getattr(row, "openInterest", None)),
                open_price=as_float(getattr(row, "open", None)),
                high_price=as_float(getattr(row, "high", None)),
                low_price=as_float(getattr(row, "low", None)),
                close_price=as_float(getattr(row, "close", None)),
            )

            if auction_bar is not None and auction_bar.volume:
                bar.open_price = auction_bar.open_price
                bar.high_price = max(bar.high_price, auction_bar.open_price)
                bar.low_price = min(bar.low_price, auction_bar.open_price)
                bar.volume += auction_bar.volume
                bar.turnover += auction_bar.turnover

            auction_bar = None
            bars.append(bar)

        return BarHistoryResult(
            bars=tuple(dedupe_bars(bars)), input_rows=len(bars), evidence=evidence
        )

    async def query_tick_history(self, request: HistoryRequest) -> list[TickData]:
        """查询 Tick 历史（含五档盘口），返回清洗后的升序列表。"""
        frame = await self._load_frame(request)
        if frame is None:
            return []

        ticks: list[TickData] = []

        for row in frame.itertuples():
            moment = self._row_time(row)
            if moment is None:
                continue

            bid_prices = list(_as_list(getattr(row, "bidPrice", None)))
            ask_prices = list(_as_list(getattr(row, "askPrice", None)))
            bid_volumes = list(_as_list(getattr(row, "bidVol", None)))
            ask_volumes = list(_as_list(getattr(row, "askVol", None)))

            tick = TickData(
                gateway_name=self.datafeed_name,
                symbol=request.symbol,
                exchange=request.exchange,
                datetime=moment,
                last_price=as_float(getattr(row, "lastPrice", None)),
                last_volume=as_float(getattr(row, "lastVolume", None)),
                volume=as_float(getattr(row, "volume", None)),
                turnover=as_float(getattr(row, "amount", None)),
                open_interest=as_float(getattr(row, "openInt", None)),
                open_price=as_float(getattr(row, "open", None)),
                high_price=as_float(getattr(row, "high", None)),
                low_price=as_float(getattr(row, "low", None)),
                pre_close=as_float(getattr(row, "lastClose", None)),
                bid_price_1=as_float(_at(bid_prices, 0)),
                bid_volume_1=as_float(_at(bid_volumes, 0)),
                ask_price_1=as_float(_at(ask_prices, 0)),
                ask_volume_1=as_float(_at(ask_volumes, 0)),
            )

            # 只有买二价非零时才有完整五档；否则保持默认的 0
            bid_price_2 = as_float(_at(bid_prices, 1))
            if bid_price_2:
                tick.bid_price_2 = bid_price_2
                tick.bid_price_3 = as_float(_at(bid_prices, 2))
                tick.bid_price_4 = as_float(_at(bid_prices, 3))
                tick.bid_price_5 = as_float(_at(bid_prices, 4))
                tick.ask_price_2 = as_float(_at(ask_prices, 1))
                tick.ask_price_3 = as_float(_at(ask_prices, 2))
                tick.ask_price_4 = as_float(_at(ask_prices, 3))
                tick.ask_price_5 = as_float(_at(ask_prices, 4))
                tick.bid_volume_2 = as_float(_at(bid_volumes, 1))
                tick.bid_volume_3 = as_float(_at(bid_volumes, 2))
                tick.bid_volume_4 = as_float(_at(bid_volumes, 3))
                tick.bid_volume_5 = as_float(_at(bid_volumes, 4))
                tick.ask_volume_2 = as_float(_at(ask_volumes, 1))
                tick.ask_volume_3 = as_float(_at(ask_volumes, 2))
                tick.ask_volume_4 = as_float(_at(ask_volumes, 3))
                tick.ask_volume_5 = as_float(_at(ask_volumes, 4))

            ticks.append(tick)

        return dedupe_ticks(ticks)

    # ------------------------------------------------------------------ 取数

    async def _load_frame(self, request: HistoryRequest) -> Any:
        """初始化 SDK 并取回原始 DataFrame（空结果返回 ``None``）。"""
        interval = request.interval or Interval.TICK

        xt_interval = self.INTERVAL_MAP.get(interval)
        if xt_interval is None:
            raise DataFeedConfigError(f"XT 不支持周期：{interval.value}")

        self._assert_supported(request)
        await self.init()

        frame = await asyncio.to_thread(self._download_frame, request, xt_interval)
        if frame is None or len(frame) == 0:
            return None

        return frame

    def _assert_supported(self, request: HistoryRequest) -> None:
        if request.exchange not in self.EXCHANGE_MAP:
            raise DataFeedConfigError(f"XT 不支持交易所：{request.exchange.value}")

    def _download_frame(self, request: HistoryRequest, xt_interval: str) -> Any:
        """同步调用 xtquant：先下载到本地缓存，再读取。"""
        xt_symbol = self._to_xt_symbol(request)

        start = ensure_aware(request.start, self._tz)
        end = ensure_aware(request.end, self._tz) if request.end else self._now()
        # 夜盘数据可能落在 end 的次日，多要一天
        end = end + timedelta(days=1)

        start_text = start.strftime("%Y%m%d%H%M%S")
        end_text = end.strftime("%Y%m%d%H%M%S")

        self._xtdata.download_history_data(xt_symbol, xt_interval, start_text, end_text)
        # 复权参数显式传入实际变量，证据从同一变量生成。
        dividend_type = _XT_DIVIDEND_TYPE
        payload = self._xtdata.get_local_data(
            [],
            [xt_symbol],
            xt_interval,
            start_text,
            end_text,
            -1,
            dividend_type,
            False,
        )

        if not isinstance(payload, dict):
            return None

        return payload.get(xt_symbol)

    def _to_xt_symbol(self, request: HistoryRequest) -> str:
        symbol = f"{request.symbol}.{self.EXCHANGE_MAP[request.exchange]}"
        # 上交所 / 深交所的期权等品种需要追加 O 后缀
        if (
            request.exchange in (Exchange.XSHG, Exchange.XSHE)
            and len(request.symbol) > 6
        ):
            symbol += "O"

        return symbol

    # ------------------------------------------------------------------ 行解析

    def _row_time(self, row: Any) -> datetime | None:
        raw = getattr(row, "time", None)
        if raw is None:
            return None

        seconds = as_float(raw) / 1000.0
        if seconds <= 0:
            return None

        return datetime.fromtimestamp(seconds, tz=UTC).astimezone(self._tz)

    def _is_auction(self, exchange: Exchange, moment: datetime) -> bool:
        if exchange in self.STOCK_EXCHANGES:
            return moment.time() == _STOCK_AUCTION_TIME

        return moment.time() in _FUTURE_AUCTION_TIMES


def _as_list(value: object) -> list[object]:
    """把 xtquant 的数组字段安全转成 list（可能为 ``None`` 或 numpy 数组）。"""
    if isinstance(value, Iterable) and not isinstance(value, (str, bytes)):
        return list(value)

    return []


def _at(values: list[object], index: int) -> object | None:
    return values[index] if index < len(values) else None
