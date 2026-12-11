"""通达信 ``.lc1`` 分钟线解码器：``import_tdx.py`` 与 ``export_parquet.py`` 共用。

为什么单独成模块：这段逻辑包含三处**口径校正**，复制两份迟早分叉——

1. **垃圾前缀过滤**：文件是预分配循环缓冲，开头有一段非法记录。实测 3.93%
   的记录日期解出来是 2032–2035 年（``0xFF`` 填充），必须丢掉，否则凭空多出
   约 1.98 亿行；
2. **结束时间 → 开始时间**：源记录存的是 K 线**结束**时间（09:30 竞价 + 09:31…11:30
   + 13:01…15:00），减 1 分钟才是开始时间；
3. **09:30 竞价并入开盘第一根**：竞价不单独成根，它的价格作为当日开盘价、
   量额并入第一根（所以单日 241 条 → 240 根）。

格式（对 ``D:/data/1min/vipdoc_*`` 实测）：

- 每条 **32 字节**，``<HHfffffII``：日期、分钟、OHLC、成交额、成交量、保留位；
- 成交量是**无符号** uint32：用 ``i`` 会把 > 21.47 亿股解成负数，而且不报错；
- ``date = (year - 2004) * 2048 + month * 100 + day``，
  日要取 ``(date % 2048) % 100``（不是 ``date % 100``）；
- 源时间是交易所本地时间，转 UTC 由调用方传入的时区决定。为避免逐行
  ``astimezone`` 的开销（48 亿行时是几十分钟级），按**自然日缓存**当天的
  UTC 偏移，逐行只做减法——同时天然支持有夏令时的时区。

两个出口：

- :func:`iter_merged_rows` —— 原始 ``float`` 元组，给 Parquet 导出用（快）；
- :func:`iter_bars` —— ``Decimal`` 化的 :class:`Bar1m`，给 PostgreSQL 导入用（准）。
"""

from __future__ import annotations

import struct
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from app.domain.enums import Exchange

__all__ = [
    "ASSET_TYPES",
    "EXCHANGE_PREFIX",
    "MIC_BY_EXCHANGE",
    "PREFIX_EXCHANGE",
    "RECORD",
    "RECORD_SIZE",
    "Bar1m",
    "TdxBar",
    "discover_files",
    "file_for",
    "iter_bars",
    "iter_merged_rows",
    "last_record_moment",
]

#: 单条记录：日期、分钟、OHLC、成交额、成交量、保留位。
#: 成交量必须是 ``I``（uint32）：用 ``i`` 会把 > 21.47 亿股解成负数且不报错。
RECORD = struct.Struct("<HHfffffII")
RECORD_SIZE = RECORD.size

_YEAR_BASE = 2004
_MINUTE = timedelta(minutes=1)
_ONE_MINUTE_DELTA = timedelta(minutes=1)
_AUCTION_MINUTE = 9 * 60 + 30
_SESSION_RANGES = ((9 * 60 + 15, 11 * 60 + 30), (13 * 60, 15 * 60 + 5))

#: 交易所 → MIC（ISO 10383）。主数据只认 MIC，不认厂商自造的场所字符串。
MIC_BY_EXCHANGE: dict[Exchange, str] = {
    Exchange.SSE: "XSHG",
    Exchange.SZSE: "XSHE",
    Exchange.BSE: "XBSE",
}

#: 品种 → ``(asset_class, instrument_type, tick_size)``。
#: ``tick_size`` 在这里登记一次，因为它既是主数据属性，也是导入后价格校验的依据。
ASSET_TYPES: dict[str, tuple[str, str, str]] = {
    "stock": ("EQUITY", "COMMON_STOCK", "0.01"),
    "etf": ("FUND", "ETF", "0.001"),
    "lof": ("FUND", "LOF", "0.001"),
    "index": ("INDEX", "EQUITY_INDEX", "0.01"),
    "cbond": ("BOND", "CONVERTIBLE_BOND", "0.001"),
}

PREFIX_EXCHANGE: dict[str, Exchange] = {
    "sh": Exchange.SSE,
    "sz": Exchange.SZSE,
    "bj": Exchange.BSE,
}
EXCHANGE_PREFIX: dict[Exchange, str] = {v: k for k, v in PREFIX_EXCHANGE.items()}


