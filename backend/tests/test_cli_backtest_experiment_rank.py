"""回测 CLI ``experiment rank`` 样本内指标排序与快照一致性测试（issue #92）。

隔离命令行实验覆盖：

- 按目标指标与指定方向使用原数值精度排序，同值按规范化参数顺序稳定展示；
- 仅已完成且目标指标有定义的组合参与排序，真实零值正常参与；失败、未执行与
  指标无定义的组合保留原状态与排除原因；
- 结果包行情快照 / 固定运行条件 / 运行环境 / 指标记录发生变化时列明异常并停止
  跨条件排序，不静默删除不匹配项；没有可选组合时明确说明且不自动选择备用参数；
- 只修改样本外价格时，样本内指标与排序保持不变；已发布记录与结果包只读不变；
- 未知、损坏与重复运行记录拒绝执行且不产生任何写入。
"""

from __future__ import annotations

import json
import re
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb
import pytest

from app.cli import backtest as cli
from app.domain.enums import Interval
from app.domain.strategy import Action, Close, Observation, Open
from app.domain.strategy_registry import (
    StrategyDescriptor,
    StrategyParameterSpec,
    StrategyParameterType,
    StrategyRegistry,
)
from tests.test_cli_backtest import KEY, install_settings, seed_database
from tests.test_cli_backtest_experiment_preview import (
    _preview_args,
    write_preview_fixture,
)
from tests.test_cli_backtest_experiment_run import (
    _experiment_run_args,
    _result_directories,
    _run_record_directories,
    _tree_snapshot,
)

PROBE_ID = "rank-probe"
PROBE_VERSION = "1"


class _RankPolicy:
    """按 mode 产生不同平仓交易笔数的测试策略；mode=5 触发失败。"""

    def __init__(self, mode: int) -> None:
        self.mode = mode
        self.opens_emitted = 0

    def __call__(self, observation: Observation) -> Action:
        assert isinstance(observation, Observation)
        if self.mode == 5:
            raise RuntimeError("模拟排序失败")
        closes: list[Close] = []
        for lot in observation.positions:
            if lot.entry_time < observation.as_of:
                closes.append(Close(lot_id=lot.lot_id))
        opens: list[Open] = []
        max_trades = {1: 0, 2: 1, 3: 1, 4: 2}.get(self.mode, 0)
        if (
            not observation.positions
            and not closes
            and self.opens_emitted < max_trades
        ):
            window = observation.features[KEY]
            close_price = window.bars[-1].close
            opens.append(
                Open(
                    instrument_key=KEY,
                    stop_price=close_price - Decimal("3"),
                )
            )
            self.opens_emitted += 1
        return Action(closes=tuple(closes), opens=tuple(opens))


def _rank_registry() -> StrategyRegistry:
    descriptor = StrategyDescriptor(
        strategy_id=PROBE_ID,
        version=PROBE_VERSION,
        purpose="测试：按 mode 产生不同指标与失败状态",
        interval=Interval.DAILY,
        minimum_lookback_bars=1,
        parameters=(
            StrategyParameterSpec(
                name="mode",
                value_type=StrategyParameterType.INTEGER,
                required=True,
                description="模式 1..5：1/2/3/4 对应交易笔数 0/1/1/2，5 失败",
                minimum=1,
                maximum=5,
            ),
        ),
    )

    def factory(context: Any) -> _RankPolicy:
        mode = context.parameters["mode"]
        assert isinstance(mode, int)
        return _RankPolicy(mode)

    registry = StrategyRegistry()
    registry.register(descriptor, factory=factory)
    return registry


def _rank_args(
    experiment_root: Path,
    output_root: Path,
    *,
    experiment_run_id: str,
) -> list[str]:
    return [
        "experiment",
        "rank",
        "--experiment-run-id",
        experiment_run_id,
        "--experiment-root",
        str(experiment_root),
        "--output-root",
        str(output_root),
    ]


