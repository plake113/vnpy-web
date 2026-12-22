"""vnpy-web #62–#69 审核用例，按 6ce2c63 的接口编写。

在 backend 目录用项目虚拟环境执行 python -m pytest -q <本文件的绝对路径>。
断言描述修复后的预期行为。测试只用临时行情库、模拟事件和 SQLite 内存库。
未读写真实行情、交易库或回测结果。测试使用仓库原有的夹具辅助函数。
"""

import asyncio
import json
from contextlib import closing, suppress
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.cli.market_store import main as merge_cli
from app.core.events import EventBus, Topics
from app.crud.trading import get_order, load_orders
from app.domain.enums import Interval, Status
from app.domain.market import AdjustmentEvidenceType
from app.models.base import Base
from app.services import market_ledger as ledger
from app.services.backtest.daily_range import load_validated_daily_input
from app.services.market_store import MarketStore
from app.services.trading.persistence import PersistenceError, PersistenceService, _QueueItem
from app.services.trading.persistence_failures import FailureCategory
from scripts import build_meta
from scripts import migrate_market_attribution as migration
from scripts.audit_market_adjustment import audit_market_adjustment
from scripts.build_symbol_layout import merge_year, stage_month
from tests import market_seed
from tests.test_market_store_attribution import (
    _new_cross_day_rows,
    _seed_two_days,
    attribution,
    bar,
)
from tests.test_migrate_market_attribution import _seed_v2
from tests.test_services_persistence import make_order


@pytest_asyncio.fixture
async def factory():
    engine = create_async_engine("sqlite+aiosqlite://")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        yield async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    finally:
        await engine.dispose()


async def preserve(service, sequence, order):
    await service._preserve(
        [_QueueItem(sequence, Topics.ORDER, order)],
        category=FailureCategory.TRANSIENT,
        attempts=3,
        error=RuntimeError("simulated write failure"),
    )


@pytest.mark.asyncio
async def test_r01_replay_keeps_failures_arriving_during_replay(tmp_path, factory):
    service = PersistenceService(EventBus(), factory, failure_path=tmp_path / "failures.json")
    await preserve(service, 1, make_order("first"))
    read = service._load_existing

    async def interleave(*args):
        # 暂停重放读库，让另一个写入者落下新失败记录。
        other = PersistenceService(EventBus(), factory, failure_path=service.failure_path)
        await preserve(other, 2, make_order("second"))
        return await read(*args)

    with patch.object(service, "_load_existing", interleave):
        await service.replay_failures()
    assert "FAKE.second" in [r.event_key for r in service.load_failures()]


@pytest.mark.asyncio
async def test_r02_restart_cannot_reverse_snapshot_order(tmp_path, factory):
    path = tmp_path / "failures.json"
    old = PersistenceService(EventBus(), factory, failure_path=path)
    await preserve(old, 20, make_order("A", status=Status.NOTTRADED))
    new = PersistenceService(EventBus(), factory, failure_path=path)
    await preserve(new, 1, make_order("A", status=Status.ALLTRADED))
    result = await new.replay_failures()
    async with factory() as session:
        order = await get_order(session, make_order("A").order_key)
    assert order is not None and order.status == Status.ALLTRADED
    assert len(result.replayed) == 2 and not result.manual_review
    assert not new.load_failures()


@pytest.mark.asyncio
async def test_legacy_order_conflicts_remain_for_manual_review(tmp_path, factory):
    from dataclasses import replace

    service = PersistenceService(EventBus(), factory, failure_path=tmp_path / "failures.json")
    await preserve(service, 20, make_order("A"))
    await preserve(service, 1, make_order("A", status=Status.ALLTRADED))
    legacy = [replace(r, journal_order=None) for r in service.load_failures()]
    service._failure_store.save(legacy)
    result = await service.replay_failures()
    assert set(result.manual_review) == {r.failure_id for r in legacy}
    assert service.load_failures() == legacy
    async with factory() as session:
        assert await load_orders(session) == []


