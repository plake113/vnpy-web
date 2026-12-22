"""行情批次账本（``_meta/ingest_ledger``）与跨分区提交日志。

批次账本是行情库 K 线归属的唯一事实来源，独立于 PostgreSQL：

- 每个非空写入批次在 UTC 记账月份分段文件 ``records-YYYY-MM.jsonl`` 中追加一行不可变
  记录；全局唯一批次 ID 由 ``ib-<uuid4>`` 生成；
- 同月 ``index-YYYY-MM.jsonl`` 是可按批次 ID 直接定位记录偏移的追加式索引；索引缺失、
  尾部截断或损坏时可从记录分段重建。回测按批次批量查账只读索引与命中的少量记录字节，
  不逐行扫描全部记录；
- 追加写入以记录行的完整写入 + fsync 作为提交点；异常尾行（没有换行符或无法解析的
  尾部残片）视为未提交，恢复时截掉；已提交的完整记录不可覆盖，重复批次 ID 拒绝；
- 每条记录包含规范化证据摘要 ``evidence_digest``（绑定批次 ID 与来源/复权证据）和整条
  记录摘要 ``content_digest``，查账时同时校验，防止只查 ID 存在性或记录被改；
- 跨日写入使用 ``_meta/ingest_txn/pending.json`` 记录待提交批次、目标分区与旧版本备份；
  提交点仍是账本记录落盘。恢复时：已提交 → 保留新分区并清理备份；未提交 → 恢复全部
  旧分区/删除新建分区并清理临时文件。恢复是幂等的，可在重试、重启、合并、重建前调用。

仅新提交要求 ``adjustment_mode == none``；``mixed`` 只用于区间归类，不进入批次账本。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import uuid
from collections.abc import Iterable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType

from app.domain.enums import Interval
from app.domain.market import (
    AdjustmentEvidenceType,
    AdjustmentMode,
    BarHistoryEvidence,
)
from app.domain.symbols import parse_instrument_key

__all__ = [
    "INGEST_LEDGER_DIRNAME",
    "INGEST_TXN_DIRNAME",
    "LEDGER_INDEX_VERSION",
    "LEDGER_RECORD_VERSION",
    "IngestAttribution",
    "IngestBatchRecord",
    "LedgerIntegrityError",
    "MarketLedger",
    "PendingTarget",
    "PendingTransaction",
    "PendingTransactionError",
    "clear_pending_transaction",
    "make_batch_id",
    "make_batch_record",
    "read_pending_transaction",
    "recover_pending_transaction",
    "validate_attribution",
    "validate_evidence",
    "write_pending_transaction",
]

logger = logging.getLogger(__name__)

INGEST_LEDGER_DIRNAME = "ingest_ledger"
INGEST_TXN_DIRNAME = "ingest_txn"
LEDGER_RECORD_VERSION = 1
LEDGER_INDEX_VERSION = 1

_EVIDENCE_PREFIX = b"vnpy-web:ingest-evidence:v1\n"
_RECORD_PREFIX = b"vnpy-web:ingest-record:v1\n"
_PENDING_VERSION = 1
_NO_ADJUSTMENT_TOKENS = frozenset(
    {"none", "no_adjust", "no-adjust", "noadjust", "raw", "unadjusted"}
)
_ADJUSTMENT_KEYS = (
    "adj",
    "adjust",
    "dividend_type",
    "adjustment",
    "adjustment_mode",
    "mode",
    "fq",
)
_CLAIM_KEYS = (
    "declaration",
    "no_adjustment_declaration",
    "adjustment_declaration",
)
_SUPPORTED_RECORD_INTERVALS = frozenset(
    {Interval.MINUTE.value, Interval.DAILY.value}
)


class LedgerIntegrityError(ValueError):
    """账本记录或索引完整性校验失败。"""


class PendingTransactionError(ValueError):
    """跨分区未决事务状态损坏或无法恢复。"""


def _canonical_json(value: object) -> str:
    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )


def _normalize_parameters(value: object, name: str = "parameters") -> dict[str, object]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{name} 必须是映射：{value!r}")
    normalized: dict[str, object] = {}
    for key, item in value.items():
        if not isinstance(key, str) or not key:
            raise ValueError(f"{name} 的键必须是非空字符串：{key!r}")
        if item is None or isinstance(item, (str, bool, int)):
            normalized[key] = item
        elif isinstance(item, float):
            if item != item or item in (float("inf"), float("-inf")):
                raise ValueError(f"{name}.{key} 必须是有限数值：{item!r}")
            normalized[key] = item
        elif isinstance(item, Mapping):
            normalized[key] = _normalize_parameters(item, f"{name}.{key}")
        elif isinstance(item, (list, tuple)):
            normalized[key] = [
                _normalize_parameters({"v": element}, f"{name}.{key}[]")["v"]
                if isinstance(element, Mapping)
                else element
                for element in item
            ]
        else:
            raise ValueError(f"{name}.{key} 不是可序列化证据值：{item!r}")
    return normalized


def _require_aware(value: object, name: str) -> datetime:
    if (
        not isinstance(value, datetime)
        or value.tzinfo is None
        or value.utcoffset() is None
    ):
        raise ValueError(f"{name} 必须是带时区的 datetime：{value!r}")
    return value


def _utc(value: datetime) -> datetime:
    return value.astimezone(UTC)


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return _utc(value).isoformat()


def _parse_iso(value: object, name: str) -> datetime:
    if not isinstance(value, str):
        raise LedgerIntegrityError(f"{name} 必须是 ISO 时间字符串：{value!r}")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise LedgerIntegrityError(f"{name} 不是合法 ISO 时间：{value!r}") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise LedgerIntegrityError(f"{name} 必须带时区：{value!r}")
    return parsed.astimezone(UTC)


def _normalize_evidence_payload(
    *,
    source: object,
    source_label: object,
    adjustment_mode: object,
    evidence_type: object,
    parameters: object,
    require_no_adjustment: bool,
) -> dict[str, object]:
    if not isinstance(source, str) or not source.strip():
        raise ValueError(f"证据 source 必须是非空字符串：{source!r}")
    source = source.strip()
    if source_label is not None:
        if not isinstance(source_label, str) or not source_label.strip():
            raise ValueError(f"证据 source_label 必须是非空字符串或 None：{source_label!r}")
        source_label = source_label.strip()

    if not isinstance(adjustment_mode, str):
        raise ValueError(f"未知复权模式：{adjustment_mode!r}")
    try:
        mode = AdjustmentMode(adjustment_mode)
    except ValueError as exc:
        raise ValueError(f"未知复权模式：{adjustment_mode!r}") from exc
    if not isinstance(evidence_type, str):
        raise ValueError(f"未知证据类型：{evidence_type!r}")
    try:
        kind = AdjustmentEvidenceType(evidence_type)
    except ValueError as exc:
        raise ValueError(f"未知证据类型：{evidence_type!r}") from exc

    normalized_params = (
        dict(parameters)
        if isinstance(parameters, Mapping)
        else _normalize_parameters(parameters)
    )
    normalized_params = _normalize_parameters(normalized_params)

    if require_no_adjustment:
        if mode is AdjustmentMode.ADJUSTED:
            raise ValueError("拒绝写入：证据表明 K 线已复权（adjustment_mode=adjusted）")
        if mode is AdjustmentMode.UNKNOWN:
            raise ValueError("拒绝写入：复权模式未知（adjustment_mode=unknown）")
        if mode is AdjustmentMode.MIXED:
            raise ValueError("拒绝写入：mixed 只用于区间归类，不能作为批次证据")
        if mode is not AdjustmentMode.NONE:
            raise ValueError(f"拒绝写入：仅接受无复权证据，实际为 {mode.value}")
    if kind is AdjustmentEvidenceType.UNKNOWN:
        raise ValueError("拒绝写入：证据类型未知（evidence_type=unknown）")
    if kind not in (
        AdjustmentEvidenceType.PROVIDER_PARAMETER,
        AdjustmentEvidenceType.OPERATOR_ASSERTION,
    ):
        raise ValueError(f"拒绝写入：未知证据类型 {kind.value!r}")

    found_proof = False
    for key in _ADJUSTMENT_KEYS:
        if key not in normalized_params:
            continue
        value = normalized_params[key]
        if value is None and key in {"adj", "adjust"}:
            found_proof = True
            continue
        if (
            isinstance(value, str)
            and value.strip().lower() in _NO_ADJUSTMENT_TOKENS
        ):
            found_proof = True
            continue
        raise ValueError(
            f"拒绝写入：数据源参数 {key}={value!r} 不表示无复权或与证据冲突"
        )
    if kind is AdjustmentEvidenceType.PROVIDER_PARAMETER:
        for key in _CLAIM_KEYS:
            if (
                key in normalized_params
                and str(normalized_params[key]).strip().lower() not in _NO_ADJUSTMENT_TOKENS
            ):
                raise ValueError(f"拒绝写入：声明 {key} 与无复权参数冲突")
        if not found_proof:
            raise ValueError(
                "拒绝写入：provider_parameter 证据缺少实际无复权参数"
                f"（需包含 {', '.join(_ADJUSTMENT_KEYS[:4])} 等显式参数）"
            )
    else:
        if not source_label:
            raise ValueError("拒绝写入：CSV 操作者声明证据必须提供非空来源标签")
        claim_found = False
        for key in _CLAIM_KEYS:
            if key not in normalized_params:
                continue
            value = normalized_params[key]
            if (
                isinstance(value, str)
                and value.strip().lower() in _NO_ADJUSTMENT_TOKENS
            ):
                claim_found = True
                continue
            raise ValueError(
                f"拒绝写入：无复权声明 {key}={value!r} 非法或与证据冲突"
            )
        if not claim_found:
            raise ValueError(
                "拒绝写入：operator_assertion 证据缺少明确的无复权声明"
            )

    return {
        "source": source,
        "source_label": source_label,
        "adjustment_mode": mode.value,
        "evidence_type": kind.value,
        "parameters": normalized_params,
    }


def validate_evidence(
    evidence: object,
    *,
    expected_source: str | None = None,
) -> dict[str, object]:
    """校验并规范化无复权证据；缺失 / 未知 / 冲突 / 已复权一律拒绝。"""
    if not isinstance(evidence, BarHistoryEvidence):
        raise ValueError(f"证据必须是 BarHistoryEvidence：{evidence!r}")
    normalized = _normalize_evidence_payload(
        source=evidence.source,
        source_label=evidence.source_label,
        adjustment_mode=evidence.adjustment_mode,
        evidence_type=evidence.evidence_type,
        parameters=evidence.parameters,
        require_no_adjustment=True,
    )
    if expected_source is not None and normalized["source"] != expected_source:
        raise ValueError(
            f"证据来源 {normalized['source']!r} 与请求的数据源 "
            f"{expected_source!r} 不一致"
        )
    return normalized


@dataclass(frozen=True, slots=True)
class IngestAttribution:
    """公开 K 线写入 API 必须显式传入的批次归属。

    ``evidence`` 来自本次查询结果；``entry_point`` 标识调用入口；请求窗口原样记录在
    账本中，不从数据源名称推断。
    """

    evidence: BarHistoryEvidence
    entry_point: str
    request_start: datetime
    request_end: datetime | None
    input_rows: int | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "evidence",
            BarHistoryEvidence(
                source=self.evidence.source,
                adjustment_mode=self.evidence.adjustment_mode,
                evidence_type=self.evidence.evidence_type,
                parameters=self.evidence.parameters,
                source_label=self.evidence.source_label,
            )
            if isinstance(self.evidence, BarHistoryEvidence)
            else self.evidence,
        )


def validate_attribution(attribution: object) -> dict[str, object]:
    """校验归因对象并返回规范化字段（含证据规范化）。"""
    if not isinstance(attribution, IngestAttribution):
        raise ValueError(f"attribution 必须是 IngestAttribution：{attribution!r}")
    if not isinstance(attribution.entry_point, str) or not attribution.entry_point.strip():
        raise ValueError(
            f"entry_point 必须是非空字符串：{attribution.entry_point!r}"
        )
    start = _require_aware(attribution.request_start, "request_start")
    end = (
        _require_aware(attribution.request_end, "request_end")
        if attribution.request_end is not None
        else None
    )
    if end is not None and start >= end:
        raise ValueError(
            f"请求区间必须 start < end：{start.isoformat()} >= {end.isoformat()}"
        )
    evidence = validate_evidence(attribution.evidence)
    return {
        "entry_point": attribution.entry_point.strip(),
        "request_start": _utc(start),
        "request_end": _utc(end) if end is not None else None,
        "evidence": evidence,
    }


def make_batch_id() -> str:
    """生成全局唯一批次 ID；失败重试必须生成新的 ID。"""
    return f"ib-{uuid.uuid4().hex}"


def _evidence_digest(batch_id: str, evidence_payload: Mapping[str, object]) -> str:
    material = {"batch_id": batch_id, **dict(evidence_payload)}
    return "sha256:" + hashlib.sha256(
        _EVIDENCE_PREFIX + _canonical_json(material).encode("utf-8")
    ).hexdigest()


def _content_digest(payload: Mapping[str, object]) -> str:
    material = {key: value for key, value in payload.items() if key != "content_digest"}
    return "sha256:" + hashlib.sha256(
        _RECORD_PREFIX + _canonical_json(material).encode("utf-8")
    ).hexdigest()


@dataclass(frozen=True, slots=True)
class IngestBatchRecord:
    """一条已提交（或待提交草稿）的 K 线写入批次记录。"""

    batch_id: str
    source: str
    source_label: str | None
    entry_point: str
    interval: str
    instrument_key: str
    request_start: datetime
    request_end: datetime | None
    actual_start: datetime
    actual_end: datetime
    input_rows: int
    written_rows: int
    adjustment_mode: AdjustmentMode
    evidence_type: AdjustmentEvidenceType
    evidence_parameters: Mapping[str, object]
    recorded_at: datetime
    evidence_digest: str
    content_digest: str
    record_version: int = LEDGER_RECORD_VERSION
    daily_keys: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "evidence_parameters",
            MappingProxyType(dict(self.evidence_parameters)),
        )

    def to_payload(self) -> dict[str, object]:
        return {
            **({"daily_keys": list(self.daily_keys)} if self.daily_keys else {}),
            "record_version": self.record_version,
            "batch_id": self.batch_id,
            "source": self.source,
            "source_label": self.source_label,
            "entry_point": self.entry_point,
            "interval": self.interval,
            "instrument_key": self.instrument_key,
            "request_start": _iso(self.request_start),
            "request_end": _iso(self.request_end),
            "actual_start": _iso(self.actual_start),
            "actual_end": _iso(self.actual_end),
            "input_rows": self.input_rows,
            "written_rows": self.written_rows,
            "adjustment_mode": self.adjustment_mode.value,
            "evidence_type": self.evidence_type.value,
            "evidence_parameters": _normalize_parameters(self.evidence_parameters),
            "recorded_at": _iso(self.recorded_at),
            "evidence_digest": self.evidence_digest,
            "content_digest": self.content_digest,
        }


def make_batch_record(
    *,
    attribution: IngestAttribution,
    interval: Interval,
    instrument_key: str,
    actual_start: datetime,
    actual_end: datetime,
    input_rows: int,
    written_rows: int,
    recorded_at: datetime | None = None,
    batch_id: str | None = None,
    daily_keys: tuple[str, ...] = (),
) -> IngestBatchRecord:
    """构造带规范化证据摘要与记录内容摘要的批次记录。"""
    normalized = validate_attribution(attribution)
    if interval not in (Interval.MINUTE, Interval.DAILY):
        raise ValueError(f"行情库只支持 1m 与 d，不能记录周期 {interval.value!r}")
    parse_instrument_key(instrument_key)
    actual_start_utc = _utc(_require_aware(actual_start, "actual_start"))
    actual_end_utc = _utc(_require_aware(actual_end, "actual_end"))
    start = _utc(attribution.request_start)
    end = _utc(attribution.request_end) if attribution.request_end else None
    if interval == Interval.DAILY:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo("Asia/Shanghai")
        outside = actual_start_utc.astimezone(tz).date() < start.astimezone(tz).date() or (
            end is not None and actual_end_utc.astimezone(tz).date() > end.astimezone(tz).date())
    else:
        outside = actual_start_utc < start or (end is not None and actual_end_utc > end)
    if outside:
        raise ValueError("实际行情时间超出请求区间")
    if actual_start_utc > actual_end_utc:
        raise ValueError("actual_start 不能晚于 actual_end")
    for name, value in (("input_rows", input_rows), ("written_rows", written_rows)):
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"{name} 必须是整数：{value!r}")
    if written_rows <= 0:
        raise ValueError("空批次不得写入批本或创建批次记录")
    if input_rows < written_rows:
        raise ValueError(
            f"input_rows({input_rows}) 不能小于去重后 written_rows({written_rows})"
        )
    recorded = _utc(
        _require_aware(recorded_at, "recorded_at")
        if recorded_at is not None
        else datetime.now(UTC)
    )
    bid = make_batch_id() if batch_id is None else batch_id
    if not isinstance(bid, str) or not bid.strip() or bid != bid.strip():
        raise ValueError(f"batch_id 必须是非空且无首尾空白的字符串：{bid!r}")

    evidence = normalized["evidence"]
    assert isinstance(evidence, dict)
    mode = AdjustmentMode(str(evidence["adjustment_mode"]))
    kind = AdjustmentEvidenceType(str(evidence["evidence_type"]))
    params = evidence["parameters"]
    assert isinstance(params, dict)
    evidence_digest = _evidence_digest(bid, evidence)
    payload: dict[str, object] = {
        "record_version": LEDGER_RECORD_VERSION,
        "batch_id": bid,
        "source": str(evidence["source"]),
        "source_label": evidence["source_label"],
        "entry_point": str(normalized["entry_point"]),
        "interval": interval.value,
        "instrument_key": instrument_key,
        "request_start": _iso(normalized["request_start"]),  # type: ignore[arg-type]
        "request_end": _iso(normalized["request_end"]),  # type: ignore[arg-type]
        "actual_start": _iso(actual_start_utc),
        "actual_end": _iso(actual_end_utc),
        "input_rows": input_rows,
        "written_rows": written_rows,
        "adjustment_mode": mode.value,
        "evidence_type": kind.value,
        "evidence_parameters": params,
        "recorded_at": _iso(recorded),
        "evidence_digest": evidence_digest,
    }
    if daily_keys:
        payload["daily_keys"] = list(daily_keys)
    digest = _content_digest(payload)
    return IngestBatchRecord(
        batch_id=bid,
        record_version=LEDGER_RECORD_VERSION,
        source=str(payload["source"]),
        source_label=payload["source_label"] if isinstance(payload["source_label"], str) else None,
        entry_point=str(payload["entry_point"]),
        interval=interval.value,
        instrument_key=instrument_key,
        request_start=normalized["request_start"],  # type: ignore[arg-type]
        request_end=normalized["request_end"],  # type: ignore[arg-type]
        actual_start=actual_start_utc,
        actual_end=actual_end_utc,
        input_rows=input_rows,
        written_rows=written_rows,
        adjustment_mode=mode,
        evidence_type=kind,
        evidence_parameters=params,
        recorded_at=recorded,
        evidence_digest=evidence_digest,
        content_digest=digest,
        daily_keys=daily_keys,
    )


def _payload_to_record(payload: object, *, context: str) -> IngestBatchRecord:
    if not isinstance(payload, dict):
        raise LedgerIntegrityError(f"{context} 不是 JSON 对象")
    required = {
        "record_version",
        "batch_id",
        "source",
        "source_label",
        "entry_point",
        "interval",
        "instrument_key",
        "request_start",
        "request_end",
        "actual_start",
        "actual_end",
        "input_rows",
        "written_rows",
        "adjustment_mode",
        "evidence_type",
        "evidence_parameters",
        "recorded_at",
        "evidence_digest",
        "content_digest",
    }
    missing = sorted(required - set(payload))
    if missing:
        raise LedgerIntegrityError(f"{context} 缺少字段：{', '.join(missing)}")
    if payload["record_version"] != LEDGER_RECORD_VERSION:
        raise LedgerIntegrityError(
            f"{context} record_version={payload['record_version']!r} 不受支持"
        )
    batch_id = payload["batch_id"]
    if not isinstance(batch_id, str) or not batch_id.strip():
        raise LedgerIntegrityError(f"{context} batch_id 非法：{batch_id!r}")
    try:
        normalized = _normalize_evidence_payload(
            source=payload["source"],
            source_label=payload["source_label"],
            adjustment_mode=payload["adjustment_mode"],
            evidence_type=payload["evidence_type"],
            parameters=payload["evidence_parameters"],
            require_no_adjustment=False,
        )
    except ValueError as exc:
        raise LedgerIntegrityError(f"{context} 证据字段非法：{exc}") from exc
    if not isinstance(payload["entry_point"], str) or not payload["entry_point"].strip():
        raise LedgerIntegrityError(f"{context} entry_point 非法")
    interval = payload["interval"]
    if interval not in _SUPPORTED_RECORD_INTERVALS:
        raise LedgerIntegrityError(f"{context} interval 非法：{interval!r}")
    instrument_key = payload["instrument_key"]
    if not isinstance(instrument_key, str):
        raise LedgerIntegrityError(f"{context} instrument_key 非法：{instrument_key!r}")
    try:
        parse_instrument_key(instrument_key)
    except ValueError as exc:
        raise LedgerIntegrityError(f"{context} instrument_key 非法：{exc}") from exc
    request_start = _parse_iso(payload["request_start"], f"{context}.request_start")
    request_end = (
        _parse_iso(payload["request_end"], f"{context}.request_end")
        if payload["request_end"] is not None
        else None
    )
    if request_end is not None and request_start >= request_end:
        raise LedgerIntegrityError(f"{context} 请求区间 start 必须早于 end")
    actual_start = _parse_iso(payload["actual_start"], f"{context}.actual_start")
    actual_end = _parse_iso(payload["actual_end"], f"{context}.actual_end")
    if actual_start > actual_end:
        raise LedgerIntegrityError(f"{context} actual_start 晚于 actual_end")
    input_rows = payload["input_rows"]
    written_rows = payload["written_rows"]
    for name, value in (("input_rows", input_rows), ("written_rows", written_rows)):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise LedgerIntegrityError(f"{context}.{name} 非法：{value!r}")
    if written_rows <= 0:
        raise LedgerIntegrityError(f"{context} written_rows 必须为正")
    if input_rows < written_rows:
        raise LedgerIntegrityError(f"{context} input_rows 小于 written_rows")
    recorded_at = _parse_iso(payload["recorded_at"], f"{context}.recorded_at")

    params = normalized["parameters"]
    assert isinstance(params, dict)
    evidence = {
        "source": normalized["source"],
        "source_label": normalized["source_label"],
        "adjustment_mode": normalized["adjustment_mode"],
        "evidence_type": normalized["evidence_type"],
        "parameters": params,
    }
    expected_evidence_digest = _evidence_digest(batch_id, evidence)
    if payload["evidence_digest"] != expected_evidence_digest:
        raise LedgerIntegrityError(f"{context} 证据摘要不匹配")
    canonical_payload = {
        "record_version": LEDGER_RECORD_VERSION,
        "batch_id": batch_id,
        "source": evidence["source"],
        "source_label": evidence["source_label"],
        "entry_point": payload["entry_point"].strip(),
        "interval": interval,
        "instrument_key": instrument_key,
        "request_start": _iso(request_start),
        "request_end": _iso(request_end),
        "actual_start": _iso(actual_start),
        "actual_end": _iso(actual_end),
        "input_rows": input_rows,
        "written_rows": written_rows,
        "adjustment_mode": evidence["adjustment_mode"],
        "evidence_type": evidence["evidence_type"],
        "evidence_parameters": params,
        "recorded_at": _iso(recorded_at),
        "evidence_digest": expected_evidence_digest,
    }
    keys = payload.get("daily_keys", [])
    if "daily_keys" in payload:
        if (interval != Interval.DAILY.value or not isinstance(keys, list)
            or len(keys) != written_rows or not all(isinstance(k, str) for k in keys)
            or sorted(set(keys)) != keys or keys[0] != actual_start.isoformat()
            or keys[-1] != actual_end.isoformat()):
            raise LedgerIntegrityError(f"{context} 日线键集合与记录不一致")
        canonical_payload["daily_keys"] = keys
    expected_content_digest = _content_digest(canonical_payload)
    if payload["content_digest"] != expected_content_digest:
        raise LedgerIntegrityError(f"{context} 记录内容摘要不匹配")
    return IngestBatchRecord(
        batch_id=batch_id,
        record_version=LEDGER_RECORD_VERSION,
        source=str(evidence["source"]),
        source_label=(
            evidence["source_label"]
            if isinstance(evidence["source_label"], str)
            else None
        ),
        entry_point=str(canonical_payload["entry_point"]),
        interval=str(interval),
        instrument_key=instrument_key,
        request_start=request_start,
        request_end=request_end,
        actual_start=actual_start,
        actual_end=actual_end,
        input_rows=input_rows,
        written_rows=written_rows,
        adjustment_mode=AdjustmentMode(str(evidence["adjustment_mode"])),
        evidence_type=AdjustmentEvidenceType(str(evidence["evidence_type"])),
        evidence_parameters=params,
        recorded_at=recorded_at,
        evidence_digest=expected_evidence_digest,
        content_digest=expected_content_digest,
        daily_keys=tuple(keys),
    )


def _month_key(moment: datetime) -> str:
    return _utc(moment).strftime("%Y-%m")


def _segment_name(month: str) -> str:
    return f"records-{month}.jsonl"


def _index_name(month: str) -> str:
    return f"index-{month}.jsonl"


def _fsync_directory(path: Path) -> None:
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _atomic_write_bytes(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp")
    with open(tmp, "wb") as handle:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)
    _fsync_directory(path.parent)


class MarketLedger:
    """基于月度追加分段文件与可重建索引的批次账本。"""

    def __init__(self, market_root: str | Path) -> None:
        self.market_root = Path(market_root)
        self.ledger_dir = self.market_root / "_meta" / INGEST_LEDGER_DIRNAME

    # ------------------------------------------------------------------ paths

    def _record_path(self, month: str) -> Path:
        return self.ledger_dir / _segment_name(month)

    def _index_path(self, month: str) -> Path:
        return self.ledger_dir / _index_name(month)

    def _record_months(self) -> list[str]:
        if not self.ledger_dir.is_dir():
            return []
        months: list[str] = []
        for path in sorted(self.ledger_dir.glob("records-*.jsonl")):
            name = path.name
            if not name.startswith("records-") or not name.endswith(".jsonl"):
                continue
            month = name[len("records-") : -len(".jsonl")]
            if len(month) == 7 and month[4] == "-":
                months.append(month)
        return months

    # ------------------------------------------------------------------ low-level read

    @staticmethod
    def _read_complete_lines(data: bytes) -> tuple[list[tuple[int, int, bytes]], int]:
        """返回完整行 ``(offset, length, line_bytes)`` 与最后完整字节位置。"""
        lines: list[tuple[int, int, bytes]] = []
        offset = 0
        for raw in data.splitlines(keepends=True):
            if not raw.endswith(b"\n"):
                break
            lines.append((offset, len(raw), raw))
            offset += len(raw)
        return lines, offset

    def _truncate_tail(self, path: Path) -> bool:
        if not path.is_file():
            return False
        data = path.read_bytes()
        _, complete_end = self._read_complete_lines(data)
        if complete_end == len(data):
            return False
        with open(path, "r+b") as handle:
            handle.truncate(complete_end)
            handle.flush()
            os.fsync(handle.fileno())
        return True

    def repair_tails(self) -> list[Path]:
        """截掉记录分段与索引文件中未换行的异常尾行（未提交残片）。"""
        repaired: list[Path] = []
        if not self.ledger_dir.is_dir():
            return repaired
        for path in sorted(self.ledger_dir.glob("*.jsonl")):
            if (
                path.name.startswith("records-")
                or path.name.startswith("index-")
            ) and self._truncate_tail(path):
                repaired.append(path)
        return repaired

    def _parse_index_payload(self, raw: bytes, *, context: str) -> dict[str, object]:
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise LedgerIntegrityError(f"{context} 不是合法 JSON：{exc}") from exc
        if not isinstance(payload, dict):
            raise LedgerIntegrityError(f"{context} 不是 JSON 对象")
        if payload.get("index_version") != LEDGER_INDEX_VERSION:
            raise LedgerIntegrityError(f"{context} index_version 不受支持")
        for key in (
            "batch_id",
            "segment",
            "offset",
            "length",
            "content_digest",
            "evidence_digest",
        ):
            if key not in payload:
                raise LedgerIntegrityError(f"{context} 缺少 {key}")
        if not isinstance(payload["batch_id"], str) or not payload["batch_id"]:
            raise LedgerIntegrityError(f"{context} batch_id 非法")
        if (
            not isinstance(payload["segment"], str)
            or "/" in payload["segment"]
            or "\\" in payload["segment"]
            or not payload["segment"].startswith("records-")
        ):
            raise LedgerIntegrityError(f"{context} segment 非法：{payload['segment']!r}")
        for key in ("offset", "length"):
            value = payload[key]
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise LedgerIntegrityError(f"{context} {key} 非法：{value!r}")
        if payload["length"] <= 0:
            raise LedgerIntegrityError(f"{context} length 必须为正")
        for key in ("content_digest", "evidence_digest"):
            if not isinstance(payload[key], str) or not payload[key].startswith("sha256:"):
                raise LedgerIntegrityError(f"{context} {key} 非法")
        return payload

    def _build_month_index(
        self, month: str
    ) -> tuple[list[dict[str, object]], list[tuple[int, int, bytes]]]:
        record_path = self._record_path(month)
        if not record_path.is_file():
            return [], []
        data = record_path.read_bytes()
        lines, _ = self._read_complete_lines(data)
        entries: list[dict[str, object]] = []
        seen_ids: set[str] = set()
        for offset, length, raw in lines:
            context = f"{record_path.name}@{offset}"
            try:
                payload = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise LedgerIntegrityError(f"{context} 记录不是合法 JSON：{exc}") from exc
            record = _payload_to_record(payload, context=context)
            if record.batch_id in seen_ids:
                raise LedgerIntegrityError(
                    f"{context} 批次 ID 重复：{record.batch_id}"
                )
            seen_ids.add(record.batch_id)
            entries.append(
                {
                    "index_version": LEDGER_INDEX_VERSION,
                    "batch_id": record.batch_id,
                    "segment": record_path.name,
                    "offset": offset,
                    "length": length,
                    "content_digest": record.content_digest,
                    "evidence_digest": record.evidence_digest,
                }
            )
        return entries, lines

    def _write_month_index(self, month: str, entries: list[dict[str, object]]) -> None:
        index_path = self._index_path(month)
        if not entries:
            if index_path.exists():
                index_path.unlink()
            return
        content = b"".join(
            (_canonical_json(entry) + "\n").encode("utf-8") for entry in entries
        )
        _atomic_write_bytes(index_path, content)

    def rebuild_index(self) -> int:
        """从记录分段完整重建所有月度索引；记录损坏或重复 ID 直接失败。"""
        self.ledger_dir.mkdir(parents=True, exist_ok=True)
        global_seen: set[str] = set()
        total = 0
        months = set(self._record_months())
        for path in self.ledger_dir.glob("index-*.jsonl"):
            month = path.name[len("index-") : -len(".jsonl")]
            months.add(month)
        for month in sorted(months):
            entries, _ = self._build_month_index(month)
            for entry in entries:
                batch_id = str(entry["batch_id"])
                if batch_id in global_seen:
                    raise LedgerIntegrityError(f"批次 ID 跨月重复：{batch_id}")
                global_seen.add(batch_id)
            self._write_month_index(month, entries)
            total += len(entries)
        return total

    def _load_index_entries(self, *, repair: bool = False) -> dict[str, dict[str, object]]:
        """读取全部索引；缺失或尾部异常的索引月份从记录重建。"""
        entries: dict[str, dict[str, object]] = {}
        record_months = self._record_months()
        for month in record_months:
            index_path = self._index_path(month)
            record_path = self._record_path(month)
            needs_rebuild = not index_path.is_file()
            if not needs_rebuild:
                data = index_path.read_bytes()
                lines, complete_end = self._read_complete_lines(data)
                if complete_end != len(data):
                    # 索引尾行是未完成追加：从已提交记录重建该月索引。
                    needs_rebuild = True
                else:
                    parsed: list[tuple[int, dict[str, object]]] = []
                    for offset, _length, raw in lines:
                        context = f"{index_path.name}@{offset}"
                        parsed.append(
                            (
                                offset,
                                self._parse_index_payload(raw, context=context),
                            )
                        )
                    record_size = (
                        record_path.stat().st_size if record_path.is_file() else 0
                    )
                    # 提交点先落记录、再追加索引；若崩溃在两者之间，索引文件尾行
                    # 完整但覆盖不到记录文件末尾。发现索引落后时从记录重建。
                    if not parsed:
                        needs_rebuild = record_size > 0
                    else:
                        last = parsed[-1][1]
                        last_segment = last["segment"]
                        last_offset = last["offset"]
                        last_length = last["length"]
                        assert isinstance(last_offset, int)
                        assert isinstance(last_length, int)
                        last_end = last_offset + last_length
                        if (
                            last_segment != record_path.name
                            or last_end != record_size
                        ):
                            needs_rebuild = True
            if needs_rebuild:
                rebuilt, _ = self._build_month_index(month)
                # 只有持写锁的追加方可以持久化修复，读者只补齐内存视图。
                if repair:
                    self._write_month_index(month, rebuilt)
                parsed = list(enumerate(rebuilt))
            for offset, payload in parsed:
                context = f"{index_path.name}@{offset}"
                batch_id = str(payload["batch_id"])
                if batch_id in entries:
                    raise LedgerIntegrityError(
                        f"{context} 索引批次 ID 重复：{batch_id}"
                    )
                entries[batch_id] = payload
        # 没有对应记录文件的索引月份视为损坏索引，拒绝静默吞掉。
        if self.ledger_dir.is_dir():
            for path in sorted(self.ledger_dir.glob("index-*.jsonl")):
                month = path.name[len("index-") : -len(".jsonl")]
                if month not in record_months and path.stat().st_size > 0:
                    raise LedgerIntegrityError(
                        f"索引 {path.name} 没有对应的记录分段"
                    )
        return entries

    # ------------------------------------------------------------------ public read / commit

    def lookup(self, batch_ids: Iterable[str]) -> dict[str, IngestBatchRecord]:
        """按唯一批次 ID 批量查账并校验记录完整性；不存在的 ID 不返回。"""
        requested: list[str] = []
        seen: set[str] = set()
        for value in batch_ids:
            if not isinstance(value, str) or not value:
                raise ValueError(f"批次 ID 必须是非空字符串：{value!r}")
            if value not in seen:
                seen.add(value)
                requested.append(value)
        if not requested:
            return {}
        index = self._load_index_entries()
        records: dict[str, IngestBatchRecord] = {}
        for batch_id in requested:
            entry = index.get(batch_id)
            if entry is None:
                continue
            segment = self.ledger_dir / str(entry["segment"])
            if not segment.is_file():
                raise LedgerIntegrityError(
                    f"批次 {batch_id} 索引指向的记录分段不存在：{entry['segment']}"
                )
            offset_value = entry["offset"]
            length_value = entry["length"]
            assert isinstance(offset_value, int)
            assert isinstance(length_value, int)
            offset = offset_value
            length = length_value
            with open(segment, "rb") as handle:
                handle.seek(0, os.SEEK_END)
                size = handle.tell()
                if offset < 0 or length <= 0 or offset + length > size:
                    raise LedgerIntegrityError(f"批次 {batch_id} 索引偏移越界")
                handle.seek(offset)
                raw = handle.read(length)
            if not raw.endswith(b"\n"):
                raise LedgerIntegrityError(f"批次 {batch_id} 索引记录缺少行结束符")
            context = f"{segment.name}@{offset}"
            try:
                payload = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise LedgerIntegrityError(f"{context} 记录不是合法 JSON：{exc}") from exc
            record = _payload_to_record(payload, context=context)
            if record.batch_id != batch_id:
                raise LedgerIntegrityError(
                    f"{context} 记录批次 ID {record.batch_id!r} 与索引 {batch_id!r} 不一致"
                )
            if record.content_digest != entry["content_digest"]:
                raise LedgerIntegrityError(f"批次 {batch_id} 内容摘要与索引不一致")
            if record.evidence_digest != entry["evidence_digest"]:
                raise LedgerIntegrityError(f"批次 {batch_id} 证据摘要与索引不一致")
            records[batch_id] = record
        return records

    def has_committed(self, batch_id: str) -> bool:
        return batch_id in self.lookup([batch_id])

    def scan_committed(self, batch_id: str) -> IngestBatchRecord | None:
        """直接扫描记录分段查找批次（仅在恢复未决事务、索引可能未更新时使用）。"""
        for month in self._record_months():
            path = self._record_path(month)
            data = path.read_bytes()
            lines, _ = self._read_complete_lines(data)
            for offset, _length, raw in lines:
                context = f"{path.name}@{offset}"
                try:
                    payload = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise LedgerIntegrityError(
                        f"{context} 记录不是合法 JSON：{exc}"
                    ) from exc
                record = _payload_to_record(payload, context=context)
                if record.batch_id == batch_id:
                    return record
        return None

    def iter_records(self) -> list[IngestBatchRecord]:
        """按记录文件顺序返回全部已提交记录（主要供迁移/核查工具使用）。"""
        records: list[IngestBatchRecord] = []
        seen: set[str] = set()
        for month in self._record_months():
            path = self._record_path(month)
            data = path.read_bytes()
            lines, _ = self._read_complete_lines(data)
            for offset, _length, raw in lines:
                context = f"{path.name}@{offset}"
                try:
                    payload = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise LedgerIntegrityError(f"{context} 记录不是合法 JSON：{exc}") from exc
                record = _payload_to_record(payload, context=context)
                if record.batch_id in seen:
                    raise LedgerIntegrityError(
                        f"{context} 批次 ID 重复：{record.batch_id}"
                    )
                seen.add(record.batch_id)
                records.append(record)
        return records

    def append_committed(self, record: IngestBatchRecord) -> IngestBatchRecord:
        """追加一条已提交批次记录（调用方必须持有行情库写锁）。

        记录行写入并 fsync 成功即为提交点；索引追加失败可从记录重建。
        """
        if not isinstance(record, IngestBatchRecord):
            raise ValueError(f"record 必须是 IngestBatchRecord：{record!r}")
        # 重新校验内容摘要与无复权证据，防止构造绕过。
        payload = record.to_payload()
        parsed = _payload_to_record(payload, context=f"batch {record.batch_id}")
        if (
            parsed.batch_id != record.batch_id
            or parsed.content_digest != record.content_digest
            or parsed.evidence_digest != record.evidence_digest
        ):
            raise LedgerIntegrityError("批次记录字段与摘要不一致")
        try:
            evidence = validate_evidence(
                BarHistoryEvidence(
                    source=record.source,
                    source_label=record.source_label,
                    adjustment_mode=record.adjustment_mode,
                    evidence_type=record.evidence_type,
                    parameters=record.evidence_parameters,
                )
            )
        except ValueError as exc:
            raise LedgerIntegrityError(str(exc)) from exc
        if evidence["adjustment_mode"] != AdjustmentMode.NONE.value:
            raise LedgerIntegrityError("仅 none 调整模式允许提交到批次账本")

        self.ledger_dir.mkdir(parents=True, exist_ok=True)
        self.repair_tails()
        existing = self._load_index_entries(repair=True)
        if record.batch_id in existing:
            raise LedgerIntegrityError(f"批次 ID 已存在，禁止覆盖：{record.batch_id}")
        month = _month_key(record.recorded_at)
        line = (_canonical_json(payload) + "\n").encode("utf-8")
        record_path = self._record_path(month)
        index_path = self._index_path(month)
        index_size = index_path.stat().st_size if index_path.exists() else None
        # 写前记录偏移；异常时回滚到旧长度，避免半行被当成已提交记录。
        previous_size = record_path.stat().st_size if record_path.exists() else 0
        try:
            with open(record_path, "a+b") as handle:
                handle.seek(previous_size)
                handle.write(line)
                handle.flush()
                os.fsync(handle.fileno())
        except Exception:
            try:
                with open(record_path, "r+b") as handle:
                    handle.truncate(previous_size)
                    handle.flush()
                    os.fsync(handle.fileno())
            except OSError:
                pass
            raise
        _fsync_directory(self.ledger_dir)

        # 提交点已过：索引更新失败不向上抛错，查询时可按记录重建。
        try:
            # 若在提交点与索引追加之间发生过重建，按记录重建，避免重复追加。
            if (
                index_size is None
                or not index_path.exists()
                or index_path.stat().st_size != index_size
                or record_path.stat().st_size != previous_size + len(line)
            ):
                self.rebuild_index()
            else:
                index_line = (
                    _canonical_json(
                        {
                            "index_version": LEDGER_INDEX_VERSION,
                            "batch_id": record.batch_id,
                            "segment": record_path.name,
                            "offset": previous_size,
                            "length": len(line),
                            "content_digest": record.content_digest,
                            "evidence_digest": record.evidence_digest,
                        }
                    )
                    + "\n"
                ).encode("utf-8")
                with open(index_path, "ab") as handle:
                    handle.write(index_line)
                    handle.flush()
                    os.fsync(handle.fileno())
                _fsync_directory(self.ledger_dir)
        except Exception:  # noqa: BLE001 - 索引可重建，不能把已提交记录误报为失败
            logger.warning("批次索引追加失败，尝试重建索引：%s", record.batch_id)
            try:
                self.rebuild_index()
            except Exception:  # noqa: BLE001
                logger.exception("批次索引重建失败，后续查询时将重试")
        return parsed


# ---------------------------------------------------------------------- pending transactions


@dataclass(frozen=True, slots=True)
class PendingTarget:
    target: str
    temp: str
    existed_before: bool
    backup: str | None


@dataclass(frozen=True, slots=True)
class PendingTransaction:
    batch: IngestBatchRecord
    targets: tuple[PendingTarget, ...]
    transaction_version: int = _PENDING_VERSION


def _txn_dir(market_root: Path) -> Path:
    return Path(market_root) / "_meta" / INGEST_TXN_DIRNAME


def _pending_path(market_root: Path) -> Path:
    return _txn_dir(market_root) / "pending.json"


def _safe_relative(root: Path, value: str, name: str) -> Path:
    if not isinstance(value, str) or not value:
        raise PendingTransactionError(f"{name} 路径非法：{value!r}")
    path = Path(value)
    if path.is_absolute() or ".." in path.parts:
        raise PendingTransactionError(f"{name} 必须是行情库内相对路径：{value!r}")
    resolved = root / path
    try:
        resolved.resolve().relative_to(root.resolve())
    except ValueError as exc:
        raise PendingTransactionError(f"{name} 超出行情库根目录：{value!r}") from exc
    return resolved


def _relative(root: Path, path: Path) -> str:
    return path.resolve().relative_to(root.resolve()).as_posix()


def write_pending_transaction(
    market_root: str | Path,
    transaction: PendingTransaction,
) -> None:
    """原子写入未决事务日志（调用方持有行情库写锁）。"""
    root = Path(market_root)
    path = _pending_path(root)
    payload = {
        "transaction_version": transaction.transaction_version,
        "batch": transaction.batch.to_payload(),
        "targets": [
            {
                "target": target.target,
                "temp": target.temp,
                "existed_before": target.existed_before,
                "backup": target.backup,
            }
            for target in transaction.targets
        ],
    }
    body = (
        json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n"
    ).encode("utf-8")
    _atomic_write_bytes(path, body)


def read_pending_transaction(market_root: str | Path) -> PendingTransaction | None:
    root = Path(market_root)
    path = _pending_path(root)
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PendingTransactionError(f"未决事务日志损坏：{exc}") from exc
    if not isinstance(raw, dict):
        raise PendingTransactionError("未决事务日志必须是 JSON 对象")
    if raw.get("transaction_version") != _PENDING_VERSION:
        raise PendingTransactionError(
            f"不支持的未决事务版本：{raw.get('transaction_version')!r}"
        )
    batch = _payload_to_record(raw.get("batch"), context="pending.batch")
    raw_targets = raw.get("targets")
    if not isinstance(raw_targets, list) or not raw_targets:
        raise PendingTransactionError("未决事务缺少目标分区清单")
    targets: list[PendingTarget] = []
    for index, item in enumerate(raw_targets):
        if not isinstance(item, dict):
            raise PendingTransactionError(f"pending.targets[{index}] 非法")
        target = item.get("target")
        temp = item.get("temp")
        backup = item.get("backup")
        existed = item.get("existed_before")
        if not isinstance(target, str) or not isinstance(temp, str):
            raise PendingTransactionError(f"pending.targets[{index}] 路径缺失")
        if not isinstance(existed, bool):
            raise PendingTransactionError(f"pending.targets[{index}].existed_before 非法")
        if existed and (not isinstance(backup, str) or not backup):
            raise PendingTransactionError(f"pending.targets[{index}] 缺少旧版本备份")
        if not existed and backup is not None:
            raise PendingTransactionError(f"pending.targets[{index}] 不应有备份")
        _safe_relative(root, target, f"targets[{index}].target")
        _safe_relative(root, temp, f"targets[{index}].temp")
        if backup is not None:
            _safe_relative(root, backup, f"targets[{index}].backup")
        targets.append(
            PendingTarget(
                target=target,
                temp=temp,
                existed_before=existed,
                backup=backup,
            )
        )
    return PendingTransaction(batch=batch, targets=tuple(targets))


def clear_pending_transaction(
    market_root: str | Path, batch_id: str | None = None
) -> None:
    """数据恢复或提交完成后先持久移除 pending，再回收不再需要的备份。"""
    root = Path(market_root)
    txn_dir = _txn_dir(root)
    pending = _pending_path(root)
    if pending.exists() and batch_id is None:
        try:
            current = read_pending_transaction(root)
        except PendingTransactionError:
            current = None
        batch_id = current.batch.batch_id if current is not None else None
    pending.unlink(missing_ok=True)
    if txn_dir.is_dir():
        _fsync_directory(txn_dir)
    backups_dir = txn_dir / "backups"
    if backups_dir.is_dir():
        if batch_id is not None:
            shutil.rmtree(backups_dir / batch_id, ignore_errors=True)
        if backups_dir.is_dir() and not any(backups_dir.iterdir()):
            backups_dir.rmdir()
    if txn_dir.is_dir() and not any(txn_dir.iterdir()):
        with suppress(OSError):
            txn_dir.rmdir()


def backup_existing_file(source: Path, backup: Path) -> None:
    """在替换前保存旧分区字节与 fsync；备份路径必须不存在。"""
    backup.parent.mkdir(parents=True, exist_ok=True)
    if backup.exists():
        backup.unlink()
    with open(source, "rb") as src, open(backup, "wb") as dst:
        while chunk := src.read(1024 * 1024):
            dst.write(chunk)
        dst.flush()
        os.fsync(dst.fileno())
    _fsync_directory(backup.parent)


def recover_pending_transaction(market_root: str | Path) -> str | None:
    """恢复未决跨分区事务；返回 ``None`` / ``rolled_back`` / ``committed_cleanup``。

    已提交（账本存在对应记录）则保留新分区，仅清理备份、临时文件与日志；未提交则恢复
    旧分区（或删除新建分区）、清理临时文件与日志。恢复可重复调用。
    """
    root = Path(market_root)
    txn_dir = _txn_dir(root)
    pending = read_pending_transaction(root)
    if pending is None:
        # 清理崩溃在日志落盘前留下的备份目录/临时文件（无待恢复目标）。
        backups_dir = txn_dir / "backups"
        if backups_dir.is_dir():
            shutil.rmtree(backups_dir, ignore_errors=True)
            with suppress(OSError):
                backups_dir.rmdir()
        if txn_dir.is_dir() and not any(txn_dir.iterdir()):
            with suppress(OSError):
                txn_dir.rmdir()
        return None

    ledger = MarketLedger(root)
    committed = ledger.lookup([pending.batch.batch_id]).get(pending.batch.batch_id)
    if committed is None:
        # 记录已落盘而索引尚未追加时，以记录分段为准判定已提交。
        committed = ledger.scan_committed(pending.batch.batch_id)
    if committed is not None:
        if (
            committed.content_digest != pending.batch.content_digest
            or committed.evidence_digest != pending.batch.evidence_digest
        ):
            raise PendingTransactionError(
                f"未决事务 {pending.batch.batch_id} 与已提交账本记录摘要不一致"
            )
        # 已提交结果必须保留，先清理临时文件再移除 pending。
        for target in pending.targets:
            _safe_relative(root, target.temp, "temp").unlink(missing_ok=True)
        clear_pending_transaction(root, pending.batch.batch_id)
        return "committed_cleanup"

    # 未提交：恢复全部旧版本，撤销所有已发布的新文件。
    # 备份只复制不移动，恢复过程自身可重入（崩溃后下次仍能恢复同一目标）。
    for target in pending.targets:
        target_path = _safe_relative(root, target.target, "target")
        temp_path = _safe_relative(root, target.temp, "temp")
        if target.existed_before:
            assert target.backup is not None
            backup_path = _safe_relative(root, target.backup, "backup")
            if not backup_path.is_file():
                raise PendingTransactionError(
                    f"无法恢复 {target.target}：旧版本备份不存在 {target.backup}"
                )
            target_path.parent.mkdir(parents=True, exist_ok=True)
            restore_tmp = target_path.with_name(target_path.name + ".restore.tmp")
            try:
                with open(backup_path, "rb") as src, open(restore_tmp, "wb") as dst:
                    while chunk := src.read(1024 * 1024):
                        dst.write(chunk)
                    dst.flush()
                    os.fsync(dst.fileno())
                os.replace(restore_tmp, target_path)
            except OSError:
                # 故障注入或平台限制下 os.replace 可能不可用：退而直接覆盖旧字节，
                # 宁可牺牲恢复动作的原子性，也不能让未提交内容继续生效。
                try:
                    shutil.copyfile(backup_path, target_path)
                    with open(target_path, "r+b") as handle:
                        os.fsync(handle.fileno())
                finally:
                    restore_tmp.unlink(missing_ok=True)
        else:
            target_path.unlink(missing_ok=True)
        _fsync_directory(target_path.parent)
        temp_path.unlink(missing_ok=True)
    clear_pending_transaction(root, pending.batch.batch_id)
    return "rolled_back"
