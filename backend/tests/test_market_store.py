"""行情库（``MarketStore``，Parquet + DuckDB）读写测试。

数据集在 ``tmp_path`` 里现造（2 个标的 × 2 天 × 3 根），不依赖 ``D:/data/market``、
也不依赖 PostgreSQL；主数据缓存用测试的 SQLite 内存库验证。

覆盖：``bars``（区间 / limit / 日线）、``cross_section``、``overview``（读 ``_meta``）、
``append_delta`` 的分区按 key upsert、``merge``（dry-run 与真实合并）。
"""

from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import duckdb
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.enums import Exchange, Interval
from app.domain.market import BarData
from app.services import market_store as market_store_module
from app.services.market_store import MarketStore
from tests.market_seed import (
    minute_row,
    write_daily,
    write_minute_month,
    write_month_meta,
)

#: 微型数据集的标的：(MIC, symbol)。
MICRO = (("XSHG", "600000"), ("XSHE", "000001"))

#: 一天里的三个分钟收盘点（09:31 / 09:32 / 09:33 上海 = 01:31..01:33 UTC）。
MINUTES = (31, 32, 33)


def moment(day: int, minute: int = 0) -> datetime:
    """naive UTC 墙钟时间（Parquet 的 ``ts`` 就是这个口径）。"""
    return datetime(2024, 1, day, 1, minute)


def utc(day: int, minute: int = 0) -> datetime:
    """aware UTC 时间（查询参数的口径）。"""
    return datetime(2024, 1, day, 1, minute, tzinfo=UTC)


def midnight(day: int) -> datetime:
    """UTC 日界（只当作查询边界用）。"""
    return datetime(2024, 1, day, tzinfo=UTC)


def day_close(day: int) -> datetime:
    """v2 日线 ``ts``：交易日 15:00 上海 = 07:00 UTC（naive 墙钟）。"""
    return datetime(2024, 1, day, 7, 0)


def day_close_utc(day: int) -> datetime:
    """同一收盘时刻的 aware UTC 表示（查询参数 / 返回值口径）。"""
    return datetime(2024, 1, day, 7, 0, tzinfo=UTC)


@pytest.fixture
def store(market_root: Path) -> Iterator[MarketStore]:
    """往 tmp 行情库写 2 × 2 × 3 的分钟线 + 两条日线，返回连上它的 store。"""
    rows = [
        minute_row(mic, symbol, moment(day, minute), 10.0 + minute / 100, volume=minute)
        for mic, symbol in MICRO
        for day in (2, 3)
        for minute in MINUTES
    ]
    write_minute_month(market_root, "2024-01", rows)
    write_daily(
        market_root,
        [
            ("XSHG", "600000", day_close(2), 10.0, 10.1, 9.9, 10.05, 300, 3000.0, 3),
            ("XSHG", "600000", day_close(3), 10.1, 10.2, 10.0, 10.15, 310, 3100.0, 3),
        ],
    )
    write_month_meta(
        market_root,
        "2024-01",
        rows=len(rows),
        first_ts=moment(2, 31),
        last_ts=moment(3, 33),
        size_bytes=1024,
    )

    instance = MarketStore(market_root)
    try:
        yield instance
    finally:
        instance.close()


def delta_bars() -> list[BarData]:
    """两根待合并的 K 线：01:31 覆盖已有值，01:34 是新增。"""
    return [
        _bar(31, 99.0),
        _bar(34, 100.0),
    ]


def _bar(
    minute: int,
    close: float,
    *,
    symbol: str = "600000",
    exchange: Exchange = Exchange.XSHG,
    interval: Interval = Interval.MINUTE,
    day: int = 2,
) -> BarData:
    moment = day_close_utc(day) if interval is Interval.DAILY else utc(day, minute)
    return BarData(
        gateway_name="",
        symbol=symbol,
        exchange=exchange,
        datetime=moment,
        interval=interval,
        open_price=close,
        high_price=close,
        low_price=close,
        close_price=close,
        volume=7,
        turnover=70.0,
    )