@pytest.mark.asyncio
async def test_r03_cancelled_shutdown_accounts_for_all_events(tmp_path, factory):
    bus = EventBus()
    service = PersistenceService(bus, factory, failure_path=tmp_path / "failures.json")
    entered, release = asyncio.Event(), asyncio.Event()
    write = service._write_session

    async def wait_then_write(*args):
        entered.set()
        await release.wait()
        await write(*args)

    with patch.object(service, "_write_session", wait_then_write):
        await bus.publish(Topics.ORDER, make_order("first"))
        await asyncio.wait_for(entered.wait(), 3)
        await bus.publish(Topics.ORDER, make_order("second"))
        stopping = asyncio.create_task(service.stop())
        await asyncio.sleep(0)
        stopping.cancel()
        await asyncio.sleep(0)
        release.set()
        with suppress(asyncio.CancelledError, PersistenceError):
            await asyncio.wait_for(stopping, 3)
        with suppress(PersistenceError):
            await asyncio.wait_for(service.stop(), 3)
    async with factory() as session:
        db_keys = {o.order_key for o in await load_orders(session)}
    assert db_keys == {"FAKE.first", "FAKE.second"}
    assert not service.load_failures()


def append_two_days(store):
    return store.append_delta(
        _new_cross_day_rows(), interval=Interval.MINUTE, attribution=attribution()
    )


@pytest.mark.parametrize("rebuild", [False, True])
def test_r04_lookup_between_record_and_index_is_safe(tmp_path, rebuild):
    store, first, _, _ = _seed_two_days(tmp_path)
    reader = ledger.MarketLedger(tmp_path)
    fsync = ledger._fsync_directory
    triggered = False

    def interleaved_read(path):
        nonlocal triggered
        fsync(path)
        if not triggered and path == reader.ledger_dir:
            triggered = True
            reader.lookup([first])
            if rebuild:
                reader.rebuild_index()

    with closing(store), patch.object(ledger, "_fsync_directory", interleaved_read):
        new_id = append_two_days(store).batch_id
    assert triggered
    index = [
        json.loads(line)
        for path in reader.ledger_dir.glob("index-*.jsonl")
        for line in path.read_bytes().splitlines()
    ]
    assert sorted(i["batch_id"] for i in index) == sorted(r.batch_id for r in reader.iter_records())
    for entry in index:
        with (reader.ledger_dir / entry["segment"]).open("rb") as handle:
            handle.seek(entry["offset"])
            assert json.loads(handle.read(entry["length"]))["batch_id"] == entry["batch_id"]
    assert set(reader.lookup([first, new_id])) == {first, new_id}


def test_r05_restart_after_rollback_cleanup_interruption(tmp_path):
    store, _, _, before = _seed_two_days(tmp_path)
    unlink = Path.unlink

    def interrupt(path, *args, **kwargs):
        if path.name == "pending.json":
            raise OSError("simulated cleanup interruption")
        return unlink(path, *args, **kwargs)

    with (
        closing(store),
        patch.object(store.ledger, "append_committed", side_effect=OSError("no commit")),
        patch.object(Path, "unlink", interrupt),
        pytest.raises(OSError),
    ):
        append_two_days(store)
    with closing(MarketStore(tmp_path)):
        files = (tmp_path / "1m" / "_delta").rglob("data.parquet")
        assert {p.parent.name: p.read_bytes() for p in files} == before


@pytest.mark.parametrize("point", ["first", "second", "pending", "backups"])
def test_repeated_restart_during_rollback(tmp_path, point):
    store, _, _, before = _seed_two_days(tmp_path)

    class Crash(BaseException):
        pass

    with (
        closing(store),
        patch.object(store.ledger, "append_committed", side_effect=Crash),
        pytest.raises(Crash),
    ):
        append_two_days(store)
    sync = ledger._fsync_directory
    restored = 0

    def interrupt(path):
        nonlocal restored
        sync(path)
        if path.name.startswith("date="):
            restored += 1
            if (restored, point) in {(1, "first"), (2, "second")}:
                raise Crash
        if path.name == "ingest_txn" and point == "pending":
            raise Crash

    remove = ledger.shutil.rmtree

    def interrupt_cleanup(path, **kwargs):
        remove(path, **kwargs)
        if point == "backups":
            raise Crash

    with (
        patch.object(ledger, "_fsync_directory", interrupt),
        patch.object(ledger.shutil, "rmtree", interrupt_cleanup),
        pytest.raises(Crash),
    ):
        ledger.recover_pending_transaction(tmp_path)
    for _ in range(2):
        with closing(MarketStore(tmp_path)):
            files = (tmp_path / "1m" / "_delta").rglob("data.parquet")
            assert {p.parent.name: p.read_bytes() for p in files} == before
            assert ledger.read_pending_transaction(tmp_path) is None


