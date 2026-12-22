"""实验记录的原子发布（issue #90）。

实验根目录独立于回测结果根目录；每个实验目录只包含不可变的 ``experiment.json``。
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
from datetime import UTC
from pathlib import Path

from app.services.backtest.experiment import ExperimentRecord
from app.services.backtest.publish import _rename_noreplace, _write_artifact

__all__ = [
    "EXPERIMENT_FILENAME",
    "EXPERIMENT_TEMP_DIR_PREFIX",
    "experiment_directory_name",
    "publish_experiment_record",
]

#: 单个实验目录内的唯一记录文件名；发布后不可改写。
EXPERIMENT_FILENAME = "experiment.json"

#: 实验根下的隐藏临时目录前缀。
EXPERIMENT_TEMP_DIR_PREFIX = ".tmp-backtest-experiment-"

_MAX_COLLISION_ATTEMPTS = 10_000
_SLUG_PATTERN = re.compile(r"[^A-Za-z0-9._-]+")


def experiment_directory_name(record: ExperimentRecord, *, attempt: int = 0) -> str:
    """生成实验目录名：UTC 时间戳 + 策略标识片段 + 实验标识短哈希。"""
    if not isinstance(record, ExperimentRecord):
        raise ValueError(f"record 必须是 ExperimentRecord：{record!r}")
    if isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 0:
        raise ValueError(f"attempt 必须是非负整数：{attempt!r}")
    stamp = record.created_at.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    slug = _SLUG_PATTERN.sub("-", record.strategy_id).strip("-._")
    slug = slug[:40] or "experiment"
    digest = hashlib.sha256(record.experiment_id.encode("utf-8")).hexdigest()[:8]
    base = f"{stamp}-{slug}-{digest}"
    return base if attempt == 0 else f"{base}-{attempt}"


def _prepare_experiment_root(experiment_root: Path | str) -> Path:
    if isinstance(experiment_root, str):
        if not experiment_root.strip():
            raise ValueError("experiment_root 不能为空")
        root = Path(experiment_root)
    elif isinstance(experiment_root, Path):
        root = experiment_root
    else:
        raise ValueError(
            f"experiment_root 必须是 Path 或字符串：{experiment_root!r}"
        )
    if root.exists():
        if not root.is_dir():
            raise NotADirectoryError(f"实验根路径不是目录：{root}")
    else:
        root.mkdir(parents=True, exist_ok=True)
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
