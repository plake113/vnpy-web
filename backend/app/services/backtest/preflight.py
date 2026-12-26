"""单次日线回测的离线配置预检服务（issue #117、#118，BT04、BT05）。

``POST /api/v1/backtest-tasks/validate`` 背后的纯配置预检：

- 解析原始 JSON 请求体并保留重复键与非有限常量位置，重复键定位到字段路径，
  ``NaN`` / ``Infinity`` 等常量在字段校验时按字段路径拒绝；
- 必填字段完整校验：策略身份与版本、策略参数（无参数策略必须显式传空对象）、
  合约键（symbol.MIC）、日期顺序、资金、窗口与交易规格；十进制只接受有限
  十进制字符串（拒绝布尔、非有限值、空白与超范围指数）；
- 非法输入逐项返回字段级 ``422`` 反馈：缺项、未知字段（含路径 / 数据库 /
  代码 / 撮合 / 风险覆盖项，不回显提交值）、重复 JSON 键、布尔冒充整数、
  非法 MIC 键、非法或反向日期、交易规格与策略参数边界；显式 ``price_tick``
  与省略保持可区分，与元数据的冲突留待实际执行时核对；
- 复用共享显式配置校验 :func:`validate_backtest_configuration` 计算参数相关
  最小滚动观察窗口，输出规范化请求（规范十进制字符串、参数名排序、ISO 日期，
  保留显式 / 省略 ``price_tick`` 的区别）；
- 只做配置校验：不访问数据库、行情库、结果根或写入开关，不读取候选价格、
  不验证真实批次、不创建任务、不占执行名额、不写任何文件；
- 响应显式列出仍需在运行时核对的数据项与说明，避免调用方误以为合约元数据、
  交易日历、行情完整性与批次归属已经通过验证。
"""

from __future__ import annotations

import json
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from app.core.exceptions import ValidationFailedError
from app.domain.enums import Interval
from app.domain.strategy_catalog import builtin_strategy_registry
from app.domain.strategy_registry import (
    StrategyDescriptor,
    StrategyParameterType,
    StrategyRegistry,
    validate_strategy_parameters,
)
from app.domain.symbols import parse_instrument_key
from app.schemas.backtest_workflow import (
    BacktestPreflightRead,
    BacktestTaskRequestRead,
)
from app.services.backtest.configuration import (
    ExplicitBacktestConfig,
    validate_backtest_configuration,
)
from app.services.backtest.encoding import canonical_decimal

__all__ = [
    "PREFLIGHT_NOTICE",
    "RUNTIME_CHECKS_REQUIRED",
    "canonicalize_backtest_request_shape",
    "decode_backtest_request_json",
    "validate_backtest_preflight",
    "validate_backtest_request",
]

ALLOWED_REQUEST_FIELDS: frozenset[str] = frozenset(
    {
        "strategy_id",
        "strategy_version",
        "strategy_parameters",
        "instrument_key",
        "start_date",
        "end_date",
        "initial_capital",
        "lookback_bars",
        "risk_free_rate_annual",
        "min_trade_unit",
        "price_tick",
        "slippage",
        "fee_per_unit",
        "source_task_id",
        "source_run_id",
    }
)

REQUIRED_REQUEST_FIELDS: tuple[str, ...] = (
    "strategy_id",
    "strategy_version",
    "strategy_parameters",
    "instrument_key",
    "start_date",
    "end_date",
    "initial_capital",
    "lookback_bars",
    "risk_free_rate_annual",
    "min_trade_unit",
    "slippage",
    "fee_per_unit",
)

#: 预检明确不验证、仍须在实际运行时核对的数据项。
RUNTIME_CHECKS_REQUIRED: tuple[str, ...] = (
    "contract_metadata",
    "trading_calendar",
    "market_data_integrity",
    "batch_attribution",
)

PREFLIGHT_NOTICE = (
    "预检仅校验配置结构、策略参数与窗口要求，不读取合约元数据、交易日历、"
    "候选行情或行级批次归属；相关数据仍需在运行时核对。"
)

_DECIMAL_PATTERN = re.compile(r"^[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?$")
_DATE_PATTERN = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
_MAX_DECIMAL_TEXT_LENGTH = 128
_MAX_DECIMAL_ADJUSTED_EXPONENT = 100


class _JsonObject(list[Any]):
    """``object_pairs_hook`` 保留键值对顺序与重复键的中间对象。"""


