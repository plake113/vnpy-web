"""实验记录的原子发布与发现（issue #90、#91、#93、#96）。

实验根目录独立于回测结果根目录；每个实验预览目录只包含不可变的
``experiment.json``，每个样本内批量运行目录只包含不可变的 ``experiment-run.json``，
每个候选参数选择与冻结目录只包含不可变的 ``experiment-freeze.json``，每个样本外
运行目录只包含不可变的 ``experiment-out-of-sample-run.json``，每个失败重试尝试目录
只包含不可变的 ``experiment-retry.json``。
发布时先写入实验根下的隐藏临时目录，完整写入后以不覆盖语义原子改名到唯一最终
目录；失败时清理临时目录，不留下半成品，也不覆盖已有实验记录或结果包。
"""

from __future__ import annotations

import errno
import hashlib
import json
import re
import shutil
import tempfile
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from app.services.backtest.experiment import ExperimentRecord
from app.services.backtest.experiment_freeze import ExperimentFreezeRecord
from app.services.backtest.experiment_out_of_sample import (
    ExperimentOutOfSampleRunRecord,
    parse_experiment_out_of_sample_run_payload,
)
from app.services.backtest.experiment_retry import ExperimentRetryRecord
from app.services.backtest.experiment_run import ExperimentRunRecord
from app.services.backtest.publish import _rename_noreplace, _write_artifact

__all__ = [
    "EXPERIMENT_FILENAME",
    "EXPERIMENT_FREEZE_FILENAME",
    "EXPERIMENT_FREEZE_TEMP_DIR_PREFIX",
    "EXPERIMENT_OUT_OF_SAMPLE_RUN_FILENAME",
    "EXPERIMENT_OUT_OF_SAMPLE_RUN_TEMP_DIR_PREFIX",
    "EXPERIMENT_RETRY_FILENAME",
    "EXPERIMENT_RETRY_TEMP_DIR_PREFIX",
    "EXPERIMENT_RUN_FILENAME",
    "EXPERIMENT_RUN_TEMP_DIR_PREFIX",
    "EXPERIMENT_TEMP_DIR_PREFIX",
    "experiment_directory_name",
    "experiment_freeze_directory_name",
    "experiment_out_of_sample_run_directory_name",
    "experiment_retry_directory_name",
    "experiment_run_directory_name",
    "discover_experiment_freeze_records",
    "discover_experiment_out_of_sample_run_records",
    "discover_experiment_retry_records",
    "find_experiment_freeze",
    "find_experiment_out_of_sample_run",
    "find_experiment_preview",
    "find_experiment_retry",
    "find_experiment_run",
    "load_out_of_sample_records",
    "publish_experiment_freeze_record",
    "publish_experiment_out_of_sample_run_record",
    "publish_experiment_record",
    "publish_experiment_retry_record",
    "publish_experiment_run_record",
]

#: 单个实验预览目录内的唯一记录文件名；发布后不可改写。
EXPERIMENT_FILENAME = "experiment.json"

#: 单个实验运行目录内的唯一记录文件名；发布后不可改写。
EXPERIMENT_RUN_FILENAME = "experiment-run.json"

#: 单个实验冻结目录内的唯一记录文件名；发布后不可改写。
EXPERIMENT_FREEZE_FILENAME = "experiment-freeze.json"

#: 单个样本外运行目录内的唯一记录文件名；发布后不可改写。
EXPERIMENT_OUT_OF_SAMPLE_RUN_FILENAME = "experiment-out-of-sample-run.json"

#: 单个重试尝试目录内的唯一记录文件名；发布后不可改写。
EXPERIMENT_RETRY_FILENAME = "experiment-retry.json"

#: 实验预览根下的隐藏临时目录前缀。
EXPERIMENT_TEMP_DIR_PREFIX = ".tmp-backtest-experiment-"

#: 实验运行根下的隐藏临时目录前缀。
EXPERIMENT_RUN_TEMP_DIR_PREFIX = ".tmp-backtest-experiment-run-"

#: 实验冻结根下的隐藏临时目录前缀。
EXPERIMENT_FREEZE_TEMP_DIR_PREFIX = ".tmp-backtest-experiment-freeze-"

