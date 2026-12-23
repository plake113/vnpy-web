"""合约交易规格组装（issue #43）。

用 ``instruments`` 元数据与运行时显式预设组装环境需要的 :class:`InstrumentSpec`：

- ``price_tick`` 优先取 ``instruments.tick_size``，``min_trade_unit`` 可取非空
  ``instruments.lot_size``；元数据缺失时由预设补齐，两边都有值且不一致时拒绝；
- ``slippage`` 与 ``fee_per_unit`` 当前数据库没有对应字段，必须由预设显式提供；
- 任何一项缺失、非法或冲突都明确报错，绝不使用 100 股 / 0 费用 / 0 滑点等隐式默认；
- 返回的 :class:`ResolvedInstrumentSpec` 同时记录每一项的实际来源，供运行上下文与
  manifest 留痕。
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from sqlalchemy.ext.asyncio import AsyncSession

from app.crud.instruments import get_instrument
from app.domain.environment import InstrumentSpec, validate_instrument_spec
from app.domain.symbols import parse_instrument_key
from app.services.backtest.rejections import (
    FEE_PER_UNIT_MISSING,
    INSTRUMENT_SPEC_INVALID,
    MIN_TRADE_UNIT_CONFLICT,
    MIN_TRADE_UNIT_MISSING,
    PRICE_TICK_CONFLICT,
    PRICE_TICK_MISSING,
    SLIPPAGE_MISSING,
    BacktestInputRejection,
)

__all__ = [
    "InstrumentMetadata",
    "InstrumentSpecPreset",
    "InstrumentSpecSources",
    "ResolvedInstrumentSpec",
    "SpecFieldSource",
    "assemble_instrument_spec",
    "load_instrument_metadata",
    "load_instrument_spec",
]


class SpecFieldSource(StrEnum):
    """某个交易规格字段的实际取值来源。"""

    METADATA = "metadata"
    PRESET = "preset"


@dataclass(frozen=True, slots=True)
class InstrumentMetadata:
    """从 ``instruments`` 元数据提取的字段子集。

    ``tick_size`` / ``lot_size`` 参与交易规格组装；``currency`` 不参与规格，
    仅用于运行 manifest 记录币种（缺省时可按交易所 MIC 推导）。
    """

    tick_size: Decimal | None = None
    lot_size: int | None = None
    currency: str | None = None


@dataclass(frozen=True, slots=True)
class InstrumentSpecPreset:
    """运行时显式给出的交易规格预设；每一项都可以缺省，但最终规格不能缺项。

    ``price_tick`` 只在元数据 ``tick_size`` 缺失时使用；若两边都有值必须一致。
    ``min_trade_unit`` 只在元数据 ``lot_size`` 为空时使用；若两边都有值必须一致。
    ``slippage`` 与 ``fee_per_unit`` 没有元数据来源，必须由这里显式提供。
    """

    price_tick: Decimal | None = None
    min_trade_unit: int | None = None
    slippage: Decimal | None = None
    fee_per_unit: Decimal | None = None


@dataclass(frozen=True, slots=True)
class InstrumentSpecSources:
    """规格四项字段各自的取值来源。"""

    price_tick: SpecFieldSource
    min_trade_unit: SpecFieldSource
    slippage: SpecFieldSource
    fee_per_unit: SpecFieldSource

    def as_dict(self) -> dict[str, str]:
        """转成可写入运行上下文 / manifest 的字符串映射。"""
        return {
            "price_tick": self.price_tick.value,
            "min_trade_unit": self.min_trade_unit.value,
            "slippage": self.slippage.value,
            "fee_per_unit": self.fee_per_unit.value,
        }


@dataclass(frozen=True, slots=True)
class ResolvedInstrumentSpec:
    """组装完成的交易规格及其字段来源。"""

    spec: InstrumentSpec
    sources: InstrumentSpecSources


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


def assemble_instrument_spec(
    instrument_key: str,
    preset: InstrumentSpecPreset,
    *,
    metadata: InstrumentMetadata | None = None,
) -> ResolvedInstrumentSpec:
    """由元数据与显式预设组装并校验交易规格。

    :param instrument_key: 跨交易所合约键，如 ``600000.XSHG``
    :param preset: 运行时显式预设
    :param metadata: 可选的 ``instruments`` 元数据子集；为 ``None`` 视同元数据缺失
    :raises ValueError: 合约键非法、字段缺失、取值非法或元数据与预设冲突
    """
    if not isinstance(instrument_key, str):
        raise ValueError(f"instrument_key 必须是字符串：{instrument_key!r}")
    parse_instrument_key(instrument_key)
    if not isinstance(preset, InstrumentSpecPreset):
        raise ValueError(f"preset 必须是 InstrumentSpecPreset：{preset!r}")
    if metadata is not None and not isinstance(metadata, InstrumentMetadata):
        raise ValueError(f"metadata 必须是 InstrumentMetadata 或 None：{metadata!r}")

    meta_tick = metadata.tick_size if metadata is not None else None
    meta_lot = metadata.lot_size if metadata is not None else None
    if meta_tick is not None:
        _require_decimal(meta_tick, "metadata.tick_size", strictly_positive=True)
    if meta_lot is not None:
        _require_positive_int(meta_lot, "metadata.lot_size")
    if (
        metadata is not None
        and metadata.currency is not None
        and (not isinstance(metadata.currency, str) or not metadata.currency.strip())
    ):
        raise ValueError(
            f"metadata.currency 必须是非空字符串：{metadata.currency!r}"
        )
    if preset.price_tick is not None:
        _require_decimal(
            preset.price_tick, "preset.price_tick", strictly_positive=True
        )
    if preset.min_trade_unit is not None:
        _require_positive_int(preset.min_trade_unit, "preset.min_trade_unit")
    if preset.slippage is not None:
        _require_decimal(preset.slippage, "preset.slippage", non_negative=True)
    if preset.fee_per_unit is not None:
        _require_decimal(preset.fee_per_unit, "preset.fee_per_unit", non_negative=True)

    if meta_tick is not None:
        if preset.price_tick is not None and preset.price_tick != meta_tick:
            raise BacktestInputRejection(
                f"price_tick 冲突：元数据 tick_size={meta_tick!r} "
                f"与预设 price_tick={preset.price_tick!r} 不一致",
                reason=PRICE_TICK_CONFLICT,
                fields=("price_tick",),
                instrument_key=instrument_key,
            )
        price_tick = meta_tick
        price_tick_source = SpecFieldSource.METADATA
    elif preset.price_tick is not None:
        price_tick = preset.price_tick
        price_tick_source = SpecFieldSource.PRESET
    else:
        raise BacktestInputRejection(
            "缺少 price_tick：元数据 tick_size 为空且预设未提供，不使用隐式默认",
            reason=PRICE_TICK_MISSING,
            fields=("price_tick",),
            instrument_key=instrument_key,
        )

    if meta_lot is not None:
        if preset.min_trade_unit is not None and preset.min_trade_unit != meta_lot:
            raise BacktestInputRejection(
                f"min_trade_unit 冲突：元数据 lot_size={meta_lot!r} "
                f"与预设 min_trade_unit={preset.min_trade_unit!r} 不一致",
                reason=MIN_TRADE_UNIT_CONFLICT,
                fields=("min_trade_unit",),
                instrument_key=instrument_key,
            )
        min_trade_unit = meta_lot
        min_trade_unit_source = SpecFieldSource.METADATA
    elif preset.min_trade_unit is not None:
        min_trade_unit = preset.min_trade_unit
        min_trade_unit_source = SpecFieldSource.PRESET
    else:
        raise BacktestInputRejection(
            "缺少 min_trade_unit：元数据 lot_size 为空且预设未提供，不使用隐式默认",
            reason=MIN_TRADE_UNIT_MISSING,
            fields=("min_trade_unit",),
            instrument_key=instrument_key,
        )

    if preset.slippage is None:
        raise BacktestInputRejection(
            "缺少 slippage：数据库没有费用/滑点字段，必须由显式预设提供，不使用隐式默认",
            reason=SLIPPAGE_MISSING,
            fields=("slippage",),
            instrument_key=instrument_key,
        )
    if preset.fee_per_unit is None:
        raise BacktestInputRejection(
            "缺少 fee_per_unit：数据库没有费用/滑点字段，必须由显式预设提供，不使用隐式默认",
            reason=FEE_PER_UNIT_MISSING,
            fields=("fee_per_unit",),
            instrument_key=instrument_key,
        )

    try:
        spec = validate_instrument_spec(
            InstrumentSpec(
                instrument_key=instrument_key,
                price_tick=price_tick,
                min_trade_unit=min_trade_unit,
                slippage=preset.slippage,
                fee_per_unit=preset.fee_per_unit,
            )
        )
    except ValueError as exc:
        raise BacktestInputRejection(
            str(exc),
            reason=INSTRUMENT_SPEC_INVALID,
            instrument_key=instrument_key,
        ) from exc
    return ResolvedInstrumentSpec(
        spec=spec,
        sources=InstrumentSpecSources(
            price_tick=price_tick_source,
            min_trade_unit=min_trade_unit_source,
            slippage=SpecFieldSource.PRESET,
            fee_per_unit=SpecFieldSource.PRESET,
        ),
    )


async def load_instrument_metadata(
    db: AsyncSession,
    instrument_key: str,
) -> InstrumentMetadata | None:
    """从 ``instruments`` 读取在市标的的元数据子集。

    行不存在时返回 ``None``（视同元数据字段全部缺失，由调用方决定如何用显式预设
    补齐）；不写数据库、不 ``commit``。

    :raises ValueError: ``instrument_key`` 不是合法跨交易所合约键
    """
    if not isinstance(instrument_key, str):
        raise ValueError(f"instrument_key 必须是字符串：{instrument_key!r}")
    symbol, exchange = parse_instrument_key(instrument_key)
    record = await get_instrument(db, mic=exchange.value, symbol=symbol)
    if record is None:
        return None
    return InstrumentMetadata(
        tick_size=record.tick_size,
        lot_size=record.lot_size,
        currency=record.currency,
    )


async def load_instrument_spec(
    db: AsyncSession,
    instrument_key: str,
    preset: InstrumentSpecPreset,
) -> ResolvedInstrumentSpec:
    """从 ``instruments`` 读取在市元数据并与显式预设组装规格。

    元数据行不存在时按字段全部缺失处理：只要预设四项齐全仍可组装，否则明确报错。
    不写数据库、不 ``commit``。
    """
    if not isinstance(instrument_key, str):
        raise ValueError(f"instrument_key 必须是字符串：{instrument_key!r}")
    parse_instrument_key(instrument_key)
    if not isinstance(preset, InstrumentSpecPreset):
        raise ValueError(f"preset 必须是 InstrumentSpecPreset：{preset!r}")

    metadata = await load_instrument_metadata(db, instrument_key)
    return assemble_instrument_spec(instrument_key, preset, metadata=metadata)
