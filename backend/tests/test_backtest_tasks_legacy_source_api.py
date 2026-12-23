"""旧版历史结果作为复跑来源与无效来源验收测试（issue #143，BT30）。

通过真实应用生命周期下的 HTTP 客户端验证：

- v1 / v2 结果包作为 ``source_run_id`` 时沿用结果只读接口的旧包语义：当时未记录
  生效策略参数等字段保持未知（``null`` 与原因、列入 ``unrecorded_fields``），
  不推断或默认改选策略版本；
- 缺必填字段（如未记录的策略参数或缺 ``strategy_version``）返回字段级 ``422``，
  不创建任务、不写状态也不消耗提交键；调用方显式补齐有效完整配置后可创建独立
  新任务与新运行，原旧包逐字节不变且缺失项仍保持未知；
- 不存在的运行返回沿用结果接口的 ``404 BACKTEST_RESULT_NOT_FOUND``；损坏、
  重复运行标识与不支持的 schema 版本分别沿用结果查询的
  ``409 BACKTEST_RESULT_CORRUPT`` / ``409 BACKTEST_RESULT_DUPLICATE`` /
  ``409 BACKTEST_RESULT_SCHEMA_UNSUPPORTED``，不创建任务、不写状态、不消耗提交键。
"""

from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from app.cli import backtest as cli
from app.services.backtest.query import (
    BACKTEST_RESULT_CORRUPT,
    BACKTEST_RESULT_DUPLICATE,
    BACKTEST_RESULT_NOT_FOUND,
    BACKTEST_RESULT_SCHEMA_UNSUPPORTED,
)
from app.services.backtest.task_store import TASK_STATE_FILENAME
from tests.test_backtest_results_api import _downgrade_package
from tests.test_backtest_tasks_review_api import (
    _cli_run_args,
    _running_app,
    _sample_a,
)
from tests.test_backtest_tasks_workflow_api import (
    HEADER,
    RESULTS_URL,
    SUBMIT_URL,
    _client,
    _poll_terminal,
    _visible_entries,
)
from tests.test_cli_backtest import install_settings, seed_database
from tests.test_cli_backtest_p0_acceptance import write_parent_spec_market


def _artifact_bytes(package_dir: Path) -> dict[str, bytes]:
    return {
        path.name: path.read_bytes()
        for path in sorted(package_dir.iterdir(), key=lambda item: item.name)
        if path.is_file()
    }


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


def _clone_package(
    source_dir: Path,
    target_dir: Path,
    *,
    run_id: str,
    schema_version: int | None = None,
) -> Path:
    shutil.copytree(source_dir, target_dir)
    manifest_path = target_dir / "manifest.json"
    manifest = _read_json(manifest_path)
    manifest["run_id"] = run_id
    if schema_version is not None:
        manifest["schema_version"] = schema_version
    _write_json(manifest_path, manifest)
    return target_dir


async def _publish_cli_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Path, Path, Path, str]:
    market_root = tmp_path / "market"
    write_parent_spec_market(market_root)
    database_url = await asyncio.to_thread(seed_database, tmp_path)
    result_root = tmp_path / "results"
    result_root.mkdir()
    install_settings(
        monkeypatch,
        database_url=database_url,
        market_root=market_root,
    )
    exit_code = await asyncio.to_thread(
        cli.main, _cli_run_args(market_root, result_root)
    )
    assert exit_code == 0
    visible = _visible_entries(result_root)
    assert len(visible) == 1
    package_dir = result_root / visible[0]
    manifest = _read_json(package_dir / "manifest.json")
    run_id = manifest["run_id"]
    assert isinstance(run_id, str) and run_id
    return market_root, database_url, package_dir, run_id


