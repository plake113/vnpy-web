"""内置双均线多头策略测试（issue #76）。

覆盖公开策略契约可观察行为：

- 快慢周期为正整数且快周期严格小于慢周期，参数约束与最小观察窗口随慢周期变化；
- 仅使用可见已收盘日线收盘价计算精确 SMA，不按显示精度取整；
- 前一根快线不高于慢线且当根严格高于才上穿，等号本身与持续在上方不触发；
- 仅空仓申请一次开仓，持仓不加仓；
- 初始止损沿用分形与 ATR14 规则，无效止损使该次信号作废；
- 父规格 24 根日线中 5/20 与 10/20 分别在第 21、23 根收盘发出开仓意图；
- 仅修改后续行情不影响截至原决策时刻的动作，且不依赖真实行情库或外部服务。
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from app.cli import backtest as cli
from app.domain.dual_ma_strategy import (
    DUAL_MA_LONG_DESCRIPTOR,
    DUAL_MA_LONG_STRATEGY_ID,
    DUAL_MA_LONG_STRATEGY_VERSION,
    DualMALongStrategy,
    DualMovingAverageLongStrategy,
)
from app.domain.enums import Direction
from app.domain.stop_loss import initial_stop_price
from app.domain.strategy import (
    AccountSnapshot,
    Action,
    Bar,
    FeatureWindow,
    LotView,
    Observation,
    Open,
)
from app.domain.strategy_catalog import builtin_strategy_registry
from app.domain.strategy_registry import (
    validate_strategy_lookback_bars,
    validate_strategy_parameters,
)
from app.services.backtest import (
    InstrumentMetadata,
    InstrumentSpecPreset,
    RunInput,
    run_daily_backtest,
)
from app.services.market_store import MarketStore
from tests.market_seed import write_daily_attributed
from tests.test_cli_backtest import _run_args

KEY = "600000.XSHG"
TZ = timezone(timedelta(hours=8))
BASE_TS = datetime(2026, 1, 5, 15, 0, tzinfo=TZ)


def make_bar(
    index: int,
    close: str,
    *,
    high: str | None = None,
    low: str | None = None,
    open_price: str | None = None,
) -> Bar:
    close_value = Decimal(close)
    return Bar(
        ts=BASE_TS + timedelta(days=index),
        open=close_value if open_price is None else Decimal(open_price),
        high=close_value + 1 if high is None else Decimal(high),
        low=close_value - 1 if low is None else Decimal(low),
        close=close_value,
        volume=Decimal("10000"),
        amount=close_value * Decimal("10000"),
    )


def parent_spec_bars(
    *,
    tail: tuple[str, ...] = ("102", "102", "102", "102"),
) -> tuple[Bar, ...]:
    """父规格 24 根合成日线：1–10 为 100，11–15 为 98，16–20 为 99，21–24 为 102。"""
    closes = (
        ["100"] * 10
        + ["98"] * 5
        + ["99"] * 5
        + list(tail)
    )
    assert len(closes) == 24
    return tuple(make_bar(index, close) for index, close in enumerate(closes))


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


def make_window(
    bars: tuple[Bar, ...],
    *,
    atr14: Decimal | None = Decimal("1"),
) -> FeatureWindow:
    return FeatureWindow(bars=bars, atr14=atr14)


def make_observation(
    window: FeatureWindow | None,
    *,
    positions: tuple[LotView, ...] = (),
    features: dict[str, FeatureWindow] | None = None,
) -> Observation:
    selected = features
    if selected is None:
        selected = {} if window is None else {KEY: window}
    as_of = (
        window.bars[-1].ts
        if window is not None and window.bars
        else BASE_TS
    )
    return Observation(
        as_of=as_of,
        known_at=as_of,
        features=selected,
        account=make_account(),
        positions=positions,
    )


def make_strategy(
    fast_period: int = 5,
    slow_period: int = 20,
    *,
    price_tick: Decimal = Decimal("0.01"),
) -> DualMALongStrategy:
    return DualMALongStrategy(
        instrument_key=KEY,
        price_tick=price_tick,
        fast_period=fast_period,
        slow_period=slow_period,
    )


def expected_open_action(
    strategy: DualMALongStrategy,
    window: FeatureWindow,
) -> Action:
    stop = initial_stop_price(
        window,
        direction=Direction.LONG,
        reference_price=window.bars[-1].close,
        price_tick=strategy.price_tick,
    )
    assert stop is not None
    assert Decimal("0") < stop < window.bars[-1].close
    return Action(opens=(Open(KEY, stop),))


# ------------------------------------------------------------------ 身份与参数约束


def test_strategy_constants_descriptor_and_registration() -> None:
    assert DUAL_MA_LONG_STRATEGY_ID == "dual-ma-long"
    assert DUAL_MA_LONG_STRATEGY_VERSION == "1"
    assert DualMovingAverageLongStrategy is DualMALongStrategy
    assert DUAL_MA_LONG_DESCRIPTOR.strategy_id == DUAL_MA_LONG_STRATEGY_ID
    assert DUAL_MA_LONG_DESCRIPTOR.version == DUAL_MA_LONG_STRATEGY_VERSION
    assert DUAL_MA_LONG_DESCRIPTOR.parameters[0].name == "fast_period"
    assert DUAL_MA_LONG_DESCRIPTOR.parameters[1].name == "slow_period"
    assert DUAL_MA_LONG_DESCRIPTOR.parameters[0].minimum == 1
    assert DUAL_MA_LONG_DESCRIPTOR.parameters[1].minimum == 2
    assert DUAL_MA_LONG_DESCRIPTOR.constraints[0].code == "fast_lt_slow"

    registry = builtin_strategy_registry()
    resolved = registry.resolve(
        DUAL_MA_LONG_STRATEGY_ID,
        DUAL_MA_LONG_STRATEGY_VERSION,
        instrument_key=KEY,
        price_tick=Decimal("0.01"),
        parameters={"fast_period": 5, "slow_period": 20},
    )
    assert isinstance(resolved.policy, DualMALongStrategy)
    assert resolved.policy.fast_period == 5
    assert resolved.policy.slow_period == 20
    assert resolved.parameters == {"fast_period": 5, "slow_period": 20}


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"fast_period": 0}, "fast_period"),
        ({"fast_period": -1}, "fast_period"),
        ({"fast_period": True}, "fast_period"),
        ({"fast_period": Decimal("5")}, "fast_period"),
        ({"slow_period": 1}, "slow_period"),
        ({"slow_period": False}, "slow_period"),
        ({"fast_period": 20, "slow_period": 20}, "fast_lt_slow"),
        ({"fast_period": 21, "slow_period": 20}, "fast_lt_slow"),
    ],
)
def test_strategy_rejects_invalid_periods(
    kwargs: dict[str, object],
    message: str,
) -> None:
    base: dict[str, object] = {"fast_period": 5, "slow_period": 20}
    base.update(kwargs)
    with pytest.raises(ValueError, match=message):
        DualMALongStrategy(
            instrument_key=KEY,
            price_tick=Decimal("0.01"),
            fast_period=base["fast_period"],  # type: ignore[arg-type]
            slow_period=base["slow_period"],  # type: ignore[arg-type]
        )


def test_parameters_and_lookback_validation_depend_on_slow_period() -> None:
    assert validate_strategy_parameters(
        DUAL_MA_LONG_DESCRIPTOR,
        {"slow_period": 20, "fast_period": 5},
    ) == {"fast_period": 5, "slow_period": 20}
    with pytest.raises(ValueError, match="fast_lt_slow"):
        validate_strategy_parameters(
            DUAL_MA_LONG_DESCRIPTOR,
            {"fast_period": 20, "slow_period": 20},
        )

    assert DUAL_MA_LONG_DESCRIPTOR.minimum_lookback_bars_for(
        {"fast_period": 5, "slow_period": 20}
    ) == 21
    assert validate_strategy_lookback_bars(
        DUAL_MA_LONG_DESCRIPTOR,
        21,
        parameters={"fast_period": 5, "slow_period": 20},
    ) == 21
    assert validate_strategy_lookback_bars(
        DUAL_MA_LONG_DESCRIPTOR,
        11,
        parameters={"fast_period": 5, "slow_period": 10},
    ) == 11
    with pytest.raises(ValueError) as exc_info:
        validate_strategy_lookback_bars(
            DUAL_MA_LONG_DESCRIPTOR,
            20,
            parameters={"fast_period": 5, "slow_period": 20},
        )
    text = str(exc_info.value)
    assert "最小滚动观察窗口 21" in text
    assert "配置错误" in text
    assert "正常预热" in text

    assert make_strategy(5, 20).required_lookback_bars == 21
    with pytest.raises(ValueError, match="依赖策略参数"):
        validate_strategy_lookback_bars(DUAL_MA_LONG_DESCRIPTOR, 21)


# ------------------------------------------------------------------ 上穿定义


def test_cross_up_requires_previous_not_above_and_current_strictly_above() -> None:
    strategy = make_strategy(1, 2)

    # 前一根快慢线相等（100 == 100），当根快线 102 严格高于慢线 101：上穿。
    equal_previous = (
        make_bar(0, "100"),
        make_bar(1, "100"),
        make_bar(2, "102"),
    )
    window = make_window(equal_previous, atr14=Decimal("0.5"))
    action = strategy(make_observation(window))
    assert action == expected_open_action(strategy, window)
    assert len(action.opens) == 1

    # 当根快线与慢线相等：不是严格高于，不触发。
    equal_current = (
        make_bar(0, "103"),
        make_bar(1, "100"),
        make_bar(2, "100"),
    )
    assert strategy(make_observation(make_window(equal_current))) == Action()

    # 持续位于上方（前一根快线已高于慢线）：不重复触发。
    sustained = (
        make_bar(0, "100"),
        make_bar(1, "100"),
        make_bar(2, "102"),
        make_bar(3, "103"),
    )
    assert strategy(make_observation(make_window(sustained))) == Action()

    # 下穿不卖空也不开多。
    cross_down = (
        make_bar(0, "110"),
        make_bar(1, "102"),
        make_bar(2, "100"),
    )
    assert strategy(make_observation(make_window(cross_down))) == Action()


def test_sma_comparison_keeps_exact_precision_without_display_rounding() -> None:
    # 若把收盘价按显示精度取整到两位小数会变成 100.00 == 100.00 而漏掉上穿；
    # 精确值 100.004 > 100.000 应识别为上穿。
    strategy = make_strategy(1, 2)
    bars = (
        make_bar(0, "100.000", high="101", low="99"),
        make_bar(1, "100.000", high="101", low="99"),
        make_bar(2, "100.004", high="101.004", low="99.004"),
    )
    window = make_window(bars, atr14=Decimal("0.5"))
    action = strategy(make_observation(window))
    assert action == expected_open_action(strategy, window)


# ------------------------------------------------------------------ 父规格 24 根日线


def test_parent_spec_bars_signal_open_intent_at_bars_21_and_23() -> None:
    bars = parent_spec_bars()
    fast_5 = make_strategy(5, 20)
    fast_10 = make_strategy(10, 20)

    for end in range(1, 21):
        window = make_window(bars[:end], atr14=Decimal("1"))
        observation = make_observation(window)
        assert fast_5(observation) == Action()
        assert fast_10(observation) == Action()

    # 第 21 根收盘：5/20 上穿，10/20 等待。
    window_21 = make_window(bars[:21], atr14=Decimal("1"))
    action_5 = fast_5(make_observation(window_21))
    assert action_5 == expected_open_action(fast_5, window_21)
    assert fast_10(make_observation(window_21)) == Action()

    # 第 22 根收盘：5/20 持续在上方不再触发，10/20 仍等待。
    window_22 = make_window(bars[:22], atr14=Decimal("1"))
    assert fast_5(make_observation(window_22)) == Action()
    assert fast_10(make_observation(window_22)) == Action()

    # 第 23 根收盘：10/20 上穿，5/20 不重复。
    window_23 = make_window(bars[:23], atr14=Decimal("1"))
    action_10 = fast_10(make_observation(window_23))
    assert action_10 == expected_open_action(fast_10, window_23)
    assert fast_5(make_observation(window_23)) == Action()

    # 第 24 根收盘：10/20 已持续在上方，不重复触发。
    window_24 = make_window(bars[:24], atr14=Decimal("1"))
    assert fast_5(make_observation(window_24)) == Action()
    assert fast_10(make_observation(window_24)) == Action()


def test_holding_position_waits_without_adding() -> None:
    strategy = make_strategy(5, 20)
    window = make_window(parent_spec_bars()[:21], atr14=Decimal("1"))
    lot = LotView(
        lot_id=1,
        instrument_key=KEY,
        direction=Direction.LONG,
        entry_time=BASE_TS,
        entry_price=Decimal("100"),
        remaining_qty=100,
        initial_stop=Decimal("95"),
        current_stop=Decimal("95"),
        favorable_extreme=Decimal("103"),
    )
    observation = make_observation(window, positions=(lot,))

    assert strategy(observation) == Action()


def test_missing_or_short_window_waits() -> None:
    strategy = make_strategy(5, 20)
    bars = parent_spec_bars()

    assert strategy(make_observation(None, features={})) == Action()
    assert strategy(
        make_observation(
            make_window(bars[:21]),
            features={"other.XSHG": make_window(bars[:21])},
        )
    ) == Action()
    assert strategy(make_observation(make_window(()))) == Action()
    # 只有慢周期根数（20）少于 slow_period + 1（21）：属于预热不足，只等待。
    assert strategy(make_observation(make_window(bars[:20]))) == Action()


def test_invalid_initial_stop_voids_signal_and_requires_new_cross() -> None:
    strategy = make_strategy(1, 2)

    # 缺少 ATR14：初始止损不可得，信号作废。
    bars = (make_bar(0, "100"), make_bar(1, "100"), make_bar(2, "102"))
    assert strategy(make_observation(make_window(bars, atr14=None))) == Action()

    # ATR14 为 0 且无合格分形：兜底止损等于收盘价，不严格低于收盘价，信号作废。
    flat_lows = (
        make_bar(0, "100", high="200", low="1"),
        make_bar(1, "100", high="200", low="1"),
        make_bar(2, "102", high="200", low="1"),
    )
    assert strategy(
        make_observation(make_window(flat_lows, atr14=Decimal("0")))
    ) == Action()

    # ATR14 过大导致兜底止损不为正：信号作废。
    assert strategy(
        make_observation(make_window(flat_lows, atr14=Decimal("60")))
    ) == Action()

    # 下一根仍在上方且没有新的上穿：不延续已作废意图。
    next_bar = (*bars, make_bar(3, "103"))
    assert strategy(
        make_observation(make_window(next_bar, atr14=Decimal("0.5")))
    ) == Action()

    # 先下穿再重新上穿：产生新的上穿信号。
    recovered = (
        *bars,
        make_bar(3, "103"),
        make_bar(4, "80"),
        make_bar(5, "80"),
        make_bar(6, "90"),
    )
    window = make_window(recovered, atr14=Decimal("0.5"))
    assert strategy(make_observation(window)) == expected_open_action(strategy, window)


def test_modifying_future_bars_does_not_change_earlier_actions() -> None:
    original = parent_spec_bars()

    # 5/20 在索引 20（第 21 根）决策；只修改索引 21 之后的行情。
    strategy_5 = make_strategy(5, 20)
    modified_after_21 = parent_spec_bars(tail=("102", "50", "50", "60"))
    for end in range(1, 22):
        original_window = make_window(original[:end], atr14=Decimal("1"))
        modified_window = make_window(modified_after_21[:end], atr14=Decimal("1"))
        assert strategy_5(make_observation(original_window)) == strategy_5(
            make_observation(modified_window)
        )

    # 10/20 在索引 22（第 23 根）决策；只修改索引 23 的行情。
    strategy_10 = make_strategy(10, 20)
    modified_after_23 = parent_spec_bars(tail=("102", "102", "102", "50"))
    for end in range(1, 24):
        original_window = make_window(original[:end], atr14=Decimal("1"))
        modified_window = make_window(modified_after_23[:end], atr14=Decimal("1"))
        assert strategy_10(make_observation(original_window)) == strategy_10(
            make_observation(modified_window)
        )


# ------------------------------------------------------------------ 真实日线服务链路


def close_naive(day: int) -> datetime:
    return datetime(2024, 1, day, 7, 0)


def close_utc(day: int) -> datetime:
    return datetime(2024, 1, day, 7, 0, tzinfo=UTC)


def write_parent_spec_fixture(root: Path) -> None:
    closes = ["100"] * 10 + ["98"] * 5 + ["99"] * 5 + ["102"] * 4
    rows: list[tuple[Any, ...]] = []
    for index, text in enumerate(closes):
        day = index + 1
        close = float(text)
        rows.append(
            (
                "XSHG",
                "000300",
                close_naive(day),
                close,
                close + 1,
                close - 1,
                close,
                10000,
                close * 10000,
                3,
            )
        )
        rows.append(
            (
                "XSHG",
                "600000",
                close_naive(day),
                close,
                close + 1,
                close - 1,
                close,
                10000,
                close * 10000,
                3,
            )
        )
    write_daily_attributed(root, rows)


def make_run_input(
    strategy: DualMALongStrategy,
) -> RunInput:
    parameters = {
        "fast_period": strategy.fast_period,
        "slow_period": strategy.slow_period,
    }
    return RunInput(
        instrument_key=KEY,
        start_date=date(2024, 1, 1),
        end_date=date(2024, 1, 24),
        initial_capital=Decimal("100000"),
        lookback_bars=21,
        risk_free_rate_annual=Decimal("0"),
        spec_preset=InstrumentSpecPreset(
            price_tick=None,
            min_trade_unit=100,
            slippage=Decimal("0"),
            fee_per_unit=Decimal("0"),
        ),
        policy=strategy,
        strategy_id=DUAL_MA_LONG_STRATEGY_ID,
        strategy_version=DUAL_MA_LONG_STRATEGY_VERSION,
        strategy_parameters=parameters,
        metadata=InstrumentMetadata(tick_size=Decimal("0.01"), lot_size=None),
    )


def test_dual_ma_strategy_runs_isolated_parent_spec_daily_fixture(
    tmp_path: Path,
) -> None:
    root = tmp_path / "market"
    write_parent_spec_fixture(root)
    sessions = [close_utc(day) for day in range(1, 25)]

    for fast, expected_session_index in ((5, 21), (10, 23)):
        store = MarketStore(root)
        try:
            result = run_daily_backtest(
                store,
                make_run_input(make_strategy(fast, 20)),
            )
        finally:
            store.close()

        assert [event.kind for event in result.execution_ledger] == ["open"]
        assert result.execution_ledger[0].session_ts == sessions[expected_session_index]
        assert result.execution_ledger[0].instrument_key == KEY
        assert result.execution_ledger[0].price == Decimal("102")
        assert result.context.strategy_id == DUAL_MA_LONG_STRATEGY_ID
        assert result.context.strategy_version == DUAL_MA_LONG_STRATEGY_VERSION
        assert dict(result.context.strategy_parameters) == {
            "fast_period": fast,
            "slow_period": 20,
        }


def test_cli_rejects_dual_ma_invalid_configuration_before_reading_market(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    output_root = tmp_path / "results"

    def forbidden(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("配置校验失败不得读取配置、行情库或数据库")

    monkeypatch.setattr(cli, "get_settings", forbidden)
    monkeypatch.setattr(cli, "MarketStore", forbidden)
    monkeypatch.setattr(cli, "create_async_engine", forbidden)

    # 慢周期 20 需要窗口至少 21 根；窗口 20 属于配置错误。
    args = _run_args(
        tmp_path / "market",
        output_root,
        strategy_id=DUAL_MA_LONG_STRATEGY_ID,
        strategy_version=DUAL_MA_LONG_STRATEGY_VERSION,
        lookback_bars="20",
    ) + [
        "--strategy-param",
        "fast_period=5",
        "--strategy-param",
        "slow_period=20",
    ]
    assert cli.main(args) == 1
    error = capsys.readouterr().err
    assert "最小滚动观察窗口 21" in error
    assert "配置错误" in error
    assert not output_root.exists()

    # 快周期不小于慢周期：约束校验在读行情前失败。
    args = _run_args(
        tmp_path / "market",
        output_root,
        strategy_id=DUAL_MA_LONG_STRATEGY_ID,
        strategy_version=DUAL_MA_LONG_STRATEGY_VERSION,
        lookback_bars="21",
    ) + [
        "--strategy-param",
        "fast_period=20",
        "--strategy-param",
        "slow_period=20",
    ]
    assert cli.main(args) == 1
    assert "fast_lt_slow" in capsys.readouterr().err
    assert not output_root.exists()
