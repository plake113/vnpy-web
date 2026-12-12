"""行情增量入库：把数据源返回的批次写进 PostgreSQL 的 ``bars`` / ``ticks``。

职责边界（与 vnpy 的差异）：原 ``vnpy_*`` 包只负责"查询并返回列表"，
落库由调用方（如 ``vnpy_sqlite`` 的 ``Database.save_bar_data``）另行完成；
Web 版把"查询 → 校验 → 幂等入库 → 提交"收成一个 service：

- **校验适配器契约**：时间必须 aware、K 线必须带周期、``gateway_name`` 为空时
  用数据源名补齐。校验失败说明适配器有 bug，直接抛 ``BadRequestError``；
- **只做幂等写入**：依赖 ``crud.market_data.save_bars`` 的
  ``INSERT ... ON CONFLICT DO NOTHING``，重复导入安全，不在此处做去重；
- **事务边界在本层**：每个请求单独 ``commit``，长同步不会一个大事务；
  失败时 ``rollback``，不影响已完成的批次；
- **增量水位**：``sync_bars`` 用 ``get_bar_overview`` 拿到最后一条已存 K 线，
  从那里重新拉（重复的一条会被忽略），避免全量重拉撞供应商限频。
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException, BadRequestError
from app.crud.market_data import get_bar_overview, save_bars, save_ticks
from app.domain.enums import Interval
from app.domain.market import BarData, HistoryRequest, TickData
from app.integrations.datafeed import DataFeed

__all__ = ["HistoryIngestService", "IngestResult", "SyncReport"]

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class IngestResult:
    """一次导入的结果摘要。"""

    datafeed_name: str
    instrument_key: str
    interval: Interval | None
    fetched: int
    start: datetime | None
    end: datetime | None


@dataclass(frozen=True, slots=True)
class SyncReport:
    """一次多合约同步的结果；失败按合约记录，不中断其余合约。"""

    results: list[IngestResult]
    failures: list[tuple[str, str]]

    @property
    def total_fetched(self) -> int:
        return sum(result.fetched for result in self.results)


class HistoryIngestService:
    """把数据源批次写入数据库的唯一入口。"""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # ------------------------------------------------------------------ 单批导入

    async def ingest_bars(self, datafeed: DataFeed, request: HistoryRequest) -> IngestResult:
        """查询并写入一个合约的 K 线批次。

        :raises BadRequestError: 请求周期非法、请求时间不是 aware、
            或适配器返回了无时区 / 周期不符的数据
        """
        interval = request.interval
        if interval is None or interval is Interval.TICK:
            raise BadRequestError("K 线导入需要分钟 / 小时 / 日线周期")

        self._require_aware(request)

        bars = await datafeed.query_bar_history(request)
        if not bars:
            return IngestResult(
                datafeed_name=datafeed.datafeed_name,
                instrument_key=request.instrument_key,
                interval=interval,
                fetched=0,
                start=None,
                end=None,
            )

        for bar in bars:
            self._prepare_bar(bar, interval, datafeed.datafeed_name)

        await save_bars(self._session, bars)
        await self._session.commit()

        return IngestResult(
            datafeed_name=datafeed.datafeed_name,
            instrument_key=request.instrument_key,
            interval=interval,
            fetched=len(bars),
            start=min(bar.datetime for bar in bars),
            end=max(bar.datetime for bar in bars),
        )

    async def ingest_ticks(self, datafeed: DataFeed, request: HistoryRequest) -> IngestResult:
        """查询并写入一个合约的 Tick 批次。

        :raises BadRequestError: 请求时间不是 aware、或适配器返回无时区数据
        """
        self._require_aware(request)

        ticks = await datafeed.query_tick_history(request)
        if not ticks:
            return IngestResult(
                datafeed_name=datafeed.datafeed_name,
                instrument_key=request.instrument_key,
                interval=Interval.TICK,
                fetched=0,
                start=None,
                end=None,
            )

        for tick in ticks:
            self._prepare_tick(tick, datafeed.datafeed_name)

        await save_ticks(self._session, ticks)
        await self._session.commit()

        return IngestResult(
            datafeed_name=datafeed.datafeed_name,
            instrument_key=request.instrument_key,
            interval=Interval.TICK,
            fetched=len(ticks),
            start=min(tick.datetime for tick in ticks),
            end=max(tick.datetime for tick in ticks),
        )

    # ------------------------------------------------------------------ 多合约同步

    async def sync_bars(
        self,
        datafeed: DataFeed,
        requests: Sequence[HistoryRequest],
        *,
        resume: bool = True,
    ) -> SyncReport:
        """逐个合约同步；单个失败记录后继续，返回汇总报告。"""
        results: list[IngestResult] = []
        failures: list[tuple[str, str]] = []

        for request in requests:
            try:
                effective = await self._with_watermark(request) if resume else request
                result = await self.ingest_bars(datafeed, effective)
            except AppException as exc:
                await self._session.rollback()
                failures.append((request.instrument_key, exc.message))
                logger.warning("同步失败：%s %s", request.instrument_key, exc.message)
                continue
            except Exception as exc:  # noqa: BLE001 - 外部 SDK 异常不可枚举
                await self._session.rollback()
                failures.append((request.instrument_key, str(exc)))
                logger.exception("同步异常：%s", request.instrument_key)
                continue

            results.append(result)

        return SyncReport(results=results, failures=failures)

    async def latest_bar_time(
        self,
        instrument_key: str,
        interval: Interval,
    ) -> datetime | None:
        """返回某合约 + 周期最后一条已存 K 线的时间；没有数据时返回 ``None``。"""
        for overview in await get_bar_overview(self._session):
            if overview.instrument_key == instrument_key and overview.interval == interval:
                return overview.end

        return None

    # ------------------------------------------------------------------ 内部

    async def _with_watermark(self, request: HistoryRequest) -> HistoryRequest:
        """把请求起点推进到已存数据的最后一条（含），减少重复拉取。"""
        if request.interval is None:
            return request

        watermark = await self.latest_bar_time(request.instrument_key, request.interval)
        if watermark is None:
            return request

        start = max(request.start, watermark)
        return replace(request, start=start)

    def _require_aware(self, request: HistoryRequest) -> None:
        for name, value in (("start", request.start), ("end", request.end)):
            if value is not None and value.tzinfo is None:
                raise BadRequestError(
                    f"历史请求的 {name} 必须是带时区的时间（aware datetime）"
                )

    @staticmethod
    def _prepare_bar(bar: BarData, interval: Interval, datafeed_name: str) -> None:
        if bar.datetime.tzinfo is None:
            raise BadRequestError(
                f"数据源 {datafeed_name} 返回了无时区的 K 线时间：{bar.datetime.isoformat()}"
            )

        if bar.interval is None:
            bar.interval = interval
        elif bar.interval is not interval:
            raise BadRequestError(
                f"数据源 {datafeed_name} 返回的周期 {bar.interval.value} "
                f"与请求 {interval.value} 不符"
            )

        if not bar.gateway_name:
            bar.gateway_name = datafeed_name

    @staticmethod
    def _prepare_tick(tick: TickData, datafeed_name: str) -> None:
        if tick.datetime.tzinfo is None:
            raise BadRequestError(
                f"数据源 {datafeed_name} 返回了无时区的 Tick 时间：{tick.datetime.isoformat()}"
            )

        if not tick.gateway_name:
            tick.gateway_name = datafeed_name
