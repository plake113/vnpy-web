"""创建通达信导入的续跑水位表 tdx_bar1m_state

Revision ID: 0007_tdx_state
Revises: 0006_reference_data
Create Date: 2026-12-11

此前这张表由 ``backend/scripts/import_tdx.py`` 在运行时用
``CREATE TABLE IF NOT EXISTS`` 兜底建出来。它违反了「运行时与部署不依赖手工 DDL 建表」，
后果是 ``alembic check`` 把库里的表报成 ``remove_table`` 漂移（Metadata 里没有它，
库里却真实存在）。本迁移把它收编进版本管理，脚本改为一启动就检查表是否存在。

两处细节：

1. **已存在的表不重建**：先查 ``inspector``，只有缺表时才 ``create_table``——
   本地开发库里这张表已经有水位数据，重建会丢掉续跑进度；
2. **注释无论如何都写一遍**：``COMMENT ON`` 对已存在的表也生效，保证
   ``alembic check`` 不会因为「表存在但没注释」再报一次 ``modify_comment``。
   SQLite 没有列注释概念，整段跳过。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0007_tdx_state"
down_revision: str | None = "0006_reference_data"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE_COMMENT = "通达信 .lc1 一次性导入的续跑水位（每标的一行）"
_COMMENTS: dict[str, str] = {
    "instrument_id": "标的 ID（instruments.id）",
    "last_ts": "该标的已写入 bars_1m 的最后一根 K 线开始时间（UTC）",
    "rows": "累计写入行数（含重复导入被忽略的部分，仅作参考）",
    "updated_at": "本条水位的最后更新时间",
}


def upgrade() -> None:
    bind = op.get_bind()
    is_postgres = bind.dialect.name == "postgresql"

    if "tdx_bar1m_state" not in sa.inspect(bind).get_table_names():
        op.create_table(
            "tdx_bar1m_state",
            sa.Column(
                "instrument_id",
                sa.Integer(),
                primary_key=True,
                comment=_COMMENTS["instrument_id"],
            ),
            sa.Column(
                "last_ts",
                sa.DateTime(timezone=True),
                nullable=False,
                comment=_COMMENTS["last_ts"],
            ),
            sa.Column(
                "rows",
                sa.BigInteger(),
                nullable=False,
                server_default=sa.text("0"),
                comment=_COMMENTS["rows"],
            ),
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
                comment=_COMMENTS["updated_at"],
            ),
            comment=_TABLE_COMMENT,
        )

    if is_postgres:
        op.execute(f"COMMENT ON TABLE tdx_bar1m_state IS '{_TABLE_COMMENT}'")
        for column, comment in _COMMENTS.items():
            op.execute(f"COMMENT ON COLUMN tdx_bar1m_state.{column} IS '{comment}'")


def downgrade() -> None:
    op.drop_table("tdx_bar1m_state")
