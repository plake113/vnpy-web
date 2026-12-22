"""全历史 ATR14 测试（issue #5）。

只通过公开 ``run_backtest`` 入口验收：每页 ``atr14`` 使用该标的截至 ``as_of`` 的完整
已收盘历史按 TA-Lib Wilder ATR(14) 计算，不受回看窗口截断影响，预热不足或非有限值为空。
"""

from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone
from decimal import ROUND_FLOOR, Decimal
from typing import Any

import numpy as np
import pytest
import talib

from app.domain.backtest import BacktestResult, run_backtest
from app.domain.enums import Direction
from app.domain.environment import AlwaysTradable, InstrumentSpec, Tradability
from app.domain.indicators import WilderATRState
from app.domain.stop_loss import initial_stop_price
from app.domain.strategy import Action, Bar, Observation, Open
from tests.backtest_env import environment_for_bars

TZ = timezone(timedelta(hours=8))
BASE_TS = datetime(2026, 1, 5, 9, 0, tzinfo=TZ)
KEY_A = "rb2410.XSGE"
KEY_B = "ag2412.XSHG"


def make_spec(instrument_key: str) -> InstrumentSpec:
    return InstrumentSpec(
        instrument_key=instrument_key,
        price_tick=Decimal("1"),
        min_trade_unit=1,
        slippage=Decimal("0"),
        fee_per_unit=Decimal("0"),
    )


def make_bar(index: int, *, base: Decimal = Decimal("100")) -> Bar:
    """构造高低收变化可手算的确定性 bar，使 ATR 随历史演变。"""
    close = base + Decimal(index)
    open_price = base + Decimal(index) - Decimal("0.5")
    high = close + Decimal("1") + Decimal(index % 3) * Decimal("0.5")
    low = close - Decimal("1") - Decimal(index % 4) * Decimal("0.5")
    return Bar(
        ts=BASE_TS + timedelta(minutes=index),
        open=open_price,
        high=high,
        low=low,
        close=close,
        volume=Decimal("1000"),
        amount=Decimal("100000"),
    )


def make_series(count: int, *, start: int = 0, base: Decimal = Decimal("100")) -> list[Bar]:
    return [make_bar(index, base=base) for index in range(start, start + count)]


def make_seeded_series(
    count: int,
    *,
    seed: int = 20261222,
    start: int = 0,
) -> list[Bar]:
    """构造含跳空、平价与极端振幅的固定种子合法 OHLCVA 序列。"""
    rng = random.Random(seed)
    bars: list[Bar] = []
    price = 100.0
    for index in range(start, start + count):
        if index % 19 == 0:
            price *= 1.45 if index % 38 == 0 else 0.7
        if index % 13 == 0:
            open_price = high = low = close = max(price, 0.5)
        elif index % 17 == 0:
            open_price = price
            high = price * 20.0
            low = max(price * 0.05, 0.01)
            close = max(price, 0.01)
        else:
            open_price = max(price, 0.5)
            high = open_price + rng.uniform(0.1, 3.0)
            low = max(open_price - rng.uniform(0.1, 3.0), 0.01)
            close = rng.uniform(low, high)
            price = close

        def to_decimal(value: float) -> Decimal:
            return Decimal(str(round(value, 6)))

        bars.append(
            Bar(
                ts=BASE_TS + timedelta(minutes=index),
                open=to_decimal(open_price),
                high=to_decimal(high),
                low=to_decimal(low),
                close=to_decimal(close),
                volume=Decimal("1000"),
                amount=Decimal("100000"),
            )
        )
    return bars


def expected_atr(bars: list[Bar]) -> Decimal:
    high = np.asarray([float(bar.high) for bar in bars], dtype=float)
    low = np.asarray([float(bar.low) for bar in bars], dtype=float)
    close = np.asarray([float(bar.close) for bar in bars], dtype=float)
    value = float(talib.ATR(high, low, close, 14)[-1])
    return Decimal(str(value))