#: 实验样本外运行根下的隐藏临时目录前缀。
EXPERIMENT_OUT_OF_SAMPLE_RUN_TEMP_DIR_PREFIX = (
    ".tmp-backtest-experiment-out-of-sample-run-"
)

#: 实验重试尝试根下的隐藏临时目录前缀。
EXPERIMENT_RETRY_TEMP_DIR_PREFIX = ".tmp-backtest-experiment-retry-"

_MAX_COLLISION_ATTEMPTS = 10_000
_SLUG_PATTERN = re.compile(r"[^A-Za-z0-9._-]+")
_EXPERIMENT_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")


def _normalize_experiment_root(experiment_root: Path | str) -> Path:
    if isinstance(experiment_root, str):
        if not experiment_root.strip():
            raise ValueError("experiment_root 不能为空")
        return Path(experiment_root)
    if isinstance(experiment_root, Path):
        return experiment_root
    raise ValueError(
        f"experiment_root 必须是 Path 或字符串：{experiment_root!r}"
    )


def _record_directory_name(
    *,
    created_at: datetime,
    strategy_id: str,
    record_id: str,
    attempt: int,
    fallback_slug: str,
) -> str:
    if isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 0:
        raise ValueError(f"attempt 必须是非负整数：{attempt!r}")
    stamp = created_at.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    slug = _SLUG_PATTERN.sub("-", strategy_id).strip("-._")
    slug = slug[:40] or fallback_slug
    digest = hashlib.sha256(record_id.encode("utf-8")).hexdigest()[:8]
    base = f"{stamp}-{slug}-{digest}"
    return base if attempt == 0 else f"{base}-{attempt}"


def experiment_directory_name(record: ExperimentRecord, *, attempt: int = 0) -> str:
    """生成实验预览目录名：UTC 时间戳 + 策略标识片段 + 实验标识短哈希。"""
    if not isinstance(record, ExperimentRecord):
        raise ValueError(f"record 必须是 ExperimentRecord：{record!r}")
    return _record_directory_name(
        created_at=record.created_at,
        strategy_id=record.strategy_id,
        record_id=record.experiment_id,
        attempt=attempt,
        fallback_slug="experiment",
    )


def experiment_run_directory_name(
    record: ExperimentRunRecord, *, attempt: int = 0
) -> str:
    """生成实验运行目录名：UTC 时间戳 + 策略标识片段 + 运行标识短哈希。"""
    if not isinstance(record, ExperimentRunRecord):
        raise ValueError(f"record 必须是 ExperimentRunRecord：{record!r}")
    return _record_directory_name(
        created_at=record.created_at,
        strategy_id=record.strategy_id,
        record_id=record.experiment_run_id,
        attempt=attempt,
        fallback_slug="experiment-run",
    )


def experiment_freeze_directory_name(
    record: ExperimentFreezeRecord, *, attempt: int = 0
) -> str:
    """生成实验冻结目录名：UTC 时间戳 + 策略标识片段 + 冻结标识短哈希。"""
    if not isinstance(record, ExperimentFreezeRecord):
        raise ValueError(f"record 必须是 ExperimentFreezeRecord：{record!r}")
    return _record_directory_name(
        created_at=record.created_at,
        strategy_id=record.strategy_id,
        record_id=record.freeze_id,
        attempt=attempt,
        fallback_slug="experiment-freeze",
    )


def experiment_out_of_sample_run_directory_name(
    record: ExperimentOutOfSampleRunRecord, *, attempt: int = 0
) -> str:
    """生成实验样本外运行目录名：UTC 时间戳 + 策略标识片段 + 运行标识短哈希。"""
    if not isinstance(record, ExperimentOutOfSampleRunRecord):
        raise ValueError(
            f"record 必须是 ExperimentOutOfSampleRunRecord：{record!r}"
        )
    return _record_directory_name(
        created_at=record.created_at,
        strategy_id=record.strategy_id,
        record_id=record.out_of_sample_run_id,
        attempt=attempt,
        fallback_slug="experiment-out-of-sample",
    )


def experiment_retry_directory_name(
    record: ExperimentRetryRecord, *, attempt: int = 0
) -> str:
    """生成实验重试尝试目录名：UTC 时间戳 + 策略标识片段 + 重试标识短哈希。"""
    if not isinstance(record, ExperimentRetryRecord):
        raise ValueError(f"record 必须是 ExperimentRetryRecord：{record!r}")
    return _record_directory_name(
        created_at=record.created_at,
        strategy_id=record.strategy_id,
        record_id=record.retry_id,
        attempt=attempt,
        fallback_slug="experiment-retry",
    )


