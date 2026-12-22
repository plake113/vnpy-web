"""结果包原子发布与失败安全测试（issue #49）。

验证结果目录发布的外部行为：

- 成功发布在结果根下只产生一个完整最终目录，六类产物逐字节可读，返回路径真实存在；
- 目录名唯一、可追溯且不写死标的或区间；
- 预占目标（含空目录）、重复发布与并发发布绝不覆盖已有结果或混写；
- 写入或改名注入失败时清理临时目录、不留下最终目录，原有结果不受影响；
- 非法参数与非法结果根明确拒绝。
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

import app.services.backtest.publish as publish_module
from app.domain.strategy import Action, Observation
from app.services.backtest import (
    ARTIFACT_FILENAMES,
    DAILY_FILENAME,
    EXECUTION_FILENAME,
    MANIFEST_FILENAME,
    METRICS_FILENAME,
    POSITION_FILENAME,
    TRADE_FILENAME,
    InstrumentMetadata,
    InstrumentSpecPreset,
    ResultPackage,
    RunInput,
    build_result_package,
    publish_result_package,
    result_directory_name,
    run_daily_backtest,
)
from app.services.market_store import MarketStore
from tests.market_seed import write_daily_attributed

CANDIDATE_KEY = "600000.XSHG"
FIXED_RUN_ID = "run-20240105-0001"
FIXED_CREATED_AT = datetime(2024, 1, 5, 8, 30, 15, 123456, tzinfo=UTC)


class PassivePolicy:
    """从不产生意图的策略。"""

    def __call__(self, observation: Observation) -> Action:
        return Action()


def _real_package(tmp_path: Path) -> ResultPackage:
    """用临时日线行情跑通真实日线链路并构建版本化结果包。"""
    market_root = tmp_path / "market"
    rows: list[tuple[Any, ...]] = []
    for day in (2, 3, 4, 5):
        moment = datetime(2024, 1, day, 7, 0)
        rows.append(("XSHG", "000300", moment, 10.0, 10.2, 9.9, 10.1, 100, 1010.0, 1))
        rows.append(
            ("XSHG", "600000", moment, 10.0, 10.2, 9.9, 10.1, 500, 5050.0, 1)
        )
    write_daily_attributed(market_root, rows)
    store = MarketStore(market_root)
    try:
        result = run_daily_backtest(
            store,
            RunInput(
                instrument_key=CANDIDATE_KEY,
                start_date=date(2024, 1, 2),
                end_date=date(2024, 1, 5),
                initial_capital=Decimal("100000"),
                lookback_bars=3,
                risk_free_rate_annual=Decimal("0.015"),
                spec_preset=InstrumentSpecPreset(
                    price_tick=None,
                    min_trade_unit=100,
                    slippage=Decimal("0.001"),
                    fee_per_unit=Decimal("0.0003"),
                ),
                policy=PassivePolicy(),
                strategy_id="passive",
                strategy_version="1",
                metadata=InstrumentMetadata(
                    tick_size=Decimal("0.01"), lot_size=None, currency=None
                ),
            ),
        )
    finally:
        store.close()
    return build_result_package(
        result, run_id=FIXED_RUN_ID, created_at=FIXED_CREATED_AT
    )


def _package(
    *,
    run_id: str = FIXED_RUN_ID,
    created_at: datetime = FIXED_CREATED_AT,
    marker: str = "v1",
) -> ResultPackage:
    """构造最小合法结果包（只关心发布层内容落盘）。"""
    return ResultPackage(
        run_id=run_id,
        created_at=created_at,
        files={
            MANIFEST_FILENAME: f'{{"run_id": "{run_id}", "marker": "{marker}"}}\n',
            DAILY_FILENAME: f'{{"marker": "{marker}"}}\n',
            POSITION_FILENAME: "",
            EXECUTION_FILENAME: f'{{"marker": "{marker}"}}\n',
            TRADE_FILENAME: "",
            METRICS_FILENAME: f'{{"marker": "{marker}"}}\n',
        },
    )


def _assert_published_directory(directory: Path, package: ResultPackage) -> None:
    assert directory.is_dir()
    assert sorted(path.name for path in directory.iterdir()) == sorted(
        ARTIFACT_FILENAMES
    )
    for name in ARTIFACT_FILENAMES:
        path = directory / name
        assert path.is_file()
        assert path.read_bytes() == package.files[name].encode("utf-8")


# ------------------------------------------------------------------ 成功发布


def test_publish_real_run_package_writes_single_complete_directory(
    tmp_path: Path,
) -> None:
    package = _real_package(tmp_path)
    output_root = tmp_path / "results" / "nested"

    directory = publish_result_package(package, output_root)

    assert directory == output_root / result_directory_name(package)
    assert directory.parent == output_root
    assert list(output_root.iterdir()) == [directory]
    _assert_published_directory(directory, package)
    # 可追溯：目录名含 UTC 时间戳与 run_id 片段，不写死标的或区间。
    name = directory.name
    assert name.startswith("20240105T083015Z-")
    assert FIXED_RUN_ID in name
    assert CANDIDATE_KEY not in name
    assert "2024-01-02" not in name
    # 落盘内容可按 UTF-8 确定性重读，含完整 manifest 与六类文件。
    assert (directory / MANIFEST_FILENAME).read_text(encoding="utf-8") == package.files[
        MANIFEST_FILENAME
    ]


def test_result_directory_name_is_unique_traceable_and_validated() -> None:
    package = _package()
    base = result_directory_name(package)
    assert base == result_directory_name(package, attempt=0)
    assert base.startswith("20240105T083015Z-run-20240105-0001-")
    assert result_directory_name(package, attempt=1) == f"{base}-1"
    assert result_directory_name(package, attempt=12) == f"{base}-12"
    # 相同 run_id 不同创建时间 / 不同 run_id 产生不同基础名。
    other_time = ResultPackage(
        run_id=FIXED_RUN_ID,
        created_at=datetime(2024, 1, 5, 8, 30, 16, tzinfo=UTC),
        files=package.files,
    )
    assert result_directory_name(other_time) != base
    other_run = _package(run_id="run/with unsafe:chars")
    unsafe_name = result_directory_name(other_run)
    assert "/" not in unsafe_name and " " not in unsafe_name and ":" not in unsafe_name
    with pytest.raises(ValueError):
        result_directory_name(package, attempt=-1)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        result_directory_name(package, attempt=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        result_directory_name("not-a-package")  # type: ignore[arg-type]


# ------------------------------------------------------------------ 不覆盖与碰撞


@pytest.mark.parametrize("preoccupied_empty", [False, True])
def test_publish_never_overwrites_preoccupied_target_directory(
    tmp_path: Path, *, preoccupied_empty: bool
) -> None:
    package = _package()
    output_root = tmp_path / "results"
    output_root.mkdir()
    occupied = output_root / result_directory_name(package)
    occupied.mkdir()
    if not preoccupied_empty:
        sentinel = occupied / "sentinel.txt"
        sentinel.write_text("keep me", encoding="utf-8")

    directory = publish_result_package(package, output_root)

    assert directory == output_root / result_directory_name(package, attempt=1)
    assert occupied.is_dir()
    if preoccupied_empty:
        assert list(occupied.iterdir()) == []
    else:
        assert (occupied / "sentinel.txt").read_text(encoding="utf-8") == "keep me"
        assert sorted(path.name for path in occupied.iterdir()) == ["sentinel.txt"]
    _assert_published_directory(directory, package)
    assert sorted(output_root.iterdir()) == sorted([occupied, directory])


def test_publish_existing_runs_are_never_overwritten_or_mixed(tmp_path: Path) -> None:
    output_root = tmp_path / "results"
    first_package = _package(marker="first")
    second_package = _package(marker="second")

    first_dir = publish_result_package(first_package, output_root)
    second_dir = publish_result_package(second_package, output_root)
    third_dir = publish_result_package(second_package, output_root)

    assert len({first_dir, second_dir, third_dir}) == 3
    assert first_dir.name == result_directory_name(first_package)
    assert second_dir.name == result_directory_name(second_package, attempt=1)
    assert third_dir.name == result_directory_name(second_package, attempt=2)
    assert sorted(output_root.iterdir()) == sorted([first_dir, second_dir, third_dir])
    _assert_published_directory(first_dir, first_package)
    _assert_published_directory(second_dir, second_package)
    _assert_published_directory(third_dir, second_package)


# ------------------------------------------------------------------ 失败安全


def test_publish_cleans_up_temp_directory_on_write_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output_root = tmp_path / "results"
    existing_package = _package(marker="existing")
    existing_dir = publish_result_package(existing_package, output_root)
    failing_package = _package(marker="failing")

    original_write = publish_module._write_artifact

    def failing_write(path: Path, content: str) -> None:
        if path.name == POSITION_FILENAME:
            raise OSError("injected write failure")
        original_write(path, content)

    monkeypatch.setattr(publish_module, "_write_artifact", failing_write)

    with pytest.raises(OSError, match="injected write failure"):
        publish_result_package(failing_package, output_root)

    assert sorted(output_root.iterdir()) == [existing_dir]
    _assert_published_directory(existing_dir, existing_package)
    assert not any(
        path.name.startswith(".tmp") for path in output_root.iterdir()
    )


def test_publish_cleans_up_temp_directory_on_rename_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = _package()
    output_root = tmp_path / "results"
    output_root.mkdir()

    def failing_rename(source: Path, target: Path) -> None:
        raise PermissionError("injected rename failure")

    monkeypatch.setattr(publish_module, "_rename_noreplace", failing_rename)

    with pytest.raises(PermissionError, match="injected rename failure"):
        publish_result_package(package, output_root)

    assert list(output_root.iterdir()) == []


def test_publish_failure_does_not_leave_result_root_with_partial_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = _package()
    output_root = tmp_path / "fresh-root"
    original_write = publish_module._write_artifact

    def failing_write(path: Path, content: str) -> None:
        original_write(path, content)
        if path.name == DAILY_FILENAME:
            raise RuntimeError("injected after write")

    monkeypatch.setattr(publish_module, "_write_artifact", failing_write)

    with pytest.raises(RuntimeError, match="injected after write"):
        publish_result_package(package, output_root)

    assert output_root.is_dir()
    assert list(output_root.iterdir()) == []


# ------------------------------------------------------------------ 并发发布


def test_concurrent_publish_same_package_creates_distinct_complete_directories(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = _package()
    output_root = tmp_path / "results"
    worker_count = 4
    barrier = threading.Barrier(worker_count)
    original_write = publish_module._write_artifact

    def synchronized_write(path: Path, content: str) -> None:
        barrier.wait(timeout=10)
        original_write(path, content)

    monkeypatch.setattr(publish_module, "_write_artifact", synchronized_write)

    with ThreadPoolExecutor(max_workers=worker_count) as executor:
        directories = list(
            executor.map(
                lambda _index: publish_result_package(package, output_root),
                range(worker_count),
            )
        )

    assert len(set(directories)) == worker_count
    assert all(path.parent == output_root for path in directories)
    assert sorted(output_root.iterdir()) == sorted(directories)
    assert sorted(path.name for path in directories) == sorted(
        result_directory_name(package, attempt=attempt)
        for attempt in range(worker_count)
    )
    for directory in directories:
        _assert_published_directory(directory, package)


# ------------------------------------------------------------------ 参数校验


def test_publish_rejects_invalid_package_and_output_root(tmp_path: Path) -> None:
    package = _package()
    with pytest.raises(ValueError):
        publish_result_package("not-a-package", tmp_path)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        publish_result_package(package, "   ")
    with pytest.raises(ValueError):
        publish_result_package(package, 123)  # type: ignore[arg-type]

    file_root = tmp_path / "not-a-directory"
    file_root.write_text("x", encoding="utf-8")
    with pytest.raises(NotADirectoryError):
        publish_result_package(package, file_root)
    assert file_root.read_text(encoding="utf-8") == "x"


def test_result_package_remains_read_only_after_publish(tmp_path: Path) -> None:
    package = _package()
    publish_result_package(package, tmp_path / "results")
    with pytest.raises(TypeError):
        package.files[MANIFEST_FILENAME] = "tampered"  # type: ignore[index]
