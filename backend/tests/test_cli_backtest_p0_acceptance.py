"""回测 CLI P0 双均线对照实验与全量验收测试（issue #81）。

严格复用父规格 #71 的 24 个参考交易会话合成行情（1–10 根收盘 100、11–15 根
98、16–20 根 99、21–24 根 102，OHLCVA 固定，带有效批次归属），用同一份行情
经命令行分别运行快线 5 / 慢线 20（A）、快线 10 / 慢线 20（B）并复跑 A：

- 第 21、23 根收盘分别上穿，A / B 在第 22、24 个会话以 102 首次开仓且均只有
  一次开仓、零笔平仓；总收益率为真实零值，胜率无定义并保留原因；
- A 与 B 只差快线周期，行情快照相同；离线 comparator 定位首次执行差异在第
  22 个会话，交换 A/B 方向可复核；复跑 A 得到独立运行标识，参数、执行事件、
  逐日结果与指标与原 A 一致；
- 缺失批次归属的一行使整次运行失败且不发布、不覆盖既有结果；
- 滑点、行情快照、指标口径版本变化时对比保留原值、给出准确原因并抑制差值；
- 查看、对比均在断开行情库与数据库后只读完成，原结果包字节不变。
"""

from __future__ import annotations

import copy
import json
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from app.cli import backtest as cli
from app.domain.dual_ma_strategy import (
    DUAL_MA_LONG_STRATEGY_ID,
    DUAL_MA_LONG_STRATEGY_VERSION,
)
from app.domain.enums import Interval
from app.services.backtest import (
    DAILY_FILENAME,
    EXECUTION_FILENAME,
    MANIFEST_FILENAME,
    METRICS_FILENAME,
    POSITION_FILENAME,
    TRADE_FILENAME,
)
from app.services.market_store import MarketStore
from tests.market_seed import write_daily, write_daily_attributed
from tests.test_cli_backtest import _run_args, install_settings, seed_database

KEY = "600000.XSHG"
REFERENCE_KEY = "000300.XSHG"
RESULT_FILES = (
    MANIFEST_FILENAME,
    DAILY_FILENAME,
    POSITION_FILENAME,
    EXECUTION_FILENAME,
    TRADE_FILENAME,
    METRICS_FILENAME,
)
PARENT_SPEC_CLOSES = [100.0] * 10 + [98.0] * 5 + [99.0] * 5 + [102.0] * 4


def close_naive(day: int) -> datetime:
    return datetime(2024, 1, day, 7, 0)


def close_utc(day: int) -> datetime:
    return datetime(2024, 1, day, 7, 0, tzinfo=UTC)


def _parent_spec_rows() -> list[tuple[Any, ...]]:
    rows: list[tuple[Any, ...]] = []
    for index, close in enumerate(PARENT_SPEC_CLOSES):
        day = index + 1
        for symbol in ("000300", "600000"):
            rows.append(
                (
                    "XSHG",
                    symbol,
                    close_naive(day),
                    close,
                    close + 1.0,
                    close - 1.0,
                    close,
                    10000,
                    close * 10000,
                    3,
                )
            )
    return rows


def write_parent_spec_market(root: Path) -> None:
    """写入父规格 24 会话合成行情，共同供 A、B 与复跑使用。"""
    write_daily_attributed(root, _parent_spec_rows())


def write_market_with_missing_attribution_row(root: Path) -> None:
    """同一份行情中仅把候选标的一行的 ``ingest_batch_id`` 置为 NULL。"""
    rows = _parent_spec_rows()
    write_daily_attributed(root, rows)
    store = MarketStore(root)
    try:
        batch_ids: dict[tuple[str, datetime], str | None] = {}
        for key in (REFERENCE_KEY, KEY):
            for item in store.bars_with_attribution(
                key,
                Interval.DAILY,
                close_utc(1),
                close_utc(25),
            ):
                batch_ids[(key, item.bar.datetime)] = item.ingest_batch_id
    finally:
        store.close()

    missing_day = close_utc(12)
    normalized: list[tuple[Any, ...]] = []
    for row in rows:
        key = f"{row[1]}.{row[0]}"
        moment = row[2].replace(tzinfo=UTC)
        batch_id = batch_ids[(key, moment)]
        if key == KEY and moment == missing_day:
            batch_id = None
        normalized.append((*row, batch_id))
    write_daily(root, normalized)


