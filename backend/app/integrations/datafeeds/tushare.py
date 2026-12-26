"""TuShare 数据源：A 股 / 期货的 K 线历史。

来源参考：``vnpy_tushare``（MIT License，© Xiaoyou Chen）。
**不照搬**的部分：

- 原实现同步调用 ``ts.pro_bar`` 并 ``print`` 中文错误；这里异步 + 抛
  :class:`~app.integrations.datafeeds.errors.DataFeedQueryError`；
- 原实现从全局 ``SETTINGS["datafeed.username/password"]`` 读凭证；这里从
  :class:`app.core.config.Settings`（环境变量）读 ``tushare_token``；
- 原实现没有限频与重试；这里用 :class:`~app.integrations.datafeeds.common.RateLimiter`
  与 :func:`~app.integrations.datafeeds.common.with_retry`；
- 原实现直接 ``import pandas`` 做 ``iterrows``；这里只依赖 DataFrame 的
  ``to_dict`` / ``len`` / 列名，**不把 pandas 变成主依赖**（tushare SDK 自带 pandas，
  适配器本身不 import 它）。

保留的源特有知识（这些不能省）：

- 交易所 / 周期码映射（``CFX`` / ``SHF`` / ``ZCE``…、``1min`` / ``60min`` / ``D``）；
- 郑商所三位年份补全（``SR409`` → ``SR2409``）；
- 分钟线单次 8000 行上限与「取本页最早时间再往前翻页」；
- 源分钟时间是 K 线**收盘时刻**，原样保留；日线只有交易日日期，由 ``common.bar_close``
  统一补成交易所本地 15:00；
- 缺失字段（``amount`` / ``oi``）按 0 处理。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from datetime import datetime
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
    INTERVAL_DELTA,
    RateLimiter,
    as_float,
    bar_close,
    dedupe_bars,
    ensure_aware,
    parse_datetime,
    with_retry,
)
from app.integrations.datafeeds.errors import (
    DataFeedConfigError,
    DataFeedUnavailableError,
)

__all__ = ["TushareDataFeed"]

logger = logging.getLogger(__name__)

#: 显式传给 ``pro_bar`` 的复权参数；每一页、每次重试都传，不依赖 SDK 默认值。
_TUSHARE_ADJUSTMENT: str | None = None


class TushareDataFeed(DataFeed):
    """TuShare 的 K 线数据源（分钟 / 小时 / 日线）。

    Tick 历史不在 TuShare 能力内，``query_tick_history`` 显式抛
    ``NotImplementedError``，由调用方决定换源。
    """

    datafeed_name = "TUSHARE"

    #: 分钟线单次最多返回的行数；小于该值说明已取完。
    bar_limit: int = 8000

    #: 领域周期 → TuShare 周期码。
    INTERVAL_MAP: Mapping[Interval, str] = {
        Interval.MINUTE: "1min",
        Interval.HOUR: "60min",
        Interval.DAILY: "D",
    }

    #: 领域交易所 → TuShare 交易所码。
    EXCHANGE_MAP: Mapping[Exchange, str] = {
        Exchange.CCFX: "CFX",
        Exchange.XSGE: "SHF",
        Exchange.XZCE: "ZCE",
        Exchange.XDCE: "DCE",
        Exchange.XINE: "INE",
        Exchange.XSHG: "SH",
        Exchange.XSHE: "SZ",
        Exchange.BJSE: "BJ",
        Exchange.GFEX: "GFE",
    }

    #: 股票类交易所（资产类别 ``E`` / ``FD`` / ``I`` 的启发式判断只对它们生效）。
    STOCK_EXCHANGES: frozenset[Exchange] = frozenset(
        {Exchange.XSHG, Exchange.XSHE, Exchange.BJSE}
    )

    #: 期货类交易所（资产类别 ``FT``）。
    FUTURE_EXCHANGES: frozenset[Exchange] = frozenset(
        {Exchange.CCFX, Exchange.XSGE, Exchange.XZCE, Exchange.XDCE, Exchange.XINE, Exchange.GFEX}
    )

    def __init__(
        self,
        token: str | None = None,
        *,
        timezone: str | None = None,
        calls_per_minute: int = 180,
    ) -> None:
        """绑定凭证与时区；SDK 在 ``init`` 时懒加载。

        :param token: TuShare token；为空时读 ``Settings.tushare_token``
        :param timezone: 时间列时区；为空时读 ``Settings.datafeed_timezone``
        """
        settings = get_settings()
        self._token = token or settings.tushare_token
        self._tz = ZoneInfo(timezone or settings.datafeed_timezone)
        self._limiter = RateLimiter(calls_per_minute)
        self._ts: Any = None
        self._inited = False

    # ------------------------------------------------------------------ 生命周期

    async def init(self) -> None:
        """校验凭证并初始化 SDK；可重复调用。

        :raises DataFeedConfigError: 未配置 token
        :raises DataFeedUnavailableError: 未安装 ``tushare``
        """
        if self._inited:
            return

        if not self._token:
            raise DataFeedConfigError(
                "未配置 TuShare token：请设置环境变量 TUSHARE_TOKEN"
            )

        self._ts = await asyncio.to_thread(self._import_sdk, self._token)
        self._inited = True

    async def close(self) -> None:
        """无本地会话需要释放。"""
        return None

    @staticmethod
    def _import_sdk(token: str) -> Any:
        try:
            import tushare
        except ModuleNotFoundError as exc:  # pragma: no cover - 依赖安装后不会走到
            raise DataFeedUnavailableError(
                "未安装 tushare，请执行 pip install 'vnpy-rebuild-api[data]'"
            ) from exc

        tushare.set_token(token)
        return tushare

    # ------------------------------------------------------------------ 查询

    def _bar_evidence(self, interval: Interval) -> BarHistoryEvidence:
        actual = _TUSHARE_ADJUSTMENT
        normalized = actual.strip().lower() if isinstance(actual, str) else actual
        mode = (
            AdjustmentMode.NONE
            if actual is None or normalized == "none"
            else AdjustmentMode.ADJUSTED
        )
        return BarHistoryEvidence(
            source=self.datafeed_name,
            adjustment_mode=mode,
            evidence_type=AdjustmentEvidenceType.PROVIDER_PARAMETER,
            parameters={
                "api": "pro_bar",
                "freq": self.INTERVAL_MAP[interval],
                "adj": actual,
            },
        )

    async def query_bar_history(self, request: HistoryRequest) -> BarHistoryResult:
        """查询 K 线；分页取全后返回结构化批次（行 + 本次调用证据）。

        :raises DataFeedConfigError: 周期或交易所不受支持
        """
        interval = request.interval
        if interval is None or interval is Interval.TICK:
            raise DataFeedConfigError("TuShare K 线查询需要分钟 / 小时 / 日线周期")

        freq = self.INTERVAL_MAP.get(interval)
        if freq is None:
            raise DataFeedConfigError(f"TuShare 不支持周期：{interval.value}")

        ts_code = self.to_ts_code(request.symbol, request.exchange)
        if ts_code is None:
            raise DataFeedConfigError(f"TuShare 不支持交易所：{request.exchange.value}")

        asset = self.to_asset(request.symbol, request.exchange)
        if asset is None:
            raise DataFeedConfigError(f"TuShare 无法识别资产类别：{request.symbol}")

        await self.init()

        rows = await self._fetch_pages(ts_code, asset, freq, request)
        bars = [bar for row in rows if (bar := self._to_bar(row, request)) is not None]

        return BarHistoryResult(
            bars=tuple(dedupe_bars(bars)), input_rows=len(bars),
            evidence=self._bar_evidence(interval),
        )

    async def query_tick_history(self, request: HistoryRequest) -> list[TickData]:
        """TuShare 不提供 Tick 历史。"""
        raise NotImplementedError(
            "TuShare 数据源只提供 K 线历史；Tick 历史请换用 XT 或 CSV"
        )

    # ------------------------------------------------------------------ 分页

    async def _fetch_pages(
        self,
        ts_code: str,
        asset: str,
        freq: str,
        request: HistoryRequest,
    ) -> list[dict[str, Any]]:
        """按 8000 行上限向前翻页，直到取完或时间倒退不动为止。"""
        interval = request.interval
        assert interval is not None  # 调用方已校验

        time_column = "trade_date" if freq == "D" else "trade_time"
        # 翻页回退只用于避开已取到的最旧一行，不改变输出 bar 的时间语义。
        page_backoff = INTERVAL_DELTA[interval]

        end = ensure_aware(request.end, self._tz) if request.end else datetime.now(self._tz)
        end_naive = end.replace(tzinfo=None)
        start_naive = ensure_aware(request.start, self._tz).replace(tzinfo=None)

        pages: list[dict[str, Any]] = []
        seen_oldest: str | None = None

        while True:
            page = await self._call_pro_bar(
                ts_code,
                asset,
                freq,
                start_naive,
                end_naive,
            )
            if not page:
                break

            pages.extend(page)
            if len(page) < self.bar_limit or time_column not in page[0]:
                break

            oldest = min(str(row[time_column]) for row in page)
            if seen_oldest is not None and oldest >= seen_oldest:
                break
            seen_oldest = oldest

            next_end = parse_datetime(oldest) - page_backoff
            if next_end >= end_naive:
                break
            end_naive = next_end

        return pages

    async def _call_pro_bar(
        self,
        ts_code: str,
        asset: str,
        freq: str,
        start: datetime,
        end: datetime,
    ) -> list[dict[str, Any]]:
        """调用一次 ``ts.pro_bar``，带限频与重试；把 DataFrame 转成行列表。"""
        date_format = "%Y%m%d" if freq == "D" else "%Y-%m-%d %H:%M:%S"

        def invoke() -> Any:
            # 每页、每次重试都显式传 adj，不省略也不依赖 SDK 默认值。
            return self._ts.pro_bar(
                ts_code=ts_code,
                start_date=start.strftime(date_format),
                end_date=end.strftime(date_format),
                asset=asset,
                freq=freq,
                adj=_TUSHARE_ADJUSTMENT,
            )

        def convert() -> list[dict[str, Any]]:
            return list(self._ts_df_to_rows(invoke()))

        await self._limiter.acquire()
        return await with_retry(
            lambda: asyncio.to_thread(convert),
            description=f"TuShare 查询 {ts_code}",
        )

    @staticmethod
    def _ts_df_to_rows(frame: Any) -> list[dict[str, Any]]:
        """DataFrame → 行列表；空结果返回空列表。"""
        if frame is None or len(frame) == 0:
            return []

        return list(frame.to_dict("records"))

    # ------------------------------------------------------------------ 行解析

    def _to_bar(self, row: Mapping[str, Any], request: HistoryRequest) -> BarData | None:
        """把一行 TuShare 数据转成 ``BarData``；``open`` 为空的行丢弃。"""
        open_price = row.get("open")
        if open_price is None:
            return None

        interval = request.interval
        assert interval is not None

        if interval is Interval.DAILY:
            moment = parse_datetime(str(row.get("trade_date") or ""))
        else:
            moment = parse_datetime(str(row.get("trade_time") or ""))

        moment = bar_close(ensure_aware(moment, self._tz), interval)

        return BarData(
            gateway_name=self.datafeed_name,
            symbol=request.symbol,
            exchange=request.exchange,
            datetime=moment,
            interval=interval,
            volume=as_float(row.get("vol")),
            turnover=as_float(row.get("amount")),
            open_interest=as_float(row.get("oi")),
            open_price=round(as_float(open_price), 6),
            high_price=round(as_float(row.get("high")), 6),
            low_price=round(as_float(row.get("low")), 6),
            close_price=round(as_float(row.get("close")), 6),
        )

    # ------------------------------------------------------------------ 代码映射

    def to_ts_code(self, symbol: str, exchange: Exchange) -> str | None:
        """领域合约 → TuShare ``ts_code``；不支持的交易所返回 ``None``。"""
        exchange_code = self.EXCHANGE_MAP.get(exchange)
        if exchange_code is None:
            return None

        if exchange is Exchange.XZCE:
            index = next((i for i, char in enumerate(symbol) if char.isdigit()), None)
            if index is None:
                return None

            # 郑商所是三位年月（SR409），TuShare 要四位（SR2409）：
            # 首位 9 属于 2019/2029，补 1；其余补 2。
            year_digit = symbol[index]
            year = f"1{year_digit}" if year_digit == "9" else f"2{year_digit}"
            return f"{symbol[:index]}{year}{symbol[index + 1 :]}.ZCE".upper()

        return f"{symbol}.{exchange_code}".upper()

    def to_asset(self, symbol: str, exchange: Exchange) -> str | None:
        """领域合约 → TuShare 资产类别；启发式与原实现一致。"""
        if exchange in self.FUTURE_EXCHANGES:
            return "FT"

        if exchange not in self.STOCK_EXCHANGES:
            return None

        if exchange is Exchange.XSHG:
            if symbol.startswith("6"):
                return "E"
            if symbol.startswith("5"):
                return "FD"
            return "I"

        if exchange is Exchange.XSHE:
            if symbol.startswith("1"):
                return "FD"
            if symbol.startswith(("0", "3")) and not symbol.startswith("39"):
                return "E"
            return "I"

        # 北交所：89 开头是指数，其余是股票
        if symbol.startswith("89"):
            return "I"
        return "E"
