"""行情导入命令行（增量）：把数据源的数据写进 PostgreSQL 的 ``bars`` / ``ticks``。

为什么先用 CLI 而不是 HTTP：历史回填是长任务，当前没有任务队列；
CLI 可以配合系统计划任务（cron / 计划任务）运行，失败可重跑（入库幂等），
也不需要为长任务在 API 进程里自造任务表。

用法::

    # 本地 CSV（零依赖）
    python -m app.cli.market_history import-csv --file data/rb2410_1m.csv \\
        --symbol rb2410 --exchange SHFE --interval 1m

    # TuShare（需要 TUSHARE_TOKEN）
    python -m app.cli.market_history sync --source tushare \\
        --symbols rb2410 --exchange SHFE --interval 1m \\
        --start 2025-01-01 --end 2025-02-01

    # 迅投研（XT_USERNAME=client 或 XT_USERNAME/XT_PASSWORD）
    python -m app.cli.market_history sync --source xt \\
        --symbols rb2410 --exchange SHFE --interval 1m --start 2025-01-01

``sync`` 默认按已入库的最后一条 K 线增量续跑；``--no-resume`` 强制从 ``--start`` 重拉。
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from app.core.config import get_settings
from app.core.database import SessionLocal, dispose_engine
from app.core.exceptions import AppException
from app.domain.enums import Exchange, Interval
from app.domain.market import HistoryRequest
from app.integrations.datafeed import DataFeed
from app.integrations.datafeeds import CsvDataFeed, TushareDataFeed, XtDataFeed
from app.integrations.datafeeds.common import ensure_aware, parse_datetime
from app.services.history.ingest import HistoryIngestService, SyncReport

__all__ = ["build_parser", "main", "run_import_csv", "run_sync"]

SessionFactory = Callable[[], Any]

_INTERVAL_CHOICES = [interval.value for interval in Interval if interval is not Interval.TICK]


def build_parser() -> argparse.ArgumentParser:
    """构造命令行解析器（独立函数便于测试参数）。"""
    parser = argparse.ArgumentParser(
        prog="python -m app.cli.market_history",
        description="行情增量导入：CSV / TuShare / 迅投研（1m 全历史走 export_parquet.py）",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    import_csv = subparsers.add_parser("import-csv", help="从本地 CSV 导入")
    import_csv.add_argument("--file", required=True, help="CSV 文件路径")
    import_csv.add_argument("--symbol", required=True, help="合约代码，例如 rb2410")
    import_csv.add_argument("--exchange", required=True, help="交易所代码，例如 SHFE")
    import_csv.add_argument(
        "--interval",
        default=Interval.MINUTE.value,
        choices=_INTERVAL_CHOICES,
        help="K 线周期；--kind tick 时忽略",
    )
    import_csv.add_argument(
        "--kind",
        default="bar",
        choices=["bar", "tick"],
        help="导入类型，默认 bar",
    )
    import_csv.add_argument("--timezone", default=None, help="CSV 时间列时区，默认取配置")
    import_csv.add_argument("--start", default=None, help="起始时间（含），可省略")
    import_csv.add_argument("--end", default=None, help="结束时间（含），可省略")

    sync = subparsers.add_parser("sync", help="从网络数据源同步 K 线")
    sync.add_argument("--source", required=True, choices=["tushare", "xt"], help="数据源")
    sync.add_argument("--symbols", required=True, help="逗号分隔的合约代码")
    sync.add_argument("--exchange", required=True, help="交易所代码，例如 SHFE")
    sync.add_argument(
        "--interval",
        default=Interval.MINUTE.value,
        choices=_INTERVAL_CHOICES,
        help="K 线周期",
    )
    sync.add_argument("--start", required=True, help="起始时间（含）")
    sync.add_argument("--end", default=None, help="结束时间（含），默认现在")
    sync.add_argument(
        "--no-resume",
        action="store_true",
        help="不按已入库水位续跑，强制从 --start 重拉",
    )

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI 入口；返回进程退出码。"""
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    return asyncio.run(_run(args))


async def _run(args: argparse.Namespace) -> int:
    """在同一个事件循环里执行命令并释放连接池。"""
    try:
        return await _dispatch(args)
    except AppException as exc:
        # 配置错误 / 依赖缺失等可预期失败：给可读提示，不打印 traceback
        print(f"失败（{exc.code}）：{exc.message}", file=sys.stderr)
        return 2
    finally:
        await dispose_engine()


