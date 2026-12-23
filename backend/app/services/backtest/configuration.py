"""单次日线回测的显式配置与统一校验入口（issue #114，BT01）。

同一份显式配置从命令行或后续的单次运行服务 / HTTP 预检进入时，都经过
:func:`validate_backtest_configuration`，得到一致的策略身份、规范化参数与
最小滚动观察窗口要求：

- ``ExplicitBacktestConfig`` 只接收完整显式字段，不为策略、资金、窗口或交易
  规格提供隐式默认；漏传策略或版本时直接拒绝，不回退到冒烟策略；
- 策略标识与版本必须命中本地显式登记表且适用日线周期，参数按描述符统一校验
  （类型、范围、必填、跨参数关联约束），窗口不得小于参数相关最小滚动观察窗口；
- 仅做纯配置校验：不读取数据库、行情库、结果包或当前策略实例，也不写文件；
- 命令行仍负责参数文本解析、默认冒烟策略选择与输出格式，本模块不导入 CLI。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from types import MappingProxyType
from typing import Any

from app.domain.enums import Interval
from app.domain.strategy_catalog import builtin_strategy_registry
from app.domain.strategy_registry import (
    StrategyDescriptor,
    StrategyRegistry,
    StrategySelection,
    validate_strategy_lookback_bars,
    validate_strategy_parameters,
)
from app.domain.symbols import parse_instrument_key
from app.services.backtest.encoding import canonical_decimal

__all__ = [
    "ExplicitBacktestConfig",
    "ValidatedBacktestConfiguration",
    "validate_backtest_configuration",
]


def _require_non_empty_str(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{name} 必须是字符串：{value!r}")
    if not value.strip():
        raise ValueError(f"{name} 不能为空：{value!r}")
    return value


def _require_date(value: object, name: str) -> date:
    if isinstance(value, datetime) or not isinstance(value, date):
        raise ValueError(f"{name} 必须是 date 日期：{value!r}")
    return value


def _require_decimal(
    value: object,
    name: str,
    *,
    strictly_positive: bool = False,
    non_negative: bool = False,
) -> Decimal:
    if not isinstance(value, Decimal):
        raise ValueError(f"{name} 必须是 Decimal：{value!r}")
    if not value.is_finite():
        raise ValueError(f"{name} 必须是有限数值：{value!r}")
    if strictly_positive and value <= 0:
        raise ValueError(f"{name} 必须为正数：{value!r}")
    if non_negative and value < 0:
        raise ValueError(f"{name} 不能为负数：{value!r}")
    return value


def _require_positive_int(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} 必须是整数：{value!r}")
    if value <= 0:
        raise ValueError(f"{name} 必须为正整数：{value!r}")
    return value


def _serialize_parameter(value: int | Decimal) -> int | str:
    if isinstance(value, Decimal):
        return canonical_decimal(value, name="strategy_parameters")
    return value


@dataclass(frozen=True, slots=True)
class ExplicitBacktestConfig:
    """一次单标的日线回测的完整显式配置（不含策略实例与合约元数据）。

    所有字段都必须由调用方显式给出；``price_tick`` 可为 ``None`` 表示省略并由
    运行时元数据补齐。构造时完成基础字段校验，策略登记、参数与窗口校验由
    :func:`validate_backtest_configuration` 统一执行。
    """

    strategy_id: str
    strategy_version: str
    strategy_parameters: Mapping[str, object]
    instrument_key: str
    start_date: date
    end_date: date
    initial_capital: Decimal
    lookback_bars: int
    risk_free_rate_annual: Decimal
    min_trade_unit: int
    price_tick: Decimal | None
    slippage: Decimal
    fee_per_unit: Decimal

    def __post_init__(self) -> None:
        _require_non_empty_str(self.strategy_id, "strategy_id")
        _require_non_empty_str(self.strategy_version, "strategy_version")
        if not isinstance(self.strategy_parameters, Mapping):
            raise ValueError(
                f"strategy_parameters 必须是映射：{self.strategy_parameters!r}"
            )
        object.__setattr__(
            self,
            "strategy_parameters",
            MappingProxyType(dict(self.strategy_parameters)),
        )
        _require_non_empty_str(self.instrument_key, "instrument_key")
        parse_instrument_key(self.instrument_key)
        _require_date(self.start_date, "start_date")
        _require_date(self.end_date, "end_date")
        if self.start_date > self.end_date:
            raise ValueError(
                f"起始交易日 {self.start_date.isoformat()} 不能晚于结束交易日 "
                f"{self.end_date.isoformat()}"
            )
        _require_decimal(
            self.initial_capital, "initial_capital", strictly_positive=True
        )
        _require_positive_int(self.lookback_bars, "lookback_bars")
        _require_decimal(
            self.risk_free_rate_annual,
            "risk_free_rate_annual",
            non_negative=True,
        )
        _require_positive_int(self.min_trade_unit, "min_trade_unit")
        if self.price_tick is not None:
            _require_decimal(self.price_tick, "price_tick", strictly_positive=True)
        _require_decimal(self.slippage, "slippage", non_negative=True)
        _require_decimal(self.fee_per_unit, "fee_per_unit", non_negative=True)


@dataclass(frozen=True, slots=True)
class ValidatedBacktestConfiguration:
    """校验通过的显式配置、策略身份、规范化参数与最小窗口要求。"""

    config: ExplicitBacktestConfig
    descriptor: StrategyDescriptor
    selection: StrategySelection
    strategy_parameters: Mapping[str, int | Decimal]
    required_lookback_bars: int

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "strategy_parameters",
            MappingProxyType(dict(self.strategy_parameters)),
        )
        _require_positive_int(
            self.required_lookback_bars, "required_lookback_bars"
        )

    @property
    def strategy_id(self) -> str:
        """登记的策略标识。"""
        return self.descriptor.strategy_id

    @property
    def strategy_version(self) -> str:
        """登记的策略版本。"""
        return self.descriptor.version

    @property
    def normalized_request(self) -> dict[str, Any]:
        """可持久化 / 返回给调用方的规范化提交配置。

        十进制统一输出规范字符串、策略参数按名称排序、日期用 ISO 8601；
        显式 ``price_tick`` 与省略（``None``）保持可区分。
        """
        config = self.config
        return {
            "strategy_id": self.strategy_id,
            "strategy_version": self.strategy_version,
            "strategy_parameters": {
                name: _serialize_parameter(self.strategy_parameters[name])
                for name in sorted(self.strategy_parameters)
            },
            "instrument_key": config.instrument_key,
            "start_date": config.start_date.isoformat(),
            "end_date": config.end_date.isoformat(),
            "initial_capital": canonical_decimal(
                config.initial_capital, name="initial_capital"
            ),
            "lookback_bars": config.lookback_bars,
            "risk_free_rate_annual": canonical_decimal(
                config.risk_free_rate_annual, name="risk_free_rate_annual"
            ),
            "min_trade_unit": config.min_trade_unit,
            "price_tick": (
                None
                if config.price_tick is None
                else canonical_decimal(config.price_tick, name="price_tick")
            ),
            "slippage": canonical_decimal(config.slippage, name="slippage"),
            "fee_per_unit": canonical_decimal(
                config.fee_per_unit, name="fee_per_unit"
            ),
        }


def validate_backtest_configuration(
    config: ExplicitBacktestConfig,
    *,
    registry: StrategyRegistry | None = None,
) -> ValidatedBacktestConfiguration:
    """统一校验显式配置并返回策略身份、规范化参数与最小窗口要求。

    只做配置校验，不读取行情、数据库或结果包。未知策略 / 版本、非日线策略、
    参数缺项 / 未知项 / 类型 / 范围 / 关联约束错误，以及 ``lookback_bars``
    小于参数相关最小滚动观察窗口，均在读行情前明确失败；绝不回退默认策略
    或其他版本。

    :raises ValueError: 配置类型非法、策略未显式提供或校验失败
    """
    if not isinstance(config, ExplicitBacktestConfig):
        raise ValueError(
            f"config 必须是 ExplicitBacktestConfig：{config!r}"
        )
    active = builtin_strategy_registry() if registry is None else registry
    selection = active.select(config.strategy_id, config.strategy_version)
    if selection.descriptor.interval is not Interval.DAILY:
        raise ValueError(
            f"策略 {selection.strategy_id} 版本 {selection.version} 的适用周期是 "
            f"{selection.descriptor.interval.value}，当前日线运行仅支持 "
            f"{Interval.DAILY.value}"
        )
    parameters = validate_strategy_parameters(
        selection.descriptor, config.strategy_parameters
    )
    required_lookback_bars = selection.descriptor.minimum_lookback_bars_for(
        parameters
    )
    validate_strategy_lookback_bars(
        selection.descriptor,
        config.lookback_bars,
        parameters=parameters,
    )
    return ValidatedBacktestConfiguration(
        config=config,
        descriptor=selection.descriptor,
        selection=selection,
        strategy_parameters=parameters,
        required_lookback_bars=required_lookback_bars,
    )
