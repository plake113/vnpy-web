"""真实日线的领域适配与参考交易日历来源（issue #41）。

职责是把行情库（:class:`app.services.market_store.MarketStore`）的日线查询结果
（float 字段的 :class:`~app.domain.market.BarData`）转成 V2 策略契约的
:class:`~app.domain.strategy.Bar`，并从参考指数 ``000300.XSHG`` 的日线日期构造显式
:class:`~app.domain.environment.TradingCalendar`：

- ``ts`` 原样保留：行情库日线已是带时区的 UTC 收盘时刻，适配层不做任何时区或时间偏移；
- OHLC、volume 与 amount 全部转成 ``Decimal``（用 ``Decimal(str(value))`` 取十进制
  字面量，避免二进制浮点尾差）；amount 对应 ``BarData.turnover``；
- 在边界完成 V2 契约校验：时间带时区且严格递增、OHLC 为正且满足价格关系
  （``low <= min(open, close) <= max(open, close) <= high``，允许等号）、
  volume 与 amount 非负；
- 不做复权、不从量价推断可交易性（``Bar`` 本身也没有 ``buyable`` / ``sellable``）；
- 参考日历只从参考指数的日线时间戳构造，不读取候选品种 bars，也不反推日期。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from math import isfinite

from app.domain.enums import Interval
from app.domain.environment import TradingCalendar
from app.domain.market import BarData, validate_ohlc_prices
from app.domain.strategy import Bar
from app.domain.symbols import parse_instrument_key
from app.services.backtest.rejections import (
    CANDIDATE_BARS_EMPTY,
    REFERENCE_CALENDAR_UNAVAILABLE,
    BacktestInputRejection,
)
from app.services.market_store import MarketStore

__all__ = [
    "AttributedDailyBars",
    "REFERENCE_CALENDAR_INSTRUMENT_KEY",
    "adapt_daily_bar",
    "adapt_daily_bars",
    "load_daily_bars",
    "load_daily_bars_with_attribution",
    "load_reference_calendar",
    "reference_calendar_from_bars",
]

#: 参考交易日历来源：沪深 300 指数日线。候选品种数据不参与日历生成。
REFERENCE_CALENDAR_INSTRUMENT_KEY = "000300.XSHG"


def _is_aware(value: object) -> bool:
    return (
        isinstance(value, datetime)
        and value.tzinfo is not None
        and value.utcoffset() is not None
    )


def _require_aware(value: object, name: str) -> datetime:
    if not _is_aware(value):
        raise ValueError(f"{name} 必须是带时区的 datetime：{value!r}")
    assert isinstance(value, datetime)
    return value


def _to_decimal(
    value: object,
    name: str,
    *,
    strictly_positive: bool = False,
    non_negative: bool = False,
) -> Decimal:
    """把 BarData 的数值字段按十进制字面量转成有限 ``Decimal`` 并校验符号。"""
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        raise ValueError(f"{name} 必须是数值：{value!r}")
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, int):
        result = Decimal(value)
    else:
        if not isfinite(value):
            raise ValueError(f"{name} 必须是有限数值：{value!r}")
        result = Decimal(str(value))

    if not result.is_finite():
        raise ValueError(f"{name} 必须是有限数值：{value!r}")
    if result.is_zero():
        result = Decimal("0")
    if strictly_positive and result <= 0:
        raise ValueError(f"{name} 必须为正数：{value!r}")
    if non_negative and result < 0:
        raise ValueError(f"{name} 不能为负数：{value!r}")
    return result


def _as_bar_sequence(bars: object, name: str = "bar_data") -> list[BarData]:
    if isinstance(bars, (str, bytes, bytearray, Mapping)) or not isinstance(bars, Iterable):
        raise ValueError(f"{name} 必须是可迭代的 BarData 序列：{bars!r}")
    items = list(bars)
    if not items:
        raise ValueError(f"{name} 不能为空")
    return items


def _check_daily_interval(raw: BarData, label: str) -> None:
    if raw.interval is not None and raw.interval is not Interval.DAILY:
        raise ValueError(
            f"{label}.interval 必须是日线或无周期，实际是 {raw.interval.value!r}"
        )


def _adapt(
    raw: object,
    label: str,
    *,
    instrument_key: str | None = None,
) -> Bar:
    if not isinstance(raw, BarData):
        raise ValueError(f"{label} 必须是 BarData：{raw!r}")
    _check_daily_interval(raw, label)
    ts = _require_aware(raw.datetime, f"{label}.datetime")
    bar = Bar(
        ts=ts,
        open=_to_decimal(raw.open_price, f"{label}.open_price", strictly_positive=True),
        high=_to_decimal(raw.high_price, f"{label}.high_price", strictly_positive=True),
        low=_to_decimal(raw.low_price, f"{label}.low_price", strictly_positive=True),
        close=_to_decimal(raw.close_price, f"{label}.close_price", strictly_positive=True),
        volume=_to_decimal(raw.volume, f"{label}.volume", non_negative=True),
        amount=_to_decimal(raw.turnover, f"{label}.turnover", non_negative=True),
    )
    effective_key = instrument_key if instrument_key is not None else raw.instrument_key
    if effective_key is None:
        context = f"{label}（ts={ts.isoformat()}）"
    else:
        context = f"标的 {effective_key} 的 {label}（ts={ts.isoformat()}）"
    validate_ohlc_prices(bar.open, bar.high, bar.low, bar.close, label=context)
    return bar


def adapt_daily_bar(bar: BarData) -> Bar:
    """把一根行情库日线 :class:`BarData` 转成 V2 :class:`Bar`。

    ``ts`` 原样使用（要求带时区）；OHLCVA 转为 ``Decimal``；amount 取 ``turnover``；
    转换后校验 OHLC 价格关系（``low <= min(open, close) <= max(open, close) <= high``）。

    :raises ValueError: 不是日线 / 时间不是 aware / 价格非正或关系非法 /
        量额非法或非有限
    """
    return _adapt(bar, "bar_data")


def adapt_daily_bars(
    bars: Sequence[BarData],
    *,
    instrument_key: str | None = None,
) -> tuple[Bar, ...]:
    """把一段日线 :class:`BarData` 序列适配为 V2 :class:`Bar` 元组。

    校验 V2 契约：序列非空、时间严格递增（拒绝重复与逆序）、OHLC 为正且满足价格关系、
    volume 与 amount 非负。给了 ``instrument_key`` 时还会校验每根 bar 都属于该合约。

    :raises ValueError: 空序列、非法字段、重复/逆序时间、OHLC 关系非法或合约不匹配
    """
    if instrument_key is not None:
        parse_instrument_key(instrument_key)
    items = _as_bar_sequence(bars)
    adapted: list[Bar] = []
    previous: datetime | None = None
    for index, raw in enumerate(items):
        label = f"bar_data[{index}]"
        if not isinstance(raw, BarData):
            raise ValueError(f"{label} 必须是 BarData：{raw!r}")
        if instrument_key is not None and raw.instrument_key != instrument_key:
            raise ValueError(
                f"{label} 属于 {raw.instrument_key!r}，与请求的 {instrument_key!r} 不一致"
            )
        bar = _adapt(raw, label, instrument_key=instrument_key)
        if previous is not None:
            if bar.ts == previous:
                raise ValueError(f"{label}.ts 重复：{bar.ts!r}")
            if bar.ts < previous:
                raise ValueError(
                    f"{label}.ts 必须严格递增：{bar.ts!r} < {previous!r}"
                )
        previous = bar.ts
        adapted.append(bar)
    return tuple(adapted)


def reference_calendar_from_bars(bars: Sequence[BarData]) -> TradingCalendar:
    """从参考指数 ``000300.XSHG`` 的日线构造显式交易日历。

    只取日线时间戳（aware UTC 收盘时刻），原样保留；要求时间严格递增且去重，
    不读取候选品种数据，也不做任何时区偏移。

    :raises ValueError: 空序列、非参考指数 bar、非日线、时间 naive 或重复/逆序
    """
    items = _as_bar_sequence(bars, "reference_daily")
    sessions: list[datetime] = []
    previous: datetime | None = None
    for index, raw in enumerate(items):
        label = f"reference_daily[{index}]"
        if not isinstance(raw, BarData):
            raise ValueError(f"{label} 必须是 BarData：{raw!r}")
        if raw.instrument_key != REFERENCE_CALENDAR_INSTRUMENT_KEY:
            raise ValueError(
                f"{label} 必须来自参考指数 {REFERENCE_CALENDAR_INSTRUMENT_KEY}，"
                f"实际是 {raw.instrument_key!r}"
            )
        _check_daily_interval(raw, label)
        moment = _require_aware(raw.datetime, f"{label}.datetime")
        if previous is not None:
            if moment == previous:
                raise ValueError(f"{label}.datetime 重复：{moment!r}")
            if moment < previous:
                raise ValueError(
                    f"{label}.datetime 必须严格递增：{moment!r} < {previous!r}"
                )
        previous = moment
        sessions.append(moment)
    return TradingCalendar(tuple(sessions))


def _require_range(start: datetime, end: datetime) -> None:
    _require_aware(start, "start")
    _require_aware(end, "end")
    if start >= end:
        raise ValueError(f"查询区间必须 start < end：{start!r} >= {end!r}")


@dataclass(frozen=True, slots=True)
class AttributedDailyBars:
    """同一次读取得到的适配日线与其逐行批次归属（顺序严格一致）。"""

    instrument_key: str
    bars: tuple[Bar, ...]
    ingest_batch_ids: tuple[str | None, ...]

    def __post_init__(self) -> None:
        if len(self.bars) != len(self.ingest_batch_ids):
            raise ValueError(
                "日线数量与批次归属数量不一致："
                f"{len(self.bars)} != {len(self.ingest_batch_ids)}"
            )


def load_daily_bars_with_attribution(
    store: MarketStore,
    instrument_key: str,
    start: datetime,
    end: datetime,
) -> AttributedDailyBars:
    """读取并适配日线，同时返回同一行的 ``ingest_batch_id``（不另行查询）。"""
    parse_instrument_key(instrument_key)
    _require_range(start, end)
    raw_items = store.bars_with_attribution(
        instrument_key, Interval.DAILY, start, end
    )
    if not raw_items:
        raise BacktestInputRejection(
            f"行情库没有 {instrument_key} 在区间 [{start.isoformat()}, "
            f"{end.isoformat()}) 内的日线",
            reason=CANDIDATE_BARS_EMPTY,
            instrument_key=instrument_key,
        )
    raw_bars = [item.bar for item in raw_items]
    bars = adapt_daily_bars(raw_bars, instrument_key=instrument_key)
    return AttributedDailyBars(
        instrument_key=instrument_key,
        bars=bars,
        ingest_batch_ids=tuple(item.ingest_batch_id for item in raw_items),
    )


def load_daily_bars(
    store: MarketStore,
    instrument_key: str,
    start: datetime,
    end: datetime,
) -> tuple[Bar, ...]:
    """从行情库读取并适配某个品种的日线，查询区间为半开 ``[start, end)``。

    仅返回适配后的价格序列；回测链路应使用
    :func:`load_daily_bars_with_attribution` 保留同一读取的归属列。

    :raises ValueError: 合约键非法、区间非法或为空、行情库无数据、日线契约非法
    """
    return load_daily_bars_with_attribution(
        store, instrument_key, start, end
    ).bars


def load_reference_calendar(
    store: MarketStore,
    start: datetime,
    end: datetime,
) -> TradingCalendar:
    """从行情库读取参考指数 ``000300.XSHG`` 的日线并构造交易日历。

    查询区间为半开 ``[start, end)``；候选品种的 bars 不参与日历生成。

    :raises ValueError: 区间非法或为空、参考指数无数据、时间序列非法
    """
    _require_range(start, end)
    raw_bars = store.bars(REFERENCE_CALENDAR_INSTRUMENT_KEY, Interval.DAILY, start, end)
    if not raw_bars:
        raise BacktestInputRejection(
            f"参考指数 {REFERENCE_CALENDAR_INSTRUMENT_KEY} 在区间 "
            f"[{start.isoformat()}, {end.isoformat()}) 内没有日线，无法构造交易日历",
            reason=REFERENCE_CALENDAR_UNAVAILABLE,
        )
    return reference_calendar_from_bars(raw_bars)
