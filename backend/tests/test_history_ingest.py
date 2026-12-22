"""历史行情入库服务测试：契约校验、UTC 落盘与分区内增量 upsert。

行情链路已离开 PostgreSQL：``ingest_bars`` 只写行情库的 delta 区
（``{market_root}/{1m,d}/_delta/date=YYYY-MM-DD/``），因此这里断言的是**文件**，
不再有 ``bars`` 表可查。
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import duckdb
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import BadRequestError
from app.crud.instruments import list_instruments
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
from app.services.history.ingest import HistoryIngestService
from app.services.market_ledger import IngestAttribution, MarketLedger
from app.services.market_store import MarketStore

TZ = ZoneInfo("Asia/Shanghai")


def make_result(
    bars: list[BarData],
    *,
    source: str = "STATIC",
) -> BarHistoryResult:
    """构造满足无复权证据要求的结构化 K 线结果。"""
    return BarHistoryResult(
        bars=tuple(bars),
        evidence=BarHistoryEvidence(
            source=source,
            adjustment_mode=AdjustmentMode.NONE,
            evidence_type=AdjustmentEvidenceType.PROVIDER_PARAMETER,
            parameters={"adj": None},
        ),
    )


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

    async def query_bar_history(self, request: HistoryRequest) -> BarHistoryResult:
        self.requests.append(request)
        return make_result([bar for bar in self.bars])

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
    symbol: str = "rb2410",
    exchange: Exchange = Exchange.XSGE,
) -> HistoryRequest:
    return HistoryRequest(
        symbol=symbol,
        exchange=exchange,
        start=start,
        end=end,
        interval=interval,
    )


def delta_parts(market_root: Path, layout: str = "1m") -> list[Path]:
    return sorted((market_root / layout / "_delta").rglob("*.parquet"))


def read_delta_rows(market_root: Path, layout: str = "1m") -> list[tuple[Any, ...]]:
    files = delta_parts(market_root, layout)
    if not files:
        return []
    conn = duckdb.connect()
    try:
        return conn.execute(
            "SELECT mic, symbol, ts, close FROM read_parquet(?) ORDER BY mic, symbol, ts",
            [[path.as_posix() for path in files]],
        ).fetchall()
    finally:
        conn.close()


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


async def test_reingest_same_day_upserts_without_duplicates(
    store: MarketStore,
    market_root: Path,
) -> None:
    """同一天重导：按 (mic, symbol, ts) 去重，delta 仍只有一个规范文件，合并后行数不翻倍。"""
    feed = StaticDataFeed([make_bar(31), make_bar(32)])
    service = HistoryIngestService(store)

    await service.ingest_bars(feed, make_request())
    await service.ingest_bars(feed, make_request())

    assert len(delta_parts(market_root)) == 1
    assert len(read_delta_rows(market_root)) == 2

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
    assert result.batch_id is None
    assert delta_parts(market_root) == []
    assert not (market_root / "_meta").exists()


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"open_price": 3502.0}, "open"),
        ({"open_price": 3498.0}, "open"),
        ({"close_price": 3502.0}, "close"),
        ({"close_price": 3498.0}, "close"),
        ({"high_price": 3498.0, "low_price": 3499.0}, "high"),
        (
            {
                "high_price": 3500.0,
                "low_price": 3500.0,
                "open_price": 3500.0,
                "close_price": 3501.0,
            },
            "close",
        ),
        ({"high_price": float("nan")}, "有限数值"),
        ({"low_price": 0.0}, "正数"),
    ],
)
async def test_invalid_ohlc_bar_rejects_whole_batch_before_write(
    store: MarketStore,
    market_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    overrides: dict[str, float],
    expected: str,
) -> None:
    bad_bar = make_bar(32)
    for name, value in overrides.items():
        setattr(bad_bar, name, value)
    calls: list[list[BarData]] = []
    original = store.append_delta

    def spy(
        rows: list[BarData],
        *,
        interval: Interval,
        attribution: IngestAttribution,
    ) -> int:
        calls.append(list(rows))
        return original(rows, interval=interval, attribution=attribution)

    monkeypatch.setattr(store, "append_delta", spy)
    feed = StaticDataFeed([make_bar(31), bad_bar])
    service = HistoryIngestService(store)

    with pytest.raises(BadRequestError) as excinfo:
        await service.ingest_bars(feed, make_request())

    error = excinfo.value
    assert error.code == "INVALID_BAR"
    message = error.message
    assert expected in message
    assert "rb2410.XSGE" in message
    assert "第 1 根" in message
    assert bad_bar.datetime.isoformat() in message
    if expected in {"open", "high", "close"}:
        assert "OHLC 价格关系非法" in message
        assert "open=" in message and "high=" in message
        assert "low=" in message and "close=" in message
    assert calls == []
    assert delta_parts(market_root) == []


async def test_invalid_ohlc_bar_reports_relation_and_preserves_existing_data(
    store: MarketStore,
    market_root: Path,
) -> None:
    service = HistoryIngestService(store)
    await service.ingest_bars(StaticDataFeed([make_bar(31)]), make_request())
    before = read_delta_rows(market_root)

    bad_bar = make_bar(31)
    bad_bar.high_price = 3500.0
    bad_bar.low_price = 3500.0
    bad_bar.open_price = 3500.0
    bad_bar.close_price = 3501.0

    with pytest.raises(BadRequestError) as excinfo:
        await service.ingest_bars(StaticDataFeed([bad_bar]), make_request())

    error = excinfo.value
    assert error.code == "INVALID_BAR"
    message = error.message
    assert "OHLC 价格关系非法" in message
    assert "low <= min(open, close) <= max(open, close) <= high" in message
    assert "rb2410.XSGE" in message
    assert "第 0 根" in message
    assert bad_bar.datetime.isoformat() in message
    assert "open=3500.0" in message
    assert "high=3500.0" in message
    assert "low=3500.0" in message
    assert "close=3501.0" in message
    assert "close" in message and "high" in message
    assert read_delta_rows(market_root) == before


@pytest.mark.parametrize(
    "prices",
    [
        (10.0, 10.0, 10.0, 10.0),
        (10.0, 10.5, 10.0, 10.5),
        (10.5, 10.5, 10.0, 10.0),
    ],
)
async def test_ingest_accepts_legal_boundary_ohlc(
    store: MarketStore,
    prices: tuple[float, float, float, float],
) -> None:
    bar = make_bar(31)
    bar.open_price, bar.high_price, bar.low_price, bar.close_price = prices
    service = HistoryIngestService(store)

    result = await service.ingest_bars(StaticDataFeed([bar]), make_request())

    assert result.fetched == 1


async def test_sync_collects_failures_without_stopping(store: MarketStore) -> None:
    class FailingFeed(DataFeed):
        datafeed_name = "FAIL"

        async def query_bar_history(self, request: HistoryRequest) -> BarHistoryResult:
            if request.symbol == "bad":
                raise RuntimeError("上游故障")
            return make_result([make_bar()], source=self.datafeed_name)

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


class PerSymbolFeed(DataFeed):
    """按请求的 symbol 返回一根同一时刻的分钟线（不联网）。"""

    datafeed_name = "STATIC"

    def __init__(self) -> None:
        self.requests: list[HistoryRequest] = []

    async def query_bar_history(self, request: HistoryRequest) -> BarHistoryResult:
        self.requests.append(request)
        close = 10.0 + float(int(request.symbol) % 100)
        return make_result(
            [
                BarData(
                    gateway_name="",
                    symbol=request.symbol,
                    exchange=request.exchange,
                    datetime=datetime(2024, 1, 2, 1, 31, tzinfo=UTC),
                    interval=None,
                    open_price=close,
                    high_price=close,
                    low_price=close,
                    close_price=close,
                    volume=10,
                )
            ],
            source=self.datafeed_name,
        )


async def test_sync_same_day_multiple_symbols_all_kept(
    store: MarketStore,
    market_root: Path,
) -> None:
    """同日逐标的同步：每个标的的增量都保留（合并前文件与合并后查询都齐全）。"""
    feed = PerSymbolFeed()
    service = HistoryIngestService(store)
    requests = [
        make_request(
            symbol=symbol,
            exchange=Exchange.XSHG,
            start=datetime(2024, 1, 2, 1, 0, tzinfo=UTC),
            end=datetime(2024, 1, 2, 2, 0, tzinfo=UTC),
        )
        for symbol in ("600000", "600001", "600002")
    ]

    report = await service.sync_bars(feed, requests)

    assert [result.instrument_key for result in report.results] == [
        "600000.XSHG",
        "600001.XSHG",
        "600002.XSHG",
    ]
    assert report.failures == []
    assert report.total_fetched == 3

    rows = read_delta_rows(market_root)
    assert [(row[0], row[1], row[2]) for row in rows] == [
        ("XSHG", "600000", datetime(2024, 1, 2, 1, 31)),
        ("XSHG", "600001", datetime(2024, 1, 2, 1, 31)),
        ("XSHG", "600002", datetime(2024, 1, 2, 1, 31)),
    ]
    assert len(delta_parts(market_root)) == 1

    store.merge("2024-01")
    bars = store.cross_section(datetime(2024, 1, 2, 1, 31, tzinfo=UTC))
    assert [bar.instrument_key for bar in bars] == [
        "600000.XSHG",
        "600001.XSHG",
        "600002.XSHG",
    ]


async def test_partial_refetch_upserts_only_matching_keys(
    store: MarketStore,
    market_root: Path,
) -> None:
    """同日局部补采：修订同键、追加新键，未涉及的其他分钟保持不变。"""
    service = HistoryIngestService(store)
    await service.ingest_bars(StaticDataFeed([make_bar(31), make_bar(32)]), make_request())

    revised = make_bar(32)
    revised.high_price = 3601.0
    revised.close_price = 3600.0
    result = await service.ingest_bars(
        StaticDataFeed([revised, make_bar(33)]),
        make_request(),
    )

    assert result.fetched == 2
    assert [(row[2], row[3]) for row in read_delta_rows(market_root)] == [
        (datetime(2026, 11, 17, 1, 31), 3500.5),
        (datetime(2026, 11, 17, 1, 32), 3600.0),
        (datetime(2026, 11, 17, 1, 33), 3500.5),
    ]

    store.merge("2026-11")
    stored = store.bars(
        "rb2410.XSGE",
        Interval.MINUTE,
        datetime(2026, 11, 17, 1, 0, tzinfo=UTC),
        datetime(2026, 11, 17, 2, 0, tzinfo=UTC),
    )
    assert [bar.close_price for bar in stored] == [3500.5, 3600.0, 3500.5]


async def test_sync_failure_leaves_other_symbols_intact(
    store: MarketStore,
    market_root: Path,
) -> None:
    """上游失败的合约单独记录，已成功标的的 delta 完整保留且报告计数准确。"""

    class PartiallyFailingFeed(DataFeed):
        datafeed_name = "FAIL"

        async def query_bar_history(self, request: HistoryRequest) -> BarHistoryResult:
            if request.symbol == "bad":
                raise RuntimeError("上游故障")
            return make_result(
                [
                    BarData(
                        gateway_name="",
                        symbol=request.symbol,
                        exchange=request.exchange,
                        datetime=datetime(2024, 1, 2, 1, 31, tzinfo=UTC),
                        interval=None,
                        open_price=10,
                        high_price=10,
                        low_price=10,
                        close_price=10,
                        volume=1,
                    )
                ],
                source=self.datafeed_name,
            )

    requests = [
        make_request(
            symbol=symbol,
            exchange=Exchange.XSHG,
            start=datetime(2024, 1, 2, 1, 0, tzinfo=UTC),
            end=datetime(2024, 1, 2, 2, 0, tzinfo=UTC),
        )
        for symbol in ("600000", "bad", "600001")
    ]

    report = await HistoryIngestService(store).sync_bars(PartiallyFailingFeed(), requests)

    assert [result.instrument_key for result in report.results] == [
        "600000.XSHG",
        "600001.XSHG",
    ]
    assert [key for key, _message in report.failures] == ["bad.XSHG"]
    assert report.total_fetched == 2
    assert [(row[1], row[2]) for row in read_delta_rows(market_root)] == [
        ("600000", datetime(2024, 1, 2, 1, 31)),
        ("600001", datetime(2024, 1, 2, 1, 31)),
    ]


async def test_sync_append_failure_not_counted(
    store: MarketStore,
    market_root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """写盘失败的请求计入 failures、不计入 fetched，其他标的照常写入。"""
    original = store.append_delta

    def flaky(
        rows: list[BarData],
        *,
        interval: Interval,
        attribution: IngestAttribution,
    ) -> int:
        if rows and rows[0].symbol == "bad":
            raise OSError("模拟写盘失败")
        return original(rows, interval=interval, attribution=attribution)

    monkeypatch.setattr(store, "append_delta", flaky)
    requests = [
        make_request(
            symbol=symbol,
            exchange=Exchange.XSHG,
            start=datetime(2024, 1, 2, 1, 0, tzinfo=UTC),
            end=datetime(2024, 1, 2, 2, 0, tzinfo=UTC),
        )
        for symbol in ("600000", "bad", "600001")
    ]

    report = await HistoryIngestService(store).sync_bars(PerSymbolFeed(), requests)

    assert [result.instrument_key for result in report.results] == [
        "600000.XSHG",
        "600001.XSHG",
    ]
    assert [key for key, _message in report.failures] == ["bad.XSHG"]
    assert report.total_fetched == 2
    assert [row[1] for row in read_delta_rows(market_root)] == ["600000", "600001"]


async def test_sync_invalid_ohlc_rejects_only_bad_instrument(
    store: MarketStore,
    market_root: Path,
) -> None:
    class InvalidOhlcFeed(DataFeed):
        datafeed_name = "INVALID"

        async def query_bar_history(self, request: HistoryRequest) -> BarHistoryResult:
            bar = BarData(
                gateway_name="",
                symbol=request.symbol,
                exchange=request.exchange,
                datetime=datetime(2024, 1, 2, 1, 31, tzinfo=UTC),
                interval=None,
                open_price=10,
                high_price=10,
                low_price=10,
                close_price=10,
                volume=1,
            )
            if request.symbol == "600001":
                bar.close_price = 11
            return make_result([bar], source=self.datafeed_name)

    requests = [
        make_request(
            symbol=symbol,
            exchange=Exchange.XSHG,
            start=datetime(2024, 1, 2, 1, 0, tzinfo=UTC),
            end=datetime(2024, 1, 2, 2, 0, tzinfo=UTC),
        )
        for symbol in ("600000", "600001", "600002")
    ]

    report = await HistoryIngestService(store).sync_bars(InvalidOhlcFeed(), requests)

    assert [result.instrument_key for result in report.results] == [
        "600000.XSHG",
        "600002.XSHG",
    ]
    assert [key for key, _message in report.failures] == ["600001.XSHG"]
    failure_message = report.failures[0][1]
    assert "OHLC 价格关系非法" in failure_message
    assert "600001.XSHG" in failure_message
    assert "close=11" in failure_message
    assert report.total_fetched == 2
    assert [row[1] for row in read_delta_rows(market_root)] == ["600000", "600002"]


# ------------------------------------------------------------------ #68 来源 / 复权证据契约


class EvidenceFeed(DataFeed):
    """按构造参数返回指定结果或证据的数据源，用来验证服务层拒绝逻辑。"""

    def __init__(
        self,
        *,
        result: object,
        name: str = "STATIC",
    ) -> None:
        self.datafeed_name = name
        self.result = result

    async def query_bar_history(self, request: HistoryRequest) -> BarHistoryResult:
        return self.result  # type: ignore[return-value]


class EvidenceOverrideFeed(StaticDataFeed):
    """返回指定证据结构的结果（包含故意非法的组合）。"""

    def __init__(
        self,
        bars: list[BarData],
        *,
        source: str = "STATIC",
        mode: AdjustmentMode = AdjustmentMode.NONE,
        evidence_type: AdjustmentEvidenceType = AdjustmentEvidenceType.PROVIDER_PARAMETER,
        parameters: dict[str, Any] | None = None,
        source_label: str | None = None,
    ) -> None:
        super().__init__(bars)
        self.evidence = BarHistoryEvidence(
            source=source,
            source_label=source_label,
            adjustment_mode=mode,
            evidence_type=evidence_type,
            parameters=parameters if parameters is not None else {"adj": None},
        )

    async def query_bar_history(self, request: HistoryRequest) -> BarHistoryResult:
        self.requests.append(request)
        return BarHistoryResult(bars=tuple(self.bars), evidence=self.evidence)


async def test_ingest_requires_structured_result_with_valid_no_adjustment_evidence(
    store: MarketStore,
    market_root: Path,
) -> None:
    service = HistoryIngestService(store)
    feed = EvidenceFeed(result=[make_bar()])
    with pytest.raises(BadRequestError, match="BarHistoryResult") as excinfo:
        await service.ingest_bars(feed, make_request())
    assert excinfo.value.code == "INVALID_EVIDENCE"
    assert delta_parts(market_root) == []
    assert not (market_root / "_meta" / "ingest_ledger").exists()


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({"source": "OTHER"}, "不一致"),
        ({"mode": AdjustmentMode.ADJUSTED}, "已复权"),
        ({"mode": AdjustmentMode.UNKNOWN}, "未知"),
        ({"mode": AdjustmentMode.MIXED}, "mixed"),
        ({"evidence_type": AdjustmentEvidenceType.UNKNOWN}, "证据类型未知"),
        ({"parameters": {}}, "缺少实际无复权参数"),
        ({"parameters": {"adj": "qfq"}}, "不表示无复权"),
        ({"parameters": {"adj": None, "dividend_type": "qfq"}}, "冲突"),
        (
            {
                "evidence_type": AdjustmentEvidenceType.OPERATOR_ASSERTION,
                "parameters": {"declaration": "none"},
                "source_label": None,
            },
            "来源标签",
        ),
        (
            {
                "evidence_type": AdjustmentEvidenceType.OPERATOR_ASSERTION,
                "parameters": {"declaration": "qfq"},
                "source_label": "manual",
            },
            "非法或与证据冲突",
        ),
        (
            {
                "evidence_type": AdjustmentEvidenceType.OPERATOR_ASSERTION,
                "parameters": {"note": "raw"},
                "source_label": "manual",
            },
            "缺少明确的无复权声明",
        ),
    ],
)
async def test_ingest_rejects_invalid_or_adjusted_evidence_before_write(
    store: MarketStore,
    market_root: Path,
    kwargs: dict[str, Any],
    expected: str,
) -> None:
    service = HistoryIngestService(store)
    feed = EvidenceOverrideFeed([make_bar()], **kwargs)

    with pytest.raises(BadRequestError, match=expected) as excinfo:
        await service.ingest_bars(feed, make_request())

    assert excinfo.value.code == "INVALID_EVIDENCE"
    assert delta_parts(market_root) == []
    assert not (market_root / "_meta" / "ingest_ledger").exists()


async def test_ingest_accepts_operator_assertion_and_reports_it_distinctly(
    store: MarketStore,
    market_root: Path,
) -> None:
    feed = EvidenceOverrideFeed(
        [make_bar()],
        source="CSV",
        evidence_type=AdjustmentEvidenceType.OPERATOR_ASSERTION,
        source_label="manual-rb-2026-11",
        parameters={"declaration": "none"},
    )
    feed.datafeed_name = "CSV"
    service = HistoryIngestService(store)

    result = await service.ingest_bars(feed, make_request(), entry_point="cli.import-csv")

    assert result.batch_id is not None
    record = MarketLedger(market_root).lookup([result.batch_id])[result.batch_id]
    assert record.evidence_type is AdjustmentEvidenceType.OPERATOR_ASSERTION
    assert record.source == "CSV"
    assert record.source_label == "manual-rb-2026-11"
    assert record.evidence_parameters == {"declaration": "none"}
    assert record.entry_point == "cli.import-csv"
    assert record.adjustment_mode is AdjustmentMode.NONE


@pytest.mark.parametrize(
    ("bad_bar_kwargs", "expected"),
    [
        ({"symbol": "rb2501"}, "与请求"),
        ({"interval": Interval.DAILY}, "周期"),
    ],
)
async def test_ingest_rejects_row_symbol_or_interval_mismatch_before_write(
    store: MarketStore,
    market_root: Path,
    bad_bar_kwargs: dict[str, Any],
    expected: str,
) -> None:
    bad_bar = make_bar(32)
    if "symbol" in bad_bar_kwargs:
        bad_bar.symbol = bad_bar_kwargs["symbol"]
    if "interval" in bad_bar_kwargs:
        bad_bar.interval = bad_bar_kwargs["interval"]
    feed = StaticDataFeed([make_bar(31), bad_bar])
    service = HistoryIngestService(store)

    with pytest.raises(BadRequestError, match=expected) as excinfo:
        await service.ingest_bars(feed, make_request())

    assert excinfo.value.code == "INVALID_BAR"
    assert delta_parts(market_root) == []
    assert not (market_root / "_meta" / "ingest_ledger").exists()


async def test_ingest_batch_record_counts_dedupe_range_and_attribution(
    store: MarketStore,
    market_root: Path,
) -> None:
    first = make_bar(31)
    duplicate = make_bar(31)
    duplicate.close_price = 3510.0
    duplicate.high_price = 3511.0
    last = make_bar(32)
    feed = StaticDataFeed([first, duplicate, last])
    request = make_request(
        start=datetime(2026, 11, 17, 9, 0, tzinfo=TZ),
        end=datetime(2026, 11, 17, 14, 0, tzinfo=TZ),
    )
    service = HistoryIngestService(store)

    result = await service.ingest_bars(feed, request, entry_point="test.entry")

    # 输入 3 行，同键去重后写入 2 行；记录里同时保留输入与落盘计数。
    assert result.fetched == 2
    assert result.batch_id is not None
    record = MarketLedger(market_root).lookup([result.batch_id])[result.batch_id]
    assert record.instrument_key == "rb2410.XSGE"
    assert record.interval == "1m"
    assert record.source == "STATIC"
    assert record.entry_point == "test.entry"
    assert record.input_rows == 3
    assert record.written_rows == 2
    assert record.request_start == datetime(2026, 11, 17, 1, 0, tzinfo=UTC)
    assert record.request_end == datetime(2026, 11, 17, 6, 0, tzinfo=UTC)
    assert record.actual_start == datetime(2026, 11, 17, 1, 31, tzinfo=UTC)
    assert record.actual_end == datetime(2026, 11, 17, 1, 32, tzinfo=UTC)
    assert record.adjustment_mode is AdjustmentMode.NONE
    assert record.evidence_type is AdjustmentEvidenceType.PROVIDER_PARAMETER
    assert record.evidence_parameters == {"adj": None}
    assert record.recorded_at.tzinfo is not None

    conn = duckdb.connect()
    try:
        rows = conn.execute(
            "SELECT ts, close, ingest_batch_id FROM read_parquet(?) ORDER BY ts",
            [[path.as_posix() for path in delta_parts(market_root)]],
        ).fetchall()
    finally:
        conn.close()
    assert rows == [
        (datetime(2026, 11, 17, 1, 31), 3510.0, result.batch_id),
        (datetime(2026, 11, 17, 1, 32), 3500.5, result.batch_id),
    ]


async def test_sync_bars_creates_one_batch_per_instrument(
    store: MarketStore,
    market_root: Path,
) -> None:
    service = HistoryIngestService(store)
    requests = [
        make_request(
            symbol=symbol,
            exchange=Exchange.XSHG,
            start=datetime(2024, 1, 2, 1, 0, tzinfo=UTC),
            end=datetime(2024, 1, 2, 2, 0, tzinfo=UTC),
        )
        for symbol in ("600000", "600001", "600002")
    ]

    report = await service.sync_bars(PerSymbolFeed(), requests)

    batch_ids = [result.batch_id for result in report.results]
    assert len(batch_ids) == 3
    assert all(batch_id is not None for batch_id in batch_ids)
    assert len(set(batch_ids)) == 3
    ledger = MarketLedger(market_root)
    records = ledger.lookup([batch_id for batch_id in batch_ids if batch_id])
    assert len(records) == 3
    assert {record.instrument_key for record in records.values()} == {
        "600000.XSHG",
        "600001.XSHG",
        "600002.XSHG",
    }
    assert {record.entry_point for record in records.values()} == {"history.sync_bars"}
    conn = duckdb.connect()
    try:
        rows = conn.execute(
            "SELECT symbol, ingest_batch_id FROM read_parquet(?) ORDER BY symbol",
            [[path.as_posix() for path in delta_parts(market_root)]],
        ).fetchall()
    finally:
        conn.close()
    assert [row[1] for row in rows] == batch_ids


async def test_sync_bars_failed_instrument_creates_no_batch(
    store: MarketStore,
    market_root: Path,
) -> None:
    class FailingEvidenceFeed(DataFeed):
        datafeed_name = "FAIL"

        async def query_bar_history(self, request: HistoryRequest) -> BarHistoryResult:
            if request.symbol == "bad":
                return BarHistoryResult(
                    bars=(),
                    evidence=BarHistoryEvidence(
                        source="FAIL",
                        adjustment_mode=AdjustmentMode.ADJUSTED,
                        evidence_type=AdjustmentEvidenceType.PROVIDER_PARAMETER,
                        parameters={"adj": "qfq"},
                    ),
                )
            return make_result(
                [
                    BarData(
                        gateway_name="",
                        symbol=request.symbol,
                        exchange=request.exchange,
                        datetime=datetime(2024, 1, 2, 1, 31, tzinfo=UTC),
                        interval=None,
                        open_price=10,
                        high_price=10,
                        low_price=10,
                        close_price=10,
                        volume=1,
                    )
                ],
                source="FAIL",
            )

    requests = [
        make_request(
            symbol=symbol,
            exchange=Exchange.XSHG,
            start=datetime(2024, 1, 2, 1, 0, tzinfo=UTC),
            end=datetime(2024, 1, 2, 2, 0, tzinfo=UTC),
        )
        for symbol in ("600000", "bad")
    ]

    report = await HistoryIngestService(store).sync_bars(FailingEvidenceFeed(), requests)

    assert [result.instrument_key for result in report.results] == ["600000.XSHG"]
    assert [key for key, _ in report.failures] == ["bad.XSHG"]
    all_records = list(MarketLedger(market_root).iter_records())
    assert [record.instrument_key for record in all_records] == ["600000.XSHG"]
    assert all_records[0].batch_id == report.results[0].batch_id
