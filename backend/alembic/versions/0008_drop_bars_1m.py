"""删除 bars_1m 事实表（数据已迁到 Parquet）

Revision ID: 0008_drop_bars_1m
Revises: 0007_tdx_state
Create Date: 2026-12-12

1 分钟线的**唯一事实来源**已经换成 Parquet：

- ``D:/data/1min/parquet_v2/``（时间序月布局，57.68 GB，4,812,867,515 行）；
- ``D:/data/1min/daily/daily.parquet``（日线，20,053,956 行）；
- 查询走 DuckDB（``backend/research/``），不经过 PostgreSQL。

对账已通过（详见 ``docs/design/2026-12-11-日频选股数据层执行清单.md`` §11）：
逐月精确行数抽样通过，3 个「标的 × 交易日」240/240 根 OHLCV 逐根一致，
Parquet 比 PG 多 0.0275%（PG 导入当年按水位续跑，个别文件少写）。

因此 PostgreSQL 里的 ``bars_1m``（559.6 GB / 48.12 亿行）只剩一份重复副本，
删掉它一是回收磁盘，二是消除「同一份数据两个落点」——那正是之前 1m 查询
口径分裂的根源。``tdx_bar1m_state`` 是这条导入链路的水位表，随之删除。

**降级只重建表结构，不恢复数据**：数据在 Parquet 与 ``.lc1`` 源文件里，
需要回 PG 就重跑导入。分区子表按 0005 同样的 2000-01..2026-12 重建。
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0008_drop_bars_1m"
down_revision: str | None = "0007_tdx_state"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: 与 0005_bars_1m 保持一致的分区范围（左闭右开）。
PARTITION_START = date(2000, 1, 1)
PARTITION_END = date(2027, 1, 1)

_STATE_COMMENTS: dict[str, str] = {
    "instrument_id": "标的 ID（instruments.id）",
    "last_ts": "该标的已写入 bars_1m 的最后一根 K 线开始时间（UTC）",
    "rows": "累计写入行数（含重复导入被忽略的部分，仅作参考）",
    "updated_at": "本条水位的最后更新时间",
}


def _month_bounds(start: date, end: date) -> list[tuple[str, date, date]]:
    months: list[tuple[str, date, date]] = []
    current = start
    while current < end:
        following = (
            date(current.year + 1, 1, 1)
            if current.month == 12
            else date(current.year, current.month + 1, 1)
        )
        months.append((f"{current.year:04d}{current.month:02d}", current, following))
        current = following
    return months


def upgrade() -> None:
    # 声明式分区：删父表会一并删掉 324 个分区子表。
    op.drop_table("tdx_bar1m_state")
    op.drop_table("bars_1m")


def downgrade() -> None:
    """只重建结构，不恢复数据。"""
    bind = op.get_bind()
    is_postgres = bind.dialect.name == "postgresql"

    op.create_table(
        "tdx_bar1m_state",
        sa.Column(
            "instrument_id",
            sa.Integer(),
            primary_key=True,
            comment=_STATE_COMMENTS["instrument_id"],
        ),
        sa.Column(
            "last_ts",
            sa.DateTime(timezone=True),
            nullable=False,
            comment=_STATE_COMMENTS["last_ts"],
        ),
        sa.Column(
            "rows",
            sa.BigInteger(),
            nullable=False,
            server_default=sa.text("0"),
            comment=_STATE_COMMENTS["rows"],
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
            comment=_STATE_COMMENTS["updated_at"],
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

    if not is_postgres:
        return

    for suffix, lower, upper in _month_bounds(PARTITION_START, PARTITION_END):
        op.execute(
            f"CREATE TABLE bars_1m_{suffix} PARTITION OF bars_1m "
            f"FOR VALUES FROM ('{lower.isoformat()} 00:00:00+00') "
            f"TO ('{upper.isoformat()} 00:00:00+00')"
        )