def _prepare_run(
    market_root: Path,
    experiment_root: Path,
    output_root: Path,
    *,
    candidates: tuple[str, ...] = ("mode=1,2,3,4,5,6",),
    target_metric: str = "trade_count",
    sort_direction: str = "desc",
) -> dict[str, Any]:
    preview_code = cli.main(
        _preview_args(
            market_root,
            experiment_root,
            strategy_id=PROBE_ID,
            strategy_version=PROBE_VERSION,
            candidates=candidates,
            lookback_bars="1",
            target_metric=target_metric,
            sort_direction=sort_direction,
        )
    )
    assert preview_code == 0
    preview_entries = [
        entry
        for entry in sorted(experiment_root.iterdir())
        if entry.is_dir()
        and not entry.name.startswith(".")
        and (entry / "experiment.json").is_file()
    ]
    assert len(preview_entries) == 1
    preview_payload = json.loads(
        (preview_entries[0] / "experiment.json").read_text(encoding="utf-8")
    )
    cli.main(
        _experiment_run_args(
            market_root,
            experiment_root,
            output_root,
            experiment_id=preview_payload["experiment_id"],
        )
    )
    entries = _run_record_directories(experiment_root)
    assert len(entries) == 1
    return entries[0][1]


def _ranked_modes(output: str) -> list[int]:
    modes: list[int] = []
    for line in output.splitlines():
        if not line.lstrip().startswith("第 "):
            continue
        match = re.search(r"mode=(\d+)", line)
        assert match is not None, line
        modes.append(int(match.group(1)))
    return modes


def _package_by_run_id(output_root: Path) -> dict[str, Path]:
    packages: dict[str, Path] = {}
    for directory in _result_directories(output_root):
        manifest = json.loads(
            (directory / "manifest.json").read_text(encoding="utf-8")
        )
        packages[manifest["run_id"]] = directory
    return packages


def _completed_by_mode(record: dict[str, Any]) -> dict[int, dict[str, Any]]:
    return {
        item["parameters"]["mode"]: item
        for item in record["combinations"]
        if item["status"] == "completed"
    }


def _assert_tree_read_only(
    experiment_root: Path,
    output_root: Path,
    before_experiment: dict[str, dict[str, bytes]],
    before_output: dict[str, dict[str, bytes]],
) -> None:
    assert _tree_snapshot(experiment_root) == before_experiment
    assert _tree_snapshot(output_root) == before_output


def _rewrite_out_of_sample_prices(market_root: Path) -> None:
    """只改写样本外（2024-01-11 起）候选标的的价格列，保留批次归属。"""
    path = market_root / "d" / "ts_major" / "data.parquet"
    temp = market_root / "d" / "ts_major" / "data.out-of-sample.parquet"
    connection = duckdb.connect()
    try:
        connection.execute(
            "CREATE TABLE rows AS SELECT * FROM read_parquet(?)",
            [str(path)],
        )
        connection.execute(
            """
            UPDATE rows
            SET close = 500.25,
                open = 500.15,
                high = 500.55,
                low = 500.05,
                amount = 500.25 * volume
            WHERE symbol = '600000'
              AND ts >= TIMESTAMP '2024-01-11 00:00:00'
            """
        )
        connection.execute(
            "COPY rows TO ? (FORMAT PARQUET)", [str(temp)]
        )
    finally:
        connection.close()
    temp.replace(path)


@pytest.fixture
def rank_context(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Path, Path, Path]:
    market_root = tmp_path / "market"
    write_preview_fixture(market_root)
    url = seed_database(tmp_path)
    install_settings(monkeypatch, database_url=url, market_root=market_root)
    registry = _rank_registry()
    monkeypatch.setattr(cli, "builtin_strategy_registry", lambda: registry)
    return market_root, tmp_path / "experiments", tmp_path / "results"


# ------------------------------------------------------------------ 排序语义


