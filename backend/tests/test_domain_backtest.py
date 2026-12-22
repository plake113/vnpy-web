"""v1 最小回测循环与只读 Observation 测试（issue #2）。

只通过公开运行入口验收：逐根观察、特征页骨架、初始账户快照、只读容器与输入契约拒绝。
"""

from __future__ import annotations

import dataclasses
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest

from app.domain.backtest import BacktestResult, run_backtest
from app.domain.environment import AlwaysTradable, InstrumentSpec, Tradability
from app.domain.strategy import (
    AccountSnapshot,
    Action,
    Bar,
    FeatureWindow,
    Observation,
)
from tests.backtest_env import environment_for_bars

TZ = timezone(timedelta(hours=8))
BASE_TS = datetime(2026, 1, 5, 9, 0, tzinfo=TZ)
INSTRUMENT_KEY = "rb2410.XSGE"


def make_spec(**overrides: Any) -> InstrumentSpec:
    values: dict[str, Any] = {
        "instrument_key": INSTRUMENT_KEY,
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
        "close": Decimal("100.5"),
        "volume": Decimal("1000"),
        "amount": Decimal("100000"),
    }
    values.update(overrides)
    return Bar(**values)


class RecordingPolicy:
    def __init__(self) -> None:
        self.observations: list[Observation] = []

    def __call__(self, observation: Observation) -> Action:
        self.observations.append(observation)
        return Action()


class SpyPolicy:
    def __init__(self) -> None:
        self.calls: list[Observation] = []

    def __call__(self, observation: Observation) -> Action:
        self.calls.append(observation)
        return Action()


_UNSET = object()


def run(
    bars: Any,
    *,
    spec: Any = _UNSET,
    capital: Decimal = Decimal("100000"),
    lookback_bars: int = 5,
    policy: Any = _UNSET,
    tradability: Tradability | None = None,
) -> BacktestResult:
    backtest_environment = environment_for_bars(
        bars,
        instrument_specs=make_spec() if spec is _UNSET else spec,
        tradability=AlwaysTradable() if tradability is None else tradability,
    )
    return run_backtest(
        environment=backtest_environment,
        bars=bars,
        initial_capital=capital,
        lookback_bars=lookback_bars,
        policy=RecordingPolicy() if policy is _UNSET else policy,
    )


def test_single_bar_produces_final_observation_without_policy_call() -> None:
    bar = make_bar(0)
    policy = RecordingPolicy()

    result = run([bar], policy=policy)

    assert isinstance(result, BacktestResult)
    assert policy.observations == []
    assert result.executions == ()
    assert result.observation is result.final_observation
    observation = result.final_observation
    assert observation.as_of == bar.ts
    assert observation.known_at == bar.ts
    assert set(observation.features) == {INSTRUMENT_KEY}
    assert observation.features[INSTRUMENT_KEY].bars == (bar,)
    assert observation.features[INSTRUMENT_KEY].atr14 is None
    assert observation.positions == ()
    assert observation.last_execution is None
    assert observation.account == AccountSnapshot(
        initial_capital=Decimal("100000"),
        realized_equity=Decimal("100000"),
        available_funds=Decimal("100000"),
        month_start_equity=Decimal("100000"),
        monthly_limit=Decimal("6000"),
        month_realized_loss=Decimal("0"),
        month_reserved_risk=Decimal("0"),
    )


def test_policy_receives_every_bar_except_last_and_observations_are_ordered() -> None:
    bars = [make_bar(0), make_bar(1), make_bar(2)]
    policy = RecordingPolicy()

    result = run(bars, policy=policy)

    assert len(policy.observations) == 2
    assert [observation.as_of for observation in policy.observations] == [bars[0].ts, bars[1].ts]
    assert result.final_observation.as_of == bars[2].ts
    expected_windows = [(bars[0],), (bars[0], bars[1])]
    for observation, bar, expected_window in zip(
        policy.observations, bars[:2], expected_windows, strict=True
    ):
        assert observation.known_at == bar.ts
        assert observation.features[INSTRUMENT_KEY].bars == expected_window
        assert observation.features[INSTRUMENT_KEY].atr14 is None
        assert observation.account.initial_capital == Decimal("100000")
        assert observation.positions == ()
        assert observation.last_execution is None


def test_feature_window_is_capped_to_lookback_and_ends_at_current_bar() -> None:
    bars = [make_bar(index) for index in range(5)]
    policy = RecordingPolicy()

    result = run(bars, lookback_bars=3, policy=policy)

    observations = [*policy.observations, result.final_observation]
    expected = [
        (bars[0],),
        (bars[0], bars[1]),
        (bars[0], bars[1], bars[2]),
        (bars[1], bars[2], bars[3]),
        (bars[2], bars[3], bars[4]),
    ]
    assert [observation.as_of for observation in observations] == [bar.ts for bar in bars]
    for observation, expected_bars in zip(observations, expected, strict=True):
        window = observation.features[INSTRUMENT_KEY]
        assert window.bars == expected_bars
        assert len(window.bars) <= 3
        assert window.bars[-1].ts == observation.as_of
        timestamps = [bar.ts for bar in window.bars]
        assert timestamps == sorted(timestamps)
        assert len(set(timestamps)) == len(timestamps)


