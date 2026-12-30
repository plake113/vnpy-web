"""回测 CLI ``show`` 子命令测试（issue #51）。

用真实发布出的结果目录与人工构造的异常目录做黑盒验证：

- ``show <结果目录>`` 只读已落盘产物，打印结果 schema、口径/公式版本、运行身份与
  区间、净值摘要、交易摘要、指标状态与各类明细入口，且不修改结果目录；
- 指标展示明确区分数值 0、null 且有原因、未提供与不适用四类状态；
- 不访问行情库、不重新计算指标（用已落盘文件内容驱动输出）；
- 缺失目录、非目录、缺文件、损坏 JSON/JSONL、不支持版本与不一致计数均非零退出
  并给出可读错误，不猜测缺失内容。
"""

from __future__ import annotations

import copy
import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from app.cli import backtest as cli
from app.services.backtest import (
    AVERAGE_EXPOSURE_NOTE,
    AVG_TRADE_PNL_NOTE,
    DAILY_DISTRIBUTION_NOTE,
    DAILY_FILENAME,
    DRAWDOWN_DETAILS_KEY,
    EXECUTION_FILENAME,
    MANIFEST_FILENAME,
    MAX_HOLDING_QUANTITY_NOTE,
    METRICS_FILENAME,
    MONTHLY_RETURNS_KEY,
    POSITION_FILENAME,
    POSITION_TIME_DETAILS_KEY,
    POSITION_TIME_DETAILS_NOTE,
    POSITION_TIME_NOTE,
    SEASONAL_CALENDAR_MONTH_BUCKETS_KEY,
    SHARPE_NOTE,
    SHORT_SAMPLE_KEY,
    SORTINO_NOTE,
    TRADE_FILENAME,
    ULCER_NOTE,
)
from tests.test_cli_backtest import (
    _run_args,
    install_settings,
    seed_database,
    write_market_fixture,
)

ALL_FILES = (
    MANIFEST_FILENAME,
    DAILY_FILENAME,
    POSITION_FILENAME,
    EXECUTION_FILENAME,
    TRADE_FILENAME,
    METRICS_FILENAME,
)


def _read_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(payload, dict)
    return payload


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    records = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line:
            record = json.loads(line)
            assert isinstance(record, dict)
            records.append(record)
    return records


def _snapshot(directory: Path) -> list[tuple[str, bytes, int]]:
    """记录目录内每个文件的名称、内容与 mtime，用于断言只读。"""
    return sorted(
        (path.name, path.read_bytes(), path.stat().st_mtime_ns)
        for path in directory.iterdir()
    )


