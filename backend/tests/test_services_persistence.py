"""``PersistenceService`` 测试：事件总线 → 数据库的批量落库。

重点验证：

- 控制事件（订单 / 成交 / 持仓 / 账户 / 合约 / 报价）经队列写入数据库；
- 订单 / 持仓 / 账户 / 报价按业务键 upsert，成交重复回报被忽略；
- scoped 主题事件也能被全局订阅者收到并落库；
- 队列批量处理、``flush`` 等待排空、``stop`` 退订并收尾；
- 非法载荷被记录并跳过，不影响后台任务。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import app.services.trading.persistence as persistence_module
import app.services.trading.persistence_failures as persistence_failures_module
from app.core.events import EventBus, Topics
from app.crud.trading import (
    get_account,
    get_contract,
    get_order,
    get_position,
    get_quote,
    get_trade,
    load_orders,
    load_trades,
)
from app.domain.accounts import AccountData
from app.domain.contracts import ContractData
from app.domain.enums import (
    Direction,
    Exchange,
    Offset,
    OptionType,
    OrderType,
    Product,
    Status,
)
from app.domain.orders import OrderData
from app.domain.positions import PositionData
from app.domain.quotes import QuoteData
from app.domain.trades import TradeData
from app.services.trading.persistence import (
    PersistenceError,
    PersistenceService,
)
from app.services.trading.persistence_failures import (
    FailureCategory,
    FailureRecord,
    FailureStore,
    FailureStoreError,
    build_failure_id,
)


def dt() -> datetime:
    return datetime(2024, 1, 2, 9, 0, tzinfo=UTC)


def make_order(order_id: str = "0001", *, status: Status = Status.NOTTRADED) -> OrderData:
    return OrderData(
        gateway_name="FAKE",
        symbol="rb2410",
        exchange=Exchange.XSGE,
        order_id=order_id,
        type=OrderType.LIMIT,
        direction=Direction.LONG,
        offset=Offset.OPEN,
        price=3500,
        volume=2,
        traded=0,
        status=status,
        datetime=dt(),
    )


def make_trade() -> TradeData:
    return TradeData(
        gateway_name="FAKE",
        symbol="rb2410",
        exchange=Exchange.XSGE,
        order_id="0001",
        trade_id="T001",
        direction=Direction.LONG,
        offset=Offset.OPEN,
        price=3500,
        volume=1,
        datetime=dt(),
    )


def make_position() -> PositionData:
    return PositionData(
        gateway_name="FAKE",
        symbol="rb2410",
        exchange=Exchange.XSGE,
        direction=Direction.LONG,
        volume=10,
        frozen=2,
        price=3500,
        pnl=120,
        yd_volume=4,
    )


def make_account() -> AccountData:
    return AccountData(
        gateway_name="FAKE",
        account_id="ACC001",
        balance=1_000_000,
        frozen=10_000,
    )


def make_contract() -> ContractData:
    return ContractData(
        gateway_name="FAKE",
        symbol="IO2412",
        exchange=Exchange.CCFX,
        name="IO2412-C-4000",
        product=Product.OPTION,
        size=300,
        pricetick=0.2,
        option_strike=4000,
        option_underlying_key="IF2412.CCFX",
        option_type=OptionType.CALL,
    )


def make_quote() -> QuoteData:
    return QuoteData(
        gateway_name="FAKE",
        symbol="IO2412",
        exchange=Exchange.CCFX,
        quote_id="Q001",
        bid_price=3900,
        bid_volume=2,
        ask_price=3901,
        ask_volume=3,
        status=Status.NOTTRADED,
        datetime=dt(),
    )


@pytest.fixture
def bus() -> EventBus:
    return EventBus()


@pytest.fixture
async def persistence(
    bus: EventBus,
    session_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> AsyncIterator[PersistenceService]:
    service = PersistenceService(
        bus,
        session_factory,
        failure_path=tmp_path / "trading_persistence_failures.json",
    )
    yield service
    with contextlib.suppress(PersistenceError):
        await service.stop()


async def test_order_events_are_persisted_and_updated(
    bus: EventBus,
    persistence: PersistenceService,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    order = make_order()
    await bus.publish(Topics.ORDER, order)
    await persistence.flush()

    async with session_factory() as session:
        assert await get_order(session, "FAKE.0001") == order

    updated = replace(order, status=Status.ALLTRADED, traded=2)
    await bus.publish(Topics.ORDER, updated)
    await persistence.flush()

    async with session_factory() as session:
        reloaded = await get_order(session, "FAKE.0001")
        assert reloaded is not None
        assert reloaded.status is Status.ALLTRADED
        assert reloaded.traded == 2


async def test_trade_duplicate_is_ignored(
    bus: EventBus,
    persistence: PersistenceService,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    trade = make_trade()

    await bus.publish(Topics.TRADE, trade)
    await persistence.flush()
    await bus.publish(Topics.TRADE, replace(trade, price=9999))
    await persistence.flush()

    async with session_factory() as session:
        assert await get_trade(session, "FAKE.T001") == trade


async def test_all_control_events_are_persisted(
    bus: EventBus,
    persistence: PersistenceService,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    position = make_position()
    account = make_account()
    contract = make_contract()
    quote = make_quote()

    await bus.publish(Topics.POSITION, position)
    await bus.publish(Topics.ACCOUNT, account)
    await bus.publish(Topics.CONTRACT, contract)
    await bus.publish(Topics.QUOTE, quote)
    await persistence.flush()

    async with session_factory() as session:
        assert await get_position(session, "FAKE.rb2410.XSGE.LONG") == position
        assert await get_account(session, "FAKE.ACC001") == account
        assert await get_contract(session, "IO2412.CCFX") == contract
        assert await get_quote(session, "FAKE.Q001") == quote


async def test_scoped_order_event_is_persisted(
    bus: EventBus,
    persistence: PersistenceService,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    order = make_order()

    await bus.publish(Topics.ORDER.scoped(order.order_key), order)
    await persistence.flush()

    async with session_factory() as session:
        assert await get_order(session, "FAKE.0001") == order


async def test_batches_are_written_in_one_flush(
    bus: EventBus,
    persistence: PersistenceService,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    orders = [make_order(f"{index:04d}") for index in range(1, 151)]

    for order in orders:
        await bus.publish(Topics.ORDER, order)
    await persistence.flush()

    async with session_factory() as session:
        assert len(await load_orders(session)) == 150


async def test_invalid_payload_is_skipped_with_warning(
    bus: EventBus,
    persistence: PersistenceService,
    session_factory: async_sessionmaker[AsyncSession],
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING, logger="app.services.trading.persistence"):
        await bus.publish(Topics.ORDER, {"not": "an order"})
        await persistence.flush()

    assert "忽略无法持久化的事件" in caplog.text

    async with session_factory() as session:
        assert await get_order(session, "FAKE.0001") is None


async def test_stop_flushes_pending_events_and_unsubscribes(
    bus: EventBus,
    persistence: PersistenceService,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await bus.publish(Topics.ORDER, make_order())

    await persistence.stop()
    await persistence.stop()

    async with session_factory() as session:
        assert await get_order(session, "FAKE.0001") is not None

    await bus.publish(Topics.ORDER, make_order("0002"))

    async with session_factory() as session:
        assert await get_order(session, "FAKE.0002") is None


# ---------------------------------------------------------------------------- 故障注入与恢复


def make_operational_error(message: str = "database unavailable") -> OperationalError:
    return OperationalError("SELECT 1", {}, Exception(message))


async def test_transient_failure_retries_then_succeeds(
    bus: EventBus,
    persistence: PersistenceService,
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_save_orders = persistence_module.save_orders
    save_attempts = 0

    async def flaky_save_orders(session: AsyncSession, orders: object) -> None:
        nonlocal save_attempts
        save_attempts += 1
        if save_attempts == 1:
            raise make_operational_error("temporary disconnect")
        await real_save_orders(session, orders)  # type: ignore[arg-type]

    waits: list[int] = []

    async def record_wait(attempt: int) -> None:
        waits.append(attempt)

    monkeypatch.setattr(persistence_module, "save_orders", flaky_save_orders)
    monkeypatch.setattr(persistence, "_wait_before_retry", record_wait)

    await bus.publish(Topics.ORDER, make_order())
    await persistence.flush()

    assert save_attempts == 2
    assert waits == [1]
    assert persistence.load_failures() == []
    async with session_factory() as session:
        assert await get_order(session, "FAKE.0001") is not None


async def test_persistent_disconnect_preserves_batch_and_replays(
    bus: EventBus,
    persistence: PersistenceService,
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_save_orders = persistence_module.save_orders
    save_attempts = 0

    async def always_fail(session: AsyncSession, orders: object) -> None:
        nonlocal save_attempts
        save_attempts += 1
        raise make_operational_error("connection lost")

    waits: list[int] = []

    async def record_wait(attempt: int) -> None:
        waits.append(attempt)

    monkeypatch.setattr(persistence_module, "save_orders", always_fail)
    monkeypatch.setattr(persistence, "_wait_before_retry", record_wait)

    await bus.publish(Topics.ORDER, make_order("0001"))
    await bus.publish(Topics.ORDER, make_order("0002"))

    with pytest.raises(PersistenceError) as excinfo:
        await persistence.flush()

    assert save_attempts == 3
    assert waits == [1, 2]
    assert len(excinfo.value.failures) == 2
    assert all(
        failure.category is FailureCategory.TRANSIENT
        for failure in excinfo.value.failures
    )
    assert all(failure.preserved for failure in excinfo.value.failures)

    records = persistence.load_failures()
    assert len(records) == 2
    assert [record.sequence for record in records] == [1, 2]
    assert [record.event_key for record in records] == ["FAKE.0001", "FAKE.0002"]
    assert all(record.attempts == 3 for record in records)
    assert records[0].payload["order_id"] == "0001"
    async with session_factory() as session:
        assert await load_orders(session) == []

    monkeypatch.setattr(persistence_module, "save_orders", real_save_orders)
    result = await persistence.replay_failures()

    assert set(result.replayed) == {record.failure_id for record in records}
    assert result.manual_review == ()
    assert result.failed == ()
    assert persistence.load_failures() == []
    await persistence.flush()
    async with session_factory() as session:
        orders = await load_orders(session)
        assert [order.order_id for order in orders] == ["0001", "0002"]


async def test_commit_response_lost_after_commit_is_confirmed_by_readback(
    bus: EventBus,
    persistence: PersistenceService,
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_commit = AsyncSession.commit
    commit_calls = 0

    async def commit_then_raise(self: AsyncSession) -> None:
        nonlocal commit_calls
        commit_calls += 1
        await real_commit(self)
        if commit_calls == 1:
            raise make_operational_error("response lost after commit")

    monkeypatch.setattr(AsyncSession, "commit", commit_then_raise)

    await bus.publish(Topics.ORDER, make_order())
    await bus.publish(Topics.TRADE, make_trade())
    await persistence.flush()

    assert commit_calls == 1
    assert persistence.load_failures() == []
    async with session_factory() as session:
        assert await get_order(session, "FAKE.0001") is not None
        trades = await load_trades(session)
        assert len(trades) == 1
        assert trades[0].trade_key == "FAKE.T001"


async def test_commit_response_lost_with_trade_dedup_keeps_one_row(
    bus: EventBus,
    persistence: PersistenceService,
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_commit = AsyncSession.commit
    commit_calls = 0

    async def commit_then_raise(self: AsyncSession) -> None:
        nonlocal commit_calls
        commit_calls += 1
        await real_commit(self)
        if commit_calls == 1:
            raise make_operational_error("connection reset")

    monkeypatch.setattr(AsyncSession, "commit", commit_then_raise)

    await bus.publish(Topics.TRADE, make_trade())
    await persistence.flush()
    # 再来一次重复回报：仍被 trade_key 去重
    await bus.publish(Topics.TRADE, replace(make_trade(), price=9999))
    await persistence.flush()

    async with session_factory() as session:
        trades = await load_trades(session)
        assert len(trades) == 1
        assert trades[0].price == 3500


async def test_unknown_commit_outcome_is_preserved_without_blind_retry(
    bus: EventBus,
    persistence: PersistenceService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_save_orders = persistence_module.save_orders
    save_calls = 0

    async def counting_save_orders(session: AsyncSession, orders: object) -> None:
        nonlocal save_calls
        save_calls += 1
        await real_save_orders(session, orders)  # type: ignore[arg-type]

    async def commit_raises(self: AsyncSession) -> None:
        raise make_operational_error("connection lost during commit")

    async def readback_fails(session: AsyncSession, order_key: str) -> None:
        raise make_operational_error("database still down")

    monkeypatch.setattr(persistence_module, "save_orders", counting_save_orders)
    monkeypatch.setattr(AsyncSession, "commit", commit_raises)
    monkeypatch.setattr(persistence_module, "get_order", readback_fails)

    await bus.publish(Topics.ORDER, make_order())

    with pytest.raises(PersistenceError) as excinfo:
        await persistence.flush()

    assert save_calls == 1
    assert len(excinfo.value.failures) == 1
    assert excinfo.value.failures[0].category is FailureCategory.OUTCOME_UNKNOWN
    assert excinfo.value.failures[0].attempts == 1
    records = persistence.load_failures()
    assert len(records) == 1
    assert records[0].category is FailureCategory.OUTCOME_UNKNOWN
    assert records[0].attempts == 1


async def test_invalid_event_is_isolated_without_losing_valid_events(
    bus: EventBus,
    persistence: PersistenceService,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    valid_before = make_order("0001")
    invalid = replace(
        make_order("0002"),
        datetime=datetime(2024, 1, 2, 9, 0),  # naive 时间触发永久数据错误
    )
    valid_after = make_order("0003")
    trade = make_trade()

    await bus.publish(Topics.ORDER, valid_before)
    await bus.publish(Topics.ORDER, invalid)
    await bus.publish(Topics.ORDER, valid_after)
    await bus.publish(Topics.TRADE, trade)

    with pytest.raises(PersistenceError) as excinfo:
        await persistence.flush()

    assert len(excinfo.value.failures) == 1
    failure = excinfo.value.failures[0]
    assert failure.category is FailureCategory.DATA_ERROR
    assert failure.event_key == "FAKE.0002"

    async with session_factory() as session:
        orders = await load_orders(session)
        assert [order.order_id for order in orders] == ["0001", "0003"]
        assert await get_trade(session, "FAKE.T001") == trade

    records = persistence.load_failures()
    assert len(records) == 1
    assert records[0].event_key == "FAKE.0002"
    assert records[0].category is FailureCategory.DATA_ERROR
    assert records[0].payload["order_id"] == "0002"
    assert records[0].payload["datetime"] == "2024-01-02T09:00:00"


async def test_same_batch_duplicate_keys_follow_order_semantics(
    bus: EventBus,
    persistence: PersistenceService,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    old_order = make_order("0001", status=Status.NOTTRADED)
    new_order = replace(old_order, status=Status.ALLTRADED, traded=2)
    trade = make_trade()
    duplicate_trade = replace(trade, price=9999)

    await bus.publish(Topics.ORDER, old_order)
    await bus.publish(Topics.ORDER, new_order)
    await bus.publish(Topics.TRADE, trade)
    await bus.publish(Topics.TRADE, duplicate_trade)
    await persistence.flush()

    async with session_factory() as session:
        assert await get_order(session, "FAKE.0001") == new_order
        assert await get_trade(session, "FAKE.T001") == trade


async def test_replaying_old_failed_snapshot_does_not_overwrite_newer_state(
    bus: EventBus,
    persistence: PersistenceService,
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_save_orders = persistence_module.save_orders

    async def failing_save(session: AsyncSession, orders: object) -> None:
        raise make_operational_error("database down")

    async def no_wait(attempt: int) -> None:
        return None

    monkeypatch.setattr(persistence_module, "save_orders", failing_save)
    monkeypatch.setattr(persistence, "_wait_before_retry", no_wait)

    old_order = make_order("0001", status=Status.NOTTRADED)
    await bus.publish(Topics.ORDER, old_order)
    with pytest.raises(PersistenceError):
        await persistence.flush()

    monkeypatch.setattr(persistence_module, "save_orders", real_save_orders)
    newer = replace(old_order, status=Status.ALLTRADED, traded=2)
    await bus.publish(Topics.ORDER, newer)
    with pytest.raises(PersistenceError):
        await persistence.flush()

    async with session_factory() as session:
        assert await get_order(session, "FAKE.0001") == newer

    result = await persistence.replay_failures()

    assert result.replayed == ()
    assert len(result.manual_review) == 1
    async with session_factory() as session:
        assert await get_order(session, "FAKE.0001") == newer

    records = persistence.load_failures()
    assert [record.failure_id for record in records] == list(result.manual_review)
    assert await persistence.confirm_failure(records[0].failure_id) is True
    assert await persistence.confirm_failure(records[0].failure_id) is False
    await persistence.flush()


async def test_failure_file_write_failure_reports_unsaved_state(
    bus: EventBus,
    persistence: PersistenceService,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def always_fail(session: AsyncSession, orders: object) -> None:
        raise make_operational_error("database down")

    async def no_wait(attempt: int) -> None:
        return None

    def failing_upsert(records: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(persistence_module, "save_orders", always_fail)
    monkeypatch.setattr(persistence, "_wait_before_retry", no_wait)
    monkeypatch.setattr(FailureStore, "upsert", failing_upsert)

    secret_order = replace(make_order(), reference="TOP-SECRET-REF")
    with caplog.at_level(
        logging.ERROR, logger="app.services.trading.persistence"
    ):
        await bus.publish(Topics.ORDER, secret_order)
        with pytest.raises(PersistenceError) as excinfo:
            await persistence.flush()

    assert len(excinfo.value.failures) == 1
    assert excinfo.value.failures[0].preserved is False
    assert "未保存" in str(excinfo.value)
    assert "TOP-SECRET-REF" not in caplog.text
    assert "保留文件写入失败" in caplog.text

    with pytest.raises(PersistenceError):
        await asyncio.wait_for(persistence.stop(), timeout=1)
    with pytest.raises(PersistenceError):
        await asyncio.wait_for(persistence.stop(), timeout=1)


async def test_cancelled_stop_cleans_worker_without_deadlock(
    bus: EventBus,
    session_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = PersistenceService(
        bus,
        session_factory,
        failure_path=tmp_path / "failures.json",
    )
    entered_save = asyncio.Event()
    release_save = asyncio.Event()

    async def blocking_save(session: AsyncSession, orders: object) -> None:
        entered_save.set()
        await release_save.wait()

    monkeypatch.setattr(persistence_module, "save_orders", blocking_save)

    await bus.publish(Topics.ORDER, make_order())
    await asyncio.wait_for(entered_save.wait(), timeout=1)

    stop_task = asyncio.create_task(service.stop())
    await asyncio.sleep(0)
    stop_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(stop_task, timeout=1)

    # 取消调用者不能取消尚未提交的写入。
    assert service._worker is not None
    release_save.set()
    await asyncio.wait_for(service.stop(), timeout=1)
    assert service._worker is None


async def test_queue_backpressure_unblocks_and_repeated_stop_is_safe(
    bus: EventBus,
    session_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(persistence_module, "_QUEUE_SIZE", 2)
    service = PersistenceService(
        bus,
        session_factory,
        failure_path=tmp_path / "failures.json",
    )
    real_save_orders = persistence_module.save_orders
    entered_save = asyncio.Event()
    release_save = asyncio.Event()

    async def blocking_save(session: AsyncSession, orders: object) -> None:
        entered_save.set()
        await release_save.wait()
        await real_save_orders(session, orders)  # type: ignore[arg-type]

    monkeypatch.setattr(persistence_module, "save_orders", blocking_save)

    await bus.publish(Topics.ORDER, make_order("0001"))
    await asyncio.wait_for(entered_save.wait(), timeout=1)
    await bus.publish(Topics.ORDER, make_order("0002"))
    await bus.publish(Topics.ORDER, make_order("0003"))

    blocked_publish = asyncio.create_task(
        bus.publish(Topics.ORDER, make_order("0004"))
    )
    await asyncio.sleep(0)
    assert not blocked_publish.done()

    release_save.set()
    await asyncio.wait_for(blocked_publish, timeout=1)
    await asyncio.wait_for(service.flush(), timeout=1)
    await asyncio.wait_for(service.stop(), timeout=1)
    await asyncio.wait_for(service.stop(), timeout=1)

    async with session_factory() as session:
        orders = await load_orders(session)
        assert len(orders) == 4


# ---------------------------------------------------------------------------- 失败文件本身


def make_failure_record(
    *,
    sequence: int = 1,
    order_id: str = "0001",
    attempts: int = 3,
) -> FailureRecord:
    payload = {
        "gateway_name": "FAKE",
        "symbol": "rb2410",
        "exchange": "XSGE",
        "order_id": order_id,
        "type": "LIMIT",
        "direction": "LONG",
        "offset": "OPEN",
        "price": 3500,
        "volume": 2,
        "traded": 0,
        "status": "NOTTRADED",
        "datetime": "2024-01-02T09:00:00+00:00",
        "reference": "",
    }
    return FailureRecord(
        failure_id=build_failure_id(
            sequence=sequence,
            topic=Topics.ORDER.name,
            event_key=f"FAKE.{order_id}",
            payload=payload,
        ),
        sequence=sequence,
        topic=Topics.ORDER.name,
        event_key=f"FAKE.{order_id}",
        category=FailureCategory.TRANSIENT,
        attempts=attempts,
        message="OperationalError: database unavailable",
        payload=payload,
        recorded_at=datetime(2024, 1, 2, 9, 0, tzinfo=UTC),
    )


async def test_failure_store_atomic_write_dedup_and_failure_recovery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "failures.json"
    store = FailureStore(path)
    first = make_failure_record()

    store.upsert([first])
    assert [record.failure_id for record in store.load()] == [first.failure_id]

    updated = replace(first, attempts=5)
    store.upsert([updated])
    records = store.load()
    assert len(records) == 1
    assert records[0].attempts == 5
    assert records[0].recorded_at == first.recorded_at

    original_replace = os.replace

    def failing_replace(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(persistence_failures_module.os, "replace", failing_replace)
    second = make_failure_record(sequence=2, order_id="0002")
    with pytest.raises(OSError):
        store.upsert([second])
    assert [record.attempts for record in store.load()] == [5]
    assert not [item for item in tmp_path.iterdir() if item.name.endswith(".tmp")]

    monkeypatch.setattr(persistence_failures_module.os, "replace", original_replace)
    store.upsert([second])
    assert [record.sequence for record in store.load()] == [1, 2]
    assert store.remove({first.failure_id})[0].sequence == 2


async def test_failure_store_rejects_corrupted_file(tmp_path: Path) -> None:
    path = tmp_path / "failures.json"
    path.write_text("{not-json", encoding="utf-8")
    with pytest.raises(FailureStoreError):
        FailureStore(path).load()

    path.write_text('{"version": 1, "records": [{}]}', encoding="utf-8")
    with pytest.raises(FailureStoreError):
        FailureStore(path).load()


async def test_replay_supports_all_event_types(
    bus: EventBus,
    persistence: PersistenceService,
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_save_contracts = persistence_module.save_contracts

    async def failing_save_contracts(session: AsyncSession, contracts: object) -> None:
        raise make_operational_error("database down")

    async def no_wait(attempt: int) -> None:
        return None

    monkeypatch.setattr(persistence_module, "save_contracts", failing_save_contracts)
    monkeypatch.setattr(persistence, "_wait_before_retry", no_wait)

    events = {
        "order": make_order(),
        "trade": make_trade(),
        "position": make_position(),
        "account": make_account(),
        "contract": make_contract(),
        "quote": make_quote(),
    }
    for topic, event in (
        (Topics.ORDER, events["order"]),
        (Topics.TRADE, events["trade"]),
        (Topics.POSITION, events["position"]),
        (Topics.ACCOUNT, events["account"]),
        (Topics.CONTRACT, events["contract"]),
        (Topics.QUOTE, events["quote"]),
    ):
        await bus.publish(topic, event)

    with pytest.raises(PersistenceError):
        await persistence.flush()
    records = persistence.load_failures()
    assert len(records) == 6

    monkeypatch.setattr(persistence_module, "save_contracts", real_save_contracts)
    result = await persistence.replay_failures()
    assert len(result.replayed) == 6
    assert result.remaining == 0

    async with session_factory() as session:
        assert await get_order(session, "FAKE.0001") == events["order"]
        assert await get_trade(session, "FAKE.T001") == events["trade"]
        assert await get_position(session, "FAKE.rb2410.XSGE.LONG") == events["position"]
        assert await get_account(session, "FAKE.ACC001") == events["account"]
        assert await get_contract(session, "IO2412.CCFX") == events["contract"]
        assert await get_quote(session, "FAKE.Q001") == events["quote"]
