"""策略参数校验、关联约束与最小观察窗口测试（issue #75）。

覆盖领域层可观察行为：

- 显式声明之外拒绝缺失必填项、未知参数、类型错误、非有限十进制、布尔冒充整数、
  越界值与跨参数关联约束；
- 关联约束必须绑定可调用校验函数，失败时定位约束代码、参数与说明；
- 策略专属参数不能使用环境保留字段名（资金、交易规格、观察窗口、风险额度等）；
- 最小滚动观察窗口校验区分配置错误与运行初期正常预热；
- 同一登记项构建策略实例时统一应用上述校验。
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal

import pytest

from app.domain.enums import Interval
from app.domain.strategy import Action, Observation
from app.domain.strategy_registry import (
    RESERVED_STRATEGY_PARAMETER_NAMES,
    StrategyConstraint,
    StrategyDescriptor,
    StrategyParameterSpec,
    StrategyParameterType,
    StrategyRegistry,
    validate_strategy_lookback_bars,
    validate_strategy_parameters,
)


def _fast_lt_slow(parameters: Mapping[str, int | Decimal]) -> bool:
    return parameters["fast_period"] < parameters["slow_period"]


def _dual_ma_descriptor() -> StrategyDescriptor:
    return StrategyDescriptor(
        strategy_id="demo-dual",
        version="1",
        purpose="参数校验测试策略",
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
                check=_fast_lt_slow,
            ),
        ),
    )


# ------------------------------------------------------------------ 保留字段名


@pytest.mark.parametrize(
    "name",
    [
        "initial_capital",
        "lookback_bars",
        "risk_free_rate_annual",
        "price_tick",
        "min_trade_unit",
        "slippage",
        "fee_per_unit",
        "instrument_key",
        "start_date",
        "end_date",
        "per_trade_risk_ratio",
        "monthly_risk_limit_ratio",
        "strategy_id",
        "strategy_version",
    ],
)
def test_descriptor_rejects_reserved_environment_parameter_names(name: str) -> None:
    assert name in RESERVED_STRATEGY_PARAMETER_NAMES
    with pytest.raises(ValueError, match="保留字段"):
        StrategyDescriptor(
            strategy_id="demo",
            version="1",
            purpose="保留字段测试",
            interval=Interval.DAILY,
            minimum_lookback_bars=1,
            parameters=(
                StrategyParameterSpec(
                    name=name,
                    value_type=StrategyParameterType.INTEGER,
                    required=True,
                    description="试图覆盖运行条件",
                ),
            ),
        )


def test_constraint_rejects_non_callable_check() -> None:
    with pytest.raises(ValueError, match="校验函数"):
        StrategyConstraint(
            code="fast_lt_slow",
            parameters=("fast_period", "slow_period"),
            description="快线小于慢线",
            check="not-callable",  # type: ignore[arg-type]
        )


# ------------------------------------------------------------------ 参数校验


def test_validate_parameters_accepts_declared_values_and_sorts() -> None:
    descriptor = _dual_ma_descriptor()

    validated = validate_strategy_parameters(
        descriptor,
        {"slow_period": 20, "fast_period": 5, "ratio": Decimal("0.0150")},
    )

    assert list(validated) == ["fast_period", "ratio", "slow_period"]
    assert validated == {
        "fast_period": 5,
        "ratio": Decimal("0.0150"),
        "slow_period": 20,
    }


def test_validate_parameters_allows_omitting_optional_parameter() -> None:
    descriptor = _dual_ma_descriptor()

    assert validate_strategy_parameters(
        descriptor, {"fast_period": 5, "slow_period": 20}
    ) == {"fast_period": 5, "slow_period": 20}


@pytest.mark.parametrize(
    ("parameters", "message"),
    [
        ({"fast_period": 5}, "缺少必填参数：slow_period"),
        ({"slow_period": 20}, "缺少必填参数：fast_period"),
        (
            {"fast_period": 5, "slow_period": 20, "extra": 1},
            "未声明参数：extra",
        ),
        (
            {"fast_period": 5, "slow_period": 20, "fast_period_": 1},
            "未声明参数：fast_period_",
        ),
    ],
)
def test_validate_parameters_rejects_missing_and_unknown_fields(
    parameters: dict[str, int],
    message: str,
) -> None:
    with pytest.raises(ValueError, match=message):
        validate_strategy_parameters(_dual_ma_descriptor(), parameters)


def test_validate_parameters_rejects_non_mapping_and_bad_names() -> None:
    descriptor = _dual_ma_descriptor()

    with pytest.raises(ValueError, match="必须是映射"):
        validate_strategy_parameters(descriptor, [("fast_period", 5)])  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="策略参数名"):
        validate_strategy_parameters(
            descriptor,
            {" fast_period": 5, "slow_period": 20},  # type: ignore[dict-item]
        )
    with pytest.raises(ValueError, match="策略参数名"):
        validate_strategy_parameters(
            descriptor,
            {1: 5, "fast_period": 5, "slow_period": 20},  # type: ignore[dict-item]
        )


@pytest.mark.parametrize(
    ("name", "value", "message"),
    [
        ("fast_period", True, "整数"),
        ("fast_period", False, "整数"),
        ("fast_period", Decimal("5"), "整数"),
        ("fast_period", 5.0, "整数"),
        ("fast_period", "5", "整数"),
        ("ratio", 5, "Decimal"),
        ("ratio", True, "Decimal"),
        ("ratio", 0.1, "Decimal"),
        ("ratio", "0.1", "Decimal"),
    ],
)
def test_validate_parameters_rejects_type_mismatch_and_bool_as_integer(
    name: str,
    value: object,
    message: str,
) -> None:
    parameters: dict[str, object] = {"fast_period": 5, "slow_period": 20}
    parameters[name] = value

    with pytest.raises(ValueError) as exc_info:
        validate_strategy_parameters(_dual_ma_descriptor(), parameters)

    text = str(exc_info.value)
    assert name in text
    assert message in text


@pytest.mark.parametrize(
    "value",
    [Decimal("NaN"), Decimal("Infinity"), Decimal("-Infinity"), Decimal("sNaN")],
)
def test_validate_parameters_rejects_non_finite_decimal(value: Decimal) -> None:
    with pytest.raises(ValueError) as exc_info:
        validate_strategy_parameters(
            _dual_ma_descriptor(),
            {"fast_period": 5, "slow_period": 20, "ratio": value},
        )

    text = str(exc_info.value)
    assert "ratio" in text
    assert "有限" in text


def test_validate_parameters_enforces_inclusive_bounds() -> None:
    descriptor = _dual_ma_descriptor()

    assert validate_strategy_parameters(
        descriptor,
        {"fast_period": 1, "slow_period": 2, "ratio": Decimal("0")},
    )["ratio"] == Decimal("0")
    assert validate_strategy_parameters(
        descriptor,
        {"fast_period": 1, "slow_period": 2, "ratio": Decimal("0.05")},
    )["ratio"] == Decimal("0.05")

    with pytest.raises(ValueError) as low:
        validate_strategy_parameters(
            descriptor, {"fast_period": 0, "slow_period": 20}
        )
    assert "fast_period" in str(low.value)
    assert "下限" in str(low.value)

    with pytest.raises(ValueError) as high:
        validate_strategy_parameters(
            descriptor,
            {"fast_period": 5, "slow_period": 20, "ratio": Decimal("0.0501")},
        )
    assert "ratio" in str(high.value)
    assert "上限" in str(high.value)


@pytest.mark.parametrize(
    ("fast_period", "slow_period"),
    [(10, 5), (20, 20), (21, 20)],
)
def test_validate_parameters_enforces_cross_field_constraint(
    fast_period: int,
    slow_period: int,
) -> None:
    with pytest.raises(ValueError) as exc_info:
        validate_strategy_parameters(
            _dual_ma_descriptor(),
            {"fast_period": fast_period, "slow_period": slow_period},
        )

    text = str(exc_info.value)
    assert "fast_lt_slow" in text
    assert "fast_period 必须严格小于 slow_period" in text
    assert f"fast_period={fast_period}" in text
    assert f"slow_period={slow_period}" in text


def test_validate_parameters_passes_constraint_for_valid_pair() -> None:
    assert validate_strategy_parameters(
        _dual_ma_descriptor(),
        {"fast_period": 5, "slow_period": 20},
    ) == {"fast_period": 5, "slow_period": 20}


def test_validate_parameters_requires_constraint_check_binding() -> None:
    descriptor = StrategyDescriptor(
        strategy_id="demo",
        version="1",
        purpose="未绑定约束校验",
        interval=Interval.DAILY,
        minimum_lookback_bars=1,
        parameters=(
            StrategyParameterSpec(
                name="period",
                value_type=StrategyParameterType.INTEGER,
                required=True,
                description="周期",
                minimum=1,
            ),
        ),
        constraints=(
            StrategyConstraint(
                code="period_even",
                parameters=("period",),
                description="period 必须为偶数",
            ),
        ),
    )

    with pytest.raises(ValueError, match="未绑定校验函数"):
        validate_strategy_parameters(descriptor, {"period": 2})


# ------------------------------------------------------------------ 最小观察窗口


def test_validate_lookback_bars_distinguishes_config_error_from_warmup() -> None:
    descriptor = _dual_ma_descriptor()

    assert validate_strategy_lookback_bars(descriptor, 21) == 21
    assert validate_strategy_lookback_bars(descriptor, 30) == 30

    with pytest.raises(ValueError) as exc_info:
        validate_strategy_lookback_bars(descriptor, 20)

    text = str(exc_info.value)
    assert "最小滚动观察窗口 21" in text
    assert "配置错误" in text
    assert "正常预热" in text


@pytest.mark.parametrize("lookback_bars", [0, -1, True, 1.5])
def test_validate_lookback_bars_rejects_non_positive_integer(
    lookback_bars: object,
) -> None:
    with pytest.raises(ValueError, match="正整数"):
        validate_strategy_lookback_bars(
            _dual_ma_descriptor(), lookback_bars  # type: ignore[arg-type]
        )


# ------------------------------------------------------------------ 统一解析时校验


def test_selection_build_validates_parameters_before_factory() -> None:
    seen: list[dict[str, int | Decimal]] = []

    class DemoPolicy:
        strategy_id = "demo-dual"
        strategy_version = "1"

        def __call__(self, observation: Observation) -> Action:
            return Action()

    def factory(context: object) -> DemoPolicy:
        seen.append(dict(context.parameters))  # type: ignore[attr-defined]
        return DemoPolicy()

    registry = StrategyRegistry()
    registry.register(_dual_ma_descriptor(), factory=factory)
    selection = registry.select("demo-dual", "1")

    resolved = selection.build(
        instrument_key="600000.XSHG",
        price_tick=Decimal("0.01"),
        parameters={"slow_period": 20, "fast_period": 5},
    )

    assert seen == [{"fast_period": 5, "slow_period": 20}]
    assert resolved.parameters == {"fast_period": 5, "slow_period": 20}

    with pytest.raises(ValueError, match="fast_lt_slow"):
        selection.build(
            instrument_key="600000.XSHG",
            price_tick=Decimal("0.01"),
            parameters={"slow_period": 20, "fast_period": 20},
        )
    assert len(seen) == 1

    with pytest.raises(ValueError, match="整数"):
        selection.build(
            instrument_key="600000.XSHG",
            price_tick=Decimal("0.01"),
            parameters={"slow_period": 20, "fast_period": True},
        )
    assert len(seen) == 1
