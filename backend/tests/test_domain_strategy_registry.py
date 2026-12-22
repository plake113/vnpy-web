"""本地策略登记表与离线描述符测试（issue #72）。

覆盖：

- 描述符完整声明标识、版本、用途、适用周期、最小滚动观察窗口、参数名 / 类型 /
  必填性 / 取值范围与关联约束，并拒绝非法声明；
- 注册表只包含显式登记项，按标识、版本稳定排序，同标识允许版本并存，重复登记
  同一标识与版本明确失败；
- 内置登记表显式登记双均线多头与 smoke-long 版本 1，smoke-long 标注链路验证且
  无专属参数与关联约束；
- 未登记策略不可见，注册表不执行模块扫描或动态导入。
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from app.domain.dual_ma_strategy import (
    DUAL_MA_LONG_DESCRIPTOR,
    DUAL_MA_LONG_STRATEGY_ID,
    DUAL_MA_LONG_STRATEGY_VERSION,
)
from app.domain.enums import Interval
from app.domain.smoke_strategy import (
    SMOKE_LONG_DESCRIPTOR,
    SMOKE_LONG_STRATEGY_ID,
    SMOKE_LONG_STRATEGY_VERSION,
    SmokeLongStrategy,
)
from app.domain.strategy import Action, Observation
from app.domain.strategy_catalog import (
    BUILTIN_STRATEGY_DESCRIPTORS,
    DEFAULT_STRATEGY_ID,
    DEFAULT_STRATEGY_VERSION,
    builtin_strategy_registry,
)
from app.domain.strategy_registry import (
    ResolvedStrategy,
    StrategyBuildContext,
    StrategyConstraint,
    StrategyDescriptor,
    StrategyParameterSpec,
    StrategyParameterType,
    StrategyRegistry,
    StrategySelection,
)


def make_descriptor(
    strategy_id: str = "demo",
    version: str = "1",
    *,
    purpose: str = "演示用途",
    interval: Interval = Interval.DAILY,
    minimum_lookback_bars: int = 1,
    parameters: tuple[StrategyParameterSpec, ...] = (),
    constraints: tuple[StrategyConstraint, ...] = (),
) -> StrategyDescriptor:
    return StrategyDescriptor(
        strategy_id=strategy_id,
        version=version,
        purpose=purpose,
        interval=interval,
        minimum_lookback_bars=minimum_lookback_bars,
        parameters=parameters,
        constraints=constraints,
    )


# ------------------------------------------------------------------ 描述符声明


def test_descriptor_declares_parameters_ranges_constraints_and_minimum_lookback() -> None:
    fast = StrategyParameterSpec(
        name="fast_period",
        value_type=StrategyParameterType.INTEGER,
        required=True,
        description="快线简单移动平均周期",
        minimum=1,
    )
    ratio = StrategyParameterSpec(
        name="risk_ratio",
        value_type=StrategyParameterType.DECIMAL,
        required=False,
        description="风险比例",
        minimum=Decimal("0"),
        maximum=Decimal("0.05"),
    )
    constraint = StrategyConstraint(
        code="fast_lt_slow",
        parameters=("fast_period", "slow_period"),
        description="fast_period 必须严格小于 slow_period",
    )
    descriptor = make_descriptor(
        strategy_id="demo-dual-ma",
        version="2",
        purpose="双均线研究示例",
        minimum_lookback_bars=21,
        parameters=(
            fast,
            ratio,
            StrategyParameterSpec(
                name="slow_period",
                value_type=StrategyParameterType.INTEGER,
                required=True,
                description="慢线简单移动平均周期",
                minimum=2,
            ),
        ),
        constraints=(constraint,),
    )

    assert descriptor.key == ("demo-dual-ma", "2")
    assert descriptor.interval is Interval.DAILY
    assert descriptor.minimum_lookback_bars == 21
    assert descriptor.parameters == (
        fast,
        ratio,
        descriptor.parameters[2],
    )
    assert fast.value_type is StrategyParameterType.INTEGER
    assert fast.required is True
    assert fast.minimum == 1 and fast.maximum is None
    assert ratio.required is False
    assert ratio.minimum == Decimal("0")
    assert ratio.maximum == Decimal("0.05")
    assert descriptor.constraints == (constraint,)
    assert constraint.parameters == ("fast_period", "slow_period")


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"strategy_id": ""}, "策略标识"),
        ({"strategy_id": "Demo"}, "策略标识"),
        ({"strategy_id": "demo strategy"}, "策略标识"),
        ({"version": ""}, "策略版本"),
        ({"version": " 1 "}, "策略版本"),
        ({"purpose": ""}, "策略用途"),
        ({"interval": "d"}, "适用周期"),
        ({"minimum_lookback_bars": 0}, "最小滚动观察窗口"),
        ({"minimum_lookback_bars": -1}, "最小滚动观察窗口"),
        ({"minimum_lookback_bars": True}, "最小滚动观察窗口"),
        ({"minimum_lookback_bars": 1.5}, "最小滚动观察窗口"),
    ],
)
def test_descriptor_rejects_invalid_basic_fields(
    kwargs: dict[str, object],
    message: str,
) -> None:
    with pytest.raises(ValueError, match=message):
        make_descriptor(**kwargs)  # type: ignore[arg-type]


def test_descriptor_rejects_duplicate_parameter_names() -> None:
    parameter = StrategyParameterSpec(
        name="period",
        value_type=StrategyParameterType.INTEGER,
        required=True,
        description="周期",
    )
    with pytest.raises(ValueError, match="重复声明参数"):
        make_descriptor(parameters=(parameter, parameter))


def test_descriptor_rejects_duplicate_constraints_and_unknown_parameter_reference() -> None:
    period = StrategyParameterSpec(
        name="period",
        value_type=StrategyParameterType.INTEGER,
        required=True,
        description="周期",
    )
    constraint = StrategyConstraint(
        code="period_positive",
        parameters=("period",),
        description="周期为正",
    )
    with pytest.raises(ValueError, match="重复声明约束"):
        make_descriptor(
            parameters=(period,),
            constraints=(constraint, constraint),
        )

    unknown = StrategyConstraint(
        code="fast_lt_slow",
        parameters=("fast_period", "slow_period"),
        description="快线小于慢线",
    )
    with pytest.raises(ValueError, match="引用了未声明参数"):
        make_descriptor(parameters=(period,), constraints=(unknown,))


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"name": ""}, "参数名"),
        ({"name": "FastPeriod"}, "参数名"),
        ({"name": "fast-period"}, "参数名"),
        ({"value_type": "integer"}, "类型"),
        ({"required": "yes"}, "required"),
        ({"description": ""}, "说明"),
        ({"minimum": Decimal("1")}, "minimum"),
        ({"minimum": True}, "minimum"),
        ({"maximum": 1.5}, "maximum"),
    ],
)
def test_parameter_spec_rejects_invalid_declarations(
    kwargs: dict[str, object],
    message: str,
) -> None:
    base: dict[str, object] = {
        "name": "period",
        "value_type": StrategyParameterType.INTEGER,
        "required": True,
        "description": "周期",
    }
    base.update(kwargs)
    with pytest.raises(ValueError, match=message):
        StrategyParameterSpec(**base)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "bound",
    [0, Decimal("NaN"), Decimal("Infinity")],
)
def test_decimal_parameter_requires_finite_decimal_bounds(bound: object) -> None:
    with pytest.raises(ValueError, match="有限 Decimal"):
        StrategyParameterSpec(
            name="ratio",
            value_type=StrategyParameterType.DECIMAL,
            required=True,
            description="比例",
            minimum=bound,  # type: ignore[arg-type]
        )


def test_parameter_spec_rejects_inverted_range() -> None:
    with pytest.raises(ValueError, match="不能大于上限"):
        StrategyParameterSpec(
            name="period",
            value_type=StrategyParameterType.INTEGER,
            required=True,
            description="周期",
            minimum=10,
            maximum=5,
        )
    with pytest.raises(ValueError, match="不能大于上限"):
        StrategyParameterSpec(
            name="ratio",
            value_type=StrategyParameterType.DECIMAL,
            required=True,
            description="比例",
            minimum=Decimal("0.5"),
            maximum=Decimal("0.1"),
        )


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"code": ""}, "约束代码"),
        ({"code": "Fast-LT"}, "约束代码"),
        ({"parameters": ()}, "至少引用一个参数"),
        ({"parameters": ("period", "period")}, "存在重复"),
        ({"description": ""}, "说明"),
    ],
)
def test_constraint_rejects_invalid_declarations(
    kwargs: dict[str, object],
    message: str,
) -> None:
    base: dict[str, object] = {
        "code": "period_positive",
        "parameters": ("period",),
        "description": "周期为正",
    }
    base.update(kwargs)
    with pytest.raises(ValueError, match=message):
        StrategyConstraint(**base)  # type: ignore[arg-type]


def test_descriptor_rejects_non_spec_members() -> None:
    with pytest.raises(ValueError, match="StrategyParameterSpec"):
        make_descriptor(parameters=("period",))  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="StrategyConstraint"):
        make_descriptor(constraints=("period_positive",))  # type: ignore[arg-type]


# ------------------------------------------------------------------ 显式登记与排序


def test_registry_starts_empty_and_only_lists_explicit_registrations() -> None:
    registry = StrategyRegistry()

    assert registry.descriptors() == ()
    assert len(registry) == 0
    assert registry.get(SMOKE_LONG_STRATEGY_ID, "1") is None

    registry.register(make_descriptor("demo", "1"))

    assert [(d.strategy_id, d.version) for d in registry.descriptors()] == [
        ("demo", "1")
    ]
    assert registry.get("demo", "1") is not None
    assert registry.get("smoke-long", "1") is None


def test_registry_sorts_by_id_and_version_and_allows_same_id_versions() -> None:
    registry = StrategyRegistry()
    registry.register(make_descriptor("zeta", "1"))
    registry.register(make_descriptor("alpha", "2"))
    registry.register(make_descriptor("alpha", "1"))
    registry.register(make_descriptor("beta", "1"))

    assert [
        (d.strategy_id, d.version) for d in registry.descriptors()
    ] == [
        ("alpha", "1"),
        ("alpha", "2"),
        ("beta", "1"),
        ("zeta", "1"),
    ]
    assert registry.get("alpha", "1") is not None
    assert registry.get("alpha", "2") is not None
    assert registry.get("alpha", "3") is None


def test_registry_rejects_duplicate_id_and_version_without_overwriting() -> None:
    registry = StrategyRegistry()
    original = make_descriptor("demo", "1", purpose="原始用途")
    registry.register(original)

    with pytest.raises(ValueError, match=r"重复登记策略.*demo.*版本 1"):
        registry.register(make_descriptor("demo", "1", purpose="替换用途"))

    descriptors = registry.descriptors()
    assert len(descriptors) == 1
    assert descriptors[0].purpose == "原始用途"
    assert len(registry) == 1


def test_registry_rejects_non_descriptor_registration() -> None:
    registry = StrategyRegistry()

    with pytest.raises(ValueError, match="StrategyDescriptor"):
        registry.register("demo")  # type: ignore[arg-type]

    assert registry.descriptors() == ()


# ------------------------------------------------------------------ 内置登记


def test_builtin_registry_lists_smoke_long_as_link_check_with_no_parameters() -> None:
    registry = builtin_strategy_registry()
    descriptors = registry.descriptors()

    assert len(descriptors) == 2
    dual_ma, descriptor = descriptors
    assert dual_ma is DUAL_MA_LONG_DESCRIPTOR
    assert dual_ma.strategy_id == DUAL_MA_LONG_STRATEGY_ID == "dual-ma-long"
    assert dual_ma.version == DUAL_MA_LONG_STRATEGY_VERSION == "1"
    assert descriptor is SMOKE_LONG_DESCRIPTOR
    assert descriptor.strategy_id == SMOKE_LONG_STRATEGY_ID == "smoke-long"
    assert descriptor.version == SMOKE_LONG_STRATEGY_VERSION == "1"
    assert "链路验证" in descriptor.purpose
    assert descriptor.interval is Interval.DAILY
    assert descriptor.minimum_lookback_bars == 1
    assert descriptor.parameters == ()
    assert descriptor.constraints == ()
    assert BUILTIN_STRATEGY_DESCRIPTORS == (
        DUAL_MA_LONG_DESCRIPTOR,
        SMOKE_LONG_DESCRIPTOR,
    )


def test_builtin_registry_is_explicit_and_fresh_per_call() -> None:
    first = builtin_strategy_registry()
    second = builtin_strategy_registry()

    assert first is not second
    with pytest.raises(ValueError, match="重复登记策略"):
        first.register(SMOKE_LONG_DESCRIPTOR)
    assert len(first) == 2
    assert len(second) == 2


def test_smoke_descriptor_identity_matches_strategy_constants() -> None:
    assert SMOKE_LONG_DESCRIPTOR.strategy_id == SMOKE_LONG_STRATEGY_ID
    assert SMOKE_LONG_DESCRIPTOR.version == SMOKE_LONG_STRATEGY_VERSION


# ------------------------------------------------------------------ 统一解析与默认策略（#73）


def test_default_strategy_matches_smoke_long_v1() -> None:
    assert DEFAULT_STRATEGY_ID == SMOKE_LONG_STRATEGY_ID == "smoke-long"
    assert DEFAULT_STRATEGY_VERSION == SMOKE_LONG_STRATEGY_VERSION == "1"


def test_registry_select_rejects_unknown_id_without_fallback() -> None:
    registry = builtin_strategy_registry()

    with pytest.raises(ValueError, match="未知策略.*missing"):
        registry.select("missing", "1")
    with pytest.raises(ValueError, match="未知策略.*missing"):
        registry.select("missing", "2")


def test_registry_select_rejects_unknown_version_without_switching_version() -> None:
    registry = builtin_strategy_registry()

    with pytest.raises(ValueError, match=r"未知策略版本.*smoke-long.*9") as exc_info:
        registry.select("smoke-long", "9")
    message = str(exc_info.value)
    assert "已登记版本：1" in message
    assert "不回退" in message


def test_registry_select_requires_bound_factory() -> None:
    registry = StrategyRegistry()
    registry.register(make_descriptor("demo", "1"))

    with pytest.raises(ValueError, match="未绑定实例构建器"):
        registry.select("demo", "1")


def test_registry_rejects_non_callable_factory() -> None:
    registry = StrategyRegistry()

    with pytest.raises(ValueError, match="实例构建器必须可调用"):
        registry.register(
            make_descriptor("demo", "1"),
            factory="not-callable",  # type: ignore[arg-type]
        )
    assert len(registry) == 0


def test_registry_resolve_builds_policy_with_descriptor_identity_and_context() -> None:
    seen: list[StrategyBuildContext] = []

    class DemoPolicy:
        strategy_id = "demo"
        strategy_version = "2"

        def __call__(self, observation: Observation) -> Action:
            return Action()

    def factory(context: StrategyBuildContext) -> DemoPolicy:
        seen.append(context)
        return DemoPolicy()

    registry = StrategyRegistry()
    registry.register(make_descriptor("demo", "2"), factory=factory)

    resolved = registry.resolve(
        "demo",
        "2",
        instrument_key="600000.XSHG",
        price_tick=Decimal("0.01"),
    )

    assert isinstance(resolved, ResolvedStrategy)
    assert resolved.strategy_id == "demo"
    assert resolved.version == "2"
    assert resolved.descriptor.key == ("demo", "2")
    assert isinstance(resolved.policy, DemoPolicy)
    assert seen == [
        StrategyBuildContext(
            instrument_key="600000.XSHG",
            price_tick=Decimal("0.01"),
        )
    ]


def test_selection_build_rejects_undeclared_or_missing_parameters() -> None:
    registry = StrategyRegistry()
    registry.register(
        make_descriptor(
            "demo",
            "1",
            parameters=(
                StrategyParameterSpec(
                    name="fast_period",
                    value_type=StrategyParameterType.INTEGER,
                    required=True,
                    description="快线周期",
                    minimum=1,
                ),
            ),
        ),
        factory=lambda context: lambda observation: Action(),
    )
    selection = registry.select("demo", "1")
    assert isinstance(selection, StrategySelection)

    with pytest.raises(ValueError, match="未声明参数：slow_period"):
        selection.build(
            instrument_key="600000.XSHG",
            price_tick=Decimal("0.01"),
            parameters={"slow_period": 20},
        )
    with pytest.raises(ValueError, match="缺少必填参数：fast_period"):
        selection.build(
            instrument_key="600000.XSHG",
            price_tick=Decimal("0.01"),
        )


def test_resolved_strategy_rejects_policy_identity_mismatch() -> None:
    class MismatchedPolicy:
        strategy_id = "other"
        strategy_version = "1"

        def __call__(self, observation: Observation) -> Action:
            return Action()

    with pytest.raises(ValueError, match="登记标识"):
        ResolvedStrategy(
            descriptor=make_descriptor("demo", "1"),
            policy=MismatchedPolicy(),
        )


def test_builtin_registry_resolves_smoke_long_instance_and_identity() -> None:
    registry = builtin_strategy_registry()

    resolved = registry.resolve(
        DEFAULT_STRATEGY_ID,
        DEFAULT_STRATEGY_VERSION,
        instrument_key="600000.XSHG",
        price_tick=Decimal("0.01"),
    )

    assert isinstance(resolved.policy, SmokeLongStrategy)
    assert resolved.policy.instrument_key == "600000.XSHG"
    assert resolved.policy.price_tick == Decimal("0.01")
    assert resolved.descriptor is SMOKE_LONG_DESCRIPTOR
    assert resolved.strategy_id == "smoke-long"
    assert resolved.version == "1"
    assert "链路验证" in resolved.purpose
    assert resolved.parameters == {}