def _experiment_args(
    market_root: Path,
    output_root: Path,
    *,
    fast_period: int,
) -> list[str]:
    return _run_args(
        market_root,
        output_root,
        start_date="2024-01-01",
        end_date="2024-01-24",
        initial_capital="100000",
        lookback_bars="21",
        risk_free_rate_annual="0",
        min_trade_unit="100",
        slippage="0",
        fee_per_unit="0",
        price_tick="0.01",
        strategy_id=DUAL_MA_LONG_STRATEGY_ID,
        strategy_version=DUAL_MA_LONG_STRATEGY_VERSION,
    ) + [
        "--strategy-param",
        f"fast_period={fast_period}",
        "--strategy-param",
        "slow_period=20",
    ]


def _read_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(payload, dict)
    return payload


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(
        json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            indent=2,
            allow_nan=False,
        )
        + "\n",
        encoding="utf-8",
    )


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line
    ]


def _file_snapshot(directory: Path) -> dict[str, tuple[bytes, int]]:
    return {
        name: (
            (directory / name).read_bytes(),
            (directory / name).stat().st_mtime_ns,
        )
        for name in RESULT_FILES
    }


def _publish(
    capsys: pytest.CaptureFixture[str],
    args: list[str],
    output_root: Path,
) -> Path:
    assert cli.main(args) == 0
    capsys.readouterr()
    directories = list(output_root.iterdir())
    assert len(directories) == 1
    return directories[0]


def _metric_block(output: str, metric: str) -> str:
    marker = f"（{metric}，"
    index = output.index(marker)
    start = output.rfind("\n  - ", 0, index) + 1
    next_index = output.find("\n  - ", index)
    end = len(output) if next_index == -1 else next_index
    return output[start:end]


def _execution_section(output: str) -> str:
    marker = "执行事件差异："
    return output[output.index(marker):]


