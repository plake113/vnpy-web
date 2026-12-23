"""回测运行输入拒绝：稳定原因码、可修正字段与标的区间。

任务执行失败时，HTTP 详情只暴露脱敏后的稳定原因、可修正的请求字段和标的区间，
不转储原始异常文本或本机路径。内部异常仍继承 ``ValueError``，保留原有详细消息与
调用方兼容性；调用方可逐步补充标的与区间上下文。
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

__all__ = [
    "ATTRIBUTION_REJECTED",
    "CANDIDATE_BARS_EMPTY",
    "CANDIDATE_BARS_INVALID",
    "CANDIDATE_BARS_LOAD_FAILED",
    "CANDIDATE_BARS_MISALIGNED",
    "CANDIDATE_BARS_MISSING",
    "FEE_PER_UNIT_MISSING",
    "INSTRUMENT_SPEC_INVALID",
    "INVALID_DATE_RANGE",
    "MIN_TRADE_UNIT_CONFLICT",
    "MIN_TRADE_UNIT_MISSING",
    "PRICE_TICK_CONFLICT",
    "PRICE_TICK_MISSING",
    "REFERENCE_CALENDAR_MISMATCH",
    "REFERENCE_CALENDAR_UNAVAILABLE",
    "REJECTION_PUBLIC_MESSAGES",
    "SLIPPAGE_MISSING",
    "BacktestInputRejection",
]

PRICE_TICK_CONFLICT = "PRICE_TICK_CONFLICT"
PRICE_TICK_MISSING = "PRICE_TICK_MISSING"
MIN_TRADE_UNIT_CONFLICT = "MIN_TRADE_UNIT_CONFLICT"
MIN_TRADE_UNIT_MISSING = "MIN_TRADE_UNIT_MISSING"
SLIPPAGE_MISSING = "SLIPPAGE_MISSING"
FEE_PER_UNIT_MISSING = "FEE_PER_UNIT_MISSING"
INSTRUMENT_SPEC_INVALID = "INSTRUMENT_SPEC_INVALID"
INVALID_DATE_RANGE = "INVALID_DATE_RANGE"
REFERENCE_CALENDAR_UNAVAILABLE = "REFERENCE_CALENDAR_UNAVAILABLE"
REFERENCE_CALENDAR_MISMATCH = "REFERENCE_CALENDAR_MISMATCH"
CANDIDATE_BARS_EMPTY = "CANDIDATE_BARS_EMPTY"
CANDIDATE_BARS_MISSING = "CANDIDATE_BARS_MISSING"
CANDIDATE_BARS_MISALIGNED = "CANDIDATE_BARS_MISALIGNED"
CANDIDATE_BARS_INVALID = "CANDIDATE_BARS_INVALID"
CANDIDATE_BARS_LOAD_FAILED = "CANDIDATE_BARS_LOAD_FAILED"
ATTRIBUTION_REJECTED = "ATTRIBUTION_REJECTED"

#: 对外稳定提示，仅描述失败类别与可修正方向，不回显原始输入或本机路径。
REJECTION_PUBLIC_MESSAGES: dict[str, str] = {
    PRICE_TICK_CONFLICT: (
        "交易规格冲突：请求 price_tick 与合约元数据 tick_size 不一致，"
        "请修正 price_tick 后重试"
    ),
    PRICE_TICK_MISSING: (
        "缺少 price_tick：合约元数据未提供 tick_size，请显式提供 price_tick 后重试"
    ),
    MIN_TRADE_UNIT_CONFLICT: (
        "交易规格冲突：请求 min_trade_unit 与合约元数据 lot_size 不一致，"
        "请修正 min_trade_unit 后重试"
    ),
    MIN_TRADE_UNIT_MISSING: (
        "缺少 min_trade_unit：合约元数据未提供 lot_size，"
        "请显式提供 min_trade_unit 后重试"
    ),
    SLIPPAGE_MISSING: "缺少 slippage：请显式提供 slippage 后重试",
    FEE_PER_UNIT_MISSING: "缺少 fee_per_unit：请显式提供 fee_per_unit 后重试",
    INSTRUMENT_SPEC_INVALID: "交易规格无效，请核对交易规格请求与合约元数据",
    INVALID_DATE_RANGE: "回测区间无效，请修正 start_date 与 end_date 后重试",
    REFERENCE_CALENDAR_UNAVAILABLE: (
        "参考交易日历在所选区间不可用，请核对 start_date / end_date 与参考日历数据"
    ),
    REFERENCE_CALENDAR_MISMATCH: (
        "所选区间端点与参考交易日历不符，请修正 start_date / end_date 后重试"
    ),
    CANDIDATE_BARS_EMPTY: (
        "标的在所选区间没有真实日线，请核对标的区间与行情批次"
    ),
    CANDIDATE_BARS_MISSING: (
        "标的日线相对参考交易日历缺少交易日，请核对标的区间与行情批次"
    ),
    CANDIDATE_BARS_MISALIGNED: (
        "标的日线未与参考交易日历对齐，请核对标的区间与行情批次"
    ),
    CANDIDATE_BARS_INVALID: "标的日线数据非法，请核对行情批次",
    CANDIDATE_BARS_LOAD_FAILED: (
        "标的日线读取或归属列校验失败，请核对标的区间与行情批次"
    ),
    ATTRIBUTION_REJECTED: (
        "候选日线批次归属校验失败，请核对行情批次与 ingest_batch_id 归属"
    ),
}


class BacktestInputRejection(ValueError):
    """带稳定原因码、可修正字段与标的区间的输入拒绝（仍可作 ValueError 捕获）。"""

    def __init__(
        self,
        message: str,
        *,
        reason: str,
        fields: Sequence[str] = (),
        instrument_key: str | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> None:
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError(f"reason 必须是非空字符串：{reason!r}")
        super().__init__(message)
        self.reason = reason
        self.fields = tuple(fields)
        self.instrument_key = instrument_key
        self.start_date = start_date
        self.end_date = end_date

    def with_context(
        self,
        *,
        instrument_key: str | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> BacktestInputRejection:
        """补齐缺失的标的 / 区间上下文，保留原消息、原因码与可修正字段。"""
        return BacktestInputRejection(
            str(self),
            reason=self.reason,
            fields=self.fields,
            instrument_key=(
                self.instrument_key
                if self.instrument_key is not None
                else instrument_key
            ),
            start_date=self.start_date if self.start_date is not None else start_date,
            end_date=self.end_date if self.end_date is not None else end_date,
        )

    def public_message(self) -> str:
        """返回只含失败类别与修正方向的稳定提示。"""
        return REJECTION_PUBLIC_MESSAGES.get(self.reason, "回测输入校验失败")

    def to_details(self) -> dict[str, object]:
        """转成任务详情 ``error.details`` 的稳定结构。"""
        payload: dict[str, object] = {"reason": self.reason}
        if self.fields:
            payload["fields"] = list(self.fields)
        if self.instrument_key is not None:
            payload["instrument_key"] = self.instrument_key
        if self.start_date is not None:
            payload["start_date"] = self.start_date.isoformat()
        if self.end_date is not None:
            payload["end_date"] = self.end_date.isoformat()
        return payload
