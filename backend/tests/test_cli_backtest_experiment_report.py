"""回测 CLI ``experiment report`` 样本内与样本外分段报告测试（issue #95）。

隔离命令行实验覆盖：

- 只读关联冻结记录、样本内选择与全部样本外验证尝试，分段列出实际区间、会话数、
  参数、运行标识、行情快照、指标原值与单位；
- 区分未执行、失败、成功但零交易与成功有交易结果，保留短样本标记、无定义原因与
  真实零值；失败或未运行的段不编造指标；
- 两段独立展示：不计算跨区间差值、不拼接资金曲线、不作通过或淘汰判断；
- 断开行情库并禁止读取数据库 / 设置 / 策略登记表后仍可复盘；报告前后已发布记录
  与结果包字节保持不变；
- 失败路径覆盖未知来源、记录篡改、重复样本外记录与结果包快照不一致，拒绝且不写文件。
"""

from __future__ import annotations

import copy
import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from app.cli import backtest as cli
from app.domain.strategy_catalog import builtin_strategy_registry
from tests.test_cli_backtest import install_settings, seed_database
from tests.test_cli_backtest_experiment_freeze import (
    _freeze_args,
    _freeze_directories,
)
from tests.test_cli_backtest_experiment_oos import (
    _null_candidate_attribution,
    _oos_args,
    _oos_directories,
    _package_by_run_id,
    _prepare_probe_freeze,
    _preview_directories,
)
from tests.test_cli_backtest_experiment_preview import (
    DUAL_MA_ID,
    DUAL_MA_VERSION,
    _preview_args,
    write_preview_fixture,
)
from tests.test_cli_backtest_experiment_rank import _rank_registry
from tests.test_cli_backtest_experiment_run import (
    _experiment_run_args,
    _run_record_directories,
    _tree_snapshot,
)


def _report_args(
    experiment_root: Path,
    output_root: Path,
    *,
    freeze_id: str,
) -> list[str]:
    return [
        "experiment",
        "report",
        "--freeze-id",
        freeze_id,
        "--experiment-root",
        str(experiment_root),
        "--output-root",
        str(output_root),
    ]


