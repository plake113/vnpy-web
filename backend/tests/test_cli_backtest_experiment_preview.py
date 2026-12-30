"""回测 CLI ``experiment preview`` 测试（issue #90）。

隔离命令行实验覆盖：

- 显式选择策略版本、各参数有限候选值、固定运行条件、两个区间、目标指标与排序方向，
  不预选策略参数、标的或区间；
- 候选值规范化与去重、重复候选统计、稳定组合顺序、参数范围 / 关联约束 / 最小滚动
  观察窗口无效组合及字段原因；全无效时停止且不写记录或运行结果；
- 区间按交易会话检查端点，拒绝同日交界、重叠、逆序、非交易日端点与越界端点，
  不自动移动或截断；相邻合法区间与缺失非交易日的日历可正确解析；
- 预览只核对配置和参考交易日历，不执行策略、不读取候选或样本外价格；成功时原子
  发布不可变实验记录，失败路径与成功路径都保留已有实验记录与已发布结果包。
"""

from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

import app.services.backtest.experiment_store as experiment_store_module
from app.cli import backtest as cli
from app.domain.enums import Interval
from app.domain.strategy_registry import (
    StrategyDescriptor,
    StrategyParameterSpec,
    StrategyParameterType,
    StrategyRegistry,
)
from app.services.market_ledger import (
    MarketLedger,
    PendingTarget,
    PendingTransaction,
    write_pending_transaction,
)
from tests.market_seed import write_daily_attributed
from tests.test_cli_backtest import (
    KEY,
    _run_args,
    install_settings,
    seed_database,
)

RESULT_FILES = (
    "manifest.json",
    "daily.jsonl",
    "positions.jsonl",
    "executions.jsonl",
    "trades.jsonl",
    "metrics.json",
)
DUAL_MA_ID = "dual-ma-long"
DUAL_MA_VERSION = "1"
SMOKE_ID = "smoke-long"
SMOKE_VERSION = "1"


def close_naive(day: int) -> datetime:
    return datetime(2024, 1, day, 7, 0)


def write_preview_fixture(
    root: Path,
    *,
    sessions: int = 22,
    reference_days: set[int] | None = None,
    candidate_days: set[int] | None = None,
    candidate_close: float = 100.0,
) -> None:
    """写带真实批次归属的预览行情；默认候选日集合跟随参考日历日。"""
    ref_days = (
        set(range(1, sessions + 1))
        if reference_days is None
        else set(reference_days)
    )
    cand_days = ref_days if candidate_days is None else set(candidate_days)
    rows: list[tuple[Any, ...]] = []
    for day in sorted(ref_days):
        rows.append(
            (
                "XSHG",
                "000300",
                close_naive(day),
                10.0,
                10.2,
                9.9,
                10.1,
                100,
                1010.0,
                3,
            )
        )
    for day in sorted(cand_days):
        close = candidate_close + 0.1 * (day - 1)
        rows.append(
            (
                "XSHG",
                "600000",
                close_naive(day),
                close - 0.1,
                close + 0.3,
                close - 0.2,
                close,
                10000,
                close * 10000,
                3,
            )
        )
    write_daily_attributed(root, rows)


def _preview_args(
    market_root: Path,
    experiment_root: Path,
    *,
    strategy_id: str = DUAL_MA_ID,
    strategy_version: str = DUAL_MA_VERSION,
    candidates: tuple[str, ...] = ("fast_period=2,5", "slow_period=3,5"),
    instrument_key: str = KEY,
    initial_capital: str = "100000",
    lookback_bars: str = "6",
    risk_free_rate_annual: str = "0",
    min_trade_unit: str = "100",
    slippage: str = "0.001",
    fee_per_unit: str = "0.0003",
    price_tick: str | None = None,
    in_sample_start: str = "2024-01-01",
    in_sample_end: str = "2024-01-10",
    out_of_sample_start: str = "2024-01-11",
    out_of_sample_end: str = "2024-01-22",
    target_metric: str = "sharpe",
    sort_direction: str = "desc",
) -> list[str]:
    values: list[tuple[str, str | None]] = [
        ("--strategy-id", strategy_id),
        ("--strategy-version", strategy_version),
        *[("--strategy-param-candidates", item) for item in candidates],
        ("--instrument-key", instrument_key),
        ("--initial-capital", initial_capital),
        ("--lookback-bars", lookback_bars),
        ("--risk-free-rate-annual", risk_free_rate_annual),
        ("--min-trade-unit", min_trade_unit),
        ("--slippage", slippage),
        ("--fee-per-unit", fee_per_unit),
        ("--price-tick", price_tick),
        ("--in-sample-start", in_sample_start),
        ("--in-sample-end", in_sample_end),
        ("--out-of-sample-start", out_of_sample_start),
        ("--out-of-sample-end", out_of_sample_end),
        ("--target-metric", target_metric),
        ("--sort-direction", sort_direction),
        ("--experiment-root", str(experiment_root)),
        ("--market-root", str(market_root)),
    ]
    args: list[str] = ["experiment", "preview"]
    for flag, value in values:
        if value is not None:
            args.extend([flag, value])
    return args


