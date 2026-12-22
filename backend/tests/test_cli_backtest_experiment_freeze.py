"""回测 CLI ``experiment freeze`` / ``show-freeze`` 候选选择与冻结测试（issue #93）。

隔离命令行实验覆盖：

- 仅允许依据样本内运行记录与结果包显式选择一组合格候选并保存非空选择依据；
  不属于当前实验、失败、未执行、目标指标无定义或缺少依据均明确拒绝，不自动回退；
- 冻结记录固定策略版本、规范化参数、固定运行条件、两个区间、样本内结果运行标识
  与行情快照、目标指标及单位、排序方向与选择依据，冻结后可只读查回；
- 原选择 / 冻结记录不可覆盖，重复冻结追加新记录；更改策略或参数不会悄悄替换已
  冻结候选，来源复核拒绝被篡改的冻结参数；
- 选择与冻结均不读取样本外价格或行情库；发布失败清理临时目录并保留已有记录与
  结果包。
"""

from __future__ import annotations

import copy
import json
import shutil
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
from app.services.backtest.experiment_freeze import (
    parse_experiment_freeze_payload,
    validate_experiment_freeze_descriptor,
    verify_experiment_freeze_against_sources,
)
from app.services.backtest.experiment_rank import rank_experiment_run
from app.services.backtest.experiment_run import (
    parse_experiment_preview_payload,
    parse_experiment_run_payload,
)
from tests.test_cli_backtest import install_settings, seed_database
from tests.test_cli_backtest_experiment_preview import (
    _preview_args,
    write_preview_fixture,
)
from tests.test_cli_backtest_experiment_rank import (
    PROBE_ID,
    PROBE_VERSION,
    _rank_registry,
    _RankPolicy,
    _rewrite_out_of_sample_prices,
)
from tests.test_cli_backtest_experiment_run import (
    _experiment_run_args,
    _result_directories,
    _run_record_directories,
    _tree_snapshot,
)


def _preview_directories(experiment_root: Path) -> list[Path]:
    return [
        entry
        for entry in sorted(experiment_root.iterdir())
        if entry.is_dir()
        and not entry.name.startswith(".")
        and (entry / "experiment.json").is_file()
    ]


def _freeze_directories(experiment_root: Path) -> list[tuple[Path, dict[str, Any]]]:
    entries: list[tuple[Path, dict[str, Any]]] = []
    if not experiment_root.exists():
        return entries
    for entry in sorted(experiment_root.iterdir()):
        if entry.name.startswith(".") or not entry.is_dir():
            continue
        record_path = entry / "experiment-freeze.json"
        if not record_path.is_file():
            continue
        payload = json.loads(record_path.read_text(encoding="utf-8"))
        assert isinstance(payload, dict)
        entries.append((entry, payload))
    return entries


def _freeze_args(
    experiment_root: Path,
    output_root: Path,
    *,
    experiment_run_id: str,
    ordinal: int,
    rationale: str = "依据样本内交易次数与风险特征显式选择该候选",
) -> list[str]:
    return [
        "experiment",
        "freeze",
        "--experiment-run-id",
        experiment_run_id,
        "--combination-ordinal",
        str(ordinal),
        "--selection-rationale",
        rationale,
        "--experiment-root",
        str(experiment_root),
        "--output-root",
        str(output_root),
    ]


def _show_freeze_args(experiment_root: Path, freeze_id: str) -> list[str]:
    return [
        "experiment",
        "show-freeze",
        "--freeze-id",
        freeze_id,
        "--experiment-root",
        str(experiment_root),
    ]


