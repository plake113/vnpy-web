"""迅投研（XT）适配器测试：毫秒时间戳、集合竞价合并、五档与过滤规则。

用假 ``xtquant`` 模块替代 SDK，不联网、不需要客户端。
"""

from __future__ import annotations

import sys
import types
from datetime import datetime
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from app.domain.enums import Exchange, Interval
from app.domain.market import HistoryRequest
from app.integrations.datafeeds.errors import DataFeedConfigError
from app.integrations.datafeeds.xt import XtDataFeed

TZ = ZoneInfo("Asia/Shanghai")


def ms(value: datetime) -> int:
    return int(value.timestamp() * 1000)


class FakeFrame:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def __len__(self) -> int:
        return len(self._rows)

    def itertuples(self) -> list[Any]:
        return list(self._rows)


def install_fake_xt(monkeypatch: pytest.MonkeyPatch, frame: FakeFrame) -> Any:
    class FakeXtd:
        enable_hello = True

        def __init__(self) -> None:
            self.downloaded: list[tuple[str, str, str, str]] = []

        def get_instrument_detail(self, symbol: str) -> dict[str, str]:
            return {"symbol": symbol}

        def download_history_data(
            self, symbol: str, interval: str, start: str, end: str
        ) -> None:
            self.downloaded.append((symbol, interval, start, end))

        def get_local_data(self, *args: Any, **kwargs: Any) -> dict[str, FakeFrame]:
            symbols = args[1] if len(args) > 1 else kwargs.get("symbols", [])
            return {symbols[0]: frame}

    xtd = FakeXtd()
    module = types.ModuleType("xtquant")
    module.xtdata = xtd
    monkeypatch.setitem(sys.modules, "xtquant", module)

    return xtd


def patch_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = types.SimpleNamespace(
        xt_username="",
        xt_password="",
        xt_listen_port=58610,
        xt_vip_address_list=[],
        datafeed_timezone="Asia/Shanghai",
    )
    monkeypatch.setattr("app.integrations.datafeeds.xt.get_settings", lambda: settings)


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


def bar_row(
    moment: datetime,
    *,
    open_price: float = 3500,
    high: float = 3501,
    low: float = 3499,
    close: float = 3500.5,
    volume: float = 10,
    amount: float = 35000,
    oi: float = 100,
) -> SimpleNamespace:
    return SimpleNamespace(
        time=ms(moment),
        open=open_price,
        high=high,
        low=low,
        close=close,
        volume=volume,
        amount=amount,
        openInterest=oi,
    )


async def test_minute_bar_keeps_source_close_time(monkeypatch: pytest.MonkeyPatch) -> None:
    patch_settings(monkeypatch)
    install_fake_xt(
        monkeypatch,
        FakeFrame([bar_row(datetime(2026, 11, 17, 9, 31, tzinfo=TZ))]),
    )
    feed = XtDataFeed(username="client")

    bars = await feed.query_bar_history(make_request())

    assert len(bars) == 1
    assert bars[0].datetime == datetime(2026, 11, 17, 9, 31, tzinfo=TZ)
    assert bars[0].gateway_name == "XT"


async def test_incomplete_daily_bar_is_filtered(monkeypatch: pytest.MonkeyPatch) -> None:
    patch_settings(monkeypatch)
    rows = [
        bar_row(datetime(2026, 11, 17, tzinfo=TZ)),
        bar_row(datetime(2026, 11, 16, tzinfo=TZ)),
    ]
    install_fake_xt(monkeypatch, FakeFrame(rows))
    feed = XtDataFeed(
        username="client",
        now_provider=lambda: datetime(2026, 11, 17, 10, 0, tzinfo=TZ),
    )

    bars = await feed.query_bar_history(make_request(interval=Interval.DAILY))

    assert len(bars) == 1
    assert bars[0].datetime == datetime(2026, 11, 16, 15, 0, tzinfo=TZ)


async def test_stock_auction_bar_is_merged_into_first_bar(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_settings(monkeypatch)
    rows = [
        bar_row(
            datetime(2026, 11, 17, 9, 29, tzinfo=TZ),
            open_price=100,
            high=100,
            low=100,
            close=100,
            volume=10,
            amount=1000,
        ),
        bar_row(
            datetime(2026, 11, 17, 9, 30, tzinfo=TZ),
            open_price=101,
            high=102,
            low=100.5,
            close=101.5,
            volume=5,
            amount=505,
        ),
    ]
    install_fake_xt(monkeypatch, FakeFrame(rows))
    feed = XtDataFeed(username="client")

    bars = await feed.query_bar_history(
        make_request(symbol="600000", exchange=Exchange.XSHG)
    )

    assert len(bars) == 1
    bar = bars[0]
    assert bar.datetime == datetime(2026, 11, 17, 9, 30, tzinfo=TZ)
    assert bar.open_price == 100
    assert bar.high_price == 102
    assert bar.low_price == 100
    assert bar.volume == 15
    assert bar.turnover == 1505


async def test_tick_parses_five_levels(monkeypatch: pytest.MonkeyPatch) -> None:
    patch_settings(monkeypatch)
    row = SimpleNamespace(
        time=ms(datetime(2026, 11, 17, 9, 30, tzinfo=TZ)),
        lastPrice=3501,
        lastVolume=2,
        volume=100,
        amount=350000,
        openInt=500,
        open=3490,
        high=3510,
        low=3480,
        lastClose=3495,
        bidPrice=[3500, 3499, 3498, 3497, 3496],
        askPrice=[3501, 3502, 3503, 3504, 3505],
        bidVol=[5, 4, 3, 2, 1],
        askVol=[6, 7, 8, 9, 10],
    )
    install_fake_xt(monkeypatch, FakeFrame([row]))
    feed = XtDataFeed(username="client")

    ticks = await feed.query_tick_history(make_request(interval=None))

    tick = ticks[0]
    assert tick.last_price == 3501
    assert tick.bid_price_5 == 3496
    assert tick.ask_volume_5 == 10
    assert tick.datetime == datetime(2026, 11, 17, 9, 30, tzinfo=TZ)


async def test_tick_keeps_levels_zero_when_bid_two_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_settings(monkeypatch)
    row = SimpleNamespace(
        time=ms(datetime(2026, 11, 17, 9, 30, tzinfo=TZ)),
        lastPrice=3501,
        bidPrice=[3500, 0, 0, 0, 0],
        askPrice=[3501, 0, 0, 0, 0],
        bidVol=[5, 0, 0, 0, 0],
        askVol=[6, 0, 0, 0, 0],
    )
    install_fake_xt(monkeypatch, FakeFrame([row]))
    feed = XtDataFeed(username="client")

    ticks = await feed.query_tick_history(make_request(interval=None))

    assert ticks[0].bid_price_1 == 3500
    assert ticks[0].bid_price_2 == 0
    assert ticks[0].ask_price_5 == 0


async def test_token_mode_without_password_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_settings(monkeypatch)
    install_fake_xt(monkeypatch, FakeFrame([]))
    feed = XtDataFeed(username="someone")

    with pytest.raises(DataFeedConfigError, match="凭证"):
        await feed.init()


async def test_tick_interval_rejected_for_bar_query(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_settings(monkeypatch)
    install_fake_xt(monkeypatch, FakeFrame([]))
    feed = XtDataFeed(username="client")

    with pytest.raises(DataFeedConfigError, match="周期"):
        await feed.query_bar_history(make_request(interval=Interval.TICK))