def _error(loc: tuple[str | int, ...], msg: str, type_: str) -> dict[str, object]:
    return {"loc": list(loc), "msg": msg, "type": type_}


def _parse_json_constant(token: str) -> float:
    """保留非有限 JSON 常量（``NaN`` / ``Infinity`` / ``-Infinity``）。

    返回对应浮点数而不是在解析阶段直接报错，让后续字段校验按字段路径给出
    字段级错误，而不是把所有非法常量都归到整个请求体。
    """
    return float(token)


def _convert_json_node(
    node: object,
    path: tuple[str | int, ...],
    errors: list[dict[str, object]],
) -> object:
    if isinstance(node, _JsonObject):
        mapping: dict[str, object] = {}
        for key, value in node:
            child_path = (*path, key)
            if key in mapping:
                errors.append(
                    _error(child_path, "JSON 对象包含重复键", "duplicate_key")
                )
                continue
            mapping[key] = _convert_json_node(value, child_path, errors)
        return mapping
    if isinstance(node, list):
        return [
            _convert_json_node(item, (*path, index), errors)
            for index, item in enumerate(node)
        ]
    return node


def decode_backtest_request_json(raw: bytes | str) -> object:
    """严格解析请求 JSON：保留重复键错误与非有限常量并定位字段路径。

    返回普通 ``dict`` / ``list`` / 标量结构；重复键与非法 JSON 均以统一
    ``422 VALIDATION_ERROR`` 抛出，不回显原始请求内容。非有限常量保留为浮点
    值，由字段校验以字段级错误拒绝。
    """
    try:
        text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
        if not isinstance(text, str):
            raise TypeError("请求体必须是 JSON 文本")
        parsed = json.loads(
            text,
            object_pairs_hook=_JsonObject,
            parse_constant=_parse_json_constant,
        )
    except (ValueError, TypeError, RecursionError) as exc:
        raise ValidationFailedError(
            details=[_error(("body",), "请求体不是合法 JSON", "json_invalid")]
        ) from exc

    errors: list[dict[str, object]] = []
    converted = _convert_json_node(parsed, ("body",), errors)
    if errors:
        raise ValidationFailedError(details=errors)
    return converted


def _parse_non_empty_string(
    payload: dict[str, object],
    key: str,
    errors: list[dict[str, object]],
) -> str | None:
    if key not in payload:
        return None
    value = payload[key]
    if not isinstance(value, str) or not value or value != value.strip():
        errors.append(
            _error(("body", key), f"{key} 必须是非空字符串且不含首尾空白", "string_type")
        )
        return None
    return value


def _decimal_from_text(text: str) -> Decimal | None:
    """解析有限十进制字符串；拒绝空白、超长文本、非十进制与超范围指数。"""
    if (
        not text
        or text != text.strip()
        # 固定点输出可能增加小数点前的零和至多 100 个前导零，另留符号位。
        or len(text) > _MAX_DECIMAL_TEXT_LENGTH + _MAX_DECIMAL_ADJUSTED_EXPONENT + 3
        or _DECIMAL_PATTERN.fullmatch(text) is None
    ):
        return None
    try:
        value = Decimal(text)
    except InvalidOperation:
        return None
    if not value.is_finite():
        return None
    if value != 0 and abs(value.adjusted()) > _MAX_DECIMAL_ADJUSTED_EXPONENT:
        return None
    # 只放行无损展开的规范小数，不能借此放宽指数输入或有效数字上限。
    if len(text) > _MAX_DECIMAL_TEXT_LENGTH and (
        len(value.as_tuple().digits) > _MAX_DECIMAL_TEXT_LENGTH
        or text != canonical_decimal(value)
    ):
        return None
    return value


def _parse_decimal_field(
    payload: dict[str, object],
    key: str,
    errors: list[dict[str, object]],
    *,
    strictly_positive: bool = False,
    non_negative: bool = False,
) -> Decimal | None:
    if key not in payload:
        return None
    value = payload[key]
    if not isinstance(value, str):
        errors.append(
            _error(("body", key), f"{key} 必须是有限十进制字符串", "string_type")
        )
        return None
    parsed = _decimal_from_text(value)
    if parsed is None:
        errors.append(
            _error(("body", key), f"{key} 必须是有限十进制字符串", "decimal_string")
        )
        return None
    if strictly_positive and parsed <= 0:
        errors.append(
            _error(("body", key), f"{key} 必须为正数", "value_error")
        )
        return None
    if non_negative and parsed < 0:
        errors.append(
            _error(("body", key), f"{key} 不能为负数", "value_error")
        )
        return None
    return parsed