def _prepare_experiment_root(experiment_root: Path | str) -> Path:
    root = _normalize_experiment_root(experiment_root)
    if root.exists():
        if not root.is_dir():
            raise NotADirectoryError(f"实验根路径不是目录：{root}")
    else:
        root.mkdir(parents=True, exist_ok=True)
    return root


def _existing_experiment_root(experiment_root: Path | str) -> Path:
    root = _normalize_experiment_root(experiment_root)
    if not root.exists():
        raise ValueError(f"实验根目录不存在：{root}")
    if not root.is_dir():
        raise NotADirectoryError(f"实验根路径不是目录：{root}")
    return root


def _publish_experiment_directory(
    temp_dir: Path,
    root: Path,
    record: ExperimentRecord,
) -> Path:
    for attempt in range(_MAX_COLLISION_ATTEMPTS):
        target = root / experiment_directory_name(record, attempt=attempt)
        try:
            _rename_noreplace(temp_dir, target)
        except OSError as exc:
            if exc.errno in (errno.EEXIST, errno.ENOTEMPTY):
                continue
            raise
        return target
    raise FileExistsError(
        f"无法为实验 {record.experiment_id!r} 生成不冲突的实验目录："
        f"已尝试 {_MAX_COLLISION_ATTEMPTS} 个目录名"
    )


def _publish_experiment_run_directory(
    temp_dir: Path,
    root: Path,
    record: ExperimentRunRecord,
) -> Path:
    for attempt in range(_MAX_COLLISION_ATTEMPTS):
        target = root / experiment_run_directory_name(record, attempt=attempt)
        try:
            _rename_noreplace(temp_dir, target)
        except OSError as exc:
            if exc.errno in (errno.EEXIST, errno.ENOTEMPTY):
                continue
            raise
        return target
    raise FileExistsError(
        f"无法为实验运行 {record.experiment_run_id!r} 生成不冲突的实验目录："
        f"已尝试 {_MAX_COLLISION_ATTEMPTS} 个目录名"
    )


def _publish_experiment_freeze_directory(
    temp_dir: Path,
    root: Path,
    record: ExperimentFreezeRecord,
) -> Path:
    for attempt in range(_MAX_COLLISION_ATTEMPTS):
        target = root / experiment_freeze_directory_name(record, attempt=attempt)
        try:
            _rename_noreplace(temp_dir, target)
        except OSError as exc:
            if exc.errno in (errno.EEXIST, errno.ENOTEMPTY):
                continue
            raise
        return target
    raise FileExistsError(
        f"无法为实验冻结 {record.freeze_id!r} 生成不冲突的实验目录："
        f"已尝试 {_MAX_COLLISION_ATTEMPTS} 个目录名"
    )


def _publish_experiment_out_of_sample_run_directory(
    temp_dir: Path,
    root: Path,
    record: ExperimentOutOfSampleRunRecord,
) -> Path:
    for attempt in range(_MAX_COLLISION_ATTEMPTS):
        target = root / experiment_out_of_sample_run_directory_name(
            record, attempt=attempt
        )
        try:
            _rename_noreplace(temp_dir, target)
        except OSError as exc:
            if exc.errno in (errno.EEXIST, errno.ENOTEMPTY):
                continue
            raise
        return target
    raise FileExistsError(
        f"无法为实验样本外运行 {record.out_of_sample_run_id!r} 生成不冲突的"
        f"实验目录：已尝试 {_MAX_COLLISION_ATTEMPTS} 个目录名"
    )


def _publish_experiment_retry_directory(
    temp_dir: Path,
    root: Path,
    record: ExperimentRetryRecord,
) -> Path:
    for attempt in range(_MAX_COLLISION_ATTEMPTS):
        target = root / experiment_retry_directory_name(
            record, attempt=attempt
        )
        try:
            _rename_noreplace(temp_dir, target)
        except OSError as exc:
            if exc.errno in (errno.EEXIST, errno.ENOTEMPTY):
                continue
            raise
        return target
    raise FileExistsError(
        f"无法为实验重试 {record.retry_id!r} 生成不冲突的实验目录："
        f"已尝试 {_MAX_COLLISION_ATTEMPTS} 个目录名"
    )


