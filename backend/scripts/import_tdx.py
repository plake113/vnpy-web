"""一次性导入通达信 ``.lc1`` 分钟线到 ``bars_1m``（追求速度）。

定位：**一次性 ETL 工具**，不是运行时数据源，所以不实现 ``DataFeed`` 端口，
也不做业务校验——异常值 / 准确性检查放在导入完成之后单独跑。

目标表是 ``bars_1m``（1 分钟线事实表，按月分区，主键 ``(instrument_id, ts)``），
不是 ``bars``。两者分工见 ``docs/design/2026-12-10-分钟线存储设计.md``：

- ``bars`` 是 vnpy 口径的通用表（文本唯一键 + ``id serial``），21.47 亿行会撞序列上限，
  只留给实时 / 小体量数据；
- ``bars_1m`` 无代理键、无审计列，50 亿行量级靠 ``(instrument_id, ts)`` 天然去重。

因此本脚本**不再需要**卸索引 / 修序列那套前置动作，也就没有 ``--prepare`` /
``--rebuild-index`` / ``--fast`` 三个开关。

性能设计：

- PostgreSQL 走 ``asyncpg.copy_records_to_table``：先 COPY 进临时表，
  再 ``INSERT ... ON CONFLICT DO NOTHING`` 并入正式表，避开逐行 INSERT；
- ``--workers`` 多进程并行，每个进程一条连接、独立处理一组文件；
- 导入阶段只过滤**结构性垃圾**（循环缓冲前缀的非法日期 / 非交易时段），
  **不丢坏 OHLC**，留给导入后的检查脚本；
- 每批 ``--batch`` 行（默认 20 万）写一次，内存占用可控；
- 按 ``tdx_bar1m_state`` 的水位续跑，已导过的区间直接跳过。

实测格式（``D:/data/1min/vipdoc_*``）：

- 每条 **32 字节**，``<HHfffffII``：日期、分钟、OHLC、成交额、成交量、保留位；
  成交量是**无符号** uint32，用 ``i`` 解会把 > 21.47 亿股解成负数；
- ``date = (year - 2004) * 2048 + month * 100 + day``，
  ``day = (date % 2048) % 100``（不是 ``date % 100``，两者差 ``48 * 年偏移``）；
- 文件是预分配循环缓冲，**开头有垃圾前缀**（实测前 20 万条日期解出来是 2032 年）；
- 时间是 K 线**结束时间**（单日 09:30 竞价 + 09:31…11:30 + 13:01…15:00），
  入库减 1 分钟变成开始时间，09:30 竞价并入开盘第一根；
- 源数据是交易所本地时间（默认 ``Asia/Shanghai``），先减 1 分钟、再转 **UTC aware**
  写入 ``timestamptz`` 列——与 ``crud.market_data`` 的 ``to_utc`` 口径相同；
- 交易所由文件名前缀决定：``sh``→SSE、``sz``→SZSE、``bj``→BSE，登记时转成
  MIC（``XSHG`` / ``XSHE`` / ``XBSE``）；
- 品种由 ``--asset-type`` **必填**（stock / etf / lof / index / cbond），写进
  ``instruments`` 的 ``asset_class`` / ``instrument_type`` / ``tick_size``。
  **不从目录名推断、也不从代码号段猜**——那是通达信那套目录约定，换个数据源就失效，
  而且号段猜错不会报错。

用法::

    cd backend

    # 单只验证
    python scripts/import_tdx.py --root "D:/data/1min/vipdoc_个股_2000-2026.9.30(完整版)" \\
        --symbols 600000 --exchange SSE --asset-type stock

    # 个股全量，8 进程并行
    python scripts/import_tdx.py --root "D:/data/1min/vipdoc_个股_2000-2026.9.30(完整版)" \\
        --all --exchanges sh,sz,bj --workers 8 --asset-type stock

    # 场内基金（tick 0.001）
    python scripts/import_tdx.py --root "D:/data/1min/vipdoc_场内基金_2000-2026.9.30(完整版)" \\
        --all --workers 8 --asset-type etf

    # 指数
    python scripts/import_tdx.py --root "D:/data/1min/vipdoc_指数_2000-2026.9.30 (完整版)" \\
        --all --workers 8 --asset-type index

    # 导入后跑一次异常值统计
    python scripts/import_tdx.py --root ... --all --asset-type stock --check
"""

