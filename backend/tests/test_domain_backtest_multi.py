"""多标的统一决策时钟与晚上市测试（issue #4）。

只通过公开 ``run_backtest`` 入口验收：决策时刻取并集、晚上市标的出现前后特征页、
对齐错误在任何状态推进前拒绝、多标的窗口彼此独立。
"""

from __future__ import annotations

import dataclasses
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest

from app.domain.backtest import BacktestResult, run_backtest
from app.domain.environment import AlwaysTradable, InstrumentSpec, Tradability
from app.domain.strategy import Action, Bar, Observation
from tests.backtest_env import environment_for_bars

TZ = timezone(timedelta(hours=8))
BASE_TS = datetime(2026, 1, 5, 9, 0, tzinfo=TZ)
KEY_A = "rb2410.XSGE"
KEY_B = "ag2412.XSHG"


def make_spec(instrument_key: str, **overrides: Any) -> InstrumentSpec:
    values: dict[str, Any] = {
        "instrument_key": instrument_key,
        "price_tick": Decimal("1"),
        "min_trade_unit": 1,
        "slippage": Decimal("0"),
        "fee_per_unit": Decimal("0"),
    }
    values.update(overrides)
    return InstrumentSpec(**values)


def make_bar(
    index: int = 0,
    *,
    ts: datetime | None = None,
    close: Decimal = Decimal("100"),
    **overrides: Any,
) -> Bar:
    values: dict[str, Any] = {
        "ts": BASE_TS + timedelta(minutes=index) if ts is None else ts,
        "open": close,
        "high": close + Decimal("1"),
        "low": close - Decimal("1"),
        "close": close,
        "volume": Decimal("1000"),
        "amount": Decimal("100000"),
    }
    values.update(overrides)
    return Bar(**values)


def bar_series(
    key: str,
    indices: list[int],
    *,
    offset: Decimal = Decimal("0"),
) -> list[Bar]:
    base = Decimal("100") if key == KEY_A else Decimal("200")
    return [make_bar(index, close=base + offset + Decimal(index)) for index in indices]


class RecordingPolicy:
    def __init__(self) -> None:
        self.observations: list[Observation] = []

    def __call__(self, observation: Observation) -> Action:
        self.observations.append(observation)
        return Action()


def run_multi(
    bars: Any,
    specs: Any,
    *,
    capital: Decimal = Decimal("100000"),
    lookback_bars: int = 5,
    policy: Any = None,
    tradability: Tradability | None = None,
) -> BacktestResult:
    backtest_environment = environment_for_bars(
        bars,
        instrument_specs=specs,
        tradability=AlwaysTradable() if tradability is None else tradability,
    )
    return run_backtest(
        environment=backtest_environment,
        bars=bars,
        initial_capital=capital,
        lookback_bars=lookback_bars,
        policy=RecordingPolicy() if policy is None else policy,
    )


def test_decision_clock_is_union_of_aligned_instrument_timestamps() -> None:
    bars_a = bar_series(KEY_A, [0, 1, 2])
    bars_b = bar_series(KEY_B, [0, 1, 2])
    policy = RecordingPolicy()

    result = run_multi(
        {KEY_A: bars_a, KEY_B: bars_b},
        {KEY_A: make_spec(KEY_A), KEY_B: make_spec(KEY_B)},
        policy=policy,
    )

    assert len(policy.observations) == 2
    observations = [*policy.observations, result.final_observation]
    expected_times = [bar.ts for bar in bars_a]
    assert [observation.as_of for observation in observations] == expected_times
    for index, observation in enumerate(observations):
        assert set(observation.features) == {KEY_A, KEY_B}
        assert observation.features[KEY_A].bars[-1] == bars_a[index]
        assert observation.features[KEY_B].bars[-1] == bars_b[index]
        assert observation.known_at == observation.as_of
        assert observation.account.initial_capital == Decimal("100000")
        assert observation.positions == ()
        assert observation.last_execution is None
    assert result.executions == ()