def _serialize_experiment_retry_record(
    record: ExperimentRetryRecord,
) -> str:
    payload = record.to_payload()
    return (
        json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            allow_nan=False,
            indent=2,
        )
        + "\n"
    )


def _serialize_experiment_out_of_sample_run_record(
    record: ExperimentOutOfSampleRunRecord,
) -> str:
    payload = record.to_payload()
    return (
        json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            allow_nan=False,
            indent=2,
        )
        + "\n"
    )


def _serialize_experiment_record(record: ExperimentRecord) -> str:
    payload = record.to_payload()
    return (
        json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            allow_nan=False,
            indent=2,
        )
        + "\n"
    )


def _serialize_experiment_run_record(record: ExperimentRunRecord) -> str:
    payload = record.to_payload()
    return (
        json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            allow_nan=False,
            indent=2,
        )
        + "\n"
    )


def _serialize_experiment_freeze_record(record: ExperimentFreezeRecord) -> str:
    payload = record.to_payload()
    return (
        json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            allow_nan=False,
            indent=2,
        )
        + "\n"
    )


def publish_experiment_record(
    record: ExperimentRecord,
    experiment_root: Path | str,
) -> Path:
    """把实验预览记录原子发布到实验根下的唯一新目录并返回目录路径。

    :raises ValueError: ``record`` 或根目录参数非法
    :raises NotADirectoryError: 实验根路径存在但不是目录
    :raises OSError: 写文件或发布失败（临时目录已清理）
    """
    if not isinstance(record, ExperimentRecord):
        raise ValueError(f"record 必须是 ExperimentRecord：{record!r}")
    root = _prepare_experiment_root(experiment_root)
    content = _serialize_experiment_record(record)
    temp_dir = Path(
        tempfile.mkdtemp(prefix=EXPERIMENT_TEMP_DIR_PREFIX, dir=root)
    )
    try:
        _write_artifact(temp_dir / EXPERIMENT_FILENAME, content)
        return _publish_experiment_directory(temp_dir, root, record)
    except BaseException:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise


def publish_experiment_run_record(
    record: ExperimentRunRecord,
    experiment_root: Path | str,
) -> Path:
    """把样本内批量运行记录原子发布到实验根下的唯一新目录并返回目录路径。

    :raises ValueError: ``record`` 或根目录参数非法
    :raises NotADirectoryError: 实验根路径存在但不是目录
    :raises OSError: 写文件或发布失败（临时目录已清理）
    """
    if not isinstance(record, ExperimentRunRecord):
        raise ValueError(f"record 必须是 ExperimentRunRecord：{record!r}")
    root = _prepare_experiment_root(experiment_root)
    content = _serialize_experiment_run_record(record)
    temp_dir = Path(
        tempfile.mkdtemp(prefix=EXPERIMENT_RUN_TEMP_DIR_PREFIX, dir=root)
    )
    try:
        _write_artifact(temp_dir / EXPERIMENT_RUN_FILENAME, content)
        return _publish_experiment_run_directory(temp_dir, root, record)
    except BaseException:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise


def publish_experiment_freeze_record(
    record: ExperimentFreezeRecord,
    experiment_root: Path | str,
) -> Path:
    """把候选选择与冻结记录原子发布到实验根下的唯一新目录并返回目录路径。

    :raises ValueError: ``record`` 或根目录参数非法
    :raises NotADirectoryError: 实验根路径存在但不是目录
    :raises OSError: 写文件或发布失败（临时目录已清理）
    """
    if not isinstance(record, ExperimentFreezeRecord):
        raise ValueError(
            f"record 必须是 ExperimentFreezeRecord：{record!r}"
        )
    root = _prepare_experiment_root(experiment_root)
    content = _serialize_experiment_freeze_record(record)
    temp_dir = Path(
        tempfile.mkdtemp(prefix=EXPERIMENT_FREEZE_TEMP_DIR_PREFIX, dir=root)
    )
    try:
        _write_artifact(temp_dir / EXPERIMENT_FREEZE_FILENAME, content)
        return _publish_experiment_freeze_directory(temp_dir, root, record)
    except BaseException:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise


def publish_experiment_out_of_sample_run_record(
    record: ExperimentOutOfSampleRunRecord,
    experiment_root: Path | str,
) -> Path:
    """把样本外运行记录原子发布到实验根下的唯一新目录并返回目录路径。

    :raises ValueError: ``record`` 或根目录参数非法
    :raises NotADirectoryError: 实验根路径存在但不是目录
    :raises OSError: 写文件或发布失败（临时目录已清理）
    """
    if not isinstance(record, ExperimentOutOfSampleRunRecord):
        raise ValueError(
            f"record 必须是 ExperimentOutOfSampleRunRecord：{record!r}"
        )
    root = _prepare_experiment_root(experiment_root)
    content = _serialize_experiment_out_of_sample_run_record(record)
    temp_dir = Path(
        tempfile.mkdtemp(
            prefix=EXPERIMENT_OUT_OF_SAMPLE_RUN_TEMP_DIR_PREFIX, dir=root
        )
    )
    try:
        _write_artifact(
            temp_dir / EXPERIMENT_OUT_OF_SAMPLE_RUN_FILENAME, content
        )
        return _publish_experiment_out_of_sample_run_directory(
            temp_dir, root, record
        )
    except BaseException:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise


def publish_experiment_retry_record(
    record: ExperimentRetryRecord,
    experiment_root: Path | str,
) -> Path:
    """把失败重试尝试记录原子发布到实验根下的唯一新目录并返回目录路径。

    :raises ValueError: ``record`` 或根目录参数非法
    :raises NotADirectoryError: 实验根路径存在但不是目录
    :raises OSError: 写文件或发布失败（临时目录已清理）
    """
    if not isinstance(record, ExperimentRetryRecord):
        raise ValueError(f"record 必须是 ExperimentRetryRecord：{record!r}")
    root = _prepare_experiment_root(experiment_root)
    content = _serialize_experiment_retry_record(record)
    temp_dir = Path(
        tempfile.mkdtemp(prefix=EXPERIMENT_RETRY_TEMP_DIR_PREFIX, dir=root)
    )
    try:
        _write_artifact(temp_dir / EXPERIMENT_RETRY_FILENAME, content)
        return _publish_experiment_retry_directory(temp_dir, root, record)
    except BaseException:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise


def _read_json_object(path: Path) -> Mapping[str, Any] | None:
    try:
        text = path.read_text(encoding="utf-8")
        payload = json.loads(text)
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    return cast(Mapping[str, Any], payload)


def find_experiment_preview(
    experiment_root: Path | str,
    experiment_id: str,
) -> tuple[Path, Mapping[str, Any]]:
    """按实验标识在实验根下发现唯一的已发布预览记录。

    只扫描实验根的非隐藏直接子目录及其 ``experiment.json``；隐藏临时目录与
    损坏到无法解析的文件跳过。找不到是未知标识，多个匹配是标识冲突，均拒绝。

    :raises ValueError: 实验标识非法、实验根不存在或未找到/冲突匹配记录
    :raises NotADirectoryError: 实验根路径存在但不是目录
    """
    if (
        not isinstance(experiment_id, str)
        or _EXPERIMENT_ID_PATTERN.fullmatch(experiment_id) is None
    ):
        raise ValueError(
            "experiment_id 必须是 32 位小写十六进制 UUID："
            f"{experiment_id!r}"
        )
    root = _existing_experiment_root(experiment_root)
    matches: list[tuple[Path, Mapping[str, Any]]] = []
    for entry in sorted(root.iterdir(), key=lambda item: item.name):
        if entry.name.startswith(".") or not entry.is_dir():
            continue
        record_path = entry / EXPERIMENT_FILENAME
        if not record_path.is_file():
            continue
        payload = _read_json_object(record_path)
        if payload is None:
            continue
        if payload.get("experiment_id") == experiment_id:
            matches.append((entry, payload))
    if not matches:
        raise ValueError(
            f"未知实验标识：{experiment_id}；实验根 {root} 下未找到匹配的 "
            f"{EXPERIMENT_FILENAME}"
        )
    if len(matches) > 1:
        names = ", ".join(directory.name for directory, _ in matches)
        raise ValueError(
            f"实验标识冲突：{experiment_id} 对应 {len(matches)} 个实验记录目录"
            f"（{names}），已停止"
        )
    return matches[0]