def month_target(market_root: Path) -> Path:
    return market_root / "1m" / "ts_major" / "year=2024" / "month=01" / "data.parquet"


def delta_parts(market_root: Path, layout: str = "1m") -> list[Path]:
    return sorted((market_root / layout / "_delta").rglob("*.parquet"))


def read_delta_rows(market_root: Path, layout: str = "1m") -> list[tuple]:
    """直接读 delta 区的 ``(mic, symbol, ts, close)``，验证合并前的增量内容。"""
    files = delta_parts(market_root, layout)
    if not files:
        return []
    conn = duckdb.connect()
    try:
        return conn.execute(
            "SELECT mic, symbol, ts, close FROM read_parquet(?) ORDER BY mic, symbol, ts",
            [[path.as_posix() for path in files]],
        ).fetchall()
    finally:
        conn.close()


# ---------------------------------------------------------------------------- bars


def test_bars_returns_utc_series(store: MarketStore) -> None:
    bars = store.bars("600000.XSHG", Interval.MINUTE, utc(2), utc(4))

    assert len(bars) == len(MINUTES) * 2
    assert [round(bar.close_price, 3) for bar in bars[:3]] == [10.31, 10.32, 10.33]
    first = bars[0]
    assert first.instrument_key == "600000.XSHG"
    assert first.symbol == "600000"
    assert first.exchange is Exchange.XSHG
    assert first.interval is Interval.MINUTE
    assert first.datetime == utc(2, 31)
    assert first.datetime.tzinfo is UTC
    # 行情库没有网关名与持仓量
    assert first.gateway_name == ""
    assert first.open_interest == 0.0


def test_bars_range_is_half_open(store: MarketStore) -> None:
    """``[start, end)``：结束时间那一根不算，区间不重不漏。"""
    bars = store.bars("600000.XSHG", Interval.MINUTE, utc(2, 31), utc(2, 32))

    assert [bar.datetime for bar in bars] == [utc(2, 31)]
    assert store.bars("600000.XSHG", Interval.MINUTE, utc(5), utc(4)) == []


def test_bars_limit_keeps_ascending_order(store: MarketStore) -> None:
    bars = store.bars("600000.XSHG", Interval.MINUTE, utc(2), utc(4), limit=2)

    assert [bar.datetime for bar in bars] == [utc(2, 31), utc(2, 32)]


def test_bars_daily_reads_single_file(store: MarketStore) -> None:
    bars = store.bars("600000.XSHG", Interval.DAILY, midnight(1), midnight(5))

    assert [bar.datetime for bar in bars] == [day_close_utc(2), day_close_utc(3)]
    assert [bar.interval for bar in bars] == [Interval.DAILY, Interval.DAILY]
    assert bars[1].close_price == 10.15
    assert bars[1].turnover == 3100.0


def test_bars_unknown_symbol_is_empty(store: MarketStore) -> None:
    """行情库不 JOIN 主数据：没有数据就是空列表，不是错误。"""
    assert store.bars("999999.XSHG", Interval.MINUTE, utc(1), utc(5)) == []


def test_bars_rejects_malformed_instrument_key(store: MarketStore) -> None:
    with pytest.raises(ValueError, match="instrument_key"):
        store.bars("600000", Interval.MINUTE, utc(1), utc(5))


def test_bars_rejects_naive_datetime(store: MarketStore) -> None:
    with pytest.raises(ValueError, match="aware"):
        store.bars("600000.XSHG", Interval.MINUTE, moment(2), utc(4))


def test_bars_rejects_interval_without_layout(store: MarketStore) -> None:
    with pytest.raises(ValueError, match="1m 与 d"):
        store.bars("600000.XSHG", Interval.HOUR, utc(1), utc(5))


# ---------------------------------------------------------------------------- cross_section


def test_cross_section_spans_exchanges(store: MarketStore) -> None:
    bars = store.cross_section(utc(2, 31))

    assert [bar.instrument_key for bar in bars] == ["000001.XSHE", "600000.XSHG"]
    assert all(bar.datetime == utc(2, 31) for bar in bars)
    assert all(bar.interval is Interval.MINUTE for bar in bars)


