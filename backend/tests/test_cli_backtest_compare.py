"""回测 CLI ``compare`` 子命令测试（issue #78）。

用真实发布出的结果包与只读修改副本做黑盒验证：

- 两个结果包先通过只读契约校验；损坏或混版明确失败，不修改原文件、不访问行情库、
  不重跑策略；
- 逐项核对全部输入条件（标的、区间、实际会话、行情快照、复权模式、资金与币种、
  窗口、无风险利率、交易规格、风险常量、可交易性、引擎与口径版本），保留两侧原值；
- 策略标识、版本与生效参数单列；仅当前提全部满足且恰好一个参数变化时标为单参数对照；
- 条件不同标为“条件不同”并逐项给出原因；旧包缺失参数或其他关键字段标为“信息不足”
  且仍可读；运行标识、创建时间与目录名不同不影响可比性。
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


def _set_parameters(directory: Path, parameters: dict[str, Any]) -> None:
    manifest_path = directory / MANIFEST_FILENAME
    manifest = _read_json(manifest_path)
    manifest["strategy"]["parameters"] = parameters
    _write_json(manifest_path, manifest)


def _set_strategy(
    directory: Path,
    *,
    strategy_id: str | None = None,
    version: str | None = None,
    parameters: dict[str, Any] | None = None,
) -> None:
    manifest_path = directory / MANIFEST_FILENAME
    manifest = _read_json(manifest_path)
    strategy = manifest["strategy"]
    if strategy_id is not None:
        strategy["id"] = strategy_id
    if version is not None:
        strategy["version"] = version
    if parameters is not None:
        strategy["parameters"] = parameters
    _write_json(manifest_path, manifest)


def _mutate_manifest_path(
    path: tuple[str, ...],
    value: Any,
) -> Callable[[Path], None]:
    def mutate(directory: Path) -> None:
        manifest_path = directory / MANIFEST_FILENAME
        manifest = _read_json(manifest_path)
        current = manifest
        for key in path[:-1]:
            current = current[key]
        current[path[-1]] = value
        _write_json(manifest_path, manifest)

    return mutate


def _mutate_formula_version(directory: Path) -> None:
    manifest_path = directory / MANIFEST_FILENAME
    manifest = _read_json(manifest_path)
    manifest["formula_version"] = "2"
    _write_json(manifest_path, manifest)
    metrics_path = directory / METRICS_FILENAME
    metrics = _read_json(metrics_path)
    metrics["formula_version"] = "2"
    _write_json(metrics_path, metrics)


def _mutate_first_session(directory: Path) -> None:
    new_value = "2024-01-01T06:00:00+00:00"
    manifest_path = directory / MANIFEST_FILENAME
    manifest = _read_json(manifest_path)
    manifest["actual_sessions"]["first_session"] = new_value
    _write_json(manifest_path, manifest)
    daily_path = directory / DAILY_FILENAME
    rows = _read_jsonl(daily_path)
    rows[0]["as_of"] = new_value
    _write_jsonl(daily_path, rows)


def _mutate_last_session(directory: Path) -> None:
    new_value = "2024-01-18T06:00:00+00:00"
    manifest_path = directory / MANIFEST_FILENAME
    manifest = _read_json(manifest_path)
    manifest["actual_sessions"]["last_session"] = new_value
    _write_json(manifest_path, manifest)
    daily_path = directory / DAILY_FILENAME
    rows = _read_jsonl(daily_path)
    rows[-1]["as_of"] = new_value
    _write_jsonl(daily_path, rows)


def _mutate_session_count(directory: Path) -> None:
    manifest_path = directory / MANIFEST_FILENAME
    manifest = _read_json(manifest_path)
    daily_path = directory / DAILY_FILENAME
    rows = _read_jsonl(daily_path)
    rows.append(dict(rows[-1]))
    _write_jsonl(daily_path, rows)
    manifest["actual_sessions"]["session_count"] = len(rows)
    manifest["artifacts"][DAILY_FILENAME]["record_count"] = len(rows)
    _write_json(manifest_path, manifest)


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


# ------------------------------------------------------------------ 参数解析


def test_parser_accepts_compare_directories(tmp_path: Path) -> None:
    base = tmp_path / "a"
    candidate = tmp_path / "b"

    args = cli.build_parser().parse_args(
        ["compare", str(base), str(candidate)]
    )

    assert args.command == "compare"
    assert args.base_directory == base
    assert args.candidate_directory == candidate


def test_compare_requires_two_directories(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as exc_info:
        cli.main(["compare", str(tmp_path / "a")])

    assert exc_info.value.code != 0


# ------------------------------------------------------------------ 成功路径


def test_compare_same_conditions_ignores_run_identity_and_time(
    base_package: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _forbid_offline_operations(monkeypatch)
    candidate = _copy_directory(base_package, tmp_path / "candidate")
    _set_parameters(base_package, {"fast_period": 5, "slow_period": 20})
    _set_parameters(candidate, {"fast_period": 5, "slow_period": 20})
    manifest_path = candidate / MANIFEST_FILENAME
    manifest = _read_json(manifest_path)
    manifest["run_id"] = "independent-run-id"
    manifest["created_at"] = "2025-01-01T00:00:00+00:00"
    _write_json(manifest_path, manifest)
    before = (_snapshot(base_package), _snapshot(candidate))

    exit_code = cli.main(
        ["compare", str(base_package), str(candidate)]
    )

    assert exit_code == 0
    output = capsys.readouterr().out
    assert (_snapshot(base_package), _snapshot(candidate)) == before
    assert "可比性：可比较" in output
    assert "单参数对照：否" in output
    assert "参数差异：无" in output
    assert "独立运行" not in output
    assert "independent-run-id" in output
    assert "2025-01-01T00:00:00+00:00" in output
    assert str(base_package) in output
    assert str(candidate) in output


def test_compare_single_parameter_change_marks_single_parameter_control(
    base_package: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _forbid_offline_operations(monkeypatch)
    candidate = _copy_directory(base_package, tmp_path / "candidate")
    _set_parameters(base_package, {"fast_period": 5, "slow_period": 20})
    _set_parameters(candidate, {"fast_period": 10, "slow_period": 20})

    exit_code = cli.main(
        ["compare", str(base_package), str(candidate)]
    )

    assert exit_code == 0
    output = capsys.readouterr().out
    assert "可比性：可比较" in output
    assert "单参数对照：是" in output
    assert "fast_period：A=5，B=10" in output
    assert "slow_period" in output


@pytest.mark.parametrize(
    ("case", "mutate_a", "mutate_b"),
    [
        (
            "different_strategy_id",
            {"id": "dual-ma-long", "version": "1", "parameters": {"fast": 5}},
            {"id": "smoke-long", "version": "1", "parameters": {"fast": 10}},
        ),
        (
            "different_strategy_version",
            {"id": "dual-ma-long", "version": "1", "parameters": {"fast": 5}},
            {"id": "dual-ma-long", "version": "2", "parameters": {"fast": 10}},
        ),
        (
            "two_parameters_changed",
            {
                "id": "dual-ma-long",
                "version": "1",
                "parameters": {"fast": 5, "slow": 20},
            },
            {
                "id": "dual-ma-long",
                "version": "1",
                "parameters": {"fast": 10, "slow": 30},
            },
        ),
        (
            "parameter_added",
            {"id": "dual-ma-long", "version": "1", "parameters": {"fast": 5}},
            {
                "id": "dual-ma-long",
                "version": "1",
                "parameters": {"fast": 5, "slow": 20},
            },
        ),
    ],
)
def test_compare_strategy_changes_are_listed_not_single_parameter_control(
    base_package: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    case: str,
    mutate_a: dict[str, Any],
    mutate_b: dict[str, Any],
) -> None:
    _forbid_offline_operations(monkeypatch)
    candidate = _copy_directory(base_package, tmp_path / case)
    _set_strategy(
        base_package,
        strategy_id=mutate_a["id"],
        version=mutate_a["version"],
        parameters=mutate_a["parameters"],
    )
    _set_strategy(
        candidate,
        strategy_id=mutate_b["id"],
        version=mutate_b["version"],
        parameters=mutate_b["parameters"],
    )


    exit_code = cli.main(
        ["compare", str(base_package), str(candidate)]
    )

    assert exit_code == 0
    output = capsys.readouterr().out
    assert "可比性：可比较" in output
    assert "单参数对照：否" in output
    assert "策略变化：" in output
    assert mutate_a["id"] in output
    assert mutate_b["id"] in output


# ------------------------------------------------------------------ 输入条件逐项核对


_CONDITION_MUTATIONS: tuple[
    tuple[str, str, str, Callable[[Path], None]], ...
] = (
    (
        "instrument_key",
        "600000.XSHG",
        "000001.XSHE",
        _mutate_manifest_path(("instrument_key",), "000001.XSHE"),
    ),
    (
        "requested_date_range.start_date",
        "2024-01-01",
        "2024-01-02",
        _mutate_manifest_path(
            ("requested_date_range", "start_date"), "2024-01-02"
        ),
    ),
    (
        "requested_date_range.end_date",
        "2024-01-18",
        "2024-01-17",
        _mutate_manifest_path(
            ("requested_date_range", "end_date"), "2024-01-17"
        ),
    ),
    (
        "requested_date_range.timezone",
        "Asia/Shanghai",
        "UTC",
        _mutate_manifest_path(
            ("requested_date_range", "timezone"), "UTC"
        ),
    ),
    (
        "actual_sessions.first_session",
        "2024-01-01T07:00:00+00:00",
        "2024-01-01T06:00:00+00:00",
        _mutate_first_session,
    ),
    (
        "actual_sessions.last_session",
        "2024-01-18T07:00:00+00:00",
        "2024-01-18T06:00:00+00:00",
        _mutate_last_session,
    ),
    (
        "actual_sessions.session_count",
        "18",
        "19",
        _mutate_session_count,
    ),
    (
        "market_data.snapshot_id",
        "__BASE_SNAPSHOT__",
        "sha256:0000000000000000000000000000000000000000000000000000000000000000",
        _mutate_manifest_path(
            ("market_data", "snapshot_id"),
            "sha256:"
            + "0" * 64,
        ),
    ),
    (
        "price_adjustment.mode",
        "none",
        "qfq",
        _mutate_manifest_path(("price_adjustment", "mode"), "qfq"),
    ),
    (
        "initial_capital",
        "100000",
        "200000",
        _mutate_manifest_path(("initial_capital",), "200000"),
    ),
    (
        "currency",
        "CNY",
        "USD",
        _mutate_manifest_path(("currency",), "USD"),
    ),
    (
        "lookback_bars",
        "15",
        "20",
        _mutate_manifest_path(("lookback_bars",), 20),
    ),
    (
        "risk_free_rate_annual",
        "0",
        "0.01",
        _mutate_manifest_path(("risk_free_rate_annual",), "0.01"),
    ),
    (
        "instrument_spec.price_tick",
        "0.01",
        "0.02",
        _mutate_manifest_path(
            ("instrument_spec", "price_tick"), "0.02"
        ),
    ),
    (
        "instrument_spec.min_trade_unit",
        "100",
        "200",
        _mutate_manifest_path(
            ("instrument_spec", "min_trade_unit"), 200
        ),
    ),
    (
        "instrument_spec.slippage",
        "0.001",
        "0.002",
        _mutate_manifest_path(
            ("instrument_spec", "slippage"), "0.002"
        ),
    ),
    (
        "instrument_spec.fee_per_unit",
        "0.0003",
        "0.0004",
        _mutate_manifest_path(
            ("instrument_spec", "fee_per_unit"), "0.0004"
        ),
    ),
    (
        "risk_constants.per_trade_risk_ratio",
        "0.02",
        "0.03",
        _mutate_manifest_path(
            ("risk_constants", "per_trade_risk_ratio"), "0.03"
        ),
    ),
    (
        "risk_constants.monthly_risk_limit_ratio",
        "0.06",
        "0.07",
        _mutate_manifest_path(
            ("risk_constants", "monthly_risk_limit_ratio"), "0.07"
        ),
    ),
    (
        "tradability.name",
        "AlwaysTradable",
        "OtherTradable",
        _mutate_manifest_path(
            ("tradability", "name"), "OtherTradable"
        ),
    ),
    (
        "tradability.version",
        "1",
        "2",
        _mutate_manifest_path(("tradability", "version"), "2"),
    ),
    (
        "engine.id",
        "backtest-v2",
        "backtest-v3",
        _mutate_manifest_path(("engine", "id"), "backtest-v3"),
    ),
    (
        "engine.version",
        "1",
        "2",
        _mutate_manifest_path(("engine", "version"), "2"),
    ),
    (
        "formula_version",
        "1",
        "2",
        _mutate_formula_version,
    ),
)


@pytest.mark.parametrize(
    ("field", "a_text", "b_text", "mutate"),
    _CONDITION_MUTATIONS,
    ids=[item[0] for item in _CONDITION_MUTATIONS],
)
def test_compare_reports_each_changed_condition_with_both_values_and_reason(
    base_package: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    field: str,
    a_text: str,
    b_text: str,
    mutate: Callable[[Path], None],
) -> None:
    _forbid_offline_operations(monkeypatch)
    candidate = _copy_directory(base_package, tmp_path / "candidate")
    if a_text == "__BASE_SNAPSHOT__":
        a_text = _read_json(base_package / MANIFEST_FILENAME)["market_data"][
            "snapshot_id"
        ]
    mutate(candidate)
    before = (_snapshot(base_package), _snapshot(candidate))

    exit_code = cli.main(
        ["compare", str(base_package), str(candidate)]
    )

    assert exit_code == 0
    output = capsys.readouterr().out
    assert (_snapshot(base_package), _snapshot(candidate)) == before
    assert "可比性：条件不同" in output
    assert f"（{field}）：A={a_text}，B={b_text}" in output
    assert f"原因：{field}" not in output
    assert "运行条件不一致" in output


# ------------------------------------------------------------------ 旧包与信息不足


@pytest.mark.parametrize("old_version", [1, 2])
def test_compare_old_package_is_readable_but_insufficient_information(
    base_package: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    old_version: int,
) -> None:
    _forbid_offline_operations(monkeypatch)
    candidate = _copy_directory(
        base_package, tmp_path / f"old-v{old_version}"
    )
    _downgrade_package(candidate, old_version)
    before = (_snapshot(base_package), _snapshot(candidate))

    exit_code = cli.main(
        ["compare", str(base_package), str(candidate)]
    )

    assert exit_code == 0
    output = capsys.readouterr().out
    assert (_snapshot(base_package), _snapshot(candidate)) == before
    assert "可比性：信息不足" in output
    assert "单参数对照：否" in output
    assert f"schema v{old_version}" in output
    assert "当时未记录生效策略参数" in output
    assert "参数差异：无法比较（信息不足）" in output
    assert "A：" in output
    assert "B：当时未记录" in output


def test_compare_missing_condition_field_reports_insufficient_information(
    base_package: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _forbid_offline_operations(monkeypatch)
    candidate = _copy_directory(base_package, tmp_path / "old-missing")
    _downgrade_package(candidate, 2)
    manifest_path = candidate / MANIFEST_FILENAME
    manifest = _read_json(manifest_path)
    manifest.pop("market_data")
    manifest["strategy"]["parameters"] = {"fast_period": 5}
    _write_json(manifest_path, manifest)

    exit_code = cli.main(
        ["compare", str(base_package), str(candidate)]
    )

    assert exit_code == 0
    output = capsys.readouterr().out
    assert "可比性：信息不足" in output
    assert "（market_data.snapshot_id）：A=sha256:" in output
    assert "B=未记录" in output
    assert "未记录字段 market_data.snapshot_id" in output
    assert "单参数对照：否" in output


# ------------------------------------------------------------------ 失败路径


def test_compare_rejects_corrupted_package_without_modifying_files(
    base_package: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _forbid_offline_operations(monkeypatch)
    candidate = _copy_directory(base_package, tmp_path / "corrupt")
    (candidate / MANIFEST_FILENAME).write_text("{broken", encoding="utf-8")
    before = (_snapshot(base_package), _snapshot(candidate))

    exit_code = cli.main(
        ["compare", str(base_package), str(candidate)]
    )

    assert exit_code == 1
    error = capsys.readouterr().err
    assert "失败" in error
    assert MANIFEST_FILENAME in error
    assert (_snapshot(base_package), _snapshot(candidate)) == before


def test_compare_rejects_mixed_version_package(
    base_package: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _forbid_offline_operations(monkeypatch)
    candidate = _copy_directory(base_package, tmp_path / "mixed")
    manifest_path = candidate / MANIFEST_FILENAME
    manifest = _read_json(manifest_path)
    manifest["schema_version"] = 2
    _write_json(manifest_path, manifest)
    before = (_snapshot(base_package), _snapshot(candidate))

    exit_code = cli.main(
        ["compare", str(base_package), str(candidate)]
    )

    assert exit_code == 1
    error = capsys.readouterr().err
    assert "schema 版本不一致" in error
    assert (_snapshot(base_package), _snapshot(candidate)) == before


def test_compare_rejects_missing_directory(
    base_package: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _forbid_offline_operations(monkeypatch)

    exit_code = cli.main(
        ["compare", str(base_package), str(tmp_path / "absent")]
    )

    assert exit_code == 1
    error = capsys.readouterr().err
    assert "失败" in error
    assert "结果目录不存在" in error