def find_experiment_run(
    experiment_root: Path | str,
    experiment_run_id: str,
) -> tuple[Path, Mapping[str, Any]]:
    """按运行记录标识在实验根下发现唯一的已发布样本内运行记录。

    只扫描实验根的非隐藏直接子目录及其 ``experiment-run.json``；隐藏临时目录与
    损坏到无法解析的文件跳过。找不到是未知标识，多个匹配是标识冲突，均拒绝。

    :raises ValueError: 运行记录标识非法、实验根不存在或未找到/冲突匹配记录
    :raises NotADirectoryError: 实验根路径存在但不是目录
    """
    if (
        not isinstance(experiment_run_id, str)
        or _EXPERIMENT_ID_PATTERN.fullmatch(experiment_run_id) is None
    ):
        raise ValueError(
            "experiment_run_id 必须是 32 位小写十六进制 UUID："
            f"{experiment_run_id!r}"
        )
    root = _existing_experiment_root(experiment_root)
    matches: list[tuple[Path, Mapping[str, Any]]] = []
    for entry in sorted(root.iterdir(), key=lambda item: item.name):
        if entry.name.startswith(".") or not entry.is_dir():
            continue
        record_path = entry / EXPERIMENT_RUN_FILENAME
        if not record_path.is_file():
            continue
        payload = _read_json_object(record_path)
        if payload is None:
            continue
        if payload.get("experiment_run_id") == experiment_run_id:
            matches.append((entry, payload))
    if not matches:
        raise ValueError(
            f"未知实验运行记录标识：{experiment_run_id}；实验根 {root} 下未找到匹配的 "
            f"{EXPERIMENT_RUN_FILENAME}"
        )
    if len(matches) > 1:
        names = ", ".join(directory.name for directory, _ in matches)
        raise ValueError(
            f"实验运行记录标识冲突：{experiment_run_id} 对应 {len(matches)} 个"
            f"运行记录目录（{names}），已停止"
        )
    return matches[0]


def find_experiment_freeze(
    experiment_root: Path | str,
    freeze_id: str,
) -> tuple[Path, Mapping[str, Any]]:
    """按冻结标识在实验根下发现唯一的已发布候选选择与冻结记录。

    只扫描实验根的非隐藏直接子目录及其 ``experiment-freeze.json``；隐藏临时
    目录与损坏到无法解析的文件跳过。找不到是未知标识，多个匹配是标识冲突，均拒绝。

    :raises ValueError: 冻结标识非法、实验根不存在或未找到/冲突匹配记录
    :raises NotADirectoryError: 实验根路径存在但不是目录
    """
    if (
        not isinstance(freeze_id, str)
        or _EXPERIMENT_ID_PATTERN.fullmatch(freeze_id) is None
    ):
        raise ValueError(
            "freeze_id 必须是 32 位小写十六进制 UUID："
            f"{freeze_id!r}"
        )
    root = _existing_experiment_root(experiment_root)
    matches: list[tuple[Path, Mapping[str, Any]]] = []
    for entry in sorted(root.iterdir(), key=lambda item: item.name):
        if entry.name.startswith(".") or not entry.is_dir():
            continue
        record_path = entry / EXPERIMENT_FREEZE_FILENAME
        if not record_path.is_file():
            continue
        payload = _read_json_object(record_path)
        if payload is None:
            continue
        if payload.get("freeze_id") == freeze_id:
            matches.append((entry, payload))
    if not matches:
        raise ValueError(
            f"未知冻结标识：{freeze_id}；实验根 {root} 下未找到匹配的 "
            f"{EXPERIMENT_FREEZE_FILENAME}"
        )
    if len(matches) > 1:
        names = ", ".join(directory.name for directory, _ in matches)
        raise ValueError(
            f"冻结标识冲突：{freeze_id} 对应 {len(matches)} 个冻结记录目录"
            f"（{names}），已停止"
        )
    return matches[0]