class RecordingPolicy:
    def __init__(self) -> None:
        self.observations: list[Observation] = []

    def __call__(self, observation: Observation) -> Action:
        self.observations.append(observation)
        return Action()


def run(
    bars: Any,
    *,
    specs: Any = None,
    lookback_bars: int = 5,
    policy: RecordingPolicy | None = None,
    tradability: Tradability | None = None,
) -> BacktestResult:
    recorder = RecordingPolicy() if policy is None else policy
    backtest_environment = environment_for_bars(
        bars,
        instrument_specs=make_spec(KEY_A) if specs is None else specs,
        tradability=AlwaysTradable() if tradability is None else tradability,
    )
    return run_backtest(
        environment=backtest_environment,
        bars=bars,
        initial_capital=Decimal("100000"),
        lookback_bars=lookback_bars,
        policy=recorder,
    )


def run_multi(
    bars: Any,
    *,
    lookback_bars: int = 5,
    policy: RecordingPolicy | None = None,
    tradability: Tradability | None = None,
) -> BacktestResult:
    return run(
        bars,
        specs={KEY_A: make_spec(KEY_A), KEY_B: make_spec(KEY_B)},
        lookback_bars=lookback_bars,
        policy=policy,
        tradability=tradability,
    )


def all_observations(result: BacktestResult, policy: RecordingPolicy) -> list[Observation]:
    return [*policy.observations, result.final_observation]


def test_atr14_is_none_during_warmup_and_matches_talib_from_fifteenth_bar() -> None:
    bars = make_series(16)
    policy = RecordingPolicy()

    result = run(bars, lookback_bars=20, policy=policy)
    observations = all_observations(result, policy)

    assert len(observations) == 16
    for observation, bar_count in zip(observations, range(1, 17), strict=True):
        atr14 = observation.features[KEY_A].atr14
        if bar_count < 15:
            assert atr14 is None
        else:
            expected = expected_atr(bars[:bar_count])
            assert isinstance(atr14, Decimal)
            assert atr14 == expected
            assert atr14 > 0
    assert observations[-1].as_of == bars[-1].ts


def test_atr14_uses_full_history_not_the_truncated_feature_window() -> None:
    bars = make_series(25)
    short_policy = RecordingPolicy()
    long_policy = RecordingPolicy()

    short = run(bars, lookback_bars=2, policy=short_policy)
    long = run(bars, lookback_bars=30, policy=long_policy)

    short_observations = all_observations(short, short_policy)
    long_observations = all_observations(long, long_policy)
    expected_final = expected_atr(bars)

    assert short.final_observation.features[KEY_A].bars == tuple(bars[-2:])
    assert long.final_observation.features[KEY_A].bars == tuple(bars)
    assert short.final_observation.features[KEY_A].atr14 == expected_final
    assert long.final_observation.features[KEY_A].atr14 == expected_final
    for short_observation, long_observation in zip(
        short_observations, long_observations, strict=True
    ):
        assert (
            short_observation.features[KEY_A].atr14
            == long_observation.features[KEY_A].atr14
        )


def test_atr14_still_depends_on_history_outside_the_visible_window() -> None:
    head_a = make_series(5)
    head_b = [
        Bar(
            ts=bar.ts,
            open=bar.open - Decimal("8"),
            high=bar.high + Decimal("8"),
            low=bar.low - Decimal("8"),
            close=bar.close,
            volume=bar.volume,
            amount=bar.amount,
        )
        for bar in head_a
    ]
    tail = make_series(20, start=5)
    bars_a = head_a + tail
    bars_b = head_b + tail
    policy_a = RecordingPolicy()
    policy_b = RecordingPolicy()

    result_a = run(bars_a, lookback_bars=10, policy=policy_a)
    result_b = run(bars_b, lookback_bars=10, policy=policy_b)

    window_a = result_a.final_observation.features[KEY_A]
    window_b = result_b.final_observation.features[KEY_A]
    assert window_a.bars == window_b.bars == tuple(tail[-10:])
    assert window_a.atr14 is not None
    assert window_b.atr14 is not None
    assert window_a.atr14 != window_b.atr14
    assert window_a.atr14 == expected_atr(bars_a)
    assert window_b.atr14 == expected_atr(bars_b)