def test_r06_backtest_cannot_consume_more_rows_than_committed(tmp_path):
    days = [datetime(2024, 1, d, 7) for d in (2, 3, 4)]

    def row(symbol, ts, batch=None):
        return ("XSHG", symbol, ts, 10.0, 11.0, 9.0, 10.0, 10, 100.0, 240, batch)

    market_seed.write_daily_attributed(tmp_path, [row("600000", t) for t in days[::2]])
    batch = ledger.MarketLedger(tmp_path).iter_records()[0]
    assert batch.written_rows == 2
    rows = [row("600000", t, batch.batch_id) for t in days] + [row("000300", t) for t in days]
    market_seed.write_daily(tmp_path, rows)
    with closing(MarketStore(tmp_path)) as store, pytest.raises(ValueError):
        load_validated_daily_input(store, "600000.XSHG", days[0].date(), days[-1].date())


def test_r07_migration_does_not_clear_foreign_target(tmp_path):
    source, target = tmp_path / "source", tmp_path / "target"
    _seed_v2(source)
    marker = migration._base_marker(tmp_path / "other", tmp_path / "elsewhere", "in_progress")
    migration._write_marker(target, marker)
    (target / "unrelated.txt").write_text("sentinel", encoding="utf-8")
    # 拦截清理动作，在真正删文件前停下。
    with (
        patch.object(migration, "_clear_incomplete_target", side_effect=AssertionError("clear")),
        pytest.raises(migration.MigrationError),
    ):
        migration.migrate_market_attribution(source, target)


def test_r08_build_meta_cannot_relabel_v2(tmp_path):
    _seed_v2(tmp_path)
    schema = tmp_path / "_meta" / "schema.json"
    before = schema.read_bytes()
    with suppress(ValueError):
        build_meta.main(["--market-root", str(tmp_path)])
    assert schema.read_bytes() == before


def test_r09_merge_cannot_disguise_missing_known_month(tmp_path):
    start, end = datetime(2024, 1, 1, tzinfo=UTC), datetime(2024, 2, 1, tzinfo=UTC)
    market_seed.write_month_meta(tmp_path, "2024-01", rows=1000, first_ts=start, last_ts=end)
    with closing(MarketStore(tmp_path)) as store:
        store.append_delta([bar(4, 30, 10.5)], interval=Interval.MINUTE, attribution=attribution())
        with pytest.raises(FileNotFoundError):
            store.count_bars("600000.XSHG", Interval.MINUTE, start, end)
        with pytest.raises((FileNotFoundError, ValueError, RuntimeError)):
            store.merge("2024-01")


@pytest.mark.parametrize("after_publish", [False, True])
def test_r10_layout_must_validate_each_bucket(tmp_path, after_publish):
    root, stage = tmp_path / "market", tmp_path / "stage"
    t = datetime(2024, 1, 2, 1, 31)
    rows = [
        market_seed.minute_row("XSHG", "600000", t, 10),
        market_seed.minute_row("XSHE", "000001", t, 20),
    ]
    market_seed.write_minute_month(root, "2024-01", rows)
    stage_month((str(root), str(stage), "2024-01", 2))
    if after_publish:
        merge_year((str(root), str(stage), "2024", 2))
        a, b = sorted((root / "1m" / "symbol_year").rglob("*.parquet"))
    else:
        a, b = sorted(stage.rglob("*.parquet"))
    data_a = a.read_bytes()
    a.write_bytes(b.read_bytes())
    b.write_bytes(data_a)
    if not after_publish:
        with pytest.raises((RuntimeError, ValueError)):
            merge_year((str(root), str(stage), "2024", 2))
    with closing(MarketStore(root)) as store:

        def query(month):
            return store.bars(
                "600000.XSHG",
                Interval.MINUTE,
                datetime(2024, 1, 1, tzinfo=UTC),
                datetime(2024, month, 1, tzinfo=UTC),
            )

        assert len(query(2)) == len(query(6)) == 1


