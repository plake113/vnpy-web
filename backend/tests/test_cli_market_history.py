"""历史行情 CLI 测试：参数解析与 CSV 端到端导入（写进行情库 delta 区）。"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.cli.market_history import build_parser, run_import_csv
from app.core.exceptions import BadRequestError
from app.domain.enums import Interval
from app.services.market_store import MarketStore

BAR_CSV = """datetime,symbol,exchange,open,high,low,close,volume,interval
2026-11-17 09:31:00,rb2410,XSGE,3500,3501,3499,3500.5,10,1m
2026-11-17 09:32:00,rb2410,XSGE,3500.5,3502,3500,3501,8,1m
"""


def import_args(path: Path, exchange: str = "XSGE") -> list[str]:
    return [
        "import-csv",
        "--file",
        str(path),
        "--symbol",
        "rb2410",
        "--exchange",
        exchange,
        "--interval",
        "1m",
        "--source-label",
        "test-csv",
        "--no-adjustment-declaration",
        "none",
    ]


def delta_parts(market_root: Path) -> list[Path]:
    return sorted((market_root / "1m" / "_delta").rglob("*.parquet"))


def test_parser_requires_file_for_import() -> None:
    parser = build_parser()

    with pytest.raises(SystemExit):
        parser.parse_args(["import-csv"])


@pytest.mark.parametrize("interval", ["tick", "1h"])
def test_parser_rejects_unsupported_intervals_for_sync(interval: str) -> None:
    """行情库只有 1m / d；tick 未实现、小时线不在入库链路里。"""
    parser = build_parser()

    with pytest.raises(SystemExit):
        parser.parse_args(
            [
                "sync",
                "--source",
                "tushare",
                "--symbols",
                "rb2410",
                "--exchange",
                "XSGE",
                "--interval",
                interval,
                "--start",
                "2026-11-01",
            ]
        )


def test_parser_requires_csv_source_label_and_no_adjustment_declaration(tmp_path: Path) -> None:
    path = tmp_path / "bars.csv"
    path.write_text(BAR_CSV, encoding="utf-8")
    base = [
        "import-csv",
        "--file",
        str(path),
        "--symbol",
        "rb2410",
        "--exchange",
        "XSGE",
        "--interval",
        "1m",
    ]
    parser = build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(base)
    with pytest.raises(SystemExit):
        parser.parse_args([*base, "--source-label", "x"])
    with pytest.raises(SystemExit):
        parser.parse_args([*base, "--source-label", "x", "--no-adjustment-declaration", "qfq"])


async def test_import_csv_writes_delta(market_root: Path, tmp_path: Path) -> None:
    path = tmp_path / "bars.csv"
    path.write_text(BAR_CSV, encoding="utf-8")
    args = build_parser().parse_args(import_args(path))
    store = MarketStore(market_root)

    try:
        code = await run_import_csv(args, market_store=store)

        assert code == 0
        parts = delta_parts(market_root)
        assert len(parts) == 1
        # CSV 时间按数据源时区（Asia/Shanghai）补时区，落盘按 UTC 日期分区
        assert parts[0].parent.name == "date=2026-11-17"

        # 合并后才在 ts_major 里可见：2 根，按 UTC 存储
        store.merge("2026-11")
        stored = store.bars_with_attribution(
            "rb2410.XSGE",
            Interval.MINUTE,
            datetime(2026, 11, 17, 1, 0, tzinfo=UTC),
            datetime(2026, 11, 17, 2, 0, tzinfo=UTC),
        )
        record = store._ledger.lookup([stored[0].ingest_batch_id])[stored[0].ingest_batch_id]
    finally:
        store.close()

    assert [item.bar.close_price for item in stored] == [3500.5, 3501.0]
    assert len({item.ingest_batch_id for item in stored}) == 1
    assert record.source == "CSV"
    assert record.source_label == "test-csv"
    assert record.entry_point == "cli.market_history.import_csv"
    assert record.adjustment_mode.value == "none"
    assert record.evidence_type.value == "operator_assertion"
    assert record.evidence_parameters["declaration"] == "none"
    # CSV 的 datetime 是收盘时刻：09:31 上海 → 01:31 UTC，不再回退 1 分钟
    assert [item.bar.datetime for item in stored] == [
        datetime(2026, 11, 17, 1, 31, tzinfo=UTC),
        datetime(2026, 11, 17, 1, 32, tzinfo=UTC),
    ]


async def test_import_csv_tick_is_rejected(market_root: Path, tmp_path: Path) -> None:
    """``--kind tick`` 仍在参数层保留，但落盘未实现：服务层明确拒绝。"""
    path = tmp_path / "bars.csv"
    path.write_text(BAR_CSV, encoding="utf-8")
    args = build_parser().parse_args([*import_args(path), "--kind", "tick"])
    store = MarketStore(market_root)

    try:
        with pytest.raises(BadRequestError, match="tick 数据暂未实现"):
            await run_import_csv(args, market_store=store)
    finally:
        store.close()


async def test_import_csv_unknown_exchange_exits(market_root: Path, tmp_path: Path) -> None:
    path = tmp_path / "bars.csv"
    path.write_text(BAR_CSV, encoding="utf-8")
    args = build_parser().parse_args(import_args(path, exchange="NOT_A_MARKET"))
    store = MarketStore(market_root)

    try:
        with pytest.raises(SystemExit):
            await run_import_csv(args, market_store=store)
    finally:
        store.close()
