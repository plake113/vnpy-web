"""TuShare 数据源适配器测试：不联网，用假 SDK 验证映射、分页、清洗与错误。

重点不是"能否调通 TuShare"，而是把源特有知识（周期码、郑商所年份补全、
8000 行分页）和 K 线收盘时刻口径钉死在测试里，换真凭证时行为不变。
"""

from __future__ import annotations

import sys
import types
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from app.domain.enums import Exchange, Interval
from app.domain.market import HistoryRequest
from app.integrations.datafeeds.errors import DataFeedConfigError
from app.integrations.datafeeds.tushare import TushareDataFeed

TZ = ZoneInfo("Asia/Shanghai")


class FakeFrame:
    """只实现适配器用到的 DataFrame 契约：``len`` 与 ``to_dict('records')``。"""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def __len__(self) -> int:
        return len(self._rows)

    def to_dict(self, orient: str) -> list[dict[str, Any]]:
        assert orient == "records"
        return list(self._rows)


def install_fake_tushare(
    monkeypatch: pytest.MonkeyPatch,
    pages: list[list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    """把假 tushare 模块塞进 ``sys.modules``，返回记录到的调用参数。"""
    module = types.ModuleType("tushare")
    calls: list[dict[str, Any]] = []

    def set_token(token: str) -> None:
        module.token = token

    def pro_api() -> types.ModuleType:
        return module

    def pro_bar(**kwargs: Any) -> FakeFrame:
        index = len(calls)
        calls.append(kwargs)
        return FakeFrame(pages[index] if index < len(pages) else [])

    module.set_token = set_token
    module.pro_api = pro_api
    module.pro_bar = pro_bar
    monkeypatch.setitem(sys.modules, "tushare", module)

    return calls


def make_request(
    *,
    symbol: str = "rb2410",
    exchange: Exchange = Exchange.XSGE,
    interval: Interval | None = Interval.MINUTE,
    start: datetime = datetime(2026, 11, 17, 9, 0, tzinfo=TZ),
    end: datetime = datetime(2026, 11, 17, 10, 0, tzinfo=TZ),
) -> HistoryRequest:
    return HistoryRequest(
        symbol=symbol,
        exchange=exchange,
        start=start,
        end=end,
        interval=interval,
    )


async def test_missing_token_raises_config_error(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = types.SimpleNamespace(
        tushare_token="",
        tushare_calls_per_minute=180,
        datafeed_timezone="Asia/Shanghai",
    )
    monkeypatch.setattr("app.integrations.datafeeds.tushare.get_settings", lambda: settings)

    feed = TushareDataFeed(token=None)

    with pytest.raises(DataFeedConfigError, match="TUSHARE_TOKEN"):
        await feed.init()


async def test_minute_bar_keeps_source_close_time(monkeypatch: pytest.MonkeyPatch) -> None:
    install_fake_tushare(
        monkeypatch,
        [
            [
                {
                    "trade_time": "2026-11-17 09:31:00",
                    "open": 3500.0,
                    "high": 3502.0,
                    "low": 3499.0,
                    "close": 3501.0,
                    "vol": 10,
                    "amount": None,
                    "oi": None,
                }
            ]
        ],
    )
    feed = TushareDataFeed(token="token", calls_per_minute=60000)

    result = await feed.query_bar_history(make_request())
    bars = result.bars

    assert len(bars) == 1
    assert bars[0].datetime == datetime(2026, 11, 17, 9, 31, tzinfo=TZ)
    assert result.evidence.source == "TUSHARE"
    assert result.evidence.adjustment_mode.value == "none"
    assert result.evidence.evidence_type.value == "provider_parameter"
    assert dict(result.evidence.parameters) == {
        "api": "pro_bar",
        "freq": "1min",
        "adj": None,
    }
    # 缺失字段按 0 处理
    assert bars[0].turnover == 0
    assert bars[0].open_interest == 0
    assert bars[0].gateway_name == "TUSHARE"


async def test_daily_bar_uses_local_1500_close(monkeypatch: pytest.MonkeyPatch) -> None:
    install_fake_tushare(
        monkeypatch,
        [
            [
                {
                    "trade_date": "20261117",
                    "open": 3500,
                    "high": 3520,
                    "low": 3490,
                    "close": 3510,
                    "vol": 1000,
                    "amount": 3500000,
                    "oi": 5000,
                }
            ]
        ],
    )
    feed = TushareDataFeed(token="token", calls_per_minute=60000)

    result = await feed.query_bar_history(make_request(interval=Interval.DAILY))
    bars = result.bars

    assert bars[0].datetime == datetime(2026, 11, 17, 15, 0, tzinfo=TZ)
    assert result.evidence.parameters["freq"] == "D"
    assert result.evidence.parameters["adj"] is None


async def test_rows_without_open_are_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    install_fake_tushare(
        monkeypatch,
        [
            [
                {
                    "trade_time": "2026-11-17 09:31:00",
                    "open": None,
                    "high": 1,
                    "low": 1,
                    "close": 1,
                },
                {
                    "trade_time": "2026-11-17 09:32:00",
                    "open": 3500,
                    "high": 1,
                    "low": 1,
                    "close": 1,
                },
            ]
        ],
    )
    feed = TushareDataFeed(token="token", calls_per_minute=60000)

    result = await feed.query_bar_history(make_request())
    bars = result.bars

    assert len(bars) == 1
    assert bars[0].datetime.minute == 32


async def test_pagination_walks_back_from_oldest_row(monkeypatch: pytest.MonkeyPatch) -> None:
    class SmallPageFeed(TushareDataFeed):
        bar_limit = 2

    page_one = [
        {"trade_time": "2026-11-17 09:32:00", "open": 2, "high": 2, "low": 2, "close": 2},
        {"trade_time": "2026-11-17 09:31:00", "open": 1, "high": 1, "low": 1, "close": 1},
    ]
    page_two = [
        {"trade_time": "2026-11-17 09:15:00", "open": 0, "high": 0, "low": 0, "close": 0},
    ]
    calls = install_fake_tushare(monkeypatch, [page_one, page_two])

    feed = SmallPageFeed(token="token", calls_per_minute=60000)
    result = await feed.query_bar_history(make_request())
    bars = result.bars

    assert len(calls) == 2
    assert all("adj" in call and call["adj"] is None for call in calls)
    assert calls[1]["end_date"] == "2026-11-17 09:30:00"
    assert result.evidence.parameters["adj"] is None
    assert result.evidence.adjustment_mode.value == "none"
    # 翻页回退一个周期只用于避开已取到的 09:31，不把源收盘时刻减 1 分钟
    assert [bar.datetime.minute for bar in bars] == [15, 31, 32]


async def test_unsupported_interval_raises() -> None:
    feed = TushareDataFeed(token="token", calls_per_minute=60000)

    with pytest.raises(DataFeedConfigError, match="周期"):
        await feed.query_bar_history(make_request(interval=Interval.WEEKLY))


async def test_tick_history_is_not_supported() -> None:
    feed = TushareDataFeed(token="token", calls_per_minute=60000)

    with pytest.raises(NotImplementedError, match="Tick"):
        await feed.query_tick_history(make_request())


def test_czce_symbol_expands_to_four_digit_year() -> None:
    feed = TushareDataFeed(token="token")

    assert feed.to_ts_code("SR409", Exchange.XZCE) == "SR2409.ZCE"
    assert feed.to_ts_code("rb2410", Exchange.XSGE) == "RB2410.SHF"
    assert feed.to_ts_code("000001", Exchange.XSHE) == "000001.SZ"


def test_asset_classification_matches_heuristics() -> None:
    feed = TushareDataFeed(token="token")

    assert feed.to_asset("600000", Exchange.XSHG) == "E"
    assert feed.to_asset("510300", Exchange.XSHG) == "FD"
    assert feed.to_asset("399001", Exchange.XSHE) == "I"
    assert feed.to_asset("830799", Exchange.BJSE) == "E"
    assert feed.to_asset("899050", Exchange.BJSE) == "I"
    assert feed.to_asset("rb2410", Exchange.XSGE) == "FT"


async def test_retry_attempts_each_pass_explicit_adj_none_and_evidence_matches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """失败重试时每次实际 SDK 调用都显式传 adj=None，证据与实际实参一致。"""
    import asyncio

    module = types.ModuleType("tushare")
    calls: list[dict[str, Any]] = []
    attempts = 0

    def set_token(token: str) -> None:
        module.token = token

    def pro_api() -> types.ModuleType:
        return module

    def pro_bar(**kwargs: Any) -> FakeFrame:
        nonlocal attempts
        calls.append(kwargs)
        attempts += 1
        if attempts == 1:
            raise ConnectionError("transient timeout")
        return FakeFrame(
            [
                {
                    "trade_time": "2026-11-17 09:31:00",
                    "open": 3500.0,
                    "high": 3502.0,
                    "low": 3499.0,
                    "close": 3501.0,
                    "vol": 10,
                }
            ]
        )

    module.set_token = set_token
    module.pro_api = pro_api
    module.pro_bar = pro_bar
    monkeypatch.setitem(sys.modules, "tushare", module)

    async def no_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)

    feed = TushareDataFeed(token="token", calls_per_minute=60000)
    result = await feed.query_bar_history(make_request(interval=Interval.MINUTE))

    assert len(calls) == 2
    assert attempts == 2
    assert all(call["adj"] is None for call in calls)
    assert all("adj" in call for call in calls)
    assert [call["freq"] for call in calls] == ["1min", "1min"]
    assert [call["ts_code"] for call in calls] == ["RB2410.SHF", "RB2410.SHF"]
    assert [call["asset"] for call in calls] == ["FT", "FT"]
    assert result.evidence.adjustment_mode.value == "none"
    assert result.evidence.evidence_type.value == "provider_parameter"
    assert result.evidence.parameters["api"] == "pro_bar"
    assert result.evidence.parameters["freq"] == calls[-1]["freq"]
    assert result.evidence.parameters["adj"] == calls[-1]["adj"]
    assert len(result.bars) == 1
