"""分钟行情的主布局月份、分桶状态与读取前后的版本复核。桶内容由 MarketStore 核验。"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

#: ``_meta`` 里记录 ``symbol_year`` 分桶版本 / 状态的文件名与格式版本。
SYMBOL_LAYOUT_STATE_FILE = "symbol_layout.json"
SYMBOL_LAYOUT_STATE_VERSION = 1

#: ``symbol_year`` 分桶布局的桶键长度（与 ``scripts/build_symbol_layout.py`` 一致）。
_BUCKET_CHARS = 2

LayoutToken = tuple[tuple[str, int], ...]


def _layout_state_path(market_root: Path) -> Path:
    return market_root / "_meta" / SYMBOL_LAYOUT_STATE_FILE


def load_symbol_layout_state(
    market_root: Path,
    *,
    strict: bool = False,
) -> dict[str, Any] | None:
    """读取 ``_meta/symbol_layout.json``。

    文件不存在返回 ``None``（旧库一律先走 ``ts_major``）。``strict=True`` 时把损坏 / 版本
    未知的状态视为错误，避免写入方覆盖无法识别的状态；读取查询用宽松模式回退主布局。
    """
    path = _layout_state_path(market_root)
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        if strict:
            raise ValueError(f"分桶布局状态无法读取：{path}（{exc}）") from exc
        return None
    if (
        not isinstance(payload, dict)
        or payload.get("state_version") != SYMBOL_LAYOUT_STATE_VERSION
        or not isinstance(payload.get("years"), dict)
    ):
        if strict:
            raise ValueError(f"分桶布局状态格式或版本无法识别：{path}")
        return None
    return payload


def save_symbol_layout_state(market_root: Path, state: dict[str, Any]) -> None:
    """原子写入 ``_meta/symbol_layout.json``（同目录临时文件 + ``os.replace``）。"""
    meta_dir = market_root / "_meta"
    meta_dir.mkdir(parents=True, exist_ok=True)
    path = _layout_state_path(market_root)
    tmp = path.with_name(path.name + ".tmp")
    payload = json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    try:
        with open(tmp, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def layout_year_main_version(state: dict[str, Any] | None, year: str) -> int:
    """某年份当前的主布局版本；没有记录（旧库 / 新库）时为 0。"""
    if state is None:
        return 0
    years = state.get("years")
    if not isinstance(years, dict):
        return 0
    entry = years.get(year)
    if not isinstance(entry, dict):
        return 0
    version = entry.get("main_version")
    return version if type(version) is int and version >= 0 else 0


def known_minute_months(market_root: Path) -> set[str]:
    """已知应存在于主布局的月份：``_meta/month=*.json`` 与布局状态记录。"""
    known: set[str] = set()
    meta_dir = market_root / "_meta"
    if meta_dir.is_dir():
        for path in meta_dir.glob("month=*.json"):
            known.add(path.name[len("month=") : -len(".json")])
    state = load_symbol_layout_state(market_root)
    if state is not None:
        for entry in state["years"].values():
            if not isinstance(entry, dict):
                continue
            months = entry.get("months")
            if isinstance(months, list):
                known.update(month for month in months if isinstance(month, str))
    return known


def minute_files_between(
    market_root: Path, base: Path, start: datetime, end: datetime
) -> list[str]:
    """裁剪主布局月份，区分没有覆盖与已知月份文件缺失。"""
    last = end - timedelta(microseconds=1) if end > start else start
    files: list[str] = []
    missing: list[str] = []
    year, month = start.year, start.month
    while (year, month) <= (last.year, last.month):
        key = f"{year:04d}-{month:02d}"
        path = base / f"year={year:04d}" / f"month={month:02d}" / "data.parquet"
        if path.is_file():
            files.append(str(path))
        else:
            missing.append(key)
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)

    if missing:
        known = known_minute_months(market_root)
        absent = [key for key in missing if key in known]
        if absent:
            raise FileNotFoundError(
                f"主布局 ts_major 缺少已知应存在的月份文件：{', '.join(absent)}"
            )
    return files


def _ts_major_months(minute_dir: Path, year: str) -> list[str]:
    """主布局某年实际存在的月份（``YYYY-MM`` 升序）。"""
    year_dir = minute_dir / "ts_major" / f"year={year}"
    if not year_dir.is_dir():
        return []
    return sorted(
        f"{year}-{path.parent.name.split('=', 1)[1]}"
        for path in year_dir.glob("month=*/data.parquet")
    )


def select_symbol_files(
    market_root: Path,
    minute_dir: Path,
    symbol: str,
    start: datetime,
    end: datetime,
    *,
    check_bucket: Callable[[Path, str], bool],
) -> tuple[list[str], LayoutToken] | None:
    """所有涉及年份都新鲜且桶文件齐全时返回分桶文件与版本令牌，否则 ``None``。"""
    state = load_symbol_layout_state(market_root)
    if state is None:
        return None

    years_state = state["years"]
    last = end - timedelta(microseconds=1) if end > start else start
    bucket = symbol[:_BUCKET_CHARS]
    base = minute_dir / "symbol_year"
    files: list[str] = []
    token: list[tuple[str, int]] = []
    for year_number in range(start.year, last.year + 1):
        year = str(year_number)
        entry = years_state.get(year)
        if not isinstance(entry, dict):
            return None
        if entry.get("status") != "valid":
            return None
        main_version = entry.get("main_version")
        source_version = entry.get("source_version")
        if (
            type(main_version) is not int
            or type(source_version) is not int
            or main_version < 0
            or main_version != source_version
        ):
            return None
        months = entry.get("months")
        if (
            not isinstance(months, list)
            or not months
            or not all(isinstance(month, str) for month in months)
        ):
            return None
        actual_months = _ts_major_months(minute_dir, year)
        if actual_months != sorted(months):
            return None
        path = base / f"year={year_number:04d}" / f"bucket={bucket}" / "data.parquet"
        if not path.is_file() or len(bucket) != _BUCKET_CHARS:
            return None
        if not check_bucket(path, bucket):
            return None
        files.append(str(path))
        token.append((year, main_version))
    if not files:
        return None
    return files, tuple(token)


def selection_still_valid(market_root: Path, token: LayoutToken | None) -> bool:
    """读取后复核：分桶依据的年份状态 / 版本没有在读盘期间变化。"""
    if token is None:
        return True
    state = load_symbol_layout_state(market_root)
    if state is None:
        return False
    years_state = state["years"]
    for year, version in token:
        entry = years_state.get(year)
        if not isinstance(entry, dict):
            return False
        if entry.get("status") != "valid":
            return False
        if entry.get("main_version") != version or entry.get("source_version") != version:
            return False
    return True