from __future__ import annotations

import argparse
import asyncio
import multiprocessing
import os
import struct
import sys
import threading
import time
from collections import Counter
from collections.abc import Iterable, Iterator
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import get_settings  # noqa: E402
from app.domain.enums import Exchange  # noqa: E402

__all__ = ["discover_files", "file_for", "iter_bars", "main"]

#: 单条记录：日期、分钟、OHLC、成交额、成交量、保留位。
#: 成交量必须是 ``I``（uint32）：用 ``i`` 会把 > 21.47 亿股解成负数且不报错。
RECORD = struct.Struct("<HHfffffII")
RECORD_SIZE = RECORD.size

_YEAR_BASE = 2004
_MINUTE = timedelta(minutes=1)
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

#: COPY / INSERT 用的列（``bars_1m``：无代理键、无审计列）。
COLUMNS: tuple[str, ...] = (
    "instrument_id",
    "ts",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "amount",
)

_INSERT_SQL = (
    f"INSERT INTO bars_1m ({', '.join(COLUMNS)}) "
    f"SELECT {', '.join(COLUMNS)} FROM tmp_bars_1m "
    "ON CONFLICT (instrument_id, ts) DO NOTHING"
)

#: 续跑水位表：按标的记最后一条已写入的 K 线。
#: 不查 ``bars_1m`` 的 ``max(ts)``：324 个分区各自要扫一次索引，8,800 个文件就是
#: 几十万次索引扫描；这张小表是主键等值查询。
#: **表结构归 Alembic**（``0007_tdx_state``），脚本只检查存在性、不建表——
#: 运行时 ``CREATE TABLE`` 会让 ``alembic check`` 把这张表报成多余的表。
_STATE_UPSERT_SQL = """
INSERT INTO tdx_bar1m_state (instrument_id, last_ts, rows, updated_at)
VALUES ($1, $2, $3, now())
ON CONFLICT (instrument_id) DO UPDATE
SET last_ts = greatest(tdx_bar1m_state.last_ts, excluded.last_ts),
    rows = tdx_bar1m_state.rows + excluded.rows,
    updated_at = now()
"""

#: 临时表按列显式声明（不用 ``LIKE bars_1m``：那会连主键一起复制，
#: 同一批里出现重复行就直接报错，而这一层要的是「先收下、再按主键去重」）。
_TEMP_TABLE_SQL = """
CREATE TEMP TABLE IF NOT EXISTS tmp_bars_1m (
    instrument_id integer,
    ts timestamptz,
    open numeric(12,4),
    high numeric(12,4),
    low numeric(12,4),
    close numeric(12,4),
    volume bigint,
    amount numeric(20,4)
)
"""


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


def iter_bars(
    path: Path,
    tz: ZoneInfo,
    *,
    start: datetime | None = None,
    end: datetime | None = None,
) -> Iterator[Bar1m]:
    """流式解析一个 ``.lc1`` 文件，产出 :class:`Bar1m`。

    **只做结构性过滤**：垃圾前缀（非法日期 / 时段）直接跳过；
    坏 OHLC 保留，交给导入后的检查。
    """
    raw = path.read_bytes()
    remainder = len(raw) % RECORD_SIZE
    usable = len(raw) - remainder

    pending: TdxBar | None = None

    for offset in range(0, usable, RECORD_SIZE):
        packed, minute, open_price, high, low, close, amount, volume, _reserved = (
            RECORD.unpack_from(raw, offset)
        )

        year = packed // 2048 + _YEAR_BASE
        month = packed % 2048 // 100
        day = packed % 2048 % 100

        if not _is_valid(year, month, day, minute):
            continue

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
        moment = (bar.end_datetime - _MINUTE).replace(tzinfo=tz).astimezone(UTC)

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


# ---------------------------------------------------------------------------- PG 快速导入


