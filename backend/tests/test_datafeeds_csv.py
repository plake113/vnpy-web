"""CSV 数据源适配器测试：时间语义、清洗、过滤与配置错误。"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from app.domain.enums import Exchange, Interval
from app.domain.market import HistoryRequest
from app.integrations.datafeeds.csv import CsvDataFeed
from app.integrations.datafeeds.errors import DataFeedConfigError

TZ = ZoneInfo("Asia/Shanghai")

BAR_CSV = """datetime,symbol,exchange,open,high,low,close,volume,interval
2026-11-17 09:32:00,rb2410,XSGE,3502,3505,3501,3504,10,1m
2026-11-17 09:30:00,rb2410,XSGE,3500,3503,3499,3502,12,1m
2026-11-17 09:30:00,rb2410,XSGE,3500,3503,3499,3503,13,1m
2026-11-17 09:33:00,rb2410,XSGE,,,,,10,1m
2026-11-17 09:30:00,IF2412,CCFX,4000,4005,3995,4002,5,1m
"""

TICK_CSV = """datetime,symbol,exchange,last_price,bid_price_1,bid_volume_1,ask_price_1,ask_volume_1
2026-11-17 09:30:00.500,rb2410,XSGE,3501,3500,5,3502,7
2026-11-17 09:30:00.500,rb2410,XSGE,3503,3502,6,3504,8
"""

NO_INTERVAL_CSV = """datetime,symbol,exchange,open,high,low,close,volume
2026-11-17 09:30:00,rb2410,XSGE,3500,3503,3499,3502,12
"""


def write_csv(tmp_path: Path, content: str, name: str = "data.csv") -> Path:
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    return path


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


async def test_bar_query_is_sorted_deduped_and_aware(tmp_path: Path) -> None:
    feed = CsvDataFeed(
        write_csv(tmp_path, BAR_CSV), source_label="manual-csv", no_adjustment_declaration="none"
    )
    await feed.init()

    result = await feed.query_bar_history(make_request())

    bars = result.bars

    assert result.evidence.source == "CSV"
    assert result.evidence.source_label == "manual-csv"
    assert result.evidence.adjustment_mode.value == "none"
    assert result.evidence.evidence_type.value == "operator_assertion"
    assert dict(result.evidence.parameters) == {"declaration": "none"}
    assert [bar.datetime for bar in bars] == [
        datetime(2026, 11, 17, 9, 30, tzinfo=TZ),
        datetime(2026, 11, 17, 9, 32, tzinfo=TZ),
    ]
    # 同一时间后出现的一行覆盖先出现的
    assert bars[0].close_price == 3503
    assert bars[0].volume == 13
    # 时间是 aware 的上海时区
    assert bars[0].datetime.utcoffset() is not None
    assert bars[0].gateway_name == "CSV"


async def test_bar_query_filters_by_time_range(tmp_path: Path) -> None:
    feed = CsvDataFeed(
        write_csv(tmp_path, BAR_CSV), source_label="manual-csv", no_adjustment_declaration="none"
    )
    await feed.init()

    result = await feed.query_bar_history(
        make_request(start=datetime(2026, 11, 17, 9, 31, tzinfo=TZ))
    )
    bars = result.bars

    assert [bar.datetime.minute for bar in bars] == [32]


async def test_bar_query_ignores_other_symbols(tmp_path: Path) -> None:
    feed = CsvDataFeed(
        write_csv(tmp_path, BAR_CSV), source_label="manual-csv", no_adjustment_declaration="none"
    )
    await feed.init()

    result = await feed.query_bar_history(make_request())

    bars = result.bars

    assert {bar.instrument_key for bar in bars} == {"rb2410.XSGE"}


async def test_interval_column_is_used_when_request_has_no_interval(tmp_path: Path) -> None:
    feed = CsvDataFeed(
        write_csv(tmp_path, BAR_CSV), source_label="manual-csv", no_adjustment_declaration="none"
    )
    await feed.init()

    result = await feed.query_bar_history(make_request(interval=None))

    bars = result.bars

    assert bars[0].interval is Interval.MINUTE


async def test_interval_falls_back_to_request(tmp_path: Path) -> None:
    feed = CsvDataFeed(
        write_csv(tmp_path, NO_INTERVAL_CSV),
        source_label="manual-csv",
        no_adjustment_declaration="none",
    )
    await feed.init()

    result = await feed.query_bar_history(make_request(interval=Interval.HOUR))

    bars = result.bars

    assert bars[0].interval is Interval.HOUR


async def test_missing_interval_raises(tmp_path: Path) -> None:
    feed = CsvDataFeed(
        write_csv(tmp_path, NO_INTERVAL_CSV),
        source_label="manual-csv",
        no_adjustment_declaration="none",
    )
    await feed.init()

    with pytest.raises(DataFeedConfigError, match="interval"):
        await feed.query_bar_history(make_request(interval=None))


async def test_missing_required_column_raises(tmp_path: Path) -> None:
    broken = BAR_CSV.replace("close,volume", "volume")
    feed = CsvDataFeed(
        write_csv(tmp_path, broken), source_label="manual-csv", no_adjustment_declaration="none"
    )
    await feed.init()

    with pytest.raises(DataFeedConfigError, match="缺少必需列"):
        await feed.query_bar_history(make_request())


async def test_missing_file_raises(tmp_path: Path) -> None:
    feed = CsvDataFeed(
        tmp_path / "nope.csv", source_label="manual-csv", no_adjustment_declaration="none"
    )

    with pytest.raises(DataFeedConfigError, match="不存在"):
        await feed.init()


async def test_tick_query_parses_prices_and_dedupes(tmp_path: Path) -> None:
    feed = CsvDataFeed(
        write_csv(tmp_path, TICK_CSV), source_label="manual-csv", no_adjustment_declaration="none"
    )
    await feed.init()

    ticks = await feed.query_tick_history(make_request(interval=None))

    assert len(ticks) == 1
    assert ticks[0].last_price == 3503
    assert ticks[0].bid_price_1 == 3502
    assert ticks[0].ask_volume_1 == 8
    assert ticks[0].datetime == datetime(2026, 11, 17, 9, 30, 0, 500_000, tzinfo=TZ)


@pytest.mark.parametrize(
    ("source_label", "declaration", "match"),
    [
        ("", "none", "来源标签"),
        ("   ", "none", "来源标签"),
        (None, "none", "来源标签"),
        ("manual-csv", "", "不复权"),
        ("manual-csv", "qfq", "不复权"),
        ("manual-csv", None, "不复权"),
    ],
)
def test_constructor_requires_explicit_source_label_and_no_adjustment_declaration(
    tmp_path: Path,
    source_label: object,
    declaration: object,
    match: str,
) -> None:
    """CSV 无默认来源标签与声明；非法参数在打开文件前拒绝。"""
    path = write_csv(tmp_path, BAR_CSV)
    before = path.read_bytes()

    with pytest.raises(DataFeedConfigError, match=match):
        CsvDataFeed(
            path,
            source_label=source_label,  # type: ignore[arg-type]
            no_adjustment_declaration=declaration,  # type: ignore[arg-type]
        )

    assert path.read_bytes() == before
    assert not (tmp_path / "_meta").exists()
