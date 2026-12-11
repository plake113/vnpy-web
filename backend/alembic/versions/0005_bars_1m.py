"""创建标的维表 instruments 与 1 分钟线事实表 bars_1m

Revision ID: 0005_bars_1m
Revises: 0004_item_column_comments
Create Date: 2026-12-10

设计依据见 ``docs/design/2026-12-10-分钟线存储设计.md``。三件事和现有 ``bars`` 不同：

1. **没有代理键**：``bars`` 的 ``id serial`` 在 21.47 亿行硬停（实测序列报
   ``reached maximum value``），50 亿行的数据集必须用 ``(instrument_id, ts)`` 自然键；
2. **没有审计列**：``bars_1m`` 是一次写入、永不修改的不可变数据，批次信息放导入任务表；
3. **按月分区**：横截面查询靠分区裁剪，单标的全历史靠分区内主键索引。

PostgreSQL 上建成 ``PARTITION BY RANGE (ts)`` 并预建 2000-01..2026-12 共 324 个分区；
SQLite（测试用内存库）上退化成同构的普通表，因此下面的分区 DDL 按方言跳过。
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0005_bars_1m"
down_revision: str | None = "0004_item_column_comments"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: 预建分区的月份范围（左闭右开）。
PARTITION_START = date(2000, 1, 1)
PARTITION_END = date(2027, 1, 1)


def _month_bounds(start: date, end: date) -> list[tuple[str, date, date]]:
    """按月切出 ``(后缀, 起, 止)``，后缀形如 ``200001``。"""
    months: list[tuple[str, date, date]] = []
    current = start
    while current < end:
        if current.month == 12:
            following = date(current.year + 1, 1, 1)
        else:
            following = date(current.year, current.month + 1, 1)
        months.append((f"{current.year:04d}{current.month:02d}", current, following))
        current = following
    return months


def upgrade() -> None:
    op.create_table(
        "instruments",
        sa.Column(
            "id",
            sa.Integer(),
            sa.Identity(always=False),
            nullable=False,
            comment="标的 ID（行情事实表引用，不使用代理主键语义）",
        ),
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

    op.create_table(
        "bars_1m",
        sa.Column("instrument_id", sa.Integer(), nullable=False, comment="标的 ID"),
        sa.Column(
            "ts",
            sa.DateTime(timezone=True),
            nullable=False,
            comment="分钟开始时间（UTC）",
        ),
        sa.Column("open", sa.Numeric(precision=12, scale=4), nullable=False, comment="开盘价"),
        sa.Column("high", sa.Numeric(precision=12, scale=4), nullable=False, comment="最高价"),
        sa.Column("low", sa.Numeric(precision=12, scale=4), nullable=False, comment="最低价"),
        sa.Column("close", sa.Numeric(precision=12, scale=4), nullable=False, comment="收盘价"),
        sa.Column(
            "volume",
            sa.BigInteger(),
            nullable=False,
            comment="成交量（股 / 份）；指数可能为伪值",
        ),
        sa.Column(
            "amount",
            sa.Numeric(precision=20, scale=4),
            nullable=False,
            comment="成交额（元）；原始 float32 只有约 7 位有效数字",
        ),
        sa.PrimaryKeyConstraint("instrument_id", "ts", name="pk_bars_1m"),
        postgresql_partition_by="RANGE (ts)",
    )

    # 分区只对 PostgreSQL 有意义；SQLite 上没有 PARTITION BY，跳过即可。
    if op.get_bind().dialect.name != "postgresql":
        return

    for suffix, lower, upper in _month_bounds(PARTITION_START, PARTITION_END):
        op.execute(
            f"CREATE TABLE bars_1m_{suffix} PARTITION OF bars_1m "
            f"FOR VALUES FROM ('{lower.isoformat()} 00:00:00+00') "
            f"TO ('{upper.isoformat()} 00:00:00+00')"
        )


def downgrade() -> None:
    # 声明式分区：删父表会一并删掉所有分区。
    op.drop_table("bars_1m")
    op.drop_table("instruments")