@pytest.mark.parametrize(
    ("direction", "expected_modes"),
    [("desc", [4, 2, 3, 1]), ("asc", [1, 2, 3, 4])],
)
def test_rank_directions_precision_ties_zero_and_exclusions(
    rank_context: tuple[Path, Path, Path],
    capsys: pytest.CaptureFixture[str],
    direction: str,
    expected_modes: list[int],
) -> None:
    market_root, experiment_root, output_root = rank_context
    record = _prepare_run(
        market_root,
        experiment_root,
        output_root,
        target_metric="trade_count",
        sort_direction=direction,
    )
    capsys.readouterr()
    before_experiment = _tree_snapshot(experiment_root)
    before_output = _tree_snapshot(output_root)

    exit_code = cli.main(
        _rank_args(
            experiment_root,
            output_root,
            experiment_run_id=record["experiment_run_id"],
        )
    )

    assert exit_code == 0
    output = capsys.readouterr().out
    assert "样本内指标排序" in output
    assert f"运行记录标识：{record['experiment_run_id']}" in output
    assert "目标指标：trade_count（单位 count）" in output
    expected_label = "asc（升序）" if direction == "asc" else "desc（降序）"
    assert f"排序方向：{expected_label}" in output
    assert _ranked_modes(output) == expected_modes
    # 并列值（mode=2 与 mode=3 同为 1 笔）在两个方向都按规范化参数升序展示。
    assert _ranked_modes(output).index(2) + 1 == _ranked_modes(output).index(3)
    # 真实零值正常参与排序，不会被当成缺失或无定义。
    assert "mode=1；trade_count=0" in output
    # 失败与预览无效组合保留原状态与排除原因。
    assert "序号 5：mode=5 → 失败" in output
    assert "排除原因：模拟排序失败" in output
    assert "序号 6：mode=6 → 未执行（预览判定无效）" in output
    assert "字段 mode" in output
    assert "没有可选组合" not in output
    assert "已停止跨条件排序" not in output
    _assert_tree_read_only(
        experiment_root, output_root, before_experiment, before_output
    )


