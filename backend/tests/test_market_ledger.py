"""批次账本与归属证据契约测试（issue #68）。

覆盖：无复权证据校验（缺失 / 冲突 / 未知 / 已复权 / 操作者声明）、记录字段与摘要、
按月分段与按 ID 索引查询、跨月查询、索引重建 / 异常尾行修复、篡改与悬挂拒绝、
同价不同来源证据可区分。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from app.domain.enums import Interval
from app.domain.market import (
    AdjustmentEvidenceType,
    AdjustmentMode,
    BarHistoryEvidence,
)
from app.services.market_ledger import (
    IngestAttribution,
    LedgerIntegrityError,
    MarketLedger,
    make_batch_id,
    make_batch_record,
    validate_evidence,
)


def make_evidence(
    *,
    source: str = "TEST",
    source_label: str | None = None,
    mode: AdjustmentMode = AdjustmentMode.NONE,
    evidence_type: AdjustmentEvidenceType = AdjustmentEvidenceType.PROVIDER_PARAMETER,
    parameters: dict[str, Any] | None = None,
) -> BarHistoryEvidence:
    return BarHistoryEvidence(
        source=source,
        source_label=source_label,
        adjustment_mode=mode,
        evidence_type=evidence_type,
        parameters=parameters if parameters is not None else {"adj": None},
    )


def make_record(
    root: Path,
    *,
    batch_id: str | None = None,
    source: str = "TEST",
    source_label: str | None = None,
    mode: AdjustmentMode = AdjustmentMode.NONE,
    evidence_type: AdjustmentEvidenceType = AdjustmentEvidenceType.PROVIDER_PARAMETER,
    parameters: dict[str, Any] | None = None,
    interval: Interval = Interval.DAILY,
    instrument_key: str = "600000.XSHG",
    actual_start: datetime = datetime(2024, 1, 2, 7, 0, tzinfo=UTC),
    actual_end: datetime = datetime(2024, 1, 3, 7, 0, tzinfo=UTC),
    request_start: datetime = datetime(2024, 1, 1, tzinfo=UTC),
    request_end: datetime | None = datetime(2024, 1, 5, tzinfo=UTC),
    input_rows: int = 2,
    written_rows: int = 2,
    recorded_at: datetime | None = None,
    entry_point: str = "test.ledger",
    append: bool = True,
) -> Any:
    evidence = make_evidence(
        source=source,
        source_label=source_label,
        mode=mode,
        evidence_type=evidence_type,
        parameters=parameters,
    )
    record = make_batch_record(
        attribution=IngestAttribution(
            evidence=evidence,
            entry_point=entry_point,
            request_start=request_start,
            request_end=request_end,
        ),
        interval=interval,
        instrument_key=instrument_key,
        actual_start=actual_start,
        actual_end=actual_end,
        input_rows=input_rows,
        written_rows=written_rows,
        recorded_at=recorded_at or datetime(2024, 1, 5, tzinfo=UTC),
        batch_id=batch_id or make_batch_id(),
    )
    if append:
        MarketLedger(root).append_committed(record)
    return record


# ------------------------------------------------------------------ evidence contract


def test_validate_evidence_accepts_provider_and_operator_no_adjustment() -> None:
    provider = validate_evidence(
        make_evidence(
            parameters={"api": "pro_bar", "freq": "D", "adj": None}
        ),
        expected_source="TEST",
    )
    assert provider["adjustment_mode"] == "none"
    assert provider["evidence_type"] == "provider_parameter"
    assert provider["parameters"]["adj"] is None

    operator = validate_evidence(
        make_evidence(
            evidence_type=AdjustmentEvidenceType.OPERATOR_ASSERTION,
            source_label="manual-csv-2024",
            parameters={"declaration": "none"},
        )
    )
    assert operator["evidence_type"] == "operator_assertion"
    assert operator["source_label"] == "manual-csv-2024"
    assert operator["parameters"] == {"declaration": "none"}

    # 字符串形式声明 none / no_adjust 也是显式无复权证明
    assert validate_evidence(
        make_evidence(parameters={"adj": "none"})
    )["parameters"] == {"adj": "none"}
    assert validate_evidence(
        make_evidence(parameters={"dividend_type": "none"})
    )["adjustment_mode"] == "none"


@pytest.mark.parametrize(
    ("evidence", "expected_source", "match"),
    [
        (None, None, "BarHistoryEvidence"),
        (make_evidence(source="OTHER"), "TEST", "不一致"),
        (make_evidence(mode=AdjustmentMode.ADJUSTED), None, "已复权"),
        (make_evidence(mode=AdjustmentMode.UNKNOWN), None, "未知"),
        (make_evidence(mode=AdjustmentMode.MIXED), None, "mixed"),
        (
            make_evidence(evidence_type=AdjustmentEvidenceType.UNKNOWN),
            None,
            "证据类型未知",
        ),
        (make_evidence(parameters={}), None, "缺少实际无复权参数"),
        (make_evidence(parameters={"api": "pro_bar"}), None, "缺少实际无复权参数"),
        (make_evidence(parameters={"adj": "qfq"}), None, "不表示无复权"),
        (
            make_evidence(parameters={"adj": None, "dividend_type": "qfq"}),
            None,
            "冲突",
        ),
        (
            make_evidence(
                evidence_type=AdjustmentEvidenceType.OPERATOR_ASSERTION,
                source_label=None,
                parameters={"declaration": "none"},
            ),
            None,
            "来源标签",
        ),
        (
            make_evidence(
                evidence_type=AdjustmentEvidenceType.OPERATOR_ASSERTION,
                source_label="manual",
                parameters={"declaration": "qfq"},
            ),
            None,
            "非法或与证据冲突",
        ),
        (
            make_evidence(
                evidence_type=AdjustmentEvidenceType.OPERATOR_ASSERTION,
                source_label="manual",
                parameters={"note": "raw"},
            ),
            None,
            "缺少明确的无复权声明",
        ),
        (make_evidence(parameters={"adj": float("nan")}), None, "有限数值"),
    ],
)
def test_validate_evidence_rejects_missing_conflicting_or_adjusted(
    evidence: object,
    expected_source: str | None,
    match: str,
) -> None:
    with pytest.raises(ValueError, match=match):
        validate_evidence(evidence, expected_source=expected_source)


def test_make_batch_record_requires_nonempty_counted_batch() -> None:
    with pytest.raises(ValueError, match="空批次"):
        make_batch_record(
            attribution=IngestAttribution(
                evidence=make_evidence(),
                entry_point="test",
                request_start=datetime(2024, 1, 1, tzinfo=UTC),
                request_end=None,
            ),
            interval=Interval.DAILY,
            instrument_key="600000.XSHG",
            actual_start=datetime(2024, 1, 2, 7, 0, tzinfo=UTC),
            actual_end=datetime(2024, 1, 2, 7, 0, tzinfo=UTC),
            input_rows=0,
            written_rows=0,
        )
    with pytest.raises(ValueError, match="不能小于"):
        make_batch_record(
            attribution=IngestAttribution(
                evidence=make_evidence(),
                entry_point="test",
                request_start=datetime(2024, 1, 1, tzinfo=UTC),
                request_end=None,
            ),
            interval=Interval.DAILY,
            instrument_key="600000.XSHG",
            actual_start=datetime(2024, 1, 2, 7, 0, tzinfo=UTC),
            actual_end=datetime(2024, 1, 2, 7, 0, tzinfo=UTC),
            input_rows=1,
            written_rows=2,
        )
    with pytest.raises(ValueError, match="周期"):
        make_batch_record(
            attribution=IngestAttribution(
                evidence=make_evidence(),
                entry_point="test",
                request_start=datetime(2024, 1, 1, tzinfo=UTC),
                request_end=None,
            ),
            interval=Interval.HOUR,
            instrument_key="600000.XSHG",
            actual_start=datetime(2024, 1, 2, 7, 0, tzinfo=UTC),
            actual_end=datetime(2024, 1, 2, 7, 0, tzinfo=UTC),
            input_rows=1,
            written_rows=1,
        )


def test_batch_record_fields_digests_and_dedupe_counts(tmp_path: Path) -> None:
    record = make_record(
        tmp_path,
        input_rows=5,
        written_rows=3,
        source="XT",
        parameters={"api": "get_local_data", "period": "1d", "dividend_type": "none"},
        entry_point="cli.test",
        recorded_at=datetime(2024, 2, 1, 1, 2, 3, tzinfo=UTC),
    )
    stored = MarketLedger(tmp_path).lookup([record.batch_id])[record.batch_id]

    assert stored.batch_id.startswith("ib-")
    assert stored.source == "XT"
    assert stored.entry_point == "cli.test"
    assert stored.interval == "d"
    assert stored.instrument_key == "600000.XSHG"
    assert stored.request_start == datetime(2024, 1, 1, tzinfo=UTC)
    assert stored.request_end == datetime(2024, 1, 5, tzinfo=UTC)
    assert stored.actual_start == datetime(2024, 1, 2, 7, 0, tzinfo=UTC)
    assert stored.actual_end == datetime(2024, 1, 3, 7, 0, tzinfo=UTC)
    assert stored.input_rows == 5
    assert stored.written_rows == 3
    assert stored.adjustment_mode is AdjustmentMode.NONE
    assert stored.evidence_type is AdjustmentEvidenceType.PROVIDER_PARAMETER
    assert stored.evidence_parameters["dividend_type"] == "none"
    assert stored.recorded_at == datetime(2024, 2, 1, 1, 2, 3, tzinfo=UTC)
    assert stored.evidence_digest.startswith("sha256:")
    assert stored.content_digest.startswith("sha256:")
    assert stored.to_payload()["request_end"] == "2024-01-05T00:00:00+00:00"


def test_same_prices_different_evidence_get_distinct_digests_and_batches(
    tmp_path: Path,
) -> None:
    same_window = {
        "actual_start": datetime(2024, 1, 2, 7, 0, tzinfo=UTC),
        "actual_end": datetime(2024, 1, 2, 7, 0, tzinfo=UTC),
        "input_rows": 1,
        "written_rows": 1,
    }
    provider = make_record(tmp_path, source="XT", **same_window)
    operator = make_record(
        tmp_path,
        source="CSV",
        source_label="manual-a",
        evidence_type=AdjustmentEvidenceType.OPERATOR_ASSERTION,
        parameters={"declaration": "none"},
        **same_window,
    )
    other_provider = make_record(tmp_path, source="TEST", **same_window)

    assert len({provider.batch_id, operator.batch_id, other_provider.batch_id}) == 3
    assert len(
        {
            provider.evidence_digest,
            operator.evidence_digest,
            other_provider.evidence_digest,
        }
    ) == 3
    assert len(
        {
            provider.content_digest,
            operator.content_digest,
            other_provider.content_digest,
        }
    ) == 3
    found = MarketLedger(tmp_path).lookup(
        [provider.batch_id, operator.batch_id, other_provider.batch_id]
    )
    assert found[provider.batch_id].evidence_type is AdjustmentEvidenceType.PROVIDER_PARAMETER
    assert found[operator.batch_id].evidence_type is AdjustmentEvidenceType.OPERATOR_ASSERTION
    assert found[operator.batch_id].source_label == "manual-a"


# ------------------------------------------------------------------ monthly segments / index


def test_ledger_uses_monthly_segments_and_cross_month_lookup(tmp_path: Path) -> None:
    jan = make_record(
        tmp_path,
        recorded_at=datetime(2024, 1, 31, 23, 59, tzinfo=UTC),
        source="XT",
    )
    feb = make_record(
        tmp_path,
        recorded_at=datetime(2024, 2, 1, 0, 1, tzinfo=UTC),
        source="TEST",
    )
    mar = make_record(
        tmp_path,
        recorded_at=datetime(2024, 3, 15, tzinfo=UTC),
        source="CSV",
        source_label="manual-mar",
        evidence_type=AdjustmentEvidenceType.OPERATOR_ASSERTION,
        parameters={"declaration": "none"},
    )
    ledger_dir = tmp_path / "_meta" / "ingest_ledger"
    names = sorted(path.name for path in ledger_dir.iterdir())
    assert names == [
        "index-2024-01.jsonl",
        "index-2024-02.jsonl",
        "index-2024-03.jsonl",
        "records-2024-01.jsonl",
        "records-2024-02.jsonl",
        "records-2024-03.jsonl",
    ]
    assert len(list(ledger_dir.glob("records-*.jsonl"))) == 3
    ledger = MarketLedger(tmp_path)
    found = ledger.lookup([jan.batch_id, feb.batch_id, mar.batch_id])
    assert set(found) == {jan.batch_id, feb.batch_id, mar.batch_id}
    assert found[mar.batch_id].source_label == "manual-mar"
    assert ledger.iter_records() == [jan, feb, mar]


def test_duplicate_batch_id_is_rejected_and_existing_record_immutable(
    tmp_path: Path,
) -> None:
    record = make_record(tmp_path, source="XT")
    ledger = MarketLedger(tmp_path)
    before = (tmp_path / "_meta" / "ingest_ledger" / "records-2024-01.jsonl").read_bytes()

    with pytest.raises(LedgerIntegrityError, match="已存在"):
        ledger.append_committed(record)
    assert (
        tmp_path / "_meta" / "ingest_ledger" / "records-2024-01.jsonl"
    ).read_bytes() == before
    # 不同批次 ID 但其余内容相同可追加；证据摘要仍绑定各自批次
    second = make_record(tmp_path, source="XT")
    assert second.batch_id != record.batch_id
    assert second.evidence_digest != record.evidence_digest
    assert len(ledger.lookup([record.batch_id, second.batch_id])) == 2


def test_index_rebuilds_when_deleted_or_truncated(tmp_path: Path) -> None:
    first = make_record(tmp_path, source="XT")
    second = make_record(tmp_path, source="TEST")
    ledger = MarketLedger(tmp_path)
    ledger_dir = tmp_path / "_meta" / "ingest_ledger"

    index_path = ledger_dir / "index-2024-01.jsonl"
    index_path.unlink()
    assert set(ledger.lookup([first.batch_id, second.batch_id])) == {
        first.batch_id,
        second.batch_id,
    }
    assert not index_path.exists()
    assert ledger.rebuild_index() == 2

    # 索引尾行截断（异常尾行）→ 自动从记录分段重建完整索引
    index_path.write_bytes(index_path.read_bytes()[:-20])
    assert set(ledger.lookup([first.batch_id, second.batch_id])) == {
        first.batch_id,
        second.batch_id,
    }
    assert not index_path.read_bytes().endswith(b"\n")
    assert ledger.rebuild_index() == 2

    # 索引尾部完整但漏了最后一条（模拟提交点后崩溃）→ 需发现落后并重建
    lines = index_path.read_text(encoding="utf-8").splitlines(keepends=True)
    assert len(lines) == 2
    index_path.write_text(lines[0], encoding="utf-8")
    assert ledger.lookup([second.batch_id])[second.batch_id] == second

    # 显式重建索引返回记录总数
    assert ledger.rebuild_index() == 2


def test_record_tail_fragment_is_ignored_and_repaired_on_append(tmp_path: Path) -> None:
    first = make_record(tmp_path, source="XT")
    ledger = MarketLedger(tmp_path)
    record_path = tmp_path / "_meta" / "ingest_ledger" / "records-2024-01.jsonl"
    with open(record_path, "ab") as handle:
        handle.write(b'{"batch_id": "partial-uncommitted"')

    # 已提交记录仍可按索引查到（异常尾行不参与）
    assert ledger.lookup([first.batch_id])[first.batch_id] == first
    assert ledger.repair_tails() == [record_path]
    assert record_path.read_bytes().endswith(b"\n")
    assert ledger.iter_records() == [first]

    # 下一次追加前也会自动修复尾行
    with open(record_path, "ab") as handle:
        handle.write(b'{"batch_id": "again-partial"')
    second = make_record(tmp_path, source="TEST")
    assert ledger.lookup([first.batch_id, second.batch_id])[second.batch_id] == second
    assert ledger.iter_records() == [first, second]


def test_tampered_record_or_index_is_rejected(tmp_path: Path) -> None:
    record = make_record(tmp_path, source="XT")
    ledger = MarketLedger(tmp_path)
    ledger_dir = tmp_path / "_meta" / "ingest_ledger"
    record_path = ledger_dir / "records-2024-01.jsonl"
    index_path = ledger_dir / "index-2024-01.jsonl"

    # 1) 篡改记录字段但不改摘要
    original_record = record_path.read_bytes()
    payload = json.loads(original_record)
    payload["source"] = "CSV"
    record_path.write_text(json.dumps(payload) + "\n", encoding="utf-8")
    with pytest.raises(LedgerIntegrityError, match="证据摘要"):
        ledger.lookup([record.batch_id])
    record_path.write_bytes(original_record)

    # 2) 篡改记录中的 evidence_parameters 但不改摘要
    payload = json.loads(original_record)
    payload["evidence_parameters"] = {"adj": "none"}
    record_path.write_text(json.dumps(payload) + "\n", encoding="utf-8")
    with pytest.raises(LedgerIntegrityError, match="证据摘要"):
        ledger.lookup([record.batch_id])
    record_path.write_bytes(original_record)

    # 3) 篡改索引里的摘要
    original_index = index_path.read_bytes()
    entry = json.loads(original_index)
    entry["content_digest"] = "sha256:" + "0" * 64
    index_path.write_text(json.dumps(entry) + "\n", encoding="utf-8")
    with pytest.raises(LedgerIntegrityError, match="内容摘要"):
        ledger.lookup([record.batch_id])
    index_path.write_bytes(original_index)

    # 4) 篡改非末尾索引偏移导致越界（末尾偏移不一致会被视为索引落后并重建）
    make_record(tmp_path, source="TEST")
    lines = index_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    entry = json.loads(lines[0])
    entry["offset"] = 999999
    lines[0] = json.dumps(entry)
    index_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    with pytest.raises(LedgerIntegrityError, match="越界"):
        ledger.lookup([record.batch_id])


def test_dangling_index_and_missing_record_segment_are_rejected(tmp_path: Path) -> None:
    record = make_record(tmp_path, source="XT")
    ledger = MarketLedger(tmp_path)
    ledger_dir = tmp_path / "_meta" / "ingest_ledger"

    # 索引指向不存在的分段
    (ledger_dir / "records-2024-01.jsonl").unlink()
    with pytest.raises(LedgerIntegrityError, match="没有对应的记录分段"):
        ledger.lookup([record.batch_id])

    # 空索引文件但无记录分段不算损坏？非空孤立索引已拒绝；重建会清掉
    assert ledger.rebuild_index() == 0
    assert not (ledger_dir / "index-2024-01.jsonl").exists()


def test_unknown_batch_id_returns_empty_and_is_not_committed(tmp_path: Path) -> None:
    ledger = MarketLedger(tmp_path)
    missing = "ib-" + "0" * 32
    assert ledger.lookup([missing]) == {}
    assert ledger.has_committed(missing) is False
    assert ledger.scan_committed(missing) is None


def test_multi_symbol_batches_lookup_returns_only_requested(tmp_path: Path) -> None:
    records = [
        make_record(
            tmp_path,
            source=f"SRC{index % 2}",
            instrument_key=f"60000{index}.XSHG",
            actual_start=datetime(2024, 1, 2, 7, 0, tzinfo=UTC),
            actual_end=datetime(2024, 1, 2, 7, 0, tzinfo=UTC),
        )
        for index in range(12)
    ]
    ledger = MarketLedger(tmp_path)
    selected_ids = [records[index].batch_id for index in (0, 5, 11)]
    found = ledger.lookup(selected_ids)
    assert [found[batch_id] for batch_id in selected_ids] == [
        records[index] for index in (0, 5, 11)
    ]
    assert len(ledger.iter_records()) == 12
