"""单次日线回测显式配置与服务 / CLI 统一校验测试（issue #114，BT01）。

验证同一份显式配置经共享入口或命令行进入时得到一致的策略身份、规范化参数
与最小滚动观察窗口：

- 双均线 5/20 与 10/20 均要求 21 根；未知版本、参数冲突与窗口过短明确拒绝，
  且不读取配置、行情库或数据库；
- 规范化请求保留显式 / 省略 ``price_tick`` 的区别与十进制规范字符串；
- 共享入口只接收显式配置，遗漏策略或版本不会回退默认冒烟策略，命令行仍
  负责默认冒烟策略、参数文本解析与输出格式；
- 命令行与共享入口对同一份显式配置发布的策略身份、参数与窗口一致。
"""

from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from app.cli import backtest as cli
from app.domain.dual_ma_strategy import (
    DUAL_MA_LONG_STRATEGY_ID,
    DUAL_MA_LONG_STRATEGY_VERSION,
    DualMALongStrategy,
)
from app.domain.enums import Interval
from app.domain.smoke_strategy import SmokeLongStrategy
from app.domain.strategy_registry import (
    StrategyBuildContext,
    StrategyDescriptor,
    StrategyRegistry,
)
from app.services.backtest.configuration import (
    ExplicitBacktestConfig,
    ValidatedBacktestConfiguration,
    validate_backtest_configuration,
)
from tests.market_seed import write_daily_attributed
from tests.test_cli_backtest import _run_args, install_settings, seed_database

KEY = "600000.XSHG"
PARENT_SPEC_CLOSES = [100.0] * 10 + [98.0] * 5 + [99.0] * 5 + [102.0] * 4


def _close_naive(day: int) -> datetime:
    return datetime(2024, 1, day, 7, 0)


def write_parent_spec_market(root: Path) -> None:
    """写入父规格 24 会话合成行情，带有效批次归属。"""
    rows: list[tuple[Any, ...]] = []
    for index, close in enumerate(PARENT_SPEC_CLOSES):
        day = index + 1
        for symbol in ("000300", "600000"):
            rows.append(
                (
                    "XSHG",
                    symbol,
                    _close_naive(day),
                    close,
                    close + 1.0,
                    close - 1.0,
                    close,
                    10000,
                    close * 10000,
                    3,
                )
            )
    write_daily_attributed(root, rows)


def _config(**overrides: object) -> ExplicitBacktestConfig:
    values: dict[str, object] = {
        "strategy_id": DUAL_MA_LONG_STRATEGY_ID,
        "strategy_version": DUAL_MA_LONG_STRATEGY_VERSION,
        "strategy_parameters": {"fast_period": 5, "slow_period": 20},
        "instrument_key": KEY,
        "start_date": datetime(2024, 1, 1).date(),
        "end_date": datetime(2024, 1, 24).date(),
        "initial_capital": Decimal("100000"),
        "lookback_bars": 21,
        "risk_free_rate_annual": Decimal("0"),
        "min_trade_unit": 100,
        "price_tick": Decimal("0.01"),
        "slippage": Decimal("0"),
        "fee_per_unit": Decimal("0"),
    }
    values.update(overrides)
    return ExplicitBacktestConfig(**values)  # type: ignore[arg-type]


def _dual_ma_cli_args(
    market_root: Path,
    output_root: Path,
    *,
    fast_period: int,
    lookback_bars: str = "21",
    strategy_version: str = DUAL_MA_LONG_STRATEGY_VERSION,
) -> list[str]:
    return _run_args(
        market_root,
        output_root,
        start_date="2024-01-01",
        end_date="2024-01-24",
        initial_capital="100000",
        lookback_bars=lookback_bars,
        risk_free_rate_annual="0",
        min_trade_unit="100",
        slippage="0",
        fee_per_unit="0",
        price_tick="0.01",
        strategy_id=DUAL_MA_LONG_STRATEGY_ID,
        strategy_version=strategy_version,
    ) + [
        "--strategy-param",
        f"fast_period={fast_period}",
        "--strategy-param",
        "slow_period=20",
    ]


@pytest.fixture
def cli_context(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Path, Path]:
    market_root = tmp_path / "market"
    write_parent_spec_market(market_root)
    url = seed_database(tmp_path)
    install_settings(monkeypatch, database_url=url, market_root=market_root)
    return market_root, tmp_path


