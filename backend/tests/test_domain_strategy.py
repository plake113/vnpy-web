"""V2 策略可见契约值对象测试（issue #2、#36）。

覆盖只读 Observation / Action 契约、OHLCVA bar、风险常量与 ``Policy`` 协议，
不依赖环境内部状态；交易规格与可交易性不属于策略可见契约。
"""

from __future__ import annotations

import dataclasses
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import MappingProxyType

import pytest

from app.domain.enums import Direction
from app.domain.strategy import (
    MONTHLY_RISK_LIMIT_RATIO,
    PER_TRADE_RISK_RATIO,
    AccountSnapshot,
    Action,
    Bar,
    Close,
    ExecutionRecord,
    FeatureWindow,
    LotView,
    Observation,
    Open,
    Policy,
    StopUpdate,
)

TZ = timezone(timedelta(hours=8))


def make_bar(ts: datetime | None = None) -> Bar:
    return Bar(
        ts=ts or datetime(2026, 1, 5, 9, 0, tzinfo=TZ),
        open=Decimal("100"),
        high=Decimal("101"),
        low=Decimal("99"),
        close=Decimal("100.5"),
        volume=Decimal("1000"),
        amount=Decimal("100000"),
    )


def make_account() -> AccountSnapshot:
    return AccountSnapshot(
        initial_capital=Decimal("100000"),
        realized_equity=Decimal("100000"),
        available_funds=Decimal("100000"),
        month_start_equity=Decimal("100000"),
        monthly_limit=Decimal("6000"),
        month_realized_loss=Decimal("0"),
        month_reserved_risk=Decimal("0"),
    )


def make_observation() -> Observation:
    return Observation(
        as_of=datetime(2026, 1, 5, 9, 0, tzinfo=TZ),
        known_at=datetime(2026, 1, 5, 9, 0, tzinfo=TZ),
        features={"rb2410.XSGE": FeatureWindow(bars=(make_bar(),))},
        account=make_account(),
    )


def test_risk_ratio_constants_are_confirmed_v1_rules() -> None:
    per_trade = Decimal("0.02")
    monthly = Decimal("0.06")
    assert per_trade == PER_TRADE_RISK_RATIO
    assert monthly == MONTHLY_RISK_LIMIT_RATIO


def test_bar_and_feature_window_are_read_only() -> None:
    bar = make_bar()
    window = FeatureWindow(bars=[bar])

    assert isinstance(window.bars, tuple)
    assert window.bars == (bar,)
    assert window.atr14 is None
    with pytest.raises(dataclasses.FrozenInstanceError):
        bar.close = Decimal("1")  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        window.atr14 = Decimal("1")  # type: ignore[misc]


def test_observation_fields_and_read_only_containers() -> None:
    observation = make_observation()

    assert observation.as_of == datetime(2026, 1, 5, 9, 0, tzinfo=TZ)
    assert observation.known_at == observation.as_of
    assert set(observation.features) == {"rb2410.XSGE"}
    assert isinstance(observation.features, MappingProxyType)
    assert observation.positions == ()
    assert observation.last_execution is None
    with pytest.raises(dataclasses.FrozenInstanceError):
        observation.as_of = observation.as_of  # type: ignore[misc]
    with pytest.raises(TypeError):
        observation.features["rb2410.XSGE"] = FeatureWindow(bars=())  # type: ignore[index]


def test_observation_copies_mutable_mapping_input() -> None:
    features: dict[str, FeatureWindow] = {
        "rb2410.XSGE": FeatureWindow(bars=(make_bar(),)),
    }
    observation = Observation(
        as_of=datetime(2026, 1, 5, 9, 0, tzinfo=TZ),
        known_at=datetime(2026, 1, 5, 9, 0, tzinfo=TZ),
        features=features,
        account=make_account(),
        last_execution=(ExecutionRecord(kind="open"),),
    )
    features.clear()
    assert set(observation.features) == {"rb2410.XSGE"}
    assert observation.last_execution == (ExecutionRecord(kind="open"),)


def test_lot_view_exposes_required_fields() -> None:
    lot = LotView(
        lot_id=1,
        instrument_key="rb2410.XSGE",
        direction=Direction.LONG,
        entry_time=datetime(2026, 1, 5, 9, 1, tzinfo=TZ),
        entry_price=Decimal("101"),
        remaining_qty=10,
        initial_stop=Decimal("99"),
        current_stop=Decimal("100"),
        favorable_extreme=Decimal("103"),
    )
    assert [field.name for field in dataclasses.fields(LotView)] == [
        "lot_id",
        "instrument_key",
        "direction",
        "entry_time",
        "entry_price",
        "remaining_qty",
        "initial_stop",
        "current_stop",
        "favorable_extreme",
    ]
    with pytest.raises(dataclasses.FrozenInstanceError):
        lot.remaining_qty = 5  # type: ignore[misc]


def test_action_contract_has_only_the_three_intent_groups() -> None:
    assert [field.name for field in dataclasses.fields(Action)] == [
        "closes",
        "stop_updates",
        "opens",
    ]
    forbidden = {"quantity", "qty", "target_weight", "take_profit", "risk_ratio"}
    fields = {
        field.name
        for cls in (Action, Close, StopUpdate, Open)
        for field in dataclasses.fields(cls)
    }
    assert fields.isdisjoint(forbidden)


def test_action_is_empty_by_default_and_coerces_sequences_to_tuples() -> None:
    empty = Action()
    assert empty.closes == ()
    assert empty.stop_updates == ()
    assert empty.opens == ()

    action = Action(
        closes=[Close(lot_id=1)],
        stop_updates=[StopUpdate(lot_id=1, stop_price=Decimal("100"))],
        opens=[Open(instrument_key="rb2410.XSGE", stop_price=Decimal("99"))],
    )
    assert isinstance(action.closes, tuple)
    assert isinstance(action.stop_updates, tuple)
    assert isinstance(action.opens, tuple)
    assert Close(lot_id=1).close_fraction == Decimal("1")


def test_strategy_contract_has_no_instrument_spec_or_tradability_fields() -> None:
    forbidden = {
        "instrument_spec",
        "price_tick",
        "min_trade_unit",
        "slippage",
        "fee_per_unit",
        "buyable",
        "sellable",
        "tradability",
    }
    for cls in (Bar, FeatureWindow, Observation, LotView, AccountSnapshot, Action):
        assert {
            field.name for field in dataclasses.fields(cls)
        }.isdisjoint(forbidden)

    import app.domain.strategy as strategy_module

    assert not hasattr(strategy_module, "InstrumentSpec")


def test_policy_protocol_accepts_callable() -> None:
    def policy(_observation: Observation) -> Action:
        return Action()

    class PolicyObject:
        def __call__(self, _observation: Observation) -> Action:
            return Action()

    assert isinstance(policy, Policy)
    assert isinstance(PolicyObject(), Policy)
    assert not isinstance(object(), Policy)