async def _require_state_table(conn: Any) -> None:
    """确认水位表已由迁移建好。

    缺表直接退出并说明怎么修，**不在这里补建**：表结构是 Alembic 的职责，
    脚本只负责读写。用 ``to_regclass`` 而不是 ``information_schema``——
    一次元数据查找，也不受 ``search_path`` 影响。
    """
    exists = await conn.fetchval("SELECT to_regclass('public.tdx_bar1m_state') IS NOT NULL")
    if not exists:
        raise SystemExit(
            "缺少水位表 tdx_bar1m_state：先执行 `alembic upgrade head`，再运行导入。"
        )


async def run_pg(
    dsn: dict[str, object],
    targets: list[tuple[str, Exchange, Path]],
    args: argparse.Namespace,
    *,
    totals: dict[str, int] | None = None,
    shared: Any = None,
    lock: Any = None,
    quiet: bool = False,
) -> dict[str, int]:
    """单进程内顺序导入一组文件（PG COPY 路径）。

    ``shared`` 不为空时（多进程模式）把「各市场完成文件数 / 累计行数」写进共享字典，
    由主进程的进度线程统一展示；单进程模式直接逐文件打印百分比。
    """
    import asyncpg

    tz = ZoneInfo(args.timezone)
    batch_size = args.batch
    asset_class, instrument_type, tick = ASSET_TYPES[args.asset_type]
    tick_size = Decimal(tick)
    source = "manual"
    rows_by_market: Counter[str] = Counter()
    done: Counter[str] = Counter()
    market_totals = totals or Counter(_market_of(exchange) for _, exchange, _ in targets)
    instruments: dict[tuple[str, str], int] = {}

    conn = await asyncpg.connect(**dsn)  # type: ignore[arg-type]
    try:
        # 批量装载期间放宽提交刷盘，减少 WAL fsync 等待；崩溃最多丢最后一批，
        # 水位表与批次同事务，续跑会重试这批。
        await conn.execute("SET synchronous_commit = off")
        await conn.execute(_TEMP_TABLE_SQL)
        await _require_state_table(conn)

        start = _parse_moment(args.start, tz)
        end = _parse_moment(args.end, tz)

        for symbol, exchange, path in targets:
            market = _market_of(exchange)
            instrument_id = await _ensure_instrument(
                conn,
                instruments,
                symbol,
                exchange,
                asset_class,
                instrument_type,
                tick_size,
                source,
            )

            watermark = None
            if not args.no_resume:
                watermark = await conn.fetchval(
                    "SELECT last_ts FROM tdx_bar1m_state WHERE instrument_id = $1",
                    instrument_id,
                )

            if watermark is not None:
                last = last_record_moment(path, tz)
                if last is not None and last <= watermark:
                    done[market] += 1
                    _bump(shared, lock, market, 0)
                    if not quiet:
                        _print_progress(market, done, market_totals, symbol, 0)
                    continue

            written = 0
            buffer: list[Bar1m] = []

            for bar in iter_bars(path, tz, start=start, end=end):
                if watermark is not None and bar.ts <= watermark:
                    continue

                buffer.append(bar)
                if len(buffer) >= batch_size:
                    written += await _flush(conn, instrument_id, buffer)
                    buffer.clear()

            if buffer:
                written += await _flush(conn, instrument_id, buffer)

            rows_by_market[market] += written
            done[market] += 1
            _bump(shared, lock, market, written)
            if not quiet:
                _print_progress(market, done, market_totals, symbol, written)
    finally:
        await conn.close()

    return dict(rows_by_market)