def test_lookback_one_exposes_only_the_current_bar() -> None:
    bars = [make_bar(index) for index in range(4)]
    policy = RecordingPolicy()

    result = run(bars, lookback_bars=1, policy=policy)

    observations = [*policy.observations, result.final_observation]
    for observation, bar in zip(observations, bars, strict=True):
        assert observation.features[INSTRUMENT_KEY].bars == (bar,)


def test_lookback_setting_controls_the_window_boundary_per_run() -> None:
    bars = [make_bar(index) for index in range(4)]

    short = run(bars, lookback_bars=2, policy=RecordingPolicy())
    long = run(bars, lookback_bars=5, policy=RecordingPolicy())

    short_window = short.final_observation.features[INSTRUMENT_KEY].bars
    long_window = long.final_observation.features[INSTRUMENT_KEY].bars
    assert short_window == (bars[2], bars[3])
    assert long_window == tuple(bars)


def test_observation_only_contains_inputs_available_by_as_of() -> None:
    bars = [make_bar(index) for index in range(4)]
    policy = RecordingPolicy()

    result = run(bars, lookback_bars=2, policy=policy)

    observations = [*policy.observations, result.final_observation]
    for observation in observations:
        window_bars = observation.features[INSTRUMENT_KEY].bars
        assert observation.known_at <= observation.as_of
        assert observation.known_at == max(bar.ts for bar in window_bars)
        assert observation.known_at == observation.as_of
        assert all(bar.ts <= observation.as_of for bar in window_bars)
        future = [bar for bar in bars if bar.ts > observation.as_of]
        assert all(bar not in window_bars for bar in future)


def test_policy_cannot_mutate_or_extend_received_window() -> None:
    bars = [make_bar(index) for index in range(4)]
    received: list[Observation] = []

    def policy(observation: Observation) -> Action:
        received.append(observation)
        window = observation.features[INSTRUMENT_KEY]
        with pytest.raises(AttributeError):
            window.bars.append(bars[0])  # type: ignore[attr-defined]
        with pytest.raises(dataclasses.FrozenInstanceError):
            window.atr14 = Decimal("1")  # type: ignore[misc]
        return Action()

    result = run(bars, lookback_bars=2, policy=policy)

    assert len(received) == 3
    assert received[1].features[INSTRUMENT_KEY].bars == (bars[0], bars[1])
    assert received[2].features[INSTRUMENT_KEY].bars == (bars[1], bars[2])
    assert result.final_observation.features[INSTRUMENT_KEY].bars == (bars[2], bars[3])


def test_repeated_runs_with_same_input_are_identical() -> None:
    bars = [make_bar(0), make_bar(1)]
    first_policy = RecordingPolicy()
    second_policy = RecordingPolicy()

    first = run(bars, policy=first_policy)
    second = run(bars, policy=second_policy)

    assert first.final_observation == second.final_observation
    assert first_policy.observations == second_policy.observations
    assert first.executions == second.executions == ()


def test_policy_cannot_mutate_received_observation_or_window() -> None:
    bars = [make_bar(0), make_bar(1)]
    received: list[Observation] = []

    def policy(observation: Observation) -> Action:
        received.append(observation)
        with pytest.raises(TypeError):
            observation.features[INSTRUMENT_KEY] = FeatureWindow(bars=())  # type: ignore[index]
        with pytest.raises(dataclasses.FrozenInstanceError):
            observation.features[INSTRUMENT_KEY].bars = ()  # type: ignore[misc]
        with pytest.raises(dataclasses.FrozenInstanceError):
            observation.features[INSTRUMENT_KEY].bars[0].close = Decimal("1")  # type: ignore[misc]
        return Action()

    result = run(bars, policy=policy)

    assert len(received) == 1
    assert received[0].features[INSTRUMENT_KEY].bars == (bars[0],)
    assert result.final_observation.features[INSTRUMENT_KEY].bars == (bars[0], bars[1])


@pytest.mark.parametrize(
    "kwargs",
    [
        {"bars": []},
        {"bars": "not-bars"},
        {"capital": Decimal("-1")},
        {"capital": Decimal("NaN")},
        {"capital": 100000},
        {"lookback_bars": 0},
        {"lookback_bars": -1},
        {"lookback_bars": True},
        {"spec": None},
        {"spec": "rb2410.XSGE"},
    ],
)
def test_invalid_run_inputs_are_rejected_before_policy_is_called(kwargs: dict[str, Any]) -> None:
    policy = SpyPolicy()
    params: dict[str, Any] = {
        "bars": [make_bar(0), make_bar(1)],
        "spec": make_spec(),
        "capital": Decimal("100000"),
        "lookback_bars": 5,
        "policy": policy,
    }
    params.update(kwargs)

    with pytest.raises(ValueError):
        run(**params)
    assert policy.calls == []