def test_late_listing_instrument_absent_before_its_first_bar() -> None:
    bars_a = bar_series(KEY_A, [0, 1, 2, 3])
    bars_b = bar_series(KEY_B, [2, 3])
    policy = RecordingPolicy()

    result = run_multi(
        {KEY_A: bars_a, KEY_B: bars_b},
        {KEY_A: make_spec(KEY_A), KEY_B: make_spec(KEY_B)},
        policy=policy,
    )

    observations = [*policy.observations, result.final_observation]
    assert [observation.as_of for observation in observations] == [bar.ts for bar in bars_a]
    assert set(observations[0].features) == {KEY_A}
    assert set(observations[1].features) == {KEY_A}
    assert observations[0].known_at == observations[0].as_of
    assert observations[1].known_at == observations[1].as_of

    for observation in observations[2:]:
        assert set(observation.features) == {KEY_A, KEY_B}
        assert observation.known_at == observation.as_of
        assert observation.features[KEY_B].bars[0].ts >= bars_b[0].ts
        assert observation.features[KEY_B].bars[-1].ts == observation.as_of

    assert result.final_observation.features[KEY_B].bars == tuple(bars_b)


def test_windows_are_independent_per_instrument_and_capped_by_lookback() -> None:
    bars_a = bar_series(KEY_A, [0, 1, 2, 3, 4])
    bars_b = bar_series(KEY_B, [0, 1, 2, 3, 4])
    policy = RecordingPolicy()

    result = run_multi(
        {KEY_A: bars_a, KEY_B: bars_b},
        {KEY_A: make_spec(KEY_A), KEY_B: make_spec(KEY_B)},
        lookback_bars=2,
        policy=policy,
    )

    observations = [*policy.observations, result.final_observation]
    for index, observation in enumerate(observations):
        window_a = observation.features[KEY_A].bars
        window_b = observation.features[KEY_B].bars
        assert len(window_a) <= 2
        assert len(window_b) <= 2
        assert window_a[-1] == bars_a[index]
        assert window_b[-1] == bars_b[index]
    assert result.final_observation.features[KEY_A].bars == tuple(bars_a[-2:])
    assert result.final_observation.features[KEY_B].bars == tuple(bars_b[-2:])
    assert not set(result.final_observation.features[KEY_A].bars) & set(
        result.final_observation.features[KEY_B].bars
    )


def test_late_instrument_window_grows_from_its_own_first_bar() -> None:
    bars_a = bar_series(KEY_A, [0, 1, 2, 3])
    bars_b = bar_series(KEY_B, [2, 3])
    policy = RecordingPolicy()

    result = run_multi(
        {KEY_A: bars_a, KEY_B: bars_b},
        {KEY_A: make_spec(KEY_A), KEY_B: make_spec(KEY_B)},
        lookback_bars=3,
        policy=policy,
    )

    observations = [*policy.observations, result.final_observation]
    assert observations[2].features[KEY_B].bars == (bars_b[0],)
    assert observations[3].features[KEY_B].bars == (bars_b[0], bars_b[1])
    assert result.final_observation.features[KEY_A].bars == tuple(bars_a[-3:])


def test_specs_can_be_passed_as_iterable_for_multi_instrument() -> None:
    bars_a = bar_series(KEY_A, [0, 1])
    bars_b = bar_series(KEY_B, [0, 1])
    policy = RecordingPolicy()

    result = run_multi(
        {KEY_A: bars_a, KEY_B: bars_b},
        [make_spec(KEY_B), make_spec(KEY_A)],
        policy=policy,
    )

    assert set(result.final_observation.features) == {KEY_A, KEY_B}
    assert len(policy.observations) == 1


def test_multi_single_instrument_mapping_matches_legacy_single_input() -> None:
    bars = bar_series(KEY_A, [0, 1, 2])
    legacy_policy = RecordingPolicy()
    backtest_environment = environment_for_bars(
        bars,
        instrument_specs=make_spec(KEY_A),
        tradability=AlwaysTradable(),
    )
    legacy = run_backtest(
        environment=backtest_environment,
        bars=bars,
        initial_capital=Decimal("100000"),
        lookback_bars=2,
        policy=legacy_policy,
    )
    mapped_policy = RecordingPolicy()
    mapped = run_multi(
        {KEY_A: bars},
        {KEY_A: make_spec(KEY_A)},
        lookback_bars=2,
        policy=mapped_policy,
    )

    assert mapped.final_observation == legacy.final_observation
    assert mapped_policy.observations == legacy_policy.observations
    assert mapped.executions == legacy.executions == ()