def test_cross_section_limit(store: MarketStore) -> None:
    assert len(store.cross_section(utc(2, 31), limit=1)) == 1


def test_cross_section_off_grid_is_empty(store: MarketStore) -> None:
    """没有那一分钟的数据：返回空列表（不返回邻近的分钟）。"""
    assert store.cross_section(utc(2, 34)) == []


def test_cross_section_daily(store: MarketStore) -> None:
    bars = store.cross_section(day_close_utc(2), interval=Interval.DAILY)

    assert [bar.instrument_key for bar in bars] == ["600000.XSHG"]
    assert bars[0].interval is Interval.DAILY


# ---------------------------------------------------------------------------- overview


def test_overview_reads_meta(store: MarketStore) -> None:
    items = store.overview()

    months = [item for item in items if item.month != "d"]
    assert [item.month for item in months] == ["2024-01"]
    assert months[0].rows == len(MICRO) * 2 * len(MINUTES)
    assert months[0].first_ts == utc(2, 31)
    assert months[0].last_ts == utc(3, 33)

    daily = next(item for item in items if item.month == "d")
    assert daily.rows == 2
    assert daily.first_ts == day_close_utc(2)
    assert daily.last_ts == day_close_utc(3)


def test_overview_without_meta_or_daily(tmp_path: Path) -> None:
    empty = MarketStore(tmp_path / "empty")
    try:
        assert empty.overview() == []
    finally:
        empty.close()


# ---------------------------------------------------------------------------- delta


def test_append_delta_writes_day_partition(store: MarketStore, market_root: Path) -> None:
    assert store.append_delta(delta_bars(), interval=Interval.MINUTE) == 2

    parts = delta_parts(market_root)
    assert len(parts) == 1
    assert parts[0].parent.name == "date=2024-01-02"
    # 只写 delta，还看不到：ts_major 没有变化
    assert len(store.bars("600000.XSHG", Interval.MINUTE, utc(2), utc(4))) == 6


def test_append_delta_same_day_is_idempotent(store: MarketStore, market_root: Path) -> None:
    store.append_delta(delta_bars(), interval=Interval.MINUTE)
    store.append_delta(delta_bars(), interval=Interval.MINUTE)

    # 同一天重导：一个规范分区文件，按 (mic, symbol, ts) 去重，不重复累加
    assert len(delta_parts(market_root)) == 1
    assert len(read_delta_rows(market_root)) == 2


def test_append_delta_empty_is_noop(store: MarketStore, market_root: Path) -> None:
    assert store.append_delta([], interval=Interval.MINUTE) == 0
    assert delta_parts(market_root) == []


def test_append_delta_rejects_interval_mismatch(store: MarketStore) -> None:
    with pytest.raises(ValueError, match="不符"):
        store.append_delta(delta_bars(), interval=Interval.DAILY)


# ---------------------------------------------------------------------------- merge


def test_merge_dry_run_reports_without_writing(
    store: MarketStore,
    market_root: Path,
) -> None:
    store.append_delta(delta_bars(), interval=Interval.MINUTE)
    target = month_target(market_root)
    before = target.read_bytes()

    report = store.merge("2024-01", dry_run=True)

    assert report.dry_run is True
    assert report.target == target
    assert report.delta_rows == 2
    # 12 根已有（2 个标的 × 2 天 × 3 根）+ 1 根新增（01:31 被 delta 覆盖，不增行）
    assert report.merged_rows == 13
    assert target.read_bytes() == before
    assert len(delta_parts(market_root)) == 1


def test_merge_applies_delta_and_is_idempotent(
    store: MarketStore,
    market_root: Path,
) -> None:
    store.append_delta(delta_bars(), interval=Interval.MINUTE)

    report = store.merge("2024-01")

    assert report.dry_run is False
    assert report.merged_rows == 13
    target = month_target(market_root)
    assert not list(target.parent.glob("*.tmp")), "合并必须走 .tmp + os.replace，不留半成品"

    bars = store.bars("600000.XSHG", Interval.MINUTE, utc(2), utc(3))
    assert [round(bar.close_price, 2) for bar in bars] == [99.0, 10.32, 10.33, 100.0]

    # delta 保留（合并幂等），再跑一次结果不变
    assert store.merge("2024-01").merged_rows == 13


