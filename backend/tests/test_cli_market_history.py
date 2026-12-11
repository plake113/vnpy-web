"""历史行情 CLI 测试：参数解析与 CSV 端到端导入（内存库）。"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cli.market_history import build_parser, run_import_csv
from app.crud.market_data import count_bars
from app.domain.enums import Interval

TZ = ZoneInfo("Asia/Shanghai")

BAR_CSV = """datetime,symbol,exchange,open,high,low,close,volume,interval
2026-11-17 09:30:00,rb2410,SHFE,3500,3501,3499,3500.5,10,1m
2026-11-17 09:31:00,rb2410,SHFE,3500.5,3502,3500,3501,8,1m
"""


def test_parser_requires_file_for_import() -> None:
    parser = build_parser()

    with pytest.raises(SystemExit):
        parser.parse_args(["import-csv"])


def test_parser_rejects_tick_interval_for_sync() -> None:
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
                "SHFE",
                "--interval",
                "tick",
                "--start",
                "2026-11-01",
            ]
        )


async def test_import_csv_writes_rows(
    tmp_path: Path,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    path = tmp_path / "bars.csv"
    path.write_text(BAR_CSV, encoding="utf-8")
    args = build_parser().parse_args(
        [
            "import-csv",
            "--file",
            str(path),
            "--symbol",
            "rb2410",
            "--exchange",
            "SHFE",
            "--interval",
            "1m",
        ]
    )

    code = await run_import_csv(args, session_factory=session_factory)

    assert code == 0
    async with session_factory() as session:
        stored = await count_bars(
            session,
            "rb2410.SHFE",
            Interval.MINUTE,
            datetime(2026, 11, 17, tzinfo=TZ),
            datetime(2026, 11, 18, tzinfo=TZ),
        )

    assert stored == 2


async def test_import_csv_unknown_exchange_exits(
    tmp_path: Path,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    path = tmp_path / "bars.csv"
    path.write_text(BAR_CSV, encoding="utf-8")
    args = build_parser().parse_args(
        [
            "import-csv",
            "--file",
            str(path),
            "--symbol",
            "rb2410",
            "--exchange",
            "NOT_A_MARKET",
            "--interval",
            "1m",
        ]
    )

    with pytest.raises(SystemExit):
        await run_import_csv(args, session_factory=session_factory)
