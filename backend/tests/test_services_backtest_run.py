"""内存运行服务与运行输入测试（issue #44）。

用临时 Parquet 行情与测试元数据验证：

- 全部显式运行输入在构造时校验并保留于运行上下文，缺失无风险利率、非法资金 /
  回看 / 利率 / 策略标识等均拒绝，不设隐式默认；
- 调用链完整贯通：参考日历 → 区间与逐会话完整性校验 → 日线适配 → 规格组装 →
  显式 ``AlwaysTradable`` → V2 引擎，产出最终 Observation、逐日快照、执行账本与
  平仓交易；
- 服务接受任意 Policy、不写结果文件也不访问数据库；
- 运行上下文记载 AlwaysTradable 名称/版本与交易规格四项来源。
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from app.domain.environment import InstrumentSpec
from app.domain.strategy import (
    Action,
    Close,
    Observation,
    Open,
)
from app.services.backtest import (
    ALWAYS_TRADABLE_NAME,
    ALWAYS_TRADABLE_VERSION,
    InstrumentMetadata,
    InstrumentSpecPreset,
    InstrumentSpecSources,
    RunContext,
    RunInput,
    RunResult,
    SpecFieldSource,
    run_daily_backtest,
)
from app.services.market_store import MarketStore
from tests.market_seed import write_daily_attributed

CANDIDATE_KEY = "600000.XSHG"

CANDIDATE_PRICES: dict[int, tuple[float, float, float, float]] = {
    2: (11.0, 11.5, 10.8, 11.2),
    3: (11.2, 11.8, 11.1, 11.4),
    4: (11.4, 12.0, 11.3, 11.8),
    5: (11.8, 12.2, 11.6, 12.0),
}


def close_utc(day: int) -> datetime:
    """交易日 15:00 上海收盘 = 07:00 UTC（aware）。"""
    return datetime(2024, 1, day, 7, 0, tzinfo=UTC)


def close_naive(day: int) -> datetime:
    return datetime(2024, 1, day, 7, 0)


def daily_row(
    mic: str,
    symbol: str,
    moment: datetime,
    *,
    open_price: float = 10.05,
    high_price: float = 10.25,
    low_price: float = 9.95,
    close_price: float = 10.15,
    volume: int = 300,
    amount: float = 3045.75,
    bar_count: int = 3,
) -> tuple[Any, ...]:
    return (
        mic,
        symbol,
        moment,
        open_price,
        high_price,
        low_price,
        close_price,
        volume,
        amount,
        bar_count,
    )


def write_store_rows(
    root: Path,
    *,
    reference_days: tuple[int, ...] = (2, 3, 4, 5),
    candidate_days: tuple[int, ...] = (2, 3, 4, 5),
) -> None:
    rows: list[tuple[Any, ...]] = []
    for day in reference_days:
        rows.append(daily_row("XSHG", "000300", close_naive(day)))
    for day in candidate_days:
        open_price, high_price, low_price, close_price = CANDIDATE_PRICES[day]
        rows.append(
            daily_row(
                "XSHG",
                "600000",
                close_naive(day),
                open_price=open_price,
                high_price=high_price,
                low_price=low_price,
                close_price=close_price,
                volume=500,
                amount=close_price * 500,
            )
        )
    write_daily_attributed(root, rows)


def make_store(root: Path, **overrides: Any) -> MarketStore:
    write_store_rows(root, **overrides)
    return MarketStore(root)


def metadata_with_tick() -> InstrumentMetadata:
    """模拟 ``instruments`` 只给出 ``tick_size``、``lot_size`` 为空的当前库现状。"""
    return InstrumentMetadata(tick_size=Decimal("0.01"), lot_size=None)


def full_preset(**overrides: object) -> InstrumentSpecPreset:
    values: dict[str, object] = {
        "price_tick": Decimal("0.01"),
        "min_trade_unit": 100,
        "slippage": Decimal("0.001"),
        "fee_per_unit": Decimal("0.0003"),
    }
    values.update(overrides)
    return InstrumentSpecPreset(**values)  # type: ignore[arg-type]


def tick_only_preset(**overrides: object) -> InstrumentSpecPreset:
    values: dict[str, object] = {
        "price_tick": None,
        "min_trade_unit": 100,
        "slippage": Decimal("0.001"),
        "fee_per_unit": Decimal("0.0003"),
    }
    values.update(overrides)
    return InstrumentSpecPreset(**values)  # type: ignore[arg-type]


class ScriptedPolicy:
    """第一次调用开多、第二次调用全平的确定性脚本策略。"""

    def __init__(self, key: str) -> None:
        self._key = key
        self.observations: list[Observation] = []

    def __call__(self, observation: Observation) -> Action:
        self.observations.append(observation)
        if len(self.observations) == 1:
            return Action(opens=(Open(self._key, Decimal("10.50")),))
        if len(self.observations) == 2 and observation.positions:
            return Action(
                closes=tuple(Close(lot.lot_id) for lot in observation.positions)
            )
        return Action()


class PassivePolicy:
    """从不产生意图的策略，用于验证服务接受任意 Policy。"""

    def __init__(self) -> None:
        self.observations: list[Observation] = []

    def __call__(self, observation: Observation) -> Action:
        self.observations.append(observation)
        return Action()


_UNSET = object()


def make_run_input(
    policy: object = _UNSET,
    **overrides: object,
) -> RunInput:
    values: dict[str, object] = {
        "instrument_key": CANDIDATE_KEY,
        "start_date": date(2024, 1, 2),
        "end_date": date(2024, 1, 5),
        "initial_capital": Decimal("100000"),
        "lookback_bars": 3,
        "risk_free_rate_annual": Decimal("0.015"),
        "spec_preset": tick_only_preset(),
        "policy": (
            ScriptedPolicy(CANDIDATE_KEY) if policy is _UNSET else policy
        ),
        "strategy_id": "scripted-long",
        "strategy_version": "1.0.0",
        "metadata": metadata_with_tick(),
    }
    values.update(overrides)
    return RunInput(**values)  # type: ignore[arg-type]


@pytest.fixture
def store(tmp_path: Path) -> MarketStore:
    root = tmp_path / "market"
    instance = make_store(root)
    try:
        yield instance
    finally:
        instance.close()


# ------------------------------------------------------------------ 成功路径与上下文


def test_run_daily_backtest_orchestrates_full_chain_and_records_context(
    store: MarketStore,
) -> None:
    policy = ScriptedPolicy(CANDIDATE_KEY)
    preset = tick_only_preset()
    metadata = metadata_with_tick()
    run_input = make_run_input(
        policy=policy,
        spec_preset=preset,
        metadata=metadata,
    )

    result = run_daily_backtest(store, run_input)

    assert isinstance(result, RunResult)
    context = result.context
    assert isinstance(context, RunContext)
    # 全部显式输入保存在运行上下文中。
    assert context.instrument_key == CANDIDATE_KEY
    assert context.start_date == date(2024, 1, 2)
    assert context.end_date == date(2024, 1, 5)
    assert context.initial_capital == Decimal("100000")
    assert context.lookback_bars == 3
    assert context.risk_free_rate_annual == Decimal("0.015")
    assert context.spec_preset == preset
    assert context.metadata == metadata
    assert context.policy is policy
    assert context.strategy_id == "scripted-long"
    assert context.strategy_version == "1.0.0"
    # 实际参考日历会话与本地起止交易日两端包含。
    assert context.sessions == tuple(close_utc(day) for day in (2, 3, 4, 5))
    assert context.first_session == close_utc(2)
    assert context.last_session == close_utc(5)
    assert context.session_count == 4
    # 规格从元数据 + 预设组装，并记录每项来源。
    assert context.instrument_spec == InstrumentSpec(
        instrument_key=CANDIDATE_KEY,
        price_tick=Decimal("0.01"),
        min_trade_unit=100,
        slippage=Decimal("0.001"),
        fee_per_unit=Decimal("0.0003"),
    )
    assert context.spec_sources == InstrumentSpecSources(
        price_tick=SpecFieldSource.METADATA,
        min_trade_unit=SpecFieldSource.PRESET,
        slippage=SpecFieldSource.PRESET,
        fee_per_unit=SpecFieldSource.PRESET,
    )
    # AlwaysTradable 是服务显式选择的运行假设，名称/版本进入上下文。
    assert context.tradability_name == ALWAYS_TRADABLE_NAME == "AlwaysTradable"
    assert context.tradability_version == ALWAYS_TRADABLE_VERSION == "1"

    # 引擎结果：逐日快照、执行账本、平仓交易与最终 Observation。
    assert len(result.snapshots) == context.session_count
    assert result.snapshots[0].as_of == close_utc(2)
    assert result.snapshots[-1].as_of == close_utc(5)
    assert result.final_observation.as_of == close_utc(5)
    assert len(result.trades) == 1
    trade = result.trades[0]
    assert trade.lot_id == 1
    assert trade.instrument_key == CANDIDATE_KEY
    assert trade.realized_pnl > 0
    assert result.final_observation.account.realized_equity == (
        Decimal("100000") + trade.realized_pnl
    )
    assert [event.seq for event in result.execution_ledger] == [1, 2]
    assert [event.kind for event in result.execution_ledger] == ["open", "close"]
    assert [event.session_ts for event in result.execution_ledger] == [
        close_utc(3),
        close_utc(4),
    ]
    assert result.executions == tuple(
        event.record for event in result.execution_ledger
    )

    # 策略只收到除最后一日外的决策时点 Observation，且看到真实日线特征。
    assert [obs.as_of for obs in policy.observations] == [
        close_utc(2),
        close_utc(3),
        close_utc(4),
    ]
    assert len(policy.observations[0].features[CANDIDATE_KEY].bars) == 1
    assert policy.observations[0].features[CANDIDATE_KEY].bars[0].close == Decimal(
        "11.2"
    )


def test_service_accepts_arbitrary_policy_and_explicit_zero_risk_free_rate(
    store: MarketStore,
) -> None:
    policy = PassivePolicy()
    metadata = InstrumentMetadata(tick_size=None, lot_size=100)
    preset = full_preset()
    result = run_daily_backtest(
        store,
        make_run_input(
            policy=policy,
            risk_free_rate_annual=Decimal("0"),
            spec_preset=preset,
            metadata=metadata,
        ),
    )

    assert result.context.risk_free_rate_annual == Decimal("0")
    assert len(policy.observations) == 3
    assert all(obs.account.realized_equity == Decimal("100000") for obs in policy.observations)
    assert result.trades == ()
    assert result.execution_ledger == ()
    assert len(result.snapshots) == 4
    # 预设补齐 price_tick，元数据提供 min_trade_unit。
    assert result.context.instrument_spec.price_tick == Decimal("0.01")
    assert result.context.instrument_spec.min_trade_unit == 100
    assert result.context.spec_sources == InstrumentSpecSources(
        price_tick=SpecFieldSource.PRESET,
        min_trade_unit=SpecFieldSource.METADATA,
        slippage=SpecFieldSource.PRESET,
        fee_per_unit=SpecFieldSource.PRESET,
    )


def test_repeated_runs_with_same_input_are_deterministic(store: MarketStore) -> None:
    def run_once() -> RunResult:
        return run_daily_backtest(
            store, make_run_input(policy=ScriptedPolicy(CANDIDATE_KEY))
        )

    first = run_once()
    second = run_once()

    assert first.snapshots == second.snapshots
    assert first.execution_ledger == second.execution_ledger
    assert first.trades == second.trades
    assert first.final_observation == second.final_observation
    assert first.context.sessions == second.context.sessions
    assert first.context.instrument_spec == second.context.instrument_spec
    assert first.context.spec_sources == second.context.spec_sources


def test_service_does_not_write_result_files_or_modify_market_root(
    tmp_path: Path,
) -> None:
    root = tmp_path / "market"
    store = make_store(root)
    try:
        before = sorted(
            path.relative_to(root).as_posix() for path in root.rglob("*")
        )
        result = run_daily_backtest(
            store, make_run_input(policy=PassivePolicy())
        )
        after = sorted(
            path.relative_to(root).as_posix() for path in root.rglob("*")
        )
    finally:
        store.close()

    assert result.context.session_count == 4
    assert after == before
    assert not (tmp_path / "results").exists()


# ------------------------------------------------------------------ 输入校验与失败路径


def test_risk_free_rate_is_required_without_implicit_default() -> None:
    base: dict[str, object] = {
        "instrument_key": CANDIDATE_KEY,
        "start_date": date(2024, 1, 2),
        "end_date": date(2024, 1, 5),
        "initial_capital": Decimal("100000"),
        "lookback_bars": 3,
        "spec_preset": tick_only_preset(),
        "policy": PassivePolicy(),
        "strategy_id": "passive",
        "strategy_version": "1",
    }
    with pytest.raises(TypeError):
        RunInput(**base)  # type: ignore[call-arg]

    with pytest.raises(ValueError, match="risk_free_rate_annual"):
        make_run_input(risk_free_rate_annual=None)


@pytest.mark.parametrize(
    "value",
    [
        Decimal("-0.001"),
        Decimal("NaN"),
        Decimal("Infinity"),
        0.015,
        "0.015",
        True,
    ],
)
def test_invalid_risk_free_rate_is_rejected(value: object) -> None:
    with pytest.raises(ValueError, match="risk_free_rate_annual"):
        make_run_input(risk_free_rate_annual=value)


@pytest.mark.parametrize(
    "value",
    [
        Decimal("0"),
        Decimal("-1000"),
        Decimal("NaN"),
        Decimal("Infinity"),
        100000,
        "100000",
        True,
    ],
)
def test_invalid_initial_capital_is_rejected(value: object) -> None:
    with pytest.raises(ValueError, match="initial_capital"):
        make_run_input(initial_capital=value)


@pytest.mark.parametrize("value", [0, -1, True, 3.0, "3"])
def test_invalid_lookback_bars_is_rejected(value: object) -> None:
    with pytest.raises(ValueError, match="lookback_bars"):
        make_run_input(lookback_bars=value)


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        (
            {"start_date": datetime(2024, 1, 2), "end_date": date(2024, 1, 5)},
            "start_date",
        ),
        ({"start_date": "2024-01-02"}, "start_date"),
        ({"end_date": "2024-01-05"}, "end_date"),
        (
            {"start_date": date(2024, 1, 5), "end_date": date(2024, 1, 2)},
            "不能晚于",
        ),
    ],
)
def test_invalid_run_dates_are_rejected(
    overrides: dict[str, object], field: str
) -> None:
    with pytest.raises(ValueError, match=field):
        make_run_input(**overrides)


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"instrument_key": "600000"}, "instrument_key"),
        ({"instrument_key": 123}, "instrument_key"),
        ({"policy": None}, "policy"),
        ({"policy": "not-callable"}, "policy"),
        ({"strategy_id": ""}, "strategy_id"),
        ({"strategy_id": "   "}, "strategy_id"),
        ({"strategy_id": 1}, "strategy_id"),
        ({"strategy_version": ""}, "strategy_version"),
        ({"strategy_version": " "}, "strategy_version"),
        ({"spec_preset": None}, "spec_preset"),
        ({"spec_preset": "bad"}, "spec_preset"),
        ({"metadata": "bad"}, "metadata"),
    ],
)
def test_invalid_identity_policy_and_spec_inputs_are_rejected(
    overrides: dict[str, object], field: str
) -> None:
    with pytest.raises(ValueError, match=field):
        make_run_input(**overrides)


def test_service_rejects_non_run_input(store: MarketStore) -> None:
    with pytest.raises(ValueError, match="RunInput"):
        run_daily_backtest(store, "not-input")  # type: ignore[arg-type]


def test_service_rejects_non_session_endpoints_and_missing_candidate_session(
    tmp_path: Path,
) -> None:
    store = make_store(tmp_path / "missing", candidate_days=(2, 4, 5))
    try:
        with pytest.raises(ValueError, match="起始交易日.*不是.*交易日"):
            run_daily_backtest(
                store,
                make_run_input(
                    policy=PassivePolicy(),
                    start_date=date(2024, 1, 1),
                    end_date=date(2024, 1, 5),
                ),
            )
        with pytest.raises(ValueError, match="缺少.*2024-01-03"):
            run_daily_backtest(store, make_run_input(policy=PassivePolicy()))
    finally:
        store.close()


def test_service_rejects_missing_or_conflicting_spec_fields(
    store: MarketStore,
) -> None:
    # 预设缺费用，元数据没有费用字段：明确拒绝，不补 0。
    with pytest.raises(ValueError, match="fee_per_unit"):
        run_daily_backtest(
            store,
            make_run_input(
                policy=PassivePolicy(),
                spec_preset=tick_only_preset(fee_per_unit=None),
            ),
        )
    # 预设缺 min_trade_unit 且元数据 lot_size 为空。
    with pytest.raises(ValueError, match="min_trade_unit"):
        run_daily_backtest(
            store,
            make_run_input(
                policy=PassivePolicy(),
                spec_preset=tick_only_preset(min_trade_unit=None),
            ),
        )
    # 元数据 tick_size 与预设冲突。
    with pytest.raises(ValueError, match="price_tick.*不一致"):
        run_daily_backtest(
            store,
            make_run_input(
                policy=PassivePolicy(),
                spec_preset=full_preset(price_tick=Decimal("0.005")),
                metadata=InstrumentMetadata(
                    tick_size=Decimal("0.01"), lot_size=None
                ),
            ),
        )


def test_invalid_ohlc_in_market_store_is_rejected_before_policy_call(
    tmp_path: Path,
) -> None:
    root = tmp_path / "bad-ohlc-market"
    rows: list[tuple[Any, ...]] = []
    for day in (2, 3, 4, 5):
        rows.append(daily_row("XSHG", "000300", close_naive(day)))
        open_price, high_price, low_price, close_price = CANDIDATE_PRICES[day]
        if day == 3:
            close_price = 12.0
        rows.append(
            daily_row(
                "XSHG",
                "600000",
                close_naive(day),
                open_price=open_price,
                high_price=high_price,
                low_price=low_price,
                close_price=close_price,
                volume=500,
                amount=close_price * 500,
            )
        )
    write_daily_attributed(root, rows)
    bad_store = MarketStore(root)
    policy = PassivePolicy()
    try:
        with pytest.raises(ValueError) as excinfo:
            run_daily_backtest(bad_store, make_run_input(policy=policy))
    finally:
        bad_store.close()

    message = str(excinfo.value)
    assert CANDIDATE_KEY in message
    assert "bar_data[1]" in message
    assert close_utc(3).isoformat() in message
    assert "OHLC 价格关系非法" in message
    assert "close=Decimal('12.0')" in message
    assert "high=Decimal('11.8')" in message
    assert "low=Decimal('11.1')" in message
    assert "open=Decimal('11.2')" in message
    assert policy.observations == []