def test_multi_instrument_repeated_runs_are_identical() -> None:
    bars = {KEY_A: bar_series(KEY_A, [0, 1, 2]), KEY_B: bar_series(KEY_B, [1, 2])}
    specs = {KEY_A: make_spec(KEY_A), KEY_B: make_spec(KEY_B)}
    first_policy = RecordingPolicy()
    second_policy = RecordingPolicy()

    first = run_multi(bars, specs, lookback_bars=2, policy=first_policy)
    second = run_multi(bars, specs, lookback_bars=2, policy=second_policy)

    assert first.final_observation == second.final_observation
    assert first_policy.observations == second_policy.observations


def test_single_bar_per_instrument_still_produces_final_observation_without_policy() -> None:
    bars = {KEY_A: bar_series(KEY_A, [0]), KEY_B: bar_series(KEY_B, [0])}
    policy = RecordingPolicy()

    result = run_multi(
        bars,
        {KEY_A: make_spec(KEY_A), KEY_B: make_spec(KEY_B)},
        policy=policy,
    )

    assert policy.observations == []
    assert result.final_observation.as_of == BASE_TS
    assert set(result.final_observation.features) == {KEY_A, KEY_B}


def test_missing_middle_row_for_one_instrument_is_rejected_before_policy_call() -> None:
    policy = RecordingPolicy()

    with pytest.raises(ValueError):
        run_multi(
            {KEY_A: bar_series(KEY_A, [0, 1, 2]), KEY_B: bar_series(KEY_B, [0, 2])},
            {KEY_A: make_spec(KEY_A), KEY_B: make_spec(KEY_B)},
            policy=policy,
        )
    assert policy.observations == []


def test_late_instrument_missing_a_later_decision_time_is_rejected() -> None:
    policy = RecordingPolicy()

    with pytest.raises(ValueError):
        run_multi(
            {KEY_A: bar_series(KEY_A, [0, 1, 2, 3]), KEY_B: bar_series(KEY_B, [2])},
            {KEY_A: make_spec(KEY_A), KEY_B: make_spec(KEY_B)},
            policy=policy,
        )
    assert policy.observations == []


def test_mismatched_periods_cannot_align_and_are_rejected() -> None:
    policy = RecordingPolicy()

    with pytest.raises(ValueError):
        run_multi(
            {KEY_A: bar_series(KEY_A, [0, 1, 2, 3, 4]), KEY_B: bar_series(KEY_B, [0, 2, 4])},
            {KEY_A: make_spec(KEY_A), KEY_B: make_spec(KEY_B)},
            policy=policy,
        )
    assert policy.observations == []


def test_off_clock_bar_breaks_other_instrument_continuity_and_is_rejected() -> None:
    policy = RecordingPolicy()
    bars_a = [make_bar(index) for index in (0, 1, 3)]
    bars_b = [make_bar(0), make_bar(1), make_bar(2), make_bar(3)]

    with pytest.raises(ValueError):
        run_multi(
            {KEY_A: bars_a, KEY_B: bars_b},
            {KEY_A: make_spec(KEY_A), KEY_B: make_spec(KEY_B)},
            policy=policy,
        )
    assert policy.observations == []


def test_disjoint_timestamp_series_are_rejected_before_policy_call() -> None:
    policy = RecordingPolicy()

    with pytest.raises(ValueError):
        run_multi(
            {
                KEY_A: [make_bar(0), make_bar(1)],
                KEY_B: [make_bar(2), make_bar(3)],
            },
            {KEY_A: make_spec(KEY_A), KEY_B: make_spec(KEY_B)},
            policy=policy,
        )
    assert policy.observations == []


