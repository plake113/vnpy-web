"""把 instruments 升级成证券主数据（security master）形状

Revision ID: 0006_reference_data
Revises: 0005_bars_1m
Create Date: 2026-12-10

0005 里的 ``instruments`` 是个最小骨架：``exchange`` + ``symbol`` + ``list_date`` 三元组。
它够用，但带着两处「像通达信」的痕迹：

1. ``exchange`` 存 ``SSE/SZSE/BSE``（vnpy 的枚举值），不是行业标准的场所代码；
2. ``list_date`` 不许为空、未知要填 ``1900-01-01`` 哨兵，否则唯一键失效。

这一版按主流参考数据（reference data）的做法改：

- **场所用 MIC**（ISO 10383）：``XSHG`` / ``XSHE`` / ``XBSE``，跨厂商可对齐；
- **两级分类**：``asset_class``（EQUITY/FUND/INDEX/BOND）+ ``instrument_type``
  （COMMON_STOCK/ETF/LOF/EQUITY_INDEX/CONVERTIBLE_BOND…），不靠代码号段猜；
- **交易属性显式化**：``tick_size`` / ``lot_size`` / ``price_precision`` / ``currency``；
- **生命周期可空**：``list_date`` / ``delist_date`` 允许 NULL，不再是哨兵值；
- **唯一性用部分索引**：``(mic, symbol) WHERE delist_date IS NULL``，
  表达「同一代码同一时间只能有一个在市标的」，同时允许历史同码分行；
- **来源留痕**：``source`` 记录这条元数据是厂商同步、手工录入还是导入兜底。

``instruments`` 在 0005 里是空表（历史数据尚未导入），所以直接重建，不做数据搬运。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0006_reference_data"
down_revision: str | None = "0005_bars_1m"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: 部分唯一索引的谓词：只在「在市」行之间要求 (mic, symbol) 唯一。
_ACTIVE_ONLY = sa.text("delist_date IS NULL")


def upgrade() -> None:
    op.drop_table("instruments")

    op.create_table(
        "instruments",
        sa.Column(
            "id",
            sa.Integer(),
            sa.Identity(always=False),
            nullable=False,
            comment="标的 ID（行情事实表引用，不使用代理主键语义）",
        ),
        sa.Column(
            "mic",
            sa.CHAR(length=4),
            nullable=False,
            comment="交易所 MIC（ISO 10383）：XSHG / XSHE / XBSE",
        ),
        sa.Column("symbol", sa.String(length=32), nullable=False, comment="交易所内代码"),
        sa.Column(
            "asset_class",
            sa.String(length=16),
            nullable=False,
            comment="资产大类：EQUITY / FUND / INDEX / BOND",
        ),
        sa.Column(
            "instrument_type",
            sa.String(length=32),
            nullable=False,
            comment="细分品种：COMMON_STOCK / ETF / LOF / EQUITY_INDEX / CONVERTIBLE_BOND",
        ),
        sa.Column(
            "currency",
            sa.CHAR(length=3),
            nullable=False,
            server_default="CNY",
            comment="ISO 4217 货币代码",
        ),
        sa.Column(
            "tick_size",
            sa.Numeric(precision=10, scale=4),
            nullable=True,
            comment="最小价格变动单位：股票 0.01、场内基金 0.001；未知留空，不要编",
        ),
        sa.Column(
            "lot_size",
            sa.Integer(),
            nullable=True,
            comment="最小交易单位（股 / 份）；未知留空",
        ),
        sa.Column(
            "price_precision",
            sa.SmallInteger(),
            nullable=True,
            comment="价格小数位数：股票 2、场内基金 3",
        ),
        sa.Column("name", sa.String(length=128), nullable=True, comment="简称"),
        sa.Column("list_date", sa.Date(), nullable=True, comment="上市日；未知留空"),
        sa.Column("delist_date", sa.Date(), nullable=True, comment="摘牌日；在市为 NULL"),
        sa.Column(
            "status",
            sa.String(length=16),
            nullable=False,
            server_default="ACTIVE",
            comment="状态：ACTIVE / SUSPENDED / DELISTED",
        ),
        sa.Column(
            "source",
            sa.String(length=64),
            nullable=False,
            comment="元数据来源：vendor:table / manual / bootstrap",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
            comment="本条元数据的最后更新时间",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_instruments"),
        sa.CheckConstraint(
            "asset_class IN ('EQUITY', 'FUND', 'INDEX', 'BOND', 'UNKNOWN')",
            name="ck_instruments_asset_class",
        ),
        sa.CheckConstraint(
            "status IN ('ACTIVE', 'SUSPENDED', 'DELISTED')",
            name="ck_instruments_status",
        ),
        sa.CheckConstraint(
            "tick_size IS NULL OR tick_size > 0",
            name="ck_instruments_tick_size_positive",
        ),
    )

    op.create_index(
        "uq_instruments_active_code",
        "instruments",
        ["mic", "symbol"],
        unique=True,
        postgresql_where=_ACTIVE_ONLY,
        sqlite_where=_ACTIVE_ONLY,
    )
    op.create_index("ix_instruments_asset_class", "instruments", ["asset_class"])


def downgrade() -> None:
    op.drop_table("instruments")

    op.create_table(
        "instruments",
        sa.Column("id", sa.Integer(), sa.Identity(always=False), nullable=False),
        sa.Column("exchange", sa.String(length=16), nullable=False, comment="交易所代码"),
        sa.Column("symbol", sa.String(length=32), nullable=False, comment="标的代码"),
        sa.Column(
            "asset_type",
            sa.String(length=16),
            nullable=False,
            comment="品种：stock / index / etf / lof / cbond",
        ),
        sa.Column("name", sa.String(length=128), nullable=True, comment="名称"),
        sa.Column(
            "tick_size",
            sa.Numeric(precision=10, scale=4),
            nullable=False,
            comment="最小价格变动单位：股票 0.01、ETF/LOF 0.001",
        ),
        sa.Column(
            "list_date",
            sa.Date(),
            nullable=False,
            comment="上市日；未知填 1900-01-01（不要用 NULL，否则唯一键失效）",
        ),
        sa.Column("delist_date", sa.Date(), nullable=True, comment="摘牌日"),
        sa.PrimaryKeyConstraint("id", name="pk_instruments"),
        sa.UniqueConstraint(
            "exchange",
            "symbol",
            "list_date",
            name="uq_instruments_exchange_symbol_list_date",
        ),
    )
