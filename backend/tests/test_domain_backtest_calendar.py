"""V2 环境交易日历与完整输入测试（issue #37）。

只通过公开入口验收：交易日历与环境的构造契约、run_backtest 只接受显式完整环境、
决策时钟完全来自日历、启用品种从首个有效会话到运行结束逐会话对齐，且所有校验都在
推进任何状态或调用策略前完成。
"""

from __future__ import annotations

import dataclasses
import inspect
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest

from app.domain.backtest import BacktestResult, run_backtest
from app.domain.environment import (
    AlwaysTradable,
    BacktestEnvironment,
    InstrumentSpec,
    Tradability,
    TradingCalendar,
)
from app.domain.strategy import Action, Bar, Observation

TZ = timezone(timedelta(hours=8))
BASE_TS = datetime(2026, 1, 5, 9, 0, tzinfo=TZ)
KEY_A = "rb2410.XSGE"
KEY_B = "ag2412.XSHG"


def make_spec(instrument_key: str = KEY_A, **overrides: Any) -> InstrumentSpec:
    values: dict[str, Any] = {
        "instrument_key": instrument_key,
        "price_tick": Decimal("1"),
        "min_trade_unit": 1,
        "slippage": Decimal("0"),
        "fee_per_unit": Decimal("0"),
    }
    values.update(overrides)
    return InstrumentSpec(**values)


def make_bar(index: int, **overrides: Any) -> Bar:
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


class RecordingPolicy:
    def __init__(self) -> None:
        self.observations: list[Observation] = []

    def __call__(self, observation: Observation) -> Action:
        self.observations.append(observation)
        return Action()


def make_calendar(indices: list[int]) -> TradingCalendar:
    return TradingCalendar(tuple(make_bar(index).ts for index in indices))


_UNSET = object()


def environment(
    calendar: Any,
    *,
    specs: Any = _UNSET,
    tradability: Any = _UNSET,
) -> BacktestEnvironment:
    return BacktestEnvironment(
        calendar=calendar,
        instrument_specs={KEY_A: make_spec()} if specs is _UNSET else specs,
        tradability=AlwaysTradable() if tradability is _UNSET else tradability,
    )


def run(
    bars: Any,
    calendar: TradingCalendar,
    *,
    specs: Any = _UNSET,
    tradability: Any = _UNSET,
    policy: RecordingPolicy | None = None,
    lookback_bars: int = 5,
) -> BacktestResult:
    return run_backtest(
        initial_capital=Decimal("100000"),
        bars=bars,
        environment=environment(calendar, specs=specs, tradability=tradability),
        lookback_bars=lookback_bars,
        policy=RecordingPolicy() if policy is None else policy,
    )


def test_trading_calendar_accepts_strict_aware_sessions_and_is_read_only() -> None:
    sessions = tuple(make_bar(index).ts for index in range(3))
    calendar = TradingCalendar(sessions)

    assert calendar.sessions == sessions
    with pytest.raises(dataclasses.FrozenInstanceError):
        calendar.sessions = ()  # type: ignore[misc]


@pytest.mark.parametrize(
    "sessions",
    [
        (),
        (datetime(2026, 1, 5, 9, 0),),
        (make_bar(1).ts, make_bar(0).ts),
        (make_bar(0).ts, make_bar(0).ts),
        (make_bar(0).ts, make_bar(0).ts.astimezone(UTC)),
        (make_bar(0).ts, datetime(2026, 1, 5, 9, 0)),
    ],
)
def test_trading_calendar_rejects_invalid_session_sequences(
    sessions: tuple[datetime, ...],
) -> None:
    with pytest.raises(ValueError):
        TradingCalendar(sessions)


@pytest.mark.parametrize(
    ("specs", "tradability"),
    [
        ({}, AlwaysTradable()),
        ({KEY_A: make_spec(KEY_A, price_tick=Decimal("0"))}, AlwaysTradable()),
        ({KEY_A: make_spec(KEY_B)}, AlwaysTradable()),
        ({KEY_A: "not-a-spec"}, AlwaysTradable()),
        ({KEY_A: make_spec()}, None),
        ({KEY_A: make_spec()}, object()),
    ],
)
def test_backtest_environment_rejects_missing_or_invalid_inputs(
    specs: Any, tradability: Any
) -> None:
    with pytest.raises(ValueError):
        environment(
            make_calendar([0]),
            specs=specs,
            tradability=tradability,
        )


def test_backtest_environment_rejects_non_calendar_and_read_only_specs() -> None:
    with pytest.raises(ValueError):
        BacktestEnvironment(
            calendar=(make_bar(0).ts,),  # type: ignore[arg-type]
            instrument_specs={KEY_A: make_spec()},
            tradability=AlwaysTradable(),
        )

    env = environment(make_calendar([0]))
    with pytest.raises(TypeError):
        env.instrument_specs[KEY_B] = make_spec(KEY_B)  # type: ignore[index]
    with pytest.raises(dataclasses.FrozenInstanceError):
        env.tradability = object()  # type: ignore[misc]