@dataclass(frozen=True, slots=True)
class TdxBar:
    """解码后的一根 K 线（时间仍为结束时间）。"""

    year: int
    month: int
    day: int
    minute: int
    open_price: float
    high_price: float
    low_price: float
    close_price: float
    amount: float
    volume: int

    @property
    def end_datetime(self) -> datetime:
        hour, minute = divmod(self.minute, 60)
        return datetime(self.year, self.month, self.day, hour, minute)


@dataclass(frozen=True, slots=True)
class Bar1m:
    """入库前的一根 1 分钟 K 线：时间已换成**开始**时间的 UTC，价格已转十进制。

    ``float32`` 的相对误差上限约 6e-8，价格量级（0.5–3000 元）下四舍五入到 4 位
    与真实值一致，所以 ``Decimal(str(round(x, 4)))`` 不丢信息；``float4`` 直接入库才会丢。
    """

    ts: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int
    amount: Decimal


# ---------------------------------------------------------------------------- 文件定位


def file_for(root: Path, symbol: str, exchange: Exchange) -> Path:
    """按合约定位 ``.lc1`` 文件；支持 ``root/{sh,sz,bj}/minline`` 与平铺两种布局。"""
    prefix = EXCHANGE_PREFIX.get(exchange)
    if prefix is None:
        raise SystemExit(f"不支持的通达信交易所：{exchange.value}")

    filename = f"{prefix}{symbol.lower()}.lc1"
    candidates = (root / prefix / "minline" / filename, root / filename)
    for candidate in candidates:
        if candidate.is_file():
            return candidate

    raise SystemExit(f"找不到 {symbol}.{exchange.value} 的通达信文件：{candidates[0]}")


def discover_files(root: Path, exchanges: Iterable[str]) -> Iterator[tuple[str, Exchange, Path]]:
    """遍历 ``root/{sh,sz,bj}/minline/*.lc1``，产出 (代码, 交易所, 路径)。"""
    for prefix in exchanges:
        exchange = PREFIX_EXCHANGE.get(prefix)
        if exchange is None:
            raise SystemExit(f"未知交易所前缀：{prefix}")

        directory = root / prefix / "minline"
        if not directory.is_dir():
            continue

        for path in sorted(directory.glob(f"{prefix}*.lc1")):
            symbol = path.stem[len(prefix) :]
            if symbol:
                yield symbol, exchange, path


# ---------------------------------------------------------------------------- 解析


def iter_merged_rows(
    path: Path,
    tz: ZoneInfo,
    *,
    start: datetime | None = None,
    end: datetime | None = None,
) -> Iterator[tuple[datetime, float, float, float, float, int, float]]:
    """流式解析一个 ``.lc1`` 文件，产出 ``(ts, open, high, low, close, volume, amount)``。

    ``ts`` 是 K 线**开始**时间的 UTC aware；价格与成交额保持源里的 ``float``
    （Parquet 导出要的就是原始精度，再转 Decimal 只会变慢）。

    **只做结构性过滤**：垃圾前缀（非法日期 / 非交易时段）直接跳过；坏 OHLC 保留，
    留给导入后的检查。
    """
    raw = path.read_bytes()
    usable = len(raw) - len(raw) % RECORD_SIZE
    unpack = RECORD.unpack_from
    #: 垃圾前缀的日期会解出 2032–2035 年（``0xFF`` 填充），上限取「当年 + 1」。
    #: 在函数入口算一次，避免逐行调用 ``datetime.now()``。
    max_year = datetime.now().year + 1

    pending: TdxBar | None = None
    cached_day: tuple[int, int, int] | None = None
    day_base: datetime | None = None

    for offset in range(0, usable, RECORD_SIZE):
        packed, minute, open_price, high, low, close, amount, volume, _reserved = unpack(
            raw, offset
        )

        year = packed // 2048 + _YEAR_BASE
        month = packed % 2048 // 100
        day = packed % 2048 % 100

        if not (1990 <= year <= max_year and 1 <= month <= 12 and 1 <= day <= 31):
            continue
        if not any(low_bound <= minute <= high_bound for low_bound, high_bound in _SESSION_RANGES):
            continue

        # 按自然日缓存「本地零点 - UTC 偏移」，逐行只做算术，省掉 astimezone。
        key = (year, month, day)
        if key != cached_day:
            try:
                midnight = datetime(year, month, day)
            except ValueError:
                continue
            # 注意：``ZoneInfo.utcoffset()`` 传 naive 时间会返回 None，
            # 必须先挂上 tzinfo 再取偏移，否则整段 UTC 换算会少一个时区偏移。
            offset = midnight.replace(tzinfo=tz).utcoffset() or timedelta(0)
            day_base = midnight - offset
            cached_day = key
        assert day_base is not None

        bar = TdxBar(
            year=year,
            month=month,
            day=day,
            minute=minute,
            open_price=open_price,
            high_price=high,
            low_price=low,
            close_price=close,
            amount=amount,
            volume=int(volume),
        )
        moment = (day_base + timedelta(minutes=minute) - _MINUTE).replace(tzinfo=UTC)

        if bar.minute == _AUCTION_MINUTE:
            pending = bar
            continue

        if start is not None and moment < start:
            pending = None
            continue
        if end is not None and moment > end:
            pending = None
            continue

        open_price, high, low, close, volume, amount = _merge(bar, pending)
        pending = None

        yield moment, open_price, high, low, close, volume, amount