def test_rank_excludes_undefined_metric_and_shows_raw_decimal_precision(
    rank_context: tuple[Path, Path, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, output_root = rank_context
    record = _prepare_run(
        market_root,
        experiment_root,
        output_root,
        target_metric="win_rate",
        sort_direction="desc",
    )
    capsys.readouterr()
    before_experiment = _tree_snapshot(experiment_root)
    before_output = _tree_snapshot(output_root)

    exit_code = cli.main(
        _rank_args(
            experiment_root,
            output_root,
            experiment_run_id=record["experiment_run_id"],
        )
    )

    assert exit_code == 0
    output = capsys.readouterr().out
    # mode=2/3/4 胜率同为 1，按规范化参数升序稳定展示；mode=1 无定义被排除。
    assert _ranked_modes(output) == [2, 3, 4]
    assert "目标指标：win_rate" in output
    assert "序号 1：mode=1 → 已完成" in output
    assert "排除原因：没有平仓交易，胜率分母为 0" in output
    assert "序号 5：mode=5 → 失败" in output
    assert "排除原因：模拟排序失败" in output
    assert "序号 6：mode=6 → 未执行（预览判定无效）" in output
    assert "字段 mode" in output
    _assert_tree_read_only(
        experiment_root, output_root, before_experiment, before_output
    )


def test_rank_uses_unrounded_decimal_values_from_packages(
    rank_context: tuple[Path, Path, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, output_root = rank_context
    record = _prepare_run(
        market_root,
        experiment_root,
        output_root,
        target_metric="nav_total_return",
        sort_direction="desc",
    )
    completed = _completed_by_mode(record)
    expected_values = {
        mode: item["metrics"]["metrics"]["nav_total_return"]
        for mode, item in completed.items()
    }
    capsys.readouterr()

    exit_code = cli.main(
        _rank_args(
            experiment_root,
            output_root,
            experiment_run_id=record["experiment_run_id"],
        )
    )

    assert exit_code == 0
    output = capsys.readouterr().out
    assert set(_ranked_modes(output)) == {1, 2, 3, 4}
    for mode in (1, 2, 3, 4):
        expected = expected_values[mode]
        assert isinstance(expected, str)
        assert f"mode={mode}；nav_total_return={expected}" in output
    assert "mode=1；nav_total_return=0" in output


def test_rank_all_unselectable_reports_no_fallback(
    rank_context: tuple[Path, Path, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, output_root = rank_context
    record = _prepare_run(
        market_root,
        experiment_root,
        output_root,
        candidates=("mode=1,5,6",),
        target_metric="win_rate",
        sort_direction="desc",
    )
    capsys.readouterr()
    before_experiment = _tree_snapshot(experiment_root)
    before_output = _tree_snapshot(output_root)

    exit_code = cli.main(
        _rank_args(
            experiment_root,
            output_root,
            experiment_run_id=record["experiment_run_id"],
        )
    )

    assert exit_code == 1
    output = capsys.readouterr().out
    assert _ranked_modes(output) == []
    assert "没有可选组合：没有已完成且目标指标有定义的组合" in output
    assert "不会自动选择备用参数" in output
    assert "序号 1：mode=1 → 已完成" in output
    assert "排除原因：没有平仓交易，胜率分母为 0" in output
    assert "序号 2：mode=5 → 失败" in output
    assert "排除原因：模拟排序失败" in output
    assert "序号 3：mode=6 → 未执行（预览判定无效）" in output
    assert "字段 mode" in output
    assert "已停止跨条件排序" not in output
    _assert_tree_read_only(
        experiment_root, output_root, before_experiment, before_output
    )


# ------------------------------------------------------------------ 一致性异常


def test_rank_stops_on_snapshot_condition_environment_metric_and_record_changes(
    rank_context: tuple[Path, Path, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, output_root = rank_context
    record = _prepare_run(
        market_root,
        experiment_root,
        output_root,
        candidates=("mode=1,2,3,4,5,6",),
        target_metric="trade_count",
        sort_direction="desc",
    )
    completed = _completed_by_mode(record)
    packages = _package_by_run_id(output_root)
    target_directory = packages[completed[2]["run_id"]]
    manifest_path = target_directory / "manifest.json"
    original_manifest = manifest_path.read_bytes()
    run_record_path = next(
        directory / "experiment-run.json"
        for directory, _payload in _run_record_directories(experiment_root)
    )
    original_run_record = run_record_path.read_bytes()
    capsys.readouterr()

    def run_rank() -> tuple[int, str]:
        before_experiment = _tree_snapshot(experiment_root)
        before_output = _tree_snapshot(output_root)
        exit_code = cli.main(
            _rank_args(
                experiment_root,
                output_root,
                experiment_run_id=record["experiment_run_id"],
            )
        )
        captured = capsys.readouterr()
        _assert_tree_read_only(
            experiment_root,
            output_root,
            before_experiment,
            before_output,
        )
        return exit_code, captured.out

    def mutate_manifest(mutator: Any) -> None:
        payload = json.loads(original_manifest.decode("utf-8"))
        mutator(payload)
        manifest_path.write_text(
            json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2)
            + "\n",
            encoding="utf-8",
        )

    # 1) 结果包实际行情快照与运行记录不一致。
    mutate_manifest(
        lambda payload: payload["market_data"].__setitem__(
            "snapshot_id", "sha256:" + "f" * 64
        )
    )
    exit_code, output = run_rank()
    assert exit_code == 1
    assert "组合序号 2" in output
    assert "行情快照" in output
    assert "snapshot_mismatch" in output
    assert "已停止跨条件排序" in output
    assert _ranked_modes(output) == []
    assert "序号 5：mode=5 → 失败" in output
    assert "序号 6：mode=6 → 未执行（预览判定无效）" in output
    assert "组合统计：已完成 4 个；参与排序 0 个；未参与排序 2 个" in output
    manifest_path.write_bytes(original_manifest)

    # 2) 固定运行条件（lookback_bars）与运行记录不一致。
    mutate_manifest(
        lambda payload: payload.__setitem__("lookback_bars", 999)
    )
    exit_code, output = run_rank()
    assert exit_code == 1
    assert "固定运行条件不一致" in output
    assert "lookback_bars" in output
    assert "condition_mismatch" in output
    assert "已停止跨条件排序" in output
    assert _ranked_modes(output) == []
    manifest_path.write_bytes(original_manifest)

    # 3) 结果包运行环境（引擎版本）与首个结果包不一致。
    mutate_manifest(
        lambda payload: payload["engine"].__setitem__("version", "999")
    )
    exit_code, output = run_rank()
    assert exit_code == 1
    assert "运行环境" in output
    assert "environment_mismatch" in output
    assert "已停止跨条件排序" in output
    assert _ranked_modes(output) == []
    manifest_path.write_bytes(original_manifest)

    # 4) 结果包指标内容与运行记录保存的指标不一致。
    metrics_path = target_directory / "metrics.json"
    original_metrics = metrics_path.read_bytes()
    metrics_payload = json.loads(original_metrics.decode("utf-8"))
    metrics_payload["metrics"]["trade_count"] = 99
    metrics_path.write_text(
        json.dumps(
            metrics_payload, ensure_ascii=False, sort_keys=True, indent=2
        )
        + "\n",
        encoding="utf-8",
    )
    exit_code, output = run_rank()
    assert exit_code == 1
    assert "metrics.json" in output
    assert "metrics_mismatch" in output
    assert "已停止跨条件排序" in output
    assert _ranked_modes(output) == []
    metrics_path.write_bytes(original_metrics)

    # 5) 运行记录中已完成组合的行情快照不一致。
    record_payload = json.loads(original_run_record.decode("utf-8"))
    record_payload["combinations"][1]["data_snapshot_id"] = (
        "sha256:" + "e" * 64
    )
    run_record_path.write_text(
        json.dumps(
            record_payload, ensure_ascii=False, sort_keys=True, indent=2
        )
        + "\n",
        encoding="utf-8",
    )
    exit_code, output = run_rank()
    assert exit_code == 1
    assert "全局" in output
    assert "snapshot_conflict" in output
    assert "已完成组合记录的行情快照不一致" in output
    assert "已停止跨条件排序" in output
    assert _ranked_modes(output) == []
    run_record_path.write_bytes(original_run_record)

    # 6) 结果包缺失同样列明异常并停止，不静默删除其他组合。
    missing_root = experiment_root.parent / "missing-results"
    before_missing_exists = missing_root.exists()
    exit_code = cli.main(
        _rank_args(
            experiment_root,
            missing_root,
            experiment_run_id=record["experiment_run_id"],
        )
    )
    output = capsys.readouterr().out
    assert exit_code == 1
    assert "package_missing" in output
    assert "未找到运行标识" in output
    assert "已停止跨条件排序" in output
    assert _ranked_modes(output) == []
    assert missing_root.exists() is before_missing_exists


# ------------------------------------------------------------------ 样本外隔离


def test_only_out_of_sample_price_change_keeps_in_sample_ranking(
    rank_context: tuple[Path, Path, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, output_root = rank_context
    record = _prepare_run(
        market_root,
        experiment_root,
        output_root,
        candidates=("mode=1,2,3,4",),
        target_metric="trade_count",
        sort_direction="desc",
    )
    capsys.readouterr()
    first_exit = cli.main(
        _rank_args(
            experiment_root,
            output_root,
            experiment_run_id=record["experiment_run_id"],
        )
    )
    first_output = capsys.readouterr().out
    assert first_exit == 0
    assert _ranked_modes(first_output) == [4, 2, 3, 1]
    before_experiment = _tree_snapshot(experiment_root)
    before_output = _tree_snapshot(output_root)
    market_file = market_root / "d" / "ts_major" / "data.parquet"
    before_market = market_file.read_bytes()

    _rewrite_out_of_sample_prices(market_root)

    assert market_file.read_bytes() != before_market
    second_exit = cli.main(
        _rank_args(
            experiment_root,
            output_root,
            experiment_run_id=record["experiment_run_id"],
        )
    )
    second_output = capsys.readouterr().out
    assert second_exit == 0
    assert second_output == first_output
    assert _ranked_modes(second_output) == [4, 2, 3, 1]
    _assert_tree_read_only(
        experiment_root, output_root, before_experiment, before_output
    )
    # 结果包与运行记录内容未被改写，样本内已发布指标保持原值。
    assert _tree_snapshot(output_root) == before_output
    assert _tree_snapshot(experiment_root) == before_experiment


# ------------------------------------------------------------------ 发现与拒绝


def test_rank_rejects_unknown_corrupt_and_duplicate_run_records_without_writes(
    rank_context: tuple[Path, Path, Path],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, output_root = rank_context
    record = _prepare_run(
        market_root,
        experiment_root,
        output_root,
        candidates=("mode=1,2",),
        target_metric="trade_count",
        sort_direction="desc",
    )
    run_id = record["experiment_run_id"]
    capsys.readouterr()
    before_experiment = _tree_snapshot(experiment_root)
    before_output = _tree_snapshot(output_root)

    assert cli.main(
        _rank_args(
            experiment_root,
            output_root,
            experiment_run_id="0" * 32,
        )
    ) == 1
    assert "未知实验运行记录标识" in capsys.readouterr().err
    _assert_tree_read_only(
        experiment_root,
        output_root,
        before_experiment,
        before_output,
    )

    corrupt_root = tmp_path / "corrupt-experiments"
    corrupt_dir = corrupt_root / "corrupt"
    corrupt_dir.mkdir(parents=True)
    corrupt = json.loads(json.dumps(record))
    corrupt["schema_version"] = 2
    (corrupt_dir / "experiment-run.json").write_text(
        json.dumps(corrupt, ensure_ascii=False, sort_keys=True, indent=2)
        + "\n",
        encoding="utf-8",
    )
    before_corrupt = _tree_snapshot(corrupt_root)
    assert cli.main(
        _rank_args(
            corrupt_root,
            output_root,
            experiment_run_id=run_id,
        )
    ) == 1
    assert "schema_version" in capsys.readouterr().err
    assert _tree_snapshot(corrupt_root) == before_corrupt
    _assert_tree_read_only(
        experiment_root,
        output_root,
        before_experiment,
        before_output,
    )

    conflict_root = tmp_path / "conflict-experiments"
    for name in ("first", "second"):
        directory = conflict_root / name
        directory.mkdir(parents=True)
        (directory / "experiment-run.json").write_text(
            json.dumps(record, ensure_ascii=False, sort_keys=True, indent=2)
            + "\n",
            encoding="utf-8",
        )
    before_conflict = _tree_snapshot(conflict_root)
    assert cli.main(
        _rank_args(
            conflict_root,
            output_root,
            experiment_run_id=run_id,
        )
    ) == 1
    assert "实验运行记录标识冲突" in capsys.readouterr().err
    assert _tree_snapshot(conflict_root) == before_conflict
    _assert_tree_read_only(
        experiment_root,
        output_root,
        before_experiment,
        before_output,
    )


def test_rank_rejects_corrupted_package_and_preserves_other_packages(
    rank_context: tuple[Path, Path, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, output_root = rank_context
    record = _prepare_run(
        market_root,
        experiment_root,
        output_root,
        candidates=("mode=1,2,3",),
        target_metric="trade_count",
        sort_direction="desc",
    )
    completed = _completed_by_mode(record)
    packages = _package_by_run_id(output_root)
    corrupt_directory = packages[completed[2]["run_id"]]
    (corrupt_directory / "trades.jsonl").write_text(
        "not-json\n", encoding="utf-8"
    )
    capsys.readouterr()
    before_experiment = _tree_snapshot(experiment_root)
    before_output = _tree_snapshot(output_root)

    exit_code = cli.main(
        _rank_args(
            experiment_root,
            output_root,
            experiment_run_id=record["experiment_run_id"],
        )
    )

    assert exit_code == 1
    output = capsys.readouterr().out
    assert "组合序号 2" in output
    assert "package_corrupt" in output
    assert "已停止跨条件排序" in output
    assert _ranked_modes(output) == []
    _assert_tree_read_only(
        experiment_root, output_root, before_experiment, before_output
    )
