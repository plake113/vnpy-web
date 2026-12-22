"""回测 CLI 策略参数校验、约束与最小观察窗口测试（issue #75）。

用临时 Parquet 日线、临时 SQLite 元数据与临时结果根目录验证：

- 合法参数按描述符校验后构建策略实例，并计入 v3 结果包 manifest 的
  ``strategy.parameters``；仅改变参数值不提升策略版本、不改变行情快照；
- 缺项、未知项、重复键、类型错误、非有限值、布尔冒充整数、越界值与跨参数
  关联约束均在读取行情前失败、非零退出且不发布结果；
- 运行 ``lookback_bars`` 小于策略最小滚动观察窗口属于配置错误，与运行初期
  可见数据不足的正常预热可区分；策略参数不能覆盖资金、交易规格或观察窗口；
- 策略专属参数不能使用环境保留字段名。
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest

from app.cli import backtest as cli
from app.domain.enums import Interval
from app.domain.strategy import Action, Observation
from app.domain.strategy_catalog import builtin_strategy_registry
from app.domain.strategy_registry import (
    StrategyBuildContext,
    StrategyConstraint,
    StrategyDescriptor,
    StrategyParameterSpec,
    StrategyParameterType,
    StrategyRegistry,
)
from tests.test_cli_backtest import (
    _run_args,
    install_settings,
    seed_database,
    write_market_fixture,
)

STRATEGY_ID = "param-dual"
STRATEGY_VERSION = "1"
INSTRUMENT_KEY = "600000.XSHG"


class _RecordingPolicy:
    strategy_id = STRATEGY_ID
    strategy_version = STRATEGY_VERSION

    def __init__(
        self,
        parameters: dict[str, int | Decimal],
        observed_window_lengths: list[int],
    ) -> None:
        self.parameters = parameters
        self.observed_window_lengths = observed_window_lengths

    def __call__(self, observation: Observation) -> Action:
        window = observation.features.get(INSTRUMENT_KEY)
        if window is not None:
            self.observed_window_lengths.append(len(window.bars))
        return Action()


def _descriptor() -> StrategyDescriptor:
    return StrategyDescriptor(
        strategy_id=STRATEGY_ID,
        version=STRATEGY_VERSION,
        purpose="参数校验链路验证",
        interval=Interval.DAILY,
        minimum_lookback_bars=21,
        parameters=(
            StrategyParameterSpec(
                name="fast_period",
                value_type=StrategyParameterType.INTEGER,
                required=True,
                description="快线周期",
                minimum=1,
            ),
            StrategyParameterSpec(
                name="slow_period",
                value_type=StrategyParameterType.INTEGER,
                required=True,
                description="慢线周期",
                minimum=2,
            ),
            StrategyParameterSpec(
                name="ratio",
                value_type=StrategyParameterType.DECIMAL,
                required=False,
                description="比例",
                minimum=Decimal("0"),
                maximum=Decimal("0.05"),
            ),
        ),
        constraints=(
            StrategyConstraint(
                code="fast_lt_slow",
                parameters=("fast_period", "slow_period"),
                description="fast_period 必须严格小于 slow_period",
                check=lambda parameters: (
                    parameters["fast_period"] < parameters["slow_period"]
                ),
            ),
        ),
    )


@pytest.fixture
def cli_context(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Path, Path, list[int], list[dict[str, int | Decimal]]]:
    market_root = tmp_path / "market"
    write_market_fixture(market_root, sessions=24)
    url = seed_database(tmp_path)
    install_settings(monkeypatch, database_url=url, market_root=market_root)
    observed: list[int] = []
    built: list[dict[str, int | Decimal]] = []
    descriptor = _descriptor()

    def factory(context: StrategyBuildContext) -> _RecordingPolicy:
        built.append(dict(context.parameters))
        return _RecordingPolicy(dict(context.parameters), observed)

    def registry() -> StrategyRegistry:
        instance = builtin_strategy_registry()
        instance.register(descriptor, factory=factory)
        return instance

    monkeypatch.setattr(cli, "builtin_strategy_registry", registry)
    return market_root, tmp_path, observed, built


def _manifest(directory: Path) -> dict[str, object]:
    payload = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    assert isinstance(payload, dict)
    return payload


def _param_args(
    *,
    fast: str | None = None,
    slow: str | None = None,
    ratio: str | None = None,
    extra: list[str] | None = None,
) -> list[str]:
    args: list[str] = []
    if fast is not None:
        args.extend(["--strategy-param", f"fast_period={fast}"])
    if slow is not None:
        args.extend(["--strategy-param", f"slow_period={slow}"])
    if ratio is not None:
        args.extend(["--strategy-param", f"ratio={ratio}"])
    if extra:
        args.extend(extra)
    return args


def test_valid_parameters_are_passed_to_strategy_and_published(
    cli_context: tuple[Path, Path, list[int], list[dict[str, int | Decimal]]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, tmp_path, observed, built = cli_context
    first_root = tmp_path / "results-first"
    second_root = tmp_path / "results-second"

    first_args = _run_args(
        market_root,
        first_root,
        end_date="2024-01-24",
        lookback_bars="21",
        strategy_id=STRATEGY_ID,
        strategy_version=STRATEGY_VERSION,
    ) + _param_args(fast="5", slow="20", ratio="0.0150")
    assert cli.main(first_args) == 0
    output = capsys.readouterr().out
    assert f"策略：{STRATEGY_ID}（版本 {STRATEGY_VERSION}）" in output
    assert "策略参数：fast_period=5，ratio=0.015，slow_period=20" in output

    first_directory = next(iter(first_root.iterdir()))
    first_manifest = _manifest(first_directory)
    assert first_manifest["schema_version"] == 3
    assert first_manifest["strategy"] == {
        "id": STRATEGY_ID,
        "version": STRATEGY_VERSION,
        "parameters": {
            "fast_period": 5,
            "ratio": "0.015",
            "slow_period": 20,
        },
    }
    # 策略参数不能覆盖资金、观察窗口或交易规格。
    assert first_manifest["initial_capital"] == "100000"
    assert first_manifest["lookback_bars"] == 21
    instrument_spec = first_manifest["instrument_spec"]
    assert isinstance(instrument_spec, dict)
    assert instrument_spec["min_trade_unit"] == 100
    assert instrument_spec["slippage"] == "0.001"
    assert instrument_spec["fee_per_unit"] == "0.0003"

    assert built == [
        {
            "fast_period": 5,
            "ratio": Decimal("0.0150"),
            "slow_period": 20,
        }
    ]
    # 窗口 21 是配置下限；前 20 个会话可见数据不足属于正常预热，不报错。
    assert observed[:21] == list(range(1, 22))
    assert all(length == 21 for length in observed[20:])
    assert len(observed) > 21

    second_args = _run_args(
        market_root,
        second_root,
        end_date="2024-01-24",
        lookback_bars="21",
        strategy_id=STRATEGY_ID,
        strategy_version=STRATEGY_VERSION,
    ) + _param_args(fast="10", slow="20")
    assert cli.main(second_args) == 0
    capsys.readouterr()
    second_directory = next(iter(second_root.iterdir()))
    second_manifest = _manifest(second_directory)

    assert second_manifest["strategy"] == {
        "id": STRATEGY_ID,
        "version": STRATEGY_VERSION,
        "parameters": {"fast_period": 10, "slow_period": 20},
    }
    assert second_manifest["run_id"] != first_manifest["run_id"]
    assert second_manifest["market_data"]["snapshot_id"] == first_manifest[
        "market_data"
    ]["snapshot_id"]  # type: ignore[index]
    assert built[-1] == {"fast_period": 10, "slow_period": 20}


@pytest.mark.parametrize(
    ("overrides", "params", "message"),
    [
        (
            {},
            _param_args(fast="5"),
            "缺少必填参数：slow_period",
        ),
        (
            {},
            _param_args(fast="5", slow="20", extra=["--strategy-param", "extra=1"]),
            "未声明参数：extra",
        ),
        (
            {},
            [
                "--strategy-param",
                "fast_period=5",
                "--strategy-param",
                "fast_period=6",
                "--strategy-param",
                "slow_period=20",
            ],
            "策略参数重复：fast_period",
        ),
        (
            {},
            _param_args(fast="abc", slow="20"),
            "策略参数 fast_period 必须是整数",
        ),
        (
            {},
            _param_args(fast="5.5", slow="20"),
            "策略参数 fast_period 必须是整数",
        ),
        (
            {},
            _param_args(fast="True", slow="20"),
            "策略参数 fast_period 必须是整数",
        ),
        (
            {},
            _param_args(fast="5", slow="20", ratio="abc"),
            "策略参数 ratio 不是合法十进制数",
        ),
        (
            {},
            _param_args(fast="5", slow="20", ratio="NaN"),
            "策略参数 ratio 必须是有限数值",
        ),
        (
            {},
            _param_args(fast="5", slow="20", ratio="Infinity"),
            "策略参数 ratio 必须是有限数值",
        ),
        (
            {},
            _param_args(fast="0", slow="20"),
            "不能小于下限 1",
        ),
        (
            {},
            _param_args(fast="5", slow="20", ratio="0.5"),
            "不能大于上限 0.05",
        ),
        (
            {},
            _param_args(fast="20", slow="20"),
            "fast_lt_slow",
        ),
        (
            {},
            _param_args(fast="30", slow="20"),
            "fast_period 必须严格小于 slow_period",
        ),
        (
            {"lookback_bars": "20"},
            _param_args(fast="5", slow="20"),
            "最小滚动观察窗口 21",
        ),
        (
            {},
            _param_args(
                fast="5",
                slow="20",
                extra=["--strategy-param", "initial_capital=1"],
            ),
            "未声明参数：initial_capital",
        ),
    ],
)
def test_invalid_parameters_fail_before_reading_market_and_publish_nothing(
    cli_context: tuple[Path, Path, list[int], list[dict[str, int | Decimal]]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    overrides: dict[str, str],
    params: list[str],
    message: str,
) -> None:
    market_root, tmp_path, _observed, built = cli_context
    output_root = tmp_path / "results"

    def forbidden(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("策略参数校验失败不得读取配置、行情库或数据库")

    monkeypatch.setattr(cli, "get_settings", forbidden)
    monkeypatch.setattr(cli, "MarketStore", forbidden)
    monkeypatch.setattr(cli, "create_async_engine", forbidden)

    exit_code = cli.main(
        _run_args(
            market_root,
            output_root,
            end_date="2024-01-24",
            lookback_bars=overrides.get("lookback_bars", "21"),
            strategy_id=STRATEGY_ID,
            strategy_version=STRATEGY_VERSION,
        )
        + params
    )

    assert exit_code == 1
    error = capsys.readouterr().err
    assert message in error
    assert not output_root.exists() or list(output_root.iterdir()) == []
    assert built == []


def test_lookback_config_error_is_distinct_from_normal_warmup(
    cli_context: tuple[Path, Path, list[int], list[dict[str, int | Decimal]]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, tmp_path, observed, _built = cli_context
    output_root = tmp_path / "results"

    exit_code = cli.main(
        _run_args(
            market_root,
            output_root,
            end_date="2024-01-24",
            lookback_bars="20",
            strategy_id=STRATEGY_ID,
            strategy_version=STRATEGY_VERSION,
        )
        + _param_args(fast="5", slow="20")
    )
    assert exit_code == 1
    error = capsys.readouterr().err
    assert "配置错误" in error
    assert "正常预热" in error
    assert not output_root.exists()
    assert observed == []

    assert (
        cli.main(
            _run_args(
                market_root,
                output_root,
                end_date="2024-01-24",
                lookback_bars="21",
                strategy_id=STRATEGY_ID,
                strategy_version=STRATEGY_VERSION,
            )
            + _param_args(fast="5", slow="20")
        )
        == 0
    )
    capsys.readouterr()
    # 正常运行会在前 20 个会话看到不足 21 根的窗口并等待，属于预热而非配置错误。
    assert observed[0] == 1
    assert observed[19] == 20
    assert observed[20] == 21
