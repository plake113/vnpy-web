"""合约交易规格组装测试（issue #43）。

验证由 ``instruments`` 元数据与运行时显式预设组装 :class:`InstrumentSpec`：

- ``price_tick`` 优先取 ``instruments.tick_size``，``min_trade_unit`` 可取非空
  ``instruments.lot_size``；预设补缺项，两边都有值但不一致时拒绝；
- ``slippage`` 与 ``fee_per_unit`` 只来自显式预设，不虚构数据库字段；
- 缺失、非法或冲突都明确报错，绝不使用 100 股 / 0 费用 / 0 滑点等隐式默认；
- 返回规格同时保留每一项的实际取值来源（元数据或预设）。
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.crud.instruments import ensure_instrument
from app.domain.environment import InstrumentSpec
from app.services.backtest.spec import (
    InstrumentMetadata,
    InstrumentSpecPreset,
    InstrumentSpecSources,
    ResolvedInstrumentSpec,
    SpecFieldSource,
    assemble_instrument_spec,
    load_instrument_metadata,
    load_instrument_spec,
)

KEY = "600000.XSHG"


def make_preset(**overrides: object) -> InstrumentSpecPreset:
    """显式给出四项预设的常用夹具；可用 ``overrides`` 改成缺项或非法值。"""
    values: dict[str, object] = {
        "price_tick": Decimal("0.01"),
        "min_trade_unit": 100,
        "slippage": Decimal("0.001"),
        "fee_per_unit": Decimal("0.0003"),
    }
    values.update(overrides)
    return InstrumentSpecPreset(**values)  # type: ignore[arg-type]


def full_metadata(**overrides: object) -> InstrumentMetadata:
    values: dict[str, object] = {
        "tick_size": Decimal("0.01"),
        "lot_size": 100,
    }
    values.update(overrides)
    return InstrumentMetadata(**values)  # type: ignore[arg-type]


# ------------------------------------------------------------------ 纯组装：来源与取值


def test_metadata_fills_tick_and_lot_preset_fills_costs() -> None:
    resolved = assemble_instrument_spec(
        KEY,
        InstrumentSpecPreset(
            slippage=Decimal("0.002"),
            fee_per_unit=Decimal("0.0005"),
        ),
        metadata=full_metadata(),
    )

    assert isinstance(resolved, ResolvedInstrumentSpec)
    assert resolved.spec == InstrumentSpec(
        instrument_key=KEY,
        price_tick=Decimal("0.01"),
        min_trade_unit=100,
        slippage=Decimal("0.002"),
        fee_per_unit=Decimal("0.0005"),
    )
    assert resolved.sources == InstrumentSpecSources(
        price_tick=SpecFieldSource.METADATA,
        min_trade_unit=SpecFieldSource.METADATA,
        slippage=SpecFieldSource.PRESET,
        fee_per_unit=SpecFieldSource.PRESET,
    )
    assert resolved.sources.as_dict() == {
        "price_tick": "metadata",
        "min_trade_unit": "metadata",
        "slippage": "preset",
        "fee_per_unit": "preset",
    }


def test_preset_supplements_missing_metadata_fields_with_sources_recorded() -> None:
    # 元数据两字段都为空：由预设补齐，来源标为 preset。
    resolved = assemble_instrument_spec(
        KEY,
        make_preset(),
        metadata=InstrumentMetadata(tick_size=None, lot_size=None),
    )
    assert resolved.spec == InstrumentSpec(
        instrument_key=KEY,
        price_tick=Decimal("0.01"),
        min_trade_unit=100,
        slippage=Decimal("0.001"),
        fee_per_unit=Decimal("0.0003"),
    )
    assert resolved.sources.price_tick is SpecFieldSource.PRESET
    assert resolved.sources.min_trade_unit is SpecFieldSource.PRESET
    assert resolved.sources.slippage is SpecFieldSource.PRESET
    assert resolved.sources.fee_per_unit is SpecFieldSource.PRESET

    # 元数据缺一个字段：只有缺的那个来自预设，另一项仍优先元数据。
    partial = assemble_instrument_spec(
        KEY,
        make_preset(price_tick=Decimal("0.001"), min_trade_unit=None),
        metadata=InstrumentMetadata(tick_size=None, lot_size=200),
    )
    assert partial.spec.price_tick == Decimal("0.001")
    assert partial.spec.min_trade_unit == 200
    assert partial.sources.price_tick is SpecFieldSource.PRESET
    assert partial.sources.min_trade_unit is SpecFieldSource.METADATA


def test_no_metadata_row_allows_complete_explicit_preset() -> None:
    resolved = assemble_instrument_spec(KEY, make_preset(), metadata=None)
    assert resolved.spec == InstrumentSpec(
        instrument_key=KEY,
        price_tick=Decimal("0.01"),
        min_trade_unit=100,
        slippage=Decimal("0.001"),
        fee_per_unit=Decimal("0.0003"),
    )
    assert resolved.sources.price_tick is SpecFieldSource.PRESET
    assert resolved.sources.min_trade_unit is SpecFieldSource.PRESET


def test_matching_metadata_and_preset_accepts_and_prefers_metadata_source() -> None:
    resolved = assemble_instrument_spec(KEY, make_preset(), metadata=full_metadata())
    assert resolved.spec.price_tick == Decimal("0.01")
    assert resolved.spec.min_trade_unit == 100
    assert resolved.sources.price_tick is SpecFieldSource.METADATA
    assert resolved.sources.min_trade_unit is SpecFieldSource.METADATA


def test_explicit_zero_slippage_and_fee_are_accepted_from_preset() -> None:
    resolved = assemble_instrument_spec(
        KEY,
        InstrumentSpecPreset(
            slippage=Decimal("0"),
            fee_per_unit=Decimal("0"),
        ),
        metadata=full_metadata(),
    )
    assert resolved.spec.slippage == Decimal("0")
    assert resolved.spec.fee_per_unit == Decimal("0")
    assert resolved.sources.slippage is SpecFieldSource.PRESET
    assert resolved.sources.fee_per_unit is SpecFieldSource.PRESET


# ------------------------------------------------------------------ 冲突、缺失与非法值


def test_conflicting_tick_size_is_rejected() -> None:
    with pytest.raises(ValueError, match="price_tick.*不一致"):
        assemble_instrument_spec(
            KEY,
            make_preset(price_tick=Decimal("0.02")),
            metadata=full_metadata(tick_size=Decimal("0.01")),
        )


def test_conflicting_lot_size_is_rejected() -> None:
    with pytest.raises(ValueError, match="min_trade_unit.*不一致"):
        assemble_instrument_spec(
            KEY,
            make_preset(min_trade_unit=200),
            metadata=full_metadata(lot_size=100),
        )


@pytest.mark.parametrize(
    ("preset", "missing_field"),
    [
        (InstrumentSpecPreset(min_trade_unit=100, slippage=Decimal("0"),
                              fee_per_unit=Decimal("0")), "price_tick"),
        (InstrumentSpecPreset(price_tick=Decimal("0.01"), slippage=Decimal("0"),
                              fee_per_unit=Decimal("0")), "min_trade_unit"),
        (InstrumentSpecPreset(price_tick=Decimal("0.01"), min_trade_unit=100,
                              fee_per_unit=Decimal("0")), "slippage"),
        (InstrumentSpecPreset(price_tick=Decimal("0.01"), min_trade_unit=100,
                              slippage=Decimal("0")), "fee_per_unit"),
    ],
)
def test_any_missing_field_is_rejected_without_implicit_default(
    preset: InstrumentSpecPreset, missing_field: str
) -> None:
    with pytest.raises(ValueError, match=missing_field):
        assemble_instrument_spec(KEY, preset, metadata=None)

    # 元数据缺少对应的 tick/lot 时同样拒绝，不补 0.01 / 100。
    metadata = InstrumentMetadata(tick_size=None, lot_size=None)
    with pytest.raises(ValueError, match=missing_field):
        assemble_instrument_spec(KEY, preset, metadata=metadata)


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"price_tick": Decimal("0")}, "price_tick"),
        ({"price_tick": Decimal("-0.01")}, "price_tick"),
        ({"price_tick": Decimal("NaN")}, "price_tick"),
        ({"price_tick": 0.01}, "price_tick"),
        ({"min_trade_unit": 0}, "min_trade_unit"),
        ({"min_trade_unit": -100}, "min_trade_unit"),
        ({"min_trade_unit": True}, "min_trade_unit"),
        ({"slippage": Decimal("-0.001")}, "slippage"),
        ({"slippage": Decimal("Infinity")}, "slippage"),
        ({"fee_per_unit": Decimal("-0.0003")}, "fee_per_unit"),
        ({"fee_per_unit": "0.0003"}, "fee_per_unit"),
    ],
)
def test_illegal_preset_values_are_rejected(
    overrides: dict[str, object], field: str
) -> None:
    with pytest.raises(ValueError, match=field):
        assemble_instrument_spec(KEY, make_preset(**overrides), metadata=full_metadata())


@pytest.mark.parametrize(
    ("metadata", "field"),
    [
        (InstrumentMetadata(tick_size=Decimal("0"), lot_size=100), "tick_size"),
        (InstrumentMetadata(tick_size=Decimal("-0.01"), lot_size=100), "tick_size"),
        (InstrumentMetadata(tick_size=Decimal("0.01"), lot_size=0), "lot_size"),
        (InstrumentMetadata(tick_size=Decimal("0.01"), lot_size=-100), "lot_size"),
        (InstrumentMetadata(tick_size=Decimal("0.01"), lot_size=True), "lot_size"),
    ],
)
def test_illegal_metadata_values_are_rejected(
    metadata: InstrumentMetadata, field: str
) -> None:
    with pytest.raises(ValueError, match=field):
        assemble_instrument_spec(KEY, make_preset(), metadata=metadata)


def test_invalid_instrument_key_or_arguments_are_rejected() -> None:
    with pytest.raises(ValueError, match="instrument_key"):
        assemble_instrument_spec("600000", make_preset(), metadata=None)
    with pytest.raises(ValueError):
        assemble_instrument_spec(KEY, "not-a-preset", metadata=None)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        assemble_instrument_spec(KEY, make_preset(), metadata="bad")  # type: ignore[arg-type]


# ------------------------------------------------------------------ 数据库元数据读取


async def test_load_instrument_metadata_reads_row_or_returns_none(
    db_session: AsyncSession,
) -> None:
    assert await load_instrument_metadata(db_session, KEY) is None

    await ensure_instrument(
        db_session,
        mic="XSHG",
        symbol="600000",
        asset_class="EQUITY",
        instrument_type="COMMON_STOCK",
        source="vendor:tushare",
        tick_size=Decimal("0.01"),
        lot_size=100,
    )
    await db_session.flush()

    metadata = await load_instrument_metadata(db_session, KEY)
    assert metadata == InstrumentMetadata(
        tick_size=Decimal("0.01"),
        lot_size=100,
        currency="CNY",
    )


async def test_load_instrument_spec_uses_database_metadata_and_preset(
    db_session: AsyncSession,
) -> None:
    await ensure_instrument(
        db_session,
        mic="XSHG",
        symbol="600000",
        asset_class="EQUITY",
        instrument_type="COMMON_STOCK",
        source="vendor:tushare",
        tick_size=Decimal("0.01"),
        lot_size=None,
    )
    await db_session.flush()

    resolved = await load_instrument_spec(
        db_session,
        KEY,
        InstrumentSpecPreset(
            min_trade_unit=100,
            slippage=Decimal("0.002"),
            fee_per_unit=Decimal("0.0005"),
        ),
    )
    assert resolved.spec == InstrumentSpec(
        instrument_key=KEY,
        price_tick=Decimal("0.01"),
        min_trade_unit=100,
        slippage=Decimal("0.002"),
        fee_per_unit=Decimal("0.0005"),
    )
    assert resolved.sources.price_tick is SpecFieldSource.METADATA
    assert resolved.sources.min_trade_unit is SpecFieldSource.PRESET
    assert resolved.sources.slippage is SpecFieldSource.PRESET
    assert resolved.sources.fee_per_unit is SpecFieldSource.PRESET


async def test_load_instrument_spec_without_metadata_row_requires_full_preset(
    db_session: AsyncSession,
) -> None:
    resolved = await load_instrument_spec(db_session, KEY, make_preset())
    assert resolved.spec.price_tick == Decimal("0.01")
    assert resolved.sources.price_tick is SpecFieldSource.PRESET

    with pytest.raises(ValueError, match="price_tick"):
        await load_instrument_spec(
            db_session,
            KEY,
            InstrumentSpecPreset(
                min_trade_unit=100,
                slippage=Decimal("0.001"),
                fee_per_unit=Decimal("0.0003"),
            ),
        )


async def test_load_instrument_spec_rejects_conflict_with_database_metadata(
    db_session: AsyncSession,
) -> None:
    await ensure_instrument(
        db_session,
        mic="XSHG",
        symbol="600000",
        asset_class="EQUITY",
        instrument_type="COMMON_STOCK",
        source="vendor:tushare",
        tick_size=Decimal("0.01"),
        lot_size=100,
    )
    await db_session.flush()

    with pytest.raises(ValueError, match="price_tick.*不一致"):
        await load_instrument_spec(
            db_session,
            KEY,
            make_preset(price_tick=Decimal("0.001")),
        )


async def test_load_instrument_spec_validates_instrument_key(
    db_session: AsyncSession,
) -> None:
    with pytest.raises(ValueError, match="instrument_key"):
        await load_instrument_spec(db_session, "invalid", make_preset())
