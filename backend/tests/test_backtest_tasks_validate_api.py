"""回测任务配置预检 HTTP API 契约测试（issue #117，BT04）。

通过真实应用生命周期与进程内 HTTP 客户端验证：

- ``POST /api/v1/backtest-tasks/validate`` 离线返回规范化请求与参数相关的最小
  滚动观察窗口：双均线 5/20 与 10/20 均要求 21 根；
- 窗口过短、快慢周期相等与未知策略版本返回统一 ``422`` 错误结构与字段位置；
- 无参数策略必须显式传入空对象 ``{}``，省略 ``strategy_parameters`` 被拒绝；
- 预检不访问数据库、行情库或结果根，不读取候选价格、不验证批次、不写任务、
  不占名额；响应明确说明合约元数据、交易日历、数据完整性与批次归属仍需在
  运行时核对；
- 规范化请求统一十进制规范字符串与策略参数名排序，保留显式 / 省略
  ``price_tick`` 的区别，省略可选来源字段时不额外输出空键；
- 基础非法输入（重复 JSON 键、布尔冒充整数、未知字段、非法 MIC、反向日期、
  双来源）返回字段级反馈且不回显提交的路径值。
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
from app.main import create_app, lifespan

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
) -> AsyncIterator[AsyncClient]:
    """启动真实应用生命周期，并把数据库 / 行情库依赖替换为一访问就失败。"""
    monkeypatch.chdir(tmp_path)
    application = create_app()

    async def _forbidden_db() -> AsyncIterator[None]:
        raise AssertionError("配置预检不应访问数据库")
        yield  # pragma: no cover

    def _forbidden_market_store() -> object:
        raise AssertionError("配置预检不应访问行情库")

    application.dependency_overrides[get_db] = _forbidden_db
    application.dependency_overrides[get_market_store] = _forbidden_market_store

    async with lifespan(application):
        transport = ASGITransport(app=application)
        async with AsyncClient(
            transport=transport,
            base_url="http://testserver",
        ) as client:
            yield client


def _snapshot(root: Path) -> list[tuple[str, bytes]]:
    return sorted(
        (str(path.relative_to(root)), path.read_bytes())
        for path in root.rglob("*")
        if path.is_file()
    )


def _locations(body: dict[str, Any]) -> list[list[object]]:
    details = body["error"]["details"]
    assert isinstance(details, list)
    return [detail["loc"] for detail in details]


def _has_field(body: dict[str, Any], field: str) -> bool:
    return any(location and location[-1] == field for location in _locations(body))


@pytest.mark.parametrize("fast_period", [5, 10])
async def test_validate_returns_normalized_request_and_required_lookback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fast_period: int,
) -> None:
    before = _snapshot(tmp_path)
    payload = _sample_a(
        strategy_parameters={"slow_period": 20, "fast_period": fast_period},
        initial_capital="100000.00",
        risk_free_rate_annual="0.000",
        price_tick="0.0100",
        slippage="0.000",
        fee_per_unit="0.000",
    )

    async with _lifecycle_client(tmp_path, monkeypatch) as client:
        response = await client.post(VALIDATE_URL, json=payload)

    assert response.status_code == 200
    body = response.json()
    assert body["required_lookback_bars"] == 21
    assert body["normalized_request"] == {
        "strategy_id": "dual-ma-long",
        "strategy_version": "1",
        "strategy_parameters": {"fast_period": fast_period, "slow_period": 20},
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
    assert list(body["normalized_request"]["strategy_parameters"]) == [
        "fast_period",
        "slow_period",
    ]
    assert body["runtime_checks_required"] == [
        "contract_metadata",
        "trading_calendar",
        "market_data_integrity",
        "batch_attribution",
    ]
    assert "运行时核对" in body["notice"]
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize(
    ("overrides", "field", "message_part"),
    [
        ({"lookback_bars": 20}, "lookback_bars", "21"),
        (
            {"strategy_parameters": {"fast_period": 20, "slow_period": 20}},
            "strategy_parameters",
            "fast_lt_slow",
        ),
        ({"strategy_version": "9"}, "strategy_version", "未知策略版本"),
    ],
)
async def test_validate_rejects_invalid_window_constraints_and_version(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    overrides: dict[str, Any],
    field: str,
    message_part: str,
) -> None:
    before = _snapshot(tmp_path)

    async with _lifecycle_client(tmp_path, monkeypatch) as client:
        response = await client.post(VALIDATE_URL, json=_sample_a(**overrides))

    assert response.status_code == 422
    body = response.json()
    assert body["error"]["code"] == "VALIDATION_ERROR"
    assert body["request_id"]
    assert _has_field(body, field)
    assert message_part in json.dumps(body["error"], ensure_ascii=False)
    assert _snapshot(tmp_path) == before


async def test_validate_requires_explicit_empty_strategy_parameters(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base = _sample_a(
        strategy_id="smoke-long",
        strategy_version="1",
        strategy_parameters={},
        lookback_bars=5,
    )
    omitted = {key: value for key, value in base.items() if key != "strategy_parameters"}

    async with _lifecycle_client(tmp_path, monkeypatch) as client:
        missing_response = await client.post(VALIDATE_URL, json=omitted)
        empty_response = await client.post(VALIDATE_URL, json=base)

    assert missing_response.status_code == 422
    missing_body = missing_response.json()
    assert missing_body["error"]["code"] == "VALIDATION_ERROR"
    assert _has_field(missing_body, "strategy_parameters")
    assert missing_body["error"]["details"] == [
        {
            "loc": ["body", "strategy_parameters"],
            "msg": "缺少必填字段",
            "type": "missing",
        }
    ]

    assert empty_response.status_code == 200
    empty_body = empty_response.json()
    assert empty_body["normalized_request"]["strategy_parameters"] == {}
    assert empty_body["normalized_request"]["strategy_id"] == "smoke-long"
    assert empty_body["required_lookback_bars"] == 1


async def test_validate_preserves_omitted_price_tick_mode_and_optional_sources(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = _sample_a()
    payload.pop("price_tick")

    async with _lifecycle_client(tmp_path, monkeypatch) as client:
        omitted = await client.post(VALIDATE_URL, json=payload)
        explicit = await client.post(VALIDATE_URL, json=_sample_a())
        sourced = await client.post(
            VALIDATE_URL,
            json=_sample_a(source_run_id="run-previous"),
        )

    assert omitted.status_code == 200
    omitted_request = omitted.json()["normalized_request"]
    assert "price_tick" in omitted_request
    assert omitted_request["price_tick"] is None
    assert "source_task_id" not in omitted_request
    assert "source_run_id" not in omitted_request

    assert explicit.status_code == 200
    assert explicit.json()["normalized_request"]["price_tick"] == "0.01"

    assert sourced.status_code == 200
    assert sourced.json()["normalized_request"]["source_run_id"] == "run-previous"
    assert "source_task_id" not in sourced.json()["normalized_request"]


async def test_validate_rejects_basic_invalid_inputs_with_field_locations(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret_path = tmp_path / "private" / "market-root"
    cases: list[tuple[dict[str, Any], str]] = [
        ({"lookback_bars": True}, "lookback_bars"),
        ({"initial_capital": "NaN"}, "initial_capital"),
        ({"initial_capital": "1e999999999"}, "initial_capital"),
        ({"instrument_key": "600000.SHF"}, "instrument_key"),
        ({"start_date": "2024-01-24", "end_date": "2024-01-01"}, "end_date"),
        ({"market_root": str(secret_path)}, "market_root"),
        ({"code": "raise RuntimeError()"}, "code"),
        (
            {"source_task_id": "task-a", "source_run_id": "run-b"},
            "source_run_id",
        ),
        ({"strategy_parameters": {"fast_period": "5", "slow_period": 20}}, "fast_period"),
    ]

    async with _lifecycle_client(tmp_path, monkeypatch) as client:
        responses: list[tuple[dict[str, Any], str, Any]] = []
        for overrides, field in cases:
            response = await client.post(VALIDATE_URL, json=_sample_a(**overrides))
            responses.append((overrides, field, response))
        duplicate_response = await client.post(
            VALIDATE_URL,
            content=(
                '{"strategy_id": "dual-ma-long", '
                '"strategy_id": "smoke-long", '
                '"strategy_version": "1"}'
            ),
            headers={"Content-Type": "application/json"},
        )

    for _overrides, field, response in responses:
        assert response.status_code == 422, field
        body = response.json()
        assert body["error"]["code"] == "VALIDATION_ERROR"
        assert _has_field(body, field), field
        assert str(secret_path) not in response.text
        assert "raise RuntimeError()" not in response.text

    assert duplicate_response.status_code == 422
    duplicate_body = duplicate_response.json()
    assert duplicate_body["error"]["code"] == "VALIDATION_ERROR"
    assert duplicate_body["error"]["details"][0]["type"] == "duplicate_key"
    assert duplicate_body["error"]["details"][0]["loc"] == ["body", "strategy_id"]


def test_openapi_exposes_backtest_tasks_validate_path() -> None:
    paths = create_app().openapi()["paths"]

    assert VALIDATE_URL in paths
    operation = paths[VALIDATE_URL]["post"]
    assert operation["requestBody"]["content"]["application/json"]["schema"][
        "properties"
    ].keys() >= {
        "strategy_id",
        "strategy_version",
        "strategy_parameters",
        "instrument_key",
        "lookback_bars",
    }