def iter_bars(
    path: Path,
    tz: ZoneInfo,
    *,
    start: datetime | None = None,
    end: datetime | None = None,
) -> Iterator[Bar1m]:
    """解析一个 ``.lc1`` 文件，产出 ``Decimal`` 化的 :class:`Bar1m`（入库用）。"""
    for moment, open_price, high, low, close, volume, amount in iter_merged_rows(
        path, tz, start=start, end=end
    ):
        yield Bar1m(
            ts=moment,
            open=_decimal(open_price),
            high=_decimal(high),
            low=_decimal(low),
            close=_decimal(close),
            volume=volume,
            amount=_decimal(amount, 2),
        )


def _decimal(value: float, places: int = 4) -> Decimal:
    """float32 → 十进制：先按 4 位四舍五入，再走字符串，避免二进制展开误差。"""
    return Decimal(str(round(value, places)))


def last_record_moment(path: Path, tz: ZoneInfo) -> datetime | None:
    """读取文件末尾最后一条有效记录的开始时间（用于跳过已导入的文件）。

    有效数据在文件尾部连续存放，向前最多回看 2000 条即可找到，避免续跑时重扫全文件。
    """
    size = path.stat().st_size
    count = size // RECORD_SIZE
    if count == 0:
        return None

    with path.open("rb") as handle:
        for index in range(count - 1, max(count - 2000, -1), -1):
            handle.seek(index * RECORD_SIZE)
            chunk = handle.read(RECORD_SIZE)
            if len(chunk) < RECORD_SIZE:
                continue

            date, minute, *_rest = RECORD.unpack(chunk)
            year = date // 2048 + _YEAR_BASE
            month = date % 2048 // 100
            day = date % 2048 % 100
            if not _is_valid(year, month, day, minute):
                continue

            moment = datetime(year, month, day, minute // 60, minute % 60) - _MINUTE
            return moment.replace(tzinfo=tz).astimezone(UTC)

    return None


def _is_valid(year: int, month: int, day: int, minute: int) -> bool:
    """只过滤结构性垃圾：合法日期 + 交易时段。"""
    if not (1990 <= year <= datetime.now().year + 1):
        return False
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return False
    if not any(low <= minute <= high for low, high in _SESSION_RANGES):
        return False

    try:
        datetime(year, month, day)
    except ValueError:
        return False

    return True


def _merge(
    bar: TdxBar, auction: TdxBar | None
) -> tuple[float, float, float, float, int, float]:
    """把 09:30 集合竞价并入开盘第一根；坏 OHLC 原样保留。

    返回 ``(open, high, low, close, volume, amount)``。
    """
    open_price = bar.open_price
    high = bar.high_price
    low = bar.low_price
    close = bar.close_price
    volume = bar.volume
    amount = bar.amount

    if auction is None or (auction.volume <= 0 and auction.amount <= 0):
        return open_price, high, low, close, volume, amount

    # 竞价价就是当日开盘价；它的量并入第一根，不单独成根。
    open_price = auction.open_price
    high = max(high, auction.open_price)
    low = min(low, auction.open_price)
    volume += auction.volume
    amount += auction.amount
    return open_price, high, low, close, volume, amount