def find_experiment_out_of_sample_run(
    experiment_root: Path | str,
    out_of_sample_run_id: str,
) -> tuple[Path, Mapping[str, Any]]:
    """按样本外运行标识在实验根下发现唯一的已发布样本外运行记录。

    只扫描实验根的非隐藏直接子目录及其 ``experiment-out-of-sample-run.json``；
    隐藏临时目录与损坏到无法解析的文件跳过。找不到是未知标识，多个匹配是标识
    冲突，均拒绝。

    :raises ValueError: 样本外运行标识非法、实验根不存在或未找到/冲突匹配记录
    :raises NotADirectoryError: 实验根路径存在但不是目录
    """
    if (
        not isinstance(out_of_sample_run_id, str)
        or _EXPERIMENT_ID_PATTERN.fullmatch(out_of_sample_run_id) is None
    ):
        raise ValueError(
            "out_of_sample_run_id 必须是 32 位小写十六进制 UUID："
            f"{out_of_sample_run_id!r}"
        )
    root = _existing_experiment_root(experiment_root)
    matches: list[tuple[Path, Mapping[str, Any]]] = []
    for entry in sorted(root.iterdir(), key=lambda item: item.name):
        if entry.name.startswith(".") or not entry.is_dir():
            continue
        record_path = entry / EXPERIMENT_OUT_OF_SAMPLE_RUN_FILENAME
        if not record_path.is_file():
            continue
        payload = _read_json_object(record_path)
        if payload is None:
            continue
        if payload.get("out_of_sample_run_id") == out_of_sample_run_id:
            matches.append((entry, payload))
    if not matches:
        raise ValueError(
            f"未知样本外运行记录标识：{out_of_sample_run_id}；实验根 {root} 下"
            f"未找到匹配的 {EXPERIMENT_OUT_OF_SAMPLE_RUN_FILENAME}"
        )
    if len(matches) > 1:
        names = ", ".join(directory.name for directory, _ in matches)
        raise ValueError(
            f"样本外运行记录标识冲突：{out_of_sample_run_id} 对应 {len(matches)} 个"
            f"运行记录目录（{names}），已停止"
        )
    return matches[0]


def _discover_strict_record_entries(
    experiment_root: Path | str,
    *,
    filename: str,
    label: str,
) -> list[tuple[Path, Mapping[str, Any]]]:
    """只读枚举实验根下某类已发布记录目录，并严格拒绝损坏文件。

    只扫描非隐藏直接子目录中的目标记录文件；文件存在但不是普通文件或内容
    无法解析为 JSON 对象时明确拒绝，不静默跳过损坏记录。结果按目录名稳定排序。
    """
    root = _existing_experiment_root(experiment_root)
    results: list[tuple[Path, Mapping[str, Any]]] = []
    for entry in sorted(root.iterdir(), key=lambda item: item.name):
        if entry.name.startswith(".") or not entry.is_dir():
            continue
        record_path = entry / filename
        try:
            record_path.lstat()
        except FileNotFoundError:
            continue
        payload = (
            _read_json_object(record_path)
            if record_path.is_file() and not record_path.is_symlink()
            else None
        )
        if payload is None:
            raise ValueError(
                f"已发布{label} {entry.name}/{filename} "
                "无法解析为 JSON 对象或已损坏，已停止"
            )
        results.append((entry, payload))
    return results


def discover_experiment_freeze_records(
    experiment_root: Path | str,
) -> list[tuple[Path, Mapping[str, Any]]]:
    """只读枚举实验根下所有已发布候选选择与冻结记录目录。

    只扫描非隐藏直接子目录中的 ``experiment-freeze.json``；已发布记录若缺失
    文件内容或无法解析为 JSON 对象则明确拒绝，避免损坏记录被静默跳过而丢失
    区间使用事实。结果按目录名稳定排序。

    :raises ValueError: 实验根不存在或发现损坏的冻结记录
    :raises NotADirectoryError: 实验根路径存在但不是目录
    """
    return _discover_strict_record_entries(
        experiment_root,
        filename=EXPERIMENT_FREEZE_FILENAME,
        label="冻结记录",
    )


def discover_experiment_out_of_sample_run_records(
    experiment_root: Path | str,
) -> list[tuple[Path, Mapping[str, Any]]]:
    """只读枚举实验根下所有已发布样本外运行记录目录。

    只扫描非隐藏直接子目录中的 ``experiment-out-of-sample-run.json``；已发布
    记录若缺失文件内容或无法解析为 JSON 对象则明确拒绝，避免损坏记录被静默
    跳过而丢失区间使用事实。结果按目录名稳定排序。

    :raises ValueError: 实验根不存在或发现损坏的样本外运行记录
    :raises NotADirectoryError: 实验根路径存在但不是目录
    """
    return _discover_strict_record_entries(
        experiment_root,
        filename=EXPERIMENT_OUT_OF_SAMPLE_RUN_FILENAME,
        label="样本外运行记录",
    )


