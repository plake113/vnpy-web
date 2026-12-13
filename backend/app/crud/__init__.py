"""数据访问层（CRUD）。

CRUD 层只负责数据库读写，不包含业务规则、不提交事务；
事务边界统一放在 service 层。

**行情（K 线 / Tick）不经过这里**：历史行情在 Parquet + DuckDB（``services/market_store.py``），
PostgreSQL 只剩交易数据与证券主数据（``crud/instruments.py``）。
"""

from __future__ import annotations

from app.crud.base import CRUDBase
from app.crud.instruments import (
    ensure_instrument,
    get_instrument,
    list_instruments,
    save_instruments,
)
from app.crud.item import CRUDItem, item_crud
from app.crud.trading import (
    get_account,
    get_contract,
    get_order,
    get_position,
    get_quote,
    get_trade,
    load_accounts,
    load_contracts,
    load_orders,
    load_positions,
    load_quotes,
    load_trades,
    save_accounts,
    save_contracts,
    save_orders,
    save_positions,
    save_quotes,
    save_trades,
)

__all__ = [
    "CRUDBase",
    "CRUDItem",
    "ensure_instrument",
    "get_account",
    "get_contract",
    "get_instrument",
    "get_order",
    "get_position",
    "get_quote",
    "get_trade",
    "item_crud",
    "list_instruments",
    "load_accounts",
    "load_contracts",
    "load_orders",
    "load_positions",
    "load_quotes",
    "load_trades",
    "save_accounts",
    "save_contracts",
    "save_instruments",
    "save_orders",
    "save_positions",
    "save_quotes",
    "save_trades",
]
