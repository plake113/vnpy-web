"""只读复权核查工具测试（issue #69）。

全部在 ``tmp_path`` 合成临时行情库与结果包，验证：

1. 库存区分逻辑行情与物理副本：主布局、被忽略的遗留 part、派生 ``symbol_year``
   副本、未合并 delta（规范 ``data.parquet`` 优先 / 多 part 生效）与临时文件；
2. delta 分类：新增键、修订、已合并重复、同值不同归属、delta 内重复键与无效键；
3. ``_meta`` 盘点：schema、月份统计与 Parquet footer 行数对比、symbols / layout /
   账本汇总（含坏行与重复批次计数）；v3 归属空/非空行统计；
4. 结果包影响清单：v1 旧包、v2 校验块（账本可核对 / 批次缺失）、临时目录跳过、
   坏 manifest、库存标的与区间交叉；
5. 只读约束：工具执行前后目录文件与字节完全不变；
6. 行情库不可访问时的受限报告、``--metadata-only`` 与 CLI JSON 输出。
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

import duckdb

from scripts.audit_market_adjustment import audit_market_adjustment, main

V3_MINUTE = (
    "mic",
    "symbol",
    "ts",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "amount",
    "ingest_batch_id",
)
V3_DAILY = (
    "mic",
    "symbol",
    "ts",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "amount",
    "bar_count",
    "ingest_batch_id",
)
TYPES = {
    "mic": "VARCHAR",
    "symbol": "VARCHAR",
    "ts": "TIMESTAMP",
    "open": "DOUBLE",
    "high": "DOUBLE",
    "low": "DOUBLE",
    "close": "DOUBLE",
    "volume": "BIGINT",
    "amount": "DOUBLE",
    "bar_count": "INTEGER",
    "ingest_batch_id": "VARCHAR",
}


def _day(day: int, hour: int = 7) -> datetime:
    return datetime(2024, 1, day, hour, 0)


def _minute(hour: int, minute: int) -> datetime:
    return datetime(2024, 1, 2, hour, minute)


def _write_parquet(
    dest: Path,
    columns: tuple[str, ...],
    rows: list[tuple[Any, ...]],
) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    conn = duckdb.connect()
    try:
        definition = ", ".join(f"{name} {TYPES[name]}" for name in columns)
        conn.execute(f"CREATE TEMP TABLE rows_out ({definition})")
        placeholders = ", ".join("?" for _ in columns)
        conn.executemany(
            f"INSERT INTO rows_out ({', '.join(columns)}) VALUES ({placeholders})",
            [list(row) for row in rows],
        )
        conn.execute(
            f"COPY (SELECT * FROM rows_out) TO '{dest.as_posix()}'"
            " (FORMAT PARQUET, COMPRESSION ZSTD)"
        )
    finally:
        conn.close()
    return dest


def _daily_row(
    mic: str,
    symbol: str,
    ts: datetime,
    close: float,
    batch: str | None,
    *,
    volume: int = 1000,
) -> tuple[Any, ...]:
    return (
        mic,
        symbol,
        ts,
        close,
        close + 0.2,
        close - 0.2,
        close,
        volume,
        close * volume,
        240,
        batch,
    )


def _minute_row(
    mic: str,
    symbol: str,
    ts: datetime,
    close: float,
    batch: str | None,
) -> tuple[Any, ...]:
    return (
        mic,
        symbol,
        ts,
        close,
        close,
        close,
        close,
        100,
        close * 100,
        batch,
    )


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _build_market(root: Path) -> None:
    _write_json(
        root / "_meta" / "schema.json",
        {
            "schema_version": 3,
            "generated_at": "2024-02-01T00:00:00Z",
            "columns": {
                "1m": list(V3_MINUTE),
                "d": list(V3_DAILY),
            },
            "attribution": {
                "column": "ingest_batch_id",
                "nullable": True,
                "meaning": "null 为旧行 / 迁移行，未知来源",
                "ledger": "_meta/ingest_ledger",
                "evidence_digest": "evidence_digest",
            },
        },
    )

    # 日线主布局：2 条有归属、1 条旧 NULL。
    _write_parquet(
        root / "d" / "ts_major" / "data.parquet",
        V3_DAILY,
        [
            _daily_row("XSHG", "600000", _day(2), 10.2, "batch-1"),
            _daily_row("XSHG", "600000", _day(3), 10.4, "batch-1"),
            _daily_row("XSHG", "000300", _day(2), 3.05, None, volume=5000),
        ],
    )

    # 日线 delta：规范 data.parquet 生效，同分区遗留 part 被忽略。
    _write_parquet(
        root / "d" / "_delta" / "date=2024-01-04" / "data.parquet",
        V3_DAILY,
        [
            _daily_row("XSHG", "600000", _day(4), 10.7, "batch-2"),
            _daily_row("XSHG", "600000", _day(4), 10.7, "batch-2"),
            _daily_row("XSHG", "600000", _day(3), 10.45, "batch-2"),
            _daily_row("XSHG", "600000", _day(2), 10.2, "batch-2"),
        ],
    )
    _write_parquet(
        root / "d" / "_delta" / "date=2024-01-04" / "part-old.parquet",
        V3_DAILY,
        [_daily_row("XSHG", "600000", _day(5), 99.0, "batch-old")],
    )

    # 分钟主布局：2024-01 两行 + 被忽略 part，2024-03 无 _meta 月份文件。
    _write_parquet(
        root / "1m" / "ts_major" / "year=2024" / "month=01" / "data.parquet",
        V3_MINUTE,
        [
            _minute_row("XSHG", "600000", _minute(1, 30), 10.0, "batch-1"),
            _minute_row("XSHG", "600000", _minute(1, 31), 10.0, None),
        ],
    )
    _write_parquet(
        root / "1m" / "ts_major" / "year=2024" / "month=01" / "part-legacy.parquet",
        V3_MINUTE,
        [_minute_row("XSHG", "600000", _minute(1, 29), 88.0, "batch-old")],
    )
    _write_parquet(
        root / "1m" / "ts_major" / "year=2024" / "month=03" / "data.parquet",
        V3_MINUTE,
        [_minute_row("XSHG", "600000", datetime(2024, 3, 1, 1, 30), 11.0, None)],
    )

    # 分钟 delta：无规范 data.parquet，两个 part 都生效。
    _write_parquet(
        root / "1m" / "_delta" / "date=2024-01-02" / "part-aaa.parquet",
        V3_MINUTE,
        [
            _minute_row("XSHG", "600000", _minute(1, 32), 10.1, "batch-2"),
            _minute_row("XSHG", "600000", _minute(1, 30), 10.0, "batch-2"),
        ],
    )
    _write_parquet(
        root / "1m" / "_delta" / "date=2024-01-02" / "part-bbb.parquet",
        V3_MINUTE,
        [
            _minute_row("XSHG", "600000", _minute(1, 33), 10.2, "batch-2"),
            _minute_row("XSHG", "600000", _minute(1, 31), 10.05, "batch-2"),
        ],
    )

    # 派生 symbol_year 副本：物理存在但不计入逻辑行情。
    _write_parquet(
        root / "1m" / "symbol_year" / "year=2024" / "bucket=60" / "data.parquet",
        V3_MINUTE,
        [
            _minute_row("XSHG", "600000", _minute(1, 30), 10.0, "batch-1"),
            _minute_row("XSHG", "600000", _minute(1, 31), 10.0, None),
        ],
    )

    _write_json(
        root / "_meta" / "month=2024-01.json",
        {
            "month": "2024-01",
            "rows": 2,
            "first_ts": "2024-01-02T01:30:00Z",
            "last_ts": "2024-01-02T01:31:00Z",
            "bytes": 1,
        },
    )
    _write_json(
        root / "_meta" / "month=2024-02.json",
        {
            "month": "2024-02",
            "rows": 99,
            "first_ts": "2024-02-01T01:30:00Z",
            "last_ts": "2024-02-01T01:31:00Z",
            "bytes": 1,
        },
    )
    _write_json(
        root / "_meta" / "symbols.json",
        [
            {
                "mic": "XSHG",
                "symbol": "600000",
                "rows": 3,
                "first_ts": "2024-01-02 01:30:00",
                "last_ts": "2024-03-01 01:30:00",
            },
            {
                "mic": "XSHG",
                "symbol": "000300",
                "rows": 3,
                "first_ts": "2024-01-02 01:30:00",
                "last_ts": "2024-03-01 01:30:00",
            },
        ],
    )
    _write_json(
        root / "_meta" / "symbol_layout.json",
        {
            "state_version": 1,
            "years": {
                "2024": {"status": "valid", "main_version": 1},
                "2023": {"status": "invalid", "main_version": 0},
            },
        },
    )

    ledger_dir = root / "_meta" / "ingest_ledger"
    ledger_dir.mkdir(parents=True, exist_ok=True)
    records = [
        {
            "record_version": 1,
            "batch_id": "batch-1",
            "source": "TUSHARE",
            "source_label": "tushare",
            "entry_point": "api",
            "interval": "d",
            "instrument_key": "600000.XSHG",
            "input_rows": 2,
            "written_rows": 2,
            "adjustment_mode": "none",
            "evidence_type": "provider_parameter",
            "recorded_at": "2024-01-05T00:00:00Z",
        },
        {
            "record_version": 1,
            "batch_id": "batch-2",
            "source": "XT",
            "source_label": "xt",
            "entry_point": "cli",
            "interval": "1m",
            "instrument_key": "600000.XSHG",
            "input_rows": 1,
            "written_rows": 1,
            "adjustment_mode": "none",
            "evidence_type": "operator_declaration",
            "recorded_at": "2024-01-06T00:00:00Z",
        },
    ]
    record_lines = [
        json.dumps(records[0], ensure_ascii=False),
        "not json",
        json.dumps(records[1], ensure_ascii=False),
    ]
    (ledger_dir / "records-2024-01.jsonl").write_text(
        "\n".join(record_lines) + "\n", encoding="utf-8"
    )
    index_lines = [
        json.dumps(
            {
                "index_version": 1,
                "batch_id": "batch-1",
                "segment": "records-2024-01.jsonl",
                "offset": 0,
                "length": 100,
                "content_digest": "c1",
                "evidence_digest": "e1",
            }
        ),
        json.dumps(
            {
                "index_version": 1,
                "batch_id": "batch-2",
                "segment": "records-2024-01.jsonl",
                "offset": 101,
                "length": 100,
                "content_digest": "c2",
                "evidence_digest": "e2",
            }
        ),
    ]
    (ledger_dir / "index-2024-01.jsonl").write_text(
        "\n".join(index_lines) + "\n", encoding="utf-8"
    )


def _manifest(
    *,
    schema_version: int,
    run_id: str,
    instrument_key: str,
    validation: dict[str, Any] | None,
    first_session: str = "2024-01-02T07:00:00Z",
    last_session: str = "2024-01-03T07:00:00Z",
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "schema_version": schema_version,
        "formula_version": "1",
        "run_id": run_id,
        "created_at": "2024-02-01T00:00:00Z",
        "instrument_key": instrument_key,
        "requested_date_range": {
            "start_date": "2024-01-02",
            "end_date": "2024-01-03",
        },
        "actual_sessions": {
            "first_session": first_session,
            "last_session": last_session,
            "session_count": 2,
        },
        "market_data": {"snapshot_id": "snap-1"},
        "price_adjustment": {"mode": "none"},
    }
    if validation is not None:
        payload["validation"] = validation
    return payload


def _build_results(root: Path) -> None:
    _write_json(
        root / "results-ok" / "20240201T000000Z-demo-abc" / "manifest.json",
        _manifest(
            schema_version=2,
            run_id="run-ok",
            instrument_key="600000.XSHG",
            validation={
                "rule_version": "1",
                "checked_rows": 2,
                "sources": ["TUSHARE"],
                "evidence_types": ["provider_parameter"],
                "batches": [{"batch_id": "batch-1", "source": "TUSHARE"}],
            },
        ),
    )
    _write_json(
        root / "results-ok" / "20240201T000001Z-v1-def" / "manifest.json",
        _manifest(
            schema_version=1,
            run_id="run-v1",
            instrument_key="000300.XSHG",
            validation=None,
            first_session="2024-01-02T07:00:00Z",
            last_session="2024-01-02T07:00:00Z",
        ),
    )
    _write_json(
        root / "results-ok" / "20240201T000002Z-missing-ghi" / "manifest.json",
        _manifest(
            schema_version=2,
            run_id="run-missing",
            instrument_key="999999.XSHG",
            validation={
                "rule_version": "1",
                "checked_rows": 1,
                "sources": ["XT"],
                "evidence_types": ["operator_declaration"],
                "batches": [{"batch_id": "batch-unknown", "source": "XT"}],
            },
        ),
    )
    bad_dir = root / "results-ok" / "bad-dir"
    bad_dir.mkdir(parents=True, exist_ok=True)
    (bad_dir / "manifest.json").write_text("{not json", encoding="utf-8")
    _write_json(
        root
        / "results-ok"
        / ".tmp-backtest-result-123"
        / "manifest.json",
        _manifest(
            schema_version=2,
            run_id="run-temp",
            instrument_key="600000.XSHG",
            validation=None,
        ),
    )


def _snapshot(*roots: Path) -> dict[str, bytes]:
    snapshot: dict[str, bytes] = {}
    for root in roots:
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*")):
            if path.is_file():
                snapshot[path.relative_to(root.parent).as_posix()] = path.read_bytes()
    return snapshot


def test_audit_inaccessible_market_and_results(tmp_path: Path, capsys: Any) -> None:
    missing_market = tmp_path / "missing-market"
    missing_results = tmp_path / "missing-results"

    report = audit_market_adjustment(
        missing_market,
        results_roots=[missing_results],
    )
    assert report["market_root"]["accessible"] is False
    assert report["audit"]["writes_performed"] is False
    assert report["schema"]["present"] is False
    assert report["inventory"]["layouts"] == {}
    assert report["provenance"]["status"] == "market_inaccessible"
    assert report["provenance"]["records_locatable_to_source"] is False
    assert report["samples"]["status"] == "not_collected"
    assert report["result_packages"]["packages"] == []
    assert report["result_packages"]["searched_roots"][0]["accessible"] is False

    exit_code = main(
        ["--market-root", str(missing_market), "--results-root", str(missing_results)]
    )
    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["market_root"]["accessible"] is False


def test_audit_inventory_delta_meta_and_read_only(tmp_path: Path) -> None:
    market_root = tmp_path / "market"
    results_root = tmp_path / "results"
    _build_market(market_root)
    _build_results(results_root)
    before = _snapshot(market_root, results_root)

    report = audit_market_adjustment(
        market_root,
        results_roots=[results_root, tmp_path / "absent-results"],
    )

    after = _snapshot(market_root, results_root)
    assert after == before
    assert report["audit"]["writes_performed"] is False
    assert report["audit"]["mode"] == "full"

    assert report["market_root"]["accessible"] is True
    assert report["schema"]["schema_version"] == 3
    assert report["schema"]["attribution"]["column"] == "ingest_batch_id"

    layouts = report["inventory"]["layouts"]
    daily = layouts["d/ts_major"]
    assert daily["files"] == 1
    assert daily["rows"] == 3
    assert daily["distinct_symbols"] == 2
    assert daily["schema_ok"] is True
    assert daily["attribution"] == {
        "has_column": True,
        "all_files_have_column": True,
        "null_rows": 1,
        "non_null_rows": 2,
    }
    assert daily["first_ts"] == "2024-01-02 07:00:00"
    assert daily["last_ts"] == "2024-01-03 07:00:00"
    assert daily["row_count_consistent"] is True

    daily_delta = layouts["d/_delta"]
    assert daily_delta["files"] == 1
    assert daily_delta["rows"] == 4
    assert daily_delta["ignored_legacy_parts"]["files"] == 1
    assert daily_delta["ignored_legacy_parts"]["rows"] == 1
    assert daily_delta["attribution"]["null_rows"] == 0
    assert daily_delta["attribution"]["non_null_rows"] == 4

    minute = layouts["1m/ts_major"]
    assert minute["files"] == 2
    assert minute["rows"] == 3
    assert minute["distinct_symbols"] == 1
    assert minute["ignored_legacy_parts"]["files"] == 1
    assert minute["ignored_legacy_parts"]["rows"] == 1
    assert minute["attribution"]["null_rows"] == 2
    assert minute["attribution"]["non_null_rows"] == 1

    minute_delta = layouts["1m/_delta"]
    assert minute_delta["files"] == 2
    assert minute_delta["rows"] == 4
    assert minute_delta["partition_dirs"] == 1

    derived = layouts["1m/symbol_year"]
    assert derived["role"] == "derived_copy"
    assert derived["rows"] == 2

    logical = report["inventory"]["logical"]
    assert logical["daily"]["status"] == "compared"
    assert logical["daily"]["delta_rows"] == 4
    assert logical["daily"]["delta_valid_rows"] == 4
    assert logical["daily"]["delta_distinct_keys"] == 3
    assert logical["daily"]["delta_duplicate_key_extra_rows"] == 1
    assert logical["daily"]["new_rows"] == 2
    assert logical["daily"]["new_keys"] == 1
    assert logical["daily"]["revised_rows"] == 1
    assert logical["daily"]["already_merged_duplicate_rows"] == 1
    assert logical["daily"]["already_merged_attribution_diff_rows"] == 1
    assert logical["daily"]["logical_rows"] == 4

    assert logical["minute"]["status"] == "compared"
    assert logical["minute"]["delta_rows"] == 4
    assert logical["minute"]["delta_distinct_keys"] == 4
    assert logical["minute"]["new_rows"] == 2
    assert logical["minute"]["new_keys"] == 2
    assert logical["minute"]["revised_rows"] == 1
    assert logical["minute"]["already_merged_duplicate_rows"] == 1
    assert logical["minute"]["already_merged_attribution_diff_rows"] == 1
    assert logical["minute"]["logical_rows"] == 5
    assert logical["logical_rows_total"] == 9

    physical = report["inventory"]["physical_totals"]
    # 生效物理行：日线主 3 + 日线 delta 4 + 分钟主 3 + 分钟 delta 4 + 派生副本 2
    assert physical["active_parquet_files"] == 7
    assert physical["active_rows"] == 16
    assert physical["ignored_legacy_parts_files"] == 2
    assert physical["ignored_legacy_parts_rows"] == 2

    meta = report["meta"]
    assert meta["month_stats"]["files"] == 2
    assert meta["month_stats"]["rows_total"] == 101
    assert meta["symbols_json"]["count"] == 2
    assert meta["symbol_layout"]["valid_years"] == 1
    assert meta["symbol_layout"]["invalid_years"] == 1
    ledger = meta["ingest_ledger"]
    assert ledger["present"] is True
    assert ledger["record_files"] == 1
    assert ledger["index_files"] == 1
    assert ledger["records"] == 2
    assert ledger["malformed_records"] == 1
    assert ledger["index_entries"] == 2
    assert ledger["sources"] == {"TUSHARE": 1, "XT": 1}
    assert ledger["adjustment_modes"] == {"none": 2}
    assert ledger["first_recorded_at"] == "2024-01-05T00:00:00Z"
    assert ledger["last_recorded_at"] == "2024-01-06T00:00:00Z"

    meta_check = report["inventory"]["meta_vs_metadata"]
    assert meta_check["month_files_checked"] == 1
    assert meta_check["mismatch_count"] == 1
    assert meta_check["mismatches"][0]["month"] == "2024-02"
    assert meta_check["mismatches"][0]["actual_rows"] is None
    assert meta_check["months_without_meta"] == 1
    assert meta_check["months_without_meta_samples"] == ["2024-03"]

    provenance = report["provenance"]
    assert provenance["status"] == "ledger_records_present"
    assert provenance["records_locatable_to_source"] is True
    assert provenance["deployment_boundary"]["known"] is False

    packages = report["result_packages"]
    assert packages["searched_roots"][0]["accessible"] is True
    assert packages["searched_roots"][0]["package_count"] == 4
    assert packages["searched_roots"][1]["accessible"] is False
    by_run = {item["run_id"]: item for item in packages["packages"]}
    assert "run-temp" not in by_run
    assert by_run["run-ok"]["assessment"] == "attribution_pipeline_recorded"
    assert by_run["run-ok"]["ledger_check"] == "all_batches_in_ledger_none"
    assert (
        by_run["run-ok"]["inventory_intersection"]
        == "symbol_present_range_overlaps"
    )
    assert by_run["run-v1"]["assessment"] == "legacy_unverified"
    assert by_run["run-v1"]["ledger_check"] == "not_applicable"
    assert by_run["run-missing"]["assessment"] == (
        "attribution_recorded_unverified_ledger"
    )
    assert by_run["run-missing"]["ledger_check"] == "batches_missing_from_ledger"
    assert (
        by_run["run-missing"]["inventory_intersection"]
        == "symbol_absent_in_daily_inventory"
    )
    unreadable = [
        item
        for item in packages["packages"]
        if item["directory"] == "results-ok/bad-dir"
    ]
    assert len(unreadable) == 1
    assert unreadable[0]["readable"] is False
    assert unreadable[0]["assessment"] == "unreadable"
    assert unreadable[0]["inventory_intersection"] == "unknown"


def test_audit_metadata_only_skips_content_scan(tmp_path: Path) -> None:
    market_root = tmp_path / "market"
    _build_market(market_root)

    report = audit_market_adjustment(market_root, metadata_only=True)

    assert report["audit"]["mode"] == "metadata_only"
    daily = report["inventory"]["layouts"]["d/ts_major"]
    assert daily["rows"] == 3
    assert daily["distinct_symbols"] is None
    assert daily["scan_rows"] is None
    assert daily["attribution"]["null_rows"] is None
    minute = report["inventory"]["layouts"]["1m/ts_major"]
    assert minute["distinct_symbols"] == 2
    assert any("symbols.json" in note for note in minute["notes"])
    logical = report["inventory"]["logical"]
    assert logical["daily"]["status"] == "not_run_metadata_only"
    assert logical["minute"]["status"] == "not_run_metadata_only"
    assert logical["logical_rows_total"] is None
    assert report["provenance"]["stock_null_attribution_rows"]["d/ts_major"] is None
    assert report["inventory"]["layouts"]["1m/_delta"]["rows"] == 4
