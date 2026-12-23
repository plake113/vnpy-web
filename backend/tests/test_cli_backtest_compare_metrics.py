"""回测 CLI ``compare`` 六项核心指标与差值测试（issue #79）。

用真实发布出的结果包与只读修改副本做黑盒验证：

- 并列展示总收益率、最大资产回撤率（盯市净值曲线）、平仓交易数、胜率、盈亏比与
  夏普比率的原值与单位，平仓交易数不取自成交笔数；
- 仅在同条件时按 B 减 A 计算差值：总收益率 / 最大资产回撤率 / 胜率用百分点，平仓
  交易数用笔，盈亏比与夏普比率用数值差，保持十进制精度，交换 A/B 差值反号且单位
  一致；
- 无定义时差值留空并保留具体原因，真实零值正常参与计算，短样本标记与无交易状态
  可区分；条件不同或信息不足时保留原值与原因并抑制差值；
- 对比全程离线只读，不访问行情库或重算指标，原包字节保持不变。
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from app.cli import backtest as cli
from app.services.backtest import (
    DAILY_FILENAME,
    EXECUTION_FILENAME,
    MANIFEST_FILENAME,
    METRICS_FILENAME,
    POSITION_FILENAME,
    SHORT_SAMPLE_KEY,
    TRADE_FILENAME,
)
from tests.test_cli_backtest import (
    _run_args,
    install_settings,
    seed_database,
    write_market_fixture,
)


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
    records: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            record = json.loads(line)
            assert isinstance(record, dict)
            records.append(record)
    return records


def _write_jsonl(path: Path, records: list[dict[str, Any]]) -> None:
    path.write_text(
        "".join(
            json.dumps(
                record,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            )
            + "\n"
            for record in records
        ),
        encoding="utf-8",
    )


def _snapshot(directory: Path) -> list[tuple[str, bytes, int]]:
    return sorted(
        (path.name, path.read_bytes(), path.stat().st_mtime_ns)
        for path in directory.iterdir()
    )


def _copy_directory(source: Path, target: Path) -> Path:
    shutil.copytree(source, target)
    return target


@pytest.fixture
def base_package(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> Path:
    market_root = tmp_path / "market"
    write_market_fixture(market_root)
    url = seed_database(tmp_path)
    install_settings(monkeypatch, database_url=url, market_root=market_root)
    output_root = tmp_path / "results"
    assert cli.main(_run_args(market_root, output_root)) == 0
    capsys.readouterr()
    directories = list(output_root.iterdir())
    assert len(directories) == 1
    return directories[0]


def _update_metrics(
    directory: Path,
    mutate: Callable[[dict[str, Any]], None],
) -> None:
    path = directory / METRICS_FILENAME
    payload = _read_json(path)
    mutate(payload)
    _write_json(path, payload)


def _set_metric(
    directory: Path,
    name: str,
    value: Any,
    *,
    reason: str | None = None,
) -> None:
    def mutate(payload: dict[str, Any]) -> None:
        payload["metrics"][name] = value
        unavailable = payload["unavailable"]
        if value is None:
            assert reason is not None
            unavailable[name] = reason
        else:
            unavailable.pop(name, None)

    _update_metrics(directory, mutate)


def _set_all_metrics(
    directory: Path,
    values: dict[str, Any],
    *,
    reasons: dict[str, str] | None = None,
) -> None:
    for name, value in values.items():
        _set_metric(
            directory,
            name,
            value,
            reason=None if reasons is None else reasons.get(name),
        )


def _set_short_sample(directory: Path, payload: dict[str, Any]) -> None:
    def mutate(metrics: dict[str, Any]) -> None:
        metrics[SHORT_SAMPLE_KEY] = payload

    _update_metrics(directory, mutate)


def _metric_block(output: str, metric: str) -> str:
    lines = output.splitlines()
    for index, line in enumerate(lines):
        if f"（{metric}，" in line:
            block = [line]
            cursor = index + 1
            while cursor < len(lines) and lines[cursor].startswith("    "):
                block.append(lines[cursor])
                cursor += 1
            return "\n".join(block)
    raise AssertionError(f"输出缺少指标 {metric} 的对比行：\n{output}")


def _downgrade_package(directory: Path, old_version: int) -> None:
    manifest_path = directory / MANIFEST_FILENAME
    manifest = _read_json(manifest_path)
    manifest["schema_version"] = old_version
    manifest["strategy"].pop("parameters", None)
    if old_version == 1:
        manifest.pop("validation", None)
    for ref in manifest["artifacts"].values():
        ref["schema_version"] = old_version
    _write_json(manifest_path, manifest)

    metrics_path = directory / METRICS_FILENAME
    metrics = _read_json(metrics_path)
    metrics["schema_version"] = old_version
    _write_json(metrics_path, metrics)

    for filename in (
        DAILY_FILENAME,
        POSITION_FILENAME,
        EXECUTION_FILENAME,
        TRADE_FILENAME,
    ):
        path = directory / filename
        records = _read_jsonl(path)
        for record in records:
            record["schema_version"] = old_version
        _write_jsonl(path, records)


def _forbid_offline_operations(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("离线对比不得访问行情库、数据库或重跑策略")

    monkeypatch.setattr(cli, "get_settings", forbidden)
    monkeypatch.setattr(cli, "MarketStore", forbidden)
    monkeypatch.setattr(cli, "prepare_single_backtest", forbidden)
    monkeypatch.setattr(cli, "publish_prepared_single_backtest", forbidden)
    monkeypatch.setattr(cli, "load_instrument_metadata", forbidden)


_A_VALUES = {
    "nav_total_return": "0.05",
    "max_asset_drawdown_pct": "0.02",
    "trade_count": 1,
    "win_rate": "0.5",
    "payoff_ratio": "1.5",
    "sharpe": "1.2",
}
_B_VALUES = {
    "nav_total_return": "0.07",
    "max_asset_drawdown_pct": "0.035",
    "trade_count": 3,
    "win_rate": "0.625",
    "payoff_ratio": "2.25",
    "sharpe": "0.9",
}
_EXPECTED_DIFFERENCES: tuple[tuple[str, str, str], ...] = (
    ("nav_total_return", "2", "百分点"),
    ("max_asset_drawdown_pct", "1.5", "百分点"),
    ("trade_count", "2", "笔"),
    ("win_rate", "12.5", "百分点"),
    ("payoff_ratio", "0.75", "数值差"),
    ("sharpe", "-0.3", "数值差"),
)


# ------------------------------------------------------------------ 并列展示与差值


def test_compare_displays_six_metrics_and_decimal_differences(
    base_package: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _forbid_offline_operations(monkeypatch)
    candidate = _copy_directory(base_package, tmp_path / "candidate")
    _set_all_metrics(base_package, _A_VALUES)
    _set_all_metrics(candidate, _B_VALUES)
    # 已实现回撤与成交笔数不得混入：只改这两处不应影响六项指标输出。
    _set_metric(candidate, "max_realized_drawdown_pct", "0.99")
    before = (_snapshot(base_package), _snapshot(candidate))

    exit_code = cli.main(["compare", str(base_package), str(candidate)])

    assert exit_code == 0
    output = capsys.readouterr().out
    assert (_snapshot(base_package), _snapshot(candidate)) == before
    assert "指标对比（基准 A，候选 B）：" in output
    assert "max_realized_drawdown_pct" not in output

    expected_values = (
        ("nav_total_return", "总收益率", "收益率（小数形式）", "0.05", "0.07"),
        (
            "max_asset_drawdown_pct",
            "最大资产回撤率",
            "比率（小数形式）",
            "0.02",
            "0.035",
        ),
        ("trade_count", "平仓交易数", "笔", "1", "3"),
        ("win_rate", "胜率", "比率（小数形式）", "0.5", "0.625"),
        ("payoff_ratio", "盈亏比", "比率（小数形式）", "1.5", "2.25"),
        ("sharpe", "夏普比率", "比率（小数形式）", "1.2", "0.9"),
    )
    for metric, label, unit, a_text, b_text in expected_values:
        block = _metric_block(output, metric)
        assert (
            f"{label}（{metric}，原值单位：{unit}）："
            f"A={a_text}，B={b_text}"
        ) in block

    for metric, difference, unit in _EXPECTED_DIFFERENCES:
        block = _metric_block(output, metric)
        assert f"差值（B−A）={difference}（单位：{unit}）" in block


def test_compare_preserves_decimal_precision_in_differences(
    base_package: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _forbid_offline_operations(monkeypatch)
    candidate = _copy_directory(base_package, tmp_path / "candidate")
    _set_metric(base_package, "nav_total_return", "0.1234567891")
    _set_metric(candidate, "nav_total_return", "0.1234567892")
    _set_metric(base_package, "payoff_ratio", "1.0000000001")
    _set_metric(candidate, "payoff_ratio", "1.0000000003")

    assert cli.main(["compare", str(base_package), str(candidate)]) == 0
    output = capsys.readouterr().out
    nav_block = _metric_block(output, "nav_total_return")
    assert "A=0.1234567891，B=0.1234567892" in nav_block
    assert "差值（B−A）=0.00000001（单位：百分点）" in nav_block
    payoff_block = _metric_block(output, "payoff_ratio")
    assert "A=1.0000000001，B=1.0000000003" in payoff_block
    assert "差值（B−A）=0.0000000002（单位：数值差）" in payoff_block


def test_compare_swapping_a_b_reverses_differences_with_same_units(
    base_package: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _forbid_offline_operations(monkeypatch)
    candidate = _copy_directory(base_package, tmp_path / "candidate")
    _set_all_metrics(base_package, _A_VALUES)
    _set_all_metrics(candidate, _B_VALUES)
    before = (_snapshot(base_package), _snapshot(candidate))

    assert cli.main(["compare", str(base_package), str(candidate)]) == 0
    forward = capsys.readouterr().out
    assert cli.main(["compare", str(candidate), str(base_package)]) == 0
    reverse = capsys.readouterr().out
    assert (_snapshot(base_package), _snapshot(candidate)) == before

    for metric, difference, unit in _EXPECTED_DIFFERENCES:
        forward_block = _metric_block(forward, metric)
        reverse_block = _metric_block(reverse, metric)
        assert f"差值（B−A）={difference}（单位：{unit}）" in forward_block
        reversed_difference = (
            difference[1:] if difference.startswith("-") else f"-{difference}"
        )
        assert (
            f"差值（B−A）={reversed_difference}（单位：{unit}）"
        ) in reverse_block


# ------------------------------------------------------------------ 无定义、真实零值与短样本


def test_compare_keeps_undefined_blank_and_computes_real_zero(
    base_package: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _forbid_offline_operations(monkeypatch)
    candidate = _copy_directory(base_package, tmp_path / "candidate")
    zero_values = {
        "nav_total_return": "0",
        "max_asset_drawdown_pct": "0",
        "trade_count": 0,
        "win_rate": None,
        "payoff_ratio": "2",
        "sharpe": None,
    }
    zero_reasons = {
        "win_rate": "没有平仓交易，胜率分母为 0",
        "sharpe": "有效日收益样本数不足，夏普比率无定义",
    }
    _set_all_metrics(base_package, zero_values, reasons=zero_reasons)
    b_values = {
        **zero_values,
        "payoff_ratio": None,
        "sharpe": "0",
    }
    b_reasons = {
        **zero_reasons,
        "payoff_ratio": "没有亏损交易，平均亏损为 0，盈亏比无定义",
    }
    _set_all_metrics(candidate, b_values, reasons=b_reasons)
    before = (_snapshot(base_package), _snapshot(candidate))

    assert cli.main(["compare", str(base_package), str(candidate)]) == 0
    output = capsys.readouterr().out
    assert (_snapshot(base_package), _snapshot(candidate)) == before

    for metric, unit in (
        ("nav_total_return", "百分点"),
        ("max_asset_drawdown_pct", "百分点"),
        ("trade_count", "笔"),
    ):
        block = _metric_block(output, metric)
        assert "A=0，B=0" in block
        assert f"差值（B−A）=0（单位：{unit}）" in block
        assert "留空" not in block

    win_rate_block = _metric_block(output, "win_rate")
    assert (
        "A=无定义（原因：没有平仓交易，胜率分母为 0），"
        "B=无定义（原因：没有平仓交易，胜率分母为 0）"
    ) in win_rate_block
    assert "差值（B−A）：留空" in win_rate_block
    assert "A 无定义：没有平仓交易，胜率分母为 0" in win_rate_block
    assert "B 无定义：没有平仓交易，胜率分母为 0" in win_rate_block
    assert "差值（B−A）=" not in win_rate_block

    payoff_block = _metric_block(output, "payoff_ratio")
    assert "A=2，B=无定义（原因：没有亏损交易，平均亏损为 0，盈亏比无定义）" in payoff_block
    assert "差值（B−A）：留空" in payoff_block
    assert "B 无定义：没有亏损交易，平均亏损为 0，盈亏比无定义" in payoff_block

    sharpe_block = _metric_block(output, "sharpe")
    assert (
        "A=无定义（原因：有效日收益样本数不足，夏普比率无定义），B=0"
    ) in sharpe_block
    assert "差值（B−A）：留空" in sharpe_block
    assert "A 无定义：有效日收益样本数不足，夏普比率无定义" in sharpe_block


def test_compare_shows_short_sample_markers_per_side(
    base_package: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _forbid_offline_operations(monkeypatch)
    candidate = _copy_directory(base_package, tmp_path / "candidate")
    _set_short_sample(
        base_package,
        {
            "is_short_sample": False,
            "elapsed_days": "400",
            "threshold_days": 365,
            "reason": "首末快照自然日间隔 400 天，不少于 365 天",
        },
    )
    _set_short_sample(
        candidate,
        {
            "is_short_sample": True,
            "elapsed_days": "17",
            "threshold_days": 365,
            "reason": "首末快照自然日间隔 17 天，不足 365 天，标记为短样本",
        },
    )
    before = (_snapshot(base_package), _snapshot(candidate))

    assert cli.main(["compare", str(base_package), str(candidate)]) == 0
    output = capsys.readouterr().out
    assert (_snapshot(base_package), _snapshot(candidate)) == before
    assert (
        "短样本：A=否（首末快照自然日间隔 400 天，不少于 365 天），"
        "B=是（首末快照自然日间隔 17 天，不足 365 天，标记为短样本）"
    ) in output


def test_compare_missing_short_sample_marker_is_unrecorded(
    base_package: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _forbid_offline_operations(monkeypatch)
    candidate = _copy_directory(base_package, tmp_path / "candidate")

    def remove_short_sample(payload: dict[str, Any]) -> None:
        payload.pop(SHORT_SAMPLE_KEY)

    _update_metrics(candidate, remove_short_sample)
    before = (_snapshot(base_package), _snapshot(candidate))

    assert cli.main(["compare", str(base_package), str(candidate)]) == 0
    output = capsys.readouterr().out
    assert (_snapshot(base_package), _snapshot(candidate)) == before
    assert "短样本：A=是（" in output
    assert "，B=当时未记录" in output


# ------------------------------------------------------------------ 不可比与缺失


def test_compare_different_conditions_retains_values_and_suppresses_differences(
    base_package: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _forbid_offline_operations(monkeypatch)
    candidate = _copy_directory(base_package, tmp_path / "candidate")
    _set_all_metrics(base_package, _A_VALUES)
    _set_all_metrics(candidate, _B_VALUES)
    manifest_path = candidate / MANIFEST_FILENAME
    manifest = _read_json(manifest_path)
    manifest["initial_capital"] = "200000"
    _write_json(manifest_path, manifest)
    before = (_snapshot(base_package), _snapshot(candidate))

    assert cli.main(["compare", str(base_package), str(candidate)]) == 0
    output = capsys.readouterr().out
    assert (_snapshot(base_package), _snapshot(candidate)) == before
    assert "可比性：条件不同" in output
    for metric, a_text, b_text in (
        ("nav_total_return", "0.05", "0.07"),
        ("trade_count", "1", "3"),
        ("sharpe", "1.2", "0.9"),
    ):
        block = _metric_block(output, metric)
        assert f"A={a_text}，B={b_text}" in block
        assert "差值（B−A）：留空" in block
        assert "运行条件不同，不计算 B−A 差值" in block
        assert "差值（B−A）=" not in block


def test_compare_insufficient_information_retains_values_and_suppresses_differences(
    base_package: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _forbid_offline_operations(monkeypatch)
    candidate = _copy_directory(base_package, tmp_path / "old-v2")
    _set_all_metrics(base_package, _A_VALUES)
    _set_all_metrics(candidate, _B_VALUES)
    _downgrade_package(candidate, 2)
    before = (_snapshot(base_package), _snapshot(candidate))

    assert cli.main(["compare", str(base_package), str(candidate)]) == 0
    output = capsys.readouterr().out
    assert (_snapshot(base_package), _snapshot(candidate)) == before
    assert "可比性：信息不足" in output
    assert "当时未记录生效策略参数" in output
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
        assert "关键信息不足，不计算 B−A 差值" in block
        assert "差值（B−A）=" not in block
    assert "A=0.05，B=0.07" in _metric_block(output, "nav_total_return")


def test_compare_missing_metric_marks_unrecorded_without_guessing(
    base_package: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _forbid_offline_operations(monkeypatch)
    candidate = _copy_directory(base_package, tmp_path / "candidate")
    _set_metric(base_package, "payoff_ratio", "1.5")
    _set_metric(candidate, "payoff_ratio", "2.25")

    def remove_payoff(payload: dict[str, Any]) -> None:
        payload["metrics"].pop("payoff_ratio")
        payload["unavailable"].pop("payoff_ratio", None)

    _update_metrics(candidate, remove_payoff)
    before = (_snapshot(base_package), _snapshot(candidate))

    assert cli.main(["compare", str(base_package), str(candidate)]) == 0
    output = capsys.readouterr().out
    assert (_snapshot(base_package), _snapshot(candidate)) == before
    block = _metric_block(output, "payoff_ratio")
    assert "A=1.5，B=当时未记录" in block
    assert "未记录指标 payoff_ratio" in block
    assert "差值（B−A）：留空" in block
    assert "B 当时未记录" in block


# ------------------------------------------------------------------ 损坏输入


@pytest.mark.parametrize(
    ("metric", "bad_value", "error_text"),
    [
        ("win_rate", "not-a-decimal", "不是合法十进制数"),
        ("sharpe", 1.5, "必须是规范十进制字符串"),
        ("trade_count", "3", "必须是整数"),
        ("trade_count", -1, "不能为负数"),
    ],
    ids=["bad_decimal", "float_ratio", "string_count", "negative_count"],
)
def test_compare_rejects_malformed_metric_value_without_writing(
    base_package: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    metric: str,
    bad_value: Any,
    error_text: str,
) -> None:
    _forbid_offline_operations(monkeypatch)
    candidate = _copy_directory(base_package, tmp_path / "candidate")

    def set_bad(payload: dict[str, Any]) -> None:
        payload["metrics"][metric] = bad_value
        payload["unavailable"].pop(metric, None)

    _update_metrics(candidate, set_bad)
    before = (_snapshot(base_package), _snapshot(candidate))

    exit_code = cli.main(["compare", str(base_package), str(candidate)])

    assert exit_code == 1
    error = capsys.readouterr().err
    assert "失败" in error
    assert metric in error
    assert error_text in error
    assert (_snapshot(base_package), _snapshot(candidate)) == before