def _only_experiment_record(experiment_root: Path) -> tuple[Path, dict[str, Any]]:
    entries = list(experiment_root.iterdir())
    assert len(entries) == 1
    directory = entries[0]
    assert directory.is_dir()
    assert not directory.name.startswith(".")
    assert [item.name for item in directory.iterdir()] == ["experiment.json"]
    payload = json.loads(
        (directory / "experiment.json").read_text(encoding="utf-8")
    )
    assert isinstance(payload, dict)
    return directory, payload


def _snapshot_tree(root: Path) -> dict[Path, bytes | None]:
    return {
        item.relative_to(root): item.read_bytes() if item.is_file() else None
        for item in root.rglob("*")
    }


@pytest.fixture
def preview_context(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Path, Path, Path]:
    market_root = tmp_path / "market"
    write_preview_fixture(market_root, candidate_days=set())
    url = seed_database(tmp_path)
    install_settings(monkeypatch, database_url=url, market_root=market_root)
    return market_root, tmp_path / "experiments", tmp_path


# ------------------------------------------------------------------ 成功路径


def test_preview_success_normalizes_dedupes_lists_combos_and_is_immutable(
    preview_context: tuple[Path, Path, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, tmp_path = preview_context
    args = _preview_args(
        market_root,
        experiment_root,
        candidates=(
            "fast_period=2,2,02,5",
            "slow_period=3,3,5",
        ),
    )

    assert cli.main(args) == 0
    output = capsys.readouterr().out
    assert "实验预览（仅配置与参考交易日历校验，未执行策略、未读取样本外价格）" in output
    assert f"策略：{DUAL_MA_ID}（版本 {DUAL_MA_VERSION}）" in output
    assert "fast_period：2, 5" in output
    assert "slow_period：3, 5" in output
    assert "fast_period=2（出现 3 次）" in output
    assert "slow_period=3（出现 2 次）" in output
    assert "组合统计：去重前原始候选 12 个，规范化去重后 4 个；有效 2 个，无效 2 个" in output
    assert "序号 1：fast_period=2，slow_period=3" in output
    assert "序号 2：fast_period=2，slow_period=5" in output
    assert "序号 3：fast_period=5，slow_period=3" in output
    assert "字段 fast_lt_slow" in output
    assert f"实验记录：{experiment_root}" in output

    directory, payload = _only_experiment_record(experiment_root)
    assert payload["schema"] == "backtest.experiment"
    assert payload["schema_version"] == 1
    assert len(payload["experiment_id"]) == 32
    assert payload["created_at"].endswith("+00:00")
    assert payload["strategy"] == {
        "id": DUAL_MA_ID,
        "version": DUAL_MA_VERSION,
    }
    assert payload["parameter_candidates"] == {
        "fast_period": [2, 5],
        "slow_period": [3, 5],
    }
    assert payload["duplicate_candidates"] == [
        {"parameter": "fast_period", "value": 2, "occurrences": 3},
        {"parameter": "slow_period", "value": 3, "occurrences": 2},
    ]
    preview = payload["preview"]
    assert preview["total_combinations_before_dedup"] == 12
    assert preview["total_combinations"] == 4
    assert preview["valid_count"] == 2
    assert preview["invalid_count"] == 2
    assert preview["valid_combinations"] == [
        {"ordinal": 1, "parameters": {"fast_period": 2, "slow_period": 3}},
        {"ordinal": 2, "parameters": {"fast_period": 2, "slow_period": 5}},
    ]
    assert [
        (item["ordinal"], item["parameters"])
        for item in preview["invalid_combinations"]
    ] == [
        (3, {"fast_period": 5, "slow_period": 3}),
        (4, {"fast_period": 5, "slow_period": 5}),
    ]
    for item in preview["invalid_combinations"]:
        assert [issue["field"] for issue in item["issues"]] == ["fast_lt_slow"]
        assert "违反关联约束 fast_lt_slow" in item["issues"][0]["reason"]

    conditions = payload["conditions"]
    assert conditions["instrument_key"] == KEY
    assert conditions["initial_capital"] == "100000"
    assert conditions["lookback_bars"] == 6
    assert conditions["risk_free_rate_annual"] == "0"
    assert conditions["instrument_spec"] == {
        "instrument_key": KEY,
        "price_tick": "0.01",
        "min_trade_unit": 100,
        "slippage": "0.001",
        "fee_per_unit": "0.0003",
        "sources": {
            "price_tick": "metadata",
            "min_trade_unit": "preset",
            "slippage": "preset",
            "fee_per_unit": "preset",
        },
    }
    assert conditions["tradability"] == {
        "name": "AlwaysTradable",
        "version": "1",
        "note": "显式全可交易 overlay：真实停牌、涨跌停、T+1 等规则未验证",
    }
    assert conditions["risk_constants"] == {
        "per_trade_risk_ratio": "0.02",
        "monthly_risk_limit_ratio": "0.06",
    }
    assert conditions["currency"] == "CNY"
    assert conditions["currency_unavailable_reason"] is None
    assert conditions["market_data"] == {"schema_version": 3}
    assert conditions["price_adjustment"] == {
        "mode": "none",
        "description": "无复权",
    }

    in_sample = payload["intervals"]["in_sample"]
    assert in_sample == {
        "start_date": "2024-01-01",
        "end_date": "2024-01-10",
        "timezone": "Asia/Shanghai",
        "first_session": "2024-01-01T07:00:00+00:00",
        "last_session": "2024-01-10T07:00:00+00:00",
        "session_count": 10,
    }
    out_of_sample = payload["intervals"]["out_of_sample"]
    assert out_of_sample == {
        "start_date": "2024-01-11",
        "end_date": "2024-01-22",
        "timezone": "Asia/Shanghai",
        "first_session": "2024-01-11T07:00:00+00:00",
        "last_session": "2024-01-22T07:00:00+00:00",
        "session_count": 12,
    }
    assert payload["ranking"] == {
        "target_metric": "sharpe",
        "sort_direction": "desc",
    }

    # 相同配置再次预览：发布第二个独立不可变目录，第一个实验记录字节不变。
    first_bytes = (directory / "experiment.json").read_bytes()
    assert cli.main(args) == 0
    capsys.readouterr()
    directories = sorted(experiment_root.iterdir())
    assert len(directories) == 2
    assert all(not item.name.startswith(".") for item in directories)
    assert (directory / "experiment.json").read_bytes() == first_bytes
    other = next(item for item in directories if item != directory)
    other_payload = json.loads(
        (other / "experiment.json").read_text(encoding="utf-8")
    )
    assert other_payload["experiment_id"] != payload["experiment_id"]


def test_preview_reads_only_reference_calendar_and_preserves_published_results(
    preview_context: tuple[Path, Path, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, tmp_path = preview_context
    # 真实已发布结果包：使用带候选日线的另一行情库跑一次冒烟回测。
    full_market = tmp_path / "full-market"
    write_preview_fixture(full_market)
    backups = full_market / "_meta" / "ingest_txn" / "backups"
    backups.mkdir(parents=True)
    (backups / "previous.parquet").write_bytes(b"previous partition")
    before_run = _snapshot_tree(full_market)
    result_root = tmp_path / "results"
    assert (
        cli.main(
            _run_args(
                full_market,
                result_root,
                start_date="2024-01-01",
                end_date="2024-01-22",
                lookback_bars="15",
            )
        )
        == 0
    )
    capsys.readouterr()
    assert _snapshot_tree(full_market) == before_run
    result_before = _snapshot_tree(result_root)
    result_directories = list(result_root.iterdir())
    assert len(result_directories) == 1

    # 预览行情库只有参考指数，没有任何候选日线（因此也读不到样本外价格）。
    ref_only_market = tmp_path / "reference-only-market"
    write_preview_fixture(ref_only_market, candidate_days=set())
    backups = ref_only_market / "_meta" / "ingest_txn" / "backups"
    backups.mkdir(parents=True)
    (backups / "previous.parquet").write_bytes(b"previous partition")
    before_preview = _snapshot_tree(ref_only_market)

    assert (
        cli.main(_preview_args(ref_only_market, experiment_root)) == 0
    )
    capsys.readouterr()
    _only_experiment_record(experiment_root)
    assert _snapshot_tree(ref_only_market) == before_preview
    assert _snapshot_tree(result_root) == result_before
    assert list(result_root.iterdir()) == result_directories


def test_preview_rejects_pending_ingest_without_recovering_it(
    preview_context: tuple[Path, Path, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    market, experiments, _ = preview_context
    # 已记账但清理中断，预览必须保留临时文件和事务日志。
    target = PendingTarget("d/ts_major/data.parquet", "d/pending.tmp", False, None)
    (market / target.temp).write_bytes(b"pending")
    write_pending_transaction(
        market, PendingTransaction(MarketLedger(market).iter_records()[0], (target,))
    )
    before = _snapshot_tree(market)
    assert cli.main(_preview_args(market, experiments)) == 1
    assert "未决事务" in capsys.readouterr().err
    assert _snapshot_tree(market) == before
    assert not experiments.exists()


def test_preview_parameterless_strategy_has_single_empty_combination(
    preview_context: tuple[Path, Path, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, _tmp_path = preview_context
    args = _preview_args(
        market_root,
        experiment_root,
        strategy_id=SMOKE_ID,
        strategy_version=SMOKE_VERSION,
        candidates=(),
        lookback_bars="5",
        target_metric="trade_count",
        sort_direction="asc",
    )

    assert cli.main(args) == 0
    output = capsys.readouterr().out
    assert "无专属参数（单一空组合）" in output
    assert "有效组合（1 个，稳定排序）：" in output
    assert "（无专属参数）" in output

    _directory, payload = _only_experiment_record(experiment_root)
    assert payload["parameter_candidates"] == {}
    assert payload["duplicate_candidates"] == []
    assert payload["preview"] == {
        "total_combinations_before_dedup": 1,
        "total_combinations": 1,
        "valid_count": 1,
        "invalid_count": 0,
        "valid_combinations": [{"ordinal": 1, "parameters": {}}],
        "invalid_combinations": [],
    }
    assert payload["ranking"] == {
        "target_metric": "trade_count",
        "sort_direction": "asc",
    }


def test_preview_lists_range_constraint_and_lookback_issue_fields(
    preview_context: tuple[Path, Path, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, _tmp_path = preview_context
    args = _preview_args(
        market_root,
        experiment_root,
        candidates=("fast_period=0,2,5", "slow_period=3,5"),
        lookback_bars="5",
    )

    assert cli.main(args) == 0
    output = capsys.readouterr().out
    assert "有效 1 个，无效 5 个" in output
    assert "字段 fast_period" in output
    assert "字段 lookback_bars" in output
    assert "字段 fast_lt_slow" in output

    _directory, payload = _only_experiment_record(experiment_root)
    preview = payload["preview"]
    assert preview["valid_combinations"] == [
        {
            "ordinal": 3,
            "parameters": {"fast_period": 2, "slow_period": 3},
        }
    ]
    by_ordinal = {
        item["ordinal"]: item for item in preview["invalid_combinations"]
    }
    assert set(by_ordinal) == {1, 2, 4, 5, 6}
    for ordinal in (1, 2):
        assert by_ordinal[ordinal]["parameters"] == {
            "fast_period": 0,
            "slow_period": 3 + (ordinal - 1) * 2,
        }
        assert [issue["field"] for issue in by_ordinal[ordinal]["issues"]] == [
            "fast_period"
        ]
        assert "小于下限 1" in by_ordinal[ordinal]["issues"][0]["reason"]
    assert by_ordinal[4]["parameters"] == {
        "fast_period": 2,
        "slow_period": 5,
    }
    assert [issue["field"] for issue in by_ordinal[4]["issues"]] == [
        "lookback_bars"
    ]
    assert "最小滚动观察窗口 6 根" in by_ordinal[4]["issues"][0]["reason"]
    assert by_ordinal[5]["parameters"] == {
        "fast_period": 5,
        "slow_period": 3,
    }
    assert [issue["field"] for issue in by_ordinal[5]["issues"]] == [
        "fast_lt_slow"
    ]
    assert by_ordinal[6]["parameters"] == {
        "fast_period": 5,
        "slow_period": 5,
    }
    assert [issue["field"] for issue in by_ordinal[6]["issues"]] == [
        "fast_lt_slow"
    ]


def test_preview_decimal_candidates_dedupe_canonical_and_never_builds_strategy(
    preview_context: tuple[Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, _tmp_path = preview_context
    factory_calls: list[object] = []

    def factory(context: object) -> object:
        factory_calls.append(context)
        raise AssertionError("预览不得构建或执行策略实例")

    descriptor = StrategyDescriptor(
        strategy_id="decimal-probe",
        version="1",
        purpose="测试预览不执行策略",
        interval=Interval.DAILY,
        minimum_lookback_bars=2,
        parameters=(
            StrategyParameterSpec(
                name="ratio",
                value_type=StrategyParameterType.DECIMAL,
                required=True,
                description="比例阈值",
                minimum=Decimal("0"),
                maximum=Decimal("1"),
            ),
        ),
    )
    registry = StrategyRegistry()
    registry.register(descriptor, factory=factory)  # type: ignore[arg-type]
    monkeypatch.setattr(cli, "builtin_strategy_registry", lambda: registry)
    args = _preview_args(
        market_root,
        experiment_root,
        strategy_id="decimal-probe",
        strategy_version="1",
        candidates=("ratio=0.10,0.1,1e-1,0.25",),
        lookback_bars="2",
    )

    assert cli.main(args) == 0
    capsys.readouterr()
    assert factory_calls == []
    _directory, payload = _only_experiment_record(experiment_root)
    assert payload["parameter_candidates"] == {"ratio": ["0.1", "0.25"]}
    assert payload["duplicate_candidates"] == [
        {"parameter": "ratio", "value": "0.1", "occurrences": 3}
    ]
    assert payload["preview"]["valid_combinations"] == [
        {"ordinal": 1, "parameters": {"ratio": "0.1"}},
        {"ordinal": 2, "parameters": {"ratio": "0.25"}},
    ]
    assert payload["preview"]["total_combinations_before_dedup"] == 4
    assert payload["preview"]["total_combinations"] == 2


def test_preview_rejects_nonfinite_decimal_candidate(
    preview_context: tuple[Path, Path, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, _tmp_path = preview_context
    descriptor = StrategyDescriptor(
        strategy_id="decimal-probe",
        version="1",
        purpose="测试非有限候选值拒绝",
        interval=Interval.DAILY,
        minimum_lookback_bars=2,
        parameters=(
            StrategyParameterSpec(
                name="ratio",
                value_type=StrategyParameterType.DECIMAL,
                required=True,
                description="比例阈值",
            ),
        ),
    )
    registry = StrategyRegistry()
    registry.register(descriptor, factory=lambda _context: lambda *_args: ())
    import app.cli.backtest as cli_module

    original = cli_module.builtin_strategy_registry
    try:
        cli_module.builtin_strategy_registry = lambda: registry  # type: ignore[assignment]
        exit_code = cli.main(
            _preview_args(
                market_root,
                experiment_root,
                strategy_id="decimal-probe",
                strategy_version="1",
                candidates=("ratio=NaN",),
                lookback_bars="2",
            )
        )
    finally:
        cli_module.builtin_strategy_registry = original  # type: ignore[assignment]
    assert exit_code == 1
    error = capsys.readouterr().err
    assert "有限十进制数" in error
    assert not experiment_root.exists()


# ------------------------------------------------------------------ 失败路径


def test_preview_all_invalid_combinations_stop_without_record_or_result(
    preview_context: tuple[Path, Path, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    _market_root, experiment_root, tmp_path = preview_context
    experiment_root.mkdir()
    sentinel = experiment_root / "keep.txt"
    sentinel.write_text("保留", encoding="utf-8")
    args = _preview_args(
        tmp_path / "does-not-exist-market",
        experiment_root,
        candidates=("fast_period=5,6", "slow_period=3"),
        lookback_bars="6",
    )

    assert cli.main(args) == 1
    error = capsys.readouterr().err
    assert "没有有效参数组合" in error
    assert list(experiment_root.iterdir()) == [sentinel]
    assert sentinel.read_text(encoding="utf-8") == "保留"


@pytest.mark.parametrize(
    ("candidates", "expected"),
    [
        (("fast_period=2",), "缺少参数候选值：slow_period"),
        (
            ("fast_period=2", "slow_period=3", "extra=1"),
            "未声明参数候选：extra",
        ),
        (
            (
                "fast_period=2",
                "fast_period=3",
                "slow_period=3",
            ),
            "策略参数候选重复声明：fast_period",
        ),
        (("fast_period=2,abc", "slow_period=3"), "必须是整数"),
        (("fast_period=2.5", "slow_period=3"), "必须是整数"),
        (("fast_period=2,", "slow_period=3"), "包含空候选值"),
        (("fast_period=", "slow_period=3"), "值列表不能为空"),
        (("fast_period2", "slow_period=3"), "NAME=V1"),
        (("fast_period=2", "slow_period=3", "bad"), "NAME=V1"),
    ],
)
def test_preview_rejects_parameter_configuration_errors(
    preview_context: tuple[Path, Path, Path],
    capsys: pytest.CaptureFixture[str],
    candidates: tuple[str, ...],
    expected: str,
) -> None:
    market_root, experiment_root, _tmp_path = preview_context

    exit_code = cli.main(
        _preview_args(
            market_root,
            experiment_root,
            candidates=candidates,
        )
    )
    assert exit_code == 1
    error = capsys.readouterr().err
    assert expected in error
    assert not experiment_root.exists()


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        (
            {
                "in_sample_end": "2024-01-10",
                "out_of_sample_start": "2024-01-10",
            },
            "同日交界",
        ),
        (
            {
                "in_sample_end": "2024-01-12",
                "out_of_sample_start": "2024-01-11",
            },
            "重叠或逆序",
        ),
        (
            {
                "in_sample_start": "2024-01-10",
                "in_sample_end": "2024-01-05",
            },
            "样本内区间起止逆序",
        ),
        (
            {
                "out_of_sample_start": "2024-01-22",
                "out_of_sample_end": "2024-01-11",
            },
            "样本外区间起止逆序",
        ),
        (
            {
                "in_sample_start": "2024-01-12",
                "in_sample_end": "2024-01-20",
                "out_of_sample_start": "2024-01-01",
                "out_of_sample_end": "2024-01-10",
            },
            "重叠或逆序",
        ),
    ],
)
def test_preview_rejects_invalid_interval_structure(
    preview_context: tuple[Path, Path, Path],
    capsys: pytest.CaptureFixture[str],
    overrides: dict[str, str],
    expected: str,
) -> None:
    market_root, experiment_root, _tmp_path = preview_context

    assert cli.main(_preview_args(market_root, experiment_root, **overrides)) == 1
    error = capsys.readouterr().err
    assert expected in error
    assert not experiment_root.exists()


def test_preview_intervals_use_trading_sessions_and_reject_non_session_endpoints(
    preview_context: tuple[Path, Path, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    _market_root, experiment_root, tmp_path = preview_context
    # 参考日历缺 1 月 5 日与 1 月 11 日（模拟非交易日）。
    market_root = tmp_path / "calendar-gap-market"
    write_preview_fixture(
        market_root,
        reference_days=set(range(1, 23)) - {5, 11},
        candidate_days=set(),
    )
    args = _preview_args(
        market_root,
        experiment_root,
        in_sample_start="2024-01-01",
        in_sample_end="2024-01-04",
        out_of_sample_start="2024-01-06",
        out_of_sample_end="2024-01-10",
    )

    assert cli.main(args) == 0
    capsys.readouterr()
    _directory, payload = _only_experiment_record(experiment_root)
    in_sample = payload["intervals"]["in_sample"]
    assert in_sample["start_date"] == "2024-01-01"
    assert in_sample["end_date"] == "2024-01-04"
    assert in_sample["session_count"] == 4
    assert in_sample["first_session"] == "2024-01-01T07:00:00+00:00"
    assert in_sample["last_session"] == "2024-01-04T07:00:00+00:00"
    out_of_sample = payload["intervals"]["out_of_sample"]
    assert out_of_sample["start_date"] == "2024-01-06"
    assert out_of_sample["end_date"] == "2024-01-10"
    assert out_of_sample["session_count"] == 5
    assert out_of_sample["first_session"] == "2024-01-06T07:00:00+00:00"
    assert out_of_sample["last_session"] == "2024-01-10T07:00:00+00:00"

    # 端点落在非交易日：样本内末日 1 月 5 日，拒绝且不自动移动。
    in_end_error_root = tmp_path / "experiments-in-end"
    assert (
        cli.main(
            _preview_args(
                market_root,
                in_end_error_root,
                in_sample_start="2024-01-01",
                in_sample_end="2024-01-05",
                out_of_sample_start="2024-01-08",
                out_of_sample_end="2024-01-10",
            )
        )
        == 1
    )
    error = capsys.readouterr().err
    assert "样本内区间校验失败" in error
    assert "不是参考交易日历的交易日" in error
    assert not in_end_error_root.exists()

    # 样本外首日 1 月 11 日非交易日：拒绝且不自动移动到下一交易日。
    out_start_error_root = tmp_path / "experiments-out-start"
    assert (
        cli.main(
            _preview_args(
                market_root,
                out_start_error_root,
                in_sample_start="2024-01-01",
                in_sample_end="2024-01-10",
                out_of_sample_start="2024-01-11",
                out_of_sample_end="2024-01-22",
            )
        )
        == 1
    )
    error = capsys.readouterr().err
    assert "样本外区间校验失败" in error
    assert "不是参考交易日历的交易日" in error
    assert not out_start_error_root.exists()

    # 结束端点超出参考日历覆盖范围同样拒绝。
    out_end_error_root = tmp_path / "experiments-out-end"
    assert (
        cli.main(
            _preview_args(
                market_root,
                out_end_error_root,
                in_sample_start="2024-01-01",
                in_sample_end="2024-01-10",
                out_of_sample_start="2024-01-12",
                out_of_sample_end="2024-01-23",
            )
        )
        == 1
    )
    error = capsys.readouterr().err
    assert "不是参考交易日历的交易日" in error
    assert not out_end_error_root.exists()


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"target_metric": "not-a-metric"}, "未知或不可排序的目标指标"),
        (
            {"target_metric": "max_single_day_gain_session"},
            "未知或不可排序的目标指标",
        ),
        ({"sort_direction": "up"}, "非法排序方向"),
        ({"sort_direction": "DESC"}, "非法排序方向"),
    ],
)
def test_preview_rejects_invalid_ranking_configuration(
    preview_context: tuple[Path, Path, Path],
    capsys: pytest.CaptureFixture[str],
    overrides: dict[str, str],
    expected: str,
) -> None:
    market_root, experiment_root, _tmp_path = preview_context

    assert cli.main(_preview_args(market_root, experiment_root, **overrides)) == 1
    error = capsys.readouterr().err
    assert expected in error
    assert not experiment_root.exists()


def test_preview_required_options_have_no_defaults(
    preview_context: tuple[Path, Path, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, _tmp_path = preview_context
    base = _preview_args(market_root, experiment_root)
    required_flags = (
        "--strategy-id",
        "--strategy-version",
        "--instrument-key",
        "--initial-capital",
        "--lookback-bars",
        "--risk-free-rate-annual",
        "--min-trade-unit",
        "--slippage",
        "--fee-per-unit",
        "--in-sample-start",
        "--in-sample-end",
        "--out-of-sample-start",
        "--out-of-sample-end",
        "--target-metric",
        "--sort-direction",
        "--experiment-root",
    )
    for flag in required_flags:
        index = base.index(flag)
        truncated = [*base[:index], *base[index + 2 :]]
        with pytest.raises(SystemExit) as exc_info:
            cli.main(truncated)
        assert exc_info.value.code != 0
        capsys.readouterr()
        assert not experiment_root.exists()


def test_preview_failure_cleans_temp_and_preserves_published_experiment(
    preview_context: tuple[Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, _tmp_path = preview_context
    args = _preview_args(market_root, experiment_root)
    assert cli.main(args) == 0
    capsys.readouterr()
    before = _snapshot_tree(experiment_root)

    def failing_write(_path: Path, _content: str) -> None:
        raise OSError("模拟写入实验记录失败")

    monkeypatch.setattr(experiment_store_module, "_write_artifact", failing_write)
    assert cli.main(args) == 1
    error = capsys.readouterr().err
    assert "模拟写入实验记录失败" in error
    assert _snapshot_tree(experiment_root) == before
    assert all(
        not item.name.startswith(".")
        for item in experiment_root.iterdir()
    )
