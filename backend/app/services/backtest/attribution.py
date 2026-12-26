"""候选日线的批次归属校验（issue #68）。

回测只能消费带完整无复权证据的候选日线：每根 bar 的 ``ingest_batch_id`` 必须指向
批次账本中一条已提交、摘要完整且与本次查询匹配的 ``none`` 批次记录。校验按唯一批次
批量查账，绝不逐行扫描账本文件；校验与读取共用同一次行情读取结果，避免校验和运行
看到不同版本。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from types import MappingProxyType

from app.domain.enums import Interval
from app.domain.market import (
    AdjustmentEvidenceType,
    AdjustmentMode,
    BarHistoryEvidence,
)
from app.domain.strategy import Bar
from app.services.backtest.rejections import (
    ATTRIBUTION_REJECTED,
    BacktestInputRejection,
)
from app.services.market_ledger import (
    IngestBatchRecord,
    LedgerIntegrityError,
    MarketLedger,
    validate_evidence,
)

__all__ = [
    "ATTRIBUTION_VALIDATION_RULE_VERSION",
    "AttributionBatchSummary",
    "AttributionValidation",
    "BarAttribution",
    "validate_candidate_attribution",
]

#: 单个固定校验规则版本（写入快照摘要与结果包 manifest，不做独立版本管理）。
ATTRIBUTION_VALIDATION_RULE_VERSION = "1"


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def _iso_optional(value: datetime | None) -> str | None:
    return _iso(value) if value is not None else None


@dataclass(frozen=True, slots=True)
class BarAttribution:
    """一根实际被回测消费的候选日线及其批次归属。"""

    instrument_key: str
    ts: datetime
    ingest_batch_id: str | None

    def __post_init__(self) -> None:
        if (
            not isinstance(self.ts, datetime)
            or self.ts.tzinfo is None
            or self.ts.utcoffset() is None
        ):
            raise ValueError(f"归属时间必须是带时区的 datetime：{self.ts!r}")


@dataclass(frozen=True, slots=True)
class AttributionBatchSummary:
    """通过校验的实际消费批次摘要（结果包校验块的输入）。"""

    batch_id: str
    instrument_key: str
    interval: str
    source: str
    source_label: str | None
    evidence_type: str
    adjustment_mode: str
    evidence_parameters: Mapping[str, object]
    evidence_digest: str
    content_digest: str
    entry_point: str
    request_start: datetime
    request_end: datetime | None
    actual_start: datetime
    actual_end: datetime
    input_rows: int
    written_rows: int
    checked_rows: int

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "evidence_parameters",
            MappingProxyType(dict(self.evidence_parameters)),
        )

    def to_payload(self) -> dict[str, object]:
        return {
            "batch_id": self.batch_id,
            "instrument_key": self.instrument_key,
            "interval": self.interval,
            "source": self.source,
            "source_label": self.source_label,
            "evidence_type": self.evidence_type,
            "adjustment_mode": self.adjustment_mode,
            "evidence_parameters": dict(self.evidence_parameters),
            "evidence_digest": self.evidence_digest,
            "content_digest": self.content_digest,
            "entry_point": self.entry_point,
            "request_start": _iso(self.request_start),
            "request_end": _iso_optional(self.request_end),
            "actual_start": _iso(self.actual_start),
            "actual_end": _iso(self.actual_end),
            "input_rows": self.input_rows,
            "written_rows": self.written_rows,
            "checked_rows": self.checked_rows,
        }


@dataclass(frozen=True, slots=True)
class AttributionValidation:
    """一次通过校验的候选日线归属结果（存于运行上下文，供结果包直接引用）。"""

    rule_version: str
    checked_rows: int
    batches: tuple[AttributionBatchSummary, ...]
    bar_attribution: tuple[BarAttribution, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.rule_version, str) or not self.rule_version.strip():
            raise ValueError(f"rule_version 必须是非空字符串：{self.rule_version!r}")
        if (
            isinstance(self.checked_rows, bool)
            or not isinstance(self.checked_rows, int)
            or self.checked_rows < 0
        ):
            raise ValueError(f"checked_rows 必须是非负整数：{self.checked_rows!r}")
        object.__setattr__(self, "batches", tuple(self.batches))
        object.__setattr__(self, "bar_attribution", tuple(self.bar_attribution))

    def to_payload(self) -> dict[str, object]:
        return {
            "rule_version": self.rule_version,
            "checked_rows": self.checked_rows,
            "sources": sorted({batch.source for batch in self.batches}),
            "evidence_types": sorted(
                {batch.evidence_type for batch in self.batches}
            ),
            "batches": [batch.to_payload() for batch in self.batches],
        }


def _summary_from_record(
    record: IngestBatchRecord,
    *,
    checked_rows: int,
) -> AttributionBatchSummary:
    return AttributionBatchSummary(
        batch_id=record.batch_id,
        instrument_key=record.instrument_key,
        interval=record.interval,
        source=record.source,
        source_label=record.source_label,
        evidence_type=record.evidence_type.value,
        adjustment_mode=record.adjustment_mode.value,
        evidence_parameters=record.evidence_parameters,
        evidence_digest=record.evidence_digest,
        content_digest=record.content_digest,
        entry_point=record.entry_point,
        request_start=record.request_start,
        request_end=record.request_end,
        actual_start=record.actual_start,
        actual_end=record.actual_end,
        input_rows=record.input_rows,
        written_rows=record.written_rows,
        checked_rows=checked_rows,
    )


def validate_candidate_attribution(
    ledger: MarketLedger,
    *,
    instrument_key: str,
    start_date: date,
    end_date: date,
    bars: Sequence[Bar],
    ingest_batch_ids: Sequence[str | None],
) -> AttributionValidation:
    """批量校验候选日线每一行的批次归属与无复权证据。

    失败信息统一带标的与请求日期范围及原因；任一异常行都拒绝整次运行。

    :raises ValueError: 归属缺失/非法、批次记账损坏/未提交/悬挂、证据非法或已复权、
        标的/周期/实际时间范围不匹配、行数与归属数不一致
    """
    if not isinstance(ledger, MarketLedger):
        raise ValueError(f"ledger 必须是 MarketLedger：{ledger!r}")

    def fail(reason: str) -> BacktestInputRejection:
        return BacktestInputRejection(
            f"标的 {instrument_key} 日期范围 {start_date.isoformat()}.."
            f"{end_date.isoformat()} 候选日线归属校验失败：{reason}",
            reason=ATTRIBUTION_REJECTED,
            instrument_key=(
                instrument_key if isinstance(instrument_key, str) else None
            ),
            start_date=start_date if isinstance(start_date, date) else None,
            end_date=end_date if isinstance(end_date, date) else None,
        )

    if not isinstance(instrument_key, str) or not instrument_key.strip():
        raise fail(f"instrument_key 非法：{instrument_key!r}")
    bar_list = list(bars)
    id_list = list(ingest_batch_ids)
    if not bar_list:
        raise fail("没有可校验的候选日线")
    if len(bar_list) != len(id_list):
        raise fail(
            f"候选日线行数 {len(bar_list)} 与归属数量 {len(id_list)} 不一致"
        )

    attributions: list[BarAttribution] = []
    unique_ids: list[str] = []
    seen_ids: set[str] = set()
    for index, (bar, batch_id) in enumerate(zip(bar_list, id_list, strict=True)):
        label = f"第 {index + 1} 行（ts={getattr(bar, 'ts', bar)!r}）"
        if not isinstance(bar, Bar):
            raise fail(f"{label} 不是 Bar")
        if batch_id is None:
            raise fail(f"{label} 缺少 ingest_batch_id（NULL 归属，旧行或未迁移数据）")
        if not isinstance(batch_id, str) or not batch_id.strip():
            raise fail(f"{label} 的 ingest_batch_id 非法：{batch_id!r}")
        if batch_id not in seen_ids:
            seen_ids.add(batch_id)
            unique_ids.append(batch_id)
        attributions.append(
            BarAttribution(
                instrument_key=instrument_key,
                ts=bar.ts,
                ingest_batch_id=batch_id,
            )
        )

    try:
        records = ledger.lookup(unique_ids)
    except LedgerIntegrityError as exc:
        raise fail(f"批次账本完整性校验失败：{exc}") from exc
    except OSError as exc:
        raise fail(f"批次账本读取失败：{exc}") from exc

    checked_per_batch: dict[str, int] = {}
    daily_keys = {k: set(v.daily_keys) for k, v in records.items()}
    for index, (bar, batch_id) in enumerate(zip(bar_list, id_list, strict=True)):
        assert isinstance(batch_id, str)
        label = f"第 {index + 1} 行（ts={bar.ts.isoformat()}）"
        record = records.get(batch_id)
        if record is None:
            raise fail(
                f"{label} 引用的批次 {batch_id} 不存在（未提交批次或悬挂引用）"
            )
        if record.adjustment_mode is not AdjustmentMode.NONE:
            raise fail(
                f"{label} 的批次 {batch_id} 复权模式为 "
                f"{record.adjustment_mode.value!r}，仅接受 none"
            )
        evidence = BarHistoryEvidence(
            source=record.source,
            adjustment_mode=record.adjustment_mode,
            evidence_type=record.evidence_type,
            parameters=record.evidence_parameters,
            source_label=record.source_label,
        )
        try:
            validate_evidence(evidence)
        except ValueError as exc:
            raise fail(f"{label} 的批次 {batch_id} 证据无效：{exc}") from exc
        if record.evidence_type not in (
            AdjustmentEvidenceType.PROVIDER_PARAMETER,
            AdjustmentEvidenceType.OPERATOR_ASSERTION,
        ):
            raise fail(
                f"{label} 的批次 {batch_id} 证据类型非法："
                f"{record.evidence_type.value!r}"
            )
        if record.instrument_key != instrument_key:
            raise fail(
                f"{label} 的批次 {batch_id} 标的为 {record.instrument_key!r}，"
                f"与本次运行 {instrument_key!r} 不匹配"
            )
        if record.interval != Interval.DAILY.value:
            raise fail(
                f"{label} 的批次 {batch_id} 周期为 {record.interval!r}，"
                "候选日线只接受 d"
            )
        if bar.ts < record.actual_start or bar.ts > record.actual_end:
            raise fail(
                f"{label} 时间超出批次 {batch_id} 实际范围 "
                f"[{record.actual_start.isoformat()}, "
                f"{record.actual_end.isoformat()}]"
            )
        checked_per_batch[batch_id] = checked_per_batch.get(batch_id, 0) + 1
        if checked_per_batch[batch_id] > record.written_rows:
            raise fail(f"{label} 批次 {batch_id} 超过已提交行数")
        # 旧账本只能直接证明首末两条，不能据此推断中间交易日。
        if bar.ts not in (record.actual_start, record.actual_end) and (
            _iso(bar.ts) not in daily_keys[batch_id]
        ):
            raise fail(f"{label} 时间不在批次 {batch_id} 已提交键集合中")

    summaries = tuple(
        _summary_from_record(records[batch_id], checked_rows=checked_per_batch[batch_id])
        for batch_id in sorted(checked_per_batch)
    )
    return AttributionValidation(
        rule_version=ATTRIBUTION_VALIDATION_RULE_VERSION,
        checked_rows=len(bar_list),
        batches=summaries,
        bar_attribution=tuple(attributions),
    )
