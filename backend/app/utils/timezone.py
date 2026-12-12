"""时区转换：仓储层统一的 UTC 边界。

来源：vnpy 4.5.0 ``vnpy/trader/database.py`` 的 ``convert_tz``（MIT License，© Xiaoyou Chen）。
原实现依赖全局 ``SETTINGS["database.timezone"]`` 把时间转到数据库时区；Web 版统一用 UTC：

- 写库：:func:`to_utc` 只接受 aware 时间，转成 **UTC aware**。
  PostgreSQL 的 ``timestamptz`` 按瞬时存储，带时区才不会依赖数据库会话时区；
  SQLite 不存时区，SQLAlchemy 会落 UTC 墙钟（与旧的 naive UTC 表示一致）。
- 读库：:func:`from_utc` 把 naive 视为 UTC（SQLite），aware 统一归一到 UTC（PostgreSQL）。

为什么不用 naive UTC：``timestamptz`` 对 naive 参数按**会话时区**解释，
而 PG 默认会话时区通常是本地时区（本机是 ``Asia/Shanghai``），
存进去会整体偏移 8 小时——这是切到 PostgreSQL 后实测发现的问题。

naive 输入直接拒绝，避免"有时存本地时间、有时存 UTC"的脏数据；由网关入口 / 数据服务
在调用仓储前完成交易所时区 → UTC 的转换。
"""

from __future__ import annotations

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

__all__ = ["ensure_aware", "from_utc", "to_utc"]


def ensure_aware(value: datetime, tz: ZoneInfo) -> datetime:
    """把时间补成 ``tz`` 时区的 aware 值；已带时区的先归一到 ``tz``。

    网关与数据源给出的是交易所本地墙钟时间（naive），补时区只能在这里做：
    仓储边界（:func:`to_utc`）只收 aware，拒绝猜测来源时区。
    """
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=tz)

    return value.astimezone(tz)


def to_utc(value: datetime) -> datetime:
    """把 aware 时间转成 UTC aware。

    :raises ValueError: 时间是 naive（缺少时区）
    """
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("仓储只接受带时区的 datetime（aware）")

    return value.astimezone(UTC)


def from_utc(value: datetime) -> datetime:
    """把数据库读出的时间统一成 UTC aware。

    - SQLite 返回 naive（按 UTC 墙钟存储）：补上 UTC；
    - PostgreSQL 返回 aware：归一到 UTC。
    """
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)

    return value.astimezone(UTC)