async def _ensure_instrument(
    conn: object,
    cache: dict[tuple[str, str], int],
    symbol: str,
    exchange: Exchange,
    asset_class: str,
    instrument_type: str,
    tick_size: Decimal,
    source: str,
) -> int:
    """登记标的并拿到 ``instrument_id``（进程内缓存，一进程只查一次）。

    身份是 ``(mic, symbol)`` 的**在市**部分索引：同一代码在同一时间只能有一个在市标的，
    历史同码可以分行。已存在的行**不覆盖**——厂商主数据优先于导入时的兜底值，
    要改元数据走主数据同步，不要靠重跑导入偷偷改。

    ``asset_class`` 等来自 ``--asset-type`` 显式参数。**不从目录名、也不从代码号段推断**：
    号段会随新板块漂移，猜错还不会报错。
    """
    key = (exchange.value, symbol)
    cached = cache.get(key)
    if cached is not None:
        return cached

    mic = MIC_BY_EXCHANGE[exchange]
    find_sql = "SELECT id FROM instruments WHERE mic = $1 AND symbol = $2 AND delist_date IS NULL"
    instrument_id: int | None = await conn.fetchval(find_sql, mic, symbol)  # type: ignore[attr-defined]

    if instrument_id is None:
        instrument_id = await conn.fetchval(  # type: ignore[attr-defined]
            """
            INSERT INTO instruments (mic, symbol, asset_class, instrument_type, tick_size, source)
            VALUES ($1, $2, $3, $4, $5, $6)
            ON CONFLICT (mic, symbol) WHERE delist_date IS NULL DO NOTHING
            RETURNING id
            """,
            mic,
            symbol,
            asset_class,
            instrument_type,
            tick_size,
            source,
        )
        if instrument_id is None:
            # 另一个进程刚好插入了同一标的
            instrument_id = await conn.fetchval(find_sql, mic, symbol)  # type: ignore[attr-defined]

    cache[key] = instrument_id
    return instrument_id


def _market_of(exchange: Exchange) -> str:
    """领域交易所 → 市场前缀（sh / sz / bj）。"""
    return EXCHANGE_PREFIX[exchange]


def _bump(shared: Any, lock: Any, market: str, written: int) -> None:
    """把完成文件数与行数写入共享计数器（多进程进度用）。

    ``manager.dict`` 的赋值是 RPC，但「读—加—写」不是原子的：多进程同时 +1 会丢计数，
    所以外面必须套一把 ``manager.RLock``。
    """
    if shared is None:
        return

    key = f"{market}:done"
    if lock is None:
        shared[key] = shared.get(key, 0) + 1
        shared["rows"] = shared.get("rows", 0) + written
        return

    with lock:
        shared[key] = shared.get(key, 0) + 1
        shared["rows"] = shared.get("rows", 0) + written


def _print_progress(
    market: str,
    done: Counter[str],
    totals: dict[str, int],
    label: str,
    written: int,
) -> None:
    total = totals.get(market, 0)
    percent = done[market] / total * 100 if total else 100.0
    print(
        f"[{market}] {done[market]}/{total} ({percent:.1f}%) {label}: {written} 条",
        flush=True,
    )


def _snapshot(shared: Any, totals: dict[str, int]) -> str:
    """生成一行进度文本：各市场 完成/总数（百分比）+ 累计行数。"""
    parts = []
    for market in sorted(totals):
        done = int(shared.get(f"{market}:done", 0))
        total = totals[market]
        percent = done / total * 100 if total else 100.0
        parts.append(f"{market} {done}/{total} ({percent:.1f}%)")

    rows = int(shared.get("rows", 0))
    return " | ".join(parts) + f" | 行 {rows:,}"


def _monitor(
    shared: Any,
    totals: dict[str, int],
    stop: threading.Event,
    interval: float = 2.0,
) -> None:
    """多进程模式下每 2 秒刷新一行进度（同一行覆盖，不刷屏）。"""
    while not stop.is_set():
        print("\r" + _snapshot(shared, totals), end="", flush=True)
        stop.wait(interval)

    print("\r" + _snapshot(shared, totals) + "    ", flush=True)
    print()