def _manifest(directory: Path) -> dict[str, Any]:
    payload = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    assert isinstance(payload, dict)
    return payload


# ------------------------------------------------------------------ 共享入口


@pytest.mark.parametrize("fast_period", [5, 10])
def test_shared_validation_requires_21_bars_for_5_20_and_10_20(
    fast_period: int,
) -> None:
    validated = validate_backtest_configuration(
        _config(strategy_parameters={"fast_period": fast_period, "slow_period": 20})
    )

    assert isinstance(validated, ValidatedBacktestConfiguration)
    assert validated.strategy_id == DUAL_MA_LONG_STRATEGY_ID
    assert validated.strategy_version == DUAL_MA_LONG_STRATEGY_VERSION
    assert dict(validated.strategy_parameters) == {
        "fast_period": fast_period,
        "slow_period": 20,
    }
    assert validated.required_lookback_bars == 21
    assert validated.normalized_request["strategy_parameters"] == {
        "fast_period": fast_period,
        "slow_period": 20,
    }
    resolved = validated.selection.build(
        instrument_key=KEY,
        price_tick=Decimal("0.01"),
        parameters=validated.strategy_parameters,
    )
    assert isinstance(resolved.policy, DualMALongStrategy)
    assert resolved.policy.required_lookback_bars == 21


def test_shared_validation_normalizes_request_without_losing_price_tick_mode() -> None:
    explicit = validate_backtest_configuration(
        _config(
            initial_capital=Decimal("100000.00"),
            price_tick=Decimal("0.0100"),
            risk_free_rate_annual=Decimal("0.000"),
            slippage=Decimal("0.100"),
            fee_per_unit=Decimal("0.00030"),
        )
    )
    omitted = validate_backtest_configuration(_config(price_tick=None))

    assert explicit.normalized_request == {
        "strategy_id": DUAL_MA_LONG_STRATEGY_ID,
        "strategy_version": DUAL_MA_LONG_STRATEGY_VERSION,
        "strategy_parameters": {"fast_period": 5, "slow_period": 20},
        "instrument_key": KEY,
        "start_date": "2024-01-01",
        "end_date": "2024-01-24",
        "initial_capital": "100000",
        "lookback_bars": 21,
        "risk_free_rate_annual": "0",
        "min_trade_unit": 100,
        "price_tick": "0.01",
        "slippage": "0.1",
        "fee_per_unit": "0.0003",
    }
    assert omitted.normalized_request["price_tick"] is None
    assert explicit.normalized_request["price_tick"] == "0.01"


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"strategy_id": ""}, "strategy_id"),
        ({"strategy_id": "   "}, "strategy_id"),
        ({"strategy_version": ""}, "strategy_version"),
        ({"strategy_parameters": ["fast_period"]}, "strategy_parameters"),
    ],
)
def test_shared_configuration_requires_explicit_strategy_fields(
    overrides: dict[str, object],
    message: str,
) -> None:
    with pytest.raises(ValueError, match=message):
        _config(**overrides)


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"strategy_version": "9"}, "未知策略版本"),
        (
            {"strategy_parameters": {"fast_period": 20, "slow_period": 20}},
            "fast_lt_slow",
        ),
        ({"lookback_bars": 20}, "最小滚动观察窗口 21"),
        (
            {
                "strategy_parameters": {
                    "fast_period": 5,
                    "slow_period": 20,
                    "initial_capital": 1,
                }
            },
            "未声明参数：initial_capital",
        ),
    ],
)
def test_shared_validation_rejects_before_market_read(
    overrides: dict[str, object],
    message: str,
) -> None:
    with pytest.raises(ValueError, match=message):
        validate_backtest_configuration(_config(**overrides))


def test_shared_validation_rejects_non_daily_strategy() -> None:
    def factory(context: StrategyBuildContext) -> SmokeLongStrategy:
        return SmokeLongStrategy(context.instrument_key, context.price_tick)

    registry = StrategyRegistry()
    registry.register(
        StrategyDescriptor(
            strategy_id="minute-only",
            version="1",
            purpose="非日线测试策略",
            interval=Interval.MINUTE,
            minimum_lookback_bars=1,
        ),
        factory=factory,
    )

    with pytest.raises(ValueError, match="日线运行仅支持"):
        validate_backtest_configuration(
            _config(
                strategy_id="minute-only",
                strategy_version="1",
                strategy_parameters={},
            ),
            registry=registry,
        )


# ------------------------------------------------------------------ CLI 兼容