def test_atr14_does_not_read_bars_after_as_of() -> None:
    prefix = make_series(18)
    future_a = make_series(4, start=18)
    future_b = [
        Bar(
            ts=bar.ts,
            open=bar.open * Decimal("3"),
            high=bar.high * Decimal("3"),
            low=bar.low,
            close=bar.close,
            volume=bar.volume,
            amount=bar.amount,
        )
        for bar in future_a
    ]
    policy_a = RecordingPolicy()
    policy_b = RecordingPolicy()

    run(prefix + future_a, lookback_bars=5, policy=policy_a)
    run(prefix + future_b, lookback_bars=5, policy=policy_b)

    for index in range(len(prefix)):
        assert (
            policy_a.observations[index].features[KEY_A].atr14
            == policy_b.observations[index].features[KEY_A].atr14
        )
    assert policy_a.observations[len(prefix) - 1].as_of == prefix[-1].ts
    assert (
        policy_a.observations[-1].features[KEY_A].atr14
        != policy_b.observations[-1].features[KEY_A].atr14
    )


def test_late_listing_instrument_uses_only_its_own_full_history() -> None:
    bars_a = make_series(20, base=Decimal("100"))
    bars_b = [
        Bar(
            ts=BASE_TS + timedelta(minutes=4 + index),
            open=bar.open * Decimal("2") + Decimal("900"),
            high=bar.high * Decimal("2") + Decimal("900"),
            low=bar.low * Decimal("2") + Decimal("900"),
            close=bar.close * Decimal("2") + Decimal("900"),
            volume=bar.volume,
            amount=bar.amount,
        )
        for index, bar in enumerate(make_series(16))
    ]
    policy = RecordingPolicy()

    result = run_multi({KEY_A: bars_a, KEY_B: bars_b}, lookback_bars=5, policy=policy)
    observations = all_observations(result, policy)

    assert len(observations) == 20
    for observation in observations[:4]:
        assert set(observation.features) == {KEY_A}
    for observation in observations[4:]:
        assert set(observation.features) == {KEY_A, KEY_B}

    # B 的第 15 根出现在决策时钟第 18 步（下标 18）。
    for step in range(18, 20):
        b_count = step - 4 + 1
        observation = observations[step]
        assert observation.features[KEY_B].atr14 == expected_atr(bars_b[:b_count])
        assert observation.features[KEY_B].atr14 != expected_atr(bars_a[:b_count])
    assert result.final_observation.features[KEY_A].atr14 == expected_atr(bars_a)
    assert result.final_observation.features[KEY_B].atr14 == expected_atr(bars_b)


def test_non_finite_talib_atr_is_exposed_as_none() -> None:
    bars = make_series(16)
    huge = Decimal("1e400")
    bars[-1] = Bar(
        ts=bars[-1].ts,
        open=huge,
        high=huge,
        low=huge,
        close=huge,
        volume=Decimal("1000"),
        amount=Decimal("100000"),
    )
    policy = RecordingPolicy()

    result = run(bars, lookback_bars=20, policy=policy)

    assert policy.observations[-1].features[KEY_A].atr14 == expected_atr(bars[:15])
    assert policy.observations[-1].features[KEY_A].atr14 is not None
    assert result.final_observation.features[KEY_A].atr14 is None


def test_atr14_repeated_runs_are_identical() -> None:
    bars = make_series(20)
    first_policy = RecordingPolicy()
    second_policy = RecordingPolicy()

    first = run(bars, lookback_bars=5, policy=first_policy)
    second = run(bars, lookback_bars=5, policy=second_policy)

    assert first.final_observation == second.final_observation
    assert first_policy.observations == second_policy.observations