def _prepare_experiment(
    market_root: Path,
    experiment_root: Path,
    output_root: Path,
    *,
    candidates: tuple[str, ...] = ("mode=1,2,3,4,5,6",),
    target_metric: str = "trade_count",
    sort_direction: str = "desc",
) -> tuple[dict[str, Any], dict[str, Any]]:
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
    preview_directories = _preview_directories(experiment_root)
    assert len(preview_directories) == 1
    preview_payload = json.loads(
        (preview_directories[0] / "experiment.json").read_text(encoding="utf-8")
    )
    run_code = cli.main(
        _experiment_run_args(
            market_root,
            experiment_root,
            output_root,
            experiment_id=preview_payload["experiment_id"],
        )
    )
    assert run_code in (0, 1)
    run_directories = _run_record_directories(experiment_root)
    assert len(run_directories) == 1
    return preview_payload, run_directories[0][1]


def _registry_with_maximum(maximum: int | None) -> StrategyRegistry:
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
                maximum=maximum,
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


@pytest.fixture
def freeze_context(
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


# ------------------------------------------------------------------ 成功路径


def test_freeze_explicit_selection_record_readback_and_no_price_read(
    freeze_context: tuple[Path, Path, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, output_root = freeze_context
    preview_payload, run_payload = _prepare_experiment(
        market_root, experiment_root, output_root
    )
    run_id = run_payload["experiment_run_id"]
    before_experiment = _tree_snapshot(experiment_root)
    before_output = _tree_snapshot(output_root)

    # 仅改写样本外价格，不改变样本内结果；冻结不应读取样本外价格。
    _rewrite_out_of_sample_prices(market_root)
    rationale = " 依据样本内交易次数与回撤显式选择 mode=2 "
    code = cli.main(
        _freeze_args(
            experiment_root,
            output_root,
            experiment_run_id=run_id,
            ordinal=2,
            rationale=rationale,
        )
    )
    assert code == 0
    output = capsys.readouterr().out
    assert "候选参数选择与冻结" in output
    assert "mode=2" in output
    assert rationale in output
    assert "行情快照" in output

    freeze_entries = _freeze_directories(experiment_root)
    assert len(freeze_entries) == 1
    freeze_directory, freeze_payload = freeze_entries[0]
    assert [item.name for item in freeze_directory.iterdir()] == [
        "experiment-freeze.json"
    ]
    assert freeze_payload["schema"] == "backtest.experiment_freeze"
    assert freeze_payload["schema_version"] == 1
    assert freeze_payload["experiment_run_id"] == run_id
    assert freeze_payload["preview_experiment_id"] == run_payload[
        "preview_experiment_id"
    ]
    assert freeze_payload["strategy"] == {
        "id": PROBE_ID,
        "version": PROBE_VERSION,
    }
    assert freeze_payload["parameters"] == {"mode": 2}
    assert freeze_payload["conditions"] == preview_payload["conditions"]
    assert freeze_payload["intervals"] == preview_payload["intervals"]
    assert freeze_payload["ranking"] == preview_payload["ranking"]
    assert freeze_payload["selection_rationale"] == rationale
    completed_mode2 = next(
        item
        for item in run_payload["combinations"]
        if item["parameters"] == {"mode": 2}
    )
    result = freeze_payload["in_sample_result"]
    assert result == {
        "run_id": completed_mode2["run_id"],
        "data_snapshot_id": completed_mode2["data_snapshot_id"],
        "ordinal": 2,
        "rank": 2,
        "target_metric_value": 1,
        "target_metric_unit": "count",
    }

    # 原始预览、运行记录与结果包字节保持不变。
    assert _tree_snapshot(output_root) == before_output
    after_experiment = _tree_snapshot(experiment_root)
    for name, files in before_experiment.items():
        assert after_experiment[name] == files

    # 删除行情库后仍可冻结同一显式选择；除标识与时间外内容完全一致。
    shutil.rmtree(market_root)
    freeze_payload_bytes = (
        freeze_directory / "experiment-freeze.json"
    ).read_bytes()
    code = cli.main(
        _freeze_args(
            experiment_root,
            output_root,
            experiment_run_id=run_id,
            ordinal=2,
            rationale=rationale,
        )
    )
    assert code == 0
    capsys.readouterr()
    freeze_entries = _freeze_directories(experiment_root)
    assert len(freeze_entries) == 2
    assert (
        freeze_directory / "experiment-freeze.json"
    ).read_bytes() == freeze_payload_bytes
    second_payload = next(
        payload
        for directory, payload in freeze_entries
        if directory != freeze_directory
    )
    assert second_payload["freeze_id"] != freeze_payload["freeze_id"]
    for payload in (freeze_payload, second_payload):
        payload.pop("freeze_id")
        payload.pop("created_at")
    assert second_payload == freeze_payload

    # 只读查回冻结内容且不改写任何已发布文件。
    experiment_before_read = _tree_snapshot(experiment_root)
    original = _freeze_directories(experiment_root)[0][1]
    original_id = original["freeze_id"]
    code = cli.main(_show_freeze_args(experiment_root, original_id))
    assert code == 0
    readback = capsys.readouterr().out
    assert "冻结记录（只读查回" in readback
    assert original_id in readback
    assert "mode=2" in readback
    assert rationale in readback
    assert "样本内：" in readback
    assert "样本外：" in readback
    assert completed_mode2["run_id"] in readback
    assert completed_mode2["data_snapshot_id"] in readback
    assert _tree_snapshot(experiment_root) == experiment_before_read


# ------------------------------------------------------------------ 拒绝路径


def test_freeze_rejects_missing_rationale_and_unqualified_candidates(
    freeze_context: tuple[Path, Path, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, output_root = freeze_context
    _, run_payload = _prepare_experiment(
        market_root,
        experiment_root,
        output_root,
        candidates=("mode=1,5,6",),
        target_metric="win_rate",
    )
    run_id = run_payload["experiment_run_id"]
    before_experiment = _tree_snapshot(experiment_root)
    before_output = _tree_snapshot(output_root)

    cases: list[tuple[int, str, str]] = [
        (1, "   ", "缺少选择依据"),
        (1, "目标指标无定义时不得选择", "没有合格候选"),
        (2, "失败组合不得选择", "状态为 failed"),
        (3, "未执行组合不得选择", "not_executed"),
        (99, "不属于当前实验的候选", "不属于当前实验运行记录"),
    ]
    for ordinal, rationale, expected in cases:
        code = cli.main(
            _freeze_args(
                experiment_root,
                output_root,
                experiment_run_id=run_id,
                ordinal=ordinal,
                rationale=rationale,
            )
        )
        assert code == 1
        error = capsys.readouterr().err
        assert expected in error, (ordinal, expected, error)

    assert _freeze_directories(experiment_root) == []
    assert _tree_snapshot(experiment_root) == before_experiment
    assert _tree_snapshot(output_root) == before_output


def test_freeze_rejects_ranking_anomalies_without_publishing(
    freeze_context: tuple[Path, Path, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, output_root = freeze_context
    _, run_payload = _prepare_experiment(
        market_root, experiment_root, output_root
    )
    run_id = run_payload["experiment_run_id"]
    mode2 = next(
        item
        for item in run_payload["combinations"]
        if item["parameters"] == {"mode": 2}
    )
    package = next(
        directory
        for directory in _result_directories(output_root)
        if json.loads(
            (directory / "manifest.json").read_text(encoding="utf-8")
        )["run_id"]
        == mode2["run_id"]
    )
    manifest_path = package / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["market_data"]["snapshot_id"] = "tampered-snapshot"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2)
        + "\n",
        encoding="utf-8",
    )
    before_experiment = _tree_snapshot(experiment_root)
    before_output = _tree_snapshot(output_root)

    code = cli.main(
        _freeze_args(
            experiment_root,
            output_root,
            experiment_run_id=run_id,
            ordinal=2,
        )
    )
    assert code == 1
    error = capsys.readouterr().err
    assert "异常" in error
    assert "停止冻结" in error
    assert _freeze_directories(experiment_root) == []
    assert _tree_snapshot(experiment_root) == before_experiment
    assert _tree_snapshot(output_root) == before_output

    code = cli.main(
        _freeze_args(
            experiment_root,
            output_root,
            experiment_run_id="0" * 32,
            ordinal=2,
        )
    )
    assert code == 1
    assert "未知实验运行记录标识" in capsys.readouterr().err
    assert _freeze_directories(experiment_root) == []


def test_freeze_rejects_changed_strategy_or_parameters_and_preserves_record(
    freeze_context: tuple[Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, output_root = freeze_context
    preview_payload, run_payload = _prepare_experiment(
        market_root, experiment_root, output_root
    )
    run_id = run_payload["experiment_run_id"]
    assert (
        cli.main(
            _freeze_args(
                experiment_root,
                output_root,
                experiment_run_id=run_id,
                ordinal=2,
            )
        )
        == 0
    )
    capsys.readouterr()
    freeze_entries = _freeze_directories(experiment_root)
    assert len(freeze_entries) == 1
    freeze_directory, freeze_payload = freeze_entries[0]
    freeze_bytes = (
        freeze_directory / "experiment-freeze.json"
    ).read_bytes()

    # 更改策略声明（同标识同版本但上限变化）后不得悄悄替换已冻结候选。
    changed_registry = _registry_with_maximum(1)
    monkeypatch.setattr(
        cli, "builtin_strategy_registry", lambda: changed_registry
    )
    code = cli.main(
        _freeze_args(
            experiment_root,
            output_root,
            experiment_run_id=run_id,
            ordinal=2,
        )
    )
    assert code == 1
    assert capsys.readouterr().err != ""
    assert len(_freeze_directories(experiment_root)) == 1
    assert (
        freeze_directory / "experiment-freeze.json"
    ).read_bytes() == freeze_bytes

    # 冻结记录只读查回不受当前策略声明变化影响，仍显示原选择内容。
    code = cli.main(
        _show_freeze_args(experiment_root, freeze_payload["freeze_id"])
    )
    assert code == 0
    readback = capsys.readouterr().out
    assert "mode=2" in readback
    assert (
        freeze_directory / "experiment-freeze.json"
    ).read_bytes() == freeze_bytes

    # 按当前策略声明校验原冻结记录会明确失败，而不是替换参数。
    changed_descriptor = changed_registry.select(
        PROBE_ID, PROBE_VERSION
    ).descriptor
    with pytest.raises(ValueError):
        parse_experiment_freeze_payload(
            freeze_payload, descriptor=changed_descriptor
        )
    with pytest.raises(ValueError):
        validate_experiment_freeze_descriptor(
            parse_experiment_freeze_payload(freeze_payload),
            changed_descriptor,
        )

    # 来源复核拒绝被修改为其他候选参数的冻结记录。
    original_registry = _rank_registry()
    descriptor = original_registry.select(
        PROBE_ID, PROBE_VERSION
    ).descriptor
    preview = parse_experiment_preview_payload(
        preview_payload, descriptor=descriptor
    )
    run_record = parse_experiment_run_payload(run_payload)
    ranking = rank_experiment_run(run_record, output_root)
    record = parse_experiment_freeze_payload(freeze_payload)
    verify_experiment_freeze_against_sources(
        record,
        run_record=run_record,
        preview=preview,
        ranking=ranking,
        descriptor=descriptor,
    )
    tampered = copy.deepcopy(freeze_payload)
    tampered["parameters"]["mode"] = 3
    tampered_record = parse_experiment_freeze_payload(tampered)
    with pytest.raises(ValueError, match="参数"):
        verify_experiment_freeze_against_sources(
            tampered_record,
            run_record=run_record,
            preview=preview,
            ranking=ranking,
            descriptor=descriptor,
        )
    assert (
        freeze_directory / "experiment-freeze.json"
    ).read_bytes() == freeze_bytes


def test_freeze_publish_failure_cleans_temp_and_preserves_existing(
    freeze_context: tuple[Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, output_root = freeze_context
    _, run_payload = _prepare_experiment(
        market_root, experiment_root, output_root
    )
    run_id = run_payload["experiment_run_id"]
    assert (
        cli.main(
            _freeze_args(
                experiment_root,
                output_root,
                experiment_run_id=run_id,
                ordinal=1,
                rationale="第一次显式选择",
            )
        )
        == 0
    )
    capsys.readouterr()
    first_directory, first_payload = _freeze_directories(experiment_root)[0]
    before_experiment = _tree_snapshot(experiment_root)
    before_output = _tree_snapshot(output_root)

    original_write = experiment_store_module._write_artifact

    def fail_write(path: Path, content: str) -> None:
        raise OSError("模拟写入冻结记录失败")

    monkeypatch.setattr(experiment_store_module, "_write_artifact", fail_write)
    code = cli.main(
        _freeze_args(
            experiment_root,
            output_root,
            experiment_run_id=run_id,
            ordinal=2,
            rationale="第二次显式选择",
        )
    )
    assert code == 1
    assert "模拟写入冻结记录失败" in capsys.readouterr().err
    assert _tree_snapshot(experiment_root) == before_experiment
    assert _tree_snapshot(output_root) == before_output
    assert not any(
        entry.name.startswith(".tmp-backtest-experiment-freeze-")
        for entry in experiment_root.iterdir()
    )
    assert _freeze_directories(experiment_root)[0][1] == first_payload

    monkeypatch.setattr(experiment_store_module, "_write_artifact", original_write)
    # 隐藏临时目录与损坏条目不影响正常冻结记录发现与只读查回。
    hidden = experiment_root / ".tmp-backtest-experiment-freeze-stale"
    hidden.mkdir()
    (hidden / "experiment-freeze.json").write_text(
        json.dumps({"freeze_id": first_payload["freeze_id"]}),
        encoding="utf-8",
    )
    code = cli.main(
        _show_freeze_args(experiment_root, first_payload["freeze_id"])
    )
    assert code == 0
    assert "mode=1" in capsys.readouterr().out
    assert first_directory.is_dir()


def test_show_freeze_rejects_unknown_corrupt_and_duplicate_records(
    freeze_context: tuple[Path, Path, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, experiment_root, output_root = freeze_context
    _, run_payload = _prepare_experiment(
        market_root, experiment_root, output_root
    )
    run_id = run_payload["experiment_run_id"]
    assert (
        cli.main(
            _freeze_args(
                experiment_root,
                output_root,
                experiment_run_id=run_id,
                ordinal=2,
            )
        )
        == 0
    )
    capsys.readouterr()
    freeze_directory, freeze_payload = _freeze_directories(experiment_root)[0]
    before_experiment = _tree_snapshot(experiment_root)

    code = cli.main(_show_freeze_args(experiment_root, "0" * 32))
    assert code == 1
    assert "未知冻结标识" in capsys.readouterr().err

    # 未知 schema 版本拒绝解析。
    record_path = freeze_directory / "experiment-freeze.json"
    tampered = copy.deepcopy(freeze_payload)
    tampered["schema_version"] = 2
    record_path.write_text(
        json.dumps(tampered, ensure_ascii=False, sort_keys=True, indent=2)
        + "\n",
        encoding="utf-8",
    )
    code = cli.main(
        _show_freeze_args(experiment_root, freeze_payload["freeze_id"])
    )
    assert code == 1
    assert "不支持的冻结记录 schema_version" in capsys.readouterr().err
    record_path.write_text(
        json.dumps(freeze_payload, ensure_ascii=False, sort_keys=True, indent=2)
        + "\n",
        encoding="utf-8",
    )

    # 重复冻结标识目录造成冲突时拒绝任意选取。
    duplicate = experiment_root / f"{freeze_directory.name}-copy"
    shutil.copytree(freeze_directory, duplicate)
    code = cli.main(
        _show_freeze_args(experiment_root, freeze_payload["freeze_id"])
    )
    assert code == 1
    assert "冻结标识冲突" in capsys.readouterr().err
    shutil.rmtree(duplicate)
    assert _tree_snapshot(experiment_root) == before_experiment
