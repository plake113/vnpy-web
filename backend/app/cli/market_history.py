"""行情导入命令行：把数据源的数据写进行情库（Parquet + DuckDB）的 delta 区。

为什么用 CLI 而不是 HTTP：历史回填是长任务，当前没有任务队列；
CLI 可以配合系统计划任务（cron / 计划任务）运行，失败可重跑（增量按 key 幂等），
也不需要为长任务在 API 进程里自造任务表。

导入只写 ``{market_root}/{1m,d}/_delta/date=YYYY-MM-DD/``，每批带结构化无复权证据与
行级 ``ingest_batch_id``（schema v3）；把 delta 并回 ``ts_major`` 是另一件事
（``python -m app.cli.market_store merge`` / 见 README）。

用法::

    # 本地 CSV（零依赖）；来源标签与无复权声明必须显式提供，无默认值
    python -m app.cli.market_history import-csv --file data/rb2410_1m.csv \\
        --symbol rb2410 --exchange XSGE --interval 1m \\
        --source-label '<operator_source_label>' \\
        --no-adjustment-declaration none

    # TuShare（需要 TUSHARE_TOKEN）
    python -m app.cli.market_history sync --source tushare \\
        --symbols rb2410 --exchange XSGE --interval 1m \\
        --start 2025-01-01 --end 2025-02-01

    # 迅投研（XT_USERNAME=client 或 XT_USERNAME/XT_PASSWORD）
    python -m app.cli.market_history sync --source xt \\
        --symbols rb2410 --exchange XSGE --interval 1m --start 2025-01-01
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from collections.abc import Sequence
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from app.core.config import get_settings
from app.core.exceptions import AppException
from app.domain.enums import Exchange, Interval
from app.domain.market import HistoryRequest
from app.integrations.datafeed import DataFeed
from app.integrations.datafeeds import CsvDataFeed, TushareDataFeed, XtDataFeed
from app.integrations.datafeeds.common import ensure_aware, parse_datetime
from app.services.history.ingest import HistoryIngestService, SyncReport
from app.services.market_store import MarketStore

__all__ = ["build_parser", "main", "run_import_csv", "run_sync"]

#: 行情库只有这两种周期；小时线由 1m 聚合得到，不在入库链路里生成。
_INTERVAL_CHOICES = [Interval.MINUTE.value, Interval.DAILY.value]


def build_parser() -> argparse.ArgumentParser:
    """构造命令行解析器（独立函数便于测试参数）。"""
    parser = argparse.ArgumentParser(
        prog="python -m app.cli.market_history",
        description="行情增量导入：CSV / TuShare / 迅投研 → Parquet 行情库 delta 区",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    import_csv = subparsers.add_parser("import-csv", help="从本地 CSV 导入")
    import_csv.add_argument("--file", required=True, help="CSV 文件路径")
    import_csv.add_argument("--symbol", required=True, help="合约代码，例如 rb2410")
    import_csv.add_argument("--exchange", required=True, help="交易所的 ISO 10383 MIC，例如 XSGE")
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
        help="导入类型，默认 bar（tick 落盘暂未实现，会明确报错）",
    )
    import_csv.add_argument("--timezone", default=None, help="CSV 时间列时区，默认取配置")
    import_csv.add_argument("--start", default=None, help="起始时间（含），可省略")
    import_csv.add_argument("--end", default=None, help="结束时间（含），可省略")
    import_csv.add_argument(
        "--source-label",
        required=True,
        help="操作者提供的 CSV 来源标签（必填，无默认值）",
    )
    import_csv.add_argument(
        "--no-adjustment-declaration",
        required=True,
        choices=["none"],
        help="操作者显式声明这些 K 线不复权（必填，只能是 none）",
    )

    sync = subparsers.add_parser("sync", help="从网络数据源同步 K 线")
    sync.add_argument("--source", required=True, choices=["tushare", "xt"], help="数据源")
    sync.add_argument("--symbols", required=True, help="逗号分隔的合约代码")
    sync.add_argument("--exchange", required=True, help="交易所的 ISO 10383 MIC，例如 XSGE")
    sync.add_argument(
        "--interval",
        default=Interval.MINUTE.value,
        choices=_INTERVAL_CHOICES,
        help="K 线周期（行情库只有 1m / d）",
    )
    sync.add_argument("--start", required=True, help="起始时间（含）")
    sync.add_argument("--end", default=None, help="结束时间（含），默认现在")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI 入口；返回进程退出码。"""
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    return asyncio.run(_run(args))


async def _run(args: argparse.Namespace) -> int:
    try:
        return await _dispatch(args)
    except AppException as exc:
        # 配置错误 / 依赖缺失 / tick 未实现等可预期失败：给可读提示，不打印 traceback
        print(f"失败（{exc.code}）：{exc.message}", file=sys.stderr)
        return 2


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
    market_store: MarketStore | None = None,
) -> int:
    """执行 CSV 导入并打印摘要。"""
    settings = get_settings()
    timezone = args.timezone or settings.datafeed_timezone
    tz = ZoneInfo(timezone)

    exchange = _parse_exchange(args.exchange)
    interval = None if args.kind == "tick" else Interval(args.interval)

    source_label = getattr(args, "source_label", None)
    if not isinstance(source_label, str):
        raise ValueError("CSV 导入必须显式提供 --source-label")
    declaration = getattr(args, "no_adjustment_declaration", None)
    if not isinstance(declaration, str):
        raise ValueError("CSV 导入必须显式提供 --no-adjustment-declaration")
    datafeed = CsvDataFeed(
        args.file,
        timezone=timezone,
        source_label=source_label,
        no_adjustment_declaration=declaration,
    )
    await datafeed.init()

    request = HistoryRequest(
        symbol=args.symbol.strip(),
        exchange=exchange,
        start=_parse_moment(args.start, tz) if args.start else _epoch(tz),
        end=_parse_moment(args.end, tz) if args.end else datetime.now(tz),
        interval=interval,
    )

    service = HistoryIngestService(market_store or _default_store())
    if args.kind == "tick":
        result = await service.ingest_ticks(datafeed, request)
    else:
        result = await service.ingest_bars(
            datafeed,
            request,
            entry_point="cli.market_history.import_csv",
        )

    print(
        f"导入完成：{result.instrument_key} "
        f"{result.interval.value if result.interval else 'tick'} "
        f"{result.fetched} 条（写入 delta；按 (mic, symbol, ts) 增量更新）"
    )
    return 0


# ---------------------------------------------------------------------------- sync


async def run_sync(
    args: argparse.Namespace,
    *,
    market_store: MarketStore | None = None,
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

    service = HistoryIngestService(market_store or _default_store())
    report = await service.sync_bars(datafeed, requests)

    _print_report(report)
    return 1 if report.failures else 0


def _print_report(report: SyncReport) -> None:
    print(f"同步完成：{len(report.results)} 个合约，共 {report.total_fetched} 条（写入 delta）")
    for result in report.results:
        print(
            f"  {result.instrument_key} {result.fetched} 条 "
            f"[{_fmt(result.start)} → {_fmt(result.end)}]"
        )
    for instrument_key, message in report.failures:
        print(f"  失败 {instrument_key}: {message}", file=sys.stderr)


# ---------------------------------------------------------------------------- 工具


def _default_store() -> MarketStore:
    return MarketStore(get_settings().market_root)


def _build_datafeed(source: str, settings: Any) -> DataFeed:
    if source == "tushare":
        return TushareDataFeed(calls_per_minute=settings.tushare_calls_per_minute)
    if source == "xt":
        return XtDataFeed()
    raise SystemExit(f"未知数据源：{source}")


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