@pytest.fixture
def report_context(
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


def _forbidden(*_args: Any, **_kwargs: Any) -> Any:
    raise AssertionError("分段报告不得访问行情库、数据库、设置或策略登记表")


def _prepare_dual_ma_freeze(
    market_root: Path,
    experiment_root: Path,
    output_root: Path,
) -> dict[str, Any]:
    assert (
        cli.main(
            _preview_args(
                market_root,
                experiment_root,
                strategy_id=DUAL_MA_ID,
                strategy_version=DUAL_MA_VERSION,
                candidates=("fast_period=2", "slow_period=3"),
                lookback_bars="6",
                in_sample_end="2024-01-10",
                out_of_sample_start="2024-01-21",
                out_of_sample_end="2024-01-22",
                target_metric="trade_count",
                sort_direction="desc",
            )
        )
        == 0
    )
    preview_payload = json.loads(
        (_preview_directories(experiment_root)[0] / "experiment.json").read_text(
            encoding="utf-8"
        )
    )
    assert (
        cli.main(
            _experiment_run_args(
                market_root,
                experiment_root,
                output_root,
                experiment_id=preview_payload["experiment_id"],
            )
        )
        == 0
    )
    run_payload = _run_record_directories(experiment_root)[0][1]
    assert (
        cli.main(
            _freeze_args(
                experiment_root,
                output_root,
                experiment_run_id=run_payload["experiment_run_id"],
                ordinal=1,
            )
        )
        == 0
    )
    return _freeze_directories(experiment_root)[0][1]


def _assert_forbidden_absent(output: str) -> None:
    for forbidden in ("差值", "通过", "淘汰", "资金曲线"):
        assert forbidden not in output


def test_report_success_segments_offline_and_preserves_packages(
    report_context: tuple[Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, output_root = report_context
    _, run_payload, freeze_payload = _prepare_probe_freeze(
        market_root,
        experiment_root,
        output_root,
        out_of_sample_end="2024-01-19",
    )
    assert (
        cli.main(
            _oos_args(
                experiment_root,
                output_root,
                freeze_id=freeze_payload["freeze_id"],
                market_root=market_root,
            )
        )
        == 0
    )
    capsys.readouterr()
    oos_entries = _oos_directories(experiment_root)
    assert len(oos_entries) == 1
    oos_record = oos_entries[0][1]
    assert oos_record["status"] == "completed"
    in_sample_sessions = run_payload["interval"]["session_count"]
    out_of_sample_sessions = freeze_payload["intervals"]["out_of_sample"][
        "session_count"
    ]
    assert in_sample_sessions != out_of_sample_sessions
    before_experiment = _tree_snapshot(experiment_root)
    before_output = _tree_snapshot(output_root)

    # 断开行情库，并禁止报告触碰数据库设置、策略登记表或行情库入口。
    shutil.rmtree(market_root)
    monkeypatch.setattr(cli, "get_settings", _forbidden)
    monkeypatch.setattr(cli, "builtin_strategy_registry", _forbidden)
    monkeypatch.setattr(cli, "MarketStore", _forbidden)

    exit_code = cli.main(
        _report_args(
            experiment_root,
            output_root,
            freeze_id=freeze_payload["freeze_id"],
        )
    )

    assert exit_code == 0
    output = capsys.readouterr().out
    assert "样本内与样本外分段报告" in output
    assert "样本内段" in output
    assert "样本外验证段" in output
    assert f"冻结标识：{freeze_payload['freeze_id']}" in output
    assert "策略：rank-probe（版本 1）" in output
    assert "冻结所选参数：mode=2" in output
    assert "选择依据：依据样本内交易次数与风险特征显式选择该候选" in output
    assert "目标指标：trade_count（单位 count）" in output

    in_section, out_section = output.split(
        "========== 样本外验证段", 1
    )
    assert f"会话数：{in_sample_sessions}" in in_section
    assert f"会话数：{out_of_sample_sessions}" in out_section
    assert "序号 1：mode=1 → 已完成（成功，零交易）" in in_section
    assert (
        "序号 2：mode=2 → 已完成（成功，有交易）（冻结所选）"
        in in_section
    )
    assert "序号 3：mode=5 → 失败" in in_section
    assert "失败原因：模拟排序失败" in in_section
    assert "序号 4：mode=6 → 未执行（预览判定无效）" in in_section
    assert "字段 mode：" in in_section
    selected = next(
        item
        for item in run_payload["combinations"]
        if item["ordinal"] == 2
    )
    assert f"运行标识：{selected['run_id']}" in in_section
    assert f"行情快照：{selected['data_snapshot_id']}" in in_section
    assert (
        "trade_count=1；单位 "
        f"{selected['metrics']['metric_units']['trade_count']}"
        in in_section
    )
    assert "短样本标记：是" in in_section
    assert "样本外验证尝试 1/1" in out_section
    assert f"样本外运行记录标识：{oos_record['out_of_sample_run_id']}" in out_section
    assert f"运行标识：{oos_record['run_id']}" in out_section
    assert f"行情快照：{oos_record['data_snapshot_id']}" in out_section
    assert "状态：已完成（成功，有交易）" in out_section
    assert "平仓交易数：1" in out_section
    assert "短样本标记：是" in out_section
    assert "目标指标：trade_count=1；单位 count" in out_section
    _assert_forbidden_absent(output)
    assert _tree_snapshot(experiment_root) == before_experiment
    assert _tree_snapshot(output_root) == before_output


def test_report_oos_not_run_explicit_without_metrics(
    report_context: tuple[Path, Path, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, output_root = report_context
    _, _, freeze_payload = _prepare_probe_freeze(
        market_root, experiment_root, output_root
    )
    capsys.readouterr()
    before_experiment = _tree_snapshot(experiment_root)
    before_output = _tree_snapshot(output_root)

    exit_code = cli.main(
        _report_args(
            experiment_root,
            output_root,
            freeze_id=freeze_payload["freeze_id"],
        )
    )

    assert exit_code == 0
    output = capsys.readouterr().out
    _, out_section = output.split("========== 样本外验证段", 1)
    assert "未运行（尚无样本外验证记录）" in out_section
    assert "结果：无（未运行，不展示指标）" in out_section
    assert "样本外验证尝试" not in out_section
    assert "指标（原值）" not in out_section
    assert "运行标识：" not in out_section
    assert "行情快照：" not in out_section
    _assert_forbidden_absent(output)
    assert _tree_snapshot(experiment_root) == before_experiment
    assert _tree_snapshot(output_root) == before_output


def test_report_lists_success_then_failed_oos_attempts(
    report_context: tuple[Path, Path, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, output_root = report_context
    _, _, freeze_payload = _prepare_probe_freeze(
        market_root,
        experiment_root,
        output_root,
        out_of_sample_end="2024-01-19",
    )
    freeze_id = freeze_payload["freeze_id"]
    assert (
        cli.main(
            _oos_args(
                experiment_root,
                output_root,
                freeze_id=freeze_id,
                market_root=market_root,
            )
        )
        == 0
    )
    first_record = _oos_directories(experiment_root)[0][1]
    _null_candidate_attribution(market_root, 12)
    assert (
        cli.main(
            _oos_args(
                experiment_root,
                output_root,
                freeze_id=freeze_id,
                market_root=market_root,
            )
        )
        == 1
    )
    attempts = sorted(
        (payload for _, payload in _oos_directories(experiment_root)),
        key=lambda item: (item["created_at"], item["out_of_sample_run_id"]),
    )
    assert [item["status"] for item in attempts] == ["completed", "failed"]
    failed_record = next(
        item for item in attempts if item["status"] == "failed"
    )
    assert "ingest_batch_id" in failed_record["failure_reason"]
    capsys.readouterr()
    before_experiment = _tree_snapshot(experiment_root)
    before_output = _tree_snapshot(output_root)

    exit_code = cli.main(
        _report_args(
            experiment_root,
            output_root,
            freeze_id=freeze_id,
        )
    )

    assert exit_code == 0
    output = capsys.readouterr().out
    assert "样本外验证尝试 1/2" in output
    assert "样本外验证尝试 2/2" in output
    assert "状态：已完成（成功，有交易）" in output
    blocks = output.split("--- 样本外验证尝试 ")
    completed_block = next(
        block
        for block in blocks
        if first_record["out_of_sample_run_id"] in block
    )
    failed_block = next(
        block
        for block in blocks
        if failed_record["out_of_sample_run_id"] in block
    )
    assert f"运行标识：{first_record['run_id']}" in completed_block
    assert f"行情快照：{first_record['data_snapshot_id']}" in completed_block
    assert "指标（原值）" in completed_block
    assert "状态：失败" in failed_block
    assert f"失败原因：{failed_record['failure_reason']}" in failed_block
    assert "结果：无（失败尝试不展示指标）" in failed_block
    assert "指标（原值）" not in failed_block
    assert "运行标识：" not in failed_block
    assert "行情快照：" not in failed_block
    _assert_forbidden_absent(output)
    assert _tree_snapshot(experiment_root) == before_experiment
    assert _tree_snapshot(output_root) == before_output


def test_report_short_sample_zero_trades_and_undefined_metrics(
    report_context: tuple[Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, output_root = report_context
    monkeypatch.setattr(
        cli, "builtin_strategy_registry", builtin_strategy_registry
    )
    freeze_payload = _prepare_dual_ma_freeze(
        market_root, experiment_root, output_root
    )
    assert (
        cli.main(
            _oos_args(
                experiment_root,
                output_root,
                freeze_id=freeze_payload["freeze_id"],
                market_root=market_root,
            )
        )
        == 0
    )
    capsys.readouterr()
    record = _oos_directories(experiment_root)[0][1]
    assert record["status"] == "completed"
    metrics_payload = record["metrics"]
    assert metrics_payload["metrics"]["trade_count"] == 0
    win_rate_reason = metrics_payload["unavailable"]["win_rate"]
    win_rate_unit = metrics_payload["metric_units"]["win_rate"]
    trade_unit = metrics_payload["metric_units"]["trade_count"]
    before_experiment = _tree_snapshot(experiment_root)
    before_output = _tree_snapshot(output_root)

    exit_code = cli.main(
        _report_args(
            experiment_root,
            output_root,
            freeze_id=freeze_payload["freeze_id"],
        )
    )

    assert exit_code == 0
    output = capsys.readouterr().out
    in_section, out_section = output.split(
        "========== 样本外验证段", 1
    )
    assert (
        "会话数："
        f"{freeze_payload['intervals']['in_sample']['session_count']}"
        in in_section
    )
    assert f"会话数：{record['interval']['session_count']}" in out_section
    assert "会话数：2" in out_section
    assert "已完成（成功，零交易）" in out_section
    assert "平仓交易数：0" in out_section
    assert "短样本标记：是" in out_section
    assert f"trade_count=0；单位 {trade_unit}" in out_section
    assert (
        f"win_rate=null（{win_rate_reason}）；单位 {win_rate_unit}"
        in out_section
    )
    assert f"目标指标：trade_count=0；单位 {trade_unit}" in out_section
    assert "指标（原值）" in out_section
    _assert_forbidden_absent(output)
    assert _tree_snapshot(experiment_root) == before_experiment
    assert _tree_snapshot(output_root) == before_output


def test_report_rejects_tampered_duplicate_and_unknown_sources_without_writes(
    report_context: tuple[Path, Path, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, output_root = report_context
    _, _, freeze_payload = _prepare_probe_freeze(
        market_root, experiment_root, output_root
    )
    freeze_id = freeze_payload["freeze_id"]
    assert (
        cli.main(
            _oos_args(
                experiment_root,
                output_root,
                freeze_id=freeze_id,
                market_root=market_root,
            )
        )
        == 0
    )
    capsys.readouterr()
    oos_directory, oos_payload = _oos_directories(experiment_root)[0]
    record_path = oos_directory / "experiment-out-of-sample-run.json"
    original_record = record_path.read_bytes()
    before_output = _tree_snapshot(output_root)

    # 未知冻结标识：拒绝且不改写任何文件。
    before_experiment = _tree_snapshot(experiment_root)
    assert (
        cli.main(
            _report_args(
                experiment_root,
                output_root,
                freeze_id="0" * 32,
            )
        )
        == 1
    )
    assert "失败：" in capsys.readouterr().err
    assert _tree_snapshot(experiment_root) == before_experiment
    assert _tree_snapshot(output_root) == before_output

    # 已发布记录损坏不能静默降级成“未运行”。
    for invalid in (b"{", b"null", b"{}", b"\xff"):
        record_path.write_bytes(invalid)
        damaged = _tree_snapshot(experiment_root)
        assert cli.main(_report_args(experiment_root, output_root, freeze_id=freeze_id)) == 1
        output = capsys.readouterr()
        assert "样本外" in output.err and "未运行" not in output.out
        assert _tree_snapshot(experiment_root) == damaged
        assert _tree_snapshot(output_root) == before_output
    record_path.write_bytes(original_record)

    # 样本外记录参数被篡改：记录仍可解析，但与冻结参数不一致，拒绝。
    tampered = copy.deepcopy(oos_payload)
    tampered["parameters"]["mode"] = 1
    record_path.write_text(
        json.dumps(
            tampered,
            ensure_ascii=False,
            sort_keys=True,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    tampered_tree = _tree_snapshot(experiment_root)
    assert (
        cli.main(
            _report_args(
                experiment_root,
                output_root,
                freeze_id=freeze_id,
            )
        )
        == 1
    )
    assert "参数" in capsys.readouterr().err
    assert _tree_snapshot(experiment_root) == tampered_tree
    assert _tree_snapshot(output_root) == before_output

    # 还原记录后复制同一记录标识到另一目录：标识冲突，拒绝。
    record_path.write_bytes(original_record)
    duplicate = experiment_root / "duplicate-oos-record"
    shutil.copytree(oos_directory, duplicate)
    duplicated_tree = _tree_snapshot(experiment_root)
    assert (
        cli.main(
            _report_args(
                experiment_root,
                output_root,
                freeze_id=freeze_id,
            )
        )
        == 1
    )
    conflict_error = capsys.readouterr().err
    assert "冲突" in conflict_error or "重复" in conflict_error
    assert _tree_snapshot(experiment_root) == duplicated_tree
    assert _tree_snapshot(output_root) == before_output
    shutil.rmtree(duplicate)

    # 样本外结果包行情快照被篡改：与记录不一致，拒绝且不改写。
    package_directory, manifest, _ = _package_by_run_id(
        output_root, oos_payload["run_id"]
    )
    manifest_path = package_directory / "manifest.json"
    original_manifest = manifest_path.read_bytes()
    tampered_manifest = copy.deepcopy(manifest)
    tampered_manifest["market_data"]["snapshot_id"] = "f" * 64
    manifest_path.write_text(
        json.dumps(
            tampered_manifest,
            ensure_ascii=False,
            sort_keys=True,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    tampered_output_tree = _tree_snapshot(output_root)
    tampered_experiment_tree = _tree_snapshot(experiment_root)
    assert (
        cli.main(
            _report_args(
                experiment_root,
                output_root,
                freeze_id=freeze_id,
            )
        )
        == 1
    )
    snapshot_error = capsys.readouterr().err
    assert "快照" in snapshot_error
    assert _tree_snapshot(experiment_root) == tampered_experiment_tree
    assert _tree_snapshot(output_root) == tampered_output_tree
    manifest_path.write_bytes(original_manifest)


def test_report_rejects_tampered_in_sample_package(
    report_context: tuple[Path, Path, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, output_root = report_context
    _, run_payload, freeze_payload = _prepare_probe_freeze(
        market_root, experiment_root, output_root
    )
    selected = next(
        item
        for item in run_payload["combinations"]
        if item["ordinal"] == freeze_payload["in_sample_result"]["ordinal"]
    )
    package_directory, manifest, _ = _package_by_run_id(
        output_root, selected["run_id"]
    )
    manifest_path = package_directory / "manifest.json"
    tampered = copy.deepcopy(manifest)
    tampered["market_data"]["snapshot_id"] = "e" * 64
    manifest_path.write_text(
        json.dumps(
            tampered,
            ensure_ascii=False,
            sort_keys=True,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    capsys.readouterr()
    before_experiment = _tree_snapshot(experiment_root)
    before_output = _tree_snapshot(output_root)

    exit_code = cli.main(
        _report_args(
            experiment_root,
            output_root,
            freeze_id=freeze_payload["freeze_id"],
        )
    )

    assert exit_code == 1
    error = capsys.readouterr().err
    assert "失败：" in error
    assert "快照" in error
    assert _tree_snapshot(experiment_root) == before_experiment
    assert _tree_snapshot(output_root) == before_output