async def _flush(conn: object, instrument_id: int, rows: list[Bar1m]) -> int:
    """把一批 K 线写进 ``bars_1m``，并与水位表在**同一事务**里提交。

    ``COPY`` 不支持 ``ON CONFLICT``，所以走两步：先 COPY 到临时表（无约束，
    同一批内的重复行也能先收下），再用主键去重并入正式表。

    事务边界内同时更新 ``tdx_bar1m_state``：崩溃后水位与数据一起回滚，
    续跑既不会漏也不会重。返回**实际新增**行数（被主键挡掉的不计）。
    """
    records = [
        (instrument_id, bar.ts, bar.open, bar.high, bar.low, bar.close, bar.volume, bar.amount)
        for bar in rows
    ]
    last_ts = max(bar.ts for bar in rows)

    async with conn.transaction():  # type: ignore[attr-defined]
        await conn.copy_records_to_table(  # type: ignore[attr-defined]
            "tmp_bars_1m", records=records, columns=list(COLUMNS)
        )
        status = await conn.execute(_INSERT_SQL)  # type: ignore[attr-defined]
        inserted = int(status.rsplit(" ", 1)[-1])
        if inserted:
            await conn.execute(  # type: ignore[attr-defined]
                _STATE_UPSERT_SQL, instrument_id, last_ts, inserted
            )
        await conn.execute("TRUNCATE tmp_bars_1m")  # type: ignore[attr-defined]

    return inserted


async def run_check(dsn: dict[str, object]) -> None:
    """导入后的基础异常统计（坏 OHLC、价格越界、总行数、标的数）。"""
    import asyncpg

    conn = await asyncpg.connect(**dsn)  # type: ignore[arg-type]
    try:
        total = await conn.fetchval("SELECT count(*) FROM bars_1m")
        instruments = await conn.fetchval("SELECT count(*) FROM instruments")
        bad_ohlc = await conn.fetchval(
            """
            SELECT count(*) FROM bars_1m
            WHERE high < low
               OR open <= 0 OR high <= 0 OR low <= 0 OR close <= 0
            """
        )
        bad_range = await conn.fetchval(
            """
            SELECT count(*) FROM bars_1m
            WHERE open > high OR open < low OR close > high OR close < low
            """
        )
        print(
            f"检查：bars_1m 共 {total:,} 行、{instruments:,} 个标的；"
            f"坏 OHLC {bad_ohlc:,} 行；价格越界 {bad_range:,} 行"
        )
    finally:
        await conn.close()


# ---------------------------------------------------------------------------- 主流程


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="快速导入通达信 .lc1 分钟线（一次性）")
    parser.add_argument("--root", help="vipdoc 根目录，或直接指向 minline 目录")
    parser.add_argument("--symbols", help="逗号分隔的股票代码；与 --all 二选一")
    parser.add_argument("--exchange", help="--symbols 模式下的交易所：SSE / SZSE / BSE")
    parser.add_argument("--all", action="store_true", help="导入 --exchanges 下全部文件")
    parser.add_argument(
        "--exchanges",
        default="sh,sz,bj",
        help="--all 模式下要导入的交易所前缀，默认全部",
    )
    parser.add_argument("--start", help="起始时间（含），默认不限")
    parser.add_argument("--end", help="结束时间（含），默认不限")
    parser.add_argument(
        "--batch",
        type=int,
        default=500_000,
        help="每批行数，默认 50 万（约 200MB 内存/进程）",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=min(8, os.cpu_count() or 4),
        help="并行进程数，默认 min(8, CPU 核数)",
    )
    parser.add_argument(
        "--no-resume",
        action="store_true",
        help="忽略已入库水位，全量写入（仍会按主键去重）",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="导入完成后统计坏 OHLC / 价格越界行数",
    )
    parser.add_argument(
        "--asset-type",
        required=True,
        choices=sorted(ASSET_TYPES),
        help="品种：stock / etf / lof / index / cbond。必填——不从目录名或代码号段推断",
    )
    parser.add_argument("--timezone", default=None, help="数据时区，默认取配置")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    settings = get_settings()
    args.timezone = args.timezone or settings.datafeed_timezone

    url = settings.database_url
    if not url.startswith("postgresql"):
        raise SystemExit(
            "快速导入只支持 PostgreSQL（当前数据库不是 PG）。"
            "请设置 DATABASE_URL，或改用 CSV 导入后再按需入库。"
        )

    dsn = _dsn(url)

    if not args.root:
        raise SystemExit("需要 --root")

    root = Path(args.root)
    if not root.is_dir():
        raise SystemExit(f"目录不存在：{root}")

    targets = _collect_targets(root, args)
    if not targets:
        raise SystemExit("没有找到可导入的文件")

    totals = dict(Counter(_market_of(exchange) for _, exchange, _ in targets))
    started = time.monotonic()

    if args.workers > 1 and len(targets) > 1:
        context = multiprocessing.get_context("spawn")
        manager = context.Manager()
        shared = manager.dict({"rows": 0})
        lock = manager.RLock()
        stop = threading.Event()
        thread = threading.Thread(
            target=_monitor,
            args=(shared, totals, stop),
            daemon=True,
            name="tdx-progress",
        )
        thread.start()

        try:
            chunks = _split(targets, args.workers)
            with ProcessPoolExecutor(max_workers=len(chunks), mp_context=context) as pool:
                futures = [
                    pool.submit(
                        _worker_entry,
                        dsn,
                        chunk,
                        _worker_args(args),
                        totals,
                        shared,
                        lock,
                    )
                    for chunk in chunks
                ]
                for future in futures:
                    future.result()
        finally:
            stop.set()
            thread.join()

        total_rows = int(shared.get("rows", 0))
        manager.shutdown()
    else:
        rows_by_market = asyncio.run(run_pg(dsn, targets, args, totals=totals))
        total_rows = sum(rows_by_market.values())

    elapsed = time.monotonic() - started
    summary = " | ".join(f"{market} {totals[market]} 文件" for market in sorted(totals))
    print(f"全部完成：{summary}，共 {total_rows:,} 行，用时 {elapsed:.1f} 秒", flush=True)

    if args.check:
        asyncio.run(run_check(dsn))

    return 0


