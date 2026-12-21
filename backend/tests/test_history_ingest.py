"""历史行情入库服务测试：契约校验、UTC 落盘与按天幂等。

行情链路已离开 PostgreSQL：``ingest_bars`` 只写行情库的 delta 区
（``{market_root}/{1m,d}/_delta/date=YYYY-MM-DD/``），因此这里断言的是**文件**，
不再有 ``bars`` 表可查。
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import BadRequestError
from app.crud.instruments import list_instruments
from app.domain.enums import Exchange, Interval
from app.domain.market import BarData, HistoryRequest, TickData
from app.integrations.datafeed import DataFeed
from app.services.history.ingest import HistoryIngestService
from app.services.market_store import MarketStore

TZ = ZoneInfo("Asia/Shanghai")


class StaticDataFeed(DataFeed):
    """返回固定批次并记录请求，用来验证服务层行为（不联网）。"""

    datafeed_name = "STATIC"

    def __init__(
        self,
        bars: list[BarData] | None = None,
        ticks: list[TickData] | None = None,
    ) -> None:
        self.bars = list(bars or [])
        self.ticks = list(ticks or [])
        self.requests: list[HistoryRequest] = []

    async def query_bar_history(self, request: HistoryRequest) -> list[BarData]:
        self.requests.append(request)
        return [bar for bar in self.bars]

    async def query_tick_history(self, request: HistoryRequest) -> list[TickData]:
        self.requests.append(request)
        return [tick for tick in self.ticks]


@pytest.fixture
def store(market_root: Path) -> Iterator[MarketStore]:
    """空行情库（tmp_path），测试自己往里写 delta。"""
    instance = MarketStore(market_root)
    try:
        yield instance
    finally:
        instance.close()


def make_bar(
    minute: int = 31,
    *,
    hour: int = 9,
    interval: Interval | None = None,
    gateway_name: str = "",
    tz: ZoneInfo = TZ,
) -> BarData:
    return BarData(
        gateway_name=gateway_name,
        symbol="rb2410",
        exchange=Exchange.XSGE,
        datetime=datetime(2026, 11, 17, hour, minute, tzinfo=tz),
        interval=interval,
        open_price=3500,
        high_price=3501,
        low_price=3499,
        close_price=3500.5,
        volume=10,
    )


def make_request(
    *,
    start: datetime = datetime(2026, 11, 17, 9, 0, tzinfo=TZ),
    end: datetime | None = datetime(2026, 11, 17, 10, 0, tzinfo=TZ),
    interval: Interval | None = Interval.MINUTE,
) -> HistoryRequest:
    return HistoryRequest(
        symbol="rb2410",
        exchange=Exchange.XSGE,
        start=start,
        end=end,
        interval=interval,
    )


def delta_parts(market_root: Path, layout: str = "1m") -> list[Path]:
    return sorted((market_root / layout / "_delta").rglob("part-*.parquet"))


async def test_ingest_writes_delta_and_keeps_utc(
    store: MarketStore,
    market_root: Path,
) -> None:
    feed = StaticDataFeed([make_bar(31, interval=None, gateway_name="")])
    service = HistoryIngestService(store)

    result = await service.ingest_bars(feed, make_request())

    assert result.fetched == 1
    assert result.interval is Interval.MINUTE
    parts = delta_parts(market_root)
    assert len(parts) == 1
    # 09:31 上海收盘 == 01:31 UTC，delta 按 UTC 日期分区
    assert parts[0].parent.name == "date=2026-11-17"

    # 合并后才在 ts_major 里可见：时间补成 UTC，周期与合约键正确
    store.merge("2026-11")
    stored = store.bars(
        "rb2410.XSGE",
        Interval.MINUTE,
        datetime(2026, 11, 17, 1, 0, tzinfo=UTC),
        datetime(2026, 11, 17, 2, 0, tzinfo=UTC),
    )
    assert [bar.datetime for bar in stored] == [datetime(2026, 11, 17, 1, 31, tzinfo=UTC)]
    assert stored[0].interval is Interval.MINUTE
    assert stored[0].symbol == "rb2410"
    assert stored[0].exchange is Exchange.XSGE
    assert stored[0].volume == 10.0


async def test_reingest_same_day_overwrites(
    store: MarketStore,
    market_root: Path,
) -> None:
    """同一天重导：先删当天目录，delta 里仍只有一个 part，合并后行数不翻倍。"""
    feed = StaticDataFeed([make_bar(31), make_bar(32)])
    service = HistoryIngestService(store)

    await service.ingest_bars(feed, make_request())
    await service.ingest_bars(feed, make_request())

    assert len(delta_parts(market_root)) == 1

    store.merge("2026-11")
    stored = store.bars(
        "rb2410.XSGE",
        Interval.MINUTE,
        datetime(2026, 11, 17, 1, 0, tzinfo=UTC),
        datetime(2026, 11, 17, 2, 0, tzinfo=UTC),
    )
    assert len(stored) == 2


async def test_ingest_does_not_touch_instruments(
    store: MarketStore,
    db_session: AsyncSession,
    market_root: Path,
) -> None:
    """Parquet 的行自带 mic / symbol，写行情不需要登记主数据（也不再碰 PG）。"""
    service = HistoryIngestService(store)

    await service.ingest_bars(StaticDataFeed([make_bar()]), make_request())

    assert list(await list_instruments(db_session)) == []
    assert len(delta_parts(market_root)) == 1


async def test_ingest_daily_writes_daily_layout(
    store: MarketStore,
    market_root: Path,
) -> None:
    service = HistoryIngestService(store)

    result = await service.ingest_bars(
        StaticDataFeed([make_bar(hour=15, minute=0, interval=None)]),
        make_request(interval=Interval.DAILY),
    )

    assert result.interval is Interval.DAILY
    assert delta_parts(market_root, layout="d")
    assert delta_parts(market_root, layout="1m") == []

    store.merge("d")
    stored = store.bars(
        "rb2410.XSGE",
        Interval.DAILY,
        datetime(2026, 11, 17, 7, 0, tzinfo=UTC),
        datetime(2026, 11, 18, tzinfo=UTC),
    )
    assert len(stored) == 1
    assert stored[0].interval is Interval.DAILY
    assert stored[0].datetime == datetime(2026, 11, 17, 7, 0, tzinfo=UTC)


async def test_naive_bar_time_is_rejected(store: MarketStore, market_root: Path) -> None:
    naive_bar = make_bar(31)
    naive_bar.datetime = datetime(2026, 11, 17, 9, 31)
    service = HistoryIngestService(store)

    with pytest.raises(BadRequestError, match="无时区"):
        await service.ingest_bars(StaticDataFeed([naive_bar]), make_request())

    assert delta_parts(market_root) == []


async def test_naive_request_time_is_rejected(store: MarketStore) -> None:
    service = HistoryIngestService(store)
    request = make_request(start=datetime(2026, 11, 17, 9, 0))

    with pytest.raises(BadRequestError, match="带时区"):
        await service.ingest_bars(StaticDataFeed([make_bar()]), request)


async def test_tick_interval_rejected_for_bar_ingest(store: MarketStore) -> None:
    service = HistoryIngestService(store)

    with pytest.raises(BadRequestError, match="K 线"):
        await service.ingest_bars(
            StaticDataFeed([make_bar()]),
            make_request(interval=Interval.TICK),
        )


async def test_hour_interval_rejected(store: MarketStore) -> None:
    """行情库只有 1m / d：小时线由 1m 聚合，不在入库链路里生成。"""
    service = HistoryIngestService(store)

    with pytest.raises(BadRequestError, match="1m 与 d"):
        await service.ingest_bars(
            StaticDataFeed([make_bar()]),
            make_request(interval=Interval.HOUR),
        )


async def test_ingest_ticks_is_explicitly_unimplemented(store: MarketStore) -> None:
    service = HistoryIngestService(store)

    with pytest.raises(BadRequestError, match="tick 数据暂未实现"):
        await service.ingest_ticks(StaticDataFeed(), make_request(interval=None))


async def test_ingest_empty_batch_returns_zero(store: MarketStore, market_root: Path) -> None:
    service = HistoryIngestService(store)

    result = await service.ingest_bars(StaticDataFeed([]), make_request())

    assert result.fetched == 0
    assert result.start is None
    assert delta_parts(market_root) == []


async def test_sync_collects_failures_without_stopping(store: MarketStore) -> None:
    class FailingFeed(DataFeed):
        datafeed_name = "FAIL"

        async def query_bar_history(self, request: HistoryRequest) -> list[BarData]:
            if request.symbol == "bad":
                raise RuntimeError("上游故障")
            return [make_bar()]

    service = HistoryIngestService(store)
    requests = [
        HistoryRequest(
            symbol="rb2410",
            exchange=Exchange.XSGE,
            start=datetime(2026, 11, 17, 9, 0, tzinfo=TZ),
            end=datetime(2026, 11, 17, 10, 0, tzinfo=TZ),
            interval=Interval.MINUTE,
        ),
        HistoryRequest(
            symbol="bad",
            exchange=Exchange.XSGE,
            start=datetime(2026, 11, 17, 9, 0, tzinfo=TZ),
            end=datetime(2026, 11, 17, 10, 0, tzinfo=TZ),
            interval=Interval.MINUTE,
        ),
    ]

    report = await service.sync_bars(FailingFeed(), requests)

    assert len(report.results) == 1
    assert len(report.failures) == 1
    assert report.failures[0][0] == "bad.XSGE"
    assert report.total_fetched == 1