def _parse_positive_int_field(
    payload: dict[str, object],
    key: str,
    errors: list[dict[str, object]],
) -> int | None:
    if key not in payload:
        return None
    value = payload[key]
    if isinstance(value, bool) or not isinstance(value, int):
        errors.append(
            _error(
                ("body", key),
                f"{key} 必须是整数（不接受布尔值或其它类型）",
                "int_type",
            )
        )
        return None
    if value <= 0:
        errors.append(
            _error(("body", key), f"{key} 必须是正整数", "value_error")
        )
        return None
    return value


def _parse_date_field(
    payload: dict[str, object],
    key: str,
    errors: list[dict[str, object]],
) -> date | None:
    if key not in payload:
        return None
    value = payload[key]
    if (
        not isinstance(value, str)
        or value != value.strip()
        or _DATE_PATTERN.fullmatch(value) is None
    ):
        errors.append(
            _error(("body", key), f"{key} 必须是 YYYY-MM-DD 日期字符串", "date_string")
        )
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        errors.append(
            _error(("body", key), f"{key} 不是合法日期", "date_string")
        )
        return None


def _parse_instrument_key_field(
    payload: dict[str, object],
    errors: list[dict[str, object]],
) -> str | None:
    if "instrument_key" not in payload:
        return None
    value = payload["instrument_key"]
    if (
        not isinstance(value, str)
        or not value
        or value != value.strip()
        or any(ch.isspace() for ch in value)
    ):
        errors.append(
            _error(
                ("body", "instrument_key"),
                "instrument_key 必须是非空字符串且不含空白",
                "string_type",
            )
        )
        return None
    try:
        parse_instrument_key(value)
    except ValueError:
        errors.append(
            _error(
                ("body", "instrument_key"),
                "instrument_key 必须是 symbol.MIC 合约键（MIC 为 ISO 10383 交易所代码）",
                "value_error",
            )
        )
        return None
    return value


def _resolve_descriptor(
    payload_has_strategy: bool,
    strategy_id: str | None,
    strategy_version: str | None,
    registry: StrategyRegistry,
    errors: list[dict[str, object]],
) -> StrategyDescriptor | None:
    if not payload_has_strategy or strategy_id is None or strategy_version is None:
        return None
    descriptor = registry.get(strategy_id, strategy_version)
    if descriptor is None:
        descriptors = registry.descriptors()
        known_versions = sorted(
            item.version
            for item in descriptors
            if item.strategy_id == strategy_id
        )
        if not known_versions:
            errors.append(
                _error(
                    ("body", "strategy_id"),
                    "未知策略：未在本地显式登记",
                    "value_error",
                )
            )
        else:
            errors.append(
                _error(
                    ("body", "strategy_version"),
                    f"未知策略版本（已登记版本：{', '.join(known_versions)}）",
                    "value_error",
                )
            )
        return None
    if descriptor.interval is not Interval.DAILY:
        errors.append(
            _error(
                ("body", "strategy_version"),
                f"策略 {descriptor.strategy_id} 版本 {descriptor.version} "
                f"不适用于日线运行",
                "value_error",
            )
        )
        return None
    return descriptor


