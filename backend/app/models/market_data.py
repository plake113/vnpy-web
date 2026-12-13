"""证券主数据 ORM 模型（``instruments``）：标的元数据的唯一来源。

来源：vnpy 4.5.0 ``vnpy/trader/database.py`` 的合约 / 合约信息表结构（MIT License，
© Xiaoyou Chen）。

**行情事实表（K 线 / Tick）不在这里**：1m 与日线已经迁到 Parquet + DuckDB
（``D:/data/market``，读写入口是 ``app/services/market_store.py``），PostgreSQL 只保留
交易表与这张证券主数据。理由：48 亿行的逐行 B-tree 维护成本高、查询要扫宽表，
而同一份数据放 Parquet 后区间查询靠 row group 统计裁剪。

与桌面版的差异：

- 不再由数据库驱动动态建表；这里声明 SQLAlchemy 2.0 模型，结构事实见 `backend/schema.sql`；
- 交易所代码用 **ISO 10383 MIC**，不用厂商自定义的 ``SSE`` / ``SZSE``；
- 两级分类：``asset_class``（EQUITY/FUND/INDEX/BOND）+ ``instrument_type``
  （COMMON_STOCK/ETF/LOF/EQUITY_INDEX/CONVERTIBLE_BOND），不从代码号段推断——
  号段会随新板块漂移，猜错还不报错；
- 生命周期可空：``list_date`` / ``delist_date`` 未知就留空，不用哨兵值；
- ``source`` 留痕：这条元数据是厂商同步、手工录入还是导入兜底，可追溯。
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    CHAR,
    CheckConstraint,
    Date,
    DateTime,
    Identity,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

__all__ = ["InstrumentRecord"]


class InstrumentRecord(Base):
    """证券主数据（security master）：标的的**唯一**元数据来源。

    - **场所用 MIC**（ISO 10383）：``XSHG`` / ``XSHE`` / ``BJSE``，不用厂商自定义的
      ``SSE`` / ``SZSE`` 字符串，跨数据源才能对齐；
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
        comment="标的 ID（交易侧引用，不使用代理主键语义）",
    )
    mic: Mapped[str] = mapped_column(
        CHAR(4),
        nullable=False,
        comment="交易所 MIC（ISO 10383）：XSHG / XSHE / BJSE",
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
