"""历史行情入库服务测试：契约校验、UTC 存储、幂等与水位增量。"""

from __future__ import annotations

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.exceptions import BadRequestError
from app.crud.market_data import count_bars, load_bars
from app.domain.enums import Exchange, Interval
from app.domain.market import BarData, HistoryRequest, TickData
from app.integrations.datafeed import DataFeed
from app.services.history.ingest import HistoryIngestService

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


def make_bar(
    minute: int = 30,
    *,
    interval: Interval | None = None,
    gateway_name: str = "",
    tz: ZoneInfo = TZ,
) -> BarData:
    return BarData(
        gateway_name=gateway_name,
        symbol="rb2410",
        exchange=Exchange.SHFE,
        datetime=datetime(2026, 11, 17, 9, minute, tzinfo=tz),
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
        exchange=Exchange.SHFE,
        start=start,
        end=end,
        interval=interval,
    )


async def test_ingest_fills_interval_and_gateway_and_stores_utc(
    db_session: AsyncSession,
) -> None:
    feed = StaticDataFeed([make_bar(30, interval=None, gateway_name="")])
    service = HistoryIngestService(db_session)

    result = await service.ingest_bars(feed, make_request())

    assert result.fetched == 1
    stored = await load_bars(
        db_session,
        "rb2410.SHFE",
        Interval.MINUTE,
        datetime(2026, 11, 17, 9, 0, tzinfo=TZ),
        datetime(2026, 11, 17, 10, 0, tzinfo=TZ),
    )
    assert len(stored) == 1
    assert stored[0].interval is Interval.MINUTE
    assert stored[0].gateway_name == "STATIC"
    # 09:30 上海时间 == 01:30 UTC
    assert stored[0].datetime == datetime(2026, 11, 17, 1, 30, tzinfo=UTC)


async def test_reingest_is_idempotent(db_session: AsyncSession) -> None:
    feed = StaticDataFeed([make_bar(30), make_bar(31)])
    service = HistoryIngestService(db_session)

    await service.ingest_bars(feed, make_request())
    await service.ingest_bars(feed, make_request())

    stored = await count_bars(
        db_session,
        "rb2410.SHFE",
        Interval.MINUTE,
        datetime(2026, 11, 17, 9, 0, tzinfo=TZ),
        datetime(2026, 11, 17, 10, 0, tzinfo=TZ),
    )
    assert stored == 2


async def test_naive_bar_time_is_rejected(db_session: AsyncSession) -> None:
    naive_bar = make_bar(30)
    naive_bar.datetime = datetime(2026, 11, 17, 9, 30)
    service = HistoryIngestService(db_session)

    with pytest.raises(BadRequestError, match="无时区"):
        await service.ingest_bars(StaticDataFeed([naive_bar]), make_request())


async def test_naive_request_time_is_rejected(db_session: AsyncSession) -> None:
    service = HistoryIngestService(db_session)
    request = make_request(start=datetime(2026, 11, 17, 9, 0))

    with pytest.raises(BadRequestError, match="带时区"):
        await service.ingest_bars(StaticDataFeed([make_bar()]), request)


async def test_tick_interval_rejected_for_bar_ingest(db_session: AsyncSession) -> None:
    service = HistoryIngestService(db_session)

    with pytest.raises(BadRequestError, match="K 线"):
        await service.ingest_bars(
            StaticDataFeed([make_bar()]),
            make_request(interval=Interval.TICK),
        )


async def test_latest_bar_time_returns_watermark(db_session: AsyncSession) -> None:
    feed = StaticDataFeed([make_bar(30), make_bar(31)])
    service = HistoryIngestService(db_session)
    await service.ingest_bars(feed, make_request())

    watermark = await service.latest_bar_time("rb2410.SHFE", Interval.MINUTE)

    assert watermark == datetime(2026, 11, 17, 9, 31, tzinfo=TZ)


async def test_sync_resumes_from_watermark(db_session: AsyncSession) -> None:
    feed = StaticDataFeed([make_bar(30), make_bar(31)])
    service = HistoryIngestService(db_session)
    request = make_request(start=datetime(2026, 11, 17, 9, 0, tzinfo=TZ))

    await service.sync_bars(feed, [request])
    await service.sync_bars(feed, [request])

    assert feed.requests[0].start == datetime(2026, 11, 17, 9, 0, tzinfo=TZ)
    assert feed.requests[1].start == datetime(2026, 11, 17, 9, 31, tzinfo=TZ)


async def test_sync_without_resume_keeps_requested_start(db_session: AsyncSession) -> None:
    feed = StaticDataFeed([make_bar(30)])
    service = HistoryIngestService(db_session)
    request = make_request(start=datetime(2026, 11, 17, 9, 0, tzinfo=TZ))

    await service.sync_bars(feed, [request], resume=False)
    await service.sync_bars(feed, [request], resume=False)

    assert feed.requests[1].start == datetime(2026, 11, 17, 9, 0, tzinfo=TZ)


async def test_sync_collects_failures_without_stopping(
    db_session: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    class FailingFeed(DataFeed):
        datafeed_name = "FAIL"

        async def query_bar_history(self, request: HistoryRequest) -> list[BarData]:
            if request.symbol == "bad":
                raise RuntimeError("上游故障")
            return [make_bar()]

    feed = FailingFeed()
    service = HistoryIngestService(db_session)
    requests = [
        HistoryRequest(
            symbol="rb2410",
            exchange=Exchange.SHFE,
            start=datetime(2026, 11, 17, 9, 0, tzinfo=TZ),
            end=datetime(2026, 11, 17, 10, 0, tzinfo=TZ),
            interval=Interval.MINUTE,
        ),
        HistoryRequest(
            symbol="bad",
            exchange=Exchange.SHFE,
            start=datetime(2026, 11, 17, 9, 0, tzinfo=TZ),
            end=datetime(2026, 11, 17, 10, 0, tzinfo=TZ),
            interval=Interval.MINUTE,
        ),
    ]

    report = await service.sync_bars(feed, requests)

    assert len(report.results) == 1
    assert len(report.failures) == 1
    assert report.failures[0][0] == "bad.SHFE"
    assert report.total_fetched == 1


async def test_ingest_ticks_stores_rows(db_session: AsyncSession) -> None:
    tick = TickData(
        gateway_name="",
        symbol="rb2410",
        exchange=Exchange.SHFE,
        datetime=datetime(2026, 11, 17, 9, 30, tzinfo=TZ),
        last_price=3501,
    )
    feed = StaticDataFeed(ticks=[tick])
    service = HistoryIngestService(db_session)

    result = await service.ingest_ticks(feed, make_request(interval=None))

    assert result.fetched == 1
    assert result.interval is Interval.TICK
    assert tick.gateway_name == "STATIC"
