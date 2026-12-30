"""用合成行情和实际发布的 v3 结果包测量报告查询服务。

在 backend 下运行 python -m scripts.benchmark_report_queries --runs 20 --sessions 500。
只使用临时目录。计时包含发现、读取、校验、投影和分页，不包含样本生成、HTTP 与网络。
每类查询先预热一次，随后交替正序和逆序执行，报告中位数与最小、最大值。
"""

from __future__ import annotations

import argparse
import statistics
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from app.domain.dual_ma_strategy import DUAL_MA_LONG_STRATEGY_ID, DUAL_MA_LONG_STRATEGY_VERSION
from app.services.backtest.configuration import ExplicitBacktestConfig
from app.services.backtest.query import BacktestResultQueryService
from app.services.backtest.single_run import (
    prepare_single_backtest,
    publish_prepared_single_backtest,
)
from app.services.market_store import MarketStore
from tests.market_seed import write_daily_attributed


def _seed(root: Path, runs: int, sessions: int) -> Path:
    market = root / "synthetic"
    output = root / "results"
    start = datetime(2010, 1, 1, 7)
    closes = [100.0] * 17 + [102.0, 104.0, 103.0, 102.0, 101.0]
    rows = []
    for i in range(sessions):
        ts = start + timedelta(days=i)
        for symbol in ("000300", "600000"):
            price = closes[i % len(closes)] if symbol == "600000" else 100.0
            rows.append(
                ("XSHG", symbol, ts, price, price + 1, price - 1, price, 10000, price * 10000, 3)
            )
    write_daily_attributed(market, rows)
    with closing(MarketStore(market, recover=False)) as store:
        for i in range(runs):
            config = ExplicitBacktestConfig(
                strategy_id=DUAL_MA_LONG_STRATEGY_ID,
                strategy_version=DUAL_MA_LONG_STRATEGY_VERSION,
                strategy_parameters={"fast_period": 2, "slow_period": 3},
                instrument_key="600000.XSHG",
                start_date=start.date(),
                end_date=start.date() + timedelta(days=sessions - 1),
                initial_capital=Decimal("100000"),
                lookback_bars=4,
                risk_free_rate_annual=Decimal("0"),
                min_trade_unit=100,
                price_tick=Decimal("0.01"),
                slippage=Decimal("0"),
                fee_per_unit=Decimal(i).scaleb(-4),
            )
            prepared = prepare_single_backtest(
                store,
                config,
                run_id=f"bench-{i}",
                created_at=datetime(2025, 1, 1, tzinfo=UTC) + timedelta(seconds=i),
            )
            publish_prepared_single_backtest(prepared, output)
    return output


def _queries(output: Path, runs: int, sessions: int) -> dict[str, Callable[[], object]]:
    service = BacktestResultQueryService(output)
    if service.list_results(page=1, page_size=10).total != runs:
        raise RuntimeError("生成的结果包未全部通过列表校验")
    if service.list_daily_records("bench-0", page=1, page_size=50).total != sessions:
        raise RuntimeError("逐日账本会话数不符")
    return {
        "list": lambda: service.list_results(page=1, page_size=10),
        "detail": lambda: service.get_result_detail("bench-0"),
        "daily": lambda: service.list_daily_records("bench-0", page=1, page_size=50),
        "positions": lambda: service.list_position_records("bench-0", page=1, page_size=50),
        "executions": lambda: service.list_execution_records("bench-0", page=1, page_size=50),
        "trades": lambda: service.list_trade_records("bench-0", page=1, page_size=50),
        "compare": lambda: service.compare_results(
            base_run_id="bench-0", candidate_run_id="bench-1"
        ),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=20)
    parser.add_argument("--sessions", type=int, default=500)
    parser.add_argument("--repeat", type=int, default=11)
    args = parser.parse_args()
    if args.runs < 2 or args.sessions < 22 or args.repeat < 1:
        parser.error("对比需要至少 2 份报告，每份至少 22 个会话，重复次数必须为正")
    with TemporaryDirectory(prefix="vnpy-report-bench-") as directory:
        output = _seed(Path(directory), args.runs, args.sessions)
        queries = _queries(output, args.runs, args.sessions)
        samples: dict[str, list[float]] = {name: [] for name in queries}
        for query in queries.values():
            query()
        for i in range(args.repeat):
            for name in (reversed(queries) if i % 2 else queries):
                start = perf_counter_ns()
                queries[name]()
                samples[name].append((perf_counter_ns() - start) / 1e6)
        print(f"{args.runs} 份报告 × {args.sessions} 会话，重复 {args.repeat} 次，单位 ms")
        for name, values in samples.items():
            print(
                f"{name:12} median={statistics.median(values):8.2f}"
                f" min={min(values):8.2f} max={max(values):8.2f}"
            )


if __name__ == "__main__":
    main()