@pytest.fixture
def published_directory(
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


def _copy_directory(source: Path, target: Path) -> Path:
    shutil.copytree(source, target)
    return target


# ------------------------------------------------------------------ 参数解析


def test_parser_accepts_show_result_directory(tmp_path: Path) -> None:
    result_directory = tmp_path / "result"

    args = cli.build_parser().parse_args(["show", str(result_directory)])

    assert args.command == "show"
    assert args.result_directory == result_directory


def test_show_requires_result_directory() -> None:
    with pytest.raises(SystemExit) as exc_info:
        cli.main(["show"])

    assert exc_info.value.code != 0


# ------------------------------------------------------------------ 成功路径


def test_show_prints_summary_and_entries_without_modifying_directory(
    published_directory: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def forbidden(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("show 不得访问行情库或重新计算")

    # show 必须只读文件：这些入口一旦被调用就失败。
    monkeypatch.setattr(cli, "get_settings", forbidden)
    monkeypatch.setattr(cli, "MarketStore", forbidden)
    monkeypatch.setattr(cli, "prepare_single_backtest", forbidden)
    monkeypatch.setattr(cli, "publish_prepared_single_backtest", forbidden)

    before = _snapshot(published_directory)

    exit_code = cli.main(["show", str(published_directory)])

    assert exit_code == 0
    output = capsys.readouterr().out
    assert _snapshot(published_directory) == before

    manifest = _read_json(published_directory / MANIFEST_FILENAME)
    daily = _read_jsonl(published_directory / DAILY_FILENAME)
    positions = _read_jsonl(published_directory / POSITION_FILENAME)
    executions = _read_jsonl(published_directory / EXECUTION_FILENAME)
    trades = _read_jsonl(published_directory / TRADE_FILENAME)
    metrics = _read_json(published_directory / METRICS_FILENAME)

    assert "结果 schema 版本：3（口径/公式版本：1）" in output
    assert f"运行标识：{manifest['run_id']}" in output
    assert f"创建时间：{manifest['created_at']}" in output
    assert "策略：smoke-long（版本 1）" in output
    assert "策略参数：无专属参数（空集合）" in output
    assert "引擎：backtest-v2（版本 1）" in output
    assert f"标的：{manifest['instrument_key']}" in output
    assert "请求区间：2024-01-01 → 2024-01-18（Asia/Shanghai）" in output
    assert (
        "实际区间：2024-01-01T07:00:00+00:00 → 2024-01-18T07:00:00+00:00"
        "（18 个交易日）"
    ) in output
    assert "初始资金：100000" in output
    assert f"期末净值：{daily[-1]['nav']}" in output
    assert f"期末已实现权益：{daily[-1]['realized_equity']}" in output
    assert f"期末可用资金：{daily[-1]['available_funds']}" in output
    assert f"期末持仓数量：{daily[-1]['position_qty']}" in output
    assert f"已平仓交易：{len(trades)} 笔" in output
    assert "成交笔数：2" in output
    assert "指标：" in output
    for key, value in metrics["metrics"].items():
        if value is None:
            reason = metrics["unavailable"][key]
            assert f"{key}：null（原因：{reason}）" in output
        else:
            assert f"{key}：{value}" in output
    assert "说明：" in output
    assert AVG_TRADE_PNL_NOTE in output
    assert metrics["metrics"]["risk_free_rate_daily"] == "0"
    assert metrics["metrics"]["daily_return_sample_count"] >= 2
    for key in (
        "sharpe",
        "sortino",
        "ulcer_index",
        "ulcer_performance_index",
    ):
        assert key in metrics["metrics"]
    assert SHARPE_NOTE in output
    assert SORTINO_NOTE in output
    assert ULCER_NOTE in output
    assert DAILY_DISTRIBUTION_NOTE in output
    for key in (
        "total_sessions",
        "up_days",
        "down_days",
        "flat_days",
        "up_day_ratio",
        "max_single_day_gain",
        "max_single_day_gain_return",
        "max_single_day_gain_session",
        "max_single_day_loss",
        "max_single_day_loss_return",
        "max_single_day_loss_session",
    ):
        assert key in metrics["metrics"]
        if metrics["metrics"][key] is None:
            assert f"{key}：null" in output
        else:
            assert f"{key}：{metrics['metrics'][key]}" in output
    assert POSITION_TIME_NOTE in output
    assert AVERAGE_EXPOSURE_NOTE in output
    assert MAX_HOLDING_QUANTITY_NOTE in output
    assert POSITION_TIME_DETAILS_NOTE in output
    for key in (
        "total_sessions",
        "held_sessions",
        "holding_time_ratio",
        "max_flat_sessions",
        "average_exposure_ratio",
        "max_gross_exposure_amount",
        "max_holding_quantity",
        "min_nav",
    ):
        assert key in metrics["metrics"]
        if metrics["metrics"][key] is None:
            assert f"{key}：null" in output
        else:
            assert f"{key}：{metrics['metrics'][key]}" in output
    position_time = metrics[POSITION_TIME_DETAILS_KEY]
    assert "仓位与时间明细（逐日收盘快照）：" in output
    episode = position_time["max_flat_episode"]
    if episode is None:
        assert (
            "max_flat_episode：null（原因："
            f"{position_time['unavailable']['max_flat_episode']}）"
        ) in output
    else:
        assert (
            f"start_session={episode['start_session']}" in output
        )
        assert f"end_session={episode['end_session']}" in output
        assert (
            f"duration_sessions={episode['duration_sessions']}" in output
        )
    if not position_time["exposure_ratio_excluded_sessions"]:
        assert "exposure_ratio_excluded_sessions：无" in output
    else:
        for entry in position_time["exposure_ratio_excluded_sessions"]:
            assert f"session={entry['session']}" in output
            assert f"nav={entry['nav']}" in output
            assert entry["reason"] in output
    short_sample = metrics[SHORT_SAMPLE_KEY]
    assert short_sample["is_short_sample"] is True
    assert (
        f"短样本标记：是（阈值 {short_sample['threshold_days']} 自然日，"
        f"{short_sample['reason']}）"
    ) in output
    assert (
        "双曲线回撤明细（asset=逐日盯市 nav；"
        "realized_equity=逐日已实现权益）："
    ) in output
    details = metrics[DRAWDOWN_DETAILS_KEY]
    for curve, curve_label in (("asset", "资产"), ("realized_equity", "已实现")):
        block = details[curve]
        for key in (
            "max_amount_episode",
            "max_pct_episode",
            "longest_duration_episode",
        ):
            prefix = f"  {curve_label}.{key}："
            assert prefix in output
            if block[key] is None:
                assert block["unavailable"][key] in output
            else:
                assert "recovered=" in output
    assert "实际逐月收益（交易所本地日历月，与月历季节桶分开命名）：" in output
    for entry in metrics[MONTHLY_RETURNS_KEY]:
        assert f"month={entry['month']}" in output
        assert f"month_return={entry['month_return']}" in output
        assert f"month_start_nav={entry['month_start_nav']}" in output
        assert f"month_end_nav={entry['month_end_nav']}" in output
        assert f"previous_nav={entry['previous_nav']}" in output
        assert f"trade_count={entry['trade_count']}" in output
        assert f"closed_net_pnl={entry['closed_net_pnl']}" in output
    assert "月历季节桶" in output
    for bucket in metrics[SEASONAL_CALENDAR_MONTH_BUCKETS_KEY]:
        assert f"month={bucket['month']}" in output
    assert "不适用：" in output
    assert (
        f"逐日结果：{published_directory / DAILY_FILENAME}"
        f"（{len(daily)} 行）"
    ) in output
    assert (
        f"逐日持仓：{published_directory / POSITION_FILENAME}"
        f"（{len(positions)} 行）"
    ) in output
    assert (
        f"执行事件：{published_directory / EXECUTION_FILENAME}"
        f"（{len(executions)} 行）"
    ) in output
    assert (
        f"平仓交易：{published_directory / TRADE_FILENAME}"
        f"（{len(trades)} 行）"
    ) in output
    assert f"运行配置：{published_directory / MANIFEST_FILENAME}" in output
    assert f"指标汇总：{published_directory / METRICS_FILENAME}" in output


def test_show_distinguishes_zero_null_reason_missing_and_inapplicable(
    published_directory: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    metrics_path = published_directory / METRICS_FILENAME
    payload = _read_json(metrics_path)
    payload.update(
        {
            "metrics": {
                "zero_metric": "0",
                "positive_metric": "0.05",
                "null_named_metric": None,
            },
            "unavailable": {
                "blocked_metric": "分母为 0",
                "null_named_metric": "样本不足",
            },
            "inapplicable": [
                "effective_annualized_return_to_drawdown",
                {"name": "intraday_drawdown", "reason": "日线无法取得盘中数据"},
            ],
            "note": "其余指标本版本未提供",
        }
    )
    metrics_path.write_text(
        json.dumps(payload, ensure_ascii=False),
        encoding="utf-8",
    )

    exit_code = cli.main(["show", str(published_directory)])

    assert exit_code == 0
    output = capsys.readouterr().out
    assert "zero_metric：0" in output
    assert "positive_metric：0.05" in output
    assert "null_named_metric：null（原因：样本不足）" in output
    assert "blocked_metric：null（原因：分母为 0）" in output
    assert "未提供：其余指标本版本未提供" in output
    assert "不适用：" in output
    assert "effective_annualized_return_to_drawdown" in output
    assert "intraday_drawdown" in output

    zero_line = next(
        line for line in output.splitlines() if "zero_metric：" in line
    )
    assert "null" not in zero_line
    assert "未提供" not in zero_line
    null_line = next(
        line for line in output.splitlines() if "blocked_metric：" in line
    )
    assert "null（原因：分母为 0）" in null_line
    missing_line = next(
        line for line in output.splitlines() if "未提供：" in line
    )
    assert "null" not in missing_line
    assert "blocked_metric" not in missing_line


# ------------------------------------------------------------------ 异常目录


def test_show_rejects_missing_directory_and_non_directory(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    missing = tmp_path / "missing"
    assert cli.main(["show", str(missing)]) == 1
    assert "结果目录不存在" in capsys.readouterr().err

    file_path = tmp_path / "not-a-dir"
    file_path.write_text("x", encoding="utf-8")
    assert cli.main(["show", str(file_path)]) == 1
    error = capsys.readouterr().err
    assert "不是目录" in error


def test_show_rejects_every_missing_artifact(
    published_directory: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    for index, filename in enumerate(ALL_FILES):
        broken = _copy_directory(
            published_directory,
            tmp_path / f"missing-{index}",
        )
        (broken / filename).unlink()

        exit_code = cli.main(["show", str(broken)])

        assert exit_code == 1
        error = capsys.readouterr().err
        assert "缺少结果文件" in error
        assert filename in error


@pytest.mark.parametrize(
    ("filename", "replacement", "message"),
    [
        (MANIFEST_FILENAME, "{not-json", "不是合法 JSON"),
        (METRICS_FILENAME, "[]", "必须是 JSON 对象"),
    ],
)
def test_show_rejects_corrupted_json_artifacts(
    published_directory: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    filename: str,
    replacement: str,
    message: str,
) -> None:
    broken = _copy_directory(published_directory, tmp_path / "broken-json")
    (broken / filename).write_text(replacement, encoding="utf-8")

    exit_code = cli.main(["show", str(broken)])

    assert exit_code == 1
    error = capsys.readouterr().err
    assert filename in error
    assert message in error


@pytest.mark.parametrize(
    ("line", "reason"),
    [
        ("{broken", "不是合法 JSON"),
        ('{"value": NaN}', "不允许的 JSON 常量"),
        ('{"value": Infinity}', "不允许的 JSON 常量"),
        ('{"value": -Infinity}', "不允许的 JSON 常量"),
        ("{} {}", "Extra data"),
        ("\ufeff{}", "Unexpected UTF-8 BOM"),
        ("[]", "必须是 JSON 对象"),
    ],
)
def test_show_rejects_corrupted_jsonl_line(
    published_directory: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    line: str,
    reason: str,
) -> None:
    broken = _copy_directory(published_directory, tmp_path / "broken-jsonl")
    trades_path = broken / TRADE_FILENAME
    lines = trades_path.read_text(encoding="utf-8").splitlines()
    lines.extend(["  ", line])
    trades_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    exit_code = cli.main(["show", str(broken)])

    assert exit_code == 1
    error = capsys.readouterr().err
    assert f"{TRADE_FILENAME} 第 {len(lines)} 行" in error
    assert reason in error


@pytest.mark.parametrize(
    ("filename", "mutate"),
    [
        (
            MANIFEST_FILENAME,
            lambda payload: payload.update({"schema_version": 4}),
        ),
        (
            METRICS_FILENAME,
            lambda payload: payload.update({"schema_version": 4}),
        ),
        (
            DAILY_FILENAME,
            lambda payload: payload.update({"schema_version": 4}),
        ),
    ],
)
def test_show_rejects_unsupported_schema_version(
    published_directory: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    filename: str,
    mutate: Any,
) -> None:
    broken = _copy_directory(
        published_directory,
        tmp_path / f"unsupported-{filename}",
    )
    path = broken / filename
    if filename.endswith(".jsonl"):
        records = _read_jsonl(path)
        mutate(records[0])
        path.write_text(
            "".join(
                json.dumps(record, ensure_ascii=False) + "\n"
                for record in records
            ),
            encoding="utf-8",
        )
    else:
        payload = _read_json(path)
        mutate(payload)
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    exit_code = cli.main(["show", str(broken)])

    assert exit_code == 1
    error = capsys.readouterr().err
    assert filename in error
    assert "不支持" in error
    assert "4" in error


def test_show_rejects_manifest_record_count_mismatch(
    published_directory: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    broken = _copy_directory(published_directory, tmp_path / "count-mismatch")
    daily_path = broken / DAILY_FILENAME
    lines = daily_path.read_text(encoding="utf-8").splitlines()
    daily_path.write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8")

    exit_code = cli.main(["show", str(broken)])

    assert exit_code == 1
    error = capsys.readouterr().err
    assert DAILY_FILENAME in error
    assert "不一致" in error


def test_show_rejects_metrics_contradictions(
    published_directory: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    value_and_reason = _copy_directory(
        published_directory,
        tmp_path / "value-and-reason",
    )
    payload = _read_json(value_and_reason / METRICS_FILENAME)
    payload["metrics"] = {"profit_factor": "1.5"}
    payload["unavailable"] = {"profit_factor": "不应同时存在"}
    (value_and_reason / METRICS_FILENAME).write_text(
        json.dumps(payload, ensure_ascii=False),
        encoding="utf-8",
    )
    assert cli.main(["show", str(value_and_reason)]) == 1
    error = capsys.readouterr().err
    assert "profit_factor" in error

    null_without_reason = _copy_directory(
        published_directory,
        tmp_path / "null-without-reason",
    )
    payload = _read_json(null_without_reason / METRICS_FILENAME)
    payload["metrics"] = {"profit_factor": None}
    payload["unavailable"] = {}
    (null_without_reason / METRICS_FILENAME).write_text(
        json.dumps(payload, ensure_ascii=False),
        encoding="utf-8",
    )
    assert cli.main(["show", str(null_without_reason)]) == 1
    error = capsys.readouterr().err
    assert "profit_factor" in error
    assert "原因" in error

    seasonal_without_reason = _copy_directory(
        published_directory,
        tmp_path / "seasonal-without-reason",
    )
    payload = _read_json(seasonal_without_reason / METRICS_FILENAME)
    payload[SEASONAL_CALENDAR_MONTH_BUCKETS_KEY][0]["win_rate"] = None
    payload[SEASONAL_CALENDAR_MONTH_BUCKETS_KEY][0]["unavailable"] = {}
    (seasonal_without_reason / METRICS_FILENAME).write_text(
        json.dumps(payload, ensure_ascii=False),
        encoding="utf-8",
    )
    assert cli.main(["show", str(seasonal_without_reason)]) == 1
    error = capsys.readouterr().err
    assert "seasonal_calendar_month_buckets" in error
    assert "win_rate" in error
    assert "原因" in error

    monthly_without_reason = _copy_directory(
        published_directory,
        tmp_path / "monthly-without-reason",
    )
    payload = _read_json(monthly_without_reason / METRICS_FILENAME)
    payload[MONTHLY_RETURNS_KEY][0]["month_return"] = None
    payload[MONTHLY_RETURNS_KEY][0]["unavailable"] = {}
    (monthly_without_reason / METRICS_FILENAME).write_text(
        json.dumps(payload, ensure_ascii=False),
        encoding="utf-8",
    )
    assert cli.main(["show", str(monthly_without_reason)]) == 1
    error = capsys.readouterr().err
    assert MONTHLY_RETURNS_KEY in error
    assert "month_return" in error
    assert "原因" in error

    monthly_duplicate = _copy_directory(
        published_directory,
        tmp_path / "monthly-duplicate",
    )
    payload = _read_json(monthly_duplicate / METRICS_FILENAME)
    payload[MONTHLY_RETURNS_KEY].append(
        copy.deepcopy(payload[MONTHLY_RETURNS_KEY][-1])
    )
    (monthly_duplicate / METRICS_FILENAME).write_text(
        json.dumps(payload, ensure_ascii=False),
        encoding="utf-8",
    )
    assert cli.main(["show", str(monthly_duplicate)]) == 1
    error = capsys.readouterr().err
    assert MONTHLY_RETURNS_KEY in error
    assert "重复" in error

    bad_short_sample = _copy_directory(
        published_directory,
        tmp_path / "bad-short-sample",
    )
    payload = _read_json(bad_short_sample / METRICS_FILENAME)
    payload[SHORT_SAMPLE_KEY]["threshold_days"] = 0
    (bad_short_sample / METRICS_FILENAME).write_text(
        json.dumps(payload, ensure_ascii=False),
        encoding="utf-8",
    )
    assert cli.main(["show", str(bad_short_sample)]) == 1
    error = capsys.readouterr().err
    assert SHORT_SAMPLE_KEY in error
    assert "threshold_days" in error

    drawdown_without_reason = _copy_directory(
        published_directory,
        tmp_path / "drawdown-without-reason",
    )
    payload = _read_json(drawdown_without_reason / METRICS_FILENAME)
    payload[DRAWDOWN_DETAILS_KEY]["asset"]["max_amount_episode"] = None
    payload[DRAWDOWN_DETAILS_KEY]["asset"]["unavailable"].pop(
        "max_amount_episode", None
    )
    (drawdown_without_reason / METRICS_FILENAME).write_text(
        json.dumps(payload, ensure_ascii=False),
        encoding="utf-8",
    )
    assert cli.main(["show", str(drawdown_without_reason)]) == 1
    error = capsys.readouterr().err
    assert DRAWDOWN_DETAILS_KEY in error
    assert "max_amount_episode" in error
    assert "原因" in error

    drawdown_duplicate_reason = _copy_directory(
        published_directory,
        tmp_path / "drawdown-duplicate-reason",
    )
    payload = _read_json(drawdown_duplicate_reason / METRICS_FILENAME)
    payload[DRAWDOWN_DETAILS_KEY]["asset"]["max_amount_episode"] = {
        "peak_session": None,
        "trough_session": "2024-01-02T07:00:00+00:00",
        "recovered_at": None,
        "recovered": False,
    }
    payload[DRAWDOWN_DETAILS_KEY]["asset"]["unavailable"][
        "max_amount_episode"
    ] = "不应同时存在"
    (drawdown_duplicate_reason / METRICS_FILENAME).write_text(
        json.dumps(payload, ensure_ascii=False),
        encoding="utf-8",
    )
    assert cli.main(["show", str(drawdown_duplicate_reason)]) == 1
    error = capsys.readouterr().err
    assert "max_amount_episode" in error
    assert "同时" in error

    drawdown_bad_recovery = _copy_directory(
        published_directory,
        tmp_path / "drawdown-bad-recovery",
    )
    payload = _read_json(drawdown_bad_recovery / METRICS_FILENAME)
    payload[DRAWDOWN_DETAILS_KEY]["realized_equity"][
        "longest_duration_episode"
    ] = {
        "duration_sessions": 1,
        "start_session": "2024-01-02T07:00:00+00:00",
        "end_session": "2024-01-02T07:00:00+00:00",
        "peak_session": None,
        "recovered": True,
        "recovered_at": None,
    }
    payload[DRAWDOWN_DETAILS_KEY]["realized_equity"]["unavailable"].pop(
        "longest_duration_episode", None
    )
    (drawdown_bad_recovery / METRICS_FILENAME).write_text(
        json.dumps(payload, ensure_ascii=False),
        encoding="utf-8",
    )
    assert cli.main(["show", str(drawdown_bad_recovery)]) == 1
    error = capsys.readouterr().err
    assert "longest_duration_episode" in error
    assert "recovered" in error

    position_time_without_reason = _copy_directory(
        published_directory,
        tmp_path / "position-time-without-reason",
    )
    payload = _read_json(position_time_without_reason / METRICS_FILENAME)
    payload[POSITION_TIME_DETAILS_KEY]["max_flat_episode"] = None
    payload[POSITION_TIME_DETAILS_KEY]["unavailable"].pop(
        "max_flat_episode", None
    )
    (position_time_without_reason / METRICS_FILENAME).write_text(
        json.dumps(payload, ensure_ascii=False),
        encoding="utf-8",
    )
    assert cli.main(["show", str(position_time_without_reason)]) == 1
    error = capsys.readouterr().err
    assert POSITION_TIME_DETAILS_KEY in error
    assert "max_flat_episode" in error
    assert "原因" in error

    position_time_bad_duration = _copy_directory(
        published_directory,
        tmp_path / "position-time-bad-duration",
    )
    payload = _read_json(position_time_bad_duration / METRICS_FILENAME)
    payload[POSITION_TIME_DETAILS_KEY]["max_flat_episode"] = {
        "start_session": "2024-01-02T07:00:00+00:00",
        "end_session": "2024-01-02T07:00:00+00:00",
        "duration_sessions": 0,
    }
    payload[POSITION_TIME_DETAILS_KEY]["unavailable"].pop(
        "max_flat_episode", None
    )
    (position_time_bad_duration / METRICS_FILENAME).write_text(
        json.dumps(payload, ensure_ascii=False),
        encoding="utf-8",
    )
    assert cli.main(["show", str(position_time_bad_duration)]) == 1
    error = capsys.readouterr().err
    assert "duration_sessions" in error

    position_time_bad_excluded = _copy_directory(
        published_directory,
        tmp_path / "position-time-bad-excluded",
    )
    payload = _read_json(position_time_bad_excluded / METRICS_FILENAME)
    payload[POSITION_TIME_DETAILS_KEY][
        "exposure_ratio_excluded_sessions"
    ].append({"session": "2024-01-02T07:00:00+00:00", "nav": "0"})
    (position_time_bad_excluded / METRICS_FILENAME).write_text(
        json.dumps(payload, ensure_ascii=False),
        encoding="utf-8",
    )
    assert cli.main(["show", str(position_time_bad_excluded)]) == 1
    error = capsys.readouterr().err
    assert "exposure_ratio_excluded_sessions" in error
    assert "reason" in error


def test_show_prints_sorted_v3_strategy_parameters(
    published_directory: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    manifest_path = published_directory / MANIFEST_FILENAME
    manifest = _read_json(manifest_path)
    manifest["strategy"]["parameters"] = {
        "zeta": "1.5",
        "alpha": 3,
        "beta": "10",
    }
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )

    assert cli.main(["show", str(published_directory)]) == 0
    output = capsys.readouterr().out
    assert "策略参数：alpha=3，beta=10，zeta=1.5" in output


def test_show_rejects_v3_missing_strategy_parameters(
    published_directory: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    manifest_path = published_directory / MANIFEST_FILENAME
    manifest = _read_json(manifest_path)
    manifest["strategy"].pop("parameters")
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )

    assert cli.main(["show", str(published_directory)]) == 1
    error = capsys.readouterr().err
    assert "parameters" in error


@pytest.mark.parametrize("old_version", [1, 2])
def test_show_reads_old_package_without_strategy_or_market_store(
    published_directory: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    old_version: int,
) -> None:
    broken = _copy_directory(published_directory, tmp_path / f"history-v{old_version}")
    manifest_path = broken / MANIFEST_FILENAME
    manifest = _read_json(manifest_path)
    manifest["schema_version"] = old_version
    manifest["strategy"] = {"id": "retired-strategy", "version": "9.9"}
    if old_version == 1:
        manifest.pop("validation", None)
    for ref in manifest["artifacts"].values():
        ref["schema_version"] = old_version
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    metrics_path = broken / METRICS_FILENAME
    metrics = _read_json(metrics_path)
    metrics["schema_version"] = old_version
    metrics_path.write_text(
        json.dumps(metrics, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    for filename in (
        DAILY_FILENAME,
        POSITION_FILENAME,
        EXECUTION_FILENAME,
        TRADE_FILENAME,
    ):
        records = _read_jsonl(broken / filename)
        for record in records:
            record["schema_version"] = old_version
        (broken / filename).write_text(
            "".join(
                json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n"
                for record in records
            ),
            encoding="utf-8",
        )

    def forbidden(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("旧结果包只读查看不得访问行情库或策略登记")

    monkeypatch.setattr(cli, "get_settings", forbidden)
    monkeypatch.setattr(cli, "MarketStore", forbidden)
    monkeypatch.setattr(cli, "prepare_single_backtest", forbidden)
    monkeypatch.setattr(cli, "publish_prepared_single_backtest", forbidden)
    before = _snapshot(broken)

    assert cli.main(["show", str(broken)]) == 0
    output = capsys.readouterr().out
    assert _snapshot(broken) == before
    assert f"结果 schema 版本：{old_version}（口径/公式版本：1）" in output
    assert "策略：retired-strategy（版本 9.9）" in output
    assert "策略参数：当时未记录" in output