def _worker_args(args: argparse.Namespace) -> argparse.Namespace:
    """子进程只关心这些参数；显式复制，避免传递无关字段。"""
    return argparse.Namespace(
        start=args.start,
        end=args.end,
        batch=args.batch,
        no_resume=args.no_resume,
        timezone=args.timezone,
        asset_type=args.asset_type,
    )


def _worker_entry(
    dsn: dict[str, object],
    targets: list[tuple[str, Exchange, Path]],
    args: argparse.Namespace,
    totals: dict[str, int],
    shared: Any,
    lock: Any,
) -> None:
    asyncio.run(
        run_pg(dsn, targets, args, totals=totals, shared=shared, lock=lock, quiet=True)
    )


def _collect_targets(root: Path, args: argparse.Namespace) -> list[tuple[str, Exchange, Path]]:
    if args.all:
        prefixes = [item.strip() for item in args.exchanges.split(",") if item.strip()]
        return list(discover_files(root, prefixes))

    if not args.symbols or not args.exchange:
        raise SystemExit("--symbols 模式需要同时提供 --exchange")

    exchange = _parse_exchange(args.exchange)
    return [
        (symbol.strip(), exchange, file_for(root, symbol.strip(), exchange))
        for symbol in args.symbols.split(",")
        if symbol.strip()
    ]


def _split(
    targets: list[tuple[str, Exchange, Path]],
    workers: int,
) -> list[list[tuple[str, Exchange, Path]]]:
    """把文件轮转分配到各进程，尽量让每个进程的负载接近。"""
    chunks: list[list[tuple[str, Exchange, Path]]] = [[] for _ in range(workers)]
    for index, target in enumerate(targets):
        chunks[index % workers].append(target)

    return [chunk for chunk in chunks if chunk]


def _dsn(url: str) -> dict[str, object]:
    from sqlalchemy import make_url

    parsed = make_url(url)
    return {
        "host": parsed.host or "localhost",
        "port": parsed.port or 5432,
        "database": parsed.database,
        "user": parsed.username,
        "password": parsed.password,
    }


def _parse_exchange(text: str) -> Exchange:
    try:
        return Exchange(text.strip().upper())
    except ValueError as exc:
        raise SystemExit(f"未知交易所：{text}") from exc


def _parse_moment(text: str | None, tz: ZoneInfo) -> datetime | None:
    if not text:
        return None

    try:
        moment = datetime.fromisoformat(text)
    except ValueError as exc:
        raise SystemExit(f"无法解析时间：{text}") from exc

    return moment.replace(tzinfo=tz) if moment.tzinfo is None else moment.astimezone(tz)


if __name__ == "__main__":  # pragma: no cover - 入口
    raise SystemExit(main())
