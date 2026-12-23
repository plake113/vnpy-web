"""回测 CLI ``compare`` 首次执行事件差异定位测试（issue #80）。

用真实发布出的结果包与只读修改副本做黑盒验证：

- 按会话时间与会话内执行顺序核对事件类型、仓位批次、价格、数量、费用与原因，
  覆盖成交与非成交事件；仅比较账本字段，不比较运行内序号；
- 展示首次差异的会话与两侧原始记录及差异字段；一侧缺少事件时明确标注，并通过
  序列对齐避免后续事件错位；完全一致时报告未发现执行差异；
- 保留原可比性提示，不以成交时刻反推未记录信号，不作优劣判断；
- 交换 A/B 后两侧记录与字段值正确互换，原结果包字节保持不变；
- 执行记录损坏时明确失败且不改写结果包。
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from app.cli import backtest as cli
from app.services.backtest import (
    EXECUTION_FILENAME,
    MANIFEST_FILENAME,
)
from tests.test_cli_backtest import (
    _run_args,
    install_settings,
    seed_database,
    write_market_fixture,
)

_SESSION_1 = "2024-01-02T07:00:00+00:00"
_SESSION_2 = "2024-01-03T07:00:00+00:00"
_SESSION_3 = "2024-01-04T07:00:00+00:00"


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


def _write_executions(
    directory: Path,
    records: list[dict[str, Any]],
) -> None:
    _write_jsonl(directory / EXECUTION_FILENAME, records)
    manifest_path = directory / MANIFEST_FILENAME
    manifest = _read_json(manifest_path)
    manifest["artifacts"][EXECUTION_FILENAME]["record_count"] = len(records)
    _write_json(manifest_path, manifest)


def _event(
    template: dict[str, Any],
    *,
    seq: int,
    session_ts: str,
    kind: str,
    reason: Any = None,
    lot_id: Any = None,
    price: Any = None,
    qty: Any = None,
    fee: Any = None,
    realized_pnl: Any = None,
) -> dict[str, Any]:
    record = dict(template)
    record.update(
        {
            "seq": seq,
            "session_ts": session_ts,
            "kind": kind,
            "reason": reason,
            "lot_id": lot_id,
            "price": price,
            "qty": qty,
            "fee": fee,
            "realized_pnl": realized_pnl,
        }
    )
    return record


def _forbid_offline_operations(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("离线对比不得访问行情库、数据库或重跑策略")

    monkeypatch.setattr(cli, "get_settings", forbidden)
    monkeypatch.setattr(cli, "MarketStore", forbidden)
    monkeypatch.setattr(cli, "prepare_single_backtest", forbidden)
    monkeypatch.setattr(cli, "publish_prepared_single_backtest", forbidden)
    monkeypatch.setattr(cli, "load_instrument_metadata", forbidden)


def _execution_section(output: str) -> str:
    marker = "执行事件差异："
    index = output.index(marker)
    return output[index:]


def test_compare_identical_execution_sequences_report_no_difference(
    base_package: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _forbid_offline_operations(monkeypatch)
    candidate = _copy_directory(base_package, tmp_path / "candidate")
    before = (_snapshot(base_package), _snapshot(candidate))
    expected_count = len(_read_jsonl(base_package / EXECUTION_FILENAME))

    assert cli.main(["compare", str(base_package), str(candidate)]) == 0
    output = capsys.readouterr().out
    assert (_snapshot(base_package), _snapshot(candidate)) == before
    section = _execution_section(output)
    assert (
        f"执行事件数：A={expected_count}，B={expected_count}" in section
    )
    assert "未发现执行差异" in section
    assert "首次执行差异会话" not in section

    assert cli.main(["compare", str(candidate), str(base_package)]) == 0
    reverse = capsys.readouterr().out
    assert "未发现执行差异" in _execution_section(reverse)


@pytest.mark.parametrize(
    ("field", "label", "a_value", "b_value", "a_text", "b_text"),
    [
        ("kind", "事件类型", "open", "close", "open", "close"),
        ("lot_id", "仓位批次", 1, 2, "1", "2"),
        ("price", "价格", "102", "103", "102", "103"),
        ("qty", "数量", 100, 200, "100", "200"),
        ("fee", "费用", "0", "0.5", "0", "0.5"),
        (
            "reason",
            "原因",
            "策略全量平仓",
            "策略部分平仓",
            "策略全量平仓",
            "策略部分平仓",
        ),
    ],
)
def test_compare_detects_each_compared_execution_field(
    base_package: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    field: str,
    label: str,
    a_value: Any,
    b_value: Any,
    a_text: str,
    b_text: str,
) -> None:
    _forbid_offline_operations(monkeypatch)
    candidate = _copy_directory(base_package, tmp_path / "candidate")
    template = _read_jsonl(base_package / EXECUTION_FILENAME)[0]
    a_defaults: dict[str, Any] = {
        "kind": "close",
        "lot_id": 1,
        "price": "102",
        "qty": 100,
        "fee": "0",
        "reason": "策略全量平仓",
        "realized_pnl": "100",
    }
    b_defaults = dict(a_defaults)
    a_defaults[field] = a_value
    b_defaults[field] = b_value
    _write_executions(
        base_package,
        [
            _event(
                template,
                seq=1,
                session_ts=_SESSION_1,
                **a_defaults,
            )
        ],
    )
    _write_executions(
        candidate,
        [
            _event(
                template,
                seq=1,
                session_ts=_SESSION_1,
                **b_defaults,
            )
        ],
    )

    assert cli.main(["compare", str(base_package), str(candidate)]) == 0
    output = capsys.readouterr().out
    section = _execution_section(output)
    assert f"首次执行差异会话：{_SESSION_1}" in section
    assert f"- {label}（{field}）：A={a_text}，B={b_text}" in section

    assert cli.main(["compare", str(candidate), str(base_package)]) == 0
    reverse = _execution_section(capsys.readouterr().out)
    assert f"- {label}（{field}）：A={b_text}，B={a_text}" in reverse


def test_compare_shows_first_difference_in_same_session_multi_event_sequence(
    base_package: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _forbid_offline_operations(monkeypatch)
    candidate = _copy_directory(base_package, tmp_path / "candidate")
    template = _read_jsonl(base_package / EXECUTION_FILENAME)[0]
    a_records = [
        _event(
            template,
            seq=1,
            session_ts=_SESSION_1,
            kind="open",
            reason="策略开仓",
            lot_id=1,
            price="102",
            qty=100,
            fee="0",
        ),
        _event(
            template,
            seq=2,
            session_ts=_SESSION_1,
            kind="stop_update",
            reason="止损收紧",
            lot_id=1,
            price="101",
        ),
        _event(
            template,
            seq=3,
            session_ts=_SESSION_1,
            kind="close",
            reason="策略全量平仓",
            lot_id=1,
            price="105",
            qty=100,
            fee="0",
            realized_pnl="300",
        ),
    ]
    b_records = [dict(record) for record in a_records]
    b_records[2]["fee"] = "0.5"
    b_records.append(
        _event(
            template,
            seq=4,
            session_ts=_SESSION_2,
            kind="skipped",
            reason="后续会话的事件不应替代首次差异",
        )
    )
    _write_executions(base_package, a_records)
    _write_executions(candidate, b_records)
    before = (_snapshot(base_package), _snapshot(candidate))

    assert cli.main(["compare", str(base_package), str(candidate)]) == 0
    output = capsys.readouterr().out
    assert (_snapshot(base_package), _snapshot(candidate)) == before
    section = _execution_section(output)
    assert "执行事件数：A=3，B=4" in section
    assert f"首次执行差异会话：{_SESSION_1}" in section
    assert "差异类型：同一会话两侧对应事件字段不同" in section
    assert "- 费用（fee）：A=0，B=0.5" in section
    assert "A：seq=3，会话=2024-01-02T07:00:00+00:00，事件类型=close" in section
    assert "B：seq=3，会话=2024-01-02T07:00:00+00:00，事件类型=close" in section
    assert "后续会话的事件不应替代首次差异" not in output
    assert "首次执行差异会话：2024-01-03" not in section


def test_compare_compares_non_fill_events_with_nullable_fields(
    base_package: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _forbid_offline_operations(monkeypatch)
    candidate = _copy_directory(base_package, tmp_path / "candidate")
    template = _read_jsonl(base_package / EXECUTION_FILENAME)[0]
    a_records = [
        _event(
            template,
            seq=1,
            session_ts=_SESSION_1,
            kind="open",
            reason="策略开仓",
            lot_id=1,
            price="102",
            qty=100,
            fee="0",
        ),
        _event(
            template,
            seq=2,
            session_ts=_SESSION_1,
            kind="skipped",
            reason="下一根不可买入，开仓意图过期",
        ),
    ]
    b_records = [dict(record) for record in a_records]
    b_records[1]["reason"] = "下一根不可卖出，平仓意图过期"
    _write_executions(base_package, a_records)
    _write_executions(candidate, b_records)

    assert cli.main(["compare", str(base_package), str(candidate)]) == 0
    output = capsys.readouterr().out
    section = _execution_section(output)
    assert (
        "- 原因（reason）：A=下一根不可买入，开仓意图过期，"
        "B=下一根不可卖出，平仓意图过期"
    ) in section
    assert "事件类型=skipped" in section
    assert "价格=null" in section
    assert "数量=null" in section
    assert "费用=null" in section
    assert "价格（price）" not in section


def test_compare_missing_event_does_not_misalign_later_events(
    base_package: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _forbid_offline_operations(monkeypatch)
    candidate = _copy_directory(base_package, tmp_path / "candidate")
    template = _read_jsonl(base_package / EXECUTION_FILENAME)[0]
    open_event = _event(
        template,
        seq=1,
        session_ts=_SESSION_1,
        kind="open",
        reason="策略开仓",
        lot_id=1,
        price="102",
        qty=100,
        fee="0",
    )
    stop_event = _event(
        template,
        seq=2,
        session_ts=_SESSION_1,
        kind="stop_update",
        reason="止损收紧",
        lot_id=1,
        price="101",
    )
    close_event = _event(
        template,
        seq=3,
        session_ts=_SESSION_1,
        kind="close",
        reason="策略全量平仓",
        lot_id=1,
        price="105",
        qty=100,
        fee="0",
        realized_pnl="300",
    )
    # A 比 B 多一条 open；B 后续事件序号整体前移但内容一致，不得错位成字段/顺序差异。
    _write_executions(base_package, [open_event, stop_event, close_event])
    b_records = [dict(stop_event), dict(close_event)]
    b_records[0]["seq"] = 1
    b_records[1]["seq"] = 2
    _write_executions(candidate, b_records)
    before = (_snapshot(base_package), _snapshot(candidate))

    assert cli.main(["compare", str(base_package), str(candidate)]) == 0
    output = capsys.readouterr().out
    assert (_snapshot(base_package), _snapshot(candidate)) == before
    section = _execution_section(output)
    assert "差异类型：B 在该会话缺少对应事件（A 侧有记录）" in section
    assert "A：seq=1" in section and "事件类型=open" in section
    assert "B：该会话无对应事件" in section
    assert "stop_update" not in section
    assert "事件类型=close" not in section

    # 反向对比：A 缺少事件，B 侧保留该记录。
    assert cli.main(["compare", str(candidate), str(base_package)]) == 0
    reverse = _execution_section(capsys.readouterr().out)
    assert "差异类型：A 在该会话缺少对应事件（B 侧有记录）" in reverse
    assert "A：该会话无对应事件" in reverse
    assert "B：seq=1" in reverse and "事件类型=open" in reverse


def test_compare_detects_inserted_middle_event_without_misalignment(
    base_package: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _forbid_offline_operations(monkeypatch)
    candidate = _copy_directory(base_package, tmp_path / "candidate")
    template = _read_jsonl(base_package / EXECUTION_FILENAME)[0]
    open_event = _event(
        template,
        seq=1,
        session_ts=_SESSION_1,
        kind="open",
        reason="策略开仓",
        lot_id=1,
        price="102",
        qty=100,
        fee="0",
    )
    close_event = _event(
        template,
        seq=2,
        session_ts=_SESSION_1,
        kind="close",
        reason="策略全量平仓",
        lot_id=1,
        price="105",
        qty=100,
        fee="0",
        realized_pnl="300",
    )
    inserted = _event(
        template,
        seq=2,
        session_ts=_SESSION_1,
        kind="stop_update",
        reason="止损收紧",
        lot_id=1,
        price="101",
    )
    _write_executions(base_package, [open_event, close_event])
    b_close = dict(close_event)
    b_close["seq"] = 3
    _write_executions(candidate, [open_event, inserted, b_close])

    assert cli.main(["compare", str(base_package), str(candidate)]) == 0
    section = _execution_section(capsys.readouterr().out)
    assert "差异类型：A 在该会话缺少对应事件（B 侧有记录）" in section
    assert "A：该会话无对应事件" in section
    assert "B：seq=2" in section and "事件类型=stop_update" in section
    assert "事件类型=close" not in section


def test_compare_orders_execution_difference_by_session_time(
    base_package: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _forbid_offline_operations(monkeypatch)
    candidate = _copy_directory(base_package, tmp_path / "candidate")
    template = _read_jsonl(base_package / EXECUTION_FILENAME)[0]
    session_2_event = _event(
        template,
        seq=1,
        session_ts=_SESSION_2,
        kind="close",
        reason="策略全量平仓",
        lot_id=1,
        price="105",
        qty=100,
        fee="0",
        realized_pnl="300",
    )
    session_1_event = _event(
        template,
        seq=2,
        session_ts=_SESSION_1,
        kind="open",
        reason="策略开仓",
        lot_id=1,
        price="102",
        qty=100,
        fee="0",
    )
    later_event = _event(
        template,
        seq=3,
        session_ts=_SESSION_3,
        kind="skipped",
        reason="另一会话事件",
    )
    # 故意逆序写入文件：比较仍应按会话时间排序，先定位较早会话的差异。
    _write_executions(base_package, [session_2_event, session_1_event, later_event])
    b_session_2 = dict(session_2_event)
    b_session_2["price"] = "106"
    b_session_1 = dict(session_1_event)
    b_session_1["price"] = "103"
    b_later = dict(later_event)
    b_later["reason"] = "另一会话不同原因"
    _write_executions(candidate, [b_session_2, b_session_1, b_later])

    assert cli.main(["compare", str(base_package), str(candidate)]) == 0
    section = _execution_section(capsys.readouterr().out)
    assert f"首次执行差异会话：{_SESSION_1}" in section
    assert "- 价格（price）：A=102，B=103" in section
    assert "A=105，B=106" not in section
    assert "另一会话不同原因" not in section


def test_compare_single_side_empty_executions_marks_missing(
    base_package: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _forbid_offline_operations(monkeypatch)
    candidate = _copy_directory(base_package, tmp_path / "candidate")
    template = _read_jsonl(base_package / EXECUTION_FILENAME)[0]
    _write_executions(
        base_package,
        [
            _event(
                template,
                seq=1,
                session_ts=_SESSION_1,
                kind="open",
                reason="策略开仓",
                lot_id=1,
                price="102",
                qty=100,
                fee="0",
            )
        ],
    )
    _write_executions(candidate, [])
    before = (_snapshot(base_package), _snapshot(candidate))

    assert cli.main(["compare", str(base_package), str(candidate)]) == 0
    output = capsys.readouterr().out
    assert (_snapshot(base_package), _snapshot(candidate)) == before
    section = _execution_section(output)
    assert "执行事件数：A=1，B=0" in section
    assert "差异类型：B 在该会话缺少对应事件（A 侧有记录）" in section
    assert "A：seq=1" in section
    assert "B：该会话无对应事件" in section

    assert cli.main(["compare", str(candidate), str(base_package)]) == 0
    reverse = _execution_section(capsys.readouterr().out)
    assert "差异类型：A 在该会话缺少对应事件（B 侧有记录）" in reverse
    assert "A：该会话无对应事件" in reverse


def test_compare_execution_difference_keeps_comparability_hint_and_no_judgement(
    base_package: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _forbid_offline_operations(monkeypatch)
    candidate = _copy_directory(base_package, tmp_path / "candidate")
    template = _read_jsonl(base_package / EXECUTION_FILENAME)[0]
    _write_executions(
        base_package,
        [
            _event(
                template,
                seq=1,
                session_ts=_SESSION_1,
                kind="close",
                reason="策略全量平仓",
                lot_id=1,
                price="105",
                qty=100,
                fee="0",
                realized_pnl="300",
            )
        ],
    )
    _write_executions(
        candidate,
        [
            _event(
                template,
                seq=1,
                session_ts=_SESSION_1,
                kind="close",
                reason="策略全量平仓",
                lot_id=1,
                price="105",
                qty=100,
                fee="0.5",
                realized_pnl="250",
            )
        ],
    )
    manifest_path = candidate / MANIFEST_FILENAME
    manifest = _read_json(manifest_path)
    manifest["initial_capital"] = "200000"
    _write_json(manifest_path, manifest)
    before = (_snapshot(base_package), _snapshot(candidate))

    assert cli.main(["compare", str(base_package), str(candidate)]) == 0
    output = capsys.readouterr().out
    assert (_snapshot(base_package), _snapshot(candidate)) == before
    assert "可比性：条件不同" in output
    section = _execution_section(output)
    assert "- 费用（fee）：A=0，B=0.5" in section
    assert "提示：当前可比性为条件不同" in section
    assert "不作归因或优劣判断" in section
    assert "不以成交时刻反推未记录信号，不作优劣判断" in section


@pytest.mark.parametrize(
    ("mutate", "error_text"),
    [
        (
            lambda record: record.pop("session_ts"),
            "缺少非空字符串字段 'session_ts'",
        ),
        (
            lambda record: record.__setitem__("session_ts", "2024-01-02T07:00:00"),
            "session_ts 必须带时区",
        ),
        (
            lambda record: record.__setitem__("seq", 0),
            "seq 必须是正整数",
        ),
    ],
    ids=["missing_session_ts", "naive_session_ts", "non_positive_seq"],
)
def test_compare_rejects_malformed_execution_record_without_writing(
    base_package: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    mutate: Any,
    error_text: str,
) -> None:
    _forbid_offline_operations(monkeypatch)
    candidate = _copy_directory(base_package, tmp_path / "candidate")
    records = _read_jsonl(candidate / EXECUTION_FILENAME)
    mutate(records[0])
    _write_executions(candidate, records)
    before = (_snapshot(base_package), _snapshot(candidate))

    exit_code = cli.main(["compare", str(base_package), str(candidate)])

    assert exit_code == 1
    error = capsys.readouterr().err
    assert "失败" in error
    assert error_text in error
    assert (_snapshot(base_package), _snapshot(candidate)) == before
