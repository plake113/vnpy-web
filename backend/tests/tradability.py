"""测试用 Tradability 替身：按时间戳与品种给出可交易标记。"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime

__all__ = ["ScriptedTradability"]


class ScriptedTradability:
    """按时间戳或 ``(instrument_key, 时间戳)`` 返回 ``(can_buy, can_sell)``。

    未配置的时刻／品种默认全可交易；记录每次查询便于断言调用参数。
    """

    def __init__(
        self,
        *,
        by_time: Mapping[datetime, tuple[bool, bool]] | None = None,
        by_instrument_time: Mapping[tuple[str, datetime], tuple[bool, bool]] | None = None,
    ) -> None:
        self._by_time = dict(by_time or {})
        self._by_instrument_time = dict(by_instrument_time or {})
        self.calls: list[tuple[str, datetime, str]] = []

    def _flags(self, instrument_key: str, as_of: datetime) -> tuple[bool, bool]:
        if (instrument_key, as_of) in self._by_instrument_time:
            return self._by_instrument_time[(instrument_key, as_of)]
        return self._by_time.get(as_of, (True, True))

    def can_buy(self, instrument_key: str, as_of: datetime) -> bool:
        self.calls.append((instrument_key, as_of, "buy"))
        return self._flags(instrument_key, as_of)[0]

    def can_sell(self, instrument_key: str, as_of: datetime) -> bool:
        self.calls.append((instrument_key, as_of, "sell"))
        return self._flags(instrument_key, as_of)[1]