def test_r11_audit_rejects_uncommitted_last_line(tmp_path):
    root, out = tmp_path / "market", tmp_path / "out"
    out.mkdir()
    row = ("XSHG", "600000", datetime(2024, 1, 2, 7), 10, 11, 9, 10, 10, 100, 240)
    market_seed.write_daily_attributed(root, [row])
    reader = ledger.MarketLedger(root)
    rec = reader.iter_records()[0]
    manifest = {
        "schema_version": 2,
        "instrument_key": "600000.XSHG",
        "validation": {"batches": [rec.to_payload()], "rule_version": "1", "checked_rows": 1},
    }
    (out / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    p = next(reader.ledger_dir.glob("records-*.jsonl"))
    p.write_bytes(p.read_bytes().rstrip(b"\n"))
    assert reader.iter_records() == []
    report = audit_market_adjustment(root, results_roots=[out])
    package = report["result_packages"]["packages"][0]
    assert package["assessment"] != "attribution_pipeline_recorded"


@pytest.mark.parametrize("broken", ["main", "delta", "both"])
def test_r12_unreadable_partition_has_unknown_total(tmp_path, broken):
    p = tmp_path / "d" / "_delta" / "date=2024-01-02" / "data.parquet"
    if broken == "delta":
        row = ("XSHG", "600000", datetime(2024, 1, 2, 7), 10, 11, 9, 10, 10, 100, 240)
        market_seed.write_daily(tmp_path, [row])
    else:
        if broken == "both":
            p.parent.mkdir(parents=True)
            p.write_bytes(b"broken delta")
        p = tmp_path / "d" / "ts_major" / "data.parquet"
    p.parent.mkdir(parents=True)
    p.write_bytes(b"incomplete file")
    report = audit_market_adjustment(tmp_path)
    logical = report["inventory"]["logical"]
    assert logical["daily"]["status"] == "unverifiable"
    assert logical["logical_rows_total"] is None
    assert logical["known_main_rows"] == (1 if broken == "delta" else 0)
    assert logical["daily"]["error"]


def test_r13_dry_run_does_not_recover_pending_files(tmp_path):
    store, _, _, _ = _seed_two_days(tmp_path)

    class SimulatedCrash(BaseException):
        pass

    with (
        closing(store),
        patch.object(store.ledger, "append_committed", side_effect=SimulatedCrash),
        pytest.raises(SimulatedCrash),
    ):
        append_two_days(store)

    def snapshot():
        return {p.relative_to(tmp_path): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}

    before = snapshot()
    with suppress(ledger.PendingTransactionError, ValueError):
        merge_cli(["merge", "--month", "2024-01", "--market-root", str(tmp_path), "--dry-run"])
    after = snapshot()
    changes = [str(k) for k in before.keys() | after.keys() if before.get(k) != after.get(k)]
    assert changes == []


def test_r14_request_cannot_cover_a_different_month(tmp_path):
    with closing(MarketStore(tmp_path)) as store, pytest.raises(ValueError):
        store.append_delta(
            [bar(2, 30, 10, month=2)],
            interval=Interval.MINUTE,
            attribution=attribution(request_end=datetime(2024, 1, 10, tzinfo=UTC)),
        )


def test_r15_operator_claim_cannot_override_adjusted_parameter(tmp_path):
    proof = attribution(
        source="CSV",
        source_label="sample",
        evidence_type=AdjustmentEvidenceType.OPERATOR_ASSERTION,
        parameters={"declaration": "none", "adj": "qfq"},
    )
    with closing(MarketStore(tmp_path)) as store, pytest.raises(ValueError):
        store.append_delta([bar(2, 30, 10)], interval=Interval.MINUTE, attribution=proof)


def test_invalid_duplicate_is_rejected_before_overwrite():
    from app.core.exceptions import BadRequestError
    from app.integrations.datafeeds.common import dedupe_bars

    invalid = bar(2, 30, 10)
    invalid.high_price = 8
    with pytest.raises(BadRequestError):
        dedupe_bars([invalid, bar(2, 30, 11)])


def test_daily_batch_rejects_unwritten_interior_key(tmp_path):
    from tests.test_market_store_attribution import day_close_utc

    with closing(MarketStore(tmp_path)) as store:
        store.append_delta(
            [bar(d, 0, 10, interval=Interval.DAILY) for d in (2, 4)],
            interval=Interval.DAILY,
            attribution=attribution(),
        )
        record = store.ledger.iter_records()[0]
        assert record.daily_keys == tuple(day_close_utc(d).isoformat() for d in (2, 4))
        assert day_close_utc(3).isoformat() not in record.daily_keys

        from decimal import Decimal

        from app.domain.strategy import Bar
        from app.services.backtest.attribution import validate_candidate_attribution

        ts = day_close_utc(3)
        with pytest.raises(ValueError, match="已提交键集合"):
            validate_candidate_attribution(
                store.ledger,
                instrument_key=record.instrument_key,
                start_date=day_close_utc(2).date(),
                end_date=ts.date(),
                bars=[Bar(t, *([Decimal(10)] * 6)) for t in (day_close_utc(2), ts)],
                ingest_batch_ids=[record.batch_id] * 2,
            )


def test_reconcile_preserves_confirmation_and_newer_failure(tmp_path):
    from dataclasses import replace

    from app.services.trading.persistence_failures import FailureStore
    from tests.test_services_persistence import make_failure_record

    store = FailureStore(tmp_path / "failures.json")
    first = make_failure_record()
    second = make_failure_record(sequence=2, order_id="B")
    original = store.upsert([first, second])
    store.remove({first.failure_id})
    newer = replace(original[1], attempts=second.attempts + 1)
    store.upsert([newer])
    store.reconcile(original, {second.failure_id}, {first.failure_id: first})
    assert store.load() == [newer]


@pytest.mark.parametrize("change", ["nested", "identity"])
def test_retry_rejects_changed_migration_tree(tmp_path, change):
    source, target = tmp_path / "source", tmp_path / "target"
    _seed_v2(source)
    with patch.object(migration, "write_meta", side_effect=RuntimeError("stop")), (
        pytest.raises(RuntimeError, match="stop")
    ):
        migration.migrate_market_attribution(source, target)
    if change == "nested":
        (target / "d" / "ts_major" / "foreign.txt").write_bytes(b"keep")
    else:
        marker = migration._read_marker(target)
        marker["started_at"] = "different"
        migration._write_marker(target, marker)

    def snapshot():
        return {p: p.read_bytes() for p in target.rglob("*") if p.is_file()}

    before = snapshot()
    with pytest.raises(migration.MigrationError, match="身份"):
        migration.migrate_market_attribution(source, target)
    assert snapshot() == before


def test_migration_keeps_unknown_files_with_matching_marker(tmp_path):
    source, target = tmp_path / "source", tmp_path / "target"
    _seed_v2(source)
    marker = migration._base_marker(source.resolve(), target.resolve(), "in_progress")
    marker["started_at"] = marker["updated_at"]
    migration._write_marker(target, marker)
    sentinel = target / "unrelated.txt"
    sentinel.write_bytes(b"keep")
    with pytest.raises(migration.MigrationError):
        migration.migrate_market_attribution(source, target)
    assert sentinel.read_bytes() == b"keep"


def test_build_meta_checks_physical_layout_without_declaration(tmp_path):
    _seed_v2(tmp_path)
    schema = tmp_path / "_meta" / "schema.json"
    schema.unlink()
    with pytest.raises(ValueError, match="列与 v3 不符"):
        build_meta.write_meta(market_root=tmp_path)
    assert not schema.exists()


def test_raw_count_survives_adapter_deduplication(tmp_path):
    from dataclasses import replace

    from app.integrations.datafeeds.common import dedupe_bars

    rows = [bar(2, 30, 10), bar(2, 30, 11)]
    with closing(MarketStore(tmp_path)) as store:
        store.append_delta(
            dedupe_bars(rows),
            interval=Interval.MINUTE,
            attribution=replace(attribution(), input_rows=len(rows)),
        )
        record = store.ledger.iter_records()[0]
        assert (record.input_rows, record.written_rows) == (2, 1)
