"""交易数据持久化订阅：把事件总线上的控制事件批量写入数据库。

来源：vnpy 4.5.0 ``vnpy/trader/database.py`` 与各网关 / 引擎的落库调用
（MIT License，© Xiaoyou Chen）。原版由各调用方（``MainEngine`` / ``OmsEngine`` /
界面）在合适的时机手动调用 ``save_*``；这里改为**订阅事件总线**的独立服务：

- 订阅 ``ORDER`` / ``TRADE`` / ``POSITION`` / ``ACCOUNT`` / ``CONTRACT`` / ``QUOTE``；
- 事件先进入有界队列，后台任务按批取用**独立会话**写入（成交 insert-ignore、
  其余 upsert），不阻塞发布方的事件循环；
- 队列满时 ``await put`` 形成背压：交易链路不允许静默丢事件；
- 瞬时写库故障在原批次内有限退避重试（最多 3 次尝试，含首次，每次新会话并回滚释放
  失败事务）；确定回滚的数据错误按原顺序二分隔离坏事件，不牵连同批合法事件；
- 提交调用抛错但结果未知时先读回核对，不能核对则不盲目重试，按未知结果保留；
- 重试耗尽 / 坏事件 / 结果未知的事件写入与主库独立的本地失败文件
  （``Settings.persistence_failure_file``，原子写入、按事件标识去重），可查询、重放、
  人工确认；普通日志只输出脱敏摘要，不打印完整事件载荷；
- 每批结果记录为提交成功 / 失败已保留 / 提交结果未知 / 保留失败；只有确认提交才算
  写库成功。未解决失败摘要由 ``flush`` 与 ``stop`` 向调用方报告，即使报告失败也完成
  退订与后台任务收尾；
- 历史 bar / tick 不走事件总线（行情走独立数据平面，事件载荷契约仍是草稿），
  由数据源导入路径直接写 Parquet 行情库（``services/market_store.py``）；Tick 落盘
  尚未实现。

前提：事件里的时间必须是 aware（仓储边界规则）。网关 / 数据源适配器负责在入口把交易所
本地时间转成 UTC；当前 Fake 测试数据已是 aware。

服务自身不创建表；表结构由 `backend/schema.sql` 定义。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

from sqlalchemy.exc import (
    DataError,
    DisconnectionError,
    IntegrityError,
    InterfaceError,
    NotSupportedError,
    OperationalError,
    ProgrammingError,
    StatementError,
)
from sqlalchemy.exc import TimeoutError as SQLAlchemyTimeoutError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.core.events import Event, EventBus, EventTopic, Topics
from app.crud.trading import (
    get_account,
    get_contract,
    get_order,
    get_position,
    get_quote,
    get_trade,
    insert_missing_event,
    save_accounts,
    save_contracts,
    save_orders,
    save_positions,
    save_quotes,
    save_trades,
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
from app.services.trading.persistence_failures import (
    FailureCategory,
    FailureRecord,
    FailureStore,
    build_failure_id,
)

__all__ = [
    "BatchStatus",
    "FailureCategory",
    "FailureRecord",
    "FailureStore",
    "PersistenceError",
    "PersistenceFailure",
    "PersistenceService",
    "ReplayResult",
]

logger = logging.getLogger(__name__)

#: 队列上限。控制面事件速率低，1000 足够吸收突发；满时发布方等待（背压）。
_QUEUE_SIZE = 1_000
#: 单次事务最多处理的队列项数，避免一批过大导致事务过长。
_BATCH_SIZE = 100
#: 同一批次（含首次）最多尝试次数。
_MAX_ATTEMPTS = 3
#: 重试退避基数与上限（秒）；单测可替换 ``_wait_before_retry``。
_RETRY_BASE_DELAY = 0.05
_RETRY_MAX_DELAY = 0.5

_TOPICS: tuple[EventTopic, ...] = (
    Topics.ORDER,
    Topics.TRADE,
    Topics.POSITION,
    Topics.ACCOUNT,
    Topics.CONTRACT,
    Topics.QUOTE,
)

_SNAPSHOT_TOPICS: frozenset[str] = frozenset(
    {
        Topics.ORDER.name,
        Topics.POSITION.name,
        Topics.ACCOUNT.name,
        Topics.CONTRACT.name,
        Topics.QUOTE.name,
    }
)


class BatchStatus(StrEnum):
    """单批 / 单切片处理结果。只有 ``committed`` 算写库成功。"""

    COMMITTED = "committed"
    FAILURE_PRESERVED = "failure_preserved"
    OUTCOME_UNKNOWN = "outcome_unknown"
    PRESERVATION_FAILED = "preservation_failed"


@dataclass(frozen=True, slots=True)
class PersistenceFailure:
    """未解决失败的调用方可见摘要（不含完整载荷）。"""

    failure_id: str
    sequence: int
    topic: str
    event_key: str
    category: FailureCategory
    attempts: int
    preserved: bool
    message: str

    @property
    def status(self) -> BatchStatus:
        """该事件对应的结果状态。"""
        if not self.preserved:
            return BatchStatus.PRESERVATION_FAILED
        if self.category is FailureCategory.OUTCOME_UNKNOWN:
            return BatchStatus.OUTCOME_UNKNOWN
        return BatchStatus.FAILURE_PRESERVED


@dataclass(frozen=True, slots=True)
class ReplayResult:
    """失败记录重放结果。"""

    replayed: tuple[str, ...]
    manual_review: tuple[str, ...]
    failed: tuple[str, ...]

    @property
    def remaining(self) -> int:
        """仍需处理（人工核对或重放失败）的记录数。"""
        return len(self.manual_review) + len(self.failed)


class PersistenceError(RuntimeError):
    """存在未解决持久化失败（事件未落库或结果未知），由 flush / stop 抛出。"""

    def __init__(self, failures: Sequence[PersistenceFailure]) -> None:
        self.failures = tuple(
            sorted(failures, key=lambda item: (item.sequence, item.failure_id))
        )
        details = [
            f"seq={failure.sequence} topic={failure.topic} key={failure.event_key} "
            f"category={failure.category.value} attempts={failure.attempts} "
            f"{'已保留' if failure.preserved else '未保存'}"
            for failure in self.failures[:5]
        ]
        suffix = (
            f" 等共 {len(self.failures)} 条" if len(self.failures) > 5 else ""
        )
        super().__init__(
            "交易数据持久化存在未解决失败：" + "；".join(details) + suffix
        )


@dataclass(frozen=True, slots=True)
class _QueueItem:
    sequence: int
    topic: EventTopic
    data: object

    @property
    def topic_name(self) -> str:
        return self.topic.name


class _WriteAttemptError(Exception):
    """单次写库尝试失败，携带原始异常与失败阶段。"""

    def __init__(self, original: Exception, phase: Literal["pre_commit", "commit"]) -> None:
        super().__init__(type(original).__name__)
        self.original = original
        self.phase = phase


_TRANSIENT_ERRORS: tuple[type[BaseException], ...] = (
    OperationalError,
    InterfaceError,
    DisconnectionError,
    SQLAlchemyTimeoutError,
    TimeoutError,
    ConnectionError,
    OSError,
)

_DATA_ERRORS: tuple[type[BaseException], ...] = (
    DataError,
    IntegrityError,
    ProgrammingError,
    NotSupportedError,
    StatementError,
    ValueError,
    TypeError,
    OverflowError,
    LookupError,
    AttributeError,
)


def _is_transient_error(exc: BaseException) -> bool:
    return isinstance(exc, _TRANSIENT_ERRORS)


def _is_data_error(exc: BaseException) -> bool:
    if _is_transient_error(exc):
        return False
    return isinstance(exc, _DATA_ERRORS)


def _error_summary(exc: BaseException, *, limit: int = 200) -> str:
    """截断错误文本，供失败记录说明原因；日志中不输出该文本。"""
    text = " ".join(str(exc).split())
    if len(text) > limit:
        text = text[:limit] + "..."
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


def _supported_event(topic_name: str, data: object) -> bool:
    if topic_name == Topics.ORDER.name:
        return isinstance(data, OrderData)
    if topic_name == Topics.TRADE.name:
        return isinstance(data, TradeData)
    if topic_name == Topics.POSITION.name:
        return isinstance(data, PositionData)
    if topic_name == Topics.ACCOUNT.name:
        return isinstance(data, AccountData)
    if topic_name == Topics.CONTRACT.name:
        return isinstance(data, ContractData)
    if topic_name == Topics.QUOTE.name:
        return isinstance(data, QuoteData)
    return False


def _event_key(topic_name: str, data: object) -> str:
    if isinstance(data, OrderData):
        return data.order_key
    if isinstance(data, TradeData):
        return data.trade_key
    if isinstance(data, PositionData):
        return data.position_key
    if isinstance(data, AccountData):
        return data.account_key
    if isinstance(data, ContractData):
        return data.instrument_key
    if isinstance(data, QuoteData):
        return data.quote_key
    raise TypeError(f"不支持的事件载荷：topic={topic_name} type={type(data).__name__}")


def _dedupe_items(items: Sequence[_QueueItem]) -> list[_QueueItem]:
    """同批同键去重：快照保留最后一条，成交保留第一条（不可变事实）。"""
    first_index: dict[tuple[str, str], int] = {}
    last_index: dict[tuple[str, str], int] = {}
    for index, item in enumerate(items):
        identity = (item.topic_name, _event_key(item.topic_name, item.data))
        if item.topic_name in _SNAPSHOT_TOPICS:
            last_index[identity] = index
        else:
            first_index.setdefault(identity, index)
    keep = set(first_index.values()) | set(last_index.values())
    return [item for index, item in enumerate(items) if index in keep]


# ---------------------------------------------------------------------------- 载荷编解码


def _encode_datetime(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        return value.isoformat()
    return value.astimezone(UTC).isoformat()


def _decode_datetime(value: object) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("datetime 必须是字符串或 null")
    return datetime.fromisoformat(value)


def _require_str(payload: dict[str, Any], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str):
        raise ValueError(f"字段 {key} 必须是字符串")
    return value


def _optional_str(payload: dict[str, Any], key: str) -> str | None:
    value = payload.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"字段 {key} 必须是字符串或 null")
    return value


def _require_float(payload: dict[str, Any], key: str) -> float:
    value = payload.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"字段 {key} 必须是数值")
    return float(value)


def _optional_float(payload: dict[str, Any], key: str) -> float | None:
    value = payload.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"字段 {key} 必须是数值或 null")
    return float(value)


def _require_int(payload: dict[str, Any], key: str) -> int:
    value = payload.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"字段 {key} 必须是整数")
    return value


def _require_bool(payload: dict[str, Any], key: str) -> bool:
    value = payload.get(key)
    if not isinstance(value, bool):
        raise ValueError(f"字段 {key} 必须是布尔值")
    return value


def _serialize_payload(topic_name: str, data: object) -> dict[str, Any]:
    """把领域事件转为最小恢复载荷（枚举为机器码，时间为 ISO 字符串）。"""
    if topic_name == Topics.ORDER.name and isinstance(data, OrderData):
        return {
            "gateway_name": data.gateway_name,
            "symbol": data.symbol,
            "exchange": data.exchange.value,
            "order_id": data.order_id,
            "type": data.type.value,
            "direction": data.direction.value if data.direction is not None else None,
            "offset": data.offset.value,
            "price": data.price,
            "volume": data.volume,
            "traded": data.traded,
            "status": data.status.value,
            "datetime": _encode_datetime(data.datetime),
            "reference": data.reference,
        }
    if topic_name == Topics.TRADE.name and isinstance(data, TradeData):
        return {
            "gateway_name": data.gateway_name,
            "symbol": data.symbol,
            "exchange": data.exchange.value,
            "order_id": data.order_id,
            "trade_id": data.trade_id,
            "direction": data.direction.value if data.direction is not None else None,
            "offset": data.offset.value,
            "price": data.price,
            "volume": data.volume,
            "datetime": _encode_datetime(data.datetime),
        }
    if topic_name == Topics.POSITION.name and isinstance(data, PositionData):
        return {
            "gateway_name": data.gateway_name,
            "symbol": data.symbol,
            "exchange": data.exchange.value,
            "direction": data.direction.value,
            "volume": data.volume,
            "frozen": data.frozen,
            "price": data.price,
            "pnl": data.pnl,
            "yd_volume": data.yd_volume,
        }
    if topic_name == Topics.ACCOUNT.name and isinstance(data, AccountData):
        return {
            "gateway_name": data.gateway_name,
            "account_id": data.account_id,
            "balance": data.balance,
            "frozen": data.frozen,
        }
    if topic_name == Topics.CONTRACT.name and isinstance(data, ContractData):
        return {
            "gateway_name": data.gateway_name,
            "symbol": data.symbol,
            "exchange": data.exchange.value,
            "name": data.name,
            "product": data.product.value,
            "size": data.size,
            "pricetick": data.pricetick,
            "min_volume": data.min_volume,
            "max_volume": data.max_volume,
            "stop_supported": data.stop_supported,
            "net_position": data.net_position,
            "history_data": data.history_data,
            "option_strike": data.option_strike,
            "option_underlying_key": data.option_underlying_key,
            "option_type": (
                data.option_type.value if data.option_type is not None else None
            ),
            "option_listed": _encode_datetime(data.option_listed),
            "option_expiry": _encode_datetime(data.option_expiry),
            "option_portfolio": data.option_portfolio,
            "option_index": data.option_index,
        }
    if topic_name == Topics.QUOTE.name and isinstance(data, QuoteData):
        return {
            "gateway_name": data.gateway_name,
            "symbol": data.symbol,
            "exchange": data.exchange.value,
            "quote_id": data.quote_id,
            "bid_price": data.bid_price,
            "bid_volume": data.bid_volume,
            "ask_price": data.ask_price,
            "ask_volume": data.ask_volume,
            "bid_offset": data.bid_offset.value,
            "ask_offset": data.ask_offset.value,
            "status": data.status.value,
            "datetime": _encode_datetime(data.datetime),
            "reference": data.reference,
        }
    raise ValueError(f"不支持的事件主题或载荷：topic={topic_name}")


def _deserialize_payload(topic_name: str, payload: dict[str, Any]) -> object:
    """从最小恢复载荷还原领域事件；字段缺失或非法时抛 ``ValueError`` / ``TypeError``。"""
    if topic_name == Topics.ORDER.name:
        direction = _optional_str(payload, "direction")
        return OrderData(
            gateway_name=_require_str(payload, "gateway_name"),
            symbol=_require_str(payload, "symbol"),
            exchange=Exchange(_require_str(payload, "exchange")),
            order_id=_require_str(payload, "order_id"),
            type=OrderType(_require_str(payload, "type")),
            direction=Direction(direction) if direction is not None else None,
            offset=Offset(_require_str(payload, "offset")),
            price=_require_float(payload, "price"),
            volume=_require_float(payload, "volume"),
            traded=_require_float(payload, "traded"),
            status=Status(_require_str(payload, "status")),
            datetime=_decode_datetime(payload.get("datetime")),
            reference=_require_str(payload, "reference"),
        )
    if topic_name == Topics.TRADE.name:
        direction = _optional_str(payload, "direction")
        return TradeData(
            gateway_name=_require_str(payload, "gateway_name"),
            symbol=_require_str(payload, "symbol"),
            exchange=Exchange(_require_str(payload, "exchange")),
            order_id=_require_str(payload, "order_id"),
            trade_id=_require_str(payload, "trade_id"),
            direction=Direction(direction) if direction is not None else None,
            offset=Offset(_require_str(payload, "offset")),
            price=_require_float(payload, "price"),
            volume=_require_float(payload, "volume"),
            datetime=_decode_datetime(payload.get("datetime")),
        )
    if topic_name == Topics.POSITION.name:
        return PositionData(
            gateway_name=_require_str(payload, "gateway_name"),
            symbol=_require_str(payload, "symbol"),
            exchange=Exchange(_require_str(payload, "exchange")),
            direction=Direction(_require_str(payload, "direction")),
            volume=_require_float(payload, "volume"),
            frozen=_require_float(payload, "frozen"),
            price=_require_float(payload, "price"),
            pnl=_require_float(payload, "pnl"),
            yd_volume=_require_float(payload, "yd_volume"),
        )
    if topic_name == Topics.ACCOUNT.name:
        return AccountData(
            gateway_name=_require_str(payload, "gateway_name"),
            account_id=_require_str(payload, "account_id"),
            balance=_require_float(payload, "balance"),
            frozen=_require_float(payload, "frozen"),
        )
    if topic_name == Topics.CONTRACT.name:
        option_type = _optional_str(payload, "option_type")
        return ContractData(
            gateway_name=_require_str(payload, "gateway_name"),
            symbol=_require_str(payload, "symbol"),
            exchange=Exchange(_require_str(payload, "exchange")),
            name=_require_str(payload, "name"),
            product=Product(_require_str(payload, "product")),
            size=_require_float(payload, "size"),
            pricetick=_require_float(payload, "pricetick"),
            min_volume=_require_float(payload, "min_volume"),
            max_volume=_optional_float(payload, "max_volume"),
            stop_supported=_require_bool(payload, "stop_supported"),
            net_position=_require_bool(payload, "net_position"),
            history_data=_require_bool(payload, "history_data"),
            option_strike=_optional_float(payload, "option_strike"),
            option_underlying_key=_optional_str(payload, "option_underlying_key"),
            option_type=OptionType(option_type) if option_type is not None else None,
            option_listed=_decode_datetime(payload.get("option_listed")),
            option_expiry=_decode_datetime(payload.get("option_expiry")),
            option_portfolio=_optional_str(payload, "option_portfolio"),
            option_index=_optional_str(payload, "option_index"),
        )
    if topic_name == Topics.QUOTE.name:
        return QuoteData(
            gateway_name=_require_str(payload, "gateway_name"),
            symbol=_require_str(payload, "symbol"),
            exchange=Exchange(_require_str(payload, "exchange")),
            quote_id=_require_str(payload, "quote_id"),
            bid_price=_require_float(payload, "bid_price"),
            bid_volume=_require_int(payload, "bid_volume"),
            ask_price=_require_float(payload, "ask_price"),
            ask_volume=_require_int(payload, "ask_volume"),
            bid_offset=Offset(_require_str(payload, "bid_offset")),
            ask_offset=Offset(_require_str(payload, "ask_offset")),
            status=Status(_require_str(payload, "status")),
            datetime=_decode_datetime(payload.get("datetime")),
            reference=_require_str(payload, "reference"),
        )
    raise ValueError(f"不支持的事件主题：{topic_name}")


# ---------------------------------------------------------------------------- 服务


class PersistenceService:
    """把控制事件批量写入数据库的订阅者。

    用法（组合根在 lifespan 中创建并注入）::

        persistence = PersistenceService(event_bus, session_factory)
        # 事件到达后自动开始后台写入
        ...
        await persistence.flush()   # 等待已入队事件写完；有未解决失败时抛错
        await persistence.stop()    # 退订并收尾；有未解决失败时同样抛错

    非线程安全；所有方法在事件循环内调用。后台任务懒启动：第一条事件到达时创建，
    ``stop`` 后不再启动。
    """

    def __init__(
        self,
        event_bus: EventBus,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        failure_path: Path | None = None,
    ) -> None:
        self._event_bus = event_bus
        self._session_factory = session_factory
        if failure_path is None:
            failure_path = get_settings().persistence_failure_file
        self._failure_store = FailureStore(failure_path)
        self._failure_lock = asyncio.Lock()

        self._queue: asyncio.Queue[_QueueItem] = asyncio.Queue(maxsize=_QUEUE_SIZE)
        self._worker: asyncio.Task[None] | None = None
        self._stopped = False
        self._drain_task: asyncio.Task[None] | None = None
        self._next_sequence = 0
        self._unresolved: dict[str, PersistenceFailure] = {}

        for topic in _TOPICS:
            event_bus.subscribe(topic, self._enqueue)

    @property
    def failure_path(self) -> Path:
        """失败记录文件路径（只读）。"""
        return self._failure_store.path

    # ------------------------------------------------------------------ 事件入口

    async def _enqueue(self, event: Event) -> None:
        """把事件放入队列；队列满时等待（对发布方形成背压）。"""
        if self._stopped:
            return

        self._ensure_worker()
        self._next_sequence += 1
        item = _QueueItem(self._next_sequence, event.topic.unscoped, event.data)
        await self._queue.put(item)

    def _ensure_worker(self) -> None:
        if self._worker is None or self._worker.done():
            self._worker = asyncio.create_task(
                self._run(),
                name="trading-persistence",
            )

    # ------------------------------------------------------------------ 后台写入

    async def _run(self) -> None:
        while True:
            first = await self._queue.get()
            batch: list[_QueueItem] = [first]

            while len(batch) < _BATCH_SIZE:
                try:
                    batch.append(self._queue.get_nowait())
                except asyncio.QueueEmpty:
                    break

            try:
                await self._process_batch(batch)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 保底：意外错误也不能静默丢事件
                logger.error(
                    "交易数据持久化批次异常：batch_size=%s error=%s",
                    len(batch),
                    type(exc).__name__,
                )
                supported = [
                    item
                    for item in batch
                    if _supported_event(item.topic_name, item.data)
                ]
                if supported:
                    await self._preserve(
                        supported,
                        category=FailureCategory.OUTCOME_UNKNOWN,
                        attempts=0,
                        error=exc,
                    )
            finally:
                for _ in batch:
                    self._queue.task_done()

    async def _process_batch(self, batch: Sequence[_QueueItem]) -> None:
        supported: list[_QueueItem] = []
        for item in batch:
            if _supported_event(item.topic_name, item.data):
                supported.append(item)
            else:
                logger.warning(
                    "忽略无法持久化的事件：topic=%s actual=%s",
                    item.topic,
                    type(item.data).__name__,
                )

        if not supported:
            return

        deduped = _dedupe_items(supported)
        status = await self._process_slice(deduped, prior_attempts=0)
        logger.info(
            "交易数据持久化批次结束：received=%s candidates=%s status=%s",
            len(batch),
            len(deduped),
            status.value,
        )

    async def _process_slice(
        self,
        items: Sequence[_QueueItem],
        *,
        prior_attempts: int,
    ) -> BatchStatus:
        attempts = prior_attempts
        while True:
            attempts += 1
            try:
                await self._attempt_write(items)
                return BatchStatus.COMMITTED
            except _WriteAttemptError as error:
                exc = error.original

                if error.phase == "commit" and not _is_transient_error(exc):
                    if _is_data_error(exc):
                        return await self._handle_data_error(
                            items, attempts=attempts, error=exc
                        )
                    return await self._handle_unknown_commit(
                        items, attempts=attempts, error=exc
                    )

                if _is_data_error(exc):
                    return await self._handle_data_error(
                        items, attempts=attempts, error=exc
                    )

                if error.phase == "commit":
                    # 瞬时连接错误发生在提交阶段：提交结果未知，先读回核对。
                    return await self._handle_unknown_commit(
                        items, attempts=attempts, error=exc
                    )

                if attempts < _MAX_ATTEMPTS:
                    logger.warning(
                        "交易数据持久化瞬时失败，重试：count=%s attempt=%s/%s error=%s",
                        len(items),
                        attempts,
                        _MAX_ATTEMPTS,
                        type(exc).__name__,
                    )
                    await self._wait_before_retry(attempts)
                    continue

                return await self._preserve(
                    items,
                    category=FailureCategory.TRANSIENT,
                    attempts=attempts,
                    error=exc,
                )

    async def _handle_data_error(
        self,
        items: Sequence[_QueueItem],
        *,
        attempts: int,
        error: Exception,
    ) -> BatchStatus:
        if len(items) == 1:
            return await self._preserve(
                items,
                category=FailureCategory.DATA_ERROR,
                attempts=attempts,
                error=error,
            )

        midpoint = len(items) // 2
        left = await self._process_slice(
            items[:midpoint], prior_attempts=attempts
        )
        right = await self._process_slice(
            items[midpoint:], prior_attempts=attempts
        )
        return _merge_statuses((left, right))

    async def _handle_unknown_commit(
        self,
        items: Sequence[_QueueItem],
        *,
        attempts: int,
        error: Exception,
    ) -> BatchStatus:
        verdict = await self._verify_items(items)
        if verdict is True:
            logger.warning(
                "提交结果已通过读回确认：count=%s attempts=%s",
                len(items),
                attempts,
            )
            return BatchStatus.COMMITTED
        if verdict is None:
            return await self._preserve(
                items,
                category=FailureCategory.OUTCOME_UNKNOWN,
                attempts=attempts,
                error=error,
            )
        if attempts < _MAX_ATTEMPTS:
            logger.warning(
                "提交结果读回确认未生效，重试：count=%s attempt=%s/%s error=%s",
                len(items),
                attempts,
                _MAX_ATTEMPTS,
                type(error).__name__,
            )
            await self._wait_before_retry(attempts)
            return await self._process_slice(items, prior_attempts=attempts)
        return await self._preserve(
            items,
            category=FailureCategory.OUTCOME_UNKNOWN,
            attempts=attempts,
            error=error,
        )

    async def _attempt_write(
        self, items: Sequence[_QueueItem], *, insert_only: bool = False
    ) -> None:
        """用独立会话尝试写入一批事件；异常包装为带阶段的 ``_WriteAttemptError``。"""
        try:
            async with self._session_factory() as session:
                try:
                    if insert_only:
                        for item in items:
                            insert_missing_event(session, item.data)
                    else:
                        await self._write_session(session, items)
                except Exception as exc:
                    with contextlib.suppress(Exception):
                        await session.rollback()
                    raise _WriteAttemptError(exc, "pre_commit") from exc

                try:
                    await session.commit()
                except Exception as exc:
                    with contextlib.suppress(Exception):
                        await session.rollback()
                    raise _WriteAttemptError(exc, "commit") from exc
        except _WriteAttemptError:
            raise
        except Exception as exc:
            raise _WriteAttemptError(exc, "pre_commit") from exc

    async def _write_session(
        self,
        session: AsyncSession,
        items: Sequence[_QueueItem],
    ) -> None:
        orders: list[OrderData] = []
        trades: list[TradeData] = []
        positions: list[PositionData] = []
        accounts: list[AccountData] = []
        contracts: list[ContractData] = []
        quotes: list[QuoteData] = []

        for item in items:
            data = item.data
            if isinstance(data, OrderData):
                orders.append(data)
            elif isinstance(data, TradeData):
                trades.append(data)
            elif isinstance(data, PositionData):
                positions.append(data)
            elif isinstance(data, AccountData):
                accounts.append(data)
            elif isinstance(data, ContractData):
                contracts.append(data)
            elif isinstance(data, QuoteData):
                quotes.append(data)

        if contracts:
            await save_contracts(session, contracts)
        if orders:
            await save_orders(session, orders)
        if trades:
            await save_trades(session, trades)
        if positions:
            await save_positions(session, positions)
        if accounts:
            await save_accounts(session, accounts)
        if quotes:
            await save_quotes(session, quotes)

    async def _wait_before_retry(self, attempt: int) -> None:
        """有界指数退避；单测可替换此方法跳过等待。"""
        delay = min(_RETRY_BASE_DELAY * (2 ** (attempt - 1)), _RETRY_MAX_DELAY)
        await asyncio.sleep(delay)

    # ------------------------------------------------------------------ 读回核对

    async def _verify_items(self, items: Sequence[_QueueItem]) -> bool | None:
        """核对一批事件在库中的状态。

        返回 ``True`` 表示全部已生效，``False`` 表示确认全部未生效，``None`` 表示
        无法核对或只有部分生效（结果未知，禁止盲目重试）。
        """
        try:
            async with self._session_factory() as session:
                matched = 0
                for item in items:
                    if await self._item_present(session, item):
                        matched += 1
        except Exception as exc:  # noqa: BLE001 - 读回失败视为无法核对
            logger.warning(
                "提交结果读回核对失败：count=%s error=%s",
                len(items),
                type(exc).__name__,
            )
            return None

        if matched == len(items):
            return True
        if matched == 0:
            return False
        return None

    async def _item_present(self, session: AsyncSession, item: _QueueItem) -> bool:
        data = item.data
        if isinstance(data, OrderData):
            return await get_order(session, data.order_key) == data
        if isinstance(data, TradeData):
            # 成交按 trade_key 去重 / 忽略冲突：键存在即达到期望状态。
            return await get_trade(session, data.trade_key) is not None
        if isinstance(data, PositionData):
            return await get_position(session, data.position_key) == data
        if isinstance(data, AccountData):
            return await get_account(session, data.account_key) == data
        if isinstance(data, ContractData):
            return await get_contract(session, data.instrument_key) == data
        if isinstance(data, QuoteData):
            return await get_quote(session, data.quote_key) == data
        return False

    async def _load_existing(
        self, session: AsyncSession, topic_name: str, data: object
    ) -> object | None:
        if isinstance(data, OrderData):
            return await get_order(session, data.order_key)
        if isinstance(data, TradeData):
            return await get_trade(session, data.trade_key)
        if isinstance(data, PositionData):
            return await get_position(session, data.position_key)
        if isinstance(data, AccountData):
            return await get_account(session, data.account_key)
        if isinstance(data, ContractData):
            return await get_contract(session, data.instrument_key)
        if isinstance(data, QuoteData):
            return await get_quote(session, data.quote_key)
        raise TypeError(f"不支持的事件载荷：topic={topic_name}")

    # ------------------------------------------------------------------ 失败保留

    async def _preserve(
        self,
        items: Sequence[_QueueItem],
        *,
        category: FailureCategory,
        attempts: int,
        error: BaseException,
    ) -> BatchStatus:
        recorded_at = datetime.now(UTC)
        error_text = _error_summary(error)
        records: list[FailureRecord] = []
        pending: list[PersistenceFailure] = []
        unsaved: list[PersistenceFailure] = []

        for item in items:
            event_key = _event_key(item.topic_name, item.data)
            try:
                payload = _serialize_payload(item.topic_name, item.data)
                failure_id = build_failure_id(
                    sequence=item.sequence,
                    topic=item.topic_name,
                    event_key=event_key,
                    payload=payload,
                )
            except Exception as exc:  # noqa: BLE001 - 载荷无法序列化时也要显式报告
                unsaved.append(
                    PersistenceFailure(
                        failure_id=f"unserializable-{item.sequence}",
                        sequence=item.sequence,
                        topic=item.topic_name,
                        event_key=event_key,
                        category=FailureCategory.DATA_ERROR,
                        attempts=attempts,
                        preserved=False,
                        message=f"无法序列化失败载荷：{type(exc).__name__}",
                    )
                )
                continue

            record = FailureRecord(
                failure_id=failure_id,
                sequence=item.sequence,
                topic=item.topic_name,
                event_key=event_key,
                category=category,
                attempts=attempts,
                message=error_text,
                payload=payload,
                recorded_at=recorded_at,
            )
            records.append(record)
            pending.append(
                PersistenceFailure(
                    failure_id=failure_id,
                    sequence=item.sequence,
                    topic=item.topic_name,
                    event_key=event_key,
                    category=category,
                    attempts=attempts,
                    preserved=True,
                    message=error_text,
                )
            )

        for failure in unsaved:
            self._unresolved[failure.failure_id] = failure

        if records:
            try:
                async with self._failure_lock:
                    self._failure_store.upsert(records)
            except Exception as exc:  # noqa: BLE001 - 保留文件失败必须显式报告
                logger.error(
                    "交易数据持久化失败且保留文件写入失败：count=%s category=%s "
                    "path=%s error=%s",
                    len(records),
                    category.value,
                    self._failure_store.path,
                    type(exc).__name__,
                )
                for failure in pending:
                    updated = replace(failure, preserved=False)
                    self._unresolved[updated.failure_id] = updated
                    unsaved.append(updated)
            else:
                logger.error(
                    "交易数据持久化失败，已写入保留文件：count=%s category=%s "
                    "attempts=%s seq=%s path=%s",
                    len(records),
                    category.value,
                    attempts,
                    ",".join(str(item.sequence) for item in items[:10]),
                    self._failure_store.path,
                )
                for failure in pending:
                    self._unresolved[failure.failure_id] = failure
        elif unsaved:
            logger.error(
                "交易数据持久化失败且无法写入保留文件：count=%s category=%s path=%s",
                len(unsaved),
                category.value,
                self._failure_store.path,
            )

        if unsaved:
            return BatchStatus.PRESERVATION_FAILED
        if category is FailureCategory.OUTCOME_UNKNOWN:
            return BatchStatus.OUTCOME_UNKNOWN
        return BatchStatus.FAILURE_PRESERVED

    # ------------------------------------------------------------------ 失败文件接口

    def load_failures(self) -> list[FailureRecord]:
        """读取失败记录文件（按事件顺序）。"""
        return self._failure_store.load()

    async def confirm_failure(self, failure_id: str) -> bool:
        """人工核对后确认某条失败记录已处理，从失败文件与未解决摘要中移除。"""
        async with self._failure_lock:
            records = self._failure_store.load()
            if not any(record.failure_id == failure_id for record in records):
                return False
            self._failure_store.remove({failure_id})
        self._unresolved.pop(failure_id, None)
        return True

    @staticmethod
    def _final_order(records: list[FailureRecord]) -> FailureRecord | None:
        """仅在持久顺序明确且同一委托从活跃变为全成时合并快照。"""
        positions = {r.journal_order for r in records}
        if None in positions or len(positions) != len(records):
            return None
        ordered = sorted(records, key=lambda r: r.journal_order or 0)
        latest = ordered[-1]
        if latest.payload.get("status") != Status.ALLTRADED.value:
            return None
        stable = {k: v for k, v in latest.payload.items() if k not in {"status", "traded"}}
        for old in ordered[:-1]:
            if old.payload == latest.payload:
                continue
            if old.payload.get("status") not in {s.value for s in Status if s.is_active}:
                return None
            if {k: v for k, v in old.payload.items() if k not in {"status", "traded"}} != stable:
                return None
            try:
                if not 0 <= old.payload["traded"] <= latest.payload["traded"]:
                    return None
            except (KeyError, TypeError):
                return None
        return latest

    async def replay_failures(self) -> ReplayResult:
        """按原始顺序重放失败记录。

        - 成交按 ``trade_key`` 去重：库中已存在即确认成功；
        - 快照：库中不存在则写入；已存在且相同视为已生效；已存在但不同时，
          无法证明失败记录比库内状态更新，留待人工核对，禁止盲目覆盖；
        - 同键冲突仅允许顺序可证的全成委托，其余留待人工核对；
        - 提交结果未知的记录先读回核对，核对失败则保留。
        """
        async with self._failure_lock:
            records = self._failure_store.load()
        if not records:
            return ReplayResult((), (), ())

        replayed: list[str] = []
        manual_review: list[str] = []
        failed: list[str] = []
        updated_records: dict[str, FailureRecord] = {}
        groups: dict[tuple[str, str], list[FailureRecord]] = {}
        for record in records:
            if record.topic != Topics.TRADE.name:
                groups.setdefault((record.topic, record.event_key), []).append(record)
        deferred: dict[str, str | None] = {}
        for (topic, _), group in groups.items():
            if all(r.payload == group[0].payload for r in group):
                continue
            winner = self._final_order(group) if topic == Topics.ORDER.name else None
            for r in group:
                if r is not winner:
                    deferred[r.failure_id] = winner.failure_id if winner else None

        for record in sorted(
            records, key=lambda item: (item.sequence, item.failure_id)
        ):
            if record.failure_id in deferred:
                continue
            try:
                data = _deserialize_payload(record.topic, record.payload)
                event_key = _event_key(record.topic, data)
            except Exception:  # noqa: BLE001 - 损坏 / 不支持的记录留待人工核对
                manual_review.append(record.failure_id)
                continue
            if event_key != record.event_key:
                manual_review.append(record.failure_id)
                continue

            item = _QueueItem(record.sequence, EventTopic(record.topic), data)
            try:
                async with self._session_factory() as session:
                    existing = await self._load_existing(
                        session, record.topic, data
                    )
            except Exception as read_error:  # noqa: BLE001 - 主库不可用则保留记录
                failed.append(record.failure_id)
                updated_records[record.failure_id] = self._updated_record(
                    record, read_error
                )
                continue

            if existing is not None:
                if record.topic == Topics.TRADE.name or existing == data:
                    replayed.append(record.failure_id)
                else:
                    manual_review.append(record.failure_id)
                continue

            try:
                await self._attempt_write([item], insert_only=True)
            except _WriteAttemptError as error:
                original = error.original
                if error.phase == "commit" and not _is_data_error(original):
                    verdict = await self._verify_items([item])
                    if verdict is True:
                        replayed.append(record.failure_id)
                        continue
                failed.append(record.failure_id)
                updated_records[record.failure_id] = self._updated_record(
                    record, original
                )
                continue

            if await self._verify_items([item]) is True:
                replayed.append(record.failure_id)
            else:
                failed.append(record.failure_id)
                updated_records[record.failure_id] = record

        # 只有终态已在数据库中核实，才能一并确认被覆盖的快照。
        verified = set(replayed)
        for previous, final in deferred.items():
            if final is not None and final in verified:
                replayed.append(previous)
            else:
                manual_review.append(previous)
        if replayed or updated_records:
            async with self._failure_lock:
                self._failure_store.reconcile(records, set(replayed), updated_records)

        for failure_id in replayed:
            self._unresolved.pop(failure_id, None)

        result = ReplayResult(
            replayed=tuple(replayed),
            manual_review=tuple(manual_review),
            failed=tuple(failed),
        )
        logger.info(
            "交易持久化失败重放完成：replayed=%s manual_review=%s failed=%s",
            len(result.replayed),
            len(result.manual_review),
            len(result.failed),
        )
        return result

    @staticmethod
    def _updated_record(record: FailureRecord, error: BaseException) -> FailureRecord:
        return replace(
            record,
            attempts=record.attempts + 1,
            message=_error_summary(error),
        )

    # ------------------------------------------------------------------ 生命周期

    async def flush(self) -> None:
        """等待当前已入队的事件全部处理完；有未解决失败时抛出 ``PersistenceError``。"""
        if self._worker is not None:
            await self._queue.join()
        self._raise_if_unresolved()

    async def stop(self) -> None:
        """退订事件、等待队列排空并取消后台任务；可重复调用。

        即使 ``flush`` 报告持久化失败，也会完成退订与后台任务清理，再抛出原错误。
        """
        if not self._stopped:
            self._stopped = True
            for topic in _TOPICS:
                self._event_bus.unsubscribe(topic, self._enqueue)

        if self._drain_task is None:
            self._drain_task = asyncio.create_task(self._drain())
        await asyncio.shield(self._drain_task)
        self._raise_if_unresolved()

    async def _drain(self) -> None:
        try:
            if self._worker is not None:
                await self._queue.join()
        finally:
            if self._worker is not None:
                self._worker.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await self._worker
                self._worker = None

    def _raise_if_unresolved(self) -> None:
        if self._unresolved:
            raise PersistenceError(tuple(self._unresolved.values()))


def _merge_statuses(statuses: Sequence[BatchStatus]) -> BatchStatus:
    priority = {
        BatchStatus.COMMITTED: 0,
        BatchStatus.FAILURE_PRESERVED: 1,
        BatchStatus.OUTCOME_UNKNOWN: 2,
        BatchStatus.PRESERVATION_FAILED: 3,
    }
    return max(statuses, key=lambda status: priority[status])
