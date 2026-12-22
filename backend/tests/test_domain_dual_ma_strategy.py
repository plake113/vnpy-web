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
from app.domain.backtest import run_backtest
from app.domain.dual_ma_strategy import (
    DUAL_MA_LONG_DESCRIPTOR,
    DUAL_MA_LONG_STRATEGY_ID,
    DUAL_MA_LONG_STRATEGY_VERSION,
    DualMALongStrategy,
    DualMovingAverageLongStrategy,
)
from app.domain.enums import Direction
from app.domain.environment import AlwaysTradable, InstrumentSpec
from app.domain.stop_loss import initial_stop_price
from app.domain.strategy import (
    AccountSnapshot,
    Action,
    Bar,
    Close,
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
from tests.backtest_env import environment_for_bars
from tests.market_seed import write_daily_attributed
from tests.test_cli_backtest import _run_args
from tests.tradability import ScriptedTradability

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


# ------------------------------------------------------------------ 下穿平仓定义


def make_long_lot(
    lot_id: int = 1,
    *,
    instrument_key: str = KEY,
) -> LotView:
    return LotView(
        lot_id=lot_id,
        instrument_key=instrument_key,
        direction=Direction.LONG,
        entry_time=BASE_TS,
        entry_price=Decimal("100"),
        remaining_qty=100,
        initial_stop=Decimal("95"),
        current_stop=Decimal("95"),
        favorable_extreme=Decimal("103"),
    )


def test_cross_down_requires_previous_not_below_and_current_strictly_below() -> None:
    strategy = make_strategy(1, 2)
    position = make_long_lot()

    # 前一根快线高于慢线（100 > 99.5），当根快线 98 严格低于慢线 99：下穿，全量平仓。
    crossed_down = (
        make_bar(0, "99"),
        make_bar(1, "100"),
        make_bar(2, "98"),
    )
    action = strategy(
        make_observation(make_window(crossed_down), positions=(position,))
    )
    assert action == Action(closes=(Close(lot_id=1),))
    assert action.closes[0].close_fraction == Decimal("1")

    # 前一根快线等于慢线（100 == 100），当根 98 < 99：仍属于“不低于”，下穿。
    equal_previous = (
        make_bar(0, "100"),
        make_bar(1, "100"),
        make_bar(2, "98"),
    )
    assert strategy(
        make_observation(make_window(equal_previous), positions=(position,))
    ) == Action(closes=(Close(lot_id=1),))

    # 当根快线等于慢线：不是严格低于，不下穿。
    equal_current = (
        make_bar(0, "99"),
        make_bar(1, "100"),
        make_bar(2, "100"),
    )
    assert strategy(
        make_observation(make_window(equal_current), positions=(position,))
    ) == Action()

    # 持续位于下方（前一根快线已低于慢线）：不再下穿。
    sustained_below = (
        make_bar(0, "110"),
        make_bar(1, "100"),
        make_bar(2, "98"),
    )
    assert strategy(
        make_observation(make_window(sustained_below), positions=(position,))
    ) == Action()


def test_flat_cross_down_does_not_short_and_holding_closes_only_own_instrument() -> None:
    strategy = make_strategy(1, 2)
    bars = (make_bar(0, "99"), make_bar(1, "100"), make_bar(2, "98"))
    window = make_window(bars)

    # 空仓下穿不卖空也不开多。
    assert strategy(make_observation(window)) == Action()

    # 持仓下穿：按在场顺序全量平掉该标的全部批次，不动其他标的，也不调止损或加仓。
    own_a = make_long_lot(1)
    other = make_long_lot(2, instrument_key="000300.XSHG")
    own_b = make_long_lot(3)
    action = strategy(
        make_observation(window, positions=(own_a, other, own_b))
    )
    assert action == Action(closes=(Close(lot_id=1), Close(lot_id=3)))
    assert action.opens == ()
    assert action.stop_updates == ()

    # 持仓但窗口不足 slow_period + 1 根：等待，不发出任何平仓意图。
    short_window = make_window(bars[:2])
    assert strategy(
        make_observation(short_window, positions=(own_a,))
    ) == Action()
    assert strategy(
        make_observation(None, features={}, positions=(own_a,))
    ) == Action()


# ---------------------------------------------------- 引擎链路：开仓、下穿退出与止损优先级


def cycle_closes() -> list[str]:
    """fast=2 / slow=3 的两段式合成日线：第 18 根上穿、第 19 根开仓、第 21 根下穿。"""
    return ["100"] * 15 + ["100", "100", "102", "104", "103", "102", "101"]


def cycle_bars(
    *,
    closes: list[str] | None = None,
    overrides: dict[int, dict[str, str]] | None = None,
) -> list[Bar]:
    values = cycle_closes() if closes is None else list(closes)
    bars: list[Bar] = []
    for index, close in enumerate(values):
        override = (overrides or {}).get(index, {})
        bars.append(
            make_bar(
                index,
                override.get("close", close),
                open_price=override.get("open"),
                high=override.get("high"),
                low=override.get("low"),
            )
        )
    return bars


def run_cycle(
    *,
    closes: list[str] | None = None,
    overrides: dict[int, dict[str, str]] | None = None,
    tradability: object | None = None,
    strategy: DualMALongStrategy | None = None,
    policy: object | None = None,
):
    bars = cycle_bars(closes=closes, overrides=overrides)
    environment = environment_for_bars(
        bars,
        instrument_specs=InstrumentSpec(
            instrument_key=KEY,
            price_tick=Decimal("0.01"),
            min_trade_unit=100,
            slippage=Decimal("0"),
            fee_per_unit=Decimal("0"),
        ),
        tradability=AlwaysTradable() if tradability is None else tradability,
    )
    return run_backtest(
        initial_capital=Decimal("100000"),
        bars=bars,
        environment=environment,
        lookback_bars=4,
        policy=policy if policy is not None else (strategy or make_strategy(2, 3)),
    ), bars


class RecordingPolicy:
    """记录每次策略调用的观察与动作，便于区分策略意图与实际执行。"""

    def __init__(self, inner: DualMALongStrategy) -> None:
        self.inner = inner
        self.observations: list[Observation] = []
        self.actions: list[Action] = []

    def __call__(self, observation: Observation) -> Action:
        action = self.inner(observation)
        self.observations.append(observation)
        self.actions.append(action)
        return action


def test_engine_normal_cross_down_exit_on_next_bar() -> None:
    policy = RecordingPolicy(make_strategy(2, 3))
    result, bars = run_cycle(policy=policy)

    assert [event.kind for event in result.execution_ledger] == ["open", "close"]
    opened, closed = result.execution_ledger
    assert opened.session_ts == bars[18].ts
    assert opened.price == Decimal("104")
    assert opened.qty is not None and opened.qty > 0
    assert opened.fee == Decimal("0")
    assert closed.session_ts == bars[21].ts
    assert closed.reason == "策略全量平仓"
    assert closed.price == Decimal("101")
    assert closed.qty == opened.qty
    assert closed.realized_pnl == (Decimal("101") - Decimal("104")) * Decimal(
        opened.qty
    )

    # 策略在第 18 根收盘发出开仓意图，第 21 根收盘（下穿）发出全量平仓意图。
    action_at_cross_up = policy.actions[17]
    assert len(action_at_cross_up.opens) == 1
    assert action_at_cross_up.opens[0].instrument_key == KEY
    assert action_at_cross_up.opens[0].stop_price < bars[17].close
    assert policy.actions[20].closes == (Close(lot_id=1),)
    # 持仓期间不加仓、不主动调止损。
    for observation, action in zip(policy.observations, policy.actions, strict=True):
        if observation.positions:
            assert action.opens == ()
            assert action.stop_updates == ()

    assert len(result.trades) == 1
    trade = result.trades[0]
    assert trade.lot_id == 1
    assert trade.entry_time == bars[18].ts
    assert trade.exit_time == bars[21].ts
    assert trade.qty == opened.qty
    assert trade.outcome.value == "LOSS"
    assert trade.holding_sessions == 3
    assert trade.holding_calendar_days == 3
    assert result.final_observation.positions == ()


def test_engine_opening_gap_stop_takes_priority_over_queued_close() -> None:
    policy = RecordingPolicy(make_strategy(2, 3))
    result, bars = run_cycle(
        overrides={
            21: {"open": "95", "high": "96", "low": "94", "close": "95"},
        },
        policy=policy,
    )

    # 第 21 根收盘的下穿平仓意图存在，但第 22 根开盘跳空止损先成交。
    assert policy.actions[20].closes == (Close(lot_id=1),)
    assert [event.kind for event in result.execution_ledger] == [
        "open",
        "stop_loss",
        "ended",
    ]
    opened, stopped, ended = result.execution_ledger
    assert stopped.session_ts == bars[21].ts
    assert stopped.reason == "开盘跳空触发保护性止损"
    assert stopped.price == Decimal("95")
    assert stopped.qty == opened.qty
    assert stopped.realized_pnl == (Decimal("95") - Decimal("104")) * Decimal(
        opened.qty
    )
    assert ended.session_ts == bars[21].ts
    assert ended.lot_id == 1
    assert ended.instrument_key == KEY
    assert ended.reason == "批次已结束"
    # 不重复成交、不新增平仓交易，避免双重记账。
    assert ended.price is None
    assert ended.qty is None
    assert ended.fee is None
    assert ended.realized_pnl is None
    assert len(result.trades) == 1
    assert result.trades[0].exit_time == bars[21].ts
    assert result.trades[0].exit_price == Decimal("95")
    assert result.final_observation.positions == ()


def test_engine_records_skipped_open_when_next_bar_gaps_through_stop() -> None:
    policy = RecordingPolicy(make_strategy(2, 3))
    result, bars = run_cycle(
        overrides={
            18: {"open": "95", "high": "106", "low": "94", "close": "104"},
        },
        policy=policy,
    )

    assert len(policy.actions[17].opens) == 1
    assert [event.kind for event in result.execution_ledger] == ["skipped"]
    skipped = result.execution_ledger[0]
    assert skipped.session_ts == bars[18].ts
    assert skipped.reason == "开盘已穿过初始止损"
    assert skipped.price is None
    assert skipped.qty is None
    assert result.trades == ()
    assert result.final_observation.positions == ()


def test_engine_records_expired_open_and_expired_close_via_tradability() -> None:
    policy = RecordingPolicy(make_strategy(2, 3))
    bars = cycle_bars()
    open_expired, _ = run_cycle(
        tradability=ScriptedTradability(
            by_time={bars[18].ts: (False, True)},
        ),
        policy=policy,
    )
    assert len(policy.actions[17].opens) == 1
    assert [event.kind for event in open_expired.execution_ledger] == ["expired"]
    expired = open_expired.execution_ledger[0]
    assert expired.session_ts == bars[18].ts
    assert expired.reason == "下一根不可买入，开仓意图过期"
    assert open_expired.trades == ()
    assert open_expired.final_observation.positions == ()

    close_policy = RecordingPolicy(make_strategy(2, 3))
    close_expired, _ = run_cycle(
        tradability=ScriptedTradability(
            by_time={bars[21].ts: (True, False)},
        ),
        policy=close_policy,
    )
    assert close_policy.actions[20].closes == (Close(lot_id=1),)
    assert [event.kind for event in close_expired.execution_ledger] == [
        "open",
        "expired",
    ]
    expired_close = close_expired.execution_ledger[1]
    assert expired_close.session_ts == bars[21].ts
    assert expired_close.reason == "下一根不可卖出，平仓意图过期"
    assert close_expired.trades == ()
    assert [lot.lot_id for lot in close_expired.final_observation.positions] == [1]


def test_engine_waits_during_warmup_and_does_not_force_close_on_last_bar() -> None:
    # 第 6 根（索引 5）已形成上穿，但 ATR14 尚未预热完成（不足 15 根），只等待。
    warmup = run_cycle(
        closes=["100", "100", "100", "98", "98", "102", "102"],
    )[0]
    assert warmup.execution_ledger == ()
    assert warmup.trades == ()
    assert warmup.final_observation.positions == ()

    # 第 21 根（索引 20）收盘若是策略决策时刻会下穿，但它是末根，引擎不调用策略
    # 也不强制平仓：持仓保留，只有开仓成交，零笔平仓交易。
    last_bar_policy = RecordingPolicy(make_strategy(2, 3))
    last_bar, _ = run_cycle(
        closes=cycle_closes()[:-1],
        policy=last_bar_policy,
    )
    assert len(last_bar_policy.observations) == 20
    assert [event.kind for event in last_bar.execution_ledger] == ["open"]
    assert last_bar.trades == ()
    assert [lot.lot_id for lot in last_bar.final_observation.positions] == [1]