def _error_locs(response: Any) -> set[tuple[object, ...]]:
    return {
        tuple(item["loc"])
        for item in response.json()["error"]["details"]
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("old_version", [1, 2])
async def test_legacy_source_run_requires_explicit_complete_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    old_version: int,
) -> None:
    (
        market_root,
        database_url,
        source_dir,
        _,
    ) = await _publish_cli_result(tmp_path, monkeypatch)
    result_root = tmp_path / "results"
    legacy_run_id = f"legacy-v{old_version}-run"
    legacy_dir = result_root / f"legacy-v{old_version}"
    shutil.copytree(source_dir, legacy_dir)
    manifest_path = legacy_dir / "manifest.json"
    manifest = _read_json(manifest_path)
    manifest["run_id"] = legacy_run_id
    _write_json(manifest_path, manifest)
    _downgrade_package(legacy_dir, old_version)
    shutil.rmtree(source_dir)
    legacy_before = _artifact_bytes(legacy_dir)

    async with _running_app(
        tmp_path,
        monkeypatch,
        result_root=result_root,
        market_root=market_root,
        database_url=database_url,
        tasks_enabled=True,
    ) as application, _client(application) as client:
        # 旧包未记录字段保持未知并说明原因，原只读接口可直接查询。
        detail_response = await client.get(f"{RESULTS_URL}/{legacy_run_id}")
        assert detail_response.status_code == 200, detail_response.text
        detail = detail_response.json()
        assert detail["schema_version"] == old_version
        assert detail["strategy"]["id"] == "dual-ma-long"
        assert detail["strategy"]["version"] == "1"
        assert detail["strategy"]["parameters"] is None
        assert "当时未记录" in detail["strategy"]["parameters_unavailable_reason"]
        assert f"v{old_version}" in (
            detail["strategy"]["parameters_unavailable_reason"]
        )
        assert "strategy.parameters" in detail["unrecorded_fields"]
        assert _artifact_bytes(legacy_dir) == legacy_before

        state_path = result_root / TASK_STATE_FILENAME
        visible_before = _visible_entries(result_root)

        # 旧包未记录策略参数：调用方不补齐时返回字段级 422，不推断也不切换版本。
        missing_parameters = _sample_a(
            source_run_id=legacy_run_id,
            price_tick="0.01",
        )
        del missing_parameters["strategy_parameters"]
        response_missing_parameters = await client.post(
            SUBMIT_URL,
            json=missing_parameters,
            headers={HEADER: f"bt30-missing-params-v{old_version}"},
        )
        assert response_missing_parameters.status_code == 422, (
            response_missing_parameters.text
        )
        assert ("body", "strategy_parameters") in _error_locs(
            response_missing_parameters
        )

        # 不传策略版本时不会默认沿用或切换版本，同样返回字段级 422。
        missing_version = _sample_a(
            source_run_id=legacy_run_id,
            price_tick="0.01",
        )
        del missing_version["strategy_version"]
        response_missing_version = await client.post(
            SUBMIT_URL,
            json=missing_version,
            headers={HEADER: f"bt30-missing-version-v{old_version}"},
        )
        assert response_missing_version.status_code == 422, (
            response_missing_version.text
        )
        assert ("body", "strategy_version") in _error_locs(
            response_missing_version
        )
        assert not state_path.exists()
        assert _visible_entries(result_root) == visible_before
        assert _artifact_bytes(legacy_dir) == legacy_before

        # 显式补齐策略参数与版本后，可创建独立任务与新运行，旧包保持原样。
        explicit = _sample_a(
            strategy_id=detail["strategy"]["id"],
            strategy_version=detail["strategy"]["version"],
            strategy_parameters={"fast_period": 5, "slow_period": 20},
            source_run_id=legacy_run_id,
            price_tick="0.01",
        )
        submitted = await client.post(
            SUBMIT_URL,
            json=explicit,
            headers={HEADER: f"bt30-explicit-v{old_version}"},
        )
        assert submitted.status_code == 202, submitted.text
        accepted = submitted.json()
        assert accepted["request"] == explicit
        assert accepted["request"]["source_run_id"] == legacy_run_id
        assert "source_task_id" not in accepted["request"]

        done = await _poll_terminal(client, accepted["task_id"])
        assert done["status"] == "succeeded", done
        run_id = done["run_id"]
        assert isinstance(run_id, str) and run_id != legacy_run_id
        assert done["request"] == explicit

        new_detail_response = await client.get(f"{RESULTS_URL}/{run_id}")
        assert new_detail_response.status_code == 200
        new_detail = new_detail_response.json()
        assert new_detail["schema_version"] == 3
        assert new_detail["strategy"]["version"] == "1"
        assert new_detail["strategy"]["parameters"] == {
            "fast_period": 5,
            "slow_period": 20,
        }

        # 旧包未被修改，缺少的字段仍保持未知而非被新参数回填。
        assert _artifact_bytes(legacy_dir) == legacy_before
        legacy_after = (
            await client.get(f"{RESULTS_URL}/{legacy_run_id}")
        ).json()
        assert legacy_after["strategy"]["parameters"] is None
        assert legacy_after["unrecorded_fields"] == detail["unrecorded_fields"]

        # 旧运行仍没有补造的任务记录；结果根仅新增一个任务结果包与状态记录。
        old_task_lookup = await client.get(f"{SUBMIT_URL}/{legacy_run_id}")
        assert old_task_lookup.status_code == 404
        visible_after = _visible_entries(result_root)
        assert len(visible_after) == len(visible_before) + 1


