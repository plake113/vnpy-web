"""交易持久化失败事件的本地保留文件。

与主数据库独立的 JSON 文件，主库不可用时仍能记录失败事件的最小恢复载荷：

- **原子写入**：写同目录临时文件、``fsync`` 后 ``os.replace``，要么完整成功要么保留旧文件；
- **去重**：``failure_id`` 由事件顺序、主题、业务键与规范化载荷摘要生成，
  同一事件重复记录只更新尝试次数 / 原因，不会产生重复项；
- **查看与移除**：按事件顺序返回记录，重放确认成功后可移除；
- **诚实失败**：文件无法读取或替代时抛 ``FailureStoreError`` / ``OSError``，
  由调用方显式报告“未保存”，不静默吞掉。

文件结构与时间 / 枚举约定跟随项目既有口径：时间以 UTC aware 的 ISO 8601 字符串保存，
枚举保存机器码字符串，数值保持 JSON 原始数值类型。载荷只包含恢复所需最小字段，
不保存网关 ``extra`` 或任何凭据。
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import uuid
from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from app.utils.file_lock import interprocess_lock

__all__ = [
    "FailureCategory",
    "FailureRecord",
    "FailureStore",
    "FailureStoreError",
    "build_failure_id",
]

_FILE_VERSION = 1


class FailureStoreError(RuntimeError):
    """失败记录文件无法读取或内容不符合约定。"""


class FailureCategory(StrEnum):
    """失败事件类别。

    - ``transient``：瞬时故障重试耗尽（事务确定未提交）；
    - ``data_error``：永久数据错误，已从批次中隔离；
    - ``outcome_unknown``：提交结果未知，禁止盲目重试，需核对后再处理。
    """

    TRANSIENT = "transient"
    DATA_ERROR = "data_error"
    OUTCOME_UNKNOWN = "outcome_unknown"


@dataclass(frozen=True, slots=True)
class FailureRecord:
    """一条待恢复的失败事件记录。"""

    failure_id: str
    sequence: int
    topic: str
    event_key: str
    category: FailureCategory
    attempts: int
    message: str
    payload: dict[str, Any]
    recorded_at: datetime
    journal_order: int | None = None

    def to_dict(self) -> dict[str, Any]:
        """转为可 JSON 序列化的字典。"""
        recorded_at = self.recorded_at
        if recorded_at.tzinfo is None or recorded_at.utcoffset() is None:
            recorded_at = recorded_at.replace(tzinfo=UTC)
        else:
            recorded_at = recorded_at.astimezone(UTC)
        return {
            "failure_id": self.failure_id,
            "sequence": self.sequence,
            "journal_order": self.journal_order,
            "topic": self.topic,
            "event_key": self.event_key,
            "category": self.category.value,
            "attempts": self.attempts,
            "message": self.message,
            "payload": self.payload,
            "recorded_at": recorded_at.isoformat(),
        }

    @classmethod
    def from_dict(cls, raw: object) -> FailureRecord:
        """从文件字典还原记录；结构不合法时抛 ``ValueError``。"""
        if not isinstance(raw, dict):
            raise ValueError("失败记录必须是对象")

        payload = raw.get("payload")
        if not isinstance(payload, dict):
            raise ValueError("失败记录 payload 必须是对象")

        failure_id = raw.get("failure_id")
        topic = raw.get("topic")
        event_key = raw.get("event_key")
        message = raw.get("message")
        recorded_at_raw = raw.get("recorded_at")
        sequence = raw.get("sequence")
        order = raw.get("journal_order")
        if order is not None and (type(order) is not int or order < 1):
            raise ValueError("失败记录 journal_order 必须是正整数")
        attempts = raw.get("attempts")

        if not isinstance(failure_id, str) or not failure_id:
            raise ValueError("失败记录缺少 failure_id")
        if not isinstance(topic, str) or not topic:
            raise ValueError("失败记录缺少 topic")
        if not isinstance(event_key, str):
            raise ValueError("失败记录缺少 event_key")
        if not isinstance(message, str):
            raise ValueError("失败记录缺少 message")
        if not isinstance(recorded_at_raw, str):
            raise ValueError("失败记录缺少 recorded_at")
        if not isinstance(sequence, int) or isinstance(sequence, bool):
            raise ValueError("失败记录 sequence 必须是整数")
        if not isinstance(attempts, int) or isinstance(attempts, bool) or attempts < 0:
            raise ValueError("失败记录 attempts 必须是非负整数")

        raw_category = raw.get("category")
        if not isinstance(raw_category, str):
            raise ValueError("失败记录缺少 category")
        category = FailureCategory(raw_category)
        recorded_at = datetime.fromisoformat(recorded_at_raw)
        if recorded_at.tzinfo is None or recorded_at.utcoffset() is None:
            recorded_at = recorded_at.replace(tzinfo=UTC)
        else:
            recorded_at = recorded_at.astimezone(UTC)

        return cls(
            failure_id=failure_id,
            sequence=sequence,
            topic=topic,
            event_key=event_key,
            category=category,
            attempts=attempts,
            message=message,
            payload=dict(payload),
            recorded_at=recorded_at,
            journal_order=order,
        )


def build_failure_id(
    *,
    sequence: int,
    topic: str,
    event_key: str,
    payload: dict[str, Any],
) -> str:
    """由事件顺序、主题、业务键与载荷生成稳定的去重标识。

    相同事件重复记录时标识不变；价格相同但顺序 / 业务键 / 载荷不同的事件仍可区分。
    """
    canonical = json.dumps(
        {
            "sequence": sequence,
            "topic": topic,
            "event_key": event_key,
            "payload": payload,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class FailureStore:
    """本地失败记录文件读写；单文件整份原子替换，不依赖主数据库。"""

    def __init__(self, path: Path) -> None:
        self._path = Path(path)

    @property
    def path(self) -> Path:
        """失败记录文件路径。"""
        return self._path

    def load(self) -> list[FailureRecord]:
        """读取全部记录，按原始事件顺序排列；文件不存在返回空列表。"""
        if not self._path.exists():
            return []
        try:
            raw_text = self._path.read_text(encoding="utf-8")
            raw = json.loads(raw_text)
        except (OSError, json.JSONDecodeError) as exc:
            raise FailureStoreError(
                f"无法读取失败记录文件 {self._path}：{type(exc).__name__}"
            ) from exc

        if not isinstance(raw, dict) or raw.get("version") != _FILE_VERSION:
            raise FailureStoreError(f"失败记录文件格式不受支持：{self._path}")
        raw_records = raw.get("records")
        if not isinstance(raw_records, list):
            raise FailureStoreError(f"失败记录文件缺少 records 列表：{self._path}")
        try:
            records = [FailureRecord.from_dict(item) for item in raw_records]
        except (KeyError, TypeError, ValueError) as exc:
            raise FailureStoreError(
                f"失败记录内容损坏：{self._path}（{type(exc).__name__}）"
            ) from exc

        return sorted(records, key=lambda record: (record.sequence, record.failure_id))

    def save(self, records: Sequence[FailureRecord]) -> None:
        """显式替换也必须与增量更新互斥。"""
        with interprocess_lock(self._path):
            self._save_locked(records)

    def _save_locked(self, records: Sequence[FailureRecord]) -> None:
        """原子替换失败记录文件。

        先写同目录临时文件并落盘，再 ``os.replace``；任一步失败都会清理临时文件
        并保留原文件不变，异常向上抛出由调用方报告未保存。
        """
        self._path.parent.mkdir(parents=True, exist_ok=True)
        ordered = sorted(records, key=lambda record: (record.sequence, record.failure_id))
        content = json.dumps(
            {
                "version": _FILE_VERSION,
                "records": [record.to_dict() for record in ordered],
            },
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        temp_path = self._path.with_name(
            f".{self._path.name}.{uuid.uuid4().hex}.tmp"
        )
        try:
            with temp_path.open("w", encoding="utf-8") as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, self._path)
        except BaseException:
            with contextlib.suppress(OSError):
                temp_path.unlink()
            raise

    def upsert(self, records: Sequence[FailureRecord]) -> list[FailureRecord]:
        """按 ``failure_id`` 去重合并后原子保存，返回合并后的全部记录。"""
        with interprocess_lock(self._path):
            if not records:
                return self.load()
            existing = {record.failure_id: record for record in self.load()}
            # 只在同一把锁内分配顺序。重试保留原位，旧文件不推断历史顺序。
            last = max((r.journal_order or 0 for r in existing.values()), default=0)
            for record in records:
                prior = existing.get(record.failure_id)
                if prior is None:
                    last += 1
                existing[record.failure_id] = replace(
                    record, journal_order=prior.journal_order if prior else last
                )
            merged = sorted(
                existing.values(),
                key=lambda record: (record.sequence, record.failure_id),
            )
            self._save_locked(merged)
            return merged

    def remove(self, failure_ids: Collection[str]) -> list[FailureRecord]:
        """移除指定记录并原子保存；返回剩余记录。"""
        with interprocess_lock(self._path):
            if not failure_ids:
                return self.load()
            existing = self.load()
            remaining = [
                record for record in existing if record.failure_id not in failure_ids
            ]
            if len(remaining) != len(existing):
                self._save_locked(remaining)
            return remaining

    def reconcile(self, original: Sequence[FailureRecord], resolved: set[str],
                  updates: dict[str, FailureRecord]) -> None:
        """重放期间不占锁，提交时只更新仍与原快照一致的记录。"""
        before = {r.failure_id: r for r in original}
        with interprocess_lock(self._path):
            current = self.load()
            remaining = []
            for record in current:
                key = record.failure_id
                if before.get(key) != record:
                    remaining.append(record)
                elif key not in resolved:
                    remaining.append(updates.get(key, record))
            if remaining != current:
                self._save_locked(remaining)
