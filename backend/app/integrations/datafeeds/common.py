"""数据源适配器共用工具：时间语义、清洗、限频与重试。

各 ``vnpy_*`` 数据源包（MIT License，© Xiaoyou Chen）里重复出现的四件事，
在 Web 版抽成一层，避免三个适配器各写一套：

1. **K 线时间语义**：K 线的 ``datetime`` 是交易所本地语义下的**收盘时刻**。
   分钟 / 小时 / 周线的供应商源时刻本来就是结束时刻，原样保留；日线供应商常只给
   交易日日期，这里统一补成该交易日 **15:00**（交易所本地时区），与策略契约的
   ``Bar.ts`` 对齐。:data:`INTERVAL_DELTA` 只用于 TuShare 向前翻页时少取已见的最旧行，
   不再用于改写入库时间。
2. **清洗顺序**：缺字段补 0 → 丢弃空 ``open`` → 按 (合约, 时间) 去重 → 升序。
   顺序固定才能保证同一份数据多次导入结果一致。
3. **时区**：供应商给的是交易所本地 naive 时间；适配器负责补成 aware
   （默认取 ``Settings.datafeed_timezone``），UTC 转换留给仓储边界（``utils.timezone``）。
4. **限频与重试**：原实现完全没有，靠人工控制；这里提供
   :class:`RateLimiter` 与 :func:`with_retry`，由适配器在调用外部 SDK 时使用。

本模块不依赖任何数据源 SDK，也不做 IO。
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from collections.abc import Awaitable, Callable, Iterable
from datetime import datetime, timedelta
from datetime import time as dt_time
from typing import TypeVar

from app.core.exceptions import BadRequestError
from app.domain.enums import Interval
from app.domain.market import BarData, TickData, validate_ohlc_prices
from app.integrations.datafeeds.errors import (
    DataFeedConfigError,
    DataFeedQueryError,
    DataFeedUnavailableError,
)
from app.utils.timezone import ensure_aware

__all__ = [
    "DAILY_CLOSE_TIME",
    "INTERVAL_DELTA",
    "RateLimiter",
    "as_float",
    "bar_close",
    "dedupe_bars",
    "dedupe_ticks",
    "ensure_aware",
    "parse_datetime",
    "with_retry",
]

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

#: 日线的收盘钟点（交易所本地时区）。当前行情库只有沪深北三个 A 股场所。
DAILY_CLOSE_TIME: dt_time = dt_time(15, 0)

#: K 线周期对应的时长；``TICK`` 不是 K 线，查不到时抛配置错误。
#: 仅用于 TuShare 向前翻页时避开已取到的最旧一行，**不再用于换算 bar 时间戳**。
INTERVAL_DELTA: dict[Interval, timedelta] = {
    Interval.MINUTE: timedelta(minutes=1),
    Interval.HOUR: timedelta(hours=1),
    Interval.DAILY: timedelta(days=1),
    Interval.WEEKLY: timedelta(weeks=1),
}


def bar_close(value: datetime, interval: Interval) -> datetime:
    """把数据源时刻统一成策略契约要求的 K 线**收盘时刻**。

    - 分钟 / 小时 / 周线：数据源给的就是区间结束时刻，不加减周期；
    - 日线：供应商常只给交易日日期（时间为零点）。这里把零点补齐为
      交易所本地的 :data:`DAILY_CLOSE_TIME`（15:00）；已经是非零时刻的日线
      视为源已给出收盘时刻，原样保留；
    - ``TICK`` / 未知周期不是 K 线，直接拒绝。

    本函数只做时间语义归一，不猜时区；调用方需先用数据源时区把 naive 时间补成 aware。

    :raises DataFeedConfigError: ``interval`` 是 ``TICK`` 或未知周期
    """
    if interval in (Interval.MINUTE, Interval.HOUR, Interval.WEEKLY):
        return value
    if interval is Interval.DAILY:
        midnight = dt_time(0, 0)
        if value.time() == midnight:
            return datetime.combine(value.date(), DAILY_CLOSE_TIME, tzinfo=value.tzinfo)
        return value

    raise DataFeedConfigError(f"不支持的 K 线周期：{interval!r}")


def parse_datetime(text: str) -> datetime:
    """解析常见的供应商时间字符串；无法解析时抛 :class:`DataFeedConfigError`。

    返回值可能带时区，也可能不带；调用方用 :func:`ensure_aware` 统一。
    """
    cleaned = text.strip()
    if not cleaned:
        raise DataFeedConfigError("时间字段为空")

    try:
        return datetime.fromisoformat(cleaned)
    except ValueError:
        pass

    for fmt in (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d",
        "%Y%m%d%H%M%S",
        "%Y%m%d",
    ):
        try:
            return datetime.strptime(cleaned, fmt)
        except ValueError:
            continue

    raise DataFeedConfigError(f"无法解析时间：{text!r}")


def as_float(value: object, default: float = 0.0) -> float:
    """把供应商返回的数值（可能是 ``None`` / ``NaN`` / 字符串）转成 float。

    ``None`` 与 ``NaN`` 一律落到 ``default``，与「清洗时缺字段补 0」的约定一致。
    """
    if value is None:
        return default

    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default

    if math.isnan(number) or math.isinf(number):
        return default

    return number


def dedupe_bars(bars: Iterable[BarData]) -> list[BarData]:
    """按 (``instrument_key``, 时间) 去重并升序；后出现的行覆盖先出现的行。"""
    unique: dict[tuple[str, datetime], BarData] = {}
    for i, bar in enumerate(bars):
        try:
            validate_ohlc_prices(
                bar.open_price, bar.high_price, bar.low_price, bar.close_price,
                label=f"标的 {bar.instrument_key} 第 {i} 根 K 线（ts={bar.datetime.isoformat()}）",
            )
        except ValueError as exc:
            raise BadRequestError(str(exc), code="INVALID_BAR") from exc
        unique[(bar.instrument_key, bar.datetime)] = bar

    return [unique[key] for key in sorted(unique, key=lambda item: (item[0], item[1]))]


def dedupe_ticks(ticks: Iterable[TickData]) -> list[TickData]:
    """按 (``instrument_key``, 时间) 去重并升序；后出现的行覆盖先出现的行。"""
    unique: dict[tuple[str, datetime], TickData] = {}
    for tick in ticks:
        unique[(tick.instrument_key, tick.datetime)] = tick

    return [unique[key] for key in sorted(unique, key=lambda item: (item[0], item[1]))]


class RateLimiter:
    """简单的匀速限流器：保证两次调用之间至少间隔 ``60 / calls_per_minute`` 秒。

    只做「不超频」，不做令牌桶突发；对按分钟计费的供应商足够，也更容易测试。
    """

    def __init__(self, calls_per_minute: int) -> None:
        if calls_per_minute <= 0:
            raise ValueError("calls_per_minute 必须为正数")

        self._interval = 60.0 / calls_per_minute
        self._next_at = 0.0
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        """等待到允许发下一次调用的时刻。"""
        async with self._lock:
            now = time.monotonic()
            wait = self._next_at - now
            if wait > 0:
                await asyncio.sleep(wait)
                now = time.monotonic()

            self._next_at = now + self._interval


async def with_retry(
    operation: Callable[[], Awaitable[_T]],
    *,
    attempts: int = 3,
    base_delay: float = 0.5,
    description: str = "查询数据",
) -> _T:
    """执行一次外部调用，失败按指数退避重试。

    - 配置错误与依赖缺失不重试（重试也不会成功）；
    - 其他异常重试 ``attempts - 1`` 次后抛 :class:`DataFeedQueryError`。
    """
    last_error: Exception | None = None

    for attempt in range(1, attempts + 1):
        try:
            return await operation()
        except (DataFeedConfigError, DataFeedUnavailableError):
            raise
        except Exception as exc:  # noqa: BLE001 - 外部 SDK 异常类型不可枚举
            last_error = exc
            if attempt >= attempts:
                break

            delay = base_delay * (2 ** (attempt - 1))
            logger.warning(
                "%s失败（第 %d/%d 次），%.1fs 后重试：%s",
                description,
                attempt,
                attempts,
                delay,
                exc,
            )
            await asyncio.sleep(delay)

    raise DataFeedQueryError(f"{description}失败：{last_error}") from last_error