def test_merge_without_delta_does_not_create_target(
    store: MarketStore,
    market_root: Path,
) -> None:
    report = store.merge("2024-02")

    assert report.delta_files == ()
    assert report.merged_rows == 0
    assert report.dry_run is False
    assert not (market_root / "1m" / "ts_major" / "year=2024" / "month=02").exists()


def test_merge_daily_target(store: MarketStore, market_root: Path) -> None:
    daily_bar = _bar(31, 55.0)
    daily_bar.interval = Interval.DAILY
    daily_bar.datetime = day_close_utc(2)
    store.append_delta([daily_bar], interval=Interval.DAILY)

    report = store.merge("d")

    assert report.target == market_root / "d" / "ts_major" / "data.parquet"
    # 日线里 2024-01-02 已有一根，delta 覆盖它
    assert report.merged_rows == 2
    bars = store.bars("600000.XSHG", Interval.DAILY, midnight(1), midnight(5))
    assert [round(bar.close_price, 2) for bar in bars] == [55.0, 10.15]


def test_merge_rejects_bad_month(store: MarketStore) -> None:
    with pytest.raises(ValueError, match="YYYY-MM"):
        store.merge("2024-1")


# ---------------------------------------------------------------------------- delta upsert / 并发


def _write_legacy_part(dest: Path, rows: list[tuple[str, str, datetime, float]]) -> None:
    """写旧版 ``part-*.parquet``（``mic, symbol, ts, close``），用于兼容性测试。"""
    dest.parent.mkdir(parents=True, exist_ok=True)
    conn = duckdb.connect()
    try:
        conn.execute(
            "CREATE TEMP TABLE legacy (mic VARCHAR, symbol VARCHAR, ts TIMESTAMP,"
            " open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, volume BIGINT,"
            " amount DOUBLE)"
        )
        conn.executemany(
            "INSERT INTO legacy VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (mic, symbol, ts, close, close, close, close, 7, 70.0)
                for mic, symbol, ts, close in rows
            ],
        )
        conn.execute(
            f"COPY (SELECT * FROM legacy ORDER BY ts, symbol)"
            f" TO '{dest.as_posix()}' (FORMAT PARQUET)"
        )
    finally:
        conn.close()


def test_append_delta_keeps_other_symbols_until_merge(tmp_path: Path) -> None:
    """同日逐标的写入不能删掉其他标的尚未合并的增量（三标的用例）。"""
    root = tmp_path / "market"
    store = MarketStore(root)
    try:
        for symbol, close in (("600000", 10.0), ("600001", 11.0), ("600002", 12.0)):
            assert (
                store.append_delta([_bar(31, close, symbol=symbol)], interval=Interval.MINUTE)
                == 1
            )

        files = delta_parts(root)
        assert len(files) == 1
        assert read_delta_rows(root) == [
            ("XSHG", "600000", moment(2, 31), 10.0),
            ("XSHG", "600001", moment(2, 31), 11.0),
            ("XSHG", "600002", moment(2, 31), 12.0),
        ]

        store.merge("2024-01")
        bars = store.cross_section(utc(2, 31))
        assert [bar.instrument_key for bar in bars] == [
            "600000.XSHG",
            "600001.XSHG",
            "600002.XSHG",
        ]
    finally:
        store.close()