def _parse_strategy_parameters(
    payload: dict[str, object],
    descriptor: StrategyDescriptor,
    errors: list[dict[str, object]],
) -> dict[str, int | Decimal] | None:
    if "strategy_parameters" not in payload:
        return None
    raw = payload["strategy_parameters"]
    if not isinstance(raw, dict):
        errors.append(
            _error(
                ("body", "strategy_parameters"),
                "strategy_parameters 必须是对象",
                "dict_type",
            )
        )
        return None

    declared = {spec.name: spec for spec in descriptor.parameters}
    converted: dict[str, int | Decimal] = {}
    valid = True
    for name in raw:
        if name not in declared:
            errors.append(
                _error(
                    ("body", "strategy_parameters", name),
                    "策略未声明该参数",
                    "extra_forbidden",
                )
            )
            valid = False
    for spec in descriptor.parameters:
        if spec.name not in raw:
            if spec.required:
                errors.append(
                    _error(
                        ("body", "strategy_parameters", spec.name),
                        "缺少必填参数",
                        "missing",
                    )
                )
                valid = False
            continue
        value = raw[spec.name]
        loc = ("body", "strategy_parameters", spec.name)
        if spec.value_type is StrategyParameterType.INTEGER:
            if isinstance(value, bool) or not isinstance(value, int):
                errors.append(
                    _error(
                        loc,
                        f"策略参数 {spec.name} 必须是整数（不接受布尔值或其它类型）",
                        "int_type",
                    )
                )
                valid = False
                continue
            converted[spec.name] = value
        else:
            if not isinstance(value, str):
                errors.append(
                    _error(
                        loc,
                        f"策略参数 {spec.name} 必须是有限十进制字符串",
                        "string_type",
                    )
                )
                valid = False
                continue
            parsed = _decimal_from_text(value)
            if parsed is None:
                errors.append(
                    _error(
                        loc,
                        f"策略参数 {spec.name} 必须是有限十进制字符串",
                        "decimal_string",
                    )
                )
                valid = False
                continue
            converted[spec.name] = parsed
    if not valid:
        return None
    try:
        return validate_strategy_parameters(descriptor, converted)
    except ValueError as exc:
        message = str(exc)
        location: tuple[str | int, ...] = ("body", "strategy_parameters")
        for spec in descriptor.parameters:
            if f"参数 {spec.name}" in message:
                location = ("body", "strategy_parameters", spec.name)
                break
        errors.append(_error(location, message, "value_error"))
        return None


def _parse_strategy_parameters_shape(
    payload: dict[str, object],
    errors: list[dict[str, object]],
) -> dict[str, int | str] | None:
    """不访问策略登记表，按提交结构规范化参数并保留整数字段类型。"""
    if "strategy_parameters" not in payload:
        return None
    raw = payload["strategy_parameters"]
    if not isinstance(raw, dict):
        errors.append(
            _error(
                ("body", "strategy_parameters"),
                "strategy_parameters 必须是对象",
                "dict_type",
            )
        )
        return None
    converted: dict[str, int | str] = {}
    valid = True
    for name in raw:
        loc = ("body", "strategy_parameters", name)
        if not isinstance(name, str) or not name.strip() or name != name.strip():
            errors.append(
                _error(loc, "策略参数名必须是无首尾空白的非空字符串", "string_type")
            )
            valid = False
            continue
        value = raw[name]
        if isinstance(value, bool):
            errors.append(
                _error(
                    loc,
                    f"策略参数 {name} 必须是整数或有限十进制字符串",
                    "int_type",
                )
            )
            valid = False
            continue
        if isinstance(value, int):
            converted[name] = value
            continue
        if isinstance(value, str):
            parsed = _decimal_from_text(value)
            if parsed is None:
                errors.append(
                    _error(
                        loc,
                        f"策略参数 {name} 必须是有限十进制字符串",
                        "decimal_string",
                    )
                )
                valid = False
                continue
            converted[name] = canonical_decimal(
                parsed, name=f"strategy_parameters.{name}"
            )
            continue
        errors.append(
            _error(
                loc,
                f"策略参数 {name} 必须是整数或有限十进制字符串",
                "string_type",
            )
        )
        valid = False
    if not valid:
        return None
    return {name: converted[name] for name in sorted(converted)}


