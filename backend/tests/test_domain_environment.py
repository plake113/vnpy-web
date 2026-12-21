"""V2 策略可见契约与环境侧可交易性测试（issue #36）。

覆盖 Bar/FeatureWindow 的 OHLCVA 形状与 amount 输入、InstrumentSpec 的环境侧归属、
Tradability 协议的显式必需性，以及引擎在开仓、平仓与保护性止损方向上的调用。
"""

from __future__ import annotations

import dataclasses
import inspect
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest

import app.domain.strategy as strategy_module
from app.domain.backtest import BacktestResult, run_backtest
from app.domain.enums import Direction
from app.domain.environment import AlwaysTradable, InstrumentSpec, Tradability
from app.domain.strategy import (
    Action,
    Bar,
    Close,
    FeatureWindow,
    Observation,
    Open,
)
from tests.backtest_env import environment_for_bars
from tests.tradability import ScriptedTradability

TZ = timezone(timedelta(hours=8))
BASE_TS = datetime(2026, 1, 5, 9, 0, tzinfo=TZ)
KEY = "rb2410.XSGE"


def make_spec(**overrides: Any) -> InstrumentSpec:
    values: dict[str, Any] = {
        "instrument_key": KEY,
        "price_tick": Decimal("1"),
        "min_trade_unit": 1,
        "slippage": Decimal("0"),
        "fee_per_unit": Decimal("0"),
    }
    values.update(overrides)
    return InstrumentSpec(**values)


def make_bar(index: int = 0, **overrides: Any) -> Bar:
    values: dict[str, Any] = {
        "ts": BASE_TS + timedelta(minutes=index),
        "open": Decimal("100"),
        "high": Decimal("101"),
        "low": Decimal("99"),
        "close": Decimal("100"),
        "volume": Decimal("1000"),
        "amount": Decimal("100000"),
    }
    values.update(overrides)
    return Bar(**values)


class ScriptedPolicy:
    """按调用序号返回预设 Action，并记录收到的 Observation。"""

    def __init__(self, actions: dict[int, Action] | None = None) -> None:
        self.actions = actions or {}
        self.observations: list[Observation] = []

    def __call__(self, observation: Observation) -> Action:
        index = len(self.observations)
        self.observations.append(observation)
        return self.actions.get(index, Action())


class SpyTradability:
    """记录每次判定参数的可交易性替身。"""

    def __init__(self, *, can_buy: bool = True, can_sell: bool = True) -> None:
        self.buy_result = can_buy
        self.sell_result = can_sell
        self.calls: list[tuple[str, str, datetime]] = []

    def can_buy(self, instrument_key: str, as_of: datetime) -> bool:
        self.calls.append(("buy", instrument_key, as_of))
        return self.buy_result

    def can_sell(self, instrument_key: str, as_of: datetime) -> bool:
        self.calls.append(("sell", instrument_key, as_of))
        return self.sell_result


def run(
    bars: list[Bar],
    policy: ScriptedPolicy,
    tradability: Tradability,
    *,
    spec: InstrumentSpec | None = None,
) -> BacktestResult:
    backtest_environment = environment_for_bars(
        bars,
        instrument_specs=make_spec() if spec is None else spec,
        tradability=tradability,
    )
    return run_backtest(
        environment=backtest_environment,
        bars=bars,
        initial_capital=Decimal("100000"),
        lookback_bars=5,
        policy=policy,
    )


def test_bar_and_feature_window_expose_only_ohlcva_and_atr() -> None:
    assert [field.name for field in dataclasses.fields(Bar)] == [
        "ts",
        "open",
        "high",
        "low",
        "close",
        "volume",
        "amount",
    ]
    assert [field.name for field in dataclasses.fields(FeatureWindow)] == [
        "bars",
        "atr14",
    ]


