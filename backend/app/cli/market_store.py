"""行情库维护命令：把增量区（``_delta``）并回主存储。

增量写入走 ``MarketStore.append_delta``（按 UTC 日分区、分区内按 ``(mic, symbol, ts)``
增量更新），合并是**按月**的：

- ``--month YYYY-MM``：把 ``1m/_delta/date=YYYY-MM-*/`` 并回
  ``1m/ts_major/year=YYYY/month=MM/data.parquet``；
- ``--month d``：把 ``d/_delta/`` 并回 ``d/ts_major/data.parquet``。

合并用「临时文件 + 原子替换」，中途失败不会破坏原文件；``--dry-run`` 只打印计划。
调度交给系统计划任务（cron / Windows 计划任务），仓库里不引入调度器。

用法::

    cd backend

    python -m app.cli.market_store merge --month 2026-10 --dry-run
    python -m app.cli.market_store merge --month 2026-10
    python -m app.cli.market_store merge --month d
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from app.core.config import get_settings
from app.services.market_store import MarketStore

__all__ = ["build_parser", "main"]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.cli.market_store",
        description="行情库维护：把增量区并回 Parquet 主存储",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    merge = subparsers.add_parser("merge", help="合并增量区到 ts_major（原子替换）")
    merge.add_argument("--month", required=True, help="YYYY-MM，或 d 表示日线")
    merge.add_argument("--dry-run", action="store_true", help="只打印将改动的文件与行数")
    merge.add_argument(
        "--market-root",
        default=None,
        help="行情库根目录（默认取 Settings.market_root，即 D:/data/market）",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    root = Path(args.market_root) if args.market_root else get_settings().market_root

    if not root.is_dir():
        print(f"行情库目录不存在：{root}", file=sys.stderr)
        return 1

    store = MarketStore(root, recover=not args.dry_run)
    try:
        report = store.merge(args.month, dry_run=args.dry_run)
    finally:
        store.close()
    prefix = "[dry-run] " if report.dry_run else ""
    print(
        f"{prefix}合并 {report.month}：delta {report.delta_rows:,} 行"
        f" / {len(report.delta_files)} 个文件 → {report.target}"
    )
    print(f"{prefix}合并后目标文件 {report.merged_rows:,} 行")
    return 0


if __name__ == "__main__":  # pragma: no cover - 入口
    raise SystemExit(main())