def load_out_of_sample_records(
    root: Path,
) -> tuple[ExperimentOutOfSampleRunRecord, ...]:
    """严格解析已发布的样本外记录并核对标识唯一性，供报告与区间历史共用。"""
    records: list[ExperimentOutOfSampleRunRecord] = []
    paths: dict[str, Path] = {}
    for directory, payload in discover_experiment_out_of_sample_run_records(
        root
    ):
        try:
            record = parse_experiment_out_of_sample_run_payload(payload)
        except ValueError as exc:
            raise ValueError(
                f"样本外运行记录 {directory.name} 校验失败：{exc}"
            ) from exc
        existing = paths.get(record.out_of_sample_run_id)
        if existing is not None:
            raise ValueError(
                "样本外运行记录标识冲突："
                f"{record.out_of_sample_run_id} 对应多个已发布样本外运行记录"
                f"目录（{existing.name}、{directory.name}），已停止"
            )
        paths[record.out_of_sample_run_id] = directory
        records.append(record)
    records.sort(
        key=lambda item: (
            item.created_at,
            item.out_of_sample_run_id,
        )
    )
    return tuple(records)


def discover_experiment_retry_records(
    experiment_root: Path | str,
) -> list[tuple[Path, Mapping[str, Any]]]:
    """只读枚举实验根下所有已发布重试尝试记录目录。

    只扫描非隐藏直接子目录中的 ``experiment-retry.json``；已发布记录若缺失文件内容或
    无法解析为 JSON 对象则明确拒绝，避免损坏记录被静默跳过而丢失尝试链或允许分叉。
    结果按目录名稳定排序。

    :raises ValueError: 实验根不存在或发现损坏的重试记录
    :raises NotADirectoryError: 实验根路径存在但不是目录
    """
    return _discover_strict_record_entries(
        experiment_root, filename=EXPERIMENT_RETRY_FILENAME, label="重试记录"
    )


def find_experiment_retry(
    experiment_root: Path | str,
    retry_id: str,
) -> tuple[Path, Mapping[str, Any]]:
    """按重试标识在实验根下发现唯一的已发布重试尝试记录。

    只扫描实验根的非隐藏直接子目录及其 ``experiment-retry.json``；隐藏临时目录忽略，
    已发布但无法解析的文件明确按损坏拒绝。找不到是未知标识，多个匹配是标识冲突，
    均拒绝。

    :raises ValueError: 重试标识非法、实验根不存在、发现损坏记录或未找到/冲突匹配记录
    :raises NotADirectoryError: 实验根路径存在但不是目录
    """
    if (
        not isinstance(retry_id, str)
        or _EXPERIMENT_ID_PATTERN.fullmatch(retry_id) is None
    ):
        raise ValueError(
            f"retry_id 必须是 32 位小写十六进制 UUID：{retry_id!r}"
        )
    root = _existing_experiment_root(experiment_root)
    matches: list[tuple[Path, Mapping[str, Any]]] = []
    for entry in sorted(root.iterdir(), key=lambda item: item.name):
        if entry.name.startswith(".") or not entry.is_dir():
            continue
        record_path = entry / EXPERIMENT_RETRY_FILENAME
        if not record_path.exists():
            continue
        payload = (
            _read_json_object(record_path)
            if record_path.is_file()
            else None
        )
        if payload is None:
            raise ValueError(
                f"已发布重试记录 {entry.name}/{EXPERIMENT_RETRY_FILENAME} "
                "无法解析为 JSON 对象或已损坏，已停止"
            )
        if payload.get("retry_id") == retry_id:
            matches.append((entry, payload))
    if not matches:
        raise ValueError(
            f"未知重试记录标识：{retry_id}；实验根 {root} 下未找到匹配的 "
            f"{EXPERIMENT_RETRY_FILENAME}"
        )
    if len(matches) > 1:
        names = ", ".join(directory.name for directory, _ in matches)
        raise ValueError(
            f"重试记录标识冲突：{retry_id} 对应 {len(matches)} 个重试记录目录"
            f"（{names}），已停止"
        )
    return matches[0]
