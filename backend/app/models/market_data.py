"""行情 ORM 模型：K 线（bars，在线 / 增量）、证券主数据（instruments）与 Tick（ticks）。

来源：vnpy 4.5.0 ``vnpy/trader/database.py`` 的 ``BarOverview`` / ``TickOverview`` 与
``vnpy_sqlite`` 的表结构（MIT License，© Xiaoyou Chen）。

与桌面版的差异：

- 不再由数据库驱动动态建表；这里声明 SQLAlchemy 2.0 模型，结构事实见 `backend/schema.sql`；
- 业务键使用 ``instrument_key``（跨网关复合键统一 ``*_key``），
  ``symbol`` / ``exchange`` 保留为冗余列，便于直接阅读与后续按交易所查询；
- 时间列统一存 **UTC**（时间基准统一）：写入时由仓储把
  aware ``datetime`` 转成 UTC 存储，读取时补回 UTC 时区；naive 时间在仓储边界直接拒绝；
- 枚举（``interval`` / ``exchange``）存稳定的 ``value`` 机器码，不存中文 label；
- 唯一键保证幂等写入：``bars`` 为 ``(instrument_key, interval, datetime)``，
  ``ticks`` 为 ``(instrument_key, datetime)``。

**历史 1 分钟线不在这里**：48 亿行的 1m 事实表已经迁到 Parquet
（``D:/data/1min/parquet_v2``，时间序月布局）+ DuckDB，查询走 ``backend/research/``。
PostgreSQL 里只保留小体量的通用表（``bars`` / ``ticks``）与证券主数据，理由见
``docs/design/2026-12-11-日频选股数据层执行清单.md``。
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    CHAR,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    Identity,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin

__all__ = ["BarRecord", "InstrumentRecord", "TickRecord"]


class InstrumentRecord(Base):
    """证券主数据（security master）：标的的**唯一**元数据来源。

    行情事实表只存 ``instrument_id``，品种、交易单位、生命周期都查这张表——
    这是主流参考数据的做法，也是「不从行情记录里推品种」的落点。

    - **场所用 MIC**（ISO 10383）：``XSHG`` / ``XSHE`` / ``XBSE``，不用厂商自定义的
      ``SSE`` / ``SZSE`` 字符串，跨数据源才能对齐；
    - **两级分类**：``asset_class``（EQUITY/FUND/INDEX/BOND）+ ``instrument_type``
      （COMMON_STOCK/ETF/LOF/EQUITY_INDEX/CONVERTIBLE_BOND），不从代码号段推断——
      号段会随新板块漂移，猜错还不报错；
    - **唯一性是「在市」的部分索引**：``(mic, symbol) WHERE delist_date IS NULL``。
      同一代码在同一时间只能有一个在市标的，但历史同码可以分行，
      因此 ``list_date`` 不必再用 ``1900-01-01`` 之类的哨兵值；
    - **``source`` 留痕**：这条元数据是厂商同步、手工录入还是导入兜底，可追溯。

    注意：``tick_size`` / ``lot_size`` / ``list_date`` 允许为空。**不知道就留空**，
    不要用默认值把「未知」伪装成「已知」——价格校验依赖它，编出来的值会静默放行错数据。
    """

    __tablename__ = "instruments"
    __table_args__ = (
        CheckConstraint(
            "asset_class IN ('EQUITY', 'FUND', 'INDEX', 'BOND', 'UNKNOWN')",
            name="ck_instruments_asset_class",
        ),
        CheckConstraint(
            "status IN ('ACTIVE', 'SUSPENDED', 'DELISTED')",
            name="ck_instruments_status",
        ),
        CheckConstraint(
            "tick_size IS NULL OR tick_size > 0",
            name="ck_instruments_tick_size_positive",
        ),
        Index(
            "uq_instruments_active_code",
            "mic",
            "symbol",
            unique=True,
            postgresql_where=text("delist_date IS NULL"),
            sqlite_where=text("delist_date IS NULL"),
        ),
        Index("ix_instruments_asset_class", "asset_class"),
    )

    id: Mapped[int] = mapped_column(
        Integer,
        Identity(always=False),
        primary_key=True,
        comment="标的 ID（行情事实表引用，不使用代理主键语义）",
    )
    mic: Mapped[str] = mapped_column(
        CHAR(4),
        nullable=False,
        comment="交易所 MIC（ISO 10383）：XSHG / XSHE / XBSE",
    )
    symbol: Mapped[str] = mapped_column(String(32), nullable=False, comment="交易所内代码")
    asset_class: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        comment="资产大类：EQUITY / FUND / INDEX / BOND",
    )
    instrument_type: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        comment="细分品种：COMMON_STOCK / ETF / LOF / EQUITY_INDEX / CONVERTIBLE_BOND",
    )
    currency: Mapped[str] = mapped_column(
        CHAR(3),
        nullable=False,
        server_default="CNY",
        comment="ISO 4217 货币代码",
    )
    tick_size: Mapped[Decimal | None] = mapped_column(
        Numeric(10, 4),
        nullable=True,
        comment="最小价格变动单位：股票 0.01、场内基金 0.001；未知留空，不要编",
    )
    lot_size: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
        comment="最小交易单位（股 / 份）；未知留空",
    )
    price_precision: Mapped[int | None] = mapped_column(
        SmallInteger,
        nullable=True,
        comment="价格小数位数：股票 2、场内基金 3",
    )
    name: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="简称")
    list_date: Mapped[date | None] = mapped_column(Date, nullable=True, comment="上市日；未知留空")
    delist_date: Mapped[date | None] = mapped_column(
        Date, nullable=True, comment="摘牌日；在市为 NULL"
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        server_default="ACTIVE",
        comment="状态：ACTIVE / SUSPENDED / DELISTED",
    )
    source: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        comment="元数据来源：vendor:table / manual / bootstrap",
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        comment="本条元数据的最后更新时间",
    )

    def __repr__(self) -> str:  # pragma: no cover - 仅调试用
        return f"<InstrumentRecord {self.mic}.{self.symbol} {self.instrument_type}>"


class BarRecord(Base, TimestampMixin):
    """一根历史 K 线。"""

    __tablename__ = "bars"
    __table_args__ = (
        UniqueConstraint(
            "instrument_key",
            "interval",
            "datetime",
            name="uq_bars_instrument_interval_datetime",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    gateway_name: Mapped[str] = mapped_column(String(64), nullable=False, comment="数据来源网关")
    instrument_key: Mapped[str] = mapped_column(
        String(128),
        nullable=False,
        comment="合约键，例如 rb2410.SHFE",
    )
    symbol: Mapped[str] = mapped_column(String(64), nullable=False, comment="合约代码（冗余列）")
    exchange: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        comment="交易所代码（冗余列）",
    )
    interval: Mapped[str] = mapped_column(String(16), nullable=False, comment="K 线周期机器码")
    datetime: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        comment="K 线时间（UTC）",
    )

    volume: Mapped[float] = mapped_column(Float, nullable=False)
    turnover: Mapped[float] = mapped_column(Float, nullable=False)
    open_interest: Mapped[float] = mapped_column(Float, nullable=False)

    open_price: Mapped[float] = mapped_column(Float, nullable=False)
    high_price: Mapped[float] = mapped_column(Float, nullable=False)
    low_price: Mapped[float] = mapped_column(Float, nullable=False)
    close_price: Mapped[float] = mapped_column(Float, nullable=False)

    def __repr__(self) -> str:  # pragma: no cover - 仅调试用
        return (
            f"<BarRecord {self.instrument_key} {self.interval} {self.datetime.isoformat()}>"
        )


class TickRecord(Base, TimestampMixin):
    """一条历史 Tick 快照。

    盘口 5 档用平铺列存储（与 ``TickData`` 一致）；``name`` / ``localtime`` 不落库：
    前者是合约静态信息（``contracts`` 表负责），后者是网关本地时间、不参与业务。
    """

    __tablename__ = "ticks"
    __table_args__ = (
        UniqueConstraint(
            "instrument_key",
            "datetime",
            name="uq_ticks_instrument_datetime",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    gateway_name: Mapped[str] = mapped_column(String(64), nullable=False, comment="数据来源网关")
    instrument_key: Mapped[str] = mapped_column(
        String(128),
        nullable=False,
        comment="合约键，例如 rb2410.SHFE",
    )
    symbol: Mapped[str] = mapped_column(String(64), nullable=False, comment="合约代码（冗余列）")
    exchange: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        comment="交易所代码（冗余列）",
    )
    datetime: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        comment="Tick 时间（UTC）",
    )

    last_price: Mapped[float] = mapped_column(Float, nullable=False)
    last_volume: Mapped[float] = mapped_column(Float, nullable=False)
    limit_up: Mapped[float] = mapped_column(Float, nullable=False)
    limit_down: Mapped[float] = mapped_column(Float, nullable=False)

    open_price: Mapped[float] = mapped_column(Float, nullable=False)
    high_price: Mapped[float] = mapped_column(Float, nullable=False)
    low_price: Mapped[float] = mapped_column(Float, nullable=False)
    pre_close: Mapped[float] = mapped_column(Float, nullable=False)

    volume: Mapped[float] = mapped_column(Float, nullable=False)
    turnover: Mapped[float] = mapped_column(Float, nullable=False)
    open_interest: Mapped[float] = mapped_column(Float, nullable=False)

    bid_price_1: Mapped[float] = mapped_column(Float, nullable=False)
    bid_price_2: Mapped[float] = mapped_column(Float, nullable=False)
    bid_price_3: Mapped[float] = mapped_column(Float, nullable=False)
    bid_price_4: Mapped[float] = mapped_column(Float, nullable=False)
    bid_price_5: Mapped[float] = mapped_column(Float, nullable=False)

    ask_price_1: Mapped[float] = mapped_column(Float, nullable=False)
    ask_price_2: Mapped[float] = mapped_column(Float, nullable=False)
    ask_price_3: Mapped[float] = mapped_column(Float, nullable=False)
    ask_price_4: Mapped[float] = mapped_column(Float, nullable=False)
    ask_price_5: Mapped[float] = mapped_column(Float, nullable=False)

    bid_volume_1: Mapped[float] = mapped_column(Float, nullable=False)
    bid_volume_2: Mapped[float] = mapped_column(Float, nullable=False)
    bid_volume_3: Mapped[float] = mapped_column(Float, nullable=False)
    bid_volume_4: Mapped[float] = mapped_column(Float, nullable=False)
    bid_volume_5: Mapped[float] = mapped_column(Float, nullable=False)

    ask_volume_1: Mapped[float] = mapped_column(Float, nullable=False)
    ask_volume_2: Mapped[float] = mapped_column(Float, nullable=False)
    ask_volume_3: Mapped[float] = mapped_column(Float, nullable=False)
    ask_volume_4: Mapped[float] = mapped_column(Float, nullable=False)
    ask_volume_5: Mapped[float] = mapped_column(Float, nullable=False)

    def __repr__(self) -> str:  # pragma: no cover - 仅调试用
        return f"<TickRecord {self.instrument_key} {self.datetime.isoformat()}>"
