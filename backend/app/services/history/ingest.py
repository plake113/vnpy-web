"""行情增量入库：把数据源返回的批次写进 Parquet 行情库的 delta 区。

职责边界（与 vnpy 的差异）：原 ``vnpy_*`` 包只负责「查询并返回列表」，
落库由调用方另行完成；Web 版把「查询 → 校验 → 幂等落盘」收成一个 service：

- **校验适配器契约**：时间必须 aware 且是 bar 的**收盘时刻**、K 线必须带周期、
  OHLC 必须为有限正数且满足 ``low <= min(open, close) <= max(open, close) <= high``、
  ``gateway_name`` 为空时用数据源名补齐。整批先验通过才会写入；校验失败说明适配器有 bug，
  直接抛 ``BadRequestError``（OHLC 契约错误使用 ``INVALID_BAR``），不会把坏数据写进行情库；
- **只写 delta，不碰 PostgreSQL**：行情链路的唯一出口是
  :meth:`app.services.market_store.MarketStore.append_delta`。标的元数据（
  ``instruments``）不再由导入路径兜底登记——Parquet 的行自带 ``mic`` 与 ``symbol``，
  写行情不需要 ``instrument_id``；
- **分区内按 key 更新**：增量区按周期与 UTC 日期分区，同一分区内按
  ``(mic, symbol, ts)`` upsert——重导 / 局部补采只覆盖命中键，其他标的与分钟保留；
  同一批内重复键以最后一条为准；
- **DuckDB 调用在 service 层挪到线程**：``append_delta`` 是阻塞的，用
  ``asyncio.to_thread`` 包一层，不在事件循环里直接跑；
- **Tick 暂未实现**：tick 的数据量比 K 线大一个量级、分区键也不同
  （计划按 ``date/symbol`` 分区），这一轮直接拒绝，避免写进半成品结构。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from app.core.exceptions import AppException, BadRequestError
from app.domain.enums import Interval
from app.domain.market import BarData, HistoryRequest, validate_ohlc_prices
from app.integrations.datafeed import BarHistoryResult, DataFeed
from app.services.market_ledger import (
    IngestAttribution,
    validate_evidence,
)
from app.services.market_store import MarketStore

__all__ = ["HistoryIngestService", "IngestResult", "SyncReport"]

logger = logging.getLogger(__name__)

#: 行情库只有这两种周期（``1m/ts_major`` 与 ``d/ts_major``）。
_SUPPORTED_INTERVALS = (Interval.MINUTE, Interval.DAILY)


@dataclass(frozen=True, slots=True)
class IngestResult:
    """一次导入的结果摘要。"""

    datafeed_name: str
    instrument_key: str
    interval: Interval | None
    fetched: int
    start: datetime | None
    end: datetime | None
    batch_id: str | None = None


@dataclass(frozen=True, slots=True)
class SyncReport:
    """一次多合约同步的结果；失败按合约记录，不中断其余合约。"""

    results: list[IngestResult]
    failures: list[tuple[str, str]]

    @property
    def total_fetched(self) -> int:
        return sum(result.fetched for result in self.results)


class HistoryIngestService:
    """把数据源批次写入行情库 delta 区的唯一入口。"""

    def __init__(self, store: MarketStore) -> None:
        self._store = store

    # ------------------------------------------------------------------ 单批导入

    async def ingest_bars(
        self,
        datafeed: DataFeed,
        request: HistoryRequest,
        *,
        entry_point: str = "history.ingest_bars",
    ) -> IngestResult:
        """查询并写入一个合约的 K 线批次（``bar.datetime`` 为 aware 收盘时刻，
        落到 ``_delta/{1m|d}/date=.../``）。

        写入前强制校验结构化结果中的来源 / 复权证据、每行标的与周期；任何缺失、
        冲突、未知或已复权证据都整批拒绝，不产生分区文件或批次账本记录。

        ``entry_point`` 会原样写入批次账本，标识实际调用入口（如 CLI CSV 导入）。

        :raises BadRequestError: 请求周期非法 / 没有对应布局、请求时间不是 aware、
            证据非法、或适配器返回了无时区 / 标的或周期不符 / OHLC 非法数据
        """
        return await self._ingest_bars(
            datafeed,
            request,
            entry_point=entry_point,
        )

    async def _ingest_bars(
        self,
        datafeed: DataFeed,
        request: HistoryRequest,
        *,
        entry_point: str,
    ) -> IngestResult:
        interval = request.interval
        if interval is None or interval is Interval.TICK:
            raise BadRequestError("K 线导入需要分钟 / 小时 / 日线周期")
        if interval not in _SUPPORTED_INTERVALS:
            raise BadRequestError(
                f"行情库只有 1m 与 d 两种周期，不支持 {interval.value}",
                code="INVALID_INTERVAL",
            )

        self._require_aware(request)

        result = await datafeed.query_bar_history(request)
        if not isinstance(result, BarHistoryResult):
            raise BadRequestError(
                "K 线查询必须返回结构化 BarHistoryResult（行 + 来源与复权证据）",
                code="INVALID_EVIDENCE",
            )
        try:
            validate_evidence(
                result.evidence,
                expected_source=datafeed.datafeed_name,
            )
        except ValueError as exc:
            raise BadRequestError(str(exc), code="INVALID_EVIDENCE") from exc

        bars = list(result.bars)
        if not bars:
            # 空结果不创建批次、不写账本；证据仍须绑定本次调用并通过校验。
            return IngestResult(
                datafeed_name=datafeed.datafeed_name,
                instrument_key=request.instrument_key,
                interval=interval,
                fetched=0,
                start=None,
                end=None,
                batch_id=None,
            )

        for index, bar in enumerate(bars):
            self._prepare_bar(bar, request, interval, datafeed.datafeed_name)
            self._validate_prices(bar, request.instrument_key, index)

        attribution = IngestAttribution(
            evidence=result.evidence,
            entry_point=entry_point,
            request_start=request.start,
            request_end=request.end,
            input_rows=result.input_rows,
        )
        try:
            written = await asyncio.to_thread(
                self._store.append_delta,
                bars,
                interval=interval,
                attribution=attribution,
            )
        except ValueError as exc:
            raise BadRequestError(str(exc), code="INVALID_BAR") from exc

        return IngestResult(
            datafeed_name=datafeed.datafeed_name,
            instrument_key=request.instrument_key,
            interval=interval,
            fetched=written,
            start=min(bar.datetime for bar in bars),
            end=max(bar.datetime for bar in bars),
            batch_id=getattr(written, "batch_id", None),
        )

    async def ingest_ticks(self, datafeed: DataFeed, request: HistoryRequest) -> IngestResult:
        """Tick 落盘尚未实现：结构没定之前明确拒绝，不猜一种格式写进去。

        :raises BadRequestError: 总是
        """
        raise BadRequestError("tick 数据暂未实现（计划按 date/symbol 分区写入 Parquet）")

    # ------------------------------------------------------------------ 多合约同步

    async def sync_bars(
        self,
        datafeed: DataFeed,
        requests: Sequence[HistoryRequest],
    ) -> SyncReport:
        """逐个合约同步；单个失败记录后继续，返回汇总报告。

        没有「按已入库水位续跑」：水位原来存在 PostgreSQL 的概览查询里，
        行情链路离开 PostgreSQL 后不再有这个便宜入口；delta 按 ``(mic, symbol, ts)``
        增量更新，重拉整段是安全的，代价是向数据源多要一次。
        """
        results: list[IngestResult] = []
        failures: list[tuple[str, str]] = []

        for request in requests:
            try:
                result = await self._ingest_bars(
                    datafeed,
                    request,
                    entry_point="history.sync_bars",
                )
            except AppException as exc:
                failures.append((request.instrument_key, exc.message))
                logger.warning("同步失败：%s %s", request.instrument_key, exc.message)
                continue
            except Exception as exc:  # noqa: BLE001 - 外部 SDK 异常不可枚举
                failures.append((request.instrument_key, str(exc)))
                logger.exception("同步异常：%s", request.instrument_key)
                continue

            results.append(result)

        return SyncReport(results=results, failures=failures)

    # ------------------------------------------------------------------ 内部

    def _require_aware(self, request: HistoryRequest) -> None:
        for name, value in (("start", request.start), ("end", request.end)):
            if value is not None and value.tzinfo is None:
                raise BadRequestError(
                    f"历史请求的 {name} 必须是带时区的时间（aware datetime）"
                )

    @staticmethod
    def _prepare_bar(
        bar: BarData,
        request: HistoryRequest,
        interval: Interval,
        datafeed_name: str,
    ) -> None:
        if bar.datetime.tzinfo is None:
            raise BadRequestError(
                f"数据源 {datafeed_name} 返回了无时区的 K 线时间：{bar.datetime.isoformat()}"
            )

        if bar.instrument_key != request.instrument_key:
            raise BadRequestError(
                f"数据源 {datafeed_name} 返回的标的 {bar.instrument_key!r} "
                f"与请求 {request.instrument_key!r} 不一致",
                code="INVALID_BAR",
            )

        if bar.interval is None:
            bar.interval = interval
        elif bar.interval is not interval:
            raise BadRequestError(
                f"数据源 {datafeed_name} 返回的周期 {bar.interval.value} "
                f"与请求 {interval.value} 不符",
                code="INVALID_BAR",
            )

        if not bar.gateway_name:
            bar.gateway_name = datafeed_name

    @staticmethod
    def _validate_prices(bar: BarData, instrument_key: str, index: int) -> None:
        """整批写入前校验单根 OHLC；关系或数值非法按 ``INVALID_BAR`` 拒绝。"""
        label = (
            f"标的 {instrument_key} 第 {index} 根 K 线"
            f"（ts={bar.datetime.isoformat()}）"
        )
        try:
            validate_ohlc_prices(
                bar.open_price,
                bar.high_price,
                bar.low_price,
                bar.close_price,
                label=label,
            )
        except ValueError as exc:
            raise BadRequestError(str(exc), code="INVALID_BAR") from exc