async def _dispatch(args: argparse.Namespace) -> int:
    if args.command == "import-csv":
        return await run_import_csv(args)
    if args.command == "sync":
        return await run_sync(args)
    raise SystemExit(f"未知子命令：{args.command}")


# ---------------------------------------------------------------------------- import-csv


async def run_import_csv(
    args: argparse.Namespace,
    *,
    session_factory: SessionFactory | None = None,
) -> int:
    """执行 CSV 导入并打印摘要。"""
    settings = get_settings()
    timezone = args.timezone or settings.datafeed_timezone
    tz = ZoneInfo(timezone)

    exchange = _parse_exchange(args.exchange)
    interval = None if args.kind == "tick" else Interval(args.interval)

    datafeed = CsvDataFeed(args.file, timezone=timezone)
    await datafeed.init()

    request = HistoryRequest(
        symbol=args.symbol.strip(),
        exchange=exchange,
        start=_parse_moment(args.start, tz) if args.start else _epoch(tz),
        end=_parse_moment(args.end, tz) if args.end else datetime.now(tz),
        interval=interval,
    )

    async with _session(session_factory) as session:
        service = HistoryIngestService(session)
        if args.kind == "tick":
            result = await service.ingest_ticks(datafeed, request)
        else:
            result = await service.ingest_bars(datafeed, request)

    print(
        f"导入完成：{result.instrument_key} "
        f"{result.interval.value if result.interval else 'tick'} "
        f"{result.fetched} 条（重复已忽略）"
    )
    return 0


# ---------------------------------------------------------------------------- sync


async def run_sync(
    args: argparse.Namespace,
    *,
    session_factory: SessionFactory | None = None,
) -> int:
    """执行多合约同步并打印摘要；有失败合约时返回 1。"""
    settings = get_settings()
    tz = ZoneInfo(settings.datafeed_timezone)

    exchange = _parse_exchange(args.exchange)
    interval = Interval(args.interval)
    start = _parse_moment(args.start, tz)
    end = _parse_moment(args.end, tz) if args.end else datetime.now(tz)

    datafeed = _build_datafeed(args.source, settings)
    await datafeed.init()

    requests = [
        HistoryRequest(
            symbol=symbol.strip(),
            exchange=exchange,
            start=start,
            end=end,
            interval=interval,
        )
        for symbol in args.symbols.split(",")
        if symbol.strip()
    ]

    async with _session(session_factory) as session:
        service = HistoryIngestService(session)
        report = await service.sync_bars(datafeed, requests, resume=not args.no_resume)

    _print_report(report)
    return 1 if report.failures else 0


def _print_report(report: SyncReport) -> None:
    print(f"同步完成：{len(report.results)} 个合约，共 {report.total_fetched} 条（重复已忽略）")
    for result in report.results:
        print(
            f"  {result.instrument_key} {result.fetched} 条 "
            f"[{_fmt(result.start)} → {_fmt(result.end)}]"
        )
    for instrument_key, message in report.failures:
        print(f"  失败 {instrument_key}: {message}", file=sys.stderr)


# ---------------------------------------------------------------------------- 工具


def _build_datafeed(source: str, settings: Any) -> DataFeed:
    if source == "tushare":
        return TushareDataFeed(calls_per_minute=settings.tushare_calls_per_minute)
    if source == "xt":
        return XtDataFeed()
    raise SystemExit(f"未知数据源：{source}")


def _session(factory: SessionFactory | None) -> Any:
    return (factory or SessionLocal)()


def _parse_exchange(text: str) -> Exchange:
    try:
        return Exchange(text.strip().upper())
    except ValueError as exc:
        raise SystemExit(f"未知交易所：{text}") from exc


def _parse_moment(text: str, tz: ZoneInfo) -> datetime:
    try:
        return ensure_aware(parse_datetime(text), tz)
    except Exception as exc:  # noqa: BLE001 - CLI 直接给出可读错误
        raise SystemExit(f"无法解析时间：{text}（{exc}）") from exc


def _epoch(tz: ZoneInfo) -> datetime:
    return datetime(1970, 1, 1, tzinfo=tz)


def _fmt(value: datetime | None) -> str:
    return value.isoformat() if value is not None else "-"


if __name__ == "__main__":  # pragma: no cover - 入口
    raise SystemExit(main())

