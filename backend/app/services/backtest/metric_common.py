"""指标计算共用的日快照类型、十进制精度与比率取整规则。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, localcontext

from app.services.backtest.encoding import canonical_decimal
from app.services.backtest.metric_definitions import METRIC_DECIMAL_PLACES

_QUANTUM = Decimal(1).scaleb(-METRIC_DECIMAL_PLACES)
ZERO = Decimal("0")
HIGH_PRECISION = 50


@dataclass(frozen=True, slots=True)
class DailyPoint:
    as_of: datetime
    nav: Decimal
    realized_equity: Decimal
    position_qty: int
    gross_exposure: Decimal


def quantize(value: Decimal) -> Decimal:
    """按固定小数位与取整模式量化，并把负零归一为正零。"""
    digits = len(value.as_tuple().digits)
    with localcontext() as context:
        context.prec = max(50, digits + METRIC_DECIMAL_PLACES + 5)
        quantized = value.quantize(_QUANTUM, rounding=ROUND_HALF_UP)
    if quantized == 0:
        return ZERO
    return quantized


def divide(numerator: Decimal, denominator: Decimal) -> Decimal:
    if denominator == 0:
        raise ValueError("分母为 0，不能计算派生指标")
    with localcontext() as context:
        context.prec = 50
        quotient = numerator / denominator
    return quantize(quotient)


def ratio_text(numerator: Decimal, denominator: Decimal) -> str:
    return canonical_decimal(
        divide(numerator, denominator), name="metric"
    )
