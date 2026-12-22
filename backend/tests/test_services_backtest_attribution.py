"""候选日线批次归属校验、快照、结果包与只读兼容测试（issue #68）。

覆盖：

- 回测在调用策略或发布结果前拒绝 NULL / 未知 / 已复权 / 缺列 / 悬挂 / 未提交 /
  账本损坏 / 标的、周期、实际时间范围不匹配的候选日线，错误信息带标的、日期范围与
  具体原因，且不执行策略、不产生结果目录；
- 跨来源但全部合格的批次（provider 参数与操作者声明）可以通过，快照与 manifest
  校验块来自同一次读取和通过校验的运行上下文，发布时不重新扫描账本；
- 参考日历 ``000300.XSHG`` 仅作时间轴时不需要归属，作为候选标的时照常校验其价格
  归属；
- 相同 OHLCVA 但不同批次 ID / 证据来源会改变快照标识；
- 结果包 v2 必须带完整 validation 块；只读查看同时兼容 v1/v2，拒绝包内版本混杂。
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from app.cli import backtest as cli
from app.domain.enums import Interval
from app.domain.market import (
    AdjustmentEvidenceType,
    AdjustmentMode,
    BarHistoryEvidence,
)
from app.domain.strategy import Action, Observation
from app.services.backtest import (
    ARTIFACT_FILENAMES,
    DAILY_FILENAME,
    EXECUTION_FILENAME,
    FORMULA_VERSION,
    MANIFEST_FILENAME,
    METRICS_FILENAME,
    POSITION_FILENAME,
    RESULT_SCHEMA_VERSION,
    TRADE_FILENAME,
    InstrumentMetadata,
    InstrumentSpecPreset,
    RunInput,
    RunResult,
    build_result_package,
    publish_result_package,
    run_daily_backtest,
)
from app.services.backtest.attribution import ATTRIBUTION_VALIDATION_RULE_VERSION
from app.services.backtest.view import (
    SUPPORTED_RESULT_SCHEMA_VERSIONS,
    load_result_view,
)
from app.services.market_ledger import (
    IngestAttribution,
    IngestBatchRecord,
    MarketLedger,
    PendingTarget,
    PendingTransaction,
    make_batch_id,
    make_batch_record,
    read_pending_transaction,
    write_pending_transaction,
)
from app.services.market_store import MarketStore
from tests.market_seed import (
    DAILY_COLUMNS,
    _write,
    write_daily,
    write_daily_attributed,
)

CANDIDATE_KEY = "600000.XSHG"
REFERENCE_KEY = "000300.XSHG"
START_DATE = date(2024, 1, 2)
END_DATE = date(2024, 1, 5)
DATE_RANGE_TEXT = "2024-01-02..2024-01-05"

CANDIDATE_PRICES: dict[int, tuple[float, float, float, float]] = {
    2: (11.0, 11.5, 10.8, 11.2),
    3: (11.2, 11.8, 11.1, 11.4),
    4: (11.4, 12.0, 11.3, 11.8),
    5: (11.8, 12.2, 11.6, 12.0),
}

XT_PARAMETERS: dict[str, object] = {
    "api": "get_local_data",
    "period": "1d",
    "dividend_type": "none",
    "fill_data": False,
}
TUSHARE_PARAMETERS: dict[str, object] = {
    "api": "pro_bar",
    "freq": "D",
    "adj": None,
}
CSV_PARAMETERS: dict[str, object] = {"declaration": "none"}


def close_naive(day: int) -> datetime:
    return datetime(2024, 1, day, 7, 0)


def close_utc(day: int) -> datetime:
    return datetime(2024, 1, day, 7, 0, tzinfo=UTC)


def daily_row(
    mic: str,
    symbol: str,
    moment: datetime,
    *,
    open_price: float = 10.05,
    high_price: float = 10.25,
    low_price: float = 9.95,
    close_price: float = 10.15,
    volume: int = 300,
    amount: float = 3045.75,
    bar_count: int = 3,
) -> tuple[Any, ...]:
    return (
        mic,
        symbol,
        moment,
        open_price,
        high_price,
        low_price,
        close_price,
        volume,
        amount,
        bar_count,
    )


def reference_rows(days: tuple[int, ...] = (2, 3, 4, 5)) -> list[tuple[Any, ...]]:
    return [daily_row("XSHG", "000300", close_naive(day)) for day in days]


def candidate_rows(days: tuple[int, ...] = (2, 3, 4, 5)) -> list[tuple[Any, ...]]:
    rows: list[tuple[Any, ...]] = []
    for day in days:
        open_price, high_price, low_price, close_price = CANDIDATE_PRICES[day]
        rows.append(
            daily_row(
                "XSHG",
                "600000",
                close_naive(day),
                open_price=open_price,
                high_price=high_price,
                low_price=low_price,
                close_price=close_price,
                volume=500,
                amount=close_price * 500,
            )
        )
    return rows


class PassivePolicy:
    def __init__(self) -> None:
        self.observations: list[Observation] = []

    def __call__(self, observation: Observation) -> Action:
        self.observations.append(observation)
        return Action()


class _OverrideLedger(MarketLedger):
    """在读取真实账本后替换指定批次记录，用于构造已复权 / 未知证据场景。"""

    def __init__(self, market_root: Path, overrides: dict[str, IngestBatchRecord]) -> None:
        super().__init__(market_root)
        self._overrides = dict(overrides)

    def lookup(self, batch_ids: Any) -> dict[str, IngestBatchRecord]:
        records = super().lookup(batch_ids)
        for batch_id, overridden in self._overrides.items():
            if batch_id in records:
                records[batch_id] = overridden
        return records


def make_run_input(policy: object, **overrides: object) -> RunInput:
    values: dict[str, object] = {
        "instrument_key": CANDIDATE_KEY,
        "start_date": START_DATE,
        "end_date": END_DATE,
        "initial_capital": Decimal("100000"),
        "lookback_bars": 3,
        "risk_free_rate_annual": Decimal("0.015"),
        "spec_preset": InstrumentSpecPreset(
            price_tick=None,
            min_trade_unit=100,
            slippage=Decimal("0.001"),
            fee_per_unit=Decimal("0.0003"),
        ),
        "policy": policy,
        "strategy_id": "passive",
        "strategy_version": "1.0.0",
        "metadata": InstrumentMetadata(
            tick_size=Decimal("0.01"),
            lot_size=None,
        ),
    }
    values.update(overrides)
    return RunInput(**values)  # type: ignore[arg-type]


def _read_ids(store: MarketStore) -> dict[tuple[str, datetime], str | None]:
    start = datetime(2024, 1, 1, tzinfo=UTC)
    end = datetime(2024, 1, 6, tzinfo=UTC)
    ids: dict[tuple[str, datetime], str | None] = {}
    for key in (REFERENCE_KEY, CANDIDATE_KEY):
        for item in store.bars_with_attribution(key, Interval.DAILY, start, end):
            ids[(key, item.bar.datetime)] = item.ingest_batch_id
    return ids


def _seed_valid(
    root: Path,
    *,
    source: str = "TEST",
    parameters: dict[str, object] | None = None,
) -> dict[tuple[str, datetime], str | None]:
    rows = [*reference_rows(), *candidate_rows()]
    write_daily_attributed(
        root,
        rows,
        source=source,
        parameters=parameters,
    )
    store = MarketStore(root)
    try:
        return _read_ids(store)
    finally:
        store.close()


def _rows_with_ids(
    ids: dict[tuple[str, datetime], str | None],
    *,
    reference_days: tuple[int, ...] = (2, 3, 4, 5),
    candidate_days: tuple[int, ...] = (2, 3, 4, 5),
    overrides: dict[tuple[str, int], str | None] | None = None,
) -> list[tuple[Any, ...]]:
    result: list[tuple[Any, ...]] = []
    override_map = overrides or {}
    for day in reference_days:
        row = daily_row("XSHG", "000300", close_naive(day))
        key = (REFERENCE_KEY, close_utc(day))
        batch_id = override_map.get((REFERENCE_KEY, day), ids.get(key))
        result.append((*row, batch_id))
    for day in candidate_days:
        row = next(row for row in candidate_rows((day,)))
        key = (CANDIDATE_KEY, close_utc(day))
        batch_id = override_map.get((CANDIDATE_KEY, day), ids.get(key))
        result.append((*row, batch_id))
    return result


def _make_record(
    *,
    interval: Interval = Interval.DAILY,
    instrument_key: str = CANDIDATE_KEY,
    actual_start: datetime,
    actual_end: datetime,
    source: str = "TEST",
    evidence_type: AdjustmentEvidenceType = (AdjustmentEvidenceType.PROVIDER_PARAMETER),
    parameters: dict[str, object] | None = None,
    source_label: str | None = None,
    batch_id: str | None = None,
    input_rows: int = 4,
    written_rows: int = 4,
) -> IngestBatchRecord:
    evidence = BarHistoryEvidence(
        source=source,
        adjustment_mode=AdjustmentMode.NONE,
        evidence_type=evidence_type,
        parameters=({"adj": None} if parameters is None else parameters),
        source_label=source_label,
    )
    attribution = IngestAttribution(
        evidence=evidence,
        entry_point="tests.backtest_attribution",
        request_start=actual_start,
        request_end=actual_end + timedelta(days=1),
    )
    return make_batch_record(
        attribution=attribution,
        interval=interval,
        instrument_key=instrument_key,
        actual_start=actual_start,
        actual_end=actual_end,
        input_rows=input_rows,
        written_rows=written_rows,
        recorded_at=datetime(2024, 1, 5, 8, 0, tzinfo=UTC),
        batch_id=batch_id or make_batch_id(),
    )


def _commit_record(root: Path, record: IngestBatchRecord) -> str:
    MarketLedger(root).append_committed(record)
    return record.batch_id


def _seed_cross_source(root: Path) -> dict[str, str]:
    """参考日历行无归属（NULL）；候选日线来自 XT / TuShare / CSV 三个合格批次。"""
    ledger = MarketLedger(root)
    xt = _make_record(
        actual_start=close_utc(2),
        actual_end=close_utc(3),
        source="XT",
        parameters=XT_PARAMETERS,
        input_rows=2,
        written_rows=2,
    )
    tushare = _make_record(
        actual_start=close_utc(4),
        actual_end=close_utc(4),
        source="TUSHARE",
        parameters=TUSHARE_PARAMETERS,
        input_rows=1,
        written_rows=1,
    )
    csv = _make_record(
        actual_start=close_utc(5),
        actual_end=close_utc(5),
        source="CSV",
        evidence_type=AdjustmentEvidenceType.OPERATOR_ASSERTION,
        parameters=CSV_PARAMETERS,
        source_label="pilot.csv",
        input_rows=1,
        written_rows=1,
    )
    for record in (xt, tushare, csv):
        ledger.append_committed(record)
    ids: dict[tuple[str, datetime], str | None] = {
        (REFERENCE_KEY, close_utc(day)): None for day in (2, 3, 4, 5)
    }
    ids[(CANDIDATE_KEY, close_utc(2))] = xt.batch_id
    ids[(CANDIDATE_KEY, close_utc(3))] = xt.batch_id
    ids[(CANDIDATE_KEY, close_utc(4))] = tushare.batch_id
    ids[(CANDIDATE_KEY, close_utc(5))] = csv.batch_id
    write_daily(root, _rows_with_ids(ids))
    return {
        "XT": xt.batch_id,
        "TUSHARE": tushare.batch_id,
        "CSV": csv.batch_id,
    }


def _assert_rejected(
    store: MarketStore,
    tmp_path: Path,
    *,
    instrument_key: str,
    reason: str,
) -> None:
    policy = PassivePolicy()
    output_root = tmp_path / "results"
    with pytest.raises(ValueError) as exc_info:
        result = run_daily_backtest(store, make_run_input(policy))
        package = build_result_package(result)
        publish_result_package(package, output_root)
    message = str(exc_info.value)
    assert instrument_key in message
    assert DATE_RANGE_TEXT in message
    assert reason in message
    assert policy.observations == []
    assert not output_root.exists()


# ------------------------------------------------------------------ 拒绝场景


def test_run_rejects_null_attribution_before_policy_and_publication(
    tmp_path: Path,
) -> None:
    root = tmp_path / "market"
    write_daily(root, [*reference_rows(), *candidate_rows()])
    store = MarketStore(root)
    try:
        _assert_rejected(
            store,
            tmp_path,
            instrument_key=CANDIDATE_KEY,
            reason="缺少 ingest_batch_id",
        )
    finally:
        store.close()


def test_run_rejects_single_unknown_row_among_attributed_rows(
    tmp_path: Path,
) -> None:
    root = tmp_path / "market"
    ids = _seed_valid(root)
    # 仅第 3 天候选行改成 NULL，其余行都有有效归属。
    write_daily(root, _rows_with_ids(ids, overrides={(CANDIDATE_KEY, 3): None}))
    store = MarketStore(root)
    try:
        _assert_rejected(
            store,
            tmp_path,
            instrument_key=CANDIDATE_KEY,
            reason="缺少 ingest_batch_id",
        )
    finally:
        store.close()


@pytest.mark.parametrize(
    ("adjustment_mode", "evidence_type", "reason"),
    [
        (AdjustmentMode.ADJUSTED, AdjustmentEvidenceType.PROVIDER_PARAMETER, "仅接受 none"),
        (AdjustmentMode.UNKNOWN, AdjustmentEvidenceType.PROVIDER_PARAMETER, "仅接受 none"),
        (AdjustmentMode.NONE, AdjustmentEvidenceType.UNKNOWN, "证据无效"),
    ],
)
def test_run_rejects_adjusted_or_unknown_evidence_before_policy(
    tmp_path: Path,
    adjustment_mode: AdjustmentMode,
    evidence_type: AdjustmentEvidenceType,
    reason: str,
) -> None:
    root = tmp_path / "market"
    ids = _seed_valid(root)
    candidate_batch_id = ids[(CANDIDATE_KEY, close_utc(2))]
    assert candidate_batch_id is not None
    store = MarketStore(root)
    try:
        record = store.ledger.lookup([candidate_batch_id])[candidate_batch_id]
        overridden = replace(
            record,
            adjustment_mode=adjustment_mode,
            evidence_type=evidence_type,
        )
        store._ledger = _OverrideLedger(  # type: ignore[assignment]
            root, {candidate_batch_id: overridden}
        )
        _assert_rejected(
            store,
            tmp_path,
            instrument_key=CANDIDATE_KEY,
            reason=reason,
        )
    finally:
        store.close()


def test_run_rejects_missing_attribution_column(tmp_path: Path) -> None:
    root = tmp_path / "market"
    dest = root / "d" / "ts_major" / "data.parquet"
    _write(
        dest,
        DAILY_COLUMNS[:10],
        [*reference_rows(), *candidate_rows()],
        order="ts, symbol",
    )
    store = MarketStore(root)
    try:
        _assert_rejected(
            store,
            tmp_path,
            instrument_key=REFERENCE_KEY,
            reason="缺少 ingest_batch_id 列",
        )
    finally:
        store.close()


def test_run_rejects_dangling_batch_reference(tmp_path: Path) -> None:
    root = tmp_path / "market"
    ids = _seed_valid(root)
    write_daily(
        root,
        _rows_with_ids(
            ids,
            overrides={(CANDIDATE_KEY, 2): "ib-dangling-not-in-ledger"},
        ),
    )
    store = MarketStore(root)
    try:
        _assert_rejected(
            store,
            tmp_path,
            instrument_key=CANDIDATE_KEY,
            reason="不存在（未提交批次或悬挂引用）",
        )
    finally:
        store.close()


def test_run_rejects_uncommitted_pending_batch(tmp_path: Path) -> None:
    root = tmp_path / "market"
    ids = _seed_valid(root)
    pending_record = _make_record(
        actual_start=close_utc(2),
        actual_end=close_utc(5),
        batch_id="ib-pending-not-committed",
    )
    store = MarketStore(root)
    try:
        write_daily(
            root,
            _rows_with_ids(
                ids,
                overrides={(CANDIDATE_KEY, day): pending_record.batch_id for day in (2, 3, 4, 5)},
            ),
        )
        write_pending_transaction(
            root,
            PendingTransaction(
                batch=pending_record,
                targets=(
                    PendingTarget(
                        target="d/pending-target.parquet",
                        temp="d/pending-target.parquet.tmp",
                        existed_before=False,
                        backup=None,
                    ),
                ),
            ),
        )
        assert read_pending_transaction(root) is not None
        _assert_rejected(
            store,
            tmp_path,
            instrument_key=CANDIDATE_KEY,
            reason="不存在（未提交批次或悬挂引用）",
        )
        # 校验为只读，不得偷偷修改或清理未决事务。
        assert read_pending_transaction(root) is not None
    finally:
        store.close()


def test_run_rejects_tampered_ledger_record(tmp_path: Path) -> None:
    root = tmp_path / "market"
    _seed_valid(root)
    record_path = next((root / "_meta" / "ingest_ledger").glob("records-*.jsonl"))
    original = record_path.read_bytes()
    assert b"TEST" in original
    # 等长替换来源字段，保持索引偏移有效但内容摘要不再匹配。
    record_path.write_bytes(original.replace(b"TEST", b"EVIL"))
    store = MarketStore(root)
    try:
        _assert_rejected(
            store,
            tmp_path,
            instrument_key=CANDIDATE_KEY,
            reason="账本完整性校验失败",
        )
    finally:
        store.close()


def test_run_rejects_instrument_mismatch(tmp_path: Path) -> None:
    root = tmp_path / "market"
    ids = _seed_valid(root)
    reference_batch_id = ids[(REFERENCE_KEY, close_utc(2))]
    assert reference_batch_id is not None
    write_daily(
        root,
        _rows_with_ids(
            ids,
            overrides={(CANDIDATE_KEY, day): reference_batch_id for day in (2, 3, 4, 5)},
        ),
    )
    store = MarketStore(root)
    try:
        _assert_rejected(
            store,
            tmp_path,
            instrument_key=CANDIDATE_KEY,
            reason="不匹配",
        )
    finally:
        store.close()


def test_run_rejects_interval_mismatch(tmp_path: Path) -> None:
    root = tmp_path / "market"
    ids = _seed_valid(root)
    minute_record = _make_record(
        interval=Interval.MINUTE,
        actual_start=close_utc(2),
        actual_end=close_utc(5),
        input_rows=4,
        written_rows=4,
    )
    _commit_record(root, minute_record)
    write_daily(
        root,
        _rows_with_ids(
            ids,
            overrides={(CANDIDATE_KEY, day): minute_record.batch_id for day in (2, 3, 4, 5)},
        ),
    )
    store = MarketStore(root)
    try:
        _assert_rejected(
            store,
            tmp_path,
            instrument_key=CANDIDATE_KEY,
            reason="候选日线只接受 d",
        )
    finally:
        store.close()


def test_run_rejects_bar_outside_batch_actual_range(tmp_path: Path) -> None:
    root = tmp_path / "market"
    write_daily_attributed(
        root,
        [*reference_rows(), *candidate_rows((2, 3, 4))],
    )
    store = MarketStore(root)
    try:
        ids = _read_ids(store)
    finally:
        store.close()
    candidate_batch_id = ids[(CANDIDATE_KEY, close_utc(2))]
    assert candidate_batch_id is not None
    write_daily(
        root,
        _rows_with_ids(
            ids,
            candidate_days=(2, 3, 4, 5),
            overrides={(CANDIDATE_KEY, 5): candidate_batch_id},
        ),
    )
    store = MarketStore(root)
    try:
        _assert_rejected(
            store,
            tmp_path,
            instrument_key=CANDIDATE_KEY,
            reason="时间超出批次",
        )
    finally:
        store.close()


# ------------------------------------------------------------------ 合格与参考日历


def test_cross_source_qualified_batches_pass_and_snapshot_lists_all(
    tmp_path: Path,
) -> None:
    root = tmp_path / "market"
    batch_ids = _seed_cross_source(root)
    store = MarketStore(root)
    try:
        policy = PassivePolicy()
        result = run_daily_backtest(store, make_run_input(policy))
    finally:
        store.close()

    assert len(policy.observations) == 3
    assert len(result.snapshots) == result.context.session_count == 4
    validation = result.context.attribution_validation
    assert validation is not None
    assert validation.rule_version == ATTRIBUTION_VALIDATION_RULE_VERSION == "1"
    assert validation.checked_rows == 4
    assert {batch.batch_id for batch in validation.batches} == set(batch_ids.values())
    by_source = {batch.source: batch for batch in validation.batches}
    assert by_source["XT"].checked_rows == 2
    assert by_source["TUSHARE"].checked_rows == 1
    assert by_source["CSV"].checked_rows == 1
    assert by_source["CSV"].evidence_type == "operator_assertion"
    assert by_source["CSV"].source_label == "pilot.csv"
    assert {item.instrument_key for item in result.context.bar_attribution} == {CANDIDATE_KEY}
    # 参考日历仅用于时间轴，不作为消费行出现在归属或批次列表里。
    assert all(batch.instrument_key == CANDIDATE_KEY for batch in validation.batches)


def test_reference_calendar_as_candidate_still_requires_attribution(
    tmp_path: Path,
) -> None:
    root = tmp_path / "market"
    # 参考日历行全部 NULL：作为其他标的的日历可通过，作为候选时必须拒绝。
    write_daily(root, reference_rows())
    store = MarketStore(root)
    try:
        run_input = replace(
            make_run_input(PassivePolicy()),
            instrument_key=REFERENCE_KEY,
        )
        with pytest.raises(ValueError) as exc_info:
            run_daily_backtest(store, run_input)
        message = str(exc_info.value)
        assert REFERENCE_KEY in message
        assert DATE_RANGE_TEXT in message
        assert "缺少 ingest_batch_id" in message
    finally:
        store.close()


# ------------------------------------------------------------------ 快照与结果包


@pytest.mark.parametrize(
    ("source_a", "params_a", "source_b", "params_b"),
    [
        ("TEST", None, "TEST", None),
        ("XT", XT_PARAMETERS, "TUSHARE", TUSHARE_PARAMETERS),
    ],
)
def test_same_ohlcva_different_batch_attribution_changes_snapshot(
    tmp_path: Path,
    source_a: str,
    params_a: dict[str, object] | None,
    source_b: str,
    params_b: dict[str, object] | None,
) -> None:
    roots = [tmp_path / "market-a", tmp_path / "market-b"]
    _seed_valid(roots[0], source=source_a, parameters=params_a)
    _seed_valid(roots[1], source=source_b, parameters=params_b)
    snapshot_ids: list[str] = []
    for root in roots:
        store = MarketStore(root)
        try:
            result = run_daily_backtest(store, make_run_input(PassivePolicy()))
        finally:
            store.close()
        snapshot_ids.append(result.context.data_snapshot_id)
    assert snapshot_ids[0] != snapshot_ids[1]


def test_package_v2_validation_block_comes_from_run_context_without_rescan(
    tmp_path: Path,
) -> None:
    root = tmp_path / "market"
    _seed_cross_source(root)
    store = MarketStore(root)
    try:
        result = run_daily_backtest(store, make_run_input(PassivePolicy()))
    finally:
        store.close()

    # 发布前破坏账本：结果包仍应只使用已通过校验的运行上下文，不重新扫描。
    record_path = next((root / "_meta" / "ingest_ledger").glob("records-*.jsonl"))
    record_path.write_bytes(record_path.read_bytes().replace(b"XT", b"XX", 1))
    package = build_result_package(
        result,
        run_id="run-attribution-v2",
        created_at=datetime(2024, 1, 5, 9, 0, tzinfo=UTC),
    )
    manifest = json.loads(package.files[MANIFEST_FILENAME])
    assert manifest["schema_version"] == RESULT_SCHEMA_VERSION == 3
    assert manifest["formula_version"] == FORMULA_VERSION == "1"
    assert manifest["price_adjustment"] == {
        "mode": "none",
        "description": "无复权",
    }
    validation = manifest["validation"]
    assert validation["rule_version"] == "1"
    assert validation["checked_rows"] == 4
    assert validation["sources"] == ["CSV", "TUSHARE", "XT"]
    assert validation["evidence_types"] == [
        "operator_assertion",
        "provider_parameter",
    ]
    assert len(validation["batches"]) == 3
    assert sum(batch["checked_rows"] for batch in validation["batches"]) == 4
    expected_context = result.context.attribution_validation
    assert expected_context is not None
    assert validation == expected_context.to_payload()
    for batch in validation["batches"]:
        for key in (
            "batch_id",
            "instrument_key",
            "interval",
            "source",
            "evidence_type",
            "adjustment_mode",
            "evidence_parameters",
            "evidence_digest",
            "content_digest",
            "entry_point",
            "request_start",
            "actual_start",
            "actual_end",
            "input_rows",
            "written_rows",
            "checked_rows",
        ):
            assert key in batch
        assert batch["instrument_key"] == CANDIDATE_KEY
        assert batch["interval"] == "d"
        assert batch["adjustment_mode"] == "none"
    # 发布并只读查看：v2 校验块可见，文件字节不变。
    directory = publish_result_package(package, tmp_path / "results")
    before = {name: (directory / name).read_bytes() for name in ARTIFACT_FILENAMES}
    view = load_result_view(directory)
    assert view.manifest["schema_version"] == 3
    assert view.manifest["validation"] == validation
    assert {name: (directory / name).read_bytes() for name in ARTIFACT_FILENAMES} == before


def test_package_requires_context_validation_and_matching_row_count(
    tmp_path: Path,
) -> None:
    root = tmp_path / "market"
    _seed_valid(root)
    store = MarketStore(root)
    try:
        result = run_daily_backtest(store, make_run_input(PassivePolicy()))
    finally:
        store.close()

    missing = RunResult(
        context=replace(result.context, attribution_validation=None),
        backtest_result=result.backtest_result,
    )
    with pytest.raises(ValueError, match="缺少候选日线归属校验结果"):
        build_result_package(missing)

    validation = result.context.attribution_validation
    assert validation is not None
    mismatched = RunResult(
        context=replace(
            result.context,
            attribution_validation=replace(validation, checked_rows=validation.checked_rows - 1),
        ),
        backtest_result=result.backtest_result,
    )
    with pytest.raises(ValueError, match="校验行数与归属行数不一致"):
        build_result_package(mismatched)


# ------------------------------------------------------------------ 只读查看兼容


def _write_directory(directory: Path, files: dict[str, str]) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    for name in ARTIFACT_FILENAMES:
        (directory / name).write_text(files[name], encoding="utf-8")
    return directory


def _build_v3_directory(tmp_path: Path) -> Path:
    root = tmp_path / "market"
    _seed_valid(root)
    store = MarketStore(root)
    try:
        result = run_daily_backtest(store, make_run_input(PassivePolicy()))
    finally:
        store.close()
    package = build_result_package(
        result,
        run_id="run-view-v3",
        created_at=datetime(2024, 1, 5, 9, 0, tzinfo=UTC),
    )
    return _write_directory(tmp_path / "package-v3", dict(package.files))


def _downgrade_to_v2(files: dict[str, str]) -> dict[str, str]:
    manifest = json.loads(files[MANIFEST_FILENAME])
    manifest["schema_version"] = 2
    strategy = manifest.get("strategy")
    if isinstance(strategy, dict):
        strategy.pop("parameters", None)
    for ref in manifest["artifacts"].values():
        ref["schema_version"] = 2
    metrics = json.loads(files[METRICS_FILENAME])
    metrics["schema_version"] = 2
    result: dict[str, str] = {
        MANIFEST_FILENAME: json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2)
        + "\n",
        METRICS_FILENAME: json.dumps(metrics, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
    }
    for name in (
        DAILY_FILENAME,
        POSITION_FILENAME,
        EXECUTION_FILENAME,
        TRADE_FILENAME,
    ):
        records = [json.loads(line) for line in files[name].splitlines() if line.strip()]
        for record in records:
            record["schema_version"] = 2
        result[name] = "".join(
            json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n" for record in records
        )
    return result


def _build_v2_directory(tmp_path: Path) -> Path:
    v3 = _build_v3_directory(tmp_path)
    files = _downgrade_to_v2(
        {name: (v3 / name).read_text(encoding="utf-8") for name in ARTIFACT_FILENAMES}
    )
    return _write_directory(tmp_path / "package-v2", files)


def _downgrade_to_v1(files: dict[str, str]) -> dict[str, str]:
    manifest = json.loads(files[MANIFEST_FILENAME])
    manifest["schema_version"] = 1
    manifest.pop("validation", None)
    strategy = manifest.get("strategy")
    if isinstance(strategy, dict):
        strategy.pop("parameters", None)
    for ref in manifest["artifacts"].values():
        ref["schema_version"] = 1
    metrics = json.loads(files[METRICS_FILENAME])
    metrics["schema_version"] = 1
    result: dict[str, str] = {
        MANIFEST_FILENAME: json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2)
        + "\n",
        METRICS_FILENAME: json.dumps(metrics, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
    }
    for name in (
        DAILY_FILENAME,
        POSITION_FILENAME,
        EXECUTION_FILENAME,
        TRADE_FILENAME,
    ):
        records = [json.loads(line) for line in files[name].splitlines() if line.strip()]
        for record in records:
            record["schema_version"] = 1
        result[name] = "".join(
            json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n" for record in records
        )
    return result


def _rewrite_json(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )


def test_view_accepts_v1_v2_and_v3_without_modifying_files(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert SUPPORTED_RESULT_SCHEMA_VERSIONS == (1, 2, 3)
    v3 = _build_v3_directory(tmp_path)
    v3_files = {name: (v3 / name).read_bytes() for name in ARTIFACT_FILENAMES}
    v2_files = _downgrade_to_v2(
        {name: (v3 / name).read_text(encoding="utf-8") for name in ARTIFACT_FILENAMES}
    )
    v2 = _write_directory(tmp_path / "package-v2", v2_files)
    v2_before = {name: (v2 / name).read_bytes() for name in ARTIFACT_FILENAMES}
    v1_files = _downgrade_to_v1(v2_files)
    v1 = _write_directory(tmp_path / "package-v1", v1_files)
    v1_before = {name: (v1 / name).read_bytes() for name in ARTIFACT_FILENAMES}

    view_v1 = load_result_view(v1)
    view_v2 = load_result_view(v2)
    view_v3 = load_result_view(v3)

    assert view_v1.manifest["schema_version"] == 1
    assert "validation" not in view_v1.manifest
    assert "parameters" not in view_v1.manifest["strategy"]
    assert view_v2.manifest["schema_version"] == 2
    assert "validation" in view_v2.manifest
    assert "parameters" not in view_v2.manifest["strategy"]
    assert view_v3.manifest["schema_version"] == 3
    assert view_v3.manifest["strategy"]["parameters"] == {}
    assert {name: (v1 / name).read_bytes() for name in ARTIFACT_FILENAMES} == v1_before
    assert {name: (v2 / name).read_bytes() for name in ARTIFACT_FILENAMES} == v2_before
    assert {name: (v3 / name).read_bytes() for name in ARTIFACT_FILENAMES} == v3_files
    # 旧包不重写，CLI show 仍可只读展示；参数栏如实标注未记录。
    for old in (v1, v2):
        before = {name: (old / name).read_bytes() for name in ARTIFACT_FILENAMES}
        assert cli.main(["show", str(old)]) == 0
        output = capsys.readouterr().out
        assert "策略参数：当时未记录" in output
        assert {name: (old / name).read_bytes() for name in ARTIFACT_FILENAMES} == before
    assert cli.main(["show", str(v3)]) == 0
    assert "策略参数：无专属参数（空集合）" in capsys.readouterr().out


def test_view_rejects_mixed_intra_package_versions(tmp_path: Path) -> None:
    v2 = _build_v2_directory(tmp_path)
    files = {name: (v2 / name).read_text(encoding="utf-8") for name in ARTIFACT_FILENAMES}

    mixed_daily = tmp_path / "mixed-daily"
    mixed_files = dict(files)
    record = json.loads(mixed_files[DAILY_FILENAME].splitlines()[0])
    record["schema_version"] = 1
    mixed_files[DAILY_FILENAME] = json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n"
    _write_directory(mixed_daily, mixed_files)
    with pytest.raises(ValueError, match="不一致"):
        load_result_view(mixed_daily)

    mixed_ref = tmp_path / "mixed-ref"
    manifest = json.loads(files[MANIFEST_FILENAME])
    manifest["artifacts"][DAILY_FILENAME]["schema_version"] = 1
    mixed_ref_files = dict(files)
    mixed_ref_files[MANIFEST_FILENAME] = (
        json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    )
    _write_directory(mixed_ref, mixed_ref_files)
    with pytest.raises(ValueError, match="不一致"):
        load_result_view(mixed_ref)

    mixed_v1 = tmp_path / "mixed-v1"
    v1_files = _downgrade_to_v1(files)
    records = [json.loads(line) for line in v1_files[DAILY_FILENAME].splitlines() if line.strip()]
    records[0]["schema_version"] = 2
    v1_files[DAILY_FILENAME] = json.dumps(records[0], ensure_ascii=False, sort_keys=True) + "\n"
    _write_directory(mixed_v1, v1_files)
    with pytest.raises(ValueError, match="不一致"):
        load_result_view(mixed_v1)


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda manifest: manifest.pop("validation"), "validation"),
        (
            lambda manifest: manifest["validation"].pop("rule_version"),
            "rule_version",
        ),
        (
            lambda manifest: manifest["validation"].pop("checked_rows"),
            "checked_rows",
        ),
        (
            lambda manifest: manifest["validation"].update({"batches": {}}),
            "batches",
        ),
        (
            lambda manifest: manifest["validation"]["batches"][0].pop("evidence_type"),
            "evidence_type",
        ),
    ],
)
def test_view_rejects_v2_missing_validation_fields(
    tmp_path: Path,
    mutate: Any,
    message: str,
) -> None:
    v2 = _build_v2_directory(tmp_path)
    files = {name: (v2 / name).read_text(encoding="utf-8") for name in ARTIFACT_FILENAMES}
    manifest = json.loads(files[MANIFEST_FILENAME])
    mutate(manifest)
    files[MANIFEST_FILENAME] = (
        json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    )
    directory = _write_directory(tmp_path / "broken", files)
    before = {name: (directory / name).read_bytes() for name in ARTIFACT_FILENAMES}
    with pytest.raises(ValueError, match=message):
        load_result_view(directory)
    assert {name: (directory / name).read_bytes() for name in ARTIFACT_FILENAMES} == before


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (
            lambda manifest: manifest["strategy"].pop("parameters"),
            "缺少必需字段 'parameters'",
        ),
        (
            lambda manifest: manifest["strategy"].update({"parameters": []}),
            "parameters 必须是对象",
        ),
        (
            lambda manifest: manifest["strategy"]["parameters"].update({"x": True}),
            "不能是布尔值",
        ),
        (
            lambda manifest: manifest["strategy"]["parameters"].update({"x": 1.5}),
            "整数或规范十进制字符串",
        ),
        (
            lambda manifest: manifest["strategy"]["parameters"].update({"x": "1.50"}),
            "不是规范十进制字符串",
        ),
        (
            lambda manifest: manifest["strategy"]["parameters"].update({"x": "NaN"}),
            "整数或规范十进制字符串",
        ),
        (
            lambda manifest: manifest["strategy"]["parameters"].update({"  ": 1}),
            "非空字符串",
        ),
        (
            lambda manifest: manifest["strategy"]["parameters"].update({" x": 1}),
            "首尾空白",
        ),
    ],
)
def test_view_rejects_v3_with_invalid_strategy_parameters(
    tmp_path: Path,
    mutate: Any,
    message: str,
) -> None:
    v3 = _build_v3_directory(tmp_path)
    files = {name: (v3 / name).read_text(encoding="utf-8") for name in ARTIFACT_FILENAMES}
    manifest = json.loads(files[MANIFEST_FILENAME])
    mutate(manifest)
    files[MANIFEST_FILENAME] = (
        json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    )
    directory = _write_directory(tmp_path / "invalid-params", files)
    with pytest.raises(ValueError, match=message):
        load_result_view(directory)


def test_view_accepts_v3_non_empty_parameters_and_rejects_mixed_v2_v3(
    tmp_path: Path,
) -> None:
    # v3 中整数与规范十进制字符串被接受。
    root = tmp_path / "market"
    _seed_valid(root)
    store = MarketStore(root)
    try:
        result = run_daily_backtest(
            store,
            make_run_input(
                PassivePolicy(),
                strategy_parameters={"window": 20, "ratio": Decimal("0.015")},
            ),
        )
    finally:
        store.close()
    package = build_result_package(
        result,
        run_id="run-view-v3-params",
        created_at=datetime(2024, 1, 5, 9, 0, tzinfo=UTC),
    )
    directory = _write_directory(tmp_path / "package-v3-params", dict(package.files))
    view = load_result_view(directory)
    assert view.manifest["schema_version"] == 3
    assert view.manifest["strategy"]["parameters"] == {
        "ratio": "0.015",
        "window": 20,
    }
    assert cli.main(["show", str(directory)]) == 0
    # CLI 输出顺序按参数名稳定排序。

    files = {name: (directory / name).read_text(encoding="utf-8") for name in ARTIFACT_FILENAMES}
    mixed = dict(files)
    manifest = json.loads(mixed[MANIFEST_FILENAME])
    manifest["artifacts"][DAILY_FILENAME]["schema_version"] = 2
    mixed[MANIFEST_FILENAME] = (
        json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    )
    mixed_dir = _write_directory(tmp_path / "mixed-v2-v3", mixed)
    with pytest.raises(ValueError, match="不一致"):
        load_result_view(mixed_dir)

    mixed_record = dict(files)
    record = json.loads(mixed_record[DAILY_FILENAME].splitlines()[0])
    record["schema_version"] = 2
    mixed_record[DAILY_FILENAME] = (
        json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n"
    )
    mixed_record_dir = _write_directory(tmp_path / "mixed-v3-record", mixed_record)
    with pytest.raises(ValueError, match="不一致"):
        load_result_view(mixed_record_dir)