def canonicalize_backtest_request_shape(payload: object) -> dict[str, Any]:
    """按提交结构规范化请求，不解析策略描述符、参数语义或最小观察窗口。

    用于已受理请求的幂等重放比对：只校验字段集合、必填项与基础类型边界，输出与
    完整预检 ``normalized_request`` 相同的规范形状（十进制固定点无尾零、参数名
    排序、显式 / 省略 ``price_tick`` 可区分），不访问策略登记表、数据库、行情库
    或结果根。结构非法时抛出字段级 ``422``，由调用方回退到完整预检给出原始反馈。
    """
    if not isinstance(payload, dict):
        raise ValidationFailedError(
            details=[_error(("body",), "请求体必须是 JSON 对象", "object_type")]
        )

    errors: list[dict[str, object]] = []
    for key in sorted(payload):
        if key not in ALLOWED_REQUEST_FIELDS:
            errors.append(
                _error(("body", key), "不允许的字段", "extra_forbidden")
            )
    for key in REQUIRED_REQUEST_FIELDS:
        if key not in payload:
            errors.append(_error(("body", key), "缺少必填字段", "missing"))

    strategy_id = _parse_non_empty_string(payload, "strategy_id", errors)
    strategy_version = _parse_non_empty_string(payload, "strategy_version", errors)
    instrument_key = _parse_instrument_key_field(payload, errors)
    start_date = _parse_date_field(payload, "start_date", errors)
    end_date = _parse_date_field(payload, "end_date", errors)
    if start_date is not None and end_date is not None and start_date > end_date:
        errors.append(
            _error(
                ("body", "end_date"),
                "start_date 不能晚于 end_date",
                "date_order",
            )
        )
    initial_capital = _parse_decimal_field(
        payload, "initial_capital", errors, strictly_positive=True
    )
    lookback_bars = _parse_positive_int_field(payload, "lookback_bars", errors)
    risk_free_rate_annual = _parse_decimal_field(
        payload, "risk_free_rate_annual", errors, non_negative=True
    )
    min_trade_unit = _parse_positive_int_field(payload, "min_trade_unit", errors)
    price_tick = _parse_decimal_field(
        payload, "price_tick", errors, strictly_positive=True
    )
    slippage = _parse_decimal_field(payload, "slippage", errors, non_negative=True)
    fee_per_unit = _parse_decimal_field(
        payload, "fee_per_unit", errors, non_negative=True
    )
    source_task_id = _parse_non_empty_string(payload, "source_task_id", errors)
    source_run_id = _parse_non_empty_string(payload, "source_run_id", errors)
    if "source_task_id" in payload and "source_run_id" in payload:
        errors.append(
            _error(
                ("body", "source_run_id"),
                "source_task_id 与 source_run_id 至多提供一个",
                "value_error",
            )
        )
    parameters = _parse_strategy_parameters_shape(payload, errors)

    if errors:
        raise ValidationFailedError(details=errors)
    if (
        strategy_id is None
        or strategy_version is None
        or parameters is None
        or instrument_key is None
        or start_date is None
        or end_date is None
        or initial_capital is None
        or lookback_bars is None
        or risk_free_rate_annual is None
        or min_trade_unit is None
        or slippage is None
        or fee_per_unit is None
    ):
        raise ValidationFailedError(
            details=[_error(("body",), "请求参数校验失败", "value_error")]
        )

    normalized: dict[str, Any] = {
        "strategy_id": strategy_id,
        "strategy_version": strategy_version,
        "strategy_parameters": parameters,
        "instrument_key": instrument_key,
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "initial_capital": canonical_decimal(
            initial_capital, name="initial_capital"
        ),
        "lookback_bars": lookback_bars,
        "risk_free_rate_annual": canonical_decimal(
            risk_free_rate_annual, name="risk_free_rate_annual"
        ),
        "min_trade_unit": min_trade_unit,
        "price_tick": (
            None
            if price_tick is None
            else canonical_decimal(price_tick, name="price_tick")
        ),
        "slippage": canonical_decimal(slippage, name="slippage"),
        "fee_per_unit": canonical_decimal(fee_per_unit, name="fee_per_unit"),
    }
    if source_task_id is not None:
        normalized["source_task_id"] = source_task_id
    if source_run_id is not None:
        normalized["source_run_id"] = source_run_id
    return normalized