def test_duplicate_or_decreasing_timestamps_within_instrument_are_rejected() -> None:
    specs = {KEY_A: make_spec(KEY_A), KEY_B: make_spec(KEY_B)}
    policy = RecordingPolicy()

    with pytest.raises(ValueError):
        run_multi(
            {KEY_A: [make_bar(0), make_bar(0)], KEY_B: [make_bar(0)]},
            specs,
            policy=policy,
        )
    with pytest.raises(ValueError):
        run_multi(
            {KEY_A: [make_bar(1), make_bar(0)], KEY_B: [make_bar(0)]},
            specs,
            policy=policy,
        )
    with pytest.raises(ValueError):
        run_multi(
            {KEY_A: [make_bar(0), make_bar(1)], KEY_B: [make_bar(1), make_bar(0)]},
            specs,
            policy=policy,
        )
    assert policy.observations == []


@pytest.mark.parametrize(
    ("bars", "specs"),
    [
        ({}, {}),
        ({KEY_A: []}, {KEY_A: make_spec(KEY_A)}),
        ({KEY_A: [make_bar(0)]}, {}),
        ({KEY_A: [make_bar(0)]}, {KEY_B: make_spec(KEY_B)}),
        (
            {KEY_A: [make_bar(0)], KEY_B: [make_bar(0)]},
            {KEY_A: make_spec(KEY_A)},
        ),
        (
            {KEY_A: [make_bar(0)]},
            {KEY_A: make_spec(KEY_B)},
        ),
        (
            {KEY_A: [make_bar(0)]},
            {KEY_A: make_spec(KEY_A, price_tick=Decimal("0"))},
        ),
        (
            {KEY_A: [make_bar(0)]},
            {KEY_A: make_spec(KEY_A), KEY_B: "not-a-spec"},
        ),
        (
            {KEY_A: [make_bar(0)]},
            [make_spec(KEY_A), make_spec(KEY_A)],
        ),
        (
            {KEY_A: [make_bar(0)]},
            [make_spec(KEY_A), "not-a-spec"],
        ),
        (
            {"not-a-key": [make_bar(0)]},
            {KEY_A: make_spec(KEY_A)},
        ),
    ],
)
def test_invalid_multi_inputs_are_rejected_before_policy_is_called(
    bars: Any, specs: Any
) -> None:
    policy = RecordingPolicy()

    with pytest.raises(ValueError):
        run_multi(bars, specs, policy=policy)
    assert policy.observations == []


def test_invalid_bar_in_any_instrument_is_rejected_before_policy_call() -> None:
    policy = RecordingPolicy()
    bars_b = bar_series(KEY_B, [0, 1])
    bars_b[1] = dataclasses.replace(bars_b[1], ts=datetime(2026, 1, 5, 9, 1))

    with pytest.raises(ValueError):
        run_multi(
            {KEY_A: bar_series(KEY_A, [0, 1]), KEY_B: bars_b},
            {KEY_A: make_spec(KEY_A), KEY_B: make_spec(KEY_B)},
            policy=policy,
        )
    assert policy.observations == []


def test_invalid_ohlc_in_multi_instrument_reports_located_context() -> None:
    policy = RecordingPolicy()
    bars_b = bar_series(KEY_B, [0, 1])
    bars_b[1] = dataclasses.replace(bars_b[1], open=bars_b[1].high + Decimal("1"))

    with pytest.raises(ValueError) as excinfo:
        run_multi(
            {KEY_A: bar_series(KEY_A, [0, 1]), KEY_B: bars_b},
            {KEY_A: make_spec(KEY_A), KEY_B: make_spec(KEY_B)},
            policy=policy,
        )

    message = str(excinfo.value)
    assert KEY_B in message
    assert f"bars[{KEY_B!r}][1]" in message
    assert bars_b[1].ts.isoformat() in message
    assert "OHLC 价格关系非法" in message
    assert "open" in message and "high" in message
    assert "open=Decimal" in message
    assert "high=Decimal" in message
    assert "low=Decimal" in message
    assert "close=Decimal" in message
    assert policy.observations == []