def _forbid_market_and_database(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("只读离线命令不得访问行情库、数据库或重算结果")

    monkeypatch.setattr(cli, "get_settings", forbidden)
    monkeypatch.setattr(cli, "MarketStore", forbidden)
    monkeypatch.setattr(cli, "prepare_single_backtest", forbidden)
    monkeypatch.setattr(cli, "publish_prepared_single_backtest", forbidden)
    monkeypatch.setattr(cli, "load_instrument_metadata", forbidden)


def _without_run_identity(manifest: dict[str, Any]) -> dict[str, Any]:
    normalized = copy.deepcopy(manifest)
    normalized.pop("run_id")
    normalized.pop("created_at")
    return normalized


@pytest.fixture
def cli_context(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Path, Path]:
    market_root = tmp_path / "market"
    write_parent_spec_market(market_root)
    url = seed_database(tmp_path)
    install_settings(monkeypatch, database_url=url, market_root=market_root)
    return market_root, tmp_path


def test_p0_dual_ma_parent_spec_experiment_end_to_end(
    cli_context: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, tmp_path = cli_context
    directory_a = _publish(
        capsys,
        _experiment_args(market_root, tmp_path / "results-a", fast_period=5),
        tmp_path / "results-a",
    )
    directory_b = _publish(
        capsys,
        _experiment_args(market_root, tmp_path / "results-b", fast_period=10),
        tmp_path / "results-b",
    )
    directory_a2 = _publish(
        capsys,
        _experiment_args(market_root, tmp_path / "results-a2", fast_period=5),
        tmp_path / "results-a2",
    )

    manifest_a = _read_json(directory_a / MANIFEST_FILENAME)
    manifest_b = _read_json(directory_b / MANIFEST_FILENAME)
    manifest_a2 = _read_json(directory_a2 / MANIFEST_FILENAME)

    for manifest, fast_period in (
        (manifest_a, 5),
        (manifest_b, 10),
        (manifest_a2, 5),
    ):
        assert manifest["schema_version"] == 3
        assert manifest["formula_version"] == "1"
        assert manifest["engine"] == {"id": "backtest-v2", "version": "1"}
        assert manifest["strategy"] == {
            "id": DUAL_MA_LONG_STRATEGY_ID,
            "version": DUAL_MA_LONG_STRATEGY_VERSION,
            "parameters": {
                "fast_period": fast_period,
                "slow_period": 20,
            },
        }
        assert manifest["instrument_key"] == KEY
        assert manifest["requested_date_range"] == {
            "start_date": "2024-01-01",
            "end_date": "2024-01-24",
            "timezone": "Asia/Shanghai",
        }
        assert manifest["actual_sessions"] == {
            "first_session": "2024-01-01T07:00:00+00:00",
            "last_session": "2024-01-24T07:00:00+00:00",
            "session_count": 24,
        }
        assert manifest["initial_capital"] == "100000"
        assert manifest["lookback_bars"] == 21
        assert manifest["risk_free_rate_annual"] == "0"
        assert manifest["instrument_spec"]["price_tick"] == "0.01"
        assert manifest["instrument_spec"]["min_trade_unit"] == 100
        assert manifest["instrument_spec"]["slippage"] == "0"
        assert manifest["instrument_spec"]["fee_per_unit"] == "0"
        assert manifest["validation"]["checked_rows"] == 24
        assert manifest["tradability"]["name"] == "AlwaysTradable"

    # 同一份行情：A / B / 复跑 A 的行情快照完全一致；A 与 B 除运行身份外只差快线周期。
    assert (
        manifest_a["market_data"]["snapshot_id"]
        == manifest_b["market_data"]["snapshot_id"]
        == manifest_a2["market_data"]["snapshot_id"]
    )
    stripped_a = _without_run_identity(manifest_a)
    stripped_b = _without_run_identity(manifest_b)
    parameters_a = stripped_a.pop("strategy")["parameters"]
    parameters_b = stripped_b.pop("strategy")["parameters"]
    # 参数不同的结果允许逐日持仓等产物记录数不同；其余输入条件逐项一致。
    stripped_a.pop("artifacts")
    stripped_b.pop("artifacts")
    assert stripped_a == stripped_b
    assert parameters_a == {"fast_period": 5, "slow_period": 20}
    assert parameters_b == {"fast_period": 10, "slow_period": 20}

    # 第 21、23 根仓位上穿后，分别在第 22、24 个会话以 102 首次开仓且只开一次。
    executions_a = _read_jsonl(directory_a / EXECUTION_FILENAME)
    executions_b = _read_jsonl(directory_b / EXECUTION_FILENAME)
    assert len(executions_a) == 1
    assert len(executions_b) == 1
    opened_a = executions_a[0]
    opened_b = executions_b[0]
    assert opened_a["kind"] == "open"
    assert opened_a["session_ts"] == "2024-01-22T07:00:00+00:00"
    assert opened_a["instrument_key"] == KEY
    assert opened_a["price"] == "102"
    assert opened_a["qty"] > 0
    assert opened_b["kind"] == "open"
    assert opened_b["session_ts"] == "2024-01-24T07:00:00+00:00"
    assert opened_b["instrument_key"] == KEY
    assert opened_b["price"] == "102"
    assert opened_b["qty"] > 0

    for directory in (directory_a, directory_b):
        assert _read_jsonl(directory / TRADE_FILENAME) == []
        metrics = _read_json(directory / METRICS_FILENAME)
        assert metrics["metrics"]["trade_count"] == 0
        assert metrics["metrics"]["nav_total_return"] == "0"
        assert metrics["metrics"]["max_asset_drawdown_pct"] == "0"
        assert metrics["metrics"]["win_rate"] is None
        assert (
            metrics["unavailable"]["win_rate"]
            == "没有平仓交易，胜率分母为 0"
        )

    # 复跑 A：独立运行标识与结果目录，参数、执行事件、逐日结果和指标一致。
    assert manifest_a["run_id"] != manifest_a2["run_id"]
    assert manifest_a["run_id"] != manifest_b["run_id"]
    assert directory_a != directory_a2
    assert _without_run_identity(manifest_a) == _without_run_identity(
        manifest_a2
    )
    for filename in (
        DAILY_FILENAME,
        POSITION_FILENAME,
        EXECUTION_FILENAME,
        TRADE_FILENAME,
        METRICS_FILENAME,
    ):
        assert (directory_a / filename).read_bytes() == (
            directory_a2 / filename
        ).read_bytes()

    # 断开行情库与数据库后，只能读文件完成 show 与 compare，且原包字节不变。
    before = tuple(
        _file_snapshot(directory)
        for directory in (directory_a, directory_b, directory_a2)
    )
    _forbid_market_and_database(monkeypatch)

    assert cli.main(["show", str(directory_a)]) == 0
    shown = capsys.readouterr().out
    assert "策略：dual-ma-long（版本 1）" in shown
    assert "策略参数：fast_period=5，slow_period=20" in shown
    assert (
        "实际区间：2024-01-01T07:00:00+00:00 → "
        "2024-01-24T07:00:00+00:00（24 个交易日）"
    ) in shown
    assert "已平仓交易：0 笔" in shown
    assert "期末净值：100000" in shown

    assert cli.main(["compare", str(directory_a), str(directory_b)]) == 0
    comparison_ab = capsys.readouterr().out
    assert (
        "输入条件核对：共 24 项，一致 24 项，不同 0 项，信息不足 0 项"
        in comparison_ab
    )
    assert "可比性：可比较" in comparison_ab
    assert "- fast_period：A=5，B=10" in comparison_ab
    assert "参数差异：" in comparison_ab
    assert "单参数对照：是" in comparison_ab
    nav_block = _metric_block(comparison_ab, "nav_total_return")
    assert (
        "总收益率（nav_total_return，原值单位：收益率（小数形式））："
        "A=0，B=0"
    ) in nav_block
    assert "差值（B−A）=0（单位：百分点）" in nav_block
    trade_block = _metric_block(comparison_ab, "trade_count")
    assert "平仓交易数（trade_count，原值单位：笔）：A=0，B=0" in trade_block
    assert "差值（B−A）=0（单位：笔）" in trade_block
    win_rate_block = _metric_block(comparison_ab, "win_rate")
    assert (
        "A=无定义（原因：没有平仓交易，胜率分母为 0），"
        "B=无定义（原因：没有平仓交易，胜率分母为 0）"
    ) in win_rate_block
    assert "差值（B−A）：留空" in win_rate_block
    execution_ab = _execution_section(comparison_ab)
    assert "执行事件数：A=1，B=1" in execution_ab
    assert "首次执行差异会话：2024-01-22T07:00:00+00:00" in execution_ab
    assert (
        "差异类型：B 在该会话缺少对应事件（A 侧有记录）"
        in execution_ab
    )
    assert "会话=2024-01-22T07:00:00+00:00" in execution_ab
    assert "事件类型=open" in execution_ab
    assert "价格=102" in execution_ab
    assert "数量=" in execution_ab
    assert "该会话无对应事件" in execution_ab

    # 交换 A / B：方向互换、差值方向仍按 B 减 A，原文件不变。
    assert cli.main(["compare", str(directory_b), str(directory_a)]) == 0
    comparison_ba = capsys.readouterr().out
    assert "单参数对照：是" in comparison_ba
    assert "- fast_period：A=10，B=5" in comparison_ba
    execution_ba = _execution_section(comparison_ba)
    assert "首次执行差异会话：2024-01-22T07:00:00+00:00" in execution_ba
    assert (
        "差异类型：A 在该会话缺少对应事件（B 侧有记录）"
        in execution_ba
    )

    # 复跑 A 与原 A 对比：参数与执行序列完全一致，未发现执行差异。
    assert cli.main(["compare", str(directory_a), str(directory_a2)]) == 0
    comparison_rerun = capsys.readouterr().out
    assert "可比性：可比较" in comparison_rerun
    assert "参数差异：无" in comparison_rerun
    assert "单参数对照：否" in comparison_rerun
    assert "未发现执行差异" in _execution_section(comparison_rerun)

    after = tuple(
        _file_snapshot(directory)
        for directory in (directory_a, directory_b, directory_a2)
    )
    assert after == before


def test_p0_missing_attribution_row_fails_without_publishing_or_overwriting(
    cli_context: tuple[Path, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    good_market, tmp_path = cli_context
    output_root = tmp_path / "results"
    published = _publish(
        capsys,
        _experiment_args(good_market, output_root, fast_period=5),
        output_root,
    )
    before_published = _file_snapshot(published)
    before_directories = sorted(path.name for path in output_root.iterdir())

    bad_market = tmp_path / "market-missing-attribution"
    write_market_with_missing_attribution_row(bad_market)

    exit_code = cli.main(
        _experiment_args(bad_market, output_root, fast_period=5)
    )

    assert exit_code == 1
    error = capsys.readouterr().err
    assert "ingest_batch_id" in error
    assert "归属" in error
    assert "第 12 行" in error
    assert sorted(path.name for path in output_root.iterdir()) == (
        before_directories
    )
    assert _file_snapshot(published) == before_published


@pytest.mark.parametrize(
    ("case", "field", "label", "a_text", "b_text", "mutate"),
    [
        (
            "slippage",
            "instrument_spec.slippage",
            "滑点",
            "0",
            "0.001",
            lambda manifest, _metrics: manifest["instrument_spec"].__setitem__(
                "slippage", "0.001"
            ),
        ),
        (
            "snapshot",
            "market_data.snapshot_id",
            "行情快照",
            "__SNAPSHOT__",
            "sha256:" + "0" * 64,
            lambda manifest, _metrics: manifest["market_data"].__setitem__(
                "snapshot_id", "sha256:" + "0" * 64
            ),
        ),
        (
            "formula_version",
            "formula_version",
            "指标口径版本",
            "1",
            "2",
            None,
        ),
    ],
    ids=["slippage", "snapshot", "formula_version"],
)
def test_p0_changed_condition_reports_reason_and_suppresses_differences(
    cli_context: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    case: str,
    field: str,
    label: str,
    a_text: str,
    b_text: str,
    mutate: Any,
) -> None:
    market_root, tmp_path = cli_context
    source = _publish(
        capsys,
        _experiment_args(market_root, tmp_path / "results", fast_period=5),
        tmp_path / "results",
    )
    variant = tmp_path / f"variant-{case}"
    shutil.copytree(source, variant)

    manifest_path = variant / MANIFEST_FILENAME
    manifest = _read_json(manifest_path)
    if case == "formula_version":
        manifest["formula_version"] = "2"
        metrics_path = variant / METRICS_FILENAME
        metrics = _read_json(metrics_path)
        metrics["formula_version"] = "2"
        _write_json(metrics_path, metrics)
    else:
        assert mutate is not None
        mutate(manifest, None)
    _write_json(manifest_path, manifest)
    if a_text == "__SNAPSHOT__":
        a_text = _read_json(source / MANIFEST_FILENAME)["market_data"][
            "snapshot_id"
        ]

    before = (_file_snapshot(source), _file_snapshot(variant))
    _forbid_market_and_database(monkeypatch)

    assert cli.main(["compare", str(source), str(variant)]) == 0
    output = capsys.readouterr().out
    assert (_file_snapshot(source), _file_snapshot(variant)) == before
    assert "可比性：条件不同" in output
    assert f"[不同] {label}（{field}）：A={a_text}，B={b_text}" in output
    assert f"原因：{label}（{field}）不同：运行条件不一致" in output
    for metric in (
        "nav_total_return",
        "max_asset_drawdown_pct",
        "trade_count",
        "win_rate",
        "payoff_ratio",
        "sharpe",
    ):
        block = _metric_block(output, metric)
        assert "差值（B−A）：留空" in block
        assert "运行条件不同，不计算 B−A 差值" in block
        assert "差值（B−A）=" not in block
