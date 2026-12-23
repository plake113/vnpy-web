"""回测任务提交入口的写入门禁与请求校验契约测试（issue #119，BT06）。

通过真实应用生命周期与进程内 HTTP 客户端验证：

- ``POST /api/v1/backtest-tasks`` 复用离线配置预检，非法配置返回与预检一致的
  ``422`` 字段级反馈，且拒绝时不会写入任务、旁路目录或结果文件；
- 缺少或非法 ``Idempotency-Key`` 返回 ``422``，覆盖 ASCII 字母、数字、点、下划线、
  连字符以及长度 1、128 的合法边界，拒绝时不消费提交键；
- 合法请求在默认关闭写开关、结果根未配置 / 不存在 / 不是目录 / 不可写时返回
  统一 ``503`` 与可区分原因，不创建目录、不写结果，也不泄露本机路径；
- 默认只读部署下原有七类结果只读查询（列表、详情、逐日、持仓、执行、平仓与
  对比）继续按原契约返回，查询前后结果包字节不变；
- 预检与门禁不访问数据库或行情库。
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.deps import get_db, get_market_store
from app.cli import backtest as cli
from app.core.config import Settings, get_settings
from app.core.exceptions import ValidationFailedError
from app.main import create_app, lifespan
from app.services.backtest.task_submission import (
    BACKTEST_RESULT_ROOT_NOT_CONFIGURED,
    BACKTEST_RESULT_ROOT_NOT_WRITABLE,
    BACKTEST_RESULT_ROOT_UNAVAILABLE,
    BACKTEST_TASK_STORAGE_UNAVAILABLE,
    BACKTEST_TASKS_DISABLED,
    IDEMPOTENCY_KEY_HEADER,
    parse_idempotency_key,
)
from tests.test_cli_backtest import (
    _run_args,
    install_settings,
    seed_database,
    write_market_fixture,
)

SUBMIT_URL = "/api/v1/backtest-tasks"
VALIDATE_URL = "/api/v1/backtest-tasks/validate"


def _sample_a(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "strategy_id": "dual-ma-long",
        "strategy_version": "1",
        "strategy_parameters": {"fast_period": 5, "slow_period": 20},
        "instrument_key": "600000.XSHG",
        "start_date": "2024-01-01",
        "end_date": "2024-01-24",
        "initial_capital": "100000",
        "lookback_bars": 21,
        "risk_free_rate_annual": "0",
        "min_trade_unit": 100,
        "price_tick": "0.01",
        "slippage": "0",
        "fee_per_unit": "0",
    }
    payload.update(overrides)
    return payload


@asynccontextmanager
async def _lifecycle_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    tasks_enabled: bool | None = None,
    result_root: Path | str | None = None,
) -> AsyncIterator[AsyncClient]:
    """启动真实应用生命周期，并把数据库 / 行情库依赖替换为一访问就失败。"""
    monkeypatch.chdir(tmp_path)
    if tasks_enabled is None:
        monkeypatch.delenv("BACKTEST_TASKS_ENABLED", raising=False)
    else:
        monkeypatch.setenv(
            "BACKTEST_TASKS_ENABLED", "true" if tasks_enabled else "false"
        )
    if result_root is None:
        monkeypatch.delenv("BACKTEST_RESULT_ROOT", raising=False)
    else:
        monkeypatch.setenv("BACKTEST_RESULT_ROOT", str(result_root))
    get_settings.cache_clear()

    application = create_app()
    # 本模块覆盖写入门禁；显式禁用生产后台执行器，保持未配置执行器时的 503 语义。
    application.state.backtest_task_executor = None

    async def _forbidden_db() -> AsyncIterator[None]:
        raise AssertionError("任务提交门禁不应访问数据库")
        yield  # pragma: no cover

    def _forbidden_market_store() -> object:
        raise AssertionError("任务提交门禁不应访问行情库")

    application.dependency_overrides[get_db] = _forbidden_db
    application.dependency_overrides[get_market_store] = _forbidden_market_store

    try:
        async with lifespan(application):
            transport = ASGITransport(app=application)
            async with AsyncClient(
                transport=transport,
                base_url="http://testserver",
            ) as client:
                yield client
    finally:
        get_settings.cache_clear()


def _snapshot(root: Path) -> list[tuple[str, bytes | None]]:
    return sorted(
        (str(path.relative_to(root)), None if path.is_dir() else path.read_bytes())
        for path in root.rglob("*")
    )


def _error(response: Any) -> dict[str, Any]:
    payload = response.json()
    assert isinstance(payload, dict)
    error = payload["error"]
    assert isinstance(error, dict)
    return error


def _header_details(error: dict[str, Any]) -> list[dict[str, Any]]:
    details = error.get("details")
    if not isinstance(details, list):
        return []
    return [
        detail
        for detail in details
        if detail.get("loc") == ["header", IDEMPOTENCY_KEY_HEADER]
    ]


@pytest.fixture
def published_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> tuple[Path, Path, str]:
    """用真实 CLI 运行发布一个结果包，返回 (结果根, 结果目录, run_id)。"""
    market_root = tmp_path / "market"
    write_market_fixture(market_root)
    url = seed_database(tmp_path)
    install_settings(monkeypatch, database_url=url, market_root=market_root)
    output_root = tmp_path / "results"
    assert cli.main(_run_args(market_root, output_root)) == 0
    capsys.readouterr()
    directories = list(output_root.iterdir())
    assert len(directories) == 1
    directory = directories[0]
    manifest = json.loads(
        (directory / "manifest.json").read_text(encoding="utf-8")
    )
    run_id = manifest["run_id"]
    assert isinstance(run_id, str) and run_id
    return output_root, directory, run_id


def test_settings_backtest_tasks_enabled_defaults_false_and_reads_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("BACKTEST_TASKS_ENABLED", raising=False)
    assert Settings(_env_file=None).backtest_tasks_enabled is False

    monkeypatch.setenv("BACKTEST_TASKS_ENABLED", "true")
    assert Settings(_env_file=None).backtest_tasks_enabled is True

    monkeypatch.setenv("BACKTEST_TASKS_ENABLED", "false")
    assert Settings(_env_file=None).backtest_tasks_enabled is False


async def test_submit_default_disabled_returns_503_without_writes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "results"
    root.mkdir()
    before = _snapshot(tmp_path)

    async with _lifecycle_client(
        tmp_path,
        monkeypatch,
        tasks_enabled=None,
        result_root=root,
    ) as client:
        response = await client.post(
            SUBMIT_URL,
            json=_sample_a(),
            headers={IDEMPOTENCY_KEY_HEADER: "task-1"},
        )

    assert response.status_code == 503
    error = _error(response)
    assert error["code"] == BACKTEST_TASKS_DISABLED
    assert "BACKTEST_TASKS_ENABLED" in error["message"]
    assert str(root) not in response.text
    assert _snapshot(tmp_path) == before


async def test_submit_requires_configured_available_and_writable_result_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _lifecycle_client(
        tmp_path,
        monkeypatch,
        tasks_enabled=True,
        result_root=None,
    ) as client:
        unconfigured = await client.post(
            SUBMIT_URL,
            json=_sample_a(),
            headers={IDEMPOTENCY_KEY_HEADER: "task-unconfigured"},
        )
    assert unconfigured.status_code == 503
    unconfigured_error = _error(unconfigured)
    assert unconfigured_error["code"] == BACKTEST_RESULT_ROOT_NOT_CONFIGURED
    assert "BACKTEST_RESULT_ROOT" in unconfigured_error["message"]

    async with _lifecycle_client(
        tmp_path,
        monkeypatch,
        tasks_enabled=True,
        result_root="   ",
    ) as client:
        blank = await client.post(
            SUBMIT_URL,
            json=_sample_a(),
            headers={IDEMPOTENCY_KEY_HEADER: "task-blank"},
        )
    assert blank.status_code == 503
    assert _error(blank)["code"] == BACKTEST_RESULT_ROOT_NOT_CONFIGURED

    missing = tmp_path / "missing-results"
    before_missing = _snapshot(tmp_path)
    async with _lifecycle_client(
        tmp_path,
        monkeypatch,
        tasks_enabled=True,
        result_root=missing,
    ) as client:
        missing_response = await client.post(
            SUBMIT_URL,
            json=_sample_a(),
            headers={IDEMPOTENCY_KEY_HEADER: "task-missing"},
        )
    assert missing_response.status_code == 503
    assert _error(missing_response)["code"] == BACKTEST_RESULT_ROOT_UNAVAILABLE
    assert str(missing) not in missing_response.text
    assert not missing.exists()
    assert _snapshot(tmp_path) == before_missing

    file_root = tmp_path / "results-file"
    file_root.write_text("not a directory", encoding="utf-8")
    before_file = _snapshot(tmp_path)
    async with _lifecycle_client(
        tmp_path,
        monkeypatch,
        tasks_enabled=True,
        result_root=file_root,
    ) as client:
        file_response = await client.post(
            SUBMIT_URL,
            json=_sample_a(),
            headers={IDEMPOTENCY_KEY_HEADER: "task-file"},
        )
    assert file_response.status_code == 503
    assert _error(file_response)["code"] == BACKTEST_RESULT_ROOT_UNAVAILABLE
    assert str(file_root) not in file_response.text
    assert _snapshot(tmp_path) == before_file

    readonly_root = tmp_path / "readonly-results"
    readonly_root.mkdir()
    readonly_root.chmod(0o555)
    try:
        before_readonly = _snapshot(tmp_path)
        async with _lifecycle_client(
            tmp_path,
            monkeypatch,
            tasks_enabled=True,
            result_root=readonly_root,
        ) as client:
            readonly_response = await client.post(
                SUBMIT_URL,
                json=_sample_a(),
                headers={IDEMPOTENCY_KEY_HEADER: "task-readonly"},
            )
    finally:
        readonly_root.chmod(0o755)
    assert readonly_response.status_code == 503
    readonly_error = _error(readonly_response)
    assert readonly_error["code"] == BACKTEST_RESULT_ROOT_NOT_WRITABLE
    assert "不可写" in readonly_error["message"]
    assert str(readonly_root) not in readonly_response.text
    assert _snapshot(tmp_path) == before_readonly


async def test_submit_enabled_writable_root_reports_missing_task_store_without_writes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "results"
    root.mkdir()
    before = _snapshot(tmp_path)

    async with _lifecycle_client(
        tmp_path,
        monkeypatch,
        tasks_enabled=True,
        result_root=root,
    ) as client:
        response = await client.post(
            SUBMIT_URL,
            json=_sample_a(),
            headers={IDEMPOTENCY_KEY_HEADER: "task-ready"},
        )

    assert response.status_code == 503
    error = _error(response)
    assert error["code"] == BACKTEST_TASK_STORAGE_UNAVAILABLE
    assert str(root) not in response.text
    assert _snapshot(tmp_path) == before


async def test_submit_accepts_idempotency_key_allowed_chars_and_length_bounds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "results"
    root.mkdir()
    before = _snapshot(tmp_path)
    valid_keys = [
        "a",
        "A",
        "0",
        ".",
        "_",
        "-",
        "aZ09._-",
        "x" * 128,
        ("aZ09._-" * 20)[:128],
    ]
    assert len(valid_keys[-2]) == 128
    assert len(valid_keys[-1]) == 128

    async with _lifecycle_client(
        tmp_path,
        monkeypatch,
        tasks_enabled=False,
        result_root=root,
    ) as client:
        for key in valid_keys:
            response = await client.post(
                SUBMIT_URL,
                json=_sample_a(),
                headers={IDEMPOTENCY_KEY_HEADER: key},
            )
            assert response.status_code == 503, key
            error = _error(response)
            assert error["code"] == BACKTEST_TASKS_DISABLED, key
            assert _header_details(error) == [], key

    assert _snapshot(tmp_path) == before


async def test_submit_rejects_missing_or_invalid_idempotency_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "results"
    root.mkdir()
    before = _snapshot(tmp_path)
    invalid_keys = [
        "",
        " ",
        " leading",
        "trailing ",
        "a b",
        "a/b",
        "a\\b",
        "a:b",
        "a@b",
        "a+b",
        "a,b",
        "a=b",
        "a?b",
        "a#b",
        "a$b",
        "a%b",
        "a&b",
        "a*b",
        "a!b",
        "a~b",
        "a(b)",
        "a[b]",
        "a{b}",
        "a;b",
        "a|b",
        "a'b",
        'a"b',
        "a`b",
        "a<b",
        "a>b",
        "a^b",
        "a" * 129,
    ]

    async with _lifecycle_client(
        tmp_path,
        monkeypatch,
        tasks_enabled=False,
        result_root=root,
    ) as client:
        missing = await client.post(SUBMIT_URL, json=_sample_a())
        assert missing.status_code == 422
        missing_error = _error(missing)
        assert missing_error["code"] == "VALIDATION_ERROR"
        missing_details = _header_details(missing_error)
        assert len(missing_details) == 1
        assert missing_details[0]["type"] == "missing"

        for key in invalid_keys:
            response = await client.post(
                SUBMIT_URL,
                json=_sample_a(),
                headers={IDEMPOTENCY_KEY_HEADER: key},
            )
            assert response.status_code == 422, repr(key)
            error = _error(response)
            assert error["code"] == "VALIDATION_ERROR", repr(key)
            details = _header_details(error)
            assert len(details) == 1, repr(key)
            assert details[0]["type"] == "value_error", repr(key)
            if len(key) > 3:
                assert key not in response.text

    with pytest.raises(ValidationFailedError) as excinfo:
        parse_idempotency_key("含非ASCII键")
    assert excinfo.value.status_code == 422
    assert excinfo.value.details == [
        {
            "loc": ["header", IDEMPOTENCY_KEY_HEADER],
            "msg": (
                f"{IDEMPOTENCY_KEY_HEADER} 必须为 1–128 个 ASCII 字母、数字、"
                "点、下划线或连字符"
            ),
            "type": "value_error",
        }
    ]
    assert _snapshot(tmp_path) == before


async def test_submit_reuses_preflight_and_does_not_consume_key_on_rejection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "results"
    root.mkdir()
    before = _snapshot(tmp_path)
    key = "research-key-1"
    secret_path = str(tmp_path / "private" / "market-root")
    invalid_payload = _sample_a(lookback_bars=20)

    async with _lifecycle_client(
        tmp_path,
        monkeypatch,
        tasks_enabled=False,
        result_root=root,
    ) as client:
        validate_response = await client.post(VALIDATE_URL, json=invalid_payload)
        submit_response = await client.post(
            SUBMIT_URL,
            json=invalid_payload,
            headers={IDEMPOTENCY_KEY_HEADER: key},
        )
        override_response = await client.post(
            SUBMIT_URL,
            json=_sample_a(market_root=secret_path),
            headers={IDEMPOTENCY_KEY_HEADER: key},
        )
        malformed_response = await client.post(
            SUBMIT_URL,
            content='{"strategy_id": "dual-ma-long",',
            headers={
                "Content-Type": "application/json",
                IDEMPOTENCY_KEY_HEADER: key,
            },
        )
        retry_response = await client.post(
            SUBMIT_URL,
            json=_sample_a(),
            headers={IDEMPOTENCY_KEY_HEADER: key},
        )

    assert validate_response.status_code == 422
    assert submit_response.status_code == 422
    submit_error = _error(submit_response)
    assert submit_error["code"] == "VALIDATION_ERROR"
    assert submit_error["details"] == _error(validate_response)["details"]

    assert override_response.status_code == 422
    override_error = _error(override_response)
    assert override_error["code"] == "VALIDATION_ERROR"
    assert "market_root" in json.dumps(override_error, ensure_ascii=False)
    assert secret_path not in override_response.text

    assert malformed_response.status_code == 422
    assert _error(malformed_response)["details"][0]["type"] == "json_invalid"

    assert retry_response.status_code == 503
    assert _error(retry_response)["code"] == BACKTEST_TASKS_DISABLED
    assert _header_details(_error(retry_response)) == []
    assert _snapshot(tmp_path) == before


async def test_seven_read_only_queries_work_with_task_writes_disabled(
    published_result: tuple[Path, Path, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output_root, _directory, run_id = published_result
    before = _snapshot(output_root)

    async with _lifecycle_client(
        tmp_path,
        monkeypatch,
        tasks_enabled=None,
        result_root=output_root,
    ) as client:
        submit_response = await client.post(
            SUBMIT_URL,
            json=_sample_a(),
            headers={IDEMPOTENCY_KEY_HEADER: "readonly-probe"},
        )
        list_response = await client.get("/api/v1/backtests")
        detail_response = await client.get(f"/api/v1/backtests/{run_id}")
        daily_response = await client.get(f"/api/v1/backtests/{run_id}/daily")
        positions_response = await client.get(
            f"/api/v1/backtests/{run_id}/positions"
        )
        executions_response = await client.get(
            f"/api/v1/backtests/{run_id}/executions"
        )
        trades_response = await client.get(f"/api/v1/backtests/{run_id}/trades")
        compare_response = await client.get(
            "/api/v1/backtests/compare",
            params={"base_run_id": run_id, "candidate_run_id": run_id},
        )

    assert submit_response.status_code == 503
    assert _error(submit_response)["code"] == BACKTEST_TASKS_DISABLED

    for response in (
        list_response,
        detail_response,
        daily_response,
        positions_response,
        executions_response,
        trades_response,
        compare_response,
    ):
        assert response.status_code == 200, response.text

    assert list_response.json()["total"] == 1
    assert list_response.json()["items"][0]["run_id"] == run_id
    assert detail_response.json()["run_id"] == run_id
    assert compare_response.json()["base"]["run_id"] == run_id
    assert compare_response.json()["candidate"]["run_id"] == run_id
    assert _snapshot(output_root) == before
    assert not any(
        path.name.startswith(".") for path in output_root.iterdir()
    )


def test_openapi_exposes_backtest_tasks_submit_path() -> None:
    paths = create_app().openapi()["paths"]

    assert SUBMIT_URL in paths
    operation = paths[SUBMIT_URL]["post"]
    schema = operation["requestBody"]["content"]["application/json"]["schema"]
    assert schema["properties"].keys() >= {
        "strategy_id",
        "strategy_version",
        "strategy_parameters",
        "instrument_key",
        "start_date",
        "end_date",
        "initial_capital",
        "lookback_bars",
        "risk_free_rate_annual",
        "min_trade_unit",
        "slippage",
        "fee_per_unit",
    }
    header_parameters = [
        parameter
        for parameter in operation.get("parameters", [])
        if parameter.get("in") == "header"
        and parameter.get("name") == IDEMPOTENCY_KEY_HEADER
    ]
    assert len(header_parameters) == 1
    assert header_parameters[0]["required"] is True
