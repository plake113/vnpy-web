"""回测任务发布结果区分验收测试（issue #128，BT15）。

通过应用生命周期下的 HTTP 客户端验证：

- 原子发布前注入明确异常并确认结果根无对应包时，任务记为 ``failed``，
  保留 ``publishing`` 阶段、脱敏原因与结束时间，不暴露 ``run_id``；
- 已有结果包逐字节不变、不产生半包，名额释放后允许下一次合法提交正常执行；
- 发布结果暂时无法确认时保留 ``publishing`` 与发布意图，详情显示
  ``recovery_required = true`` 和脱敏原因，不暴露 ``run_id``；
- 待核对期间新提交被拒绝并返回 ``503``（不改写状态、不落新任务、不占用名额），
  同键重放仍返回原任务。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from app.services.backtest import task_execution as task_execution_module
from app.services.backtest.task_service import (
    BACKTEST_TASK_PUBLISH_FAILED,
    BACKTEST_TASK_PUBLISH_UNCONFIRMED,
    BACKTEST_TASK_RECOVERY_REQUIRED,
)
from app.services.backtest.task_store import TASK_STATE_FILENAME
from tests.test_backtest_tasks_workflow_api import (
    HEADER,
    SUBMIT_URL,
    _client,
    _poll_terminal,
    _read_state,
    _sample_a,
    _visible_entries,
    _workflow_app,
)

SECRET_CREDENTIAL = "bt15-super-secret-credential"


def _snapshot_packages(root: Path) -> dict[str, dict[str, bytes]]:
    snapshot: dict[str, dict[str, bytes]] = {}
    for name in _visible_entries(root):
        package_dir = root / name
        snapshot[name] = {
            path.name: path.read_bytes()
            for path in sorted(package_dir.iterdir())
        }
    return snapshot


@pytest.mark.asyncio
async def test_explicit_publish_failure_records_stage_reason_and_preserves_old_packages(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret_path = f"/tmp/private-publish-{SECRET_CREDENTIAL}"

    async with _workflow_app(tmp_path, monkeypatch) as (
        application,
        _market_root,
        result_root,
    ), _client(application) as client:
        baseline_response = await client.post(
            SUBMIT_URL,
            json=_sample_a(),
            headers={HEADER: "bt15-publish-baseline"},
        )
        assert baseline_response.status_code == 202
        baseline = await _poll_terminal(
            client,
            baseline_response.json()["task_id"],
        )
        assert baseline["status"] == "succeeded"
        snapshot_before = _snapshot_packages(result_root)
        assert len(snapshot_before) == 1

        def failing_publish(prepared: Any, output_root: Path) -> Path:
            raise OSError(
                f"simulated publish failure credential={SECRET_CREDENTIAL} "
                f"path={secret_path}"
            )

        with monkeypatch.context() as patch:
            patch.setattr(
                task_execution_module,
                "publish_prepared_single_backtest",
                failing_publish,
            )
            failed_response = await client.post(
                SUBMIT_URL,
                json=_sample_a(),
                headers={HEADER: "bt15-publish-fail"},
            )
            assert failed_response.status_code == 202
            failed_task_id = failed_response.json()["task_id"]
            failed = await _poll_terminal(client, failed_task_id)

        assert failed["status"] == "failed"
        assert failed["stage"] == "publishing"
        assert failed["run_id"] is None
        assert failed["recovery_required"] is False
        assert failed["finished_at"] is not None
        assert failed["error"]["code"] == BACKTEST_TASK_PUBLISH_FAILED
        assert isinstance(failed["error"]["message"], str)
        assert failed["error"]["message"]
        assert failed["error"].get("details") is not None
        assert failed["error"]["details"]["reason"]
        serialized = json.dumps(failed, ensure_ascii=False)
        assert str(tmp_path) not in serialized
        assert SECRET_CREDENTIAL not in serialized
        assert secret_path not in serialized
        assert "simulated publish failure" not in serialized

        # 旧结果包逐字节不变，也未留下半包或临时目录。
        assert _snapshot_packages(result_root) == snapshot_before
        assert _visible_entries(result_root) == sorted(snapshot_before)

        # 失败记录保留发布阶段且可按任务标识复核。
        history = await client.get(f"{SUBMIT_URL}/{failed_task_id}")
        assert history.status_code == 200
        assert history.json() == failed

        # 名额已释放：恢复真实发布后新提交可正常完成且不覆盖旧包。
        success_response = await client.post(
            SUBMIT_URL,
            json=_sample_a(),
            headers={HEADER: "bt15-publish-next"},
        )
        assert success_response.status_code == 202
        succeeded = await _poll_terminal(
            client,
            success_response.json()["task_id"],
        )
        assert succeeded["status"] == "succeeded"
        assert succeeded["run_id"]
        snapshot_after = _snapshot_packages(result_root)
        assert len(snapshot_after) == len(snapshot_before) + 1
        for name, files in snapshot_before.items():
            assert snapshot_after[name] == files


@pytest.mark.asyncio
async def test_unconfirmed_publish_keeps_recovery_and_blocks_new_submission_with_503(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_publish = task_execution_module.publish_prepared_single_backtest

    def publish_and_tamper(prepared: Any, output_root: Path) -> Path:
        directory = real_publish(prepared, output_root)
        manifest = directory / "manifest.json"
        manifest.write_bytes(manifest.read_bytes() + b"\n")
        return directory

    monkeypatch.setattr(
        task_execution_module,
        "publish_prepared_single_backtest",
        publish_and_tamper,
    )

    async with _workflow_app(tmp_path, monkeypatch) as (
        application,
        _market_root,
        result_root,
    ), _client(application) as client:
        response = await client.post(
            SUBMIT_URL,
            json=_sample_a(),
            headers={HEADER: "bt15-unconfirmed"},
        )
        assert response.status_code == 202
        task_id = response.json()["task_id"]

        import asyncio
        import time

        deadline = time.monotonic() + 20
        body: dict[str, Any] = {}
        while time.monotonic() < deadline:
            current = await client.get(f"{SUBMIT_URL}/{task_id}")
            assert current.status_code == 200
            body = current.json()
            if body["recovery_required"]:
                break
            await asyncio.sleep(0.02)
        else:
            raise AssertionError(f"任务未进入发布待核对状态：{body!r}")

        assert body["status"] == "publishing"
        assert body["stage"] == "publishing"
        assert body["run_id"] is None
        assert body["recovery_required"] is True
        assert body["finished_at"] is None
        assert body["error"]["code"] == BACKTEST_TASK_PUBLISH_UNCONFIRMED
        assert body["error"]["details"]["reason"]
        assert str(result_root) not in json.dumps(body, ensure_ascii=False)

        state_before = _read_state(result_root)
        record = state_before["tasks"][task_id]
        assert record["publish_intent"] is not None
        assert record["run_id"] is None
        snapshot_before = _snapshot_packages(result_root)
        assert len(snapshot_before) == 1

        # 待核对期间新提交返回 503，不写状态、不落任务、不产生新包。
        blocked = await client.post(
            SUBMIT_URL,
            json=_sample_a(),
            headers={HEADER: "bt15-while-unconfirmed"},
        )
        assert blocked.status_code == 503
        blocked_body = blocked.json()
        assert blocked_body["error"]["code"] == BACKTEST_TASK_RECOVERY_REQUIRED
        assert blocked_body["error"]["message"]
        assert blocked_body["error"]["details"]["active_task_id"] == task_id
        assert blocked_body["error"]["details"]["reason"]
        serialized_error = json.dumps(blocked_body, ensure_ascii=False)
        assert str(result_root) not in serialized_error
        assert str(tmp_path) not in serialized_error
        assert _read_state(result_root) == state_before
        assert "bt15-while-unconfirmed" not in state_before["submissions"]
        assert _snapshot_packages(result_root) == snapshot_before

        # 同键重放优先于待核对拒绝，仍返回原任务。
        replay = await client.post(
            SUBMIT_URL,
            json=_sample_a(),
            headers={HEADER: "bt15-unconfirmed"},
        )
        assert replay.status_code == 200
        assert replay.json()["task_id"] == task_id
        assert replay.json()["recovery_required"] is True

        state_after = json.loads(
            (result_root / TASK_STATE_FILENAME).read_text(encoding="utf-8")
        )
        assert state_after == state_before