def test_run_backtest_requires_explicit_environment_before_policy_call() -> None:
    parameters = inspect.signature(run_backtest).parameters
    assert parameters["environment"].default is inspect.Parameter.empty
    assert "instrument_spec" not in parameters
    assert "tradability" not in parameters

    policy = RecordingPolicy()
    kwargs: dict[str, Any] = {
        "initial_capital": Decimal("100000"),
        "bars": [make_bar(0)],
        "lookback_bars": 5,
        "policy": policy,
    }
    with pytest.raises(TypeError):
        run_backtest(**kwargs)
    for invalid in (None, object()):
        with pytest.raises(ValueError):
            run_backtest(**kwargs, environment=invalid)
    assert policy.observations == []


def test_decision_clock_comes_from_calendar_even_before_first_valid_session() -> None:
    calendar = make_calendar([0, 1, 2])
    bars = [make_bar(1), make_bar(2)]
    policy = RecordingPolicy()

    result = run(bars, calendar, policy=policy)

    observations = [*policy.observations, result.final_observation]
    assert [observation.as_of for observation in observations] == list(calendar.sessions)
    assert observations[0].features == {}
    assert observations[0].known_at == calendar.sessions[0]
    assert observations[0].account.initial_capital == Decimal("100000")
    assert observations[1].features[KEY_A].bars == (bars[0],)
    assert observations[2].features[KEY_A].bars == tuple(bars)
    assert result.final_observation.as_of == calendar.sessions[-1]


def test_calendar_drives_multi_instrument_late_listing_observations() -> None:
    calendar = make_calendar([0, 1, 2])
    bars_a = [make_bar(index) for index in range(3)]
    bars_b = [
        make_bar(
            1,
            open=Decimal("200"),
            high=Decimal("201"),
            low=Decimal("199"),
            close=Decimal("200"),
        ),
        make_bar(
            2,
            open=Decimal("201"),
            high=Decimal("202"),
            low=Decimal("200"),
            close=Decimal("201"),
        ),
    ]
    specs = {KEY_A: make_spec(KEY_A), KEY_B: make_spec(KEY_B)}
    policy = RecordingPolicy()

    result = run({KEY_A: bars_a, KEY_B: bars_b}, calendar, specs=specs, policy=policy)

    observations = [*policy.observations, result.final_observation]
    assert [observation.as_of for observation in observations] == list(calendar.sessions)
    assert set(observations[0].features) == {KEY_A}
    assert set(observations[1].features) == {KEY_A, KEY_B}
    assert observations[1].features[KEY_B].bars == (bars_b[0],)
    assert result.final_observation.features[KEY_B].bars == tuple(bars_b)


@pytest.mark.parametrize(
    ("calendar_indices", "bars"),
    [
        # 缺中间交易日
        ([0, 1, 2], [make_bar(0), make_bar(2)]),
        # 首个有效会话之后缺少后续交易日
        ([0, 1, 2], [make_bar(0)]),
        # 非会话日 / 多余时刻
        ([0, 1], [make_bar(0), make_bar(2)]),
        # 日历结束后仍有多余 bar
        ([0, 1], [make_bar(0), make_bar(1), make_bar(2)]),
        # 重复时间
        ([0, 1], [make_bar(0), make_bar(0)]),
        # 逆序时间
        ([0, 1], [make_bar(1), make_bar(0)]),
    ],
)
def test_bar_calendar_misalignment_is_rejected_before_policy_call(
    calendar_indices: list[int], bars: list[Bar]
) -> None:
    policy = RecordingPolicy()

    with pytest.raises(ValueError):
        run(bars, make_calendar(calendar_indices), policy=policy)
    assert policy.observations == []


def test_late_instrument_missing_session_after_start_is_rejected_before_policy_call() -> None:
    calendar = make_calendar([0, 1, 2])
    specs = {KEY_A: make_spec(KEY_A), KEY_B: make_spec(KEY_B)}
    policy = RecordingPolicy()

    with pytest.raises(ValueError):
        run(
            {
                KEY_A: [make_bar(0), make_bar(1), make_bar(2)],
                KEY_B: [make_bar(1)],
            },
            calendar,
            specs=specs,
            policy=policy,
        )
    assert policy.observations == []


def test_disabled_unknown_or_dual_spec_shapes_are_rejected_before_policy_call() -> None:
    calendar = make_calendar([0, 1])
    bars = [make_bar(0), make_bar(1)]
    policy = RecordingPolicy()

    with pytest.raises(ValueError):
        run(
            {KEY_B: bars},
            calendar,
            specs={KEY_A: make_spec(KEY_A)},
            policy=policy,
        )

    with pytest.raises(ValueError):
        run(
            bars,
            calendar,
            specs={KEY_A: make_spec(KEY_A), KEY_B: make_spec(KEY_B)},
            policy=policy,
        )
    assert policy.observations == []


def test_always_tradable_overlay_must_be_explicit_in_environment() -> None:
    calendar = make_calendar([0, 1])
    env = environment(calendar)
    assert isinstance(env.tradability, Tradability)

    with pytest.raises(TypeError):
        BacktestEnvironment(  # type: ignore[call-arg]
            calendar=calendar,
            instrument_specs={KEY_A: make_spec()},
        )