def validate_backtest_request(
    payload: object,
    *,
    registry: StrategyRegistry | None = None,
) -> BacktestPreflightRead:
    """校验已解码的预检请求并返回规范化配置与实际最小滚动观察窗口。

    只做纯配置校验，不读取数据库、行情库、结果根或当前策略实例，不写任何文件。
    """
    if not isinstance(payload, dict):
        raise ValidationFailedError(
            details=[_error(("body",), "请求体必须是 JSON 对象", "object_type")]
        )

    errors: list[dict[str, object]] = []
    for key in sorted(payload):
        if key not in ALLOWED_REQUEST_FIELDS:
            errors.append(
                _error(("body", key), "不允许的字段", "extra_forbidden")
            )
    for key in REQUIRED_REQUEST_FIELDS:
        if key not in payload:
            errors.append(_error(("body", key), "缺少必填字段", "missing"))

    active_registry = builtin_strategy_registry() if registry is None else registry

    strategy_id = _parse_non_empty_string(payload, "strategy_id", errors)
    strategy_version = _parse_non_empty_string(payload, "strategy_version", errors)
    instrument_key = _parse_instrument_key_field(payload, errors)
    start_date = _parse_date_field(payload, "start_date", errors)
    end_date = _parse_date_field(payload, "end_date", errors)
    if start_date is not None and end_date is not None and start_date > end_date:
        errors.append(
            _error(
                ("body", "end_date"),
                "start_date 不能晚于 end_date",
                "date_order",
            )
        )
    initial_capital = _parse_decimal_field(
        payload, "initial_capital", errors, strictly_positive=True
    )
    lookback_bars = _parse_positive_int_field(payload, "lookback_bars", errors)
    risk_free_rate_annual = _parse_decimal_field(
        payload, "risk_free_rate_annual", errors, non_negative=True
    )
    min_trade_unit = _parse_positive_int_field(payload, "min_trade_unit", errors)
    price_tick = _parse_decimal_field(
        payload, "price_tick", errors, strictly_positive=True
    )
    slippage = _parse_decimal_field(payload, "slippage", errors, non_negative=True)
    fee_per_unit = _parse_decimal_field(
        payload, "fee_per_unit", errors, non_negative=True
    )

    source_task_id = _parse_non_empty_string(payload, "source_task_id", errors)
    source_run_id = _parse_non_empty_string(payload, "source_run_id", errors)
    if "source_task_id" in payload and "source_run_id" in payload:
        errors.append(
            _error(
                ("body", "source_run_id"),
                "source_task_id 与 source_run_id 至多提供一个",
                "value_error",
            )
        )

    descriptor = _resolve_descriptor(
        "strategy_id" in payload and "strategy_version" in payload,
        strategy_id,
        strategy_version,
        active_registry,
        errors,
    )
    parameters: dict[str, int | Decimal] | None = None
    if descriptor is not None:
        parameters = _parse_strategy_parameters(payload, descriptor, errors)
        if parameters is not None and lookback_bars is not None:
            required = descriptor.minimum_lookback_bars_for(parameters)
            if lookback_bars < required:
                errors.append(
                    _error(
                        ("body", "lookback_bars"),
                        f"lookback_bars 不能小于策略要求的最小滚动观察窗口 {required}",
                        "value_error",
                    )
                )

    if errors:
        raise ValidationFailedError(details=errors)

    if (
        strategy_id is None
        or strategy_version is None
        or parameters is None
        or instrument_key is None
        or start_date is None
        or end_date is None
        or initial_capital is None
        or lookback_bars is None
        or risk_free_rate_annual is None
        or min_trade_unit is None
        or slippage is None
        or fee_per_unit is None
    ):
        raise ValidationFailedError(
            details=[_error(("body",), "请求参数校验失败", "value_error")]
        )

    try:
        config = ExplicitBacktestConfig(
            strategy_id=strategy_id,
            strategy_version=strategy_version,
            strategy_parameters=parameters,
            instrument_key=instrument_key,
            start_date=start_date,
            end_date=end_date,
            initial_capital=initial_capital,
            lookback_bars=lookback_bars,
            risk_free_rate_annual=risk_free_rate_annual,
            min_trade_unit=min_trade_unit,
            price_tick=price_tick,
            slippage=slippage,
            fee_per_unit=fee_per_unit,
        )
        validated = validate_backtest_configuration(config, registry=active_registry)
    except ValueError as exc:
        raise ValidationFailedError(
            details=[_error(("body",), str(exc), "value_error")]
        ) from exc

    normalized: dict[str, Any] = dict(validated.normalized_request)
    if source_task_id is not None:
        normalized["source_task_id"] = source_task_id
    if source_run_id is not None:
        normalized["source_run_id"] = source_run_id

    return BacktestPreflightRead(
        normalized_request=BacktestTaskRequestRead(**normalized),
        required_lookback_bars=validated.required_lookback_bars,
        runtime_checks_required=list(RUNTIME_CHECKS_REQUIRED),
        notice=PREFLIGHT_NOTICE,
    )


def validate_backtest_preflight(
    raw: bytes | str,
    *,
    registry: StrategyRegistry | None = None,
) -> BacktestPreflightRead:
    """从原始 JSON 请求体完成解析与离线配置预检。"""
    payload = decode_backtest_request_json(raw)
    return validate_backtest_request(payload, registry=registry)
