"""只读结果目录查看（issue #51）。

``load_result_view`` 从已发布的回测结果目录读取六类产物，并做只读的契约校验：

- 目录与六类文件必须存在；JSON 必须能解析为对象，JSONL 每行必须是对象；
- 所有产物的 schema 名与 schema 版本必须受支持且与 manifest 一致；
- manifest 声明的记录数、实际会话数与逐日行数必须互相对得上；
- ``metrics.json`` 中每个指标要么有数值，要么在 ``unavailable`` 里给出原因，
  同一指标不得同时有数值与不可用原因；``null`` 若无原因视为损坏。

本模块只读文件、不写文件系统、不访问行情库/数据库，也不重新计算任何指标；
数值展示交给调用方（CLI）格式化为文本。
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from app.services.backtest.encoding import canonical_decimal
from app.services.backtest.metrics import (
    DRAWDOWN_DETAIL_UNITS_KEY,
    DRAWDOWN_DETAILS_KEY,
    MONTHLY_RETURN_UNITS,
    MONTHLY_RETURN_UNITS_KEY,
    MONTHLY_RETURNS_KEY,
    POSITION_TIME_DETAIL_UNITS_KEY,
    POSITION_TIME_DETAILS_KEY,
    SEASONAL_CALENDAR_MONTH_BUCKET_UNITS,
    SEASONAL_CALENDAR_MONTH_BUCKET_UNITS_KEY,
    SEASONAL_CALENDAR_MONTH_BUCKETS_KEY,
    SHORT_SAMPLE_KEY,
)
from app.services.backtest.package import (
    ARTIFACT_FILENAMES,
    DAILY_FILENAME,
    DAILY_SCHEMA,
    EXECUTION_FILENAME,
    EXECUTION_SCHEMA,
    MANIFEST_FILENAME,
    MANIFEST_SCHEMA,
    METRICS_FILENAME,
    METRICS_SCHEMA,
    POSITION_FILENAME,
    POSITION_SCHEMA,
    TRADE_FILENAME,
    TRADE_SCHEMA,
)

__all__ = [
    "SUPPORTED_RESULT_SCHEMA_VERSIONS",
    "ResultView",
    "UnsupportedResultSchemaVersionError",
    "load_result_view",
]

#: 只读查看兼容的结果包版本；v1 / v2 旧包保持原样可读，新发布写 v3。
SUPPORTED_RESULT_SCHEMA_VERSIONS: tuple[int, ...] = (1, 2, 3)

_EXPECTED_ARTIFACT_SCHEMAS: dict[str, str] = {
    MANIFEST_FILENAME: MANIFEST_SCHEMA,
    DAILY_FILENAME: DAILY_SCHEMA,
    POSITION_FILENAME: POSITION_SCHEMA,
    EXECUTION_FILENAME: EXECUTION_SCHEMA,
    TRADE_FILENAME: TRADE_SCHEMA,
    METRICS_FILENAME: METRICS_SCHEMA,
}

_RECORD_FILES: tuple[tuple[str, str], ...] = (
    (DAILY_FILENAME, DAILY_SCHEMA),
    (POSITION_FILENAME, POSITION_SCHEMA),
    (EXECUTION_FILENAME, EXECUTION_SCHEMA),
    (TRADE_FILENAME, TRADE_SCHEMA),
)

_MONTH_LABEL_PATTERN = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


class UnsupportedResultSchemaVersionError(ValueError):
    """结果 schema 版本不在当前只读查看支持范围内。"""

    def __init__(self, message: str, *, schema_version: int | None = None) -> None:
        super().__init__(message)
        self.schema_version = schema_version


@dataclass(frozen=True, slots=True)
class ResultView:
    """一次已发布结果目录的只读内容（均已通过契约校验）。"""

    directory: Path
    manifest: Mapping[str, Any]
    metrics: Mapping[str, Any]
    daily: tuple[Mapping[str, Any], ...]
    positions: tuple[Mapping[str, Any], ...]
    executions: tuple[Mapping[str, Any], ...]
    trades: tuple[Mapping[str, Any], ...]


def _resolve_directory(directory: Path | str) -> Path:
    if isinstance(directory, str):
        if not directory.strip():
            raise ValueError("结果目录不能为空")
        path = Path(directory)
    elif isinstance(directory, Path):
        path = directory
    else:
        raise ValueError(f"结果目录必须是 Path 或字符串：{directory!r}")
    if not path.exists():
        raise FileNotFoundError(f"结果目录不存在：{path}")
    if not path.is_dir():
        raise NotADirectoryError(f"结果路径不是目录：{path}")
    return path


def _read_text(directory: Path, filename: str) -> str:
    path = directory / filename
    if not path.is_file():
        raise FileNotFoundError(f"结果目录缺少结果文件：{filename}")
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"结果文件 {filename} 不是合法 UTF-8：{exc}") from exc


def _reject_json_constant(token: str) -> Any:
    raise ValueError(f"不允许的 JSON 常量：{token}")


def _parse_json_object(text: str, *, filename: str) -> dict[str, Any]:
    try:
        payload = json.loads(text, parse_constant=_reject_json_constant)
    except ValueError as exc:
        raise ValueError(
            f"结果文件 {filename} 不是合法 JSON：{exc}"
        ) from exc
    if not isinstance(payload, dict):
        raise ValueError(f"结果文件 {filename} 必须是 JSON 对象")
    return payload


def _parse_jsonl(text: str, *, filename: str) -> tuple[dict[str, Any], ...]:
    records: list[dict[str, Any]] = []
    # 每份账本复用一个解码器，仍逐行校验，保留原始文件行号和非法常量诊断。
    decode = json.JSONDecoder(parse_constant=_reject_json_constant).decode
    for line_number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            # json.loads 会单独报告 BOM，JSONDecoder.decode 只给出普通语法错误。
            if line.startswith("\ufeff"):
                record = json.loads(line, parse_constant=_reject_json_constant)
            else:
                record = decode(line)
        except ValueError as exc:
            raise ValueError(
                f"结果文件 {filename} 第 {line_number} 行不是合法 JSON：{exc}"
            ) from exc
        if not isinstance(record, dict):
            raise ValueError(
                f"结果文件 {filename} 第 {line_number} 行必须是 JSON 对象"
            )
        records.append(record)
    return tuple(records)


def _require_str(
    payload: Mapping[str, Any],
    key: str,
    *,
    name: str,
) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} 缺少非空字符串字段 {key!r}")
    return value


def _require_mapping(
    payload: Mapping[str, Any],
    key: str,
    *,
    name: str,
) -> Mapping[str, Any]:
    value = payload.get(key)
    if not isinstance(value, dict):
        raise ValueError(f"{name} 缺少对象字段 {key!r}")
    return value


def _require_int(
    payload: Mapping[str, Any],
    key: str,
    *,
    name: str,
) -> int:
    value = payload.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} 缺少整数字段 {key!r}")
    return value


def _check_schema(
    payload: Mapping[str, Any],
    expected: str,
    *,
    name: str,
) -> None:
    schema = payload.get("schema")
    if schema != expected:
        raise ValueError(
            f"{name} 的 schema 不符：期望 {expected!r}，实际 {schema!r}"
        )


def _check_version(
    payload: Mapping[str, Any],
    *,
    name: str,
    expected: int | None = None,
) -> int:
    version = payload.get("schema_version")
    if isinstance(version, bool) or not isinstance(version, int):
        raise ValueError(
            f"{name} 缺少合法的 schema_version：{version!r}"
        )
    if version not in SUPPORTED_RESULT_SCHEMA_VERSIONS:
        supported = ", ".join(str(item) for item in SUPPORTED_RESULT_SCHEMA_VERSIONS)
        raise UnsupportedResultSchemaVersionError(
            f"不支持的结果 schema 版本：{name} 为 {version}，"
            f"当前仅支持 {supported}",
            schema_version=version,
        )
    if expected is not None and version != expected:
        raise ValueError(
            "包内结果 schema 版本不一致："
            f"{name} 为 {version}，manifest 为 {expected}"
        )
    return version


def _validate_strategy_parameters(
    strategy: Mapping[str, Any],
    *,
    name: str,
) -> None:
    """校验 v3 清单中的生效参数：必须显式给出对象，整数或规范十进制字符串。"""
    if "parameters" not in strategy:
        raise ValueError(
            f"{name} 缺少必需字段 'parameters'（v3 必须记录生效策略参数）"
        )
    parameters = strategy["parameters"]
    if not isinstance(parameters, dict):
        raise ValueError(f"{name}.parameters 必须是对象")
    for key, value in parameters.items():
        label = f"{name}.parameters.{key}"
        if not isinstance(key, str) or not key.strip():
            raise ValueError(
                f"{name}.parameters 的键必须是非空字符串：{key!r}"
            )
        if key != key.strip():
            raise ValueError(
                f"{name}.parameters 的键不能包含首尾空白：{key!r}"
            )
        if isinstance(value, bool):
            raise ValueError(f"{label} 不能是布尔值：{value!r}")
        if isinstance(value, int):
            continue
        if isinstance(value, str):
            try:
                canonical = canonical_decimal(
                    Decimal(value), name=label
                )
            except (InvalidOperation, ValueError) as exc:
                raise ValueError(
                    f"{label} 必须是整数或规范十进制字符串：{value!r}"
                ) from exc
            if canonical != value:
                raise ValueError(
                    f"{label} 不是规范十进制字符串：{value!r}"
                    f"（规范形式为 {canonical!r}）"
                )
            continue
        raise ValueError(
            f"{label} 必须是整数或规范十进制字符串：{value!r}"
        )


def _validate_manifest(manifest: Mapping[str, Any]) -> int:
    name = MANIFEST_FILENAME
    _check_schema(manifest, MANIFEST_SCHEMA, name=name)
    version = _check_version(manifest, name=name)
    _require_str(manifest, "formula_version", name=name)
    _require_str(manifest, "run_id", name=name)
    _require_str(manifest, "created_at", name=name)
    _require_str(manifest, "instrument_key", name=name)
    _require_str(manifest, "initial_capital", name=name)

    engine = _require_mapping(manifest, "engine", name=name)
    _require_str(engine, "id", name=f"{name}.engine")
    _require_str(engine, "version", name=f"{name}.engine")
    strategy = _require_mapping(manifest, "strategy", name=name)
    _require_str(strategy, "id", name=f"{name}.strategy")
    _require_str(strategy, "version", name=f"{name}.strategy")
    if version >= 3:
        _validate_strategy_parameters(strategy, name=f"{name}.strategy")

    requested = _require_mapping(manifest, "requested_date_range", name=name)
    _require_str(
        requested, "start_date", name=f"{name}.requested_date_range"
    )
    _require_str(requested, "end_date", name=f"{name}.requested_date_range")

    actual = _require_mapping(manifest, "actual_sessions", name=name)
    _require_str(actual, "first_session", name=f"{name}.actual_sessions")
    _require_str(actual, "last_session", name=f"{name}.actual_sessions")
    session_count = _require_int(
        actual, "session_count", name=f"{name}.actual_sessions"
    )
    if session_count < 0:
        raise ValueError(
            f"{name}.actual_sessions.session_count 不能为负数：{session_count}"
        )

    artifacts = _require_mapping(manifest, "artifacts", name=name)
    for filename in ARTIFACT_FILENAMES:
        ref = artifacts.get(filename)
        if not isinstance(ref, dict):
            raise ValueError(
                f"{name}.artifacts 缺少产物引用：{filename}"
            )
        label = f"{name}.artifacts[{filename}]"
        _check_schema(
            ref, _EXPECTED_ARTIFACT_SCHEMAS[filename], name=label
        )
        _check_version(ref, name=label, expected=version)

    if version >= 2:
        validation = _require_mapping(manifest, "validation", name=name)
        _require_str(validation, "rule_version", name=f"{name}.validation")
        checked_rows = _require_int(
            validation, "checked_rows", name=f"{name}.validation"
        )
        if checked_rows < 0:
            raise ValueError(
                f"{name}.validation.checked_rows 不能为负数：{checked_rows}"
            )
        batches = validation.get("batches")
        if not isinstance(batches, list):
            raise ValueError(f"{name}.validation.batches 必须是列表")
        for index, batch in enumerate(batches):
            label = f"{name}.validation.batches[{index}]"
            if not isinstance(batch, dict):
                raise ValueError(f"{label} 必须是对象")
            for key in ("batch_id", "source", "evidence_type"):
                _require_str(batch, key, name=label)
    return version


def _validate_records(
    records: tuple[dict[str, Any], ...],
    *,
    filename: str,
    schema: str,
    expected_version: int,
) -> None:
    for index, record in enumerate(records, start=1):
        label = f"{filename} 第 {index} 条记录"
        _check_schema(record, schema, name=label)
        _check_version(record, name=label, expected=expected_version)


def _validate_daily_rows(
    daily: tuple[dict[str, Any], ...],
    *,
    manifest: Mapping[str, Any],
) -> None:
    if not daily:
        raise ValueError("结果文件 daily.jsonl 为空，无法给出净值摘要")
    actual = manifest["actual_sessions"]
    for index, row in enumerate(daily, start=1):
        label = f"{DAILY_FILENAME} 第 {index} 条记录"
        _require_str(row, "as_of", name=label)
        _require_str(row, "nav", name=label)
        _require_str(row, "realized_equity", name=label)
        _require_str(row, "available_funds", name=label)
        position_qty = _require_int(row, "position_qty", name=label)
        if position_qty < 0:
            raise ValueError(f"{label} 的 position_qty 不能为负数")
    if len(daily) != actual["session_count"]:
        raise ValueError(
            f"结果文件 {DAILY_FILENAME} 记录数与 manifest 不一致："
            f"{len(daily)} != {actual['session_count']}"
        )
    if daily[0]["as_of"] != actual["first_session"]:
        raise ValueError(
            f"{DAILY_FILENAME} 首行 as_of 与 manifest 实际首会话不一致："
            f"{daily[0]['as_of']!r} != {actual['first_session']!r}"
        )
    if daily[-1]["as_of"] != actual["last_session"]:
        raise ValueError(
            f"{DAILY_FILENAME} 末行 as_of 与 manifest 实际末会话不一致："
            f"{daily[-1]['as_of']!r} != {actual['last_session']!r}"
        )


def _validate_executions(
    executions: tuple[dict[str, Any], ...],
) -> None:
    for index, event in enumerate(executions, start=1):
        label = f"{EXECUTION_FILENAME} 第 {index} 条记录"
        _require_str(event, "kind", name=label)


def _validate_artifact_counts(
    manifest: Mapping[str, Any],
    *,
    counts: Mapping[str, int],
) -> None:
    artifacts = manifest["artifacts"]
    for filename in (DAILY_FILENAME, POSITION_FILENAME, EXECUTION_FILENAME, TRADE_FILENAME):
        ref = artifacts[filename]
        label = f"{MANIFEST_FILENAME}.artifacts[{filename}]"
        record_count = _require_int(ref, "record_count", name=label)
        if record_count != counts[filename]:
            raise ValueError(
                f"结果文件 {filename} 记录数与 manifest 不一致："
                f"{counts[filename]} != {record_count}"
            )


def _validate_monthly_returns(
    payload: Mapping[str, Any],
    *,
    name: str,
) -> None:
    months = payload.get(MONTHLY_RETURNS_KEY)
    if months is None:
        return
    if not isinstance(months, list):
        raise ValueError(f"{name} 的 {MONTHLY_RETURNS_KEY!r} 必须是列表")
    seen: set[str] = set()
    previous: str | None = None
    for index, entry in enumerate(months):
        label = f"{name}.{MONTHLY_RETURNS_KEY}[{index}]"
        if not isinstance(entry, dict):
            raise ValueError(f"{label} 必须是对象")
        month = entry.get("month")
        if not isinstance(month, str) or not _MONTH_LABEL_PATTERN.match(month):
            raise ValueError(
                f"{label}.month 必须是 YYYY-MM 字符串：{month!r}"
            )
        if month in seen:
            raise ValueError(f"{label}.month 重复：{month}")
        if previous is not None and month <= previous:
            raise ValueError(
                f"{label}.month 必须按时间升序：{month} <= {previous}"
            )
        seen.add(month)
        previous = month
        entry_unavailable = entry.get("unavailable")
        if not isinstance(entry_unavailable, dict):
            raise ValueError(f"{label} 缺少对象字段 'unavailable'")
        for key in MONTHLY_RETURN_UNITS:
            if key not in entry:
                raise ValueError(f"{label} 缺少指标字段 {key!r}")
        for key, reason in entry_unavailable.items():
            if not isinstance(key, str) or not key.strip():
                raise ValueError(
                    f"{label}.unavailable 的键必须是非空字符串：{key!r}"
                )
            if not isinstance(reason, str) or not reason.strip():
                raise ValueError(
                    f"{label}.unavailable.{key} 必须是非空原因字符串"
                )
        for key in MONTHLY_RETURN_UNITS:
            value = entry[key]
            if key in entry_unavailable and value is not None:
                raise ValueError(
                    f"{label} 指标 {key!r} 同时出现在指标值与 "
                    "unavailable 原因中"
                )
            if value is None and key not in entry_unavailable:
                raise ValueError(
                    f"{label} 指标 {key!r} 值为 null 但未在 unavailable 中给出原因"
                )


def _validate_optional_session(
    episode: Mapping[str, Any],
    key: str,
    *,
    name: str,
) -> None:
    if key not in episode:
        raise ValueError(f"{name} 缺少字段 {key!r}")
    value = episode[key]
    if value is not None and (
        not isinstance(value, str) or not value.strip()
    ):
        raise ValueError(
            f"{name}.{key} 必须是非空字符串或 null：{value!r}"
        )


def _validate_drawdown_episode(
    episode: Mapping[str, Any],
    *,
    name: str,
    duration: bool,
) -> None:
    fields = (
        (
            "duration_sessions",
            "start_session",
            "end_session",
            "peak_session",
            "recovered_at",
            "recovered",
        )
        if duration
        else (
            "peak_session",
            "trough_session",
            "recovered_at",
            "recovered",
        )
    )
    for field in fields:
        if field not in episode:
            raise ValueError(f"{name} 缺少字段 {field!r}")
    if duration:
        duration_sessions = episode["duration_sessions"]
        if (
            isinstance(duration_sessions, bool)
            or not isinstance(duration_sessions, int)
            or duration_sessions <= 0
        ):
            raise ValueError(
                f"{name}.duration_sessions 必须是正整数：{duration_sessions!r}"
            )
        _require_str(episode, "start_session", name=name)
        _require_str(episode, "end_session", name=name)
    else:
        _require_str(episode, "trough_session", name=name)
    _validate_optional_session(episode, "peak_session", name=name)
    _validate_optional_session(episode, "recovered_at", name=name)
    recovered = episode["recovered"]
    if not isinstance(recovered, bool):
        raise ValueError(
            f"{name}.recovered 必须是布尔值：{recovered!r}"
        )
    recovered_at = episode["recovered_at"]
    if recovered != (recovered_at is not None):
        raise ValueError(
            f"{name}.recovered 与 recovered_at 是否非空不一致"
        )


def _validate_drawdown_details(
    payload: Mapping[str, Any],
    *,
    name: str,
) -> None:
    details = payload.get(DRAWDOWN_DETAILS_KEY)
    if details is None:
        return
    if not isinstance(details, dict):
        raise ValueError(
            f"{name} 的 {DRAWDOWN_DETAILS_KEY!r} 必须是对象"
        )
    for curve in ("asset", "realized_equity"):
        if curve not in details:
            raise ValueError(
                f"{name}.{DRAWDOWN_DETAILS_KEY} 缺少曲线 {curve!r}"
            )
        block = details[curve]
        label = f"{name}.{DRAWDOWN_DETAILS_KEY}.{curve}"
        if not isinstance(block, dict):
            raise ValueError(f"{label} 必须是对象")
        unavailable = block.get("unavailable")
        if not isinstance(unavailable, dict):
            raise ValueError(f"{label} 缺少对象字段 'unavailable'")
        for key, reason in unavailable.items():
            if not isinstance(key, str) or not key.strip():
                raise ValueError(
                    f"{label}.unavailable 的键必须是非空字符串：{key!r}"
                )
            if not isinstance(reason, str) or not reason.strip():
                raise ValueError(
                    f"{label}.unavailable.{key} 必须是非空原因字符串"
                )
        for episode_key, duration in (
            ("max_amount_episode", False),
            ("max_pct_episode", False),
            ("longest_duration_episode", True),
        ):
            if episode_key not in block:
                raise ValueError(
                    f"{label} 缺少字段 {episode_key!r}"
                )
            episode = block[episode_key]
            episode_label = f"{label}.{episode_key}"
            if episode is None:
                if episode_key not in unavailable:
                    raise ValueError(
                        f"{episode_label} 值为 null 但未在 unavailable 中给出原因"
                    )
                continue
            if episode_key in unavailable:
                raise ValueError(
                    f"{label} 的 {episode_key!r} 同时出现在明细与 "
                    "unavailable 原因中"
                )
            if not isinstance(episode, dict):
                raise ValueError(f"{episode_label} 必须是对象或 null")
            _validate_drawdown_episode(
                episode,
                name=episode_label,
                duration=duration,
            )


def _validate_position_time_details(
    payload: Mapping[str, Any],
    *,
    name: str,
) -> None:
    details = payload.get(POSITION_TIME_DETAILS_KEY)
    if details is None:
        return
    if not isinstance(details, dict):
        raise ValueError(
            f"{name} 的 {POSITION_TIME_DETAILS_KEY!r} 必须是对象"
        )
    label = f"{name}.{POSITION_TIME_DETAILS_KEY}"
    unavailable = details.get("unavailable")
    if not isinstance(unavailable, dict):
        raise ValueError(f"{label} 缺少对象字段 'unavailable'")
    for key, reason in unavailable.items():
        if not isinstance(key, str) or not key.strip():
            raise ValueError(
                f"{label}.unavailable 的键必须是非空字符串：{key!r}"
            )
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError(
                f"{label}.unavailable.{key} 必须是非空原因字符串"
            )
    if "max_flat_episode" not in details:
        raise ValueError(f"{label} 缺少字段 'max_flat_episode'")
    episode = details["max_flat_episode"]
    episode_label = f"{label}.max_flat_episode"
    if episode is None:
        if "max_flat_episode" not in unavailable:
            raise ValueError(
                f"{episode_label} 值为 null 但未在 unavailable 中给出原因"
            )
    else:
        if "max_flat_episode" in unavailable:
            raise ValueError(
                f"{label} 的 'max_flat_episode' 同时出现在明细与 "
                "unavailable 原因中"
            )
        if not isinstance(episode, dict):
            raise ValueError(f"{episode_label} 必须是对象或 null")
        _require_str(episode, "start_session", name=episode_label)
        _require_str(episode, "end_session", name=episode_label)
        duration = episode.get("duration_sessions")
        if (
            isinstance(duration, bool)
            or not isinstance(duration, int)
            or duration <= 0
        ):
            raise ValueError(
                f"{episode_label}.duration_sessions 必须是正整数：{duration!r}"
            )
    excluded = details.get("exposure_ratio_excluded_sessions")
    if not isinstance(excluded, list):
        raise ValueError(
            f"{label} 缺少列表字段 'exposure_ratio_excluded_sessions'"
        )
    for index, entry in enumerate(excluded):
        entry_label = f"{label}.exposure_ratio_excluded_sessions[{index}]"
        if not isinstance(entry, dict):
            raise ValueError(f"{entry_label} 必须是对象")
        _require_str(entry, "session", name=entry_label)
        _require_str(entry, "nav", name=entry_label)
        _require_str(entry, "reason", name=entry_label)


def _validate_short_sample(
    payload: Mapping[str, Any],
    *,
    name: str,
) -> None:
    info = payload.get(SHORT_SAMPLE_KEY)
    if info is None:
        return
    if not isinstance(info, dict):
        raise ValueError(f"{name} 的 {SHORT_SAMPLE_KEY!r} 必须是对象")
    label = f"{name}.{SHORT_SAMPLE_KEY}"
    is_short = info.get("is_short_sample")
    if not isinstance(is_short, bool):
        raise ValueError(
            f"{label}.is_short_sample 必须是布尔值：{is_short!r}"
        )
    _require_str(info, "elapsed_days", name=label)
    threshold = info.get("threshold_days")
    if (
        isinstance(threshold, bool)
        or not isinstance(threshold, int)
        or threshold <= 0
    ):
        raise ValueError(
            f"{label}.threshold_days 必须是正整数：{threshold!r}"
        )
    _require_str(info, "reason", name=label)


def _validate_metrics(
    payload: Mapping[str, Any],
    *,
    manifest_formula_version: str,
    expected_version: int,
) -> None:
    name = METRICS_FILENAME
    _check_schema(payload, METRICS_SCHEMA, name=name)
    _check_version(payload, name=name, expected=expected_version)
    formula_version = _require_str(payload, "formula_version", name=name)
    if formula_version != manifest_formula_version:
        raise ValueError(
            f"口径/公式版本不一致：{MANIFEST_FILENAME} 为 "
            f"{manifest_formula_version!r}，{name} 为 {formula_version!r}"
        )

    values = _require_mapping(payload, "metrics", name=name)
    unavailable = _require_mapping(payload, "unavailable", name=name)
    inapplicable = payload.get("inapplicable")
    if not isinstance(inapplicable, list):
        raise ValueError(f"{name} 缺少列表字段 'inapplicable'")

    note = payload.get("note")
    if note is not None and not isinstance(note, str):
        raise ValueError(f"{name} 的 'note' 必须是字符串或 null")

    for field in (
        "units",
        "metric_units",
        "notes",
        SEASONAL_CALENDAR_MONTH_BUCKET_UNITS_KEY,
        MONTHLY_RETURN_UNITS_KEY,
        DRAWDOWN_DETAIL_UNITS_KEY,
        POSITION_TIME_DETAIL_UNITS_KEY,
    ):
        if field not in payload:
            continue
        mapping = payload[field]
        if not isinstance(mapping, dict):
            raise ValueError(f"{name} 的 {field!r} 必须是对象")
        for field_key, field_value in mapping.items():
            if not isinstance(field_key, str) or not field_key.strip():
                raise ValueError(
                    f"{name}.{field} 的键必须是非空字符串：{field_key!r}"
                )
            if not isinstance(field_value, str) or not field_value.strip():
                raise ValueError(
                    f"{name}.{field}.{field_key} 必须是非空字符串"
                )
    rounding = payload.get("rounding")
    if rounding is not None:
        if not isinstance(rounding, dict):
            raise ValueError(f"{name} 的 'rounding' 必须是对象")
        decimal_places = rounding.get("decimal_places")
        if (
            isinstance(decimal_places, bool)
            or not isinstance(decimal_places, int)
            or decimal_places < 0
        ):
            raise ValueError(
                f"{name}.rounding.decimal_places 必须是非负整数："
                f"{decimal_places!r}"
            )
        _require_str(rounding, "mode", name=f"{name}.rounding")

    for key in values:
        if not isinstance(key, str) or not key.strip():
            raise ValueError(f"{name} 的 metrics 键必须是非空字符串：{key!r}")
    for key, reason in unavailable.items():
        if not isinstance(key, str) or not key.strip():
            raise ValueError(
                f"{name} 的 unavailable 键必须是非空字符串：{key!r}"
            )
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError(
                f"{name} 的 unavailable.{key} 必须是非空原因字符串"
            )
    for key, value in values.items():
        if key in unavailable and value is not None:
            raise ValueError(
                f"指标 {key!r} 同时出现在 metrics 数值与 unavailable 原因中"
            )
        if value is None and key not in unavailable:
            raise ValueError(
                f"指标 {key!r} 值为 null 但未在 unavailable 中给出原因"
            )
    buckets = payload.get(SEASONAL_CALENDAR_MONTH_BUCKETS_KEY)
    if buckets is not None:
        if not isinstance(buckets, list):
            raise ValueError(
                f"{name} 的 {SEASONAL_CALENDAR_MONTH_BUCKETS_KEY!r} 必须是列表"
            )
        seen_months: set[int] = set()
        for index, bucket in enumerate(buckets):
            label = f"{name}.{SEASONAL_CALENDAR_MONTH_BUCKETS_KEY}[{index}]"
            if not isinstance(bucket, dict):
                raise ValueError(f"{label} 必须是对象")
            month = bucket.get("month")
            if (
                isinstance(month, bool)
                or not isinstance(month, int)
                or not 1 <= month <= 12
            ):
                raise ValueError(
                    f"{label}.month 必须是 1–12 的整数：{month!r}"
                )
            if month in seen_months:
                raise ValueError(f"{label}.month 重复：{month}")
            seen_months.add(month)
            bucket_unavailable = bucket.get("unavailable")
            if not isinstance(bucket_unavailable, dict):
                raise ValueError(f"{label} 缺少对象字段 'unavailable'")
            for key in SEASONAL_CALENDAR_MONTH_BUCKET_UNITS:
                if key not in bucket:
                    raise ValueError(f"{label} 缺少指标字段 {key!r}")
            for key in bucket:
                if key in ("month", "unavailable"):
                    continue
                if not isinstance(key, str) or not key.strip():
                    raise ValueError(
                        f"{label} 的指标键必须是非空字符串：{key!r}"
                    )
            for key, reason in bucket_unavailable.items():
                if not isinstance(key, str) or not key.strip():
                    raise ValueError(
                        f"{label}.unavailable 的键必须是非空字符串：{key!r}"
                    )
                if not isinstance(reason, str) or not reason.strip():
                    raise ValueError(
                        f"{label}.unavailable.{key} 必须是非空原因字符串"
                    )
            for key in SEASONAL_CALENDAR_MONTH_BUCKET_UNITS:
                bucket_value = bucket[key]
                if key in bucket_unavailable and bucket_value is not None:
                    raise ValueError(
                        f"{label} 指标 {key!r} 同时出现在 metrics 数值与 "
                        "unavailable 原因中"
                    )
                if bucket_value is None and key not in bucket_unavailable:
                    raise ValueError(
                        f"{label} 指标 {key!r} 值为 null 但未在 unavailable 中给出原因"
                    )
    for index, item in enumerate(inapplicable):
        if isinstance(item, str):
            if not item.strip():
                raise ValueError(f"{name} 的 inapplicable[{index}] 不能为空")
        elif not isinstance(item, dict) or not item:
            raise ValueError(
                f"{name} 的 inapplicable[{index}] 必须是非空字符串或对象"
            )
    _validate_monthly_returns(payload, name=name)
    _validate_drawdown_details(payload, name=name)
    _validate_position_time_details(payload, name=name)
    _validate_short_sample(payload, name=name)


def load_result_view(directory: Path | str) -> ResultView:
    """只读加载并校验一个已发布结果目录。

    :raises FileNotFoundError: 目录或六类必需文件缺失
    :raises NotADirectoryError: 给定路径不是目录
    :raises ValueError: JSON/JSONL 损坏、schema 或版本不支持、清单与文件不一致、
        指标容器缺少原因或自相矛盾
    """
    root = _resolve_directory(directory)

    manifest = _parse_json_object(
        _read_text(root, MANIFEST_FILENAME),
        filename=MANIFEST_FILENAME,
    )
    manifest_version = _validate_manifest(manifest)

    records: dict[str, tuple[dict[str, Any], ...]] = {}
    for filename, schema in _RECORD_FILES:
        parsed = _parse_jsonl(
            _read_text(root, filename),
            filename=filename,
        )
        _validate_records(
            parsed,
            filename=filename,
            schema=schema,
            expected_version=manifest_version,
        )
        records[filename] = parsed

    metrics = _parse_json_object(
        _read_text(root, METRICS_FILENAME),
        filename=METRICS_FILENAME,
    )
    _validate_metrics(
        metrics,
        manifest_formula_version=manifest["formula_version"],
        expected_version=manifest_version,
    )

    daily = records[DAILY_FILENAME]
    positions = records[POSITION_FILENAME]
    executions = records[EXECUTION_FILENAME]
    trades = records[TRADE_FILENAME]

    _validate_daily_rows(daily, manifest=manifest)
    _validate_executions(executions)
    _validate_artifact_counts(
        manifest,
        counts={
            DAILY_FILENAME: len(daily),
            POSITION_FILENAME: len(positions),
            EXECUTION_FILENAME: len(executions),
            TRADE_FILENAME: len(trades),
        },
    )

    return ResultView(
        directory=root,
        manifest=manifest,
        metrics=metrics,
        daily=daily,
        positions=positions,
        executions=executions,
        trades=trades,
    )
