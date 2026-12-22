"""行情库维护 CLI（``app.cli.market_store``）：``merge`` 的参数与 dry-run。

用 ``tests/market_seed.py`` 造一个微型数据集（含 delta），只跑 ``--dry-run``，
不依赖真实 ``D:/data/market``。
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.cli import market_store as cli
from app.domain.enums import Exchange, Interval
from app.domain.market import (
    AdjustmentEvidenceType,
    AdjustmentMode,
    BarData,
    BarHistoryEvidence,
)
from app.services.market_ledger import IngestAttribution
from app.services.market_store import MarketStore
from tests.market_seed import minute_row, write_minute_month, write_month_meta


def _bar(moment: datetime) -> BarData:
    return BarData(
        gateway_name="TEST",
        symbol="600000",
        exchange=Exchange.XSHG,
        datetime=moment,
        interval=Interval.MINUTE,
        volume=100.0,
        turnover=1000.0,
        open_interest=0.0,
        open_price=10.0,
        high_price=10.5,
        low_price=9.5,
        close_price=10.2,
    )


def test_parser_requires_month() -> None:
    parser = cli.build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["merge"])

    args = parser.parse_args(["merge", "--month", "2004-01", "--dry-run"])
    assert args.month == "2004-01"
    assert args.dry_run is True


def test_merge_dry_run_reports_plan(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = tmp_path / "market"
    write_minute_month(
        root,
        "2004-01",
        [minute_row("XSHG", "600000", datetime(2004, 1, 5, 1, 31), 10.0)],
    )
    write_month_meta(
        root,
        "2004-01",
        rows=1,
        first_ts=datetime(2004, 1, 5, 1, 31),
        last_ts=datetime(2004, 1, 5, 1, 31),
    )

    store = MarketStore(root)
    row = _bar(datetime(2004, 1, 6, 1, 31, tzinfo=UTC))
    attribution = IngestAttribution(
        evidence=BarHistoryEvidence(
            source="TEST",
            adjustment_mode=AdjustmentMode.NONE,
            evidence_type=AdjustmentEvidenceType.PROVIDER_PARAMETER,
            parameters={"adj": None},
        ),
        entry_point="test.cli_market_store",
        request_start=datetime(2004, 1, 6, 0, 0, tzinfo=UTC),
        request_end=datetime(2004, 1, 7, 0, 0, tzinfo=UTC),
    )
    try:
        assert store.append_delta(
            [row], interval=Interval.MINUTE, attribution=attribution
        ) == 1
    finally:
        pass

    exit_code = cli.main(["merge", "--month", "2004-01", "--dry-run", "--market-root", str(root)])

    assert exit_code == 0
    output = capsys.readouterr().out
    assert "[dry-run]" in output
    assert "2004-01" in output
