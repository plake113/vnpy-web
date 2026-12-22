"""行情库 v3 行批次归属、跨日提交与故障恢复测试（issue #68）。

覆盖：
- ``append_delta`` 写前拒绝缺失 / 非法归属、多标的 / 周期不符 / 类型非法；
- 批次归属随同键 upsert 更新、未涉及行保持旧归属，穿越 delta→月合并→
  ``symbol_year`` 重建仍不丢失；日线同理；
- 同价不同来源证据得到不同批次与摘要，旧账本保留；
- 跨日写入的三类故障注入：第二日发布失败、分区已发布但账本未提交、
  账本已提交但清理失败；恢复后无重复键、无丢失旧行、无虚假成功；
- 遗留未决事务在重启 / 重试 / 下一次合并前被幂等恢复；
- v2 缺归属列分区在读取时被拒绝。
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import duckdb
import pytest

from app.domain.enums import Exchange, Interval
from app.domain.market import (
    AdjustmentEvidenceType,
    AdjustmentMode,
    BarData,
    BarHistoryEvidence,
)
from app.services import market_store as market_store_module
from app.services.market_ledger import (
    IngestAttribution,
    MarketLedger,
)
from app.services.market_store import MarketStore
from tests.market_seed import (
    minute_row,
    write_daily_attributed,
    write_minute_month,
    write_month_meta,
)


def utc(day: int, minute: int = 0, *, month: int = 1) -> datetime:
    return datetime(2024, month, day, 1, minute, tzinfo=UTC)


def naive(day: int, minute: int = 0, *, month: int = 1) -> datetime:
    return datetime(2024, month, day, 1, minute)


def day_close_utc(day: int, *, month: int = 1) -> datetime:
    return datetime(2024, month, day, 7, 0, tzinfo=UTC)


def bar(
    day: int,
    minute: int,
    close: float,
    *,
    symbol: str = "600000",
    exchange: Exchange = Exchange.XSHG,
    interval: Interval = Interval.MINUTE,
    month: int = 1,
) -> BarData:
    moment = (
        day_close_utc(day, month=month)
        if interval is Interval.DAILY
        else utc(day, minute, month=month)
    )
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


def attribution(
    *,
    source: str = "TEST",
    entry_point: str = "test.store_attribution",
    mode: AdjustmentMode = AdjustmentMode.NONE,
    evidence_type: AdjustmentEvidenceType = AdjustmentEvidenceType.PROVIDER_PARAMETER,
    parameters: dict[str, Any] | None = None,
    source_label: str | None = None,
    request_start: datetime = datetime(2024, 1, 1, tzinfo=UTC),
    request_end: datetime | None = datetime(2024, 1, 10, tzinfo=UTC),
) -> IngestAttribution:
    return IngestAttribution(
        evidence=BarHistoryEvidence(
            source=source,
            source_label=source_label,
            adjustment_mode=mode,
            evidence_type=evidence_type,
            parameters=parameters if parameters is not None else {"adj": None},
        ),
        entry_point=entry_point,
        request_start=request_start,
        request_end=request_end,
    )


def delta_rows(root: Path, layout: str = "1m") -> list[tuple[Any, ...]]:
    files = sorted((root / layout / "_delta").rglob("*.parquet"))
    if not files:
        return []
    conn = duckdb.connect()
    try:
        return conn.execute(
            "SELECT mic, symbol, ts, close, ingest_batch_id"
            " FROM read_parquet(?) ORDER BY mic, symbol, ts",
            [[path.as_posix() for path in files]],
        ).fetchall()
    finally:
        conn.close()


def attributed(
    root: Path, instrument_key: str, interval: Interval, start: datetime, end: datetime
) -> list[tuple[datetime, float, str | None]]:
    store = MarketStore(root)
    try:
        return [
            (item.bar.datetime, item.bar.close_price, item.ingest_batch_id)
            for item in store.bars_with_attribution(instrument_key, interval, start, end)
        ]
    finally:
        store.close()


def _build_layout(root: Path, stage: Path) -> None:
    from scripts.build_symbol_layout import merge_year, stage_month

    months = sorted(
        f"{path.parent.parent.name.split('=', 1)[1]}-{path.parent.name.split('=', 1)[1]}"
        for path in (root / "1m" / "ts_major").glob("year=*/month=*/data.parquet")
    )
    for month in months:
        stage_month((str(root), str(stage), month, 2))
    for year in sorted({month.split("-")[0] for month in months}):
        merge_year((str(root), str(stage), year, 2))


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return tmp_path / "market"


# ------------------------------------------------------------------ 拒绝写入


@pytest.mark.parametrize(
    ("attribution_override", "rows_factory", "expected"),
    [
        (None, lambda: [bar(2, 31, 10.0)], "IngestAttribution"),
        (
            lambda: attribution(
                mode=AdjustmentMode.ADJUSTED,
                parameters={"adj": "qfq"},
            ),
            lambda: [bar(2, 31, 10.0)],
            "已复权",
        ),
        (
            lambda: attribution(
                evidence_type=AdjustmentEvidenceType.OPERATOR_ASSERTION,
                source_label=None,
                parameters={"declaration": "none"},
            ),
            lambda: [bar(2, 31, 10.0)],
            "来源标签",
        ),
        (
            lambda: attribution(source=""),
            lambda: [bar(2, 31, 10.0)],
            "source",
        ),
        (
            lambda: attribution(
                request_start=datetime(2024, 1, 5, tzinfo=UTC),
                request_end=datetime(2024, 1, 1, tzinfo=UTC),
            ),
            lambda: [bar(2, 31, 10.0)],
            "start < end",
        ),
        (
            lambda: attribution(entry_point="   "),
            lambda: [bar(2, 31, 10.0)],
            "entry_point",
        ),
        (
            lambda: attribution(),
            lambda: [bar(2, 31, 10.0), bar(2, 31, 10.0, symbol="600001")],
            "同一标的",
        ),
        (
            lambda: attribution(),
            lambda: [bar(2, 31, 10.0, interval=Interval.DAILY)],
            "不符",
        ),
        (
            lambda: attribution(),
            lambda: ["not-a-bar"],
            "BarData",
        ),
    ],
)
def test_append_delta_rejects_invalid_input_before_writing(
    root: Path,
    attribution_override: Any,
    rows_factory: Any,
    expected: str,
) -> None:
    store = MarketStore(root)
    try:
        invalid_attribution = (
            attribution_override() if callable(attribution_override) else attribution_override
        )
        with pytest.raises(ValueError, match=expected):
            store.append_delta(
                rows_factory(),
                interval=Interval.MINUTE,
                attribution=invalid_attribution,  # type: ignore[arg-type]
            )
    finally:
        store.close()

    assert delta_rows(root) == []
    assert not (root / "_meta" / "ingest_ledger").exists()
    assert not (root / "_meta" / "ingest_txn").exists()


def test_append_delta_empty_batch_still_validates_attribution(root: Path) -> None:
    store = MarketStore(root)
    try:
        with pytest.raises(ValueError, match="已复权"):
            store.append_delta(
                [],
                interval=Interval.MINUTE,
                attribution=attribution(
                    mode=AdjustmentMode.ADJUSTED,
                    parameters={"adj": "qfq"},
                ),
            )
    finally:
        store.close()
    assert delta_rows(root) == []
    assert not (root / "_meta" / "ingest_ledger").exists()


def test_append_delta_rejects_naive_time_and_empty_valid_creates_no_batch(root: Path) -> None:
    store = MarketStore(root)
    try:
        bad = bar(2, 31, 10.0)
        bad.datetime = naive(2, 31)
        with pytest.raises(ValueError):
            store.append_delta([bad], interval=Interval.MINUTE, attribution=attribution())

        result = store.append_delta([], interval=Interval.MINUTE, attribution=attribution())
        assert result == 0
        assert result.batch_id is None
    finally:
        store.close()

    assert delta_rows(root) == []
    assert not (root / "_meta" / "ingest_ledger").exists()


# ------------------------------------------------------------------ 归属保持与同价异源


def test_batch_id_survives_delta_merge_and_symbol_year_rebuild(root: Path, tmp_path: Path) -> None:
    months = ("2024-01", "2024-02", "2024-03", "2024-04")
    for month in months:
        month_number = int(month.split("-")[1])
        if month_number == 1:
            rows = [
                minute_row("XSHG", "600000", naive(2, 29), 29.0, ingest_batch_id="ib-old-29"),
                minute_row("XSHG", "600000", naive(2, 30), 30.0, ingest_batch_id="ib-old-30"),
            ]
        else:
            rows = [
                minute_row(
                    "XSHG",
                    "600000",
                    naive(2, 31, month=month_number),
                    10.0 + month_number,
                    ingest_batch_id=f"ib-{month}",
                )
            ]
        write_minute_month(root, month, rows)
        write_month_meta(
            root,
            month,
            rows=len(rows),
            first_ts=min(row[2] for row in rows),
            last_ts=max(row[2] for row in rows),
        )

    store = MarketStore(root)
    try:
        new_batch = store.append_delta(
            [bar(2, 30, 99.0), bar(2, 31, 100.0)],
            interval=Interval.MINUTE,
            attribution=attribution(source="XT", parameters={"dividend_type": "none"}),
        )
        assert new_batch.batch_id is not None
        store.merge("2024-01")
    finally:
        store.close()

    # 合并后：同键旧行归属被新批次替换，未涉及的 01:29 仍是旧批次。
    merged = attributed(
        root,
        "600000.XSHG",
        Interval.MINUTE,
        datetime(2024, 1, 1, tzinfo=UTC),
        datetime(2024, 1, 3, tzinfo=UTC),
    )
    assert [(moment, close, batch_id) for moment, close, batch_id in merged] == [
        (naive(2, 29).replace(tzinfo=UTC), 29.0, "ib-old-29"),
        (naive(2, 30).replace(tzinfo=UTC), 99.0, new_batch.batch_id),
        (naive(2, 31).replace(tzinfo=UTC), 100.0, new_batch.batch_id),
    ]

    _build_layout(root, tmp_path / "stage")
    # 长跨度查询现在应走 symbol_year，仍携带逐行批次归属。
    stream: list[list[str]] = []
    fresh = MarketStore(root)
    try:
        original_query = fresh._query

        def spy(sql: str, params: tuple | list = ()) -> list[tuple]:
            if params and isinstance(params[0], list):
                stream.append(list(params[0]))
            return original_query(sql, params)

        fresh._query = spy  # type: ignore[method-assign]
        items = fresh.bars_with_attribution(
            "600000.XSHG",
            Interval.MINUTE,
            datetime(2024, 1, 1, tzinfo=UTC),
            datetime(2024, 5, 1, tzinfo=UTC),
        )
    finally:
        fresh.close()
    assert stream and all("symbol_year" in Path(path).parts for path in stream[-1])
    assert [(item.bar.datetime, item.bar.close_price, item.ingest_batch_id) for item in items] == [
        (naive(2, 29).replace(tzinfo=UTC), 29.0, "ib-old-29"),
        (naive(2, 30).replace(tzinfo=UTC), 99.0, new_batch.batch_id),
        (naive(2, 31).replace(tzinfo=UTC), 100.0, new_batch.batch_id),
        (naive(2, 31, month=2).replace(tzinfo=UTC), 12.0, "ib-2024-02"),
        (naive(2, 31, month=3).replace(tzinfo=UTC), 13.0, "ib-2024-03"),
        (naive(2, 31, month=4).replace(tzinfo=UTC), 14.0, "ib-2024-04"),
    ]

    # 分桶文件自身也必须带 ingest_batch_id 列且保留旧归属。
    bucket = root / "1m" / "symbol_year" / "year=2024" / "bucket=60" / "data.parquet"
    conn = duckdb.connect()
    try:
        rows = conn.execute(
            f"SELECT ingest_batch_id FROM read_parquet('{bucket.as_posix()}')"
        ).fetchall()
    finally:
        conn.close()
    assert len(rows) == 6
    assert {row[0] for row in rows} == {
        "ib-old-29",
        new_batch.batch_id,
        "ib-2024-02",
        "ib-2024-03",
        "ib-2024-04",
    }


def test_daily_delta_merge_preserves_attribution_columns(root: Path) -> None:
    write_daily_attributed(
        root,
        [
            ("XSHG", "600000", datetime(2024, 1, 2, 7, 0), 10.0, 10.1, 9.9, 10.05, 300, 3000.0, 3),
            ("XSHG", "600000", datetime(2024, 1, 3, 7, 0), 10.1, 10.2, 10.0, 10.15, 310, 3100.0, 3),
        ],
        source="XT",
        parameters={"dividend_type": "none"},
    )
    store = MarketStore(root)
    try:
        seeded = attributed(
            root,
            "600000.XSHG",
            Interval.DAILY,
            datetime(2024, 1, 1, tzinfo=UTC),
            datetime(2024, 1, 5, tzinfo=UTC),
        )
        old_batch = seeded[0][2]
        assert old_batch is not None and seeded[1][2] == old_batch

        new_batch = store.append_delta(
            [bar(2, 0, 99.0, interval=Interval.DAILY), bar(4, 0, 100.0, interval=Interval.DAILY)],
            interval=Interval.DAILY,
            attribution=attribution(
                source="TUSHARE",
                parameters={"api": "pro_bar", "freq": "D", "adj": None},
            ),
        )
        assert new_batch.batch_id is not None
        store.merge("d")
    finally:
        store.close()

    result = attributed(
        root,
        "600000.XSHG",
        Interval.DAILY,
        datetime(2024, 1, 1, tzinfo=UTC),
        datetime(2024, 1, 6, tzinfo=UTC),
    )
    assert [(moment, close, batch_id) for moment, close, batch_id in result] == [
        (day_close_utc(2), 99.0, new_batch.batch_id),
        (day_close_utc(3), 10.15, old_batch),
        (day_close_utc(4), 100.0, new_batch.batch_id),
    ]


def test_same_price_different_source_rebinds_row_and_keeps_old_ledger(root: Path) -> None:
    store = MarketStore(root)
    try:
        first = store.append_delta(
            [bar(2, 31, 10.0), bar(2, 32, 10.0)],
            interval=Interval.MINUTE,
            attribution=attribution(
                source="XT",
                parameters={
                    "api": "get_local_data",
                    "period": "1m",
                    "dividend_type": "none",
                    "fill_data": False,
                },
            ),
        )
        second = store.append_delta(
            # 与第一条完全相同 OHLCVA，只是来源 / 证据不同
            [bar(2, 31, 10.0)],
            interval=Interval.MINUTE,
            attribution=attribution(
                source="TUSHARE",
                parameters={"api": "pro_bar", "freq": "1min", "adj": None},
            ),
        )
        assert first.batch_id is not None and second.batch_id is not None
        assert first.batch_id != second.batch_id

        records_before = MarketLedger(root).lookup([first.batch_id, second.batch_id])
        assert records_before[first.batch_id].source == "XT"
        assert records_before[second.batch_id].source == "TUSHARE"
        assert (
            records_before[first.batch_id].evidence_digest
            != records_before[second.batch_id].evidence_digest
        )
        assert (
            records_before[first.batch_id].content_digest
            != records_before[second.batch_id].content_digest
        )
        first_payload = records_before[first.batch_id].to_payload()

        assert delta_rows(root) == [
            ("XSHG", "600000", naive(2, 31), 10.0, second.batch_id),
            ("XSHG", "600000", naive(2, 32), 10.0, first.batch_id),
        ]

        store.merge("2024-01")
    finally:
        store.close()

    merged = attributed(
        root,
        "600000.XSHG",
        Interval.MINUTE,
        datetime(2024, 1, 2, tzinfo=UTC),
        datetime(2024, 1, 3, tzinfo=UTC),
    )
    assert [(close, batch_id) for _moment, close, batch_id in merged] == [
        (10.0, second.batch_id),
        (10.0, first.batch_id),
    ]
    ledger = MarketLedger(root)
    records = ledger.lookup([first.batch_id, second.batch_id])
    assert records[first.batch_id].to_payload() == first_payload
    assert records[second.batch_id].source == "TUSHARE"
    # 旧批次仍可查，未因同键重导被删除或改写。
    assert first.batch_id in records and second.batch_id in records


def test_v2_partition_without_attribution_column_is_rejected_on_read(root: Path) -> None:
    dest = root / "1m" / "ts_major" / "year=2024" / "month=01" / "data.parquet"
    dest.parent.mkdir(parents=True, exist_ok=True)
    conn = duckdb.connect()
    try:
        conn.execute(
            "COPY (SELECT 'XSHG' AS mic, '600000' AS symbol,"
            " TIMESTAMP '2024-01-02 01:31:00' AS ts, 10.0 AS open, 10.0 AS high,"
            " 10.0 AS low, 10.0 AS close, 7::BIGINT AS volume, 70.0 AS amount)"
            f" TO '{dest.as_posix()}' (FORMAT PARQUET)"
        )
    finally:
        conn.close()

    store = MarketStore(root)
    try:
        with pytest.raises(ValueError, match="ingest_batch_id"):
            store.bars_with_attribution(
                "600000.XSHG",
                Interval.MINUTE,
                datetime(2024, 1, 1, tzinfo=UTC),
                datetime(2024, 1, 3, tzinfo=UTC),
            )
    finally:
        store.close()


# ------------------------------------------------------------------ 跨日故障注入


def _seed_two_days(root: Path) -> tuple[MarketStore, str, str, dict[str, bytes]]:
    """两个 UTC 日各写入旧批次，每天保留 01:29（不被新批次触及）与 01:30。"""
    store = MarketStore(root)
    first = store.append_delta(
        [bar(2, 29, 29.0), bar(2, 30, 30.0)],
        interval=Interval.MINUTE,
        attribution=attribution(source="OLD-XT", entry_point="old"),
    )
    second = store.append_delta(
        [bar(3, 29, 29.0), bar(3, 30, 30.0)],
        interval=Interval.MINUTE,
        attribution=attribution(source="OLD-XT", entry_point="old"),
    )
    assert first.batch_id and second.batch_id
    parts = sorted((root / "1m" / "_delta").rglob("data.parquet"))
    return (
        store,
        first.batch_id,
        second.batch_id,
        {path.parent.name: path.read_bytes() for path in parts},
    )


def _old_rows(root: Path) -> list[tuple[Any, ...]]:
    return delta_rows(root)


def _new_cross_day_rows() -> list[BarData]:
    return [
        bar(2, 30, 99.0),
        bar(2, 31, 100.0),
        bar(3, 30, 199.0),
        bar(3, 31, 200.0),
    ]


def test_cross_day_second_publish_failure_rolls_back_both_days_and_retries_new_batch(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, first_batch, second_batch, before = _seed_two_days(root)
    failed_ids: list[str] = []
    original_make_batch_id = market_store_module.make_batch_id

    def capture_batch_id() -> str:
        batch_id = original_make_batch_id()
        failed_ids.append(batch_id)
        return batch_id

    monkeypatch.setattr(market_store_module, "make_batch_id", capture_batch_id)
    original_replace = market_store_module.os.replace

    def failing_replace(source: object, destination: object) -> None:
        if "date=2024-01-03" in str(destination) and str(destination).endswith("data.parquet"):
            raise OSError("模拟第二日分区替换失败")
        original_replace(source, destination)

    try:
        with monkeypatch.context() as patch:
            patch.setattr(market_store_module.os, "replace", failing_replace)
            with pytest.raises(OSError, match="模拟第二日分区替换失败"):
                store.append_delta(
                    _new_cross_day_rows(),
                    interval=Interval.MINUTE,
                    attribution=attribution(source="NEW-XT", entry_point="new"),
                )

        # 失败后：两日旧分区逐字节恢复，无新行、无 pending/temp/backup，账本无失败批次。
        after_failure = sorted((root / "1m" / "_delta").rglob("data.parquet"))
        assert {path.parent.name: path.read_bytes() for path in after_failure} == before
        assert _old_rows(root) == [
            ("XSHG", "600000", naive(2, 29), 29.0, first_batch),
            ("XSHG", "600000", naive(2, 30), 30.0, first_batch),
            ("XSHG", "600000", naive(3, 29), 29.0, second_batch),
            ("XSHG", "600000", naive(3, 30), 30.0, second_batch),
        ]
        assert not list((root / "1m" / "_delta").rglob("*.tmp"))
        assert not (root / "_meta" / "ingest_txn").exists()
        failed_batch = failed_ids[-1]
        assert MarketLedger(root).lookup([failed_batch]) == {}

        # 重试使用新批次 ID，旧账本保留、未触及旧行保留旧归属。
        retried = store.append_delta(
            _new_cross_day_rows(),
            interval=Interval.MINUTE,
            attribution=attribution(source="NEW-XT", entry_point="new"),
        )
        assert retried.batch_id is not None
        assert retried.batch_id != failed_batch
        assert retried.batch_id in failed_ids
        assert MarketLedger(root).lookup([failed_batch]) == {}
        assert set(MarketLedger(root).lookup([first_batch, second_batch, retried.batch_id])) == {
            first_batch,
            second_batch,
            retried.batch_id,
        }
        assert delta_rows(root) == [
            ("XSHG", "600000", naive(2, 29), 29.0, first_batch),
            ("XSHG", "600000", naive(2, 30), 99.0, retried.batch_id),
            ("XSHG", "600000", naive(2, 31), 100.0, retried.batch_id),
            ("XSHG", "600000", naive(3, 29), 29.0, second_batch),
            ("XSHG", "600000", naive(3, 30), 199.0, retried.batch_id),
            ("XSHG", "600000", naive(3, 31), 200.0, retried.batch_id),
        ]

        store.merge("2024-01")
        merged = attributed(
            root,
            "600000.XSHG",
            Interval.MINUTE,
            datetime(2024, 1, 2, tzinfo=UTC),
            datetime(2024, 1, 4, tzinfo=UTC),
        )
        assert [(item[0], item[1], item[2]) for item in merged] == [
            (naive(2, 29).replace(tzinfo=UTC), 29.0, first_batch),
            (naive(2, 30).replace(tzinfo=UTC), 99.0, retried.batch_id),
            (naive(2, 31).replace(tzinfo=UTC), 100.0, retried.batch_id),
            (naive(3, 29).replace(tzinfo=UTC), 29.0, second_batch),
            (naive(3, 30).replace(tzinfo=UTC), 199.0, retried.batch_id),
            (naive(3, 31).replace(tzinfo=UTC), 200.0, retried.batch_id),
        ]
    finally:
        store.close()


def test_cross_day_ledger_commit_failure_rolls_back_published_partitions(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, first_batch, second_batch, before = _seed_two_days(root)
    generated: list[str] = []
    original_make_batch_id = market_store_module.make_batch_id

    def capture_batch_id() -> str:
        batch_id = original_make_batch_id()
        generated.append(batch_id)
        return batch_id

    monkeypatch.setattr(market_store_module, "make_batch_id", capture_batch_id)
    try:
        with monkeypatch.context() as patch:

            def failing_append(record: object) -> object:
                raise RuntimeError("模拟账本写入失败")

            patch.setattr(store._ledger, "append_committed", failing_append)
            with pytest.raises(RuntimeError, match="模拟账本写入失败"):
                store.append_delta(
                    _new_cross_day_rows(),
                    interval=Interval.MINUTE,
                    attribution=attribution(source="NEW-XT", entry_point="new"),
                )

        failed_batch = generated[-1]
        assert MarketLedger(root).lookup([failed_batch]) == {}
        after_failure = sorted((root / "1m" / "_delta").rglob("data.parquet"))
        assert {path.parent.name: path.read_bytes() for path in after_failure} == before
        assert _old_rows(root) == [
            ("XSHG", "600000", naive(2, 29), 29.0, first_batch),
            ("XSHG", "600000", naive(2, 30), 30.0, first_batch),
            ("XSHG", "600000", naive(3, 29), 29.0, second_batch),
            ("XSHG", "600000", naive(3, 30), 30.0, second_batch),
        ]
        assert not list((root / "1m" / "_delta").rglob("*.tmp"))
        assert not (root / "_meta" / "ingest_txn").exists()

        retried = store.append_delta(
            _new_cross_day_rows(),
            interval=Interval.MINUTE,
            attribution=attribution(source="NEW-XT", entry_point="new"),
        )
        assert retried.batch_id is not None and retried.batch_id != failed_batch
        assert MarketLedger(root).lookup([failed_batch]) == {}
        assert MarketLedger(root).lookup([retried.batch_id])[retried.batch_id].written_rows == 4
    finally:
        store.close()


@pytest.mark.parametrize("trigger", ["restart", "merge", "retry"])
def test_post_commit_cleanup_failure_preserves_committed_result(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    trigger: str,
) -> None:
    store, first_batch, second_batch, _before = _seed_two_days(root)
    original_clear = market_store_module.clear_pending_transaction
    calls = 0

    def flaky_clear(*args: Any, **kwargs: Any) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError("模拟提交后清理失败")
        original_clear(*args, **kwargs)

    monkeypatch.setattr(market_store_module, "clear_pending_transaction", flaky_clear)
    try:
        committed = store.append_delta(
            _new_cross_day_rows(),
            interval=Interval.MINUTE,
            attribution=attribution(source="NEW-XT", entry_point="new"),
        )
        assert committed.batch_id is not None
        # 提交成功返回，清理失败留下 pending（供下次恢复清理），但新分区与账本已生效。
        assert (root / "_meta" / "ingest_txn" / "pending.json").is_file()
        assert MarketLedger(root).lookup([committed.batch_id])[committed.batch_id].written_rows == 4

        if trigger == "restart":
            fresh = MarketStore(root)
            try:
                assert not (root / "_meta" / "ingest_txn").exists()
                restored = delta_rows(root)
            finally:
                fresh.close()
            assert restored == [
                ("XSHG", "600000", naive(2, 29), 29.0, first_batch),
                ("XSHG", "600000", naive(2, 30), 99.0, committed.batch_id),
                ("XSHG", "600000", naive(2, 31), 100.0, committed.batch_id),
                ("XSHG", "600000", naive(3, 29), 29.0, second_batch),
                ("XSHG", "600000", naive(3, 30), 199.0, committed.batch_id),
                ("XSHG", "600000", naive(3, 31), 200.0, committed.batch_id),
            ]
        elif trigger == "merge":
            report = store.merge("2024-01")
            assert report.merged_rows == 6
            assert not (root / "_meta" / "ingest_txn").exists()
            bars = attributed(
                root,
                "600000.XSHG",
                Interval.MINUTE,
                datetime(2024, 1, 2, tzinfo=UTC),
                datetime(2024, 1, 4, tzinfo=UTC),
            )
            assert [item[1] for item in bars] == [29.0, 99.0, 100.0, 29.0, 199.0, 200.0]
            assert [item[2] for item in bars] == [
                first_batch,
                committed.batch_id,
                committed.batch_id,
                second_batch,
                committed.batch_id,
                committed.batch_id,
            ]
        else:
            retried = store.append_delta(
                [bar(4, 30, 400.0)],
                interval=Interval.MINUTE,
                attribution=attribution(source="NEW-XT", entry_point="new"),
            )
            assert retried.batch_id is not None
            assert retried.batch_id != committed.batch_id
            rows = delta_rows(root)
            # 已提交批次的行保持 committed，不被恢复流程回滚；新批次只写自己那行。
            assert ("XSHG", "600000", naive(2, 30), 99.0, committed.batch_id) in rows
            assert ("XSHG", "600000", naive(3, 31), 200.0, committed.batch_id) in rows
            assert ("XSHG", "600000", naive(4, 30), 400.0, retried.batch_id) in rows
            assert MarketLedger(root).lookup([committed.batch_id, retried.batch_id])

        assert not (root / "_meta" / "ingest_txn").exists()
        assert not list((root / "1m" / "_delta").rglob("*.tmp"))
    finally:
        store.close()


def test_uncommitted_pending_left_on_disk_is_recovered_before_restart_and_retry(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, first_batch, second_batch, before = _seed_two_days(root)
    original_recover = market_store_module.recover_pending_transaction
    recover_calls = 0
    generated: list[str] = []
    original_make_batch_id = market_store_module.make_batch_id

    def capture_batch_id() -> str:
        batch_id = original_make_batch_id()
        generated.append(batch_id)
        return batch_id

    def failing_second_recovery(market_root: object) -> str | None:
        nonlocal recover_calls
        recover_calls += 1
        if recover_calls == 2:
            raise RuntimeError("模拟故障后即时恢复也中断")
        return original_recover(market_root)  # type: ignore[arg-type]

    monkeypatch.setattr(market_store_module, "make_batch_id", capture_batch_id)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(
                market_store_module,
                "recover_pending_transaction",
                failing_second_recovery,
            )

            def failing_append(record: object) -> object:
                raise RuntimeError("模拟账本写入失败")

            patch.setattr(store._ledger, "append_committed", failing_append)
            with pytest.raises(RuntimeError, match="模拟故障后即时恢复也中断"):
                store.append_delta(
                    _new_cross_day_rows(),
                    interval=Interval.MINUTE,
                    attribution=attribution(source="NEW-XT", entry_point="new"),
                )

        failed_batch = generated[-1]
        # 故障留下 pending + 已发布的新分区 + 旧备份；仅从文件看还不能判定成功。
        assert (root / "_meta" / "ingest_txn" / "pending.json").is_file()
        assert any(row[2] == naive(2, 31) for row in _old_rows(root)), (
            "注入场景应已把新分区发布出去"
        )

        # 新实例启动（或下一次合并 / 重试入口）先恢复：未提交 → 还原旧分区。
        fresh = MarketStore(root)
        try:
            assert not (root / "_meta" / "ingest_txn").exists()
            assert MarketLedger(root).lookup([failed_batch]) == {}
            restored = delta_rows(root)
            assert restored == [
                ("XSHG", "600000", naive(2, 29), 29.0, first_batch),
                ("XSHG", "600000", naive(2, 30), 30.0, first_batch),
                ("XSHG", "600000", naive(3, 29), 29.0, second_batch),
                ("XSHG", "600000", naive(3, 30), 30.0, second_batch),
            ]
            after_restore = sorted((root / "1m" / "_delta").rglob("data.parquet"))
            assert {path.parent.name: path.read_bytes() for path in after_restore} == before

            retried = fresh.append_delta(
                _new_cross_day_rows(),
                interval=Interval.MINUTE,
                attribution=attribution(source="NEW-XT", entry_point="new"),
            )
            assert retried.batch_id is not None and retried.batch_id != failed_batch
            assert MarketLedger(root).lookup([failed_batch]) == {}
            assert MarketLedger(root).lookup([retried.batch_id])[retried.batch_id].written_rows == 4
        finally:
            fresh.close()
    finally:
        store.close()
