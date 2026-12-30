"""行情 Parquet 列顺序、时间转换、增量行编码与合并 SQL。此处不访问文件或连接。"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.domain.enums import Interval
from app.domain.market import BarData
from app.utils.timezone import to_utc

#: 分钟线的列（顺序与 Parquet 文件一致）。日线多一列 ``bar_count``；v3 在末尾追加可空
#: ``ingest_batch_id``（旧行 / 迁移行没有归属时为 NULL，回测严格拒绝）。
_MINUTE_COLUMNS: tuple[str, ...] = (
    "mic",
    "symbol",
    "ts",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "amount",
    "ingest_batch_id",
)
_DAILY_COLUMNS: tuple[str, ...] = (
    "mic",
    "symbol",
    "ts",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "amount",
    "bar_count",
    "ingest_batch_id",
)


def columns_for(interval: Interval) -> tuple[str, ...]:
    """返回与落盘顺序一致的列名。"""
    return _DAILY_COLUMNS if interval is Interval.DAILY else _MINUTE_COLUMNS


def project_columns(names: set[str], columns: Sequence[str]) -> str:
    """按目标列顺序投影已有分区，旧布局允许缺少归属或日线分钟数。"""
    expressions: list[str] = []
    for column in columns:
        if column in names:
            expressions.append(f'"{column}"')
        elif column == "ingest_batch_id":
            expressions.append('CAST(NULL AS VARCHAR) AS "ingest_batch_id"')
        elif column == "bar_count":
            expressions.append('CAST(NULL AS INTEGER) AS "bar_count"')
        else:
            raise RuntimeError(f"已有增量分区缺少列 {column!r}")
    return ", ".join(expressions)


def parse_meta_ts(value: Any) -> datetime:
    """把 Parquet / JSON 里的时间戳统一成 UTC aware。"""
    moment = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


def naive_utc(value: datetime) -> datetime:
    """aware UTC → naive UTC（Parquet 的 ``ts`` 是 naive TIMESTAMP，比较必须同型）。"""
    return value.astimezone(UTC).replace(tzinfo=None)


def sql_path(path: Path) -> str:
    """路径拼进 SQL 字面量前转义（COPY 的目标路径不支持参数绑定）。"""
    return path.as_posix().replace("'", "''")


def to_record(bar: BarData) -> tuple[Any, ...]:
    """``BarData`` → delta 行的列值（顺序见 ``_MINUTE_COLUMNS`` / ``_DAILY_COLUMNS``）。

    ``volume`` 收敛成整数（股 / 份没有小数，Parquet 列是 BIGINT）；日线的
    ``bar_count``（当日 1m 根数）领域对象里没有，写 NULL——不知道就留空，不编。
    """
    return (
        bar.exchange.value,
        bar.symbol,
        naive_utc(to_utc(bar.datetime)),
        float(bar.open_price),
        float(bar.high_price),
        float(bar.low_price),
        float(bar.close_price),
        int(bar.volume),
        float(bar.turnover),
    )


def delta_value_tiebreak(interval: Interval) -> str:
    """同源重复键的确定性择优顺序（与文件名 / 扫描顺序无关）。"""
    values = "open, high, low, close, volume, amount"
    if interval is Interval.DAILY:
        values += ", bar_count"
    return values + ", ingest_batch_id"


def merge_select(
    interval: Interval,
    base_source: str | None,
    delta_sources: Sequence[str],
) -> str:
    """生成「delta 覆盖 base」的去重查询（不含 ORDER BY）。

    去重键是 ``(mic, symbol, ts)``；同一根 K 线同时出现在 base 与 delta 时取 delta
    （``_src`` 大的赢），并按同一行携带其 ``ingest_batch_id``。同源重复键按行情值做
    确定性择优，避免结果随文件顺序变化。``base_source`` / ``delta_sources`` 是已按
    v3 列投影好的来源子查询（缺列时由调用方补 NULL），字面量路径来自 MarketStore 的
    目录遍历（非用户输入），转义后内联是安全的。
    """
    columns = ", ".join(columns_for(interval))
    tiebreak = delta_value_tiebreak(interval)
    sources: list[str] = []
    if base_source is not None:
        sources.append(f"SELECT {columns}, 0 AS _src FROM ({base_source})")
    for source in delta_sources:
        sources.append(f"SELECT {columns}, 1 AS _src FROM ({source})")

    union = " UNION ALL ".join(sources)
    return (
        f"SELECT {columns} FROM ("
        f"  SELECT {columns},"
        "    row_number() OVER ("
        f"      PARTITION BY mic, symbol, ts ORDER BY _src DESC, {tiebreak}"
        "    ) AS _rn"
        f"  FROM ({union})"
        ") WHERE _rn = 1"
    )


def parquet_list(files: Sequence[Path]) -> str:
    """``read_parquet(['a', 'b'])``：显式给文件列表，不依赖目录 glob。"""
    if not files:
        raise ValueError("read_parquet 至少要有一个文件")
    return "read_parquet([" + ", ".join(f"'{sql_path(path)}'" for path in files) + "])"
