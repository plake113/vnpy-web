"""pytest 公共 fixture。

每个测试使用独立的 SQLite 内存库与独立的行情库根目录（``tmp_path/market``），
通过依赖覆盖注入到应用里；测试之间互不影响，也不依赖本地数据库服务或
``D:/data/market`` 的真实数据集。

行情库是 Parquet 数据集，测试里按需往里写文件（``tests/market_seed.py``）；
``client`` 默认指向一个**空**行情库，所以只查概览 / K 线以外接口的测试不需要造数据。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import StaticPool

import app.models  # noqa: F401  # 确保所有 ORM 模型注册到 metadata
from app.api.deps import get_market_store, get_runtime
from app.core.database import get_db
from app.core.events import EventBus
from app.crud.instruments import ensure_instrument
from app.main import create_app
from app.models.base import Base
from app.services.market_store import MarketStore
from app.services.trading.runtime import TradingRuntime

#: ``instruments`` fixture 登记的标的：``(symbol, MIC)``。
#: 覆盖两个场所，便于验证概览按标的聚合而不是按交易所聚合。
_INSTRUMENT_SEEDS: tuple[tuple[str, str], ...] = (("rb2410", "XSGE"), ("IF2412", "CCFX"))


@pytest.fixture
async def engine() -> AsyncIterator[AsyncEngine]:
    """每个测试一个独立的内存数据库。"""
    test_engine = create_async_engine(
        "sqlite+aiosqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with test_engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    yield test_engine
    await test_engine.dispose()


@pytest.fixture
def runtime() -> TradingRuntime:
    """交易运行时（空网关）；HTTP 测试通过依赖覆盖注入。"""
    return TradingRuntime(EventBus(), timezone="Asia/Shanghai")


@pytest.fixture
def session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """与会话工厂同款的独立会话工厂，供 crud / 持久化测试直接使用。"""
    return async_sessionmaker(
        engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )


@pytest.fixture
async def db_session(engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    """直接操作 crud 的数据库会话（不经过 HTTP 层）。"""
    session_factory = async_sessionmaker(
        engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )
    async with session_factory() as session:
        yield session


@pytest.fixture
async def instruments(
    session_factory: async_sessionmaker[AsyncSession],
) -> dict[str, int]:
    """登记测试用的在市标的，返回 ``instrument_key -> instrument_id``。

    行情事实表（``bars`` / ``ticks``）只存 ``instrument_id``，所以写行情前必须先有
    主数据行。这里用独立会话提交，crud 测试与 HTTP 测试都能读到。
    """
    async with session_factory() as session:
        ids = {
            f"{symbol}.{mic}": await ensure_instrument(
                session,
                mic=mic,
                symbol=symbol,
                asset_class="UNKNOWN",
                instrument_type="UNKNOWN",
                source="test",
            )
            for symbol, mic in _INSTRUMENT_SEEDS
        }
        await session.commit()

    return ids


@pytest.fixture
def market_root(tmp_path: Path) -> Path:
    """微型行情库根目录（空）：需要行情的测试往里写 Parquet / ``_meta``。"""
    root = tmp_path / "market"
    root.mkdir()
    return root


@pytest.fixture
async def client(
    engine: AsyncEngine,
    runtime: TradingRuntime,
    market_root: Path,
) -> AsyncIterator[AsyncClient]:
    """指向测试数据库、空交易运行时与空行情库的 HTTP 客户端。"""
    session_factory = async_sessionmaker(
        engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )

    async def override_get_db() -> AsyncIterator[AsyncSession]:
        async with session_factory() as session:
            yield session

    store = MarketStore(market_root)
    application = create_app()
    application.dependency_overrides[get_db] = override_get_db
    application.dependency_overrides[get_runtime] = lambda: runtime
    application.dependency_overrides[get_market_store] = lambda: store

    transport = ASGITransport(app=application)
    try:
        async with AsyncClient(transport=transport, base_url="http://testserver") as http_client:
            yield http_client
    finally:
        store.close()
