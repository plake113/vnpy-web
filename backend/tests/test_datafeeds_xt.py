"""迅投研（XT）适配器测试：毫秒时间戳、集合竞价合并、五档与过滤规则。

用假 ``xtquant`` 模块替代 SDK，不联网、不需要客户端。假 SDK 记录每次
``get_local_data`` 的周期与复权实参，并按实参返回两套可区分的行情，
用于证明分钟 / 日线 / tick 共享读取路径都显式请求不复权（``"none"``），
不会返回等比前复权价。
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


class LocalDataCall:
    """记录一次 ``get_local_data`` 调用的周期与复权实参（位置或关键字传参均可）。"""

    def __init__(self, args: tuple[Any, ...], kwargs: dict[str, Any]) -> None:
        self.args = args
        self.kwargs = kwargs
        self.period: Any = args[2] if len(args) > 2 else kwargs.get("period")
        self.dividend_type: Any = args[6] if len(args) > 6 else kwargs.get("dividend_type")


def install_fake_xt(
    monkeypatch: pytest.MonkeyPatch,
    frame: FakeFrame,
    *,
    adjusted_frame: FakeFrame | None = None,
) -> Any:
    """安装假 ``xtquant``；仅当复权实参为 ``"none"`` 时返回原始价。

    其余复权实参（包括缺失该参数）都返回 ``adjusted_frame``（未提供时退回
    原始 frame），让错误请求同时暴露在实参断言与价格断言上。
    """

    class FakeXtd:
        enable_hello = True

        def __init__(self) -> None:
            self.downloaded: list[tuple[str, str, str, str]] = []
            self.local_data_calls: list[LocalDataCall] = []

        def get_instrument_detail(self, symbol: str) -> dict[str, str]:
            return {"symbol": symbol}

        def download_history_data(self, symbol: str, interval: str, start: str, end: str) -> None:
            self.downloaded.append((symbol, interval, start, end))

        def get_local_data(self, *args: Any, **kwargs: Any) -> dict[str, FakeFrame]:
            call = LocalDataCall(args, kwargs)
            self.local_data_calls.append(call)
            symbols = args[1] if len(args) > 1 else kwargs.get("symbols", [])
            payload = (
                frame
                if call.dividend_type == "none"
                else (adjusted_frame if adjusted_frame is not None else frame)
            )
            return {symbols[0]: payload}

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

    result = await feed.query_bar_history(make_request())
    bars = result.bars

    assert len(bars) == 1
    assert bars[0].datetime == datetime(2026, 11, 17, 9, 31, tzinfo=TZ)
    assert bars[0].gateway_name == "XT"
    assert result.evidence.adjustment_mode.value == "none"
    assert result.evidence.evidence_type.value == "provider_parameter"
    assert result.evidence.source == "XT"
    assert result.evidence.parameters["dividend_type"] == "none"
    assert result.evidence.parameters["period"] == "1m"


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

    result = await feed.query_bar_history(make_request(interval=Interval.DAILY))
    bars = result.bars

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

    result = await feed.query_bar_history(make_request(symbol="600000", exchange=Exchange.XSHG))
    bars = result.bars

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


async def test_minute_bar_requests_none_and_returns_raw_ohlc(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """除权日前后分钟样本：显式传 ``none``，返回原始 OHLC 而非前复权价。"""
    patch_settings(monkeypatch)
    pre = datetime(2026, 11, 13, 14, 59, tzinfo=TZ)
    post = datetime(2026, 11, 16, 9, 31, tzinfo=TZ)
    raw = FakeFrame(
        [
            bar_row(pre, open_price=10.50, high=10.80, low=10.40, close=10.60),
            bar_row(post, open_price=9.20, high=9.40, low=9.10, close=9.30),
        ]
    )
    adjusted = FakeFrame(
        [
            bar_row(pre, open_price=9.45, high=9.72, low=9.36, close=9.54),
            bar_row(post, open_price=9.20, high=9.40, low=9.10, close=9.30),
        ]
    )
    xtd = install_fake_xt(monkeypatch, raw, adjusted_frame=adjusted)
    feed = XtDataFeed(username="client")

    result = await feed.query_bar_history(
        make_request(
            symbol="600000",
            exchange=Exchange.XSHG,
            interval=Interval.MINUTE,
            start=datetime(2026, 11, 13, 9, 30, tzinfo=TZ),
            end=datetime(2026, 11, 16, 15, 0, tzinfo=TZ),
        )
    )
    bars = result.bars

    assert result.evidence.adjustment_mode.value == "none"
    assert result.evidence.evidence_type.value == "provider_parameter"
    assert result.evidence.parameters["api"] == "get_local_data"
    assert result.evidence.parameters["dividend_type"] == "none"
    assert result.evidence.parameters["period"] == "1m"
    assert [(c.period, c.dividend_type) for c in xtd.local_data_calls] == [("1m", "none")]
    assert [b.symbol for b in bars] == ["600000", "600000"]
    assert [b.exchange for b in bars] == [Exchange.XSHG, Exchange.XSHG]
    assert [b.datetime for b in bars] == [pre, post]
    assert [(b.open_price, b.high_price, b.low_price, b.close_price) for b in bars] == [
        (10.50, 10.80, 10.40, 10.60),
        (9.20, 9.40, 9.10, 9.30),
    ]


async def test_daily_bar_requests_none_and_returns_raw_ohlc(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """除权日前后日线样本：显式传 ``none``，补齐收盘时刻且保留原始 OHLC。"""
    patch_settings(monkeypatch)
    pre = datetime(2026, 11, 13, tzinfo=TZ)
    post = datetime(2026, 11, 16, tzinfo=TZ)
    raw = FakeFrame(
        [
            bar_row(pre, open_price=10.50, high=10.80, low=10.40, close=10.60),
            bar_row(post, open_price=9.20, high=9.40, low=9.10, close=9.30),
        ]
    )
    adjusted = FakeFrame(
        [
            bar_row(pre, open_price=9.45, high=9.72, low=9.36, close=9.54),
            bar_row(post, open_price=9.20, high=9.40, low=9.10, close=9.30),
        ]
    )
    xtd = install_fake_xt(monkeypatch, raw, adjusted_frame=adjusted)
    feed = XtDataFeed(
        username="client",
        now_provider=lambda: datetime(2026, 11, 17, 10, 0, tzinfo=TZ),
    )

    result = await feed.query_bar_history(
        make_request(
            symbol="600000",
            exchange=Exchange.XSHG,
            interval=Interval.DAILY,
            start=datetime(2026, 11, 13, 0, 0, tzinfo=TZ),
            end=datetime(2026, 11, 16, 15, 0, tzinfo=TZ),
        )
    )
    bars = result.bars

    assert [(c.period, c.dividend_type) for c in xtd.local_data_calls] == [("1d", "none")]
    assert result.evidence.adjustment_mode.value == "none"
    assert result.evidence.evidence_type.value == "provider_parameter"
    assert result.evidence.parameters["api"] == "get_local_data"
    assert result.evidence.parameters["period"] == xtd.local_data_calls[0].period
    assert result.evidence.parameters["dividend_type"] == xtd.local_data_calls[0].dividend_type
    assert [b.symbol for b in bars] == ["600000", "600000"]
    assert [b.exchange for b in bars] == [Exchange.XSHG, Exchange.XSHG]
    assert [b.datetime for b in bars] == [
        datetime(2026, 11, 13, 15, 0, tzinfo=TZ),
        datetime(2026, 11, 16, 15, 0, tzinfo=TZ),
    ]
    assert [(b.open_price, b.high_price, b.low_price, b.close_price) for b in bars] == [
        (10.50, 10.80, 10.40, 10.60),
        (9.20, 9.40, 9.10, 9.30),
    ]


async def test_tick_requests_none_and_keeps_parsing_and_filtering(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """tick 共用读取路径同样显式传 ``none``，五档、时间与过滤行为不变。"""
    patch_settings(monkeypatch)
    moment = datetime(2026, 11, 17, 9, 30, tzinfo=TZ)
    raw_row = SimpleNamespace(
        time=ms(moment),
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
    bad_row = SimpleNamespace(time=0, lastPrice=9999)
    adjusted_row = SimpleNamespace(
        time=ms(moment),
        lastPrice=3150,
        bidPrice=[3149, 3148, 3147, 3146, 3145],
        askPrice=[3151, 3152, 3153, 3154, 3155],
        bidVol=[1, 1, 1, 1, 1],
        askVol=[1, 1, 1, 1, 1],
    )
    xtd = install_fake_xt(
        monkeypatch,
        FakeFrame([bad_row, raw_row]),
        adjusted_frame=FakeFrame([adjusted_row]),
    )
    feed = XtDataFeed(username="client")

    ticks = await feed.query_tick_history(make_request(interval=None))

    assert [(c.period, c.dividend_type) for c in xtd.local_data_calls] == [("tick", "none")]
    assert len(ticks) == 1
    tick = ticks[0]
    assert tick.datetime == moment
    assert tick.last_price == 3501
    assert tick.bid_price_1 == 3500
    assert tick.bid_price_5 == 3496
    assert tick.ask_price_1 == 3501
    assert tick.ask_volume_5 == 10
