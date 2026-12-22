"""行情库（Parquet + DuckDB）的唯一入口：读历史、写增量、合并。

**为什么不再用 PostgreSQL 存行情**：1 分钟全历史是 48 亿行 / 50 GB 量级，按月分区的
``bars`` 只能靠逐行 ``INSERT`` / ``COPY`` 维护 B-tree，查询还得扫宽表；同样的数据放
Parquet（时间序月布局）+ DuckDB，区间查询靠 row group 的 ``ts`` 统计裁剪，实测最近窗口
约 0.3 秒。代价是**没有事务、没有行级更新**——所以写入只走「整块落盘 + 原子替换」，
不提供 UPDATE。

布局（``Settings.market_root``，默认 ``D:/data/market``）::

    {root}/1m/ts_major/year=YYYY/month=MM/data.parquet   # 分钟线，文件内按 (ts, symbol)
    {root}/1m/_delta/date=YYYY-MM-DD/data.parquet        # 增量区，按 (mic, symbol, ts) 唯一定版
    {root}/d/ts_major/data.parquet                       # 日线单文件，ts 为交易日收盘时刻
    {root}/d/_delta/date=YYYY-MM-DD/data.parquet
    {root}/_meta/{schema.json, month=YYYY-MM.json}       # 数据集自带的行数 / 时间范围

约定：

- **K 线时间戳是收盘时刻**（schema_version 2）：所有 bar 的 ``ts`` 与策略契约的
  ``Bar.ts`` 同一语义——已收盘 K 线可用的时刻。分钟线是所在分钟的结束时刻（源时刻
  不再回退 1 分钟）；日线是交易日收盘时刻，当前库内 A 股统一为 ``15:00 Asia/Shanghai``
  （等价于 ``07:00 UTC``）。查询参数也按收盘时刻理解；
- **落盘全 UTC，边界返回 aware**：Parquet 的 ``ts`` 列仍是 naive TIMESTAMP，语义是
  UTC 墙钟。读取时在边界补 UTC 时区（:func:`_parse_meta_ts`），写入前要求 aware 并归一到
  UTC。查询时把 aware 时间转成 naive UTC 再比较——用 ``TIMESTAMPTZ`` 会让 DuckDB 逐行
  cast，row group 统计裁剪直接失效（实测一分钟横截面 55 秒 → 0.05 秒）；
- **区间半开**：``[start, end)``。左闭右开才让「按天 / 按月切片」不重不漏，
  ``/api/v1/market/bars`` 的 ``end`` 因此是**不含**的（见 README）；
- **按月份挑文件**：不把 ``year=*`` 全量交给 DuckDB 再 ``WHERE`` 过滤——那样它仍会打开
  273 个文件；这里先按时间区间算出候选月文件列表，再作为参数传给 ``read_parquet``；
- **mic 只在 Parquet 里**：``1m`` / ``d`` 都带 ``mic`` 列（ISO 10383），查询不 JOIN
  主数据表，跨交易所同名代码（``000001.XSHG`` / ``000001.XSHE``）也能区分；
- **不缓存查询结果**：``MarketStore`` 只缓存证券主数据（``instruments``，万级以内），
  行情按需读盘，避免 50 GB 数据集的内存驻留；
- **delta 分区内按 key upsert**：``append_delta`` 读取当日分区旧值 + 本批新行，按
  ``(mic, symbol, ts)`` 去重（新行覆盖旧值、未涉及的键保留），写临时文件校验后原子替换
  ``data.parquet``；旧版 ``part-<uuid>.parquet`` 仍可读，替换成功后清理，规范文件存在时
  旧 part 不再生效。写入 / 合并用跨线程与跨进程写锁串行化；
- **``ts_major`` 是唯一权威布局**：``symbol_year`` 只是可重建的查询副本。
  ``_meta/symbol_layout.json`` 按年份记录主布局版本、分桶构建时的源版本、构建月份清单与
  状态（``valid`` / ``invalid``）。
  分钟线 ``merge`` 在替换月文件**之前**先把受影响年份标记失效并递增版本；只有状态为
  ``valid``、源版本与主布局版本一致、覆盖月份完整且目标桶文件齐全时才走 ``symbol_year``，
  否则整个请求回退到 ``ts_major``。旧库没有该状态文件时同样先走 ``ts_major``。

并发：DuckDB 的调用是**阻塞**的，本模块因此同步实现；service 层用
``asyncio.to_thread`` 包一层，不在事件循环里直接跑。连接本身不是线程安全的，
所有调用在模块内用一把 ``threading.Lock`` 串行化。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import duckdb
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.enums import Exchange, Interval
from app.domain.market import BarData
from app.domain.symbols import parse_instrument_key
from app.models.market_data import InstrumentRecord
from app.utils.timezone import to_utc

__all__ = [
    "MARKET_SCHEMA_VERSION",
    "SYMBOL_LAYOUT_STATE_VERSION",
    "BarOverview",
    "MarketStore",
    "MergeReport",
    "layout_year_main_version",
    "load_symbol_layout_state",
    "market_write_guard",
    "save_symbol_layout_state",
]

logger = logging.getLogger(__name__)

#: 当前代码只读写这个版本的行情库。旧口径（K 线时间戳为开始时间）是 v1，已迁移为 v2。
MARKET_SCHEMA_VERSION = 2

#: ``_meta`` 里记录 ``symbol_year`` 分桶版本 / 状态的文件名与格式版本。
SYMBOL_LAYOUT_STATE_FILE = "symbol_layout.json"
SYMBOL_LAYOUT_STATE_VERSION = 1

#: 校验分桶布局到实际读取之间发生并发合并时的有界重试次数。
_LAYOUT_RETRY_LIMIT = 3

#: 分钟线的列（顺序与 Parquet 文件一致）。日线多一列 ``bar_count``。
_MINUTE_COLUMNS: tuple[str, ...] = (
    "mic",
    "symbol",
    "ts",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "amount",
)
_DAILY_COLUMNS: tuple[str, ...] = (*_MINUTE_COLUMNS, "bar_count")

#: 行情库只保存这两种周期；``Interval.HOUR`` / ``WEEKLY`` / ``TICK`` 没有对应布局。
_LAYOUTS: dict[Interval, str] = {
    Interval.MINUTE: "1m",
    Interval.DAILY: "d",
}

#: 合并 / 增量更新时写临时文件的后缀；``*.parquet`` 的 glob 不会匹配到它。
_TMP_SUFFIX = ".parquet.tmp"

#: 每个 UTC 日分区唯一的规范增量文件；旧版 ``part-<uuid>.parquet`` 仍兼容读取。
_DELTA_PART_NAME = "data.parquet"

#: 同一进程内按行情库根目录共享的写锁（不同 ``MarketStore`` 实例也互斥）。
_ROOT_WRITE_LOCKS: dict[Path, threading.RLock] = {}
_ROOT_WRITE_LOCKS_GUARD = threading.Lock()

#: ``symbol_year`` 分桶布局的桶键长度（与 ``scripts/build_symbol_layout.py`` 一致）。
_BUCKET_CHARS = 2

#: 跨度超过这么多个月就走 symbol 布局；短跨度走 ts_major（月份裁剪更快）。
_SYMBOL_LAYOUT_MONTHS = 3


def _months_spanned(start: datetime, end: datetime) -> int:
    """闭区间跨了多少个自然月（1 号到 2 号 = 1）。"""
    return (end.year - start.year) * 12 + (end.month - start.month) + 1


@dataclass(frozen=True, slots=True)
class BarOverview:
    """行情库的月份级概览。

    ``month`` 是 ``YYYY-MM``；日线只有一条，``month`` 固定为 ``"d"``。
    ``rows`` / ``first_ts`` / ``last_ts`` 全部来自 ``_meta``（见 :meth:`MarketStore.overview`）。
    """

    month: str
    rows: int
    first_ts: datetime
    last_ts: datetime


@dataclass(frozen=True, slots=True)
class MergeReport:
    """一次 delta 合并的结果 / 计划。

    :param month: 被合并的月份（``YYYY-MM``）或 ``"d"``（日线）
    :param dry_run: ``True`` 表示只计算、没写盘
    :param target: 合并目标 Parquet 文件
    :param delta_files: 参与本次合并的 delta 文件
    :param delta_rows: delta 行数
    :param merged_rows: 合并后目标文件的行数（``dry_run`` 时为预计值）
    """

    month: str
    dry_run: bool
    target: Path
    delta_files: tuple[Path, ...]
    delta_rows: int
    merged_rows: int


class MarketStore:
    """Parquet 行情库的读写入口（进程内单例，见 ``app.api.deps.get_market_store``）。

    :param market_root: 行情库根目录（``Settings.market_root``）
    :param threads: DuckDB 线程数；查询本身的并行度
    :param memory_limit: DuckDB 内存上限（超出后落临时文件）
    :param timeout_s: 单次查询的超时秒数；超时通过 ``conn.interrupt()`` 中断
    """

    def __init__(
        self,
        market_root: Path,
        *,
        threads: int = 4,
        memory_limit: str = "2GB",
        merge_memory_limit: str = "8GB",
        timeout_s: float = 5.0,
    ) -> None:
        self._root = Path(market_root)
        self._require_schema_version()
        self._timeout_s = timeout_s
        self._lock = threading.RLock()  # 可重入：merge 内部会调用同样取锁的 _query
        self._memory_limit = memory_limit
        self._merge_memory_limit = merge_memory_limit
        self._conn = duckdb.connect()
        # 时间列是 naive UTC；会话时区固定 UTC，避免 timestamptz 转换带来的隐式偏移。
        self._conn.execute("SET TimeZone='UTC'")
        self._conn.execute(f"SET threads={int(threads)}")
        self._conn.execute(f"SET memory_limit='{memory_limit}'")
        # DuckDB 默认把溢写文件放在进程 CWD 的 .tmp/（实测一次全历史查询可溢出 GB 级），
        # 落到仓库里既脏又不会被 .gitignore 收走；改放系统临时目录下的专属子目录。
        self._temp_dir = Path(tempfile.gettempdir()) / "vnpy-market-duckdb"
        self._temp_dir.mkdir(parents=True, exist_ok=True)
        self._conn.execute(f"SET temp_directory='{_sql_path(self._temp_dir)}'")
        self._instruments: list[InstrumentRecord] = []

    # ------------------------------------------------------------------ 生命周期

    def close(self) -> None:
        """关闭 DuckDB 连接（进程退出 / 测试清理用）。"""
        with self._lock:
            self._conn.close()

    def _require_schema_version(self) -> None:
        """有结构说明时拒绝旧口径数据；空目录 / 只造了片段的新测试库仍可使用。"""
        schema_path = self._root / "_meta" / "schema.json"
        if not schema_path.is_file():
            return

        try:
            payload = json.loads(schema_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"行情库结构说明无法读取：{schema_path}（{exc}）") from exc

        version = payload.get("schema_version")
        if version != MARKET_SCHEMA_VERSION:
            raise ValueError(
                f"行情库 schema_version={version!r}，当前代码只支持 "
                f"v{MARKET_SCHEMA_VERSION}（bar ts 为 UTC 收盘时刻）。"
                "请先运行 scripts/migrate_market_time.py 完成迁移并重建 _meta。"
            )

    # ------------------------------------------------------------------ 读：K 线

    def bars(
        self,
        instrument_key: str,
        interval: Interval,
        start: datetime,
        end: datetime,
        *,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[BarData]:
        """查单个标的的 K 线，区间 **``[start, end)``**，按收盘时刻升序。

        :param instrument_key: 合约键，例如 ``rb2410.XSGE``
        :param interval: ``Interval.MINUTE``（读 ``1m/ts_major``）或
            ``Interval.DAILY``（读 ``d/ts_major``）
        :param limit: 最多返回几根；``None`` 表示区间内全部
        :raises ValueError: 合约键非法、时间不是 aware、周期没有对应布局
        """
        symbol, exchange = parse_instrument_key(instrument_key)
        self._layout(interval)
        start_utc = to_utc(start)
        end_utc = to_utc(end)
        if start_utc >= end_utc:
            return []

        def run(files: list[str]) -> list[BarData]:
            if not files:
                return []
            sql = (
                "SELECT ts, open, high, low, close, volume, amount"
                " FROM read_parquet(?) WHERE symbol = ? AND mic = ?"
                " AND ts >= CAST(? AS TIMESTAMP) AND ts < CAST(? AS TIMESTAMP)"
                " ORDER BY ts"
            )
            params: list[Any] = [
                files,
                symbol,
                exchange.value,
                _naive_utc(start_utc),
                _naive_utc(end_utc),
            ]
            if limit is not None:
                sql += " LIMIT ? OFFSET ?"
                params.extend([int(limit), int(offset)])
            elif offset:
                sql += " OFFSET ?"
                params.append(int(offset))

            return [
                _row_to_bar(row, symbol, exchange, interval)
                for row in self._query(sql, params)
            ]

        return self._query_with_layout_check(
            symbol, exchange.value, interval, start_utc, end_utc, run
        )

    def _bar_files(
        self,
        symbol: str,
        mic: str,
        interval: Interval,
        start: datetime,
        end: datetime,
    ) -> list[str]:
        """单标的查询该读哪些文件（一次未复核的布局选择，主要供测试 / 调试使用）。"""
        return self._select_bar_files(symbol, mic, interval, start, end)[0]

    def _select_bar_files(
        self,
        symbol: str,
        mic: str,
        interval: Interval,
        start: datetime,
        end: datetime,
    ) -> tuple[list[str], tuple[tuple[str, int], ...] | None]:
        """选择文件并返回（文件列表, 分桶版本令牌）。

        短跨度走月份文件，长跨度仅在分桶布局全部年份有效且覆盖完整时走
        ``symbol_year``。令牌记录本次使用的年份 → 主布局版本，供读后复核。
        """
        files = self._files_between(interval, start, end)
        long_range = _months_spanned(start, end) > _SYMBOL_LAYOUT_MONTHS
        if interval is Interval.MINUTE and long_range:
            selection = self._symbol_layout_selection(mic, symbol, start, end)
            if selection is not None:
                return selection
        return files, None

    def _symbol_layout_selection(
        self,
        mic: str,
        symbol: str,
        start: datetime,
        end: datetime,
    ) -> tuple[list[str], tuple[tuple[str, int], ...]] | None:
        """所有涉及年份都新鲜且桶文件齐全时返回分桶文件与版本令牌，否则 ``None``。"""
        state = load_symbol_layout_state(self._root)
        if state is None:
            return None

        years_state = state["years"]
        last = end - timedelta(microseconds=1) if end > start else start
        bucket = symbol[:_BUCKET_CHARS]
        base = self._root / self._layout(Interval.MINUTE) / "symbol_year"
        files: list[str] = []
        token: list[tuple[str, int]] = []
        for year_number in range(start.year, last.year + 1):
            year = str(year_number)
            entry = years_state.get(year)
            if not isinstance(entry, dict):
                return None
            if entry.get("status") != "valid":
                return None
            main_version = entry.get("main_version")
            source_version = entry.get("source_version")
            if (
                type(main_version) is not int
                or type(source_version) is not int
                or main_version < 0
                or main_version != source_version
            ):
                return None
            months = entry.get("months")
            if (
                not isinstance(months, list)
                or not months
                or not all(isinstance(month, str) for month in months)
            ):
                return None
            actual_months = self._ts_major_months(year)
            if actual_months != sorted(months):
                return None
            path = base / f"year={year_number:04d}" / f"bucket={bucket}" / "data.parquet"
            if not path.is_file():
                return None
            files.append(str(path))
            token.append((year, main_version))
        if not files:
            return None
        return files, tuple(token)

    def _selection_still_valid(self, token: tuple[tuple[str, int], ...] | None) -> bool:
        """读取后复核：分桶依据的年份状态 / 版本没有在读盘期间变化。"""
        if token is None:
            return True
        state = load_symbol_layout_state(self._root)
        if state is None:
            return False
        years_state = state["years"]
        for year, version in token:
            entry = years_state.get(year)
            if not isinstance(entry, dict):
                return False
            if entry.get("status") != "valid":
                return False
            if entry.get("main_version") != version or entry.get("source_version") != version:
                return False
        return True

    def _query_with_layout_check(
        self,
        symbol: str,
        mic: str,
        interval: Interval,
        start: datetime,
        end: datetime,
        run: Callable[[list[str]], Any],
    ) -> Any:
        """执行查询并在分桶布局读取后复核版本；有界重试后回退 ``ts_major``。"""
        for _ in range(_LAYOUT_RETRY_LIMIT):
            files, token = self._select_bar_files(symbol, mic, interval, start, end)
            result = run(files)
            if self._selection_still_valid(token):
                return result
        # 连续被并发更新打断：保守回退权威主布局再读一次
        fallback = self._files_between(interval, start, end)
        return run(fallback)

    def _ts_major_months(self, year: str) -> list[str]:
        """主布局某年实际存在的月份（``YYYY-MM`` 升序）。"""
        year_dir = self._ts_major_dir(Interval.MINUTE) / f"year={year}"
        if not year_dir.is_dir():
            return []
        return sorted(
            f"{year}-{path.parent.name.split('=', 1)[1]}"
            for path in year_dir.glob("month=*/data.parquet")
        )

    def count_bars(
        self,
        instrument_key: str,
        interval: Interval,
        start: datetime,
        end: datetime,
    ) -> int:
        """区间内的 K 线根数（分页用的精确 ``total``）。

        只读 ``count(*)``：DuckDB 靠 row group 统计裁剪，实测 20 年也只要约 0.13 秒，
        比「取回全部行再 ``len()``」便宜三个数量级。
        """
        symbol, exchange = parse_instrument_key(instrument_key)
        self._layout(interval)
        start_utc = to_utc(start)
        end_utc = to_utc(end)
        if start_utc >= end_utc:
            return 0

        def run(files: list[str]) -> int:
            if not files:
                return 0
            rows = self._query(
                "SELECT count(*) FROM read_parquet(?) WHERE symbol = ? AND mic = ?"
                " AND ts >= CAST(? AS TIMESTAMP) AND ts < CAST(? AS TIMESTAMP)",
                [files, symbol, exchange.value, _naive_utc(start_utc), _naive_utc(end_utc)],
            )
            return int(rows[0][0]) if rows else 0

        return self._query_with_layout_check(
            symbol, exchange.value, interval, start_utc, end_utc, run
        )

    def cross_section(
        self,
        moment: datetime,
        *,
        interval: Interval = Interval.MINUTE,
        limit: int | None = None,
    ) -> list[BarData]:
        """某一收盘时刻的**全市场**横截面（跨 mic），按 ``symbol`` 升序。

        分钟线的 ``moment`` 是整分钟的收盘时刻（``ts`` 精确比较）；日线取该交易日的
        收盘时刻（当前 A 股库为 ``07:00 UTC``）。区间外 / 非交易时点返回空列表。

        :raises ValueError: 时间不是 aware、周期没有对应布局
        """
        self._layout(interval)
        moment_utc = to_utc(moment)
        files = self._files_between(interval, moment_utc, moment_utc + timedelta(minutes=1))
        if not files:
            return []

        sql = (
            "SELECT mic, symbol, open, high, low, close, volume, amount"
            " FROM read_parquet(?) WHERE ts = CAST(? AS TIMESTAMP) ORDER BY symbol"
        )
        params: list[Any] = [files, _naive_utc(moment_utc)]
        if limit is not None:
            sql += " LIMIT ?"
            params.append(int(limit))

        return [
            _row_to_bar(row[2:], row[1], Exchange(row[0]), interval, moment=moment_utc)
            for row in self._query(sql, params)
        ]

    # ------------------------------------------------------------------ 读：概览

    def overview(self) -> list[BarOverview]:
        """月份级概览：读 ``_meta/month=YYYY-MM.json``，日线单独一条 ``month="d"``。

        ``_meta`` 是数据集生成时算好的（``scripts/build_meta.py``），
        这里只汇总、不扫数据——48 亿行扫一遍要好几分钟。日线没有月份文件，
        用 Parquet 的行级元数据（``sum(row_group_num_rows)`` + ``ts`` 的统计值）现算。
        """
        meta_dir = self._root / "_meta"
        items: list[BarOverview] = []
        if meta_dir.is_dir():
            for path in sorted(meta_dir.glob("month=*.json")):
                payload = json.loads(path.read_text(encoding="utf-8"))
                items.append(
                    BarOverview(
                        month=str(payload["month"]),
                        rows=int(payload["rows"]),
                        first_ts=_parse_meta_ts(payload["first_ts"]),
                        last_ts=_parse_meta_ts(payload["last_ts"]),
                    )
                )

        daily = self._daily_overview()
        if daily is not None:
            items.append(daily)

        return items

    # ------------------------------------------------------------------ 读：证券主数据

    def instruments(self) -> list[InstrumentRecord]:
        """已缓存的证券主数据；没加载过时返回空列表（先调 :meth:`refresh_instruments`）。"""
        return list(self._instruments)

    async def refresh_instruments(
        self, session: AsyncSession | None = None
    ) -> list[InstrumentRecord]:
        """从 PostgreSQL 读一次 ``instruments`` 全表并缓存。

        :param session: 复用调用方的会话（测试 / CLI）；``None`` 时自建一个短会话

        主数据是万级以内的小表，缓存后行情查询完全不碰 PostgreSQL——这也是
        「行情数据链与 ORM 解耦」的落点：Web API 只读 Parquet，主数据只用于标的元信息。
        """
        if session is not None:
            self._instruments = await _load_instruments(session)
        else:
            # 延迟导入：store 不依赖 Web 组合根，CLI / 脚本可以用自建会话
            from app.core.database import SessionLocal

            async with SessionLocal() as own_session:
                self._instruments = await _load_instruments(own_session)

        return list(self._instruments)

    # ------------------------------------------------------------------ 写：增量

    def append_delta(self, rows: Sequence[BarData], *, interval: Interval) -> int:
        """把一批 K 线按 ``(mic, symbol, ts)`` 增量写入 delta 区，返回本次提交的行数。

        ``bar.datetime`` 必须是该 bar 的 aware **收盘时刻**。按收盘时刻的 UTC 日期分区
        （``_delta/date=YYYY-MM-DD/data.parquet``）：读取该分区已有数据与本批新行归并，
        按 ``(mic, symbol, ts)`` 更新——新行覆盖同键旧值，未涉及的键（其他标的、其他分钟、
        其他 MIC）原样保留；同一批内重复键以**最后一条**为准。

        「读取旧分区 → 归并 → 写临时文件 → 校验 → 原子替换」在跨线程 / 跨进程写锁内完成；
        任一步失败都不会破坏已有分区，替换成功后才清理旧版 ``part-<uuid>.parquet``。

        :returns: 本次成功提交的行数（等于 ``len(rows)``）
        :raises ValueError: 周期没有对应布局、K 线没带周期 / 周期不符、时间不是 aware
        """
        self._layout(interval)
        if not rows:
            return 0

        groups: dict[date, list[BarData]] = {}
        for bar in rows:
            if bar.interval is not None and bar.interval is not interval:
                raise ValueError(
                    f"K 线周期 {bar.interval.value} 与写入周期 {interval.value} 不符"
                )
            groups.setdefault(to_utc(bar.datetime).date(), []).append(bar)

        written = 0
        with self._write_guard():
            for day, day_rows in sorted(groups.items()):
                self._upsert_delta_day(interval, day, day_rows)
                written += len(day_rows)

        return written

    def _upsert_delta_day(
        self,
        interval: Interval,
        day: date,
        rows: Sequence[BarData],
    ) -> None:
        """原子更新一个 UTC 日分区：旧值 + 新行按 ``(mic, symbol, ts)`` 去重。"""
        directory = self._delta_dir(interval) / f"date={day.isoformat()}"
        directory.mkdir(parents=True, exist_ok=True)
        canonical = directory / _DELTA_PART_NAME
        existing = self._delta_partition_files(directory)
        columns = _DAILY_COLUMNS if interval is Interval.DAILY else _MINUTE_COLUMNS
        column_list = ", ".join(columns)
        tmp = directory / f"{_DELTA_PART_NAME}.tmp"
        if tmp.exists():
            tmp.unlink()

        try:
            with self._lock, self._guard():
                self._conn.execute(
                    "CREATE OR REPLACE TEMP TABLE _delta_rows ("
                    " mic VARCHAR, symbol VARCHAR, ts TIMESTAMP,"
                    " open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE,"
                    " volume BIGINT, amount DOUBLE, bar_count INTEGER, seq BIGINT)"
                )
                if interval is Interval.DAILY:
                    records = [(*_to_record(bar), None, index) for index, bar in enumerate(rows)]
                    insert_columns = (*columns, "seq")
                else:
                    records = [(*_to_record(bar), index) for index, bar in enumerate(rows)]
                    insert_columns = (*columns, "seq")
                placeholders = ", ".join("?" for _ in insert_columns)
                self._conn.executemany(
                    f"INSERT INTO _delta_rows ({', '.join(insert_columns)})"
                    f" VALUES ({placeholders})",
                    records,
                )
                self._conn.execute(
                    "CREATE OR REPLACE TEMP VIEW _delta_new AS "
                    f"SELECT {column_list} FROM ("
                    f"  SELECT {column_list}, row_number() OVER ("
                    "    PARTITION BY mic, symbol, ts ORDER BY seq DESC"
                    "  ) AS _rn FROM _delta_rows"
                    ") WHERE _rn = 1"
                )
                if existing:
                    tiebreak = _delta_value_tiebreak(interval)
                    self._conn.execute(
                        "CREATE OR REPLACE TEMP VIEW _delta_old AS "
                        f"SELECT {column_list} FROM ("
                        f"  SELECT {column_list}, row_number() OVER ("
                        f"    PARTITION BY mic, symbol, ts ORDER BY {tiebreak}"
                        f"  ) AS _rn FROM {_parquet_list(existing)}"
                        ") WHERE _rn = 1"
                    )
                    self._conn.execute(
                        "CREATE OR REPLACE TEMP VIEW _delta_upsert AS "
                        f"SELECT {column_list} FROM _delta_new"
                        " UNION ALL "
                        f"SELECT {column_list} FROM _delta_old o"
                        " WHERE NOT EXISTS ("
                        "   SELECT 1 FROM _delta_new n"
                        "   WHERE n.mic = o.mic AND n.symbol = o.symbol AND n.ts = o.ts"
                        " )"
                    )
                else:
                    self._conn.execute(
                        "CREATE OR REPLACE TEMP VIEW _delta_upsert AS "
                        f"SELECT {column_list} FROM _delta_new"
                    )
                count_row = self._conn.execute(
                    "SELECT count(*) FROM _delta_upsert"
                ).fetchone()
                expected_rows = int(count_row[0]) if count_row else 0
                self._conn.execute(
                    f"COPY (SELECT {column_list} FROM _delta_upsert ORDER BY ts, symbol)"
                    f" TO '{_sql_path(tmp)}' (FORMAT PARQUET, COMPRESSION ZSTD)"
                )
            self._verify_partition_file(tmp, expected_rows, day, columns)
            os.replace(tmp, canonical)
        finally:
            if tmp.exists():
                tmp.unlink()
            try:
                with self._lock:
                    self._conn.execute("DROP VIEW IF EXISTS _delta_upsert")
                    self._conn.execute("DROP VIEW IF EXISTS _delta_old")
                    self._conn.execute("DROP VIEW IF EXISTS _delta_new")
                    self._conn.execute("DROP TABLE IF EXISTS _delta_rows")
            except Exception:  # noqa: BLE001 - 清理失败不能覆盖原始异常
                logger.debug("清理 delta 临时对象失败", exc_info=True)

        self._cleanup_legacy_parts(directory)

    def _verify_partition_file(
        self,
        path: Path,
        expected_rows: int,
        day: date,
        columns: Sequence[str],
    ) -> None:
        """原子替换前读回临时分区：列一致、键唯一且都落在该 UTC 日。"""
        described = tuple(
            row[0]
            for row in self._query(
                "DESCRIBE SELECT * FROM read_parquet(?, hive_partitioning=false)",
                [str(path)],
            )
        )
        if described != tuple(columns):
            raise RuntimeError(
                f"delta 分区校验失败：列不一致 {described!r} != {tuple(columns)!r}"
            )

        start = datetime(day.year, day.month, day.day)
        end = start + timedelta(days=1)
        row = self._query(
            "SELECT"
            " (SELECT count(*) FROM read_parquet(?)),"
            " (SELECT count(*) FROM (SELECT mic, symbol, ts FROM read_parquet(?)"
            "   GROUP BY mic, symbol, ts)),"
            " (SELECT count(*) FROM read_parquet(?)"
            "   WHERE mic IS NULL OR symbol IS NULL OR ts IS NULL"
            "   OR ts < CAST(? AS TIMESTAMP) OR ts >= CAST(? AS TIMESTAMP))",
            [str(path), str(path), str(path), start, end],
        )[0]
        total, distinct, bad = (int(value) for value in row)
        if total != expected_rows or distinct != total or bad:
            raise RuntimeError(
                f"delta 分区校验失败：期望 {expected_rows} 行 / 键唯一且落在 {day}，"
                f"实际 {total} 行（唯一键 {distinct}，越界/空键 {bad}）"
            )

    @staticmethod
    def _delta_partition_files(directory: Path) -> list[Path]:
        """一个 UTC 日分区的生效文件：规范 ``data.parquet`` 优先，否则读旧 UUID parts。"""
        if not directory.is_dir():
            return []
        canonical = directory / _DELTA_PART_NAME
        if canonical.is_file():
            return [canonical]
        return sorted(path for path in directory.glob("part-*.parquet") if path.is_file())

    @staticmethod
    def _cleanup_legacy_parts(directory: Path) -> None:
        """规范文件已原子替换后清理旧版 UUID parts；失败只告警（旧 part 已被忽略）。"""
        for path in sorted(directory.glob("part-*.parquet")):
            try:
                path.unlink()
            except OSError as exc:  # pragma: no cover - 文件系统异常
                logger.warning("清理旧 delta part 失败：%s（%s）", path, exc)

    # ------------------------------------------------------------------ 写：合并

    def merge(self, month: str, *, dry_run: bool = False) -> MergeReport:
        """把某个时间范围的 delta 并回 ``ts_major``，原子替换目标文件。

        - ``month="YYYY-MM"``：合并 ``1m/_delta/date=YYYY-MM-*/`` 到
          ``1m/ts_major/year=YYYY/month=MM/data.parquet``；
        - ``month="d"``：合并 ``d/_delta`` 的全部增量到 ``d/ts_major/data.parquet``。

        每个日分区读取规范 ``data.parquet``（旧版多 part 仅在规范文件缺失时读取）。
        去重键是 ``(mic, symbol, ts)``（``ts`` 为 UTC 收盘时刻），delta 优先（新数据覆盖
        旧值）；同源重复键按行情值做确定性择优，结果与文件名及扫描顺序无关。输出按
        ``(ts, symbol)`` 排序——与 ``ts_major`` 的布局约定一致。**先写 ``.tmp`` 再
        ``os.replace``**，读者要么看到旧文件、要么看到新文件，不会看到半成品。

        ``dry_run=True`` 只计算并返回 :class:`MergeReport`，不落盘，也不改动布局状态。

        delta 文件合并后**保留**：合并是幂等的（去重键保证重跑结果一致），保留才能让
        「数据从哪来」可追溯；清理 delta 是另一件事，不在本方法职责内。

        :raises ValueError: ``month`` 格式非法
        """
        interval, target = self._merge_target(month)
        with self._write_guard():
            delta_files = tuple(self._delta_files_for(interval, month))
            delta_rows = self._count(delta_files) if delta_files else 0

            if not delta_files:
                return MergeReport(
                    month=month,
                    dry_run=dry_run,
                    target=target,
                    delta_files=(),
                    delta_rows=0,
                    merged_rows=self._count([target]) if target.is_file() else 0,
                )

            select_sql = _merge_select(
                interval,
                target if target.is_file() else None,
                delta_files,
            )

            if dry_run:
                with self._lock, self._guard(), self._merge_budget():
                    merged_rows = int(
                        self._query(f"SELECT count(*) FROM ({select_sql})")[0][0]
                    )
                return MergeReport(
                    month=month,
                    dry_run=True,
                    target=target,
                    delta_files=delta_files,
                    delta_rows=delta_rows,
                    merged_rows=merged_rows,
                )

            logger.info("合并行情 delta：%s → %s（%d 个文件）", month, target, len(delta_files))
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_name(target.name + _TMP_SUFFIX)
            if tmp.exists():
                tmp.unlink()

            columns = ", ".join(
                _DAILY_COLUMNS if interval is Interval.DAILY else _MINUTE_COLUMNS
            )
            try:
                with self._lock, self._guard(), self._merge_budget():
                    self._conn.execute(
                        f"CREATE OR REPLACE TEMP VIEW _merge_source AS {select_sql}"
                    )
                    self._conn.execute(
                        f"COPY (SELECT {columns} FROM _merge_source ORDER BY ts, symbol)"
                        f" TO '{_sql_path(tmp)}' (FORMAT PARQUET, COMPRESSION ZSTD)"
                    )
                if interval is Interval.MINUTE:
                    # 先持久化失效状态再发布月文件：标记失败就不动主布局；
                    # 标记成功但替换失败则保守回退到主布局。
                    _invalidate_minute_layout_year(self._root, month)
                os.replace(tmp, target)
            finally:
                if tmp.exists():
                    tmp.unlink()

            self._cleanup_legacy_delta(interval, month)

            return MergeReport(
                month=month,
                dry_run=False,
                target=target,
                delta_files=delta_files,
                delta_rows=delta_rows,
                merged_rows=self._count([target]),
            )

    def _delta_files_for(self, interval: Interval, month: str) -> list[Path]:
        """某个时间范围（月份或 ``d``）各日分区的生效增量文件。"""
        delta_root = self._delta_dir(interval)
        if not delta_root.is_dir():
            return []
        if month == "d":
            directories = sorted(path for path in delta_root.glob("date=*") if path.is_dir())
        else:
            year, mm = _parse_month(month)
            directories = sorted(
                path for path in delta_root.glob(f"date={year}-{mm}-*") if path.is_dir()
            )
        files: list[Path] = []
        for directory in directories:
            files.extend(self._delta_partition_files(directory))
        return files

    def _cleanup_legacy_delta(self, interval: Interval, month: str) -> None:
        """合并成功后清理已被规范文件取代的旧 UUID parts（不影响规范 delta 本身）。"""
        delta_root = self._delta_dir(interval)
        if not delta_root.is_dir():
            return
        if month == "d":
            directories = delta_root.glob("date=*")
        else:
            year, mm = _parse_month(month)
            directories = delta_root.glob(f"date={year}-{mm}-*")
        for directory in directories:
            if (directory / _DELTA_PART_NAME).is_file():
                self._cleanup_legacy_parts(directory)

    @contextmanager
    def _write_guard(self) -> Iterator[None]:
        """把增量写入与合并串行化（同进程多实例 + 跨进程）。"""
        with market_write_guard(self._root):
            yield

    # ------------------------------------------------------------------ 内部：路径

    @staticmethod
    def _layout(interval: Interval) -> str:
        """周期 → 目录名；没有布局的周期直接拒绝，不猜。"""
        try:
            return _LAYOUTS[interval]
        except KeyError as exc:
            raise ValueError(
                f"行情库只有 1m 与 d 两种周期，不支持 {interval.value}"
            ) from exc

    def _ts_major_dir(self, interval: Interval) -> Path:
        return self._root / self._layout(interval) / "ts_major"

    def _delta_dir(self, interval: Interval) -> Path:
        return self._root / self._layout(interval) / "_delta"

    def _files_between(
        self,
        interval: Interval,
        start: datetime,
        end: datetime,
    ) -> list[str]:
        """``[start, end)`` 覆盖到的月文件（只返回真实存在的），用于路径裁剪。"""
        if interval is Interval.DAILY:
            path = self._ts_major_dir(interval) / "data.parquet"
            return [str(path)] if path.is_file() else []

        base = self._ts_major_dir(interval)
        last = end - timedelta(microseconds=1) if end > start else start
        files: list[str] = []
        missing: list[str] = []
        year, month = start.year, start.month
        while (year, month) <= (last.year, last.month):
            key = f"{year:04d}-{month:02d}"
            path = base / f"year={year:04d}" / f"month={month:02d}" / "data.parquet"
            if path.is_file():
                files.append(str(path))
            else:
                missing.append(key)
            year, month = (year + 1, 1) if month == 12 else (year, month + 1)

        if missing:
            known = self._known_minute_months()
            absent = [key for key in missing if key in known]
            if absent:
                raise FileNotFoundError(
                    f"主布局 ts_major 缺少已知应存在的月份文件：{', '.join(absent)}"
                )
        return files

    def _symbol_files_between(
        self,
        mic: str,
        symbol: str,
        start: datetime,
        end: datetime,
    ) -> list[str]:
        """``symbol_year`` 分桶文件（仅当涉及年份 / 版本 / 覆盖全部有效时返回）。"""
        selection = self._symbol_layout_selection(mic, symbol, start, end)
        return selection[0] if selection is not None else []

    def _known_minute_months(self) -> set[str]:
        """已知应存在于主布局的月份：``_meta/month=*.json`` 与布局状态记录。"""
        known: set[str] = set()
        meta_dir = self._root / "_meta"
        if meta_dir.is_dir():
            for path in meta_dir.glob("month=*.json"):
                known.add(path.name[len("month=") : -len(".json")])
        state = load_symbol_layout_state(self._root)
        if state is not None:
            for entry in state["years"].values():
                if not isinstance(entry, dict):
                    continue
                months = entry.get("months")
                if isinstance(months, list):
                    known.update(month for month in months if isinstance(month, str))
        return known

    def _merge_target(self, month: str) -> tuple[Interval, Path]:
        """``month`` → (周期, 目标文件)。"""
        if month == "d":
            return (
                Interval.DAILY,
                self._ts_major_dir(Interval.DAILY) / "data.parquet",
            )

        year, mm = _parse_month(month)
        target = (
            self._ts_major_dir(Interval.MINUTE)
            / f"year={year}"
            / f"month={mm}"
            / "data.parquet"
        )
        return Interval.MINUTE, target

    # ------------------------------------------------------------------ 内部：写盘

    def _daily_overview(self) -> BarOverview | None:
        """日线的 ``month="d"`` 概览：用 Parquet 元数据算行数与时间范围。"""
        path = self._ts_major_dir(Interval.DAILY) / "data.parquet"
        if not path.is_file():
            return None

        row = self._query(
            "SELECT sum(row_group_num_rows), min(stats_min), max(stats_max)"
            " FROM parquet_metadata(?) WHERE path_in_schema = 'ts'",
            [str(path)],
        )[0]
        rows, first, last = row
        if rows and first and last:
            return BarOverview(
                month="d",
                rows=int(rows),
                first_ts=_parse_meta_ts(first),
                last_ts=_parse_meta_ts(last),
            )

        # 统计值缺失（旧文件 / 写盘时禁用了统计）时退回实扫，宁可慢也不返回错数
        fallback = self._query(
            "SELECT count(*), min(ts), max(ts) FROM read_parquet(?)", [[str(path)]]
        )[0]
        if not fallback[0]:
            return None
        return BarOverview(
            month="d",
            rows=int(fallback[0]),
            first_ts=_parse_meta_ts(fallback[1]),
            last_ts=_parse_meta_ts(fallback[2]),
        )

    # ------------------------------------------------------------------ 内部：查询

    def _query(self, sql: str, params: Sequence[Any] = ()) -> list[tuple[Any, ...]]:
        """执行查询并返回全部行；超时由 ``conn.interrupt()`` 中断。"""
        with self._lock, self._guard():
            return self._conn.execute(sql, list(params)).fetchall()

    def _count(self, files: Sequence[Path]) -> int:
        if not files:
            return 0
        rows = self._query("SELECT count(*) FROM read_parquet(?)", [[str(p) for p in files]])
        return int(rows[0][0])

    @contextmanager
    def _merge_budget(self) -> Iterator[None]:
        """合并期间临时放宽资源上限。

        4000 万行的「去重 + 按 ``(ts, symbol)`` 重排」在查询用的 2 GB 上限下会 OOM
        （实测 2026-09 副本：`failed to allocate 16 MiB (1.8/1.8 GiB)`）。合并是运维动作、
        不并发，所以临时提到 ``merge_memory_limit``，并关掉插入顺序保持（输出由 COPY 的
        ``ORDER BY`` 决定，不依赖扫描顺序）。
        """
        self._conn.execute("SET preserve_insertion_order=false")
        self._conn.execute(f"SET memory_limit='{self._merge_memory_limit}'")
        try:
            yield
        finally:
            self._conn.execute(f"SET memory_limit='{self._memory_limit}'")
            self._conn.execute("SET preserve_insertion_order=true")

    @contextmanager
    def _guard(self) -> Iterator[None]:
        """查询超时保护：``timeout_s`` 秒后调 ``conn.interrupt()``。

        计时器在锁**内**启动，因此只会打断本次查询，不会误伤别的线程。
        """
        timer = threading.Timer(self._timeout_s, self._conn.interrupt)
        timer.start()
        try:
            yield
        except duckdb.InterruptException as exc:
            raise TimeoutError(
                f"DuckDB 查询超过 {self._timeout_s}s，已中断（缩小时间区间或提高 timeout_s）"
            ) from exc
        finally:
            timer.cancel()


# ---------------------------------------------------------------------------- 模块级工具


async def _load_instruments(session: AsyncSession) -> list[InstrumentRecord]:
    """读全表 ``instruments``，按 ``(mic, symbol)`` 排序。"""
    result = await session.execute(
        select(InstrumentRecord).order_by(InstrumentRecord.mic, InstrumentRecord.symbol)
    )
    return list(result.scalars().all())


def _delta_value_tiebreak(interval: Interval) -> str:
    """同源重复键的确定性择优顺序（与文件名 / 扫描顺序无关）。"""
    values = "open, high, low, close, volume, amount"
    if interval is Interval.DAILY:
        return values + ", bar_count"
    return values


def _merge_select(
    interval: Interval,
    base: Path | None,
    delta_files: Sequence[Path],
) -> str:
    """生成「delta 覆盖 base」的去重查询（不含 ORDER BY）。

    去重键是 ``(mic, symbol, ts)``；同一根 K 线同时出现在 base 与 delta 时取 delta
    （``_src`` 大的赢）。同源重复键按行情值做确定性择优，避免结果随文件顺序变化。
    这里把路径**内联**进 SQL：``CREATE VIEW ... AS`` 不接受参数绑定，而路径全部来自
    本模块自己的目录遍历（非用户输入），转义后内联是安全的。
    """
    columns = ", ".join(_DAILY_COLUMNS if interval is Interval.DAILY else _MINUTE_COLUMNS)
    tiebreak = _delta_value_tiebreak(interval)
    sources: list[str] = []
    if base is not None:
        sources.append(f"SELECT {columns}, 0 AS _src FROM {_parquet_list([base])}")
    for path in delta_files:
        sources.append(f"SELECT {columns}, 1 AS _src FROM {_parquet_list([path])}")

    union = " UNION ALL ".join(sources)
    return (
        f"SELECT {columns} FROM ("
        f"  SELECT {columns},"
        "    row_number() OVER ("
        f"      PARTITION BY mic, symbol, ts ORDER BY _src DESC, {tiebreak}"
        "    ) AS _rn"
        f"  FROM ({union})"
        ") WHERE _rn = 1"
    )


def _parquet_list(files: Sequence[Path]) -> str:
    """``read_parquet(['a', 'b'])``：显式给文件列表，不依赖目录 glob。"""
    if not files:
        raise ValueError("read_parquet 至少要有一个文件")
    return "read_parquet([" + ", ".join(f"'{_sql_path(path)}'" for path in files) + "])"


def _layout_state_path(market_root: Path) -> Path:
    return market_root / "_meta" / SYMBOL_LAYOUT_STATE_FILE


def load_symbol_layout_state(
    market_root: Path,
    *,
    strict: bool = False,
) -> dict[str, Any] | None:
    """读取 ``_meta/symbol_layout.json``。

    文件不存在返回 ``None``（旧库一律先走 ``ts_major``）。``strict=True`` 时把损坏 / 版本
    未知的状态视为错误，避免写入方覆盖无法识别的状态；读取查询用宽松模式回退主布局。
    """
    path = _layout_state_path(market_root)
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        if strict:
            raise ValueError(f"分桶布局状态无法读取：{path}（{exc}）") from exc
        return None
    if (
        not isinstance(payload, dict)
        or payload.get("state_version") != SYMBOL_LAYOUT_STATE_VERSION
        or not isinstance(payload.get("years"), dict)
    ):
        if strict:
            raise ValueError(f"分桶布局状态格式或版本无法识别：{path}")
        return None
    return payload


def save_symbol_layout_state(market_root: Path, state: dict[str, Any]) -> None:
    """原子写入 ``_meta/symbol_layout.json``（同目录临时文件 + ``os.replace``）。"""
    meta_dir = market_root / "_meta"
    meta_dir.mkdir(parents=True, exist_ok=True)
    path = _layout_state_path(market_root)
    tmp = path.with_name(path.name + ".tmp")
    payload = json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    try:
        with open(tmp, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def layout_year_main_version(state: dict[str, Any] | None, year: str) -> int:
    """某年份当前的主布局版本；没有记录（旧库 / 新库）时为 0。"""
    if state is None:
        return 0
    years = state.get("years")
    if not isinstance(years, dict):
        return 0
    entry = years.get(year)
    if not isinstance(entry, dict):
        return 0
    version = entry.get("main_version")
    return version if type(version) is int and version >= 0 else 0


def _invalidate_minute_layout_year(market_root: Path, month: str) -> None:
    """分钟线合并前持久化失效：递增年份主布局版本并清除 ``valid``。"""
    year, _ = _parse_month(month)
    state = load_symbol_layout_state(market_root, strict=True)
    if state is None:
        state = {"state_version": SYMBOL_LAYOUT_STATE_VERSION, "years": {}}
    years = state["years"]
    entry = years.get(year)
    if not isinstance(entry, dict):
        entry = {}
    entry["main_version"] = layout_year_main_version(state, year) + 1
    entry["status"] = "invalid"
    entry["invalidated_at"] = datetime.now(UTC).isoformat(timespec="seconds")
    years[year] = entry
    save_symbol_layout_state(market_root, state)


@contextmanager
def market_write_guard(market_root: Path) -> Iterator[None]:
    """行情库写入、合并与分桶布局重建共用的写锁（同进程 + 跨进程）。"""
    lock = _root_write_lock(market_root)
    with lock, _interprocess_lock(market_root):
        yield


def _root_write_lock(root: Path) -> threading.RLock:
    """同一进程内按行情库根目录复用一把可重入写锁。"""
    key = root.resolve()
    with _ROOT_WRITE_LOCKS_GUARD:
        lock = _ROOT_WRITE_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _ROOT_WRITE_LOCKS[key] = lock
        return lock


@contextmanager
def _interprocess_lock(root: Path) -> Iterator[None]:
    """跨进程写锁：锁文件放在系统临时目录，不污染行情库目录。"""
    digest = hashlib.sha256(str(root.resolve()).encode("utf-8")).hexdigest()
    lock_dir = Path(tempfile.gettempdir()) / "vnpy-market-locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_path = lock_dir / f"{digest}.lock"
    with open(lock_path, "a+b") as handle:
        if os.name == "nt":  # pragma: no cover - Windows 分支
            import msvcrt

            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)  # type: ignore[attr-defined]
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)  # type: ignore[attr-defined]
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _row_to_bar(
    row: Sequence[Any],
    symbol: str,
    exchange: Exchange,
    interval: Interval,
    *,
    moment: datetime | None = None,
) -> BarData:
    """``(ts, open, high, low, close, volume, amount)`` → :class:`BarData`。

    ``moment`` 用于横截面查询（那一行没有回读 ``ts``，时间是查询参数本身）。
    Parquet 里没有网关名与持仓量：前者不是行情的属性（数据来自文件而非网关），
    后者只对期货有意义，这里按空 / 0 返回。
    """
    if moment is None:
        ts, open_price, high_price, low_price, close_price, volume, amount = row
        moment = _parse_meta_ts(ts)
    else:
        open_price, high_price, low_price, close_price, volume, amount = row

    return BarData(
        gateway_name="",
        symbol=symbol,
        exchange=exchange,
        datetime=moment,
        interval=interval,
        volume=float(volume),
        turnover=float(amount),
        open_interest=0.0,
        open_price=float(open_price),
        high_price=float(high_price),
        low_price=float(low_price),
        close_price=float(close_price),
    )


def _to_record(bar: BarData) -> tuple[Any, ...]:
    """``BarData`` → delta 行的列值（顺序见 ``_MINUTE_COLUMNS`` / ``_DAILY_COLUMNS``）。

    ``volume`` 收敛成整数（股 / 份没有小数，Parquet 列是 BIGINT）；日线的
    ``bar_count``（当日 1m 根数）领域对象里没有，写 NULL——不知道就留空，不编。
    """
    return (
        bar.exchange.value,
        bar.symbol,
        _naive_utc(to_utc(bar.datetime)),
        float(bar.open_price),
        float(bar.high_price),
        float(bar.low_price),
        float(bar.close_price),
        int(bar.volume),
        float(bar.turnover),
    )


def _parse_month(month: str) -> tuple[str, str]:
    """``"YYYY-MM"`` → ``("YYYY", "MM")``；格式不对直接拒绝。"""
    year, separator, mm = month.partition("-")
    if (
        not separator
        or len(year) != 4
        or len(mm) != 2
        or not year.isdigit()
        or not mm.isdigit()
        or not 1 <= int(mm) <= 12
    ):
        raise ValueError(f"month 必须是 YYYY-MM 或 'd'：{month!r}")
    return year, mm


def _parse_meta_ts(value: Any) -> datetime:
    """把 Parquet / JSON 里的时间戳统一成 UTC aware。"""
    moment = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


def _naive_utc(value: datetime) -> datetime:
    """aware UTC → naive UTC（Parquet 的 ``ts`` 是 naive TIMESTAMP，比较必须同型）。"""
    return value.astimezone(UTC).replace(tzinfo=None)


def _sql_path(path: Path) -> str:
    """路径拼进 SQL 字面量前转义（COPY 的目标路径不支持参数绑定）。"""
    return path.as_posix().replace("'", "''")