def test_bar_requires_explicit_amount_and_propagates_it_to_feature_window() -> None:
    with pytest.raises(TypeError):
        Bar(  # type: ignore[call-arg]
            ts=BASE_TS,
            open=Decimal("100"),
            high=Decimal("101"),
            low=Decimal("99"),
            close=Decimal("100"),
            volume=Decimal("1000"),
        )

    bars = [
        make_bar(0, amount=Decimal("123456.78")),
        make_bar(1, amount=Decimal("0")),
    ]
    policy = ScriptedPolicy()
    result = run(bars, policy, AlwaysTradable())

    first_bar = policy.observations[0].features[KEY].bars[-1]
    assert first_bar.amount == Decimal("123456.78")
    final_bar = result.final_observation.features[KEY].bars[-1]
    assert final_bar.amount == Decimal("0")


def test_instrument_spec_is_environment_only_and_read_only() -> None:
    assert InstrumentSpec.__module__ == "app.domain.environment"
    assert not hasattr(strategy_module, "InstrumentSpec")
    assert [field.name for field in dataclasses.fields(InstrumentSpec)] == [
        "instrument_key",
        "price_tick",
        "min_trade_unit",
        "slippage",
        "fee_per_unit",
    ]

    spec = make_spec()
    with pytest.raises(dataclasses.FrozenInstanceError):
        spec.price_tick = Decimal("2")  # type: ignore[misc]

    spec_fields = {field.name for field in dataclasses.fields(InstrumentSpec)}
    observation_fields = {
        field.name
        for cls in (Bar, FeatureWindow, Observation)
        for field in dataclasses.fields(cls)
    }
    assert observation_fields.isdisjoint(spec_fields)
    visible_fields = {
        field.name
        for cls in (Action, Open, Close)
        for field in dataclasses.fields(cls)
    }
    assert visible_fields.isdisjoint(spec_fields - {"instrument_key"})


def test_always_tradable_is_an_explicit_overlay_not_an_engine_default() -> None:
    always = AlwaysTradable()
    assert isinstance(always, Tradability)
    assert isinstance(ScriptedTradability(), Tradability)
    assert not isinstance(object(), Tradability)
    assert always.can_buy(KEY, BASE_TS) is True
    assert always.can_sell(KEY, BASE_TS) is True
    parameters = inspect.signature(run_backtest).parameters
    assert parameters["environment"].default is inspect.Parameter.empty
    assert "tradability" not in parameters


def test_engine_requires_explicit_environment_before_calling_policy() -> None:
    policy = ScriptedPolicy()
    kwargs: dict[str, Any] = {
        "initial_capital": Decimal("100000"),
        "bars": [make_bar(0)],
        "lookback_bars": 5,
        "policy": policy,
    }

    with pytest.raises(TypeError):
        run_backtest(**kwargs)
    assert policy.observations == []

    for invalid in (None, object()):
        with pytest.raises(ValueError):
            run_backtest(**kwargs, environment=invalid)
        assert policy.observations == []

    for invalid_tradability in (None, object()):
        with pytest.raises(ValueError):
            environment_for_bars(
                [make_bar(0)],
                instrument_specs=make_spec(),
                tradability=invalid_tradability,  # type: ignore[arg-type]
            )
        assert policy.observations == []


def test_engine_rejects_non_bool_tradability_results() -> None:
    class BadTradability:
        def __init__(self, value: object) -> None:
            self.value = value

        def can_buy(self, instrument_key: str, as_of: datetime) -> bool:
            return self.value  # type: ignore[return-value]

        def can_sell(self, instrument_key: str, as_of: datetime) -> bool:
            return self.value  # type: ignore[return-value]

    bars = [make_bar(0), make_bar(1)]

    long_policy = ScriptedPolicy(
        {0: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("98"))])}
    )
    with pytest.raises(ValueError, match="can_buy"):
        run(bars, long_policy, BadTradability(1))
    assert len(long_policy.observations) == 1

    short_policy = ScriptedPolicy(
        {0: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("102"))])}
    )
    with pytest.raises(ValueError, match="can_sell"):
        run(bars, short_policy, BadTradability("yes"))
    assert len(short_policy.observations) == 1


