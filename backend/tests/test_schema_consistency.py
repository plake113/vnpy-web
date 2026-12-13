"""``schema.sql`` 与 ORM 模型的一致性——「唯一事实」的护栏。

原来靠人记得跑 ``scripts/gen_schema.py --check``；改成测试后，模型改了而 schema.sql
没重新生成会直接让 pytest 变红。这条测试不连数据库，跑得很快。
"""

from __future__ import annotations

from app.cli import db as db_cli
from scripts.gen_schema import build_schema


def test_schema_sql_matches_orm_models() -> None:
    current = db_cli.schema_path().read_text(encoding="utf-8")

    assert current == build_schema(), (
        "schema.sql 与 app/models 不一致：跑 python scripts/gen_schema.py 重新生成，"
        "再对已在运行的库执行对应的 ALTER"
    )
