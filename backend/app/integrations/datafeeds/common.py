"""数据源适配器共用工具：时间语义、清洗、限频与重试。

各 ``vnpy_*`` 数据源包（MIT License，© Xiaoyou Chen）里重复出现的四件事，
在 Web 版抽成一层，避免三个适配器各写一套：

1. **K 线时间语义**：供应商返回的是「结束时间」，领域对象存「开始时间」，
   必须减去一个周期。原实现把 ``INTERVAL_ADJUSTMENT_MAP`` 抄在每个包里，
   这里收成一份 :data:`INTERVAL_DELTA`。
2. **清洗顺序**：缺字段补 0 → 丢弃空 ``open`` → 按 (合约, 时间) 去重 → 升序。
   顺序固定才能保证同一份数据多次导入结果一致。
3. **时区**：供应商给的是交易所本地 naive 时间；适配器负责补成 aware
   （默认 ``Asia/Shanghai``），UTC 转换留给仓储边界（``utils.timezone``）。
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
from typing import TypeVar
from zoneinfo import ZoneInfo

from app.domain.enums import Interval
from app.domain.market import BarData, TickData
from app.integrations.datafeeds.errors import (
    DataFeedConfigError,
    DataFeedQueryError,
    DataFeedUnavailableError,
)

__all__ = [
    "INTERVAL_DELTA",
    "RateLimiter",
    "as_float",
    "bar_start",
    "dedupe_bars",
    "dedupe_ticks",
    "ensure_aware",
    "parse_datetime",
    "with_retry",
]

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

#: K 线周期对应的时长；``TICK`` 不是 K 线，查不到时抛配置错误。
INTERVAL_DELTA: dict[Interval, timedelta] = {
    Interval.MINUTE: timedelta(minutes=1),
    Interval.HOUR: timedelta(hours=1),
    Interval.DAILY: timedelta(days=1),
    Interval.WEEKLY: timedelta(weeks=1),
}


def bar_start(value: datetime, interval: Interval) -> datetime:
    """把数据源的「K 线结束时间」转成领域层的「K 线开始时间」。

    与 vnpy 的 ``INTERVAL_ADJUSTMENT_MAP`` 一致：分钟 / 小时线需要回退一个周期，
    **日线与周线不回退**（供应商按交易日 / 交易日所在周给日期，回退会整体错一天）。

    :raises DataFeedConfigError: ``interval`` 是 ``TICK`` 或未知周期
    """
    if interval in (Interval.DAILY, Interval.WEEKLY):
        return value

    delta = INTERVAL_DELTA.get(interval)
    if delta is None:
        raise DataFeedConfigError(f"不支持的 K 线周期：{interval!r}")

    return value - delta


def ensure_aware(value: datetime, tz: ZoneInfo) -> datetime:
    """把时间补成 ``tz`` 时区的 aware 值；已带时区的先归一到 ``tz``。"""
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=tz)

    return value.astimezone(tz)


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
    for bar in bars:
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