@pytest.mark.parametrize(
    "overrides",
    [
        {"instrument_key": "not-a-key"},
        {"instrument_key": "rb2410.UNKNOWN"},
        {"instrument_key": ""},
        {"price_tick": Decimal("0")},
        {"price_tick": Decimal("-1")},
        {"min_trade_unit": 0},
        {"min_trade_unit": True},
        {"slippage": Decimal("-0.01")},
        {"fee_per_unit": Decimal("-0.01")},
    ],
)
def test_invalid_instrument_spec_is_rejected_before_policy_is_called(
    overrides: dict[str, Any],
) -> None:
    policy = SpyPolicy()
    spec = dataclasses.replace(make_spec(), **overrides)

    with pytest.raises(ValueError):
        run([make_bar(0), make_bar(1)], spec=spec, policy=policy)
    assert policy.calls == []


@pytest.mark.parametrize(
    "bad_bar",
    [
        make_bar(0, ts=datetime(2026, 1, 5, 9, 0)),
        make_bar(0, open=Decimal("0")),
        make_bar(0, high=Decimal("-1")),
        make_bar(0, low=Decimal("0")),
        make_bar(0, close=Decimal("NaN")),
        make_bar(0, volume=Decimal("-1")),
        make_bar(0, amount=Decimal("-1")),
        make_bar(0, amount=Decimal("NaN")),
        make_bar(0, amount="100000"),
    ],
)
def test_invalid_bar_is_rejected_before_policy_is_called(bad_bar: Bar) -> None:
    policy = SpyPolicy()

    with pytest.raises(ValueError):
        run([bad_bar, make_bar(1)], policy=policy)
    assert policy.calls == []


@pytest.mark.parametrize(
    "overrides",
    [
        {"open": Decimal("102")},
        {"open": Decimal("98")},
        {"close": Decimal("102")},
        {"close": Decimal("98")},
        {"high": Decimal("98"), "low": Decimal("99")},
        {
            "open": Decimal("100"),
            "high": Decimal("100"),
            "low": Decimal("100"),
            "close": Decimal("100.5"),
        },
        {"high": Decimal("Infinity")},
    ],
)
def test_invalid_ohlc_relationship_is_rejected_before_policy_is_called(
    overrides: dict[str, Decimal],
) -> None:
    policy = SpyPolicy()

    with pytest.raises(ValueError):
        run([make_bar(0, **overrides), make_bar(1)], policy=policy)
    assert policy.calls == []


@pytest.mark.parametrize(
    "overrides",
    [
        {
            "open": Decimal("100"),
            "high": Decimal("100"),
            "low": Decimal("100"),
            "close": Decimal("100"),
        },
        {
            "open": Decimal("100"),
            "high": Decimal("101"),
            "low": Decimal("100"),
            "close": Decimal("101"),
        },
        {
            "open": Decimal("101"),
            "high": Decimal("101"),
            "low": Decimal("99"),
            "close": Decimal("99"),
        },
    ],
)
def test_legal_boundary_ohlc_relationships_are_accepted(
    overrides: dict[str, Decimal],
) -> None:
    bar = make_bar(0, **overrides)
    policy = SpyPolicy()

    result = run([bar], policy=policy)

    assert result.final_observation.features[INSTRUMENT_KEY].bars == (bar,)
    assert policy.calls == []


def test_invalid_ohlc_error_reports_instrument_time_index_and_raw_values() -> None:
    policy = SpyPolicy()
    bad_bar = make_bar(0, open=Decimal("102"))

    with pytest.raises(ValueError) as excinfo:
        run([bad_bar, make_bar(1)], policy=policy)

    message = str(excinfo.value)
    assert INSTRUMENT_KEY in message
    assert "bars[0]" in message
    assert bad_bar.ts.isoformat() in message
    assert "OHLC 价格关系非法" in message
    assert "low <= min(open, close) <= max(open, close) <= high" in message
    assert "open=Decimal('102')" in message
    assert "high=Decimal('101')" in message
    assert "low=Decimal('99')" in message
    assert "close=Decimal('100.5')" in message
    assert "open" in message and "high" in message
    assert policy.calls == []


def test_duplicate_or_decreasing_timestamps_are_rejected() -> None:
    policy = SpyPolicy()
    duplicate = [make_bar(0), make_bar(0)]
    decreasing = [make_bar(1), make_bar(0)]

    with pytest.raises(ValueError):
        run(duplicate, policy=policy)
    with pytest.raises(ValueError):
        run(decreasing, policy=policy)
    assert policy.calls == []


def test_policy_must_be_callable() -> None:
    with pytest.raises(ValueError):
        run([make_bar(0)], policy="policy")
