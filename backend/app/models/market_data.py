"""历史行情 ORM 模型：K 线（bars / bars_1m）、标的维表（instruments）与 Tick（ticks）。

来源：vnpy 4.5.0 ``vnpy/trader/database.py`` 的 ``BarOverview`` / ``TickOverview`` 与
``vnpy_sqlite`` 的表结构（MIT License，© Xiaoyou Chen）。

与桌面版的差异：

- 不再由数据库驱动动态建表；这里声明 SQLAlchemy 2.0 模型，表结构由 Alembic 迁移管理；
- 业务键使用 ``instrument_key``（跨网关复合键统一 ``*_key``），
  ``symbol`` / ``exchange`` 保留为冗余列，便于直接阅读与后续按交易所查询；
- 时间列统一存 **UTC**（时间基准统一）：写入时由仓储把
  aware ``datetime`` 转成 UTC 存储，读取时补回 UTC 时区；naive 时间在仓储边界直接拒绝；
- 枚举（``interval`` / ``exchange``）存稳定的 ``value`` 机器码，不存中文 label；
- 唯一键保证幂等写入：``bars`` 为 ``(instrument_key, interval, datetime)``，
  ``ticks`` 为 ``(instrument_key, datetime)``。

两套 K 线表（2026-12 新增，见 docs/design/2026-12-10-分钟线存储设计.md）：

- ``bars``：vnpy 口径的通用表，保留给实时 / 小体量数据，含 ``interval`` 与审计列；
- ``bars_1m``：2000–2026 历史 1 分钟线的**事实表**。整型标的键、月度分区、
  复合主键 ``(instrument_id, ts)``、无代理键、无审计列——50 亿行量级下
  ``bars`` 的文本唯一键与 ``serial`` 主键都撑不住。

``created_at`` / ``updated_at`` 来自 :class:`~app.models.base.TimestampMixin`；
``bars_1m`` 是「一次写入、永不修改」的不可变数据，因此**不带**审计列。

``tdx_bar1m_state`` 是通达信一次性导入的**续跑水位表**（:class:`TdxBar1mStateRecord`）：
它不属于行情事实，但必须被迁移托管——脚本只读写、不建表。放在这里是为了让
``alembic check`` 与模型保持一致的两个事实来源只有一处。
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    CHAR,
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    Identity,
    Index,
    Integer,
    Numeric,
    PrimaryKeyConstraint,
    SmallInteger,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin

__all__ = [
    "Bar1mRecord",
    "BarRecord",
    "InstrumentRecord",
    "TdxBar1mStateRecord",
    "TickRecord",
]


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


class Bar1mRecord(Base):
    """一根历史 1 分钟 K 线（不可变事实表）。

    设计约束（均有实测依据，见设计文档）：

    - **无代理键**：``(instrument_id, ts)`` 即主键，天然幂等去重；
    - **无审计列**：50 亿行 × 16 B 是纯开销，批次信息放导入任务表；
    - **价格用 numeric**：``float4`` 只有 7 位有效数字，``float8`` 无法对账；
    - **分区键 ``ts`` 必须在主键里**（PostgreSQL 对分区表的硬性要求）。

    PostgreSQL 上由迁移建成分区表（``PARTITION BY RANGE (ts)``，按月）；
    SQLite（测试用）上是同构的普通表。
    """

    __tablename__ = "bars_1m"
    __table_args__ = (
        PrimaryKeyConstraint("instrument_id", "ts", name="pk_bars_1m"),
        {"postgresql_partition_by": "RANGE (ts)"},
    )

    instrument_id: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        comment="标的 ID",
    )
    ts: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        comment="分钟开始时间（UTC）",
    )

    open: Mapped[Decimal] = mapped_column(Numeric(12, 4), nullable=False, comment="开盘价")
    high: Mapped[Decimal] = mapped_column(Numeric(12, 4), nullable=False, comment="最高价")
    low: Mapped[Decimal] = mapped_column(Numeric(12, 4), nullable=False, comment="最低价")
    close: Mapped[Decimal] = mapped_column(Numeric(12, 4), nullable=False, comment="收盘价")

    volume: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        comment="成交量（股 / 份）；指数可能为伪值",
    )
    amount: Mapped[Decimal] = mapped_column(
        Numeric(20, 4),
        nullable=False,
        comment="成交额（元）；原始 float32 只有约 7 位有效数字",
    )

    def __repr__(self) -> str:  # pragma: no cover - 仅调试用
        return f"<Bar1mRecord {self.instrument_id} {self.ts.isoformat()}>"


class TdxBar1mStateRecord(Base):
    """通达信 ``.lc1`` 一次性导入的续跑水位（每标的一行）。

    为什么单独一张小表：续跑要知道「这只标的已经导到哪一根」。若改查
    ``bars_1m`` 的 ``max(ts)``，324 个分区每个都要扫一次索引，8,800 个文件就是
    几十万次索引扫描；这里是一张主键等值查询的小表。

    **表结构归 Alembic**（迁移 ``0007_tdx_state``）：这一行曾经由
    ``backend/scripts/import_tdx.py`` 在运行时 ``CREATE TABLE IF NOT EXISTS`` 兜底，
    会让 ``alembic check`` 把它报成「库里多出来的表」。脚本现在只读写、不建表，
    缺表时直接报错提示先跑 ``alembic upgrade head``。
    """

    __tablename__ = "tdx_bar1m_state"
    __table_args__ = {"comment": "通达信 .lc1 一次性导入的续跑水位（每标的一行）"}

    instrument_id: Mapped[int] = mapped_column(
        Integer,
        primary_key=True,
        comment="标的 ID（instruments.id）",
    )
    last_ts: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        comment="该标的已写入 bars_1m 的最后一根 K 线开始时间（UTC）",
    )
    rows: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        server_default=text("0"),
        comment="累计写入行数（含重复导入被忽略的部分，仅作参考）",
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        comment="本条水位的最后更新时间",
    )

    def __repr__(self) -> str:  # pragma: no cover - 仅调试用
        return f"<TdxBar1mStateRecord {self.instrument_id} {self.last_ts.isoformat()}>"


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