def test_append_delta_upserts_only_matching_keys(tmp_path: Path) -> None:
    """局部补采 / 同键修订只覆盖命中的键，其余分钟保留；重复合并不增行。"""
    root = tmp_path / "market"
    store = MarketStore(root)
    try:
        store.append_delta([_bar(31, 10.0), _bar(32, 11.0)], interval=Interval.MINUTE)
        store.append_delta([_bar(32, 99.0), _bar(33, 12.0)], interval=Interval.MINUTE)

        assert [
            (row[2], row[3]) for row in read_delta_rows(root)
        ] == [
            (moment(2, 31), 10.0),
            (moment(2, 32), 99.0),
            (moment(2, 33), 12.0),
        ]

        store.merge("2024-01")
        bars = store.bars("600000.XSHG", Interval.MINUTE, utc(2), utc(3))
        assert [bar.close_price for bar in bars] == [10.0, 99.0, 12.0]

        # 重复合并幂等，结果不变也不多行
        store.merge("2024-01")
        assert store.count_bars("600000.XSHG", Interval.MINUTE, utc(2), utc(3)) == 3
    finally:
        store.close()


def test_append_delta_same_batch_duplicate_last_wins(tmp_path: Path) -> None:
    root = tmp_path / "market"
    store = MarketStore(root)
    try:
        store.append_delta(
            [_bar(31, 10.0), _bar(32, 11.0), _bar(31, 20.0)],
            interval=Interval.MINUTE,
        )

        assert [
            (row[2], row[3]) for row in read_delta_rows(root)
        ] == [(moment(2, 31), 20.0), (moment(2, 32), 11.0)]
    finally:
        store.close()


def test_append_delta_keeps_same_symbol_across_mics(tmp_path: Path) -> None:
    root = tmp_path / "market"
    store = MarketStore(root)
    try:
        store.append_delta([_bar(31, 10.0, exchange=Exchange.XSHG)], interval=Interval.MINUTE)
        store.append_delta([_bar(31, 20.0, exchange=Exchange.XSHE)], interval=Interval.MINUTE)

        assert len(read_delta_rows(root)) == 2
        store.merge("2024-01")
        bars = store.cross_section(utc(2, 31))
        assert {bar.instrument_key for bar in bars} == {"600000.XSHG", "600000.XSHE"}
        assert {bar.close_price for bar in bars} == {10.0, 20.0}
    finally:
        store.close()


def test_append_delta_preserves_other_utc_days(tmp_path: Path) -> None:
    root = tmp_path / "market"
    store = MarketStore(root)
    try:
        store.append_delta([_bar(31, 10.0, day=2)], interval=Interval.MINUTE)
        store.append_delta([_bar(31, 11.0, day=3)], interval=Interval.MINUTE)

        assert [path.parent.name for path in delta_parts(root)] == [
            "date=2024-01-02",
            "date=2024-01-03",
        ]
        store.merge("2024-01")
        bars = store.bars("600000.XSHG", Interval.MINUTE, utc(2), utc(4))
        assert [(bar.datetime, bar.close_price) for bar in bars] == [
            (utc(2, 31), 10.0),
            (utc(3, 31), 11.0),
        ]
    finally:
        store.close()


def test_append_delta_daily_preserves_other_symbols_and_revisions(tmp_path: Path) -> None:
    root = tmp_path / "market"
    store = MarketStore(root)
    try:
        store.append_delta(
            [_bar(31, 10.0, symbol="600000", interval=Interval.DAILY)],
            interval=Interval.DAILY,
        )
        store.append_delta(
            [_bar(31, 20.0, symbol="600001", interval=Interval.DAILY)],
            interval=Interval.DAILY,
        )
        assert len(read_delta_rows(root, "d")) == 2

        store.append_delta(
            [_bar(31, 25.0, symbol="600001", interval=Interval.DAILY)],
            interval=Interval.DAILY,
        )
        assert [
            (row[1], row[3]) for row in read_delta_rows(root, "d")
        ] == [("600000", 10.0), ("600001", 25.0)]

        store.merge("d")
        bars = store.cross_section(day_close_utc(2), interval=Interval.DAILY)
        assert [(bar.symbol, bar.close_price) for bar in bars] == [
            ("600000", 10.0),
            ("600001", 25.0),
        ]
    finally:
        store.close()