@pytest.mark.asyncio
async def test_invalid_source_run_reuses_result_query_errors_without_creating_task(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (
        market_root,
        database_url,
        source_dir,
        good_run_id,
    ) = await _publish_cli_result(tmp_path, monkeypatch)
    result_root = tmp_path / "results"
    good_dir = result_root / source_dir.name
    good_before = _artifact_bytes(good_dir)

    corrupt_run_id = "corrupt-source-run"
    corrupt_dir = _clone_package(
        source_dir,
        result_root / "corrupt-package",
        run_id=corrupt_run_id,
    )
    (corrupt_dir / "daily.jsonl").unlink()
    corrupt_before = _artifact_bytes(corrupt_dir)

    duplicate_run_id = "duplicate-source-run"
    duplicate_a = _clone_package(
        source_dir,
        result_root / "duplicate-a",
        run_id=duplicate_run_id,
    )
    duplicate_b = _clone_package(
        source_dir,
        result_root / "duplicate-b",
        run_id=duplicate_run_id,
    )
    duplicate_a_before = _artifact_bytes(duplicate_a)
    duplicate_b_before = _artifact_bytes(duplicate_b)

    unsupported_run_id = "unsupported-source-run"
    unsupported_dir = _clone_package(
        source_dir,
        result_root / "unsupported-package",
        run_id=unsupported_run_id,
        schema_version=99,
    )
    unsupported_before = _artifact_bytes(unsupported_dir)

    visible_before = _visible_entries(result_root)
    state_path = result_root / TASK_STATE_FILENAME

    cases = (
        (
            "unknown-source-run",
            404,
            BACKTEST_RESULT_NOT_FOUND,
            "bt30-unknown",
        ),
        (
            corrupt_run_id,
            409,
            BACKTEST_RESULT_CORRUPT,
            "bt30-corrupt",
        ),
        (
            duplicate_run_id,
            409,
            BACKTEST_RESULT_DUPLICATE,
            "bt30-duplicate",
        ),
        (
            unsupported_run_id,
            409,
            BACKTEST_RESULT_SCHEMA_UNSUPPORTED,
            "bt30-unsupported",
        ),
    )

    async with _running_app(
        tmp_path,
        monkeypatch,
        result_root=result_root,
        market_root=market_root,
        database_url=database_url,
        tasks_enabled=True,
    ) as application, _client(application) as client:
        for source_run_id, status_code, code, key in cases:
            detail_response = await client.get(
                f"{RESULTS_URL}/{source_run_id}"
            )
            assert detail_response.status_code == status_code
            assert detail_response.json()["error"]["code"] == code

            response = await client.post(
                SUBMIT_URL,
                json=_sample_a(
                    source_run_id=source_run_id,
                    price_tick="0.01",
                ),
                headers={HEADER: key},
            )
            assert response.status_code == status_code, response.text
            assert response.json()["error"]["code"] == code
            assert not state_path.exists()
            assert _visible_entries(result_root) == visible_before

        # 被拒绝的提交键未被消耗：同一键改指向有效来源可正常受理并执行。
        submitted = await client.post(
            SUBMIT_URL,
            json=_sample_a(
                source_run_id=good_run_id,
                price_tick="0.01",
            ),
            headers={HEADER: "bt30-corrupt"},
        )
        assert submitted.status_code == 202, submitted.text
        done = await _poll_terminal(client, submitted.json()["task_id"])
        assert done["status"] == "succeeded", done
        assert done["run_id"] != good_run_id

        # 无效来源包与有效来源包在拒绝前后逐字节不变，也不补造任务记录。
        assert _artifact_bytes(good_dir) == good_before
        assert _artifact_bytes(corrupt_dir) == corrupt_before
        assert _artifact_bytes(duplicate_a) == duplicate_a_before
        assert _artifact_bytes(duplicate_b) == duplicate_b_before
        assert _artifact_bytes(unsupported_dir) == unsupported_before
        visible_after = _visible_entries(result_root)
        assert len(visible_after) == len(visible_before) + 1
        assert set(visible_before).issubset(set(visible_after))
        assert len(set(visible_after) - set(visible_before)) == 1