def test_cli_and_shared_entry_agree_on_identity_parameters_and_window(
    cli_context: tuple[Path, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, tmp_path = cli_context
    for fast_period in (5, 10):
        shared = validate_backtest_configuration(
            _config(
                strategy_parameters={
                    "fast_period": fast_period,
                    "slow_period": 20,
                }
            )
        )
        output_root = tmp_path / f"results-{fast_period}"

        assert cli.main(
            _dual_ma_cli_args(
                market_root,
                output_root,
                fast_period=fast_period,
            )
        ) == 0
        output = capsys.readouterr().out
        assert (
            f"策略：{shared.strategy_id}（版本 {shared.strategy_version}）"
            in output
        )
        assert (
            "策略参数："
            f"{cli._format_experiment_parameters(shared.strategy_parameters)}"
            in output
        )
        directory = next(iter(output_root.iterdir()))
        manifest = _manifest(directory)
        assert manifest["strategy"] == {
            "id": shared.strategy_id,
            "version": shared.strategy_version,
            "parameters": shared.normalized_request["strategy_parameters"],
        }
        assert manifest["lookback_bars"] == 21
        assert manifest["lookback_bars"] >= shared.required_lookback_bars


@pytest.mark.parametrize(
    ("overrides", "params", "message"),
    [
        (
            {"lookback_bars": "20"},
            ["--strategy-param", "fast_period=5", "--strategy-param", "slow_period=20"],
            "最小滚动观察窗口 21",
        ),
        (
            {"lookback_bars": "20"},
            [
                "--strategy-param",
                "fast_period=10",
                "--strategy-param",
                "slow_period=20",
            ],
            "最小滚动观察窗口 21",
        ),
        (
            {"strategy_version": "9"},
            ["--strategy-param", "fast_period=5", "--strategy-param", "slow_period=20"],
            "未知策略版本",
        ),
        (
            {},
            ["--strategy-param", "fast_period=20", "--strategy-param", "slow_period=20"],
            "fast_lt_slow",
        ),
    ],
)
def test_cli_rejects_invalid_explicit_config_before_reading_market(
    cli_context: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    overrides: dict[str, str],
    params: list[str],
    message: str,
) -> None:
    market_root, tmp_path = cli_context
    output_root = tmp_path / "results-invalid"

    def forbidden(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("显式配置校验失败不得读取配置、行情库或数据库")

    monkeypatch.setattr(cli, "get_settings", forbidden)
    monkeypatch.setattr(cli, "MarketStore", forbidden)
    monkeypatch.setattr(cli, "create_async_engine", forbidden)

    args = _run_args(
        market_root,
        output_root,
        start_date="2024-01-01",
        end_date="2024-01-24",
        initial_capital="100000",
        lookback_bars=overrides.get("lookback_bars", "21"),
        risk_free_rate_annual="0",
        min_trade_unit="100",
        slippage="0",
        fee_per_unit="0",
        price_tick="0.01",
        strategy_id=DUAL_MA_LONG_STRATEGY_ID,
        strategy_version=overrides.get(
            "strategy_version", DUAL_MA_LONG_STRATEGY_VERSION
        ),
    ) + params

    assert cli.main(args) == 1
    assert message in capsys.readouterr().err
    assert not output_root.exists() or list(output_root.iterdir()) == []


def test_cli_keeps_default_smoke_policy_and_output_while_shared_entry_has_no_default(
    cli_context: tuple[Path, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, tmp_path = cli_context
    output_root = tmp_path / "results-default"

    assert cli.main(
        _run_args(
            market_root,
            output_root,
            start_date="2024-01-01",
            end_date="2024-01-24",
            initial_capital="100000",
            lookback_bars="15",
            risk_free_rate_annual="0",
            min_trade_unit="100",
            slippage="0",
            fee_per_unit="0",
            price_tick="0.01",
        )
    ) == 0
    output = capsys.readouterr().out
    assert "策略：smoke-long（版本 1）" in output
    assert "策略用途：链路验证" in output
    manifest = _manifest(next(iter(output_root.iterdir())))
    assert manifest["strategy"] == {
        "id": "smoke-long",
        "version": "1",
        "parameters": {},
    }

    # 共享入口只接受显式策略；缺少 version 时明确失败，不回退到默认冒烟策略。
    with pytest.raises(ValueError, match="strategy_version"):
        _config(strategy_id="smoke-long", strategy_version="", strategy_parameters={})
