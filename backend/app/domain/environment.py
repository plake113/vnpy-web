"""回测环境侧值对象与可交易性接口。

策略可见契约（:mod:`app.domain.strategy`）只暴露 OHLCVA、账户与批次视图，不包含交易
规格、交易日历或可交易性判定。它们属于环境输入：调用方必须显式提供完整
:class:`BacktestEnvironment`（含 :class:`TradingCalendar`、按品种的
:class:`InstrumentSpec` 与 :class:`Tradability`），引擎不把 :class:`AlwaysTradable`
当作缺省回退，也不从 bar 并集推导决策时钟。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from types import MappingProxyType
from typing import Protocol, runtime_checkable

from app.domain.symbols import parse_instrument_key

__all__ = [
    "AlwaysTradable",
    "BacktestEnvironment",
    "InstrumentSpec",
    "Tradability",
    "TradingCalendar",
    "validate_instrument_spec",
]


def _require_decimal(
    value: object,
    name: str,
    *,
    strictly_positive: bool = False,
    non_negative: bool = False,
) -> Decimal:
    if not isinstance(value, Decimal):
        raise ValueError(f"{name} 必须是 Decimal：{value!r}")
    if not value.is_finite():
        raise ValueError(f"{name} 必须是有限数值：{value!r}")
    if strictly_positive and value <= 0:
        raise ValueError(f"{name} 必须为正数：{value!r}")
    if non_negative and value < 0:
        raise ValueError(f"{name} 不能为负数：{value!r}")
    return value


def _require_positive_int(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} 必须是整数：{value!r}")
    if value <= 0:
        raise ValueError(f"{name} 必须为正整数：{value!r}")
    return value


@dataclass(frozen=True, slots=True)
class InstrumentSpec:
    """回测用的品种交易规格（显式提供，不设隐藏默认值）。

    :param instrument_key: 跨交易所合约键，如 ``rb2410.XSGE``
    :param price_tick: 最小价格变动，正数
    :param min_trade_unit: 最小交易单位（数量取整粒度），正整数
    :param slippage: 每次成交的方向不利滑点（每单位价格），非负
    :param fee_per_unit: 每单位成交数量收取的费用，非负
    """

    instrument_key: str
    price_tick: Decimal
    min_trade_unit: int
    slippage: Decimal
    fee_per_unit: Decimal


def validate_instrument_spec(spec: object) -> InstrumentSpec:
    """校验并返回品种交易规格。"""
    if not isinstance(spec, InstrumentSpec):
        raise ValueError(f"instrument_spec 必须是 InstrumentSpec：{spec!r}")
    if not isinstance(spec.instrument_key, str):
        raise ValueError(f"instrument_key 必须是字符串：{spec.instrument_key!r}")
    parse_instrument_key(spec.instrument_key)
    _require_decimal(spec.price_tick, "instrument_spec.price_tick", strictly_positive=True)
    _require_positive_int(spec.min_trade_unit, "instrument_spec.min_trade_unit")
    _require_decimal(spec.slippage, "instrument_spec.slippage", non_negative=True)
    _require_decimal(spec.fee_per_unit, "instrument_spec.fee_per_unit", non_negative=True)
    return spec


@runtime_checkable
class Tradability(Protocol):
    """环境可交易性协议：按品种与决策时刻回答能否买入／卖出。

    ``as_of`` 是引擎正在处理的成交 bar 的收盘时刻；不可交易时的过期、等待与报告
    语义与既有回测规则一致。
    """

    def can_buy(self, instrument_key: str, as_of: datetime) -> bool:
        """该品种在该决策时刻是否允许买入。"""
        ...

    def can_sell(self, instrument_key: str, as_of: datetime) -> bool:
        """该品种在该决策时刻是否允许卖出。"""
        ...


@dataclass(frozen=True, slots=True)
class AlwaysTradable:
    """显式选择的全可交易 overlay，只作首版运行期假设，不是引擎缺省值。"""

    def can_buy(self, instrument_key: str, as_of: datetime) -> bool:
        return True

    def can_sell(self, instrument_key: str, as_of: datetime) -> bool:
        return True


@dataclass(frozen=True, slots=True)
class TradingCalendar:
    """环境交易日历：严格升序、去重、带时区的收盘时刻会话序列。"""

    sessions: tuple[datetime, ...]

    def __post_init__(self) -> None:
        try:
            sessions = tuple(self.sessions)
        except TypeError as exc:
            raise ValueError(f"交易日历必须是可迭代的会话序列：{self.sessions!r}") from exc
        if not sessions:
            raise ValueError("交易日历不能为空")
        previous: datetime | None = None
        for index, moment in enumerate(sessions):
            if not isinstance(moment, datetime):
                raise ValueError(f"交易日历[{index}] 必须是 datetime：{moment!r}")
            if moment.tzinfo is None or moment.utcoffset() is None:
                raise ValueError(f"交易日历[{index}] 必须是带时区的时刻：{moment!r}")
            if previous is not None and moment <= previous:
                if moment == previous:
                    raise ValueError(f"交易日历[{index}] 重复的时刻：{moment!r}")
                raise ValueError(
                    f"交易日历[{index}] 必须严格升序：{moment!r} <= {previous!r}"
                )
            previous = moment
        object.__setattr__(self, "sessions", sessions)


def _normalize_instrument_specs(raw: object) -> dict[str, InstrumentSpec]:
    if isinstance(raw, Mapping):
        if not raw:
            raise ValueError("instrument_specs 不能为空")
        specs: dict[str, InstrumentSpec] = {}
        for key, raw_spec in raw.items():
            if not isinstance(key, str):
                raise ValueError(f"instrument_specs 键必须是 instrument_key 字符串：{key!r}")
            spec = validate_instrument_spec(raw_spec)
            if spec.instrument_key != key:
                raise ValueError(
                    f"instrument_specs 键 {key!r} 与规格的 instrument_key "
                    f"{spec.instrument_key!r} 不一致"
                )
            specs[key] = spec
        return specs

    if isinstance(raw, (str, bytes, bytearray)) or not isinstance(raw, Iterable):
        raise ValueError(
            "instrument_specs 必须是按 instrument_key 索引的规格映射或规格序列："
            f"{raw!r}"
        )
    specs = {}
    for index, raw_spec in enumerate(raw):
        spec = validate_instrument_spec(raw_spec)
        if spec.instrument_key in specs:
            raise ValueError(
                f"instrument_specs[{index}] 重复的 instrument_key：{spec.instrument_key!r}"
            )
        specs[spec.instrument_key] = spec
    if not specs:
        raise ValueError("instrument_specs 不能为空")
    return specs


def _validate_tradability(tradability: object) -> Tradability:
    if not isinstance(tradability, Tradability):
        raise ValueError(
            "tradability 必须显式提供并实现 Tradability.can_buy / can_sell："
            f"{tradability!r}"
        )
    return tradability


@dataclass(frozen=True, slots=True)
class BacktestEnvironment:
    """一次回测的完整环境输入：交易日历、按品种规格与可交易性。"""

    calendar: TradingCalendar
    instrument_specs: Mapping[str, InstrumentSpec]
    tradability: Tradability

    def __post_init__(self) -> None:
        if not isinstance(self.calendar, TradingCalendar):
            raise ValueError(f"calendar 必须是 TradingCalendar：{self.calendar!r}")
        specs = _normalize_instrument_specs(self.instrument_specs)
        tradability = _validate_tradability(self.tradability)
        object.__setattr__(self, "instrument_specs", MappingProxyType(specs))
        object.__setattr__(self, "tradability", tradability)
