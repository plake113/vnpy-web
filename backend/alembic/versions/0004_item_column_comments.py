"""补齐 items 表列注释

Revision ID: 0004_item_column_comments
Revises: 0003_trading_data
Create Date: 2026-12-09

0001 建 ``items`` 时没有带列 ``comment``，而模型上声明了；SQLite 不存列注释
所以一直没暴露，切到 PostgreSQL 后 ``alembic check`` 会报 ``modify_comment`` 漂移。
本迁移在 PG 上补齐注释；SQLite 没有列注释概念，直接跳过。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0004_item_column_comments"
down_revision: str | None = "0003_trading_data"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: 列 → 注释；与 ``app/models/item.py`` 的声明保持一致
_ITEM_COMMENTS: dict[str, str] = {
    "name": "名称，全局唯一",
    "description": "描述",
    "is_active": "是否启用",
    "created_at": "创建时间",
    "updated_at": "更新时间",
}


def _is_postgresql() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def upgrade() -> None:
    if not _is_postgresql():
        return

    op.alter_column(
        "items",
        "name",
        existing_type=sa.String(length=120),
        existing_nullable=False,
        comment=_ITEM_COMMENTS["name"],
    )
    op.alter_column(
        "items",
        "description",
        existing_type=sa.Text(),
        existing_nullable=True,
        comment=_ITEM_COMMENTS["description"],
    )
    op.alter_column(
        "items",
        "is_active",
        existing_type=sa.Boolean(),
        existing_nullable=False,
        existing_server_default=sa.text("true"),
        comment=_ITEM_COMMENTS["is_active"],
    )
    op.alter_column(
        "items",
        "created_at",
        existing_type=sa.DateTime(timezone=True),
        existing_nullable=False,
        existing_server_default=sa.text("now()"),
        comment=_ITEM_COMMENTS["created_at"],
    )
    op.alter_column(
        "items",
        "updated_at",
        existing_type=sa.DateTime(timezone=True),
        existing_nullable=False,
        existing_server_default=sa.text("now()"),
        comment=_ITEM_COMMENTS["updated_at"],
    )


def downgrade() -> None:
    if not _is_postgresql():
        return

    op.alter_column(
        "items",
        "updated_at",
        existing_type=sa.DateTime(timezone=True),
        existing_comment=_ITEM_COMMENTS["updated_at"],
        comment=None,
    )
    op.alter_column(
        "items",
        "created_at",
        existing_type=sa.DateTime(timezone=True),
        existing_comment=_ITEM_COMMENTS["created_at"],
        comment=None,
    )
    op.alter_column(
        "items",
        "is_active",
        existing_type=sa.Boolean(),
        existing_comment=_ITEM_COMMENTS["is_active"],
        comment=None,
    )
    op.alter_column(
        "items",
        "description",
        existing_type=sa.Text(),
        existing_comment=_ITEM_COMMENTS["description"],
        comment=None,
    )
    op.alter_column(
        "items",
        "name",
        existing_type=sa.String(length=120),
        existing_comment=_ITEM_COMMENTS["name"],
        comment=None,
    )
