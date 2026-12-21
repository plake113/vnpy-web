"""回测命令行：真实日线运行入口（issue #50）。

``run`` 子命令用内置冒烟多头策略（仅用于验证链路，不是可盈利策略）调用服务层
完成一次真实日线回测并原子发布六类结果产物：

- 全部影响结果的输入必须显式给出：标的、Asia/Shanghai 起止交易日、初始资金、
  ``lookback``、无风险年化利率（0 也必须显式传入）、最小交易单位、每单位滑点、
  每单位费用与结果根目录；``price_tick`` 可缺省，缺省时从 ``instruments`` 元数据取；
- 参数、规格、非交易日、数据对齐或发布任一步失败都给出清晰错误与非零退出码，
  不留下最终结果目录；
- 成功后打印实际首末区间、初始/期末净值、交易/成交笔数、当前可用指标摘要与
  最终结果目录；计算和指标不在此重复实现。

用法::

    cd backend

    python -m app.cli.backtest run \\
        --instrument-key 600000.XSHG \\
        --start-date 2024-01-02 --end-date 2024-01-18 \\
        --initial-capital 100000 --lookback-bars 15 \\
        --risk-free-rate-annual 0.015 \\
        --min-trade-unit 100 --slippage 0.001 --fee-per-unit 0.0003 \\
        --output-root data/backtest-results
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Mapping, Sequence
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import get_settings
from app.core.exceptions import AppException
from app.domain.smoke_strategy import (
    SMOKE_LONG_STRATEGY_ID,
    SMOKE_LONG_STRATEGY_VERSION,
    SmokeLongStrategy,
)
from app.services.backtest import (
    DAILY_FILENAME,
    EXECUTION_FILENAME,
    MANIFEST_FILENAME,
    METRICS_FILENAME,
    TRADE_FILENAME,
    InstrumentMetadata,
    InstrumentSpecPreset,
    RunInput,
    assemble_instrument_spec,
    build_result_package,
    load_instrument_metadata,
    publish_result_package,
    run_daily_backtest,
)
from app.services.market_store import MarketStore

__all__ = ["build_parser", "main", "run_backtest_command"]

#: 执行事件账本中会形成真实成交的事件类型（开仓、策略平仓、保护性止损）。
_FILL_KINDS = frozenset({"open", "close", "stop_loss"})


def _parse_decimal(text: str) -> Decimal:
    stripped = text.strip()
    if not stripped:
        raise argparse.ArgumentTypeError("不能为空")
    try:
        value = Decimal(stripped)
    except InvalidOperation as exc:
        raise argparse.ArgumentTypeError(f"不是合法十进制数：{text!r}") from exc
    if not value.is_finite():
        raise argparse.ArgumentTypeError(f"必须是有限数值：{text!r}")
    return value


def _parse_positive_int(text: str) -> int:
    stripped = text.strip()
    try:
        value = int(stripped)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"不是整数：{text!r}") from exc
    if value <= 0:
        raise argparse.ArgumentTypeError(f"必须是正整数：{text!r}")
    return value


def _parse_date(text: str) -> date:
    try:
        return date.fromisoformat(text.strip())
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"不是 YYYY-MM-DD 日期：{text!r}"
        ) from exc


def _parse_path(text: str) -> Path:
    stripped = text.strip()
    if not stripped:
        raise argparse.ArgumentTypeError("路径不能为空")
    return Path(stripped)


def build_parser() -> argparse.ArgumentParser:
    """构造命令行解析器（独立函数便于测试参数）。"""
    parser = argparse.ArgumentParser(
        prog="python -m app.cli.backtest",
        description="回测命令行：真实日线运行与结果查看",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    run = subparsers.add_parser(
        "run",
        help="使用内置冒烟策略运行一条真实日线回测并原子发布结果包",
    )
    run.add_argument(
        "--instrument-key",
        required=True,
        help="跨交易所合约键，例如 600000.XSHG",
    )
    run.add_argument(
        "--start-date",
        required=True,
        type=_parse_date,
        help="起始交易日（Asia/Shanghai，含端点，YYYY-MM-DD）",
    )
    run.add_argument(
        "--end-date",
        required=True,
        type=_parse_date,
        help="结束交易日（Asia/Shanghai，含端点，YYYY-MM-DD）",
    )
    run.add_argument(
        "--initial-capital",
        required=True,
        type=_parse_decimal,
        help="正数初始资金",
    )
    run.add_argument(
        "--lookback-bars",
        required=True,
        type=_parse_positive_int,
        help="正整数回看窗口长度",
    )
    run.add_argument(
        "--risk-free-rate-annual",
        required=True,
        type=_parse_decimal,
        help="显式年化无风险利率（小数形式；0 必须显式给出）",
    )
    run.add_argument(
        "--min-trade-unit",
        required=True,
        type=_parse_positive_int,
        help="显式最小交易单位",
    )
    run.add_argument(
        "--slippage",
        required=True,
        type=_parse_decimal,
        help="显式每单位滑点",
    )
    run.add_argument(
        "--fee-per-unit",
        required=True,
        type=_parse_decimal,
        help="显式每单位费用",
    )
    run.add_argument(
        "--price-tick",
        default=None,
        type=_parse_decimal,
        help="价格最小变动；缺省时从 instruments 元数据读取",
    )
    run.add_argument(
        "--output-root",
        required=True,
        type=_parse_path,
        help="结果根目录（每次运行在其中原子发布唯一新目录）",
    )
    run.add_argument(
        "--market-root",
        default=None,
        type=_parse_path,
        help="行情库根目录（默认取 Settings.market_root）",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI 入口；返回进程退出码。"""
    args = build_parser().parse_args(argv)
    return asyncio.run(_run(args))