@pytest.mark.parametrize(
    ("stop_price", "open_side", "stop_side"),
    [
        (Decimal("98"), "buy", "sell"),
        (Decimal("102"), "sell", "buy"),
    ],
)
def test_tradability_covers_open_direction_and_same_bar_protective_stop(
    stop_price: Decimal,
    open_side: str,
    stop_side: str,
) -> None:
    bars = [make_bar(0), make_bar(1)]
    policy = ScriptedPolicy(
        {0: Action(opens=[Open(instrument_key=KEY, stop_price=stop_price)])}
    )
    spy = SpyTradability()

    result = run(bars, policy, spy)

    assert len(result.final_observation.positions) == 1
    assert spy.calls == [
        (open_side, KEY, bars[1].ts),
        (stop_side, KEY, bars[1].ts),
    ]


@pytest.mark.parametrize(
    ("direction", "stop_price", "open_side", "close_side"),
    [
        (Direction.LONG, Decimal("98"), "buy", "sell"),
        (Direction.SHORT, Decimal("102"), "sell", "buy"),
    ],
)
def test_tradability_covers_close_direction(
    direction: Direction,
    stop_price: Decimal,
    open_side: str,
    close_side: str,
) -> None:
    bars = [make_bar(0), make_bar(1), make_bar(2)]
    policy = ScriptedPolicy(
        {
            0: Action(opens=[Open(instrument_key=KEY, stop_price=stop_price)]),
            1: Action(closes=[Close(lot_id=1)]),
        }
    )
    spy = SpyTradability()

    result = run(bars, policy, spy)

    assert [lot.direction for lot in policy.observations[1].positions] == [direction]
    assert result.final_observation.positions == ()
    assert result.executions[-1].kind == "close"
    assert result.executions[-1].lot_id == 1
    assert spy.calls == [
        (open_side, KEY, bars[1].ts),
        (close_side, KEY, bars[1].ts),
        (close_side, KEY, bars[2].ts),
        (close_side, KEY, bars[2].ts),
    ]


@pytest.mark.parametrize(
    ("direction", "stop_price", "trigger", "bar2_overrides", "expected_side", "reason"),
    [
        (
            Direction.LONG,
            Decimal("98"),
            "gap",
            {
                "open": Decimal("95"),
                "high": Decimal("96"),
                "low": Decimal("94"),
                "close": Decimal("95"),
            },
            "sell",
            "开盘",
        ),
        (
            Direction.LONG,
            Decimal("98"),
            "intraday",
            {
                "open": Decimal("100"),
                "high": Decimal("101"),
                "low": Decimal("97"),
                "close": Decimal("98"),
            },
            "sell",
            "最低",
        ),
        (
            Direction.SHORT,
            Decimal("102"),
            "gap",
            {
                "open": Decimal("105"),
                "high": Decimal("106"),
                "low": Decimal("104"),
                "close": Decimal("105"),
            },
            "buy",
            "开盘",
        ),
        (
            Direction.SHORT,
            Decimal("102"),
            "intraday",
            {
                "open": Decimal("100"),
                "high": Decimal("103"),
                "low": Decimal("99"),
                "close": Decimal("100"),
            },
            "buy",
            "最高",
        ),
    ],
)
def test_tradability_covers_protective_stop_directions(
    direction: Direction,
    stop_price: Decimal,
    trigger: str,
    bar2_overrides: dict[str, Decimal],
    expected_side: str,
    reason: str,
) -> None:
    bars = [make_bar(0), make_bar(1), make_bar(2, **bar2_overrides)]
    policy = ScriptedPolicy(
        {0: Action(opens=[Open(instrument_key=KEY, stop_price=stop_price)])}
    )
    spy = SpyTradability()

    result = run(bars, policy, spy)

    bar2_calls = [call for call in spy.calls if call[2] == bars[2].ts]
    expected_calls = 1 if trigger == "gap" else 2
    assert bar2_calls == [(expected_side, KEY, bars[2].ts)] * expected_calls
    assert result.final_observation.positions == ()
    stop_record = result.final_observation.last_execution
    assert stop_record is not None
    assert stop_record[0].kind == "stop_loss"
    assert stop_record[0].reason is not None
    assert reason in stop_record[0].reason
    assert policy.observations[1].positions[0].direction is direction