def test_append_delta_replace_failure_keeps_previous_partition(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """原子替换失败：旧分区字节不变、不留临时文件，后续重试可正常覆盖。"""
    root = tmp_path / "market"
    store = MarketStore(root)
    try:
        store.append_delta([_bar(31, 10.0), _bar(32, 11.0)], interval=Interval.MINUTE)
        canonical = delta_parts(root)[0]
        before = canonical.read_bytes()

        def boom(src: object, dst: object) -> None:
            raise OSError("模拟写入中断")

        with monkeypatch.context() as patch:
            patch.setattr(market_store_module.os, "replace", boom)
            with pytest.raises(OSError, match="模拟写入中断"):
                store.append_delta([_bar(31, 99.0)], interval=Interval.MINUTE)

        assert canonical.read_bytes() == before
        assert not list((root / "1m" / "_delta").rglob("*.tmp"))

        store.append_delta([_bar(31, 99.0)], interval=Interval.MINUTE)
        assert [
            (row[2], row[3]) for row in read_delta_rows(root)
        ] == [(moment(2, 31), 99.0), (moment(2, 32), 11.0)]
    finally:
        store.close()


def test_append_delta_validation_failure_discards_temp(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "market"
    store = MarketStore(root)
    try:
        store.append_delta([_bar(31, 10.0)], interval=Interval.MINUTE)
        canonical = delta_parts(root)[0]
        before = canonical.read_bytes()

        def boom(self: MarketStore, *args: object, **kwargs: object) -> None:
            raise RuntimeError("校验失败")

        with monkeypatch.context() as patch:
            patch.setattr(MarketStore, "_verify_partition_file", boom)
            with pytest.raises(RuntimeError, match="校验失败"):
                store.append_delta([_bar(31, 99.0)], interval=Interval.MINUTE)

        assert canonical.read_bytes() == before
        assert not list((root / "1m" / "_delta").rglob("*.tmp"))
    finally:
        store.close()


def test_append_delta_migrates_legacy_parts(tmp_path: Path) -> None:
    """旧 UUID part 参与归并，替换规范文件后清理旧 part。"""
    root = tmp_path / "market"
    day_dir = root / "1m" / "_delta" / "date=2024-01-02"
    _write_legacy_part(
        day_dir / "part-old-a.parquet",
        [("XSHG", "600000", moment(2, 31), 10.0)],
    )
    _write_legacy_part(
        day_dir / "part-old-b.parquet",
        [("XSHG", "600001", moment(2, 31), 11.0)],
    )
    store = MarketStore(root)
    try:
        store.append_delta([_bar(32, 12.0)], interval=Interval.MINUTE)

        files = delta_parts(root)
        assert [path.name for path in files] == ["data.parquet"]
        rows = read_delta_rows(root)
        assert len(rows) == 3
        assert {(row[1], row[2]) for row in rows} == {
            ("600000", moment(2, 31)),
            ("600000", moment(2, 32)),
            ("600001", moment(2, 31)),
        }
        store.merge("2024-01")
        bars = store.bars("600000.XSHG", Interval.MINUTE, utc(2), utc(3))
        assert [(bar.datetime, bar.close_price) for bar in bars] == [
            (utc(2, 31), 10.0),
            (utc(2, 32), 12.0),
        ]
        assert store.cross_section(utc(2, 31))[1].symbol == "600001"
    finally:
        store.close()


def test_merge_legacy_parts_is_deterministic(tmp_path: Path) -> None:
    """旧库多 part 同键冲突时，结果不受文件名与扫描顺序影响。"""

    def build(name: str, first_file: str, second_file: str) -> list[tuple]:
        root = tmp_path / name
        day_dir = root / "1m" / "_delta" / "date=2024-01-02"
        old_rows = [("XSHG", "600000", moment(2, 31), 10.0)]
        new_rows = [
            ("XSHG", "600000", moment(2, 31), 99.0),
            ("XSHG", "600000", moment(2, 32), 11.0),
        ]
        _write_legacy_part(day_dir / first_file, old_rows)
        _write_legacy_part(day_dir / second_file, new_rows)
        store = MarketStore(root)
        try:
            store.merge("2024-01")
            bars = store.bars("600000.XSHG", Interval.MINUTE, utc(2), utc(3))
            return [(bar.datetime, bar.close_price) for bar in bars]
        finally:
            store.close()

    first = build("a", "part-aaa.parquet", "part-bbb.parquet")
    second = build("b", "part-000.parquet", "part-zzz.parquet")
    assert first == second
    assert first == [(utc(2, 31), 10.0), (utc(2, 32), 11.0)]


def test_interrupted_temp_file_is_ignored_and_replaced(tmp_path: Path) -> None:
    """上次中断残留的 ``*.tmp`` 不参与读取；下次写入清理后正常原子替换。"""
    root = tmp_path / "market"
    day_dir = root / "1m" / "_delta" / "date=2024-01-02"
    _write_legacy_part(
        day_dir / "data.parquet",
        [("XSHG", "600000", moment(2, 31), 10.0)],
    )
    tmp = day_dir / "data.parquet.tmp"
    tmp.write_bytes(b"interrupted")

    store = MarketStore(root)
    try:
        store.merge("2024-01")
        bars = store.bars("600000.XSHG", Interval.MINUTE, utc(2), utc(3))
        assert [(bar.datetime, bar.close_price) for bar in bars] == [(utc(2, 31), 10.0)]

        store.append_delta([_bar(32, 11.0)], interval=Interval.MINUTE)
        assert not tmp.exists()
        assert [
            (row[2], row[3]) for row in read_delta_rows(root)
        ] == [(moment(2, 31), 10.0), (moment(2, 32), 11.0)]
    finally:
        store.close()


def test_merge_ignores_legacy_parts_when_canonical_exists(tmp_path: Path) -> None:
    """规范文件与旧 part 并存（例如崩溃后残留）时，只有规范文件生效。"""
    root = tmp_path / "market"
    day_dir = root / "1m" / "_delta" / "date=2024-01-02"
    _write_legacy_part(
        day_dir / "part-stale.parquet",
        [("XSHG", "600000", moment(2, 31), 10.0)],
    )
    _write_legacy_part(
        day_dir / "data.parquet",
        [("XSHG", "600000", moment(2, 31), 99.0)],
    )
    store = MarketStore(root)
    try:
        report = store.merge("2024-01")
        assert report.delta_rows == 1
        bars = store.bars("600000.XSHG", Interval.MINUTE, utc(2), utc(3))
        assert [(bar.datetime, bar.close_price) for bar in bars] == [(utc(2, 31), 99.0)]
        assert not (day_dir / "part-stale.parquet").exists()
    finally:
        store.close()


def test_concurrent_appends_and_merge_do_not_lose_rows(tmp_path: Path) -> None:
    root = tmp_path / "market"

    def writer(minutes: tuple[int, ...]) -> None:
        store = MarketStore(root)
        try:
            for minute in minutes:
                store.append_delta([_bar(minute, float(minute))], interval=Interval.MINUTE)
        finally:
            store.close()

    def merger() -> None:
        store = MarketStore(root)
        try:
            for _ in range(12):
                store.merge("2024-01")
        finally:
            store.close()

    batches = [(31, 32, 33, 34), (36, 37, 38, 39), (41, 42, 43, 44), (46, 47, 48, 49)]
    with ThreadPoolExecutor(max_workers=5) as pool:
        futures = [pool.submit(writer, batch) for batch in batches]
        futures.append(pool.submit(merger))
        for future in futures:
            future.result()

    store = MarketStore(root)
    try:
        store.merge("2024-01")
        bars = store.bars("600000.XSHG", Interval.MINUTE, utc(2, 0), utc(2, 59))
        assert [bar.datetime for bar in bars] == [
            utc(2, minute) for minute in sorted(sum(batches, ()))
        ]
        assert store.count_bars("600000.XSHG", Interval.MINUTE, utc(2, 0), utc(2, 59)) == 16
    finally:
        store.close()


# ---------------------------------------------------------------------------- 主数据缓存


async def test_refresh_instruments_caches(
    market_root: Path,
    db_session: AsyncSession,
    instruments: dict[str, int],
) -> None:
    """主数据只在显式刷新时读一次 PG，之后走缓存（行情查询完全不碰它）。"""
    instance = MarketStore(market_root)
    try:
        assert instance.instruments() == []
        records = await instance.refresh_instruments(db_session)
        assert {record.symbol for record in records} >= {"rb2410", "IF2412"}
        assert instance.instruments() == records
    finally:
        instance.close()


def test_count_bars_and_offset(store: MarketStore) -> None:
    """分页下推：``count_bars`` 给精确 total，``offset`` 直接进查询。"""
    total = store.count_bars("600000.XSHG", Interval.MINUTE, utc(2), utc(4))
    assert total == 6  # 2 天 × 3 根

    page = store.bars("600000.XSHG", Interval.MINUTE, utc(2), utc(4), limit=2, offset=1)
    assert len(page) == 2
    # offset=1 时第一根应当是全天第二根（分钟 32 收盘）
    assert page[0].datetime == utc(2, 32)
    # 空区间与越界 offset 都返回空
    assert store.count_bars("600000.XSHG", Interval.MINUTE, utc(4), utc(4)) == 0
    assert store.bars("600000.XSHG", Interval.MINUTE, utc(2), utc(4), limit=10, offset=99) == []


# ---------------------------------------------------------------------------- 布局切换
#
# 长跨度（> 3 个月）走 ``symbol_year`` 分桶布局，短跨度走 ``ts_major``。
# 用「删掉 ts_major 后还能不能读到」来证明它真的读了分桶布局。


def _write_months(root: Path, months: tuple[str, ...]) -> list[datetime]:
    """往 ts_major 写几个月的单根 K 线（每月一根），返回各月的时间。"""
    moments: list[datetime] = []
    for month in months:
        month_number = int(month.split("-")[1])
        when = datetime(2024, month_number, 2, 1, 31)
        write_minute_month(root, month, [minute_row("XSHG", "600000", when, 10.0)])
        write_month_meta(root, month, rows=1, first_ts=when, last_ts=when)
        moments.append(when)
    return moments


def _write_bucket(root: Path, year: str, bucket: str) -> Path:
    """从 ts_major 汇总出一份分桶文件（与生产构建同构）。"""
    import duckdb

    src = (root / "1m" / "ts_major" / f"year={year}" / "month=*" / "data.parquet").as_posix()
    dest = root / "1m" / "symbol_year" / f"year={year}" / f"bucket={bucket}" / "data.parquet"
    dest.parent.mkdir(parents=True, exist_ok=True)
    conn = duckdb.connect()
    try:
        conn.execute(
            f"COPY (SELECT * FROM read_parquet('{src}') ORDER BY symbol, ts)"
            f" TO '{dest.as_posix()}' (FORMAT PARQUET)"
        )
    finally:
        conn.close()
    return dest


MONTHS_FOUR = ("2024-01", "2024-02", "2024-03", "2024-04")


def test_long_range_reads_symbol_layout(tmp_path: Path) -> None:
    root = tmp_path / "market"
    _write_months(root, MONTHS_FOUR)
    _write_bucket(root, "2024", "60")

    # 删掉 ts_major 的月文件：长跨度还能读到，说明走的是分桶布局
    for path in (root / "1m" / "ts_major").rglob("*.parquet"):
        path.unlink()

    store = MarketStore(root)
    try:
        bars = store.bars(
            "600000.XSHG",
            Interval.MINUTE,
            datetime(2024, 1, 1, tzinfo=UTC),
            datetime(2024, 5, 1, tzinfo=UTC),
        )
    finally:
        store.close()

    assert len(bars) == 4


def test_long_range_falls_back_when_symbol_layout_incomplete(tmp_path: Path) -> None:
    root = tmp_path / "market"
    _write_months(root, MONTHS_FOUR)
    # 没有分桶文件：不能静默返回空/半份，必须退回 ts_major

    store = MarketStore(root)
    try:
        bars = store.bars(
            "600000.XSHG",
            Interval.MINUTE,
            datetime(2024, 1, 1, tzinfo=UTC),
            datetime(2024, 5, 1, tzinfo=UTC),
        )
    finally:
        store.close()

    assert len(bars) == 4
