"""临时库 v2→v3 离线迁移、试点回测与回滚演练（issue #68）。

只在 ``tmp_path`` 临时目录操作，不触碰真实行情库：

1. 造一个跨标的 / 跨日 / 跨月、含未合并 delta 与旧分桶的 v2 源库，盘点后离线迁移到
   独立目标目录；源目录逐字节保持不变，目标旧行全部为 ``ingest_batch_id = NULL``；
2. 迁移后的目标库里只要存在旧 NULL 行，候选日线回测立即拒绝且不执行策略、不发布结果；
3. 通过新 ``append_delta`` 管道补齐试点区间（多标的、多来源证据）并合并后，回测、
   快照、结果包与只读查看全部通过；跨月分钟批次在合并后保留批次归属；
4. 故障注入让跨日写入第二天发布失败，恢复后旧 delta 字节与基线快照不变、失败批次
   不记账；重试生成新批次 ID，并在相同 OHLCVA 下改变快照身份。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb
import pytest

from app.cli import backtest as cli
from app.domain.enums import Exchange, Interval
from app.domain.market import (
    AdjustmentEvidenceType,
    AdjustmentMode,
    BarData,
    BarHistoryEvidence,
)
from app.domain.strategy import Action, Observation
from app.services import market_store as market_store_module
from app.services.backtest import (
    ARTIFACT_FILENAMES,
    MANIFEST_FILENAME,
    RESULT_SCHEMA_VERSION,
    InstrumentMetadata,
    InstrumentSpecPreset,
    RunInput,
    build_result_package,
    publish_result_package,
    run_daily_backtest,
)
from app.services.backtest.view import load_result_view
from app.services.market_ledger import IngestAttribution
from app.services.market_store import MarketStore
from scripts.build_meta import write_meta
from scripts.migrate_market_attribution import (
    MARKER_FILENAME,
    inventory_migration,
    migrate_market_attribution,
    verify_migration,
)

CANDIDATE_KEY = "600000.XSHG"
REFERENCE_KEY = "000300.XSHG"
OTHER_KEY = "600001.XSHG"

V2_MINUTE = (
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
V2_DAILY = (*V2_MINUTE, "bar_count")

TYPES = {
    "mic": "VARCHAR",
    "symbol": "VARCHAR",
    "ts": "TIMESTAMP",
    "open": "DOUBLE",
    "high": "DOUBLE",
    "low": "DOUBLE",
    "close": "DOUBLE",
    "volume": "BIGINT",
    "amount": "DOUBLE",
    "bar_count": "INTEGER",
    "ingest_batch_id": "VARCHAR",
}

CANDIDATE_PRICES: dict[int, tuple[float, float, float, float]] = {
    2: (11.0, 11.5, 10.8, 11.2),
    3: (11.2, 11.8, 11.1, 11.4),
    4: (11.4, 12.0, 11.3, 11.8),
    5: (11.8, 12.2, 11.6, 12.0),
}

XT_PARAMETERS: dict[str, object] = {
    "api": "get_local_data",
    "period": "1d",
    "dividend_type": "none",
    "fill_data": False,
}
TUSHARE_DAILY_PARAMETERS: dict[str, object] = {
    "api": "pro_bar",
    "freq": "D",
    "adj": None,
}
TUSHARE_MINUTE_PARAMETERS: dict[str, object] = {
    "api": "pro_bar",
    "freq": "1min",
    "adj": None,
}
CSV_PARAMETERS: dict[str, object] = {"declaration": "none"}


def _day_close_naive(day: int) -> datetime:
    return datetime(2024, 1, day, 7, 0)


def _write_parquet(
    dest: Path,
    columns: tuple[str, ...],
    rows: list[tuple[Any, ...]],
) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    conn = duckdb.connect()
    try:
        definition = ", ".join(f"{name} {TYPES[name]}" for name in columns)
        conn.execute(f"CREATE TEMP TABLE rows_out ({definition})")
        placeholders = ", ".join("?" for _ in columns)
        conn.executemany(
            f"INSERT INTO rows_out ({', '.join(columns)}) VALUES ({placeholders})",
            [list(row) for row in rows],
        )
        conn.execute(
            f"COPY (SELECT * FROM rows_out ORDER BY ts, symbol)"
            f" TO '{dest.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)"
        )
    finally:
        conn.close()
    return dest


def _daily_v2_row(
    symbol: str,
    day: int,
    open_price: float,
    high_price: float,
    low_price: float,
    close_price: float,
    volume: int,
) -> tuple[Any, ...]:
    return (
        "XSHG",
        symbol,
        _day_close_naive(day),
        open_price,
        high_price,
        low_price,
        close_price,
        volume,
        close_price * volume,
        3,
    )


def _minute_v2_row(
    symbol: str,
    moment: datetime,
    close_price: float,
) -> tuple[Any, ...]:
    return (
        "XSHG",
        symbol,
        moment,
        close_price,
        close_price + 0.1,
        close_price - 0.1,
        close_price,
        100,
        close_price * 100,
    )


def _daily_source_rows() -> list[tuple[Any, ...]]:
    rows: list[tuple[Any, ...]] = []
    for day in (2, 3, 4, 5):
        rows.append(_daily_v2_row("000300", day, 10.0, 10.2, 9.9, 10.1, 300))
        (
            open_price,
            high_price,
            low_price,
            close_price,
        ) = CANDIDATE_PRICES[day]
        rows.append(
            _daily_v2_row(
                "600000",
                day,
                open_price,
                high_price,
                low_price,
                close_price,
                500,
            )
        )
        rows.append(_daily_v2_row("600001", day, 20.0, 20.5, 19.8, 20.1, 400))
    return rows


def _seed_v2_source(root: Path) -> dict[str, bytes]:
    root.mkdir(parents=True, exist_ok=True)
    _write_parquet(
        root / "d" / "ts_major" / "data.parquet",
        V2_DAILY,
        _daily_source_rows(),
    )
    # 未合并日增量：试点区间之外的一天，迁移必须原样保留。
    _write_parquet(
        root / "d" / "_delta" / "date=2024-01-06" / "data.parquet",
        V2_DAILY,
        [_daily_v2_row("600000", 6, 12.0, 12.5, 11.8, 12.2, 500)],
    )
    # 跨月分钟旧行 + 未合并分钟 delta + 旧式 symbol_year 分桶。
    _write_parquet(
        root / "1m" / "ts_major" / "year=2024" / "month=01" / "data.parquet",
        V2_MINUTE,
        [
            _minute_v2_row("600000", datetime(2024, 1, 31, 1, 29), 10.0),
            _minute_v2_row("600001", datetime(2024, 1, 31, 1, 29), 20.0),
        ],
    )
    _write_parquet(
        root / "1m" / "ts_major" / "year=2024" / "month=02" / "data.parquet",
        V2_MINUTE,
        [
            _minute_v2_row("600000", datetime(2024, 2, 1, 1, 29), 10.5),
        ],
    )
    _write_parquet(
        root / "1m" / "_delta" / "date=2024-02-01" / "data.parquet",
        V2_MINUTE,
        [
            _minute_v2_row("600001", datetime(2024, 2, 1, 1, 29), 21.0),
        ],
    )
    _write_parquet(
        root / "1m" / "symbol_year" / "year=2024" / "bucket=60" / "data.parquet",
        V2_MINUTE,
        [
            _minute_v2_row("600000", datetime(2024, 1, 31, 1, 29), 10.0),
        ],
    )
    write_meta(market_root=root, with_symbols=True, schema_version=2)
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _snapshot_parquet(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*.parquet"))
    }


def _query_rows(paths: list[Path], projection: str) -> list[tuple[Any, ...]]:
    conn = duckdb.connect()
    try:
        return conn.execute(
            f"SELECT {projection} FROM read_parquet(?, hive_partitioning=false)",
            [[path.as_posix() for path in paths]],
        ).fetchall()
    finally:
        conn.close()


def _attribution(
    *,
    source: str,
    entry_point: str,
    parameters: dict[str, object],
    evidence_type: AdjustmentEvidenceType = (AdjustmentEvidenceType.PROVIDER_PARAMETER),
    source_label: str | None = None,
) -> IngestAttribution:
    return IngestAttribution(
        evidence=BarHistoryEvidence(
            source=source,
            source_label=source_label,
            adjustment_mode=AdjustmentMode.NONE,
            evidence_type=evidence_type,
            parameters=parameters,
        ),
        entry_point=entry_point,
        request_start=datetime(2024, 1, 2, tzinfo=UTC),
        request_end=datetime(2024, 1, 10, tzinfo=UTC),
    )


def _daily_bars(
    symbol: str,
    rows: list[tuple[Any, ...]],
) -> list[BarData]:
    result: list[BarData] = []
    for row in rows:
        if row[1] != symbol:
            continue
        result.append(
            BarData(
                gateway_name="",
                symbol=symbol,
                exchange=Exchange.XSHG,
                datetime=row[2].replace(tzinfo=UTC),
                interval=Interval.DAILY,
                open_price=row[3],
                high_price=row[4],
                low_price=row[5],
                close_price=row[6],
                volume=float(row[7]),
                turnover=float(row[8]),
            )
        )
    return result


def _minute_bar(
    symbol: str,
    moment: datetime,
    close_price: float,
) -> BarData:
    return BarData(
        gateway_name="",
        symbol=symbol,
        exchange=Exchange.XSHG,
        datetime=moment,
        interval=Interval.MINUTE,
        open_price=close_price,
        high_price=close_price + 0.1,
        low_price=close_price - 0.1,
        close_price=close_price,
        volume=100.0,
        turnover=close_price * 100,
    )


class PassivePolicy:
    def __init__(self) -> None:
        self.observations: list[Observation] = []

    def __call__(self, observation: Observation) -> Action:
        self.observations.append(observation)
        return Action()


def _run_input(policy: PassivePolicy) -> RunInput:
    return RunInput(
        instrument_key=CANDIDATE_KEY,
        start_date=datetime(2024, 1, 2).date(),
        end_date=datetime(2024, 1, 5).date(),
        initial_capital=Decimal("100000"),
        lookback_bars=3,
        risk_free_rate_annual=Decimal("0.015"),
        spec_preset=InstrumentSpecPreset(
            price_tick=None,
            min_trade_unit=100,
            slippage=Decimal("0.001"),
            fee_per_unit=Decimal("0.0003"),
        ),
        policy=policy,  # type: ignore[arg-type]
        strategy_id="pilot-passive",
        strategy_version="1.0.0",
        metadata=InstrumentMetadata(
            tick_size=Decimal("0.01"),
            lot_size=None,
        ),
    )


def _result_bytes(directory: Path) -> dict[str, bytes]:
    return {name: (directory / name).read_bytes() for name in ARTIFACT_FILENAMES}


def test_offline_migration_pilot_backtest_and_rollback_drill(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source = tmp_path / "source-v2"
    target = tmp_path / "target-v3"
    source_before = _seed_v2_source(source)

    # 1. 盘点 → 迁移到独立目标目录 → 只读核对；源目录逐字节不变。
    inventory = inventory_migration(source, target)
    assert inventory
    migrated = migrate_market_attribution(source, target)
    assert migrated
    verified = verify_migration(source, target)
    assert verified
    assert {
        path.relative_to(source).as_posix(): path.read_bytes()
        for path in sorted(source.rglob("*"))
        if path.is_file()
    } == source_before
    marker = json.loads((target / "_meta" / MARKER_FILENAME).read_text(encoding="utf-8"))
    assert marker["status"] == "complete"
    assert marker["schema_version"] == 3
    schema = json.loads((target / "_meta" / "schema.json").read_text(encoding="utf-8"))
    assert schema["schema_version"] == 3

    store = MarketStore(target)
    try:
        # 迁移后的所有旧行归属均为 NULL，且旧 delta / 分桶数据仍在。
        old_daily = store.bars_with_attribution(
            CANDIDATE_KEY,
            Interval.DAILY,
            datetime(2024, 1, 2, tzinfo=UTC),
            datetime(2024, 1, 6, tzinfo=UTC),
        )
        assert len(old_daily) == 4
        assert all(item.ingest_batch_id is None for item in old_daily)
        minute_paths = sorted((target / "1m" / "_delta").rglob("*.parquet"))
        assert len(minute_paths) == 1
        assert _query_rows(minute_paths, "symbol, ingest_batch_id") == [("600001", None)]
        assert (target / "1m" / "symbol_year" / "year=2024").is_dir()

        # 2. 旧 NULL 行严格拒绝：不执行策略，不产生结果目录。
        rejected_policy = PassivePolicy()
        results_root = tmp_path / "results"
        with pytest.raises(ValueError) as exc_info:
            result = run_daily_backtest(store, _run_input(rejected_policy))
            package = build_result_package(result)
            publish_result_package(package, results_root)
        message = str(exc_info.value)
        assert CANDIDATE_KEY in message
        assert "2024-01-02..2024-01-05" in message
        assert "缺少 ingest_batch_id" in message
        assert rejected_policy.observations == []
        assert not results_root.exists()

        # 3. 通过新管道补齐试点区间（三个标的、三种合格证据来源）。
        source_rows = _daily_source_rows()
        candidate_batch = store.append_delta(
            _daily_bars("600000", source_rows),
            interval=Interval.DAILY,
            attribution=_attribution(
                source="XT",
                entry_point="pilot.daily.candidate",
                parameters=XT_PARAMETERS,
            ),
        )
        reference_batch = store.append_delta(
            _daily_bars("000300", source_rows),
            interval=Interval.DAILY,
            attribution=_attribution(
                source="TUSHARE",
                entry_point="pilot.daily.calendar",
                parameters=TUSHARE_DAILY_PARAMETERS,
            ),
        )
        other_batch = store.append_delta(
            _daily_bars("600001", source_rows),
            interval=Interval.DAILY,
            attribution=_attribution(
                source="CSV",
                entry_point="pilot.daily.other",
                parameters=CSV_PARAMETERS,
                evidence_type=AdjustmentEvidenceType.OPERATOR_ASSERTION,
                source_label="pilot-manual.csv",
            ),
        )
        assert candidate_batch.written == 4
        assert reference_batch.written == 4
        assert other_batch.written == 4
        assert (
            len(
                {
                    candidate_batch.batch_id,
                    reference_batch.batch_id,
                    other_batch.batch_id,
                }
            )
            == 3
        )
        store.merge("d")

        candidate_record = store.ledger.lookup([candidate_batch.batch_id])[candidate_batch.batch_id]
        assert candidate_record.source == "XT"
        assert candidate_record.entry_point == "pilot.daily.candidate"
        assert candidate_record.written_rows == 4
        assert all(
            item.ingest_batch_id == candidate_batch.batch_id
            for item in store.bars_with_attribution(
                CANDIDATE_KEY,
                Interval.DAILY,
                datetime(2024, 1, 2, tzinfo=UTC),
                datetime(2024, 1, 6, tzinfo=UTC),
            )
        )

        # 4. 回测、快照、结果包与只读查看贯通。
        policy = PassivePolicy()
        result = run_daily_backtest(store, _run_input(policy))
        assert len(policy.observations) == 3
        assert len(result.snapshots) == 4
        validation = result.context.attribution_validation
        assert validation is not None
        assert validation.checked_rows == 4
        assert {batch.batch_id for batch in validation.batches} == {candidate_batch.batch_id}
        baseline_snapshot = result.context.data_snapshot_id
        package = build_result_package(
            result,
            run_id="pilot-run-1",
            created_at=datetime(2024, 1, 5, 9, 0, tzinfo=UTC),
        )
        manifest = json.loads(package.files[MANIFEST_FILENAME])
        assert manifest["schema_version"] == RESULT_SCHEMA_VERSION == 2
        assert manifest["price_adjustment"]["mode"] == "none"
        assert manifest["validation"]["checked_rows"] == 4
        assert manifest["validation"]["sources"] == ["XT"]
        assert manifest["validation"]["batches"][0]["batch_id"] == (candidate_batch.batch_id)
        baseline_dir = publish_result_package(package, results_root)
        baseline_bytes = _result_bytes(baseline_dir)
        view = load_result_view(baseline_dir)
        assert view.manifest["validation"] == manifest["validation"]
        assert _result_bytes(baseline_dir) == baseline_bytes
        assert cli.main(["show", str(baseline_dir)]) == 0
        capsys.readouterr()

        # 5. 跨日 / 跨月分钟批次：同一请求跨越 1 月与 2 月。
        minute_rows = [
            _minute_bar("600000", datetime(2024, 1, 31, 1, 30, tzinfo=UTC), 10.1),
            _minute_bar("600000", datetime(2024, 2, 1, 1, 30, tzinfo=UTC), 10.6),
        ]
        minute_attribution = IngestAttribution(
            evidence=BarHistoryEvidence(
                source="TUSHARE",
                adjustment_mode=AdjustmentMode.NONE,
                evidence_type=AdjustmentEvidenceType.PROVIDER_PARAMETER,
                parameters=TUSHARE_MINUTE_PARAMETERS,
            ),
            entry_point="pilot.minute.cross_month",
            request_start=datetime(2024, 1, 31, 1, 0, tzinfo=UTC),
            request_end=datetime(2024, 2, 1, 2, 0, tzinfo=UTC),
        )
        minute_batch = store.append_delta(
            minute_rows,
            interval=Interval.MINUTE,
            attribution=minute_attribution,
        )
        assert minute_batch.written == 2
        for day in ("2024-01-31", "2024-02-01"):
            delta_file = target / "1m" / "_delta" / f"date={day}" / "data.parquet"
            assert delta_file.is_file()
        jan_delta = target / "1m" / "_delta" / "date=2024-01-31" / "data.parquet"
        feb_delta = target / "1m" / "_delta" / "date=2024-02-01" / "data.parquet"
        assert ("600000", minute_batch.batch_id) in _query_rows(
            [jan_delta], "symbol, ingest_batch_id"
        )
        assert ("600000", minute_batch.batch_id) in _query_rows(
            [feb_delta], "symbol, ingest_batch_id"
        )
        minute_record = store.ledger.lookup([minute_batch.batch_id])[minute_batch.batch_id]
        assert minute_record.request_start == datetime(2024, 1, 31, 1, 0, tzinfo=UTC)
        assert minute_record.request_end == datetime(2024, 2, 1, 2, 0, tzinfo=UTC)
        assert minute_record.actual_start == datetime(2024, 1, 31, 1, 30, tzinfo=UTC)
        assert minute_record.actual_end == datetime(2024, 2, 1, 1, 30, tzinfo=UTC)
        store.merge("2024-01")
        store.merge("2024-02")
        # 合并后新批次归属保留；未涉及的旧行仍为 NULL。
        minute_read = store.bars_with_attribution(
            CANDIDATE_KEY,
            Interval.MINUTE,
            datetime(2024, 1, 31, 1, 0, tzinfo=UTC),
            datetime(2024, 2, 1, 2, 0, tzinfo=UTC),
        )
        assert [(item.bar.datetime, item.ingest_batch_id) for item in minute_read] == [
            (datetime(2024, 1, 31, 1, 29, tzinfo=UTC), None),
            (
                datetime(2024, 1, 31, 1, 30, tzinfo=UTC),
                minute_batch.batch_id,
            ),
            (datetime(2024, 2, 1, 1, 29, tzinfo=UTC), None),
            (
                datetime(2024, 2, 1, 1, 30, tzinfo=UTC),
                minute_batch.batch_id,
            ),
        ]

        # 6. 回滚演练：跨日写入第二天发布失败，旧 delta 与基线快照保持。
        delta_before = _snapshot_parquet(target / "d" / "_delta")
        rollback_rows = [
            bar
            for bar in _daily_bars("600000", _daily_source_rows())
            if bar.datetime.date()
            in {
                datetime(2024, 1, 4).date(),
                datetime(2024, 1, 5).date(),
            }
        ]
        real_replace = market_store_module.os.replace
        generated: list[str] = []
        real_make_batch_id = market_store_module.make_batch_id

        def recording_batch_id() -> str:
            value = real_make_batch_id()
            generated.append(value)
            return value

        def failing_replace(src: Any, dst: Any, *args: Any, **kwargs: Any) -> None:
            destination = str(dst)
            if "date=2024-01-05" in destination and destination.endswith("data.parquet"):
                raise OSError("injected second-day publish failure")
            real_replace(src, dst, *args, **kwargs)

        monkeypatch.setattr(market_store_module, "make_batch_id", recording_batch_id)
        monkeypatch.setattr(market_store_module.os, "replace", failing_replace)
        rollback_attribution = _attribution(
            source="TUSHARE",
            entry_point="pilot.daily.rollback",
            parameters=TUSHARE_DAILY_PARAMETERS,
        )
        with pytest.raises(OSError, match="injected second-day"):
            store.append_delta(
                rollback_rows,
                interval=Interval.DAILY,
                attribution=rollback_attribution,
            )
        failed_batch_id = generated[-1]
        monkeypatch.setattr(market_store_module, "make_batch_id", real_make_batch_id)
        monkeypatch.setattr(market_store_module.os, "replace", real_replace)
        assert store.ledger.lookup([failed_batch_id]) == {}
        assert _snapshot_parquet(target / "d" / "_delta") == delta_before
        assert not list((target / "_meta" / "ingest_txn").rglob("*"))
        assert load_result_view(baseline_dir).manifest["validation"] == (manifest["validation"])
        assert _result_bytes(baseline_dir) == baseline_bytes
        # 回滚后基线数据仍可完全复现同一快照。
        replayed = run_daily_backtest(store, _run_input(PassivePolicy()))
        assert replayed.context.data_snapshot_id == baseline_snapshot

        # 重试使用新批次 ID；相同 OHLCVA 因归属变化而得到新的快照身份。
        retry = store.append_delta(
            rollback_rows,
            interval=Interval.DAILY,
            attribution=rollback_attribution,
        )
        assert retry.batch_id is not None
        assert retry.batch_id != failed_batch_id
        assert retry.written == 2
        retry_record = store.ledger.lookup([retry.batch_id])[retry.batch_id]
        assert retry_record.source == "TUSHARE"
        assert retry_record.entry_point == "pilot.daily.rollback"
        store.merge("d")
        updated = run_daily_backtest(store, _run_input(PassivePolicy()))
        assert updated.context.data_snapshot_id != baseline_snapshot
        updated_package = build_result_package(
            updated,
            run_id="pilot-run-2",
            created_at=datetime(2024, 1, 5, 10, 0, tzinfo=UTC),
        )
        updated_manifest = json.loads(updated_package.files[MANIFEST_FILENAME])
        assert updated_manifest["validation"]["sources"] == [
            "TUSHARE",
            "XT",
        ]
        updated_batches = {
            batch["batch_id"]: batch["checked_rows"]
            for batch in updated_manifest["validation"]["batches"]
        }
        assert updated_batches == {
            candidate_batch.batch_id: 2,
            retry.batch_id: 2,
        }
        second_dir = publish_result_package(updated_package, results_root)
        assert second_dir != baseline_dir
        assert (
            load_result_view(second_dir).manifest["validation"] == (updated_manifest["validation"])
        )
        # 旧结果目录仍只读可查看且未被改写。
        assert _result_bytes(baseline_dir) == baseline_bytes
        assert load_result_view(baseline_dir).manifest["schema_version"] == 2
    finally:
        store.close()