@pytest.mark.parametrize("count", [1, 14])
def test_short_history_yields_none_atr14_on_final_observation(count: int) -> None:
    result = run(make_series(count), lookback_bars=5)

    assert result.final_observation.features[KEY_A].atr14 is None


def test_atr14_matches_talib_prefixes_on_seeded_gap_flat_extreme_series() -> None:
    bars = make_seeded_series(120)
    policy = RecordingPolicy()

    result = run(bars, lookback_bars=7, policy=policy)
    observations = all_observations(result, policy)

    assert len(observations) == len(bars)
    for bar_count, observation in enumerate(observations, start=1):
        atr14 = observation.features[KEY_A].atr14
        if bar_count < 15:
            assert atr14 is None
        else:
            assert atr14 == expected_atr(bars[:bar_count])


def test_atr14_prefix_observations_unchanged_when_appending_future() -> None:
    prefix = make_series(20)
    extended = prefix + make_seeded_series(10, start=20)
    prefix_policy = RecordingPolicy()
    extended_policy = RecordingPolicy()

    prefix_result = run(prefix, lookback_bars=5, policy=prefix_policy)
    run(extended, lookback_bars=5, policy=extended_policy)

    prefix_observations = all_observations(prefix_result, prefix_policy)
    assert extended_policy.observations[: len(prefix_observations)] == prefix_observations


def test_backtest_advances_one_atr_update_per_visible_instrument_bar(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bars_a = make_seeded_series(20, seed=1)
    bars_b = make_seeded_series(17, seed=2, start=3)
    update_calls = 0
    original_update = WilderATRState.update

    def counting_update(
        self: WilderATRState, high: float, low: float, close: float
    ) -> Decimal | None:
        nonlocal update_calls
        update_calls += 1
        return original_update(self, high, low, close)

    def forbidden_talib_atr(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("热路径不应重新调用 TA-Lib 全历史 ATR")

    monkeypatch.setattr(WilderATRState, "update", counting_update)
    monkeypatch.setattr(talib, "ATR", forbidden_talib_atr)

    run_multi({KEY_A: bars_a, KEY_B: bars_b}, lookback_bars=5)

    assert update_calls == len(bars_a) + len(bars_b)


class InitialStopPolicy:
    """在 ATR14 首次可用的决策点用真实 helper 计算初始止损并请求开仓。"""

    def __init__(self) -> None:
        self.observations: list[Observation] = []
        self.opened = False

    def __call__(self, observation: Observation) -> Action:
        self.observations.append(observation)
        if self.opened or observation.positions:
            return Action()
        window = observation.features[KEY_A]
        stop_price = initial_stop_price(
            window,
            direction=Direction.LONG,
            reference_price=window.bars[-1].close,
            price_tick=Decimal("1"),
        )
        if stop_price is None:
            return Action()
        self.opened = True
        return Action(opens=[Open(instrument_key=KEY_A, stop_price=stop_price)])


def test_atr14_drives_initial_stop_in_end_to_end_run() -> None:
    bars = make_series(16)
    policy = InitialStopPolicy()

    result = run(bars, lookback_bars=5, policy=policy)

    expected_15 = expected_atr(bars[:15])
    assert policy.observations[14].features[KEY_A].atr14 == expected_15
    assert policy.observations[14].positions == ()
    assert len(result.final_observation.positions) == 1
    lot = result.final_observation.positions[0]
    expected_stop = (
        Decimal("114") - Decimal("2") * expected_15
    ).to_integral_value(rounding=ROUND_FLOOR)
    assert lot.initial_stop == expected_stop
    assert lot.initial_stop > 0
    assert result.final_observation.features[KEY_A].atr14 == expected_atr(bars)
