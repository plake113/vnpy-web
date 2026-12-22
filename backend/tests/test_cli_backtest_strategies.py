"""回测命令行 ``strategies`` 子命令测试（issue #72）。

验证离线查询的可观察行为：

- ``python -m app.cli.backtest strategies`` 打印本地显式登记的双均线多头与
  smoke-long 版本 1，smoke-long 标注链路验证、适用周期、最小滚动观察窗口、
  空专属参数与空关联约束；
- 查询不读取配置、不连接数据库或行情库，不创建回测结果或任何文件；
- 列表按标识、版本稳定排序，并展示参数名、类型、必填性、取值范围与关联约束；
- 命令不接受任意模块路径、模块参数或代码输入。
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from app.cli import backtest as cli
from app.domain.enums import Interval
from app.domain.strategy_registry import (
    StrategyConstraint,
    StrategyDescriptor,
    StrategyParameterSpec,
    StrategyParameterType,
    StrategyRegistry,
)


def test_strategies_lists_smoke_long_without_settings_database_or_market(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)

    def fail(*args: object, **kwargs: object) -> object:
        raise AssertionError("strategies 子命令不应访问配置、数据库或行情库")

    monkeypatch.setattr(cli, "get_settings", fail)
    monkeypatch.setattr(cli, "MarketStore", fail)
    monkeypatch.setattr(cli, "create_async_engine", fail)

    exit_code = cli.main(["strategies"])

    assert exit_code == 0
    output = capsys.readouterr().out
    assert "已登记策略：2 个" in output
    assert "策略：dual-ma-long（版本 1）" in output
    assert "参数：" in output
    assert "fast_period" in output
    assert "slow_period" in output
    assert "fast_lt_slow" in output
    assert "策略：smoke-long（版本 1）" in output
    assert "用途：链路验证" in output
    assert "适用周期：d（日线）" in output
    assert "最小滚动观察窗口：1 根" in output
    assert "参数：无专属参数" in output
    assert "关联约束：无" in output
    # 查询不产生回测结果或任何其他文件。
    assert list(tmp_path.iterdir()) == []


def test_strategies_prints_declared_parameters_constraints_and_stable_order(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    registry = StrategyRegistry()
    registry.register(
        StrategyDescriptor(
            strategy_id="zeta",
            version="1",
            purpose="较晚标识",
            interval=Interval.DAILY,
            minimum_lookback_bars=3,
        )
    )
    registry.register(
        StrategyDescriptor(
            strategy_id="demo",
            version="2",
            purpose="双均线研究示例",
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
                    name="risk_ratio",
                    value_type=StrategyParameterType.DECIMAL,
                    required=False,
                    description="风险比例",
                    minimum=Decimal("0"),
                    maximum=Decimal("0.05"),
                ),
            ),
            constraints=(
                StrategyConstraint(
                    code="fast_lt_slow",
                    parameters=("fast_period", "slow_period"),
                    description="fast_period 必须严格小于 slow_period",
                ),
            ),
        )
    )
    registry.register(
        StrategyDescriptor(
            strategy_id="demo",
            version="1",
            purpose="旧版本",
            interval=Interval.DAILY,
            minimum_lookback_bars=3,
        )
    )
    monkeypatch.setattr(cli, "builtin_strategy_registry", lambda: registry)

    exit_code = cli.main(["strategies"])

    assert exit_code == 0
    output = capsys.readouterr().out
    assert "已登记策略：3 个" in output
    demo_v1 = output.index("策略：demo（版本 1）")
    demo_v2 = output.index("策略：demo（版本 2）")
    zeta = output.index("策略：zeta（版本 1）")
    assert demo_v1 < demo_v2 < zeta

    assert "最小滚动观察窗口：21 根" in output
    assert "    - fast_period" in output
    assert "类型：integer（整数）" in output
    assert "必填：是" in output
    assert "必填：否" in output
    assert "取值范围：[1, +∞)" in output
    assert "取值范围：[0, 0.05]" in output
    assert "说明：快线周期" in output
    assert (
        "fast_lt_slow（fast_period、slow_period）："
        "fast_period 必须严格小于 slow_period"
    ) in output


def test_strategies_prints_one_sided_and_unbounded_ranges(
    capsys: pytest.CaptureFixture[str],
) -> None:
    registry = StrategyRegistry()
    registry.register(
        StrategyDescriptor(
            strategy_id="demo",
            version="1",
            purpose="边界参数",
            interval=Interval.DAILY,
            minimum_lookback_bars=1,
            parameters=(
                StrategyParameterSpec(
                    name="threshold",
                    value_type=StrategyParameterType.DECIMAL,
                    required=False,
                    description="阈值",
                    maximum=Decimal("1"),
                ),
                StrategyParameterSpec(
                    name="offset",
                    value_type=StrategyParameterType.INTEGER,
                    required=False,
                    description="偏移",
                ),
            ),
        )
    )

    exit_code = cli.list_strategies_command(registry=registry)

    assert exit_code == 0
    output = capsys.readouterr().out
    assert "取值范围：(-∞, 1]" in output
    assert "取值范围：未限定" in output


@pytest.mark.parametrize(
    "argv",
    [
        ["strategies", "arbitrary.module"],
        ["strategies", "arbitrary.module:strategy"],
        ["strategies", "--module", "arbitrary.module"],
        ["strategies", "--strategy-module", "arbitrary.module"],
    ],
)
def test_strategies_rejects_arbitrary_module_arguments(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as exc_info:
        cli.build_parser().parse_args(argv)

    assert exc_info.value.code != 0