async def _run(args: argparse.Namespace) -> int:
    try:
        if args.command == "run":
            return await run_backtest_command(args)
        raise SystemExit(f"未知子命令：{args.command}")
    except (AppException, SQLAlchemyError, ValueError, OSError) as exc:
        # 参数之外的校验 / 数据 / 规格 / 发布失败：给可读错误，不打印 traceback
        print(f"失败：{exc}", file=sys.stderr)
        return 1


async def run_backtest_command(
    args: argparse.Namespace,
    *,
    market_store: MarketStore | None = None,
    database_url: str | None = None,
) -> int:
    """执行 ``run`` 子命令：读元数据 → 组装规格 → 运行 → 打包 → 原子发布。"""
    settings = get_settings()
    market_root = (
        Path(args.market_root)
        if args.market_root is not None
        else settings.market_root
    )
    if not market_root.is_dir():
        raise ValueError(f"行情库目录不存在：{market_root}")

    preset = InstrumentSpecPreset(
        price_tick=args.price_tick,
        min_trade_unit=args.min_trade_unit,
        slippage=args.slippage,
        fee_per_unit=args.fee_per_unit,
    )
    metadata = await _load_metadata(
        args.instrument_key,
        database_url=database_url or settings.database_url,
    )
    resolved = assemble_instrument_spec(
        args.instrument_key,
        preset,
        metadata=metadata,
    )
    strategy = SmokeLongStrategy(args.instrument_key, resolved.spec.price_tick)
    run_input = RunInput(
        instrument_key=args.instrument_key,
        start_date=args.start_date,
        end_date=args.end_date,
        initial_capital=args.initial_capital,
        lookback_bars=args.lookback_bars,
        risk_free_rate_annual=args.risk_free_rate_annual,
        spec_preset=preset,
        policy=strategy,
        strategy_id=SMOKE_LONG_STRATEGY_ID,
        strategy_version=SMOKE_LONG_STRATEGY_VERSION,
        metadata=metadata,
    )

    owns_store = market_store is None
    store = market_store or MarketStore(market_root)
    try:
        result = run_daily_backtest(store, run_input)
    finally:
        if owns_store:
            store.close()

    package = build_result_package(result)
    directory = publish_result_package(package, args.output_root)
    _print_summary(directory)
    return 0


async def _load_metadata(
    instrument_key: str,
    *,
    database_url: str,
) -> InstrumentMetadata | None:
    """从 ``instruments`` 读取在市元数据；无行时返回 ``None``。"""
    engine = create_async_engine(database_url)
    try:
        session_factory = async_sessionmaker(
            engine,
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
        )
        async with session_factory() as session:
            return await load_instrument_metadata(session, instrument_key)
    finally:
        await engine.dispose()


def _read_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"结果文件不是 JSON 对象：{path}")
    return payload


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line:
            continue
        record = json.loads(line)
        if not isinstance(record, dict):
            raise ValueError(f"结果文件行不是 JSON 对象：{path}")
        records.append(record)
    return records


def _metrics_summary(payload: Mapping[str, Any]) -> str:
    metrics = payload.get("metrics")
    if isinstance(metrics, Mapping) and metrics:
        parts = []
        for key, value in sorted(metrics.items()):
            rendered = (
                value
                if isinstance(value, str)
                else json.dumps(value, ensure_ascii=False, sort_keys=True)
            )
            parts.append(f"{key}={rendered}")
        return "，".join(parts)
    note = payload.get("note")
    if isinstance(note, str) and note.strip():
        return f"尚无可计算指标（{note.strip()}）"
    return "尚无可计算指标"


def _print_summary(directory: Path) -> None:
    """只读已发布产物并打印精简摘要，不重新计算指标。"""
    manifest = _read_json(directory / MANIFEST_FILENAME)
    metrics = _read_json(directory / METRICS_FILENAME)
    daily_records = _read_jsonl(directory / DAILY_FILENAME)
    executions = _read_jsonl(directory / EXECUTION_FILENAME)
    trades = _read_jsonl(directory / TRADE_FILENAME)
    if not daily_records:
        raise ValueError("daily.jsonl 为空，无法给出期末净值摘要")

    sessions = manifest["actual_sessions"]
    fill_count = sum(
        1 for event in executions if event.get("kind") in _FILL_KINDS
    )
    print("运行完成")
    print(
        f"结果 schema 版本：{manifest['schema_version']}"
        f"（口径/公式版本：{manifest['formula_version']}）"
    )
    print(
        f"实际区间：{sessions['first_session']} → {sessions['last_session']}"
        f"（{sessions['session_count']} 个交易日）"
    )
    print(f"初始资金：{manifest['initial_capital']}")
    print(f"期末净值：{daily_records[-1]['nav']}")
    print(f"交易笔数：{len(trades)}")
    print(f"成交笔数：{fill_count}")
    print(f"指标摘要：{_metrics_summary(metrics)}")
    print(f"结果目录：{directory}")


if __name__ == "__main__":  # pragma: no cover - 入口
    raise SystemExit(main())
