"""回测 CLI ``experiment interval-history`` 验证区间复用与调参追溯测试（issue #97）。

隔离命令行实验覆盖：

- 首次验证与独立的新区间标为未复用，列出相关实验与验证记录；
- 已有样本外结果后改变策略参数时另记新实验与冻结，保留原实验、冻结选择与验证
  尝试，同一区间改参复验标为已复用并列出相对前一验证的参数变化；
- 区分原配置失败重试与看过样本外结果后的改参复验；失败保持失败状态、不标成功，
  重试不抹掉区间使用事实，标记仅作研究提示、不阻止后续实验或调整排序；
- 进程重启后仍可只读查回历史；断开行情库并禁止设置 / 数据库 / 策略登记表后查询
  仍成功，查询前后全部已发布记录与结果包字节不变；
- 未知标识 / 非法筛选、损坏 / 重复 / 断链 / 篡改记录与实际会话不一致均拒绝且不写文件。
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from app.cli import backtest as cli
from app.services.backtest import (
    HISTORY_ATTEMPT_FAILURE_RETRY,
    HISTORY_ATTEMPT_FIRST_VALIDATION,
    HISTORY_ATTEMPT_PARAMETER_CHANGE_REVALIDATION,
    HISTORY_ATTEMPT_SAME_CONFIG_REVALIDATION,
    load_validation_interval_history,
)
from tests.test_cli_backtest import install_settings, seed_database
from tests.test_cli_backtest_experiment_freeze import (
    _freeze_args,
    _freeze_directories,
)
from tests.test_cli_backtest_experiment_oos import (
    _null_candidate_attribution,
    _oos_args,
    _oos_directories,
)
from tests.test_cli_backtest_experiment_preview import (
    _preview_args,
    write_preview_fixture,
)
from tests.test_cli_backtest_experiment_rank import (
    PROBE_ID,
    PROBE_VERSION,
    _rank_registry,
)
from tests.test_cli_backtest_experiment_retry import (
    _retry_args,
    _retry_directories,
)
from tests.test_cli_backtest_experiment_run import (
    _experiment_run_args,
    _run_record_directories,
    _tree_snapshot,
)


def _preview_directories(experiment_root: Path) -> list[Path]:
    if not experiment_root.exists():
        return []
    return [
        entry
        for entry in sorted(experiment_root.iterdir())
        if entry.is_dir()
        and not entry.name.startswith(".")
        and (entry / "experiment.json").is_file()
    ]


def _history_args(
    experiment_root: Path,
    *,
    freeze_id: str | None = None,
    out_of_sample_start: str | None = None,
    out_of_sample_end: str | None = None,
) -> list[str]:
    args = [
        "experiment",
        "interval-history",
        "--experiment-root",
        str(experiment_root),
    ]
    if freeze_id is not None:
        args.extend(["--freeze-id", freeze_id])
    if out_of_sample_start is not None:
        args.extend(["--out-of-sample-start", out_of_sample_start])
    if out_of_sample_end is not None:
        args.extend(["--out-of-sample-end", out_of_sample_end])
    return args


@pytest.fixture
def history_context(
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


def _prepare_probe_experiment(
    market_root: Path,
    experiment_root: Path,
    output_root: Path,
    *,
    candidates: tuple[str, ...] = ("mode=1,2,5,6",),
    ordinal: int = 2,
    in_sample_start: str = "2024-01-01",
    in_sample_end: str = "2024-01-10",
    out_of_sample_start: str = "2024-01-11",
    out_of_sample_end: str = "2024-01-22",
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    before_previews = set(_preview_directories(experiment_root))
    assert (
        cli.main(
            _preview_args(
                market_root,
                experiment_root,
                strategy_id=PROBE_ID,
                strategy_version=PROBE_VERSION,
                candidates=candidates,
                lookback_bars="1",
                in_sample_start=in_sample_start,
                in_sample_end=in_sample_end,
                out_of_sample_start=out_of_sample_start,
                out_of_sample_end=out_of_sample_end,
                target_metric="trade_count",
                sort_direction="desc",
            )
        )
        == 0
    )
    new_previews = [
        directory
        for directory in _preview_directories(experiment_root)
        if directory not in before_previews
    ]
    assert len(new_previews) == 1
    preview_payload = json.loads(
        (new_previews[0] / "experiment.json").read_text(encoding="utf-8")
    )
    before_runs = {
        payload["experiment_run_id"]
        for _, payload in _run_record_directories(experiment_root)
    } if experiment_root.exists() else set()
    run_code = cli.main(
        _experiment_run_args(
            market_root,
            experiment_root,
            output_root,
            experiment_id=preview_payload["experiment_id"],
        )
    )
    assert run_code in (0, 1)
    new_runs = [
        payload
        for _, payload in _run_record_directories(experiment_root)
        if payload["experiment_run_id"] not in before_runs
    ]
    assert len(new_runs) == 1
    run_payload = new_runs[0]
    before_freezes = {
        payload["freeze_id"]
        for _, payload in _freeze_directories(experiment_root)
    } if experiment_root.exists() else set()
    assert (
        cli.main(
            _freeze_args(
                experiment_root,
                output_root,
                experiment_run_id=run_payload["experiment_run_id"],
                ordinal=ordinal,
            )
        )
        == 0
    )
    new_freezes = [
        payload
        for _, payload in _freeze_directories(experiment_root)
        if payload["freeze_id"] not in before_freezes
    ]
    assert len(new_freezes) == 1
    return preview_payload, run_payload, new_freezes[0]


def _run_oos_new(
    experiment_root: Path,
    output_root: Path,
    market_root: Path,
    *,
    freeze_id: str,
    expected_code: int = 0,
) -> dict[str, Any]:
    before = {
        payload["out_of_sample_run_id"]
        for _, payload in _oos_directories(experiment_root)
    } if experiment_root.exists() else set()
    assert (
        cli.main(
            _oos_args(
                experiment_root,
                output_root,
                freeze_id=freeze_id,
                market_root=market_root,
            )
        )
        == expected_code
    )
    new_records = [
        payload
        for _, payload in _oos_directories(experiment_root)
        if payload["out_of_sample_run_id"] not in before
    ]
    assert len(new_records) == 1
    return new_records[0]


def _forbidden(*_args: Any, **_kwargs: Any) -> Any:
    raise AssertionError(
        "验证区间历史查询不得访问行情库、数据库、设置或策略登记表"
    )


def _block(output: str, marker: str) -> str:
    for chunk in output.split("  --- "):
        if marker in chunk:
            return chunk
    raise AssertionError(f"输出中未找到包含 {marker!r} 的区块")


def _assert_unchanged(
    before_experiment: dict[str, dict[str, bytes]],
    before_output: dict[str, dict[str, bytes]],
    experiment_root: Path,
    output_root: Path,
) -> None:
    assert _tree_snapshot(experiment_root) == before_experiment
    assert _tree_snapshot(output_root) == before_output


def test_first_validation_and_independent_interval_not_reused(
    history_context: tuple[Path, Path, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, output_root = history_context
    first_preview, _first_run, first_freeze = _prepare_probe_experiment(
        market_root,
        experiment_root,
        output_root,
        in_sample_end="2024-01-05",
        out_of_sample_start="2024-01-08",
        out_of_sample_end="2024-01-12",
    )
    first_oos = _run_oos_new(
        experiment_root,
        output_root,
        market_root,
        freeze_id=first_freeze["freeze_id"],
    )
    assert first_oos["status"] == "completed"
    capsys.readouterr()
    before_experiment = _tree_snapshot(experiment_root)
    before_output = _tree_snapshot(output_root)

    assert cli.main(_history_args(experiment_root)) == 0
    output = capsys.readouterr().out
    assert "验证区间复用与调参追溯" in output
    assert "筛选条件：全部验证区间" in output
    assert "验证区间 1/1：2024-01-08 → 2024-01-12" in output
    assert "区间复用标记：未复用" in output
    assert "是否已复用：否" in output
    assert "冻结记录数：1；独立样本外验证次数：1；原配置失败重试次数：0" in output
    assert f"冻结标识：{first_freeze['freeze_id']}" in output
    assert f"预览实验标识：{first_preview['experiment_id']}" in output
    assert f"尝试标识：{first_oos['out_of_sample_run_id']}" in output
    assert f"运行标识：{first_oos['run_id']}" in output
    assert f"行情快照：{first_oos['data_snapshot_id']}" in output
    assert "复验分类：首次验证" in output
    assert "状态：已完成" in output
    hint = "不自动禁止实验、不调整排序、不替研究者作出取舍"
    assert hint in output
    _assert_unchanged(
        before_experiment, before_output, experiment_root, output_root
    )

    second_preview, _second_run, second_freeze = _prepare_probe_experiment(
        market_root,
        experiment_root,
        output_root,
        in_sample_end="2024-01-10",
        out_of_sample_start="2024-01-16",
        out_of_sample_end="2024-01-22",
    )
    second_oos = _run_oos_new(
        experiment_root,
        output_root,
        market_root,
        freeze_id=second_freeze["freeze_id"],
    )
    assert second_oos["status"] == "completed"
    assert second_preview["experiment_id"] != first_preview["experiment_id"]
    assert second_freeze["freeze_id"] != first_freeze["freeze_id"]
    capsys.readouterr()
    before_experiment = _tree_snapshot(experiment_root)
    before_output = _tree_snapshot(output_root)

    assert cli.main(_history_args(experiment_root)) == 0
    output = capsys.readouterr().out
    assert "验证区间 1/2：2024-01-08 → 2024-01-12" in output
    assert "验证区间 2/2：2024-01-16 → 2024-01-22" in output
    sections = output.split("========== 验证区间 ")[1:]
    assert len(sections) == 2
    first_section, second_section = sections
    assert "区间复用标记：未复用" in first_section
    assert "是否已复用：否" in first_section
    assert "复验分类：首次验证" in first_section
    assert first_freeze["freeze_id"] in first_section
    assert second_freeze["freeze_id"] not in first_section
    assert "区间复用标记：未复用" in second_section
    assert "是否已复用：否" in second_section
    assert "复验分类：首次验证" in second_section
    assert second_freeze["freeze_id"] in second_section
    assert first_freeze["freeze_id"] not in second_section

    # 按冻结标识或显式区间筛选都只返回该区间，但保留其全部相关记录。
    assert (
        cli.main(
            _history_args(
                experiment_root, freeze_id=first_freeze["freeze_id"]
            )
        )
        == 0
    )
    filtered = capsys.readouterr().out
    assert "筛选条件：冻结标识" in filtered
    assert "验证区间 1/1：2024-01-08 → 2024-01-12" in filtered
    assert first_freeze["freeze_id"] in filtered
    assert second_freeze["freeze_id"] not in filtered
    assert (
        cli.main(
            _history_args(
                experiment_root,
                out_of_sample_start="2024-01-16",
                out_of_sample_end="2024-01-22",
            )
        )
        == 0
    )
    filtered = capsys.readouterr().out
    assert "筛选条件：验证区间 2024-01-16 → 2024-01-22" in filtered
    assert "验证区间 1/1：2024-01-16 → 2024-01-22" in filtered
    assert second_oos["out_of_sample_run_id"] in filtered
    assert first_oos["out_of_sample_run_id"] not in filtered
    _assert_unchanged(
        before_experiment, before_output, experiment_root, output_root
    )


def test_parameter_change_revalidation_marked_reused_and_keeps_history(
    history_context: tuple[Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, output_root = history_context
    first_preview, _first_run, first_freeze = _prepare_probe_experiment(
        market_root, experiment_root, output_root
    )
    first_oos = _run_oos_new(
        experiment_root,
        output_root,
        market_root,
        freeze_id=first_freeze["freeze_id"],
    )
    assert first_oos["status"] == "completed"
    before_experiment = _tree_snapshot(experiment_root)
    before_output = _tree_snapshot(output_root)

    # 看过样本外结果后再调参：必须另记新实验、新运行、新冻结与新验证。
    second_preview, _second_run, second_freeze = _prepare_probe_experiment(
        market_root,
        experiment_root,
        output_root,
        candidates=("mode=1,3,5,6",),
        ordinal=2,
    )
    second_oos = _run_oos_new(
        experiment_root,
        output_root,
        market_root,
        freeze_id=second_freeze["freeze_id"],
    )
    assert second_oos["status"] == "completed"
    assert second_preview["experiment_id"] != first_preview["experiment_id"]
    assert second_freeze["freeze_id"] != first_freeze["freeze_id"]
    assert second_oos["out_of_sample_run_id"] != first_oos["out_of_sample_run_id"]
    assert second_freeze["parameters"] == {"mode": 3}
    assert first_freeze["parameters"] == {"mode": 2}
    after_experiment = _tree_snapshot(experiment_root)
    after_output = _tree_snapshot(output_root)
    # 旧记录与旧结果包按目录逐字节保留，只新增独立目录。
    for name, files in before_experiment.items():
        assert after_experiment[name] == files
    for name, files in before_output.items():
        assert after_output[name] == files
    assert len(after_experiment) > len(before_experiment)
    assert len(after_output) > len(before_output)
    capsys.readouterr()
    before_experiment = after_experiment
    before_output = after_output

    # 断开行情库并禁止设置 / 策略登记表 / 行情库入口，只读查询仍成功。
    shutil.rmtree(market_root)
    monkeypatch.setattr(cli, "get_settings", _forbidden)
    monkeypatch.setattr(cli, "builtin_strategy_registry", _forbidden)
    monkeypatch.setattr(cli, "MarketStore", _forbidden)

    assert (
        cli.main(
            _history_args(
                experiment_root, freeze_id=second_freeze["freeze_id"]
            )
        )
        == 0
    )
    output = capsys.readouterr().out
    assert "验证区间 1/1：2024-01-11 → 2024-01-22" in output
    assert "区间复用标记：已复用" in output
    assert "是否已复用：是" in output
    assert "冻结记录数：2；独立样本外验证次数：2；原配置失败重试次数：0" in output
    assert first_preview["experiment_id"] in output
    assert second_preview["experiment_id"] in output
    assert first_freeze["freeze_id"] in output
    assert second_freeze["freeze_id"] in output
    assert "策略：rank-probe（版本 1）" in output
    assert "参数 max_period" not in output

    freeze_one = _block(output, "冻结记录 1/2")
    assert first_freeze["freeze_id"] in freeze_one
    assert "复验分类：首次验证" in freeze_one
    assert "参数 mode" not in freeze_one
    freeze_two = _block(output, "冻结记录 2/2")
    assert second_freeze["freeze_id"] in freeze_two
    assert "复验分类：看过样本外结果后的改参复验" in freeze_two
    assert "是否在已有已完成样本外结果后复验：是" in freeze_two
    assert "参数 mode: 2 → 3" in freeze_two

    attempt_one = _block(output, "尝试记录 1/2")
    assert first_oos["out_of_sample_run_id"] in attempt_one
    assert "复验分类：首次验证" in attempt_one
    assert "状态：已完成" in attempt_one
    assert f"运行标识：{first_oos['run_id']}" in attempt_one
    attempt_two = _block(output, "尝试记录 2/2")
    assert second_oos["out_of_sample_run_id"] in attempt_two
    assert "复验分类：看过样本外结果后的改参复验" in attempt_two
    assert "参数 mode: 2 → 3" in attempt_two
    assert "状态：已完成" in attempt_two
    assert f"运行标识：{second_oos['run_id']}" in attempt_two
    assert "不自动禁止实验、不调整排序、不替研究者作出取舍" in output
    _assert_unchanged(
        before_experiment, before_output, experiment_root, output_root
    )

    report = load_validation_interval_history(
        experiment_root,
        out_of_sample_start=date(2024, 1, 11),
        out_of_sample_end=date(2024, 1, 22),
    )
    assert len(report.intervals) == 1
    history = report.intervals[0]
    assert history.reused is True
    assert history.freeze_count == 2
    assert history.original_attempt_count == 2
    assert history.retry_count == 0
    assert history.related_experiment_ids == (
        first_preview["experiment_id"],
        second_preview["experiment_id"],
    )
    assert [item.classification for item in history.freezes] == [
        HISTORY_ATTEMPT_FIRST_VALIDATION,
        HISTORY_ATTEMPT_PARAMETER_CHANGE_REVALIDATION,
    ]
    assert history.freezes[1].reviewed_prior_result is True
    assert len(history.freezes[1].parameter_changes) == 1
    change = history.freezes[1].parameter_changes[0]
    assert change.field == "parameters.mode"
    assert change.previous == 2
    assert change.current == 3
    assert [item.classification for item in history.attempts] == [
        HISTORY_ATTEMPT_FIRST_VALIDATION,
        HISTORY_ATTEMPT_PARAMETER_CHANGE_REVALIDATION,
    ]
    assert history.attempts[1].reviewed_prior_result is True
    assert history.attempts[1].parameter_changes == (
        history.freezes[1].parameter_changes
    )


def test_same_config_revalidation_classified_separately(
    history_context: tuple[Path, Path, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, output_root = history_context
    _first_preview, _first_run, first_freeze = _prepare_probe_experiment(
        market_root, experiment_root, output_root
    )
    _run_oos_new(
        experiment_root,
        output_root,
        market_root,
        freeze_id=first_freeze["freeze_id"],
    )
    _second_preview, _second_run, second_freeze = _prepare_probe_experiment(
        market_root, experiment_root, output_root
    )
    _run_oos_new(
        experiment_root,
        output_root,
        market_root,
        freeze_id=second_freeze["freeze_id"],
    )
    capsys.readouterr()
    report = load_validation_interval_history(experiment_root)
    assert len(report.intervals) == 1
    history = report.intervals[0]
    assert history.reused is True
    assert history.freezes[1].classification == (
        HISTORY_ATTEMPT_SAME_CONFIG_REVALIDATION
    )
    assert history.freezes[1].parameter_changes == ()
    assert history.freezes[1].reviewed_prior_result is True
    assert history.attempts[1].classification == (
        HISTORY_ATTEMPT_SAME_CONFIG_REVALIDATION
    )
    assert (
        cli.main(
            _history_args(
                experiment_root, freeze_id=second_freeze["freeze_id"]
            )
        )
        == 0
    )
    output = capsys.readouterr().out
    second_block = _block(output, "尝试记录 2/2")
    assert "复验分类：同配置重复验证" in second_block
    assert "相对前一验证的参数变化：无" in _block(output, "冻结记录 2/2")


def test_second_independent_oos_under_same_freeze_marked_reused(
    history_context: tuple[Path, Path, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, output_root = history_context
    _preview, _run, freeze = _prepare_probe_experiment(
        market_root, experiment_root, output_root
    )
    first = _run_oos_new(
        experiment_root,
        output_root,
        market_root,
        freeze_id=freeze["freeze_id"],
    )
    second = _run_oos_new(
        experiment_root,
        output_root,
        market_root,
        freeze_id=freeze["freeze_id"],
    )
    assert first["out_of_sample_run_id"] != second["out_of_sample_run_id"]
    capsys.readouterr()
    report = load_validation_interval_history(experiment_root)
    history = report.intervals[0]
    assert history.reused is True
    assert history.freeze_count == 1
    assert history.original_attempt_count == 2
    assert [item.classification for item in history.attempts] == [
        HISTORY_ATTEMPT_FIRST_VALIDATION,
        HISTORY_ATTEMPT_SAME_CONFIG_REVALIDATION,
    ]
    assert (
        cli.main(
            _history_args(
                experiment_root, freeze_id=freeze["freeze_id"]
            )
        )
        == 0
    )
    output = capsys.readouterr().out
    assert "区间复用标记：已复用" in output
    assert "是否已复用：是" in output
    assert "冻结记录数：1；独立样本外验证次数：2；原配置失败重试次数：0" in output
    assert "同一冻结记录下存在多次独立样本外验证尝试" in output
    assert "复验分类：同配置重复验证" in output


def test_failure_retry_distinguished_from_post_result_parameter_change(
    history_context: tuple[Path, Path, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, output_root = history_context
    first_preview, _first_run, first_freeze = _prepare_probe_experiment(
        market_root, experiment_root, output_root
    )
    _null_candidate_attribution(market_root, 12)
    failed = _run_oos_new(
        experiment_root,
        output_root,
        market_root,
        freeze_id=first_freeze["freeze_id"],
        expected_code=1,
    )
    assert failed["status"] == "failed"
    assert "ingest_batch_id" in failed["failure_reason"]
    write_preview_fixture(market_root)
    capsys.readouterr()
    before_experiment = _tree_snapshot(experiment_root)
    before_output = _tree_snapshot(output_root)
    assert cli.main(_history_args(experiment_root)) == 0
    output = capsys.readouterr().out
    assert "区间复用标记：未复用" in output
    assert "冻结记录数：1；独立样本外验证次数：1；原配置失败重试次数：0" in output
    failed_block = _block(output, "尝试记录 1/1")
    assert failed["out_of_sample_run_id"] in failed_block
    assert "复验分类：首次验证" in failed_block
    assert "状态：失败" in failed_block
    assert f"失败原因：{failed['failure_reason']}" in failed_block
    assert "运行标识：" not in failed_block
    _assert_unchanged(
        before_experiment, before_output, experiment_root, output_root
    )

    # 同一原配置失败重试：追加独立记录并沿用原冻结与区间。
    before_retries = {
        payload["retry_id"]
        for _, payload in _retry_directories(experiment_root)
    } if experiment_root.exists() else set()
    assert (
        cli.main(
            _retry_args(
                experiment_root,
                output_root,
                stage="out_of_sample",
                attempt_id=failed["out_of_sample_run_id"],
                market_root=market_root,
            )
        )
        == 0
    )
    retry_payloads = [
        payload
        for _, payload in _retry_directories(experiment_root)
        if payload["retry_id"] not in before_retries
    ]
    assert len(retry_payloads) == 1
    retry = retry_payloads[0]
    assert retry["status"] == "completed"
    capsys.readouterr()
    before_experiment = _tree_snapshot(experiment_root)
    before_output = _tree_snapshot(output_root)

    assert cli.main(_history_args(experiment_root)) == 0
    output = capsys.readouterr().out
    assert "区间复用标记：已复用" in output
    assert "是否已复用：是" in output
    assert "冻结记录数：1；独立样本外验证次数：1；原配置失败重试次数：1" in output
    assert "原配置失败重试（同一冻结候选续试" in output
    original_block = _block(output, "尝试记录 1/2")
    assert failed["out_of_sample_run_id"] in original_block
    assert "复验分类：首次验证" in original_block
    assert "状态：失败" in original_block
    assert f"失败原因：{failed['failure_reason']}" in original_block
    retry_block = _block(output, "尝试记录 2/2")
    assert retry["retry_id"] in retry_block
    assert "复验分类：原配置失败重试" in retry_block
    assert "状态：已完成" in retry_block
    assert f"运行标识：{retry['run_id']}" in retry_block
    assert f"行情快照：{retry['data_snapshot_id']}" in retry_block
    assert f"前一次尝试标识：{failed['out_of_sample_run_id']}" in retry_block
    assert "目标指标 trade_count" in retry_block
    _assert_unchanged(
        before_experiment, before_output, experiment_root, output_root
    )

    retry_only_report = load_validation_interval_history(experiment_root)
    retry_only_history = retry_only_report.intervals[0]
    # 仅有原失败与同配置重试时也提示区间已再次使用，但分类仍是失败重试。
    assert retry_only_history.reused is True
    assert retry_only_history.freeze_count == 1
    assert retry_only_history.original_attempt_count == 1
    assert retry_only_history.retry_count == 1
    assert [item.classification for item in retry_only_history.attempts] == [
        HISTORY_ATTEMPT_FIRST_VALIDATION,
        HISTORY_ATTEMPT_FAILURE_RETRY,
    ]
    assert retry_only_history.attempts[0].status == "failed"
    assert retry_only_history.attempts[1].status == "completed"

    # 看过已完成重试结果后改参再验：另记实验并标为已复用，与失败重试区分。
    second_preview, _second_run, second_freeze = _prepare_probe_experiment(
        market_root,
        experiment_root,
        output_root,
        candidates=("mode=1,3,5,6",),
        ordinal=2,
    )
    second_oos = _run_oos_new(
        experiment_root,
        output_root,
        market_root,
        freeze_id=second_freeze["freeze_id"],
    )
    assert second_oos["status"] == "completed"
    capsys.readouterr()
    before_experiment = _tree_snapshot(experiment_root)
    before_output = _tree_snapshot(output_root)

    assert cli.main(_history_args(experiment_root)) == 0
    output = capsys.readouterr().out
    assert "区间复用标记：已复用" in output
    assert "是否已复用：是" in output
    assert "冻结记录数：2；独立样本外验证次数：2；原配置失败重试次数：1" in output
    assert first_preview["experiment_id"] in output
    assert second_preview["experiment_id"] in output
    output_attempts = output.split("样本外验证尝试记录")[1]
    attempt_blocks = output_attempts.split("  --- 尝试记录 ")[1:]
    assert len(attempt_blocks) == 3
    assert failed["out_of_sample_run_id"] in attempt_blocks[0]
    assert "复验分类：首次验证" in attempt_blocks[0]
    assert "状态：失败" in attempt_blocks[0]
    assert retry["retry_id"] in attempt_blocks[1]
    assert "复验分类：原配置失败重试" in attempt_blocks[1]
    assert "状态：已完成" in attempt_blocks[1]
    assert second_oos["out_of_sample_run_id"] in attempt_blocks[2]
    assert "复验分类：看过样本外结果后的改参复验" in attempt_blocks[2]
    assert "参数 mode: 2 → 3" in attempt_blocks[2]
    assert "状态：已完成" in attempt_blocks[2]
    _assert_unchanged(
        before_experiment, before_output, experiment_root, output_root
    )

    report = load_validation_interval_history(
        experiment_root, freeze_id=second_freeze["freeze_id"]
    )
    history = report.intervals[0]
    assert history.reused is True
    assert [item.classification for item in history.attempts] == [
        HISTORY_ATTEMPT_FIRST_VALIDATION,
        HISTORY_ATTEMPT_FAILURE_RETRY,
        HISTORY_ATTEMPT_PARAMETER_CHANGE_REVALIDATION,
    ]
    assert history.attempts[0].status == "failed"
    assert history.attempts[1].status == "completed"
    assert history.attempts[2].reviewed_prior_result is True



def test_interval_history_query_survives_process_restart(
    history_context: tuple[Path, Path, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, output_root = history_context
    first_preview, _first_run, first_freeze = _prepare_probe_experiment(
        market_root, experiment_root, output_root
    )
    _run_oos_new(
        experiment_root,
        output_root,
        market_root,
        freeze_id=first_freeze["freeze_id"],
    )
    second_preview, _second_run, second_freeze = _prepare_probe_experiment(
        market_root,
        experiment_root,
        output_root,
        candidates=("mode=1,3,5,6",),
        ordinal=2,
    )
    _run_oos_new(
        experiment_root,
        output_root,
        market_root,
        freeze_id=second_freeze["freeze_id"],
    )
    capsys.readouterr()
    before_experiment = _tree_snapshot(experiment_root)
    before_output = _tree_snapshot(output_root)
    shutil.rmtree(market_root)

    backend_root = Path(__file__).resolve().parents[1]
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "app.cli.backtest",
            *_history_args(experiment_root),
        ],
        cwd=backend_root,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert "区间复用标记：已复用" in completed.stdout
    assert "是否已复用：是" in completed.stdout
    assert first_preview["experiment_id"] in completed.stdout
    assert second_preview["experiment_id"] in completed.stdout
    assert first_freeze["freeze_id"] in completed.stdout
    assert second_freeze["freeze_id"] in completed.stdout
    assert "复验分类：看过样本外结果后的改参复验" in completed.stdout
    assert "不自动禁止实验、不调整排序、不替研究者作出取舍" in completed.stdout
    _assert_unchanged(
        before_experiment, before_output, experiment_root, output_root
    )


def test_interval_history_rejects_invalid_selectors_and_corrupt_records(
    history_context: tuple[Path, Path, Path],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, output_root = history_context
    _preview, _run, freeze = _prepare_probe_experiment(
        market_root, experiment_root, output_root
    )
    oos = _run_oos_new(
        experiment_root,
        output_root,
        market_root,
        freeze_id=freeze["freeze_id"],
    )
    capsys.readouterr()
    before_experiment = _tree_snapshot(experiment_root)
    before_output = _tree_snapshot(output_root)

    failure_cases = [
        (
            _history_args(
                experiment_root, out_of_sample_start="2024-01-11"
            ),
            "必须同时提供 out_of_sample_start 与 out_of_sample_end",
        ),
        (
            _history_args(
                experiment_root,
                freeze_id=freeze["freeze_id"],
                out_of_sample_start="2024-01-11",
                out_of_sample_end="2024-01-22",
            ),
            "不能同时按冻结标识与样本外区间筛选",
        ),
        (
            _history_args(experiment_root, freeze_id="not-a-freeze"),
            "freeze_id 必须是 32 位小写十六进制 UUID",
        ),
        (
            _history_args(experiment_root, freeze_id="0" * 32),
            "未知冻结标识",
        ),
        (
            _history_args(
                experiment_root,
                out_of_sample_start="2024-01-22",
                out_of_sample_end="2024-01-11",
            ),
            "验证区间起止逆序",
        ),
        (
            _history_args(
                experiment_root,
                out_of_sample_start="2024-02-01",
                out_of_sample_end="2024-02-05",
            ),
            "未找到验证区间",
        ),
        (
            _history_args(tmp_path / "missing-root"),
            "实验根目录不存在",
        ),
    ]
    for args, fragment in failure_cases:
        assert cli.main(args) == 1
        captured = capsys.readouterr()
        assert fragment in captured.err, captured.err
        assert captured.out == ""
        _assert_unchanged(
            before_experiment, before_output, experiment_root, output_root
        )

    def copied_root(name: str) -> Path:
        destination = tmp_path / name
        shutil.copytree(experiment_root, destination)
        return destination

    def assert_rejected(
        root: Path, fragment: str
    ) -> None:
        snapshot = _tree_snapshot(root)
        assert cli.main(_history_args(root)) == 1
        captured = capsys.readouterr()
        assert fragment in captured.err, captured.err
        assert _tree_snapshot(root) == snapshot

    # 损坏的冻结记录：明确拒绝而不是静默跳过。
    broken = copied_root("broken-freeze-root")
    broken_dir = broken / "broken-freeze"
    broken_dir.mkdir()
    (broken_dir / "experiment-freeze.json").write_text(
        "{broken", encoding="utf-8"
    )
    assert_rejected(broken, "冻结记录")
    assert_rejected(broken, "已损坏")

    # 冻结标识重复：拒绝冲突。
    duplicate = copied_root("duplicate-freeze-root")
    source_freeze_dir = next(
        directory
        for directory in duplicate.iterdir()
        if directory.is_dir()
        and (directory / "experiment-freeze.json").is_file()
    )
    shutil.copytree(source_freeze_dir, duplicate / "duplicate-freeze")
    assert_rejected(duplicate, "冻结记录标识冲突")

    # 损坏的样本外运行记录。
    broken_oos = copied_root("broken-oos-root")
    oos_dir = next(
        directory
        for directory in broken_oos.iterdir()
        if directory.is_dir()
        and (directory / "experiment-out-of-sample-run.json").is_file()
    )
    (oos_dir / "experiment-out-of-sample-run.json").write_text(
        "{}", encoding="utf-8"
    )
    assert_rejected(broken_oos, "样本外运行记录")
    assert_rejected(broken_oos, "校验失败")

    # 样本外记录引用未知冻结记录。
    unknown_freeze = copied_root("unknown-freeze-root")
    unknown_oos_dir = next(
        directory
        for directory in unknown_freeze.iterdir()
        if directory.is_dir()
        and (directory / "experiment-out-of-sample-run.json").is_file()
    )
    unknown_path = unknown_oos_dir / "experiment-out-of-sample-run.json"
    payload = json.loads(unknown_path.read_text(encoding="utf-8"))
    payload["freeze_id"] = "f" * 32
    unknown_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    assert_rejected(unknown_freeze, "引用了未知冻结记录")

    # 样本外记录参数被篡改，与冻结记录不一致。
    tampered = copied_root("tampered-oos-root")
    tampered_dir = next(
        directory
        for directory in tampered.iterdir()
        if directory.is_dir()
        and (directory / "experiment-out-of-sample-run.json").is_file()
    )
    tampered_path = tampered_dir / "experiment-out-of-sample-run.json"
    payload = json.loads(tampered_path.read_text(encoding="utf-8"))
    assert payload["parameters"]["mode"] == 2
    payload["parameters"]["mode"] = 3
    tampered_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    assert_rejected(tampered, "不一致")

    # 同一请求区间实际会话不一致（冻结记录之间）。
    inconsistent = copied_root("inconsistent-interval-root")
    freeze_dirs = sorted(
        directory
        for directory in inconsistent.iterdir()
        if directory.is_dir()
        and (directory / "experiment-freeze.json").is_file()
    )
    assert len(freeze_dirs) == 1
    shutil.copytree(freeze_dirs[0], inconsistent / "same-interval-second-freeze")
    second_freeze_path = (
        inconsistent
        / "same-interval-second-freeze"
        / "experiment-freeze.json"
    )
    second_payload = json.loads(
        second_freeze_path.read_text(encoding="utf-8")
    )
    # 为新冻结记录生成独立标识，并保留同一请求区间但修改实际会话数。
    second_payload["freeze_id"] = "a" * 32
    second_payload["intervals"]["out_of_sample"]["session_count"] = 99
    second_freeze_path.write_text(
        json.dumps(second_payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    assert_rejected(
        inconsistent,
        "实际会话不一致",
    )
    assert oos["status"] == "completed"
