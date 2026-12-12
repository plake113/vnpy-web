"""从 ORM 模型重新生成 ``backend/schema.sql``（当前结构的唯一事实）。

改表流程：改 `app/models` → 跑这个脚本 → 得到新的 `schema.sql` → 对已在运行的库
执行对应的 `ALTER`。不需要迁移历史。

生成的是 PostgreSQL 方言；SQLite（本地 / 测试）走 `Base.metadata.create_all`，
见 `scripts/init_db.py`。

用法::

    cd backend
    python scripts/gen_schema.py            # 覆写 schema.sql
    python scripts/gen_schema.py --check    # 只比对，不一致时退出码 1（可进 CI）
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from sqlalchemy.dialects import postgresql  # noqa: E402
from sqlalchemy.schema import CreateIndex, CreateTable  # noqa: E402

from app.models import Base  # noqa: E402

__all__ = ["build_schema", "main"]

SCHEMA_FILE = BACKEND_DIR / "schema.sql"

_HEADER = (
    "-- vnpy-web 当前数据库结构（PostgreSQL）。\n"
    "-- 这是**唯一事实**：表、列、约束、索引、注释都以此为准。\n"
    "-- 生成方式：python scripts/gen_schema.py（来源 app/models 的 SQLAlchemy 元数据）。\n"
    '-- 建库：python scripts/init_db.py（或 psql "$DATABASE_URL" -f schema.sql）。\n'
)


def _quote(value: str) -> str:
    return value.replace("'", "''")


def build_schema() -> str:
    """渲染当前模型的 PostgreSQL DDL；全部语句可重复执行。"""
    dialect = postgresql.dialect()
    parts: list[str] = [_HEADER]

    for table in Base.metadata.sorted_tables:
        ddl = str(CreateTable(table).compile(dialect=dialect)).strip()
        parts.append(ddl.replace("CREATE TABLE ", "CREATE TABLE IF NOT EXISTS ", 1) + ";")

        for index in sorted(table.indexes, key=lambda item: item.name or ""):
            index_ddl = str(CreateIndex(index).compile(dialect=dialect)).strip()
            for prefix in ("CREATE UNIQUE INDEX ", "CREATE INDEX "):
                if index_ddl.startswith(prefix):
                    index_ddl = index_ddl.replace(prefix, f"{prefix}IF NOT EXISTS ", 1)
                    break
            parts.append(index_ddl + ";")

        if table.comment:
            parts.append(f"COMMENT ON TABLE {table.name} IS '{_quote(table.comment)}';")
        for column in table.columns:
            if column.comment:
                parts.append(
                    f"COMMENT ON COLUMN {table.name}.{column.name} IS '{_quote(column.comment)}';"
                )
        parts.append("")

    return "\n".join(parts).rstrip() + "\n"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="从 ORM 模型生成 schema.sql")
    parser.add_argument("--check", action="store_true", help="只比对，不一致时返回 1")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    rendered = build_schema()

    if args.check:
        current = SCHEMA_FILE.read_text(encoding="utf-8") if SCHEMA_FILE.is_file() else ""
        if current == rendered:
            print("schema.sql 与模型一致")
            return 0
        print("schema.sql 与模型不一致：跑 python scripts/gen_schema.py 重新生成")
        return 1

    SCHEMA_FILE.write_text(rendered, encoding="utf-8")
    print(f"已生成 {SCHEMA_FILE}（{len(Base.metadata.sorted_tables)} 张表，{len(rendered)} 字节）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
