"""回测结果序列化共用的编码约定（issue #48）。

对外结果文件与数据快照标识共用同一套编码：

- 时间：带时区 ``datetime`` 归一为 UTC 后输出带偏移的 ISO 8601 字符串（``+00:00``）；
- 十进制：有限 ``Decimal`` 输出无指数、无多余尾零的规范十进制字符串，零统一为 ``"0"``；
- 拒绝 naive 时间与非有限 ``Decimal``，不把无定义值变成 NaN / Infinity 或近似浮点。
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

__all__ = ["canonical_decimal", "format_utc_datetime"]


def canonical_decimal(value: object, *, name: str = "decimal") -> str:
    """把有限 ``Decimal`` 编码为规范十进制字符串（固定点、无尾零、零为 ``"0"``）。

    :raises ValueError: 不是 ``Decimal`` 或不是有限数值（NaN / Infinity）
    """
    if not isinstance(value, Decimal):
        raise ValueError(f"{name} 必须是 Decimal：{value!r}")
    if not value.is_finite():
        raise ValueError(f"{name} 必须是有限数值：{value!r}")
    if value == 0:
        return "0"
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def format_utc_datetime(value: object, *, name: str = "datetime") -> str:
    """把带时区 ``datetime`` 归一为 UTC 并输出带偏移的 ISO 8601 字符串。

    :raises ValueError: 不是 ``datetime`` 或没有时区
    """
    if not isinstance(value, datetime):
        raise ValueError(f"{name} 必须是 datetime：{value!r}")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} 必须是带时区的 datetime：{value!r}")
    return value.astimezone(UTC).isoformat()
