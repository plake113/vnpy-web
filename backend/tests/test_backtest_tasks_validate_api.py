"""回测任务配置预检 HTTP API 契约测试（issue #117、#118，BT04、BT05）。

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
- 非法输入逐项返回 ``422`` 与字段位置：缺项、重复 JSON 键（根与嵌套）、未知及
  服务端覆盖字段（路径 / 数据库 / 代码 / 撮合 / 风险覆盖项且不回显提交值）、
  布尔冒充整数、非有限或非法十进制（含 JSON ``NaN`` / ``Infinity`` 常量）、
  非法 MIC 键、非法或反向日期、交易规格边界与策略参数约束；
- 显式 ``price_tick`` 与省略保持可区分，与元数据的冲突留给实际执行。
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

REQUIRED_FIELD_NAMES = (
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
)

DECIMAL_FIELD_NAMES = (
    "initial_capital",
    "risk_free_rate_annual",
    "price_tick",
    "slippage",
    "fee_per_unit",
)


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


def _detail_at(body: dict[str, Any], loc: list[object]) -> dict[str, Any]:
    for detail in body["error"]["details"]:
        if detail["loc"] == loc:
            return detail
    raise AssertionError(f"missing detail at {loc!r}: {body['error']['details']!r}")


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


async def test_validate_reports_missing_required_fields_with_field_locations(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = _snapshot(tmp_path)

    async with _lifecycle_client(tmp_path, monkeypatch) as client:
        for field in REQUIRED_FIELD_NAMES:
            payload = _sample_a()
            payload.pop(field)
            response = await client.post(VALIDATE_URL, json=payload)
            assert response.status_code == 422, field
            body = response.json()
            assert body["error"]["code"] == "VALIDATION_ERROR"
            assert body["error"]["details"] == [
                {
                    "loc": ["body", field],
                    "msg": "缺少必填字段",
                    "type": "missing",
                }
            ], field
        all_missing = await client.post(VALIDATE_URL, json={})

    assert all_missing.status_code == 422
    body = all_missing.json()
    assert "normalized_request" not in body
    missing_fields = [
        detail["loc"][-1]
        for detail in body["error"]["details"]
        if detail["type"] == "missing"
    ]
    assert missing_fields == list(REQUIRED_FIELD_NAMES)
    assert _snapshot(tmp_path) == before


async def test_validate_reports_duplicate_json_keys_at_root_and_nested_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = _snapshot(tmp_path)
    base_text = json.dumps(_sample_a(), separators=(",", ":"))
    root_duplicate = base_text.replace(
        '"strategy_id":"dual-ma-long"',
        '"strategy_id":"dual-ma-long","strategy_id":"smoke-long"',
        1,
    )
    assert root_duplicate != base_text
    nested_needle = '"strategy_parameters":{"fast_period":5,"slow_period":20}'
    assert nested_needle in base_text
    nested_duplicate = base_text.replace(
        nested_needle,
        '"strategy_parameters":'
        '{"fast_period":5,"fast_period":6,"slow_period":20}',
        1,
    )

    async with _lifecycle_client(tmp_path, monkeypatch) as client:
        root_response = await client.post(
            VALIDATE_URL,
            content=root_duplicate,
            headers={"Content-Type": "application/json"},
        )
        nested_response = await client.post(
            VALIDATE_URL,
            content=nested_duplicate,
            headers={"Content-Type": "application/json"},
        )

    assert root_response.status_code == 422
    assert root_response.json()["error"]["details"] == [
        {
            "loc": ["body", "strategy_id"],
            "msg": "JSON 对象包含重复键",
            "type": "duplicate_key",
        }
    ]
    assert nested_response.status_code == 422
    assert nested_response.json()["error"]["details"] == [
        {
            "loc": ["body", "strategy_parameters", "fast_period"],
            "msg": "JSON 对象包含重复键",
            "type": "duplicate_key",
        }
    ]
    assert _snapshot(tmp_path) == before


async def test_validate_rejects_override_fields_without_echoing_values(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = _snapshot(tmp_path)
    secret_path = str(tmp_path / "private" / "market-root")
    secret_dsn = "postgresql://researcher:top-secret@db.internal:5432/vnpy"
    secret_code = 'raise RuntimeError("should-not-execute")'
    overrides: dict[str, object] = {
        "market_root": secret_path,
        "result_root": f"{secret_path}/results",
        "backtest_result_root": f"{secret_path}/backtest-results",
        "database_url": secret_dsn,
        "db_url": "sqlite:////private/state.db",
        "code": secret_code,
        "strategy_code": "def evil(): pass",
        "matching_mode": "BAR",
        "match_mode": "instant",
        "risk_fraction": "0.99",
        "risk_ratio": "2.0",
        "max_position_pct": "1.0",
        "risk_limit": "unlimited",
    }

    async with _lifecycle_client(tmp_path, monkeypatch) as client:
        response = await client.post(VALIDATE_URL, json=_sample_a(**overrides))

    assert response.status_code == 422
    body = response.json()
    assert body["error"]["code"] == "VALIDATION_ERROR"
    expected_locations = {("body", field) for field in overrides}
    locations = {tuple(location) for location in _locations(body)}
    assert expected_locations <= locations
    for field in overrides:
        detail = _detail_at(body, ["body", field])
        assert detail["type"] == "extra_forbidden"
        assert detail["msg"] == "不允许的字段"
    assert "normalized_request" not in body
    assert all(set(detail) == {"loc", "msg", "type"} for detail in body["error"]["details"])
    for submitted in (
        secret_path,
        secret_dsn,
        secret_code,
        "def evil(): pass",
        "unlimited",
    ):
        assert submitted not in response.text
    assert _snapshot(tmp_path) == before


async def test_validate_rejects_boolean_and_non_integer_values_for_integer_fields(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = _snapshot(tmp_path)
    cases: list[tuple[dict[str, Any], list[object]]] = []
    for field in ("lookback_bars", "min_trade_unit"):
        for bad_value in (True, False, "21", 21.0, 21.5, None):
            cases.append(({field: bad_value}, ["body", field]))
    for param in ("fast_period", "slow_period"):
        for bad_value in (True, False, "5", 5.0, None):
            parameters = {"fast_period": 5, "slow_period": 20, param: bad_value}
            cases.append(
                (
                    {"strategy_parameters": parameters},
                    ["body", "strategy_parameters", param],
                )
            )

    async with _lifecycle_client(tmp_path, monkeypatch) as client:
        for overrides, expected_loc in cases:
            response = await client.post(VALIDATE_URL, json=_sample_a(**overrides))
            assert response.status_code == 422, overrides
            body = response.json()
            assert body["error"]["code"] == "VALIDATION_ERROR"
            detail = _detail_at(body, expected_loc)
            assert detail["type"] == "int_type", overrides
    assert _snapshot(tmp_path) == before


async def test_validate_rejects_malformed_and_non_finite_decimal_strings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = _snapshot(tmp_path)
    exhaustive_bad_strings = [
        "",
        " ",
        " 1",
        "1 ",
        "\t1",
        "1\n",
        "NaN",
        "nan",
        "NAN",
        "+Infinity",
        "-Infinity",
        "Infinity",
        "inf",
        "-inf",
        "1e999999999",
        "1e-999999999",
        "1,000",
        "0x10",
        "1.2.3",
        ".",
        "+",
        "-",
        "1e",
        "1e+",
        "1_000",
        "١٢",
        "1 0",
    ]
    representative_bad_strings = [
        "",
        "NaN",
        "Infinity",
        "-Infinity",
        "1e999999999",
        " 0",
        "0x1",
        "1,0",
    ]

    async with _lifecycle_client(tmp_path, monkeypatch) as client:
        for field in DECIMAL_FIELD_NAMES:
            bad_strings = (
                exhaustive_bad_strings
                if field == "initial_capital"
                else representative_bad_strings
            )
            for bad_value in bad_strings:
                response = await client.post(
                    VALIDATE_URL,
                    json=_sample_a(**{field: bad_value}),
                )
                assert response.status_code == 422, (field, bad_value)
                body = response.json()
                assert body["error"]["code"] == "VALIDATION_ERROR"
                detail = _detail_at(body, ["body", field])
                assert detail["type"] == "decimal_string", (field, bad_value)
            for bad_type in (0, True, None, [], {}, ["0"]):
                response = await client.post(
                    VALIDATE_URL,
                    json=_sample_a(**{field: bad_type}),
                )
                assert response.status_code == 422, (field, bad_type)
                detail = _detail_at(response.json(), ["body", field])
                assert detail["type"] == "string_type", (field, bad_type)

        sample = _sample_a()
        base_text = json.dumps(sample, separators=(",", ":"))
        for field in DECIMAL_FIELD_NAMES:
            needle = f'"{field}":"{sample[field]}"'
            assert needle in base_text
            for token in ("NaN", "Infinity", "-Infinity"):
                raw = base_text.replace(needle, f'"{field}":{token}', 1)
                response = await client.post(
                    VALIDATE_URL,
                    content=raw,
                    headers={"Content-Type": "application/json"},
                )
                assert response.status_code == 422, (field, token)
                body = response.json()
                assert body["error"]["code"] == "VALIDATION_ERROR"
                detail = _detail_at(body, ["body", field])
                assert detail["type"] == "string_type", (field, token)
                assert "json_invalid" not in response.text
                assert token not in response.text
    assert _snapshot(tmp_path) == before


async def test_validate_rejects_illegal_instrument_keys_with_field_location(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = _snapshot(tmp_path)
    illegal_keys: list[object] = [
        "600000.SHF",
        "600000.SSE",
        "600000.xshg",
        "600000",
        ".XSHG",
        "600000.",
        "600000.UNKNOWN",
        "600000.XSHG.extra",
        "",
        " ",
        " 600000.XSHG",
        "600000.XSHG ",
        "600000 .XSHG",
        "600000\t.XSHG",
        600000,
        True,
        None,
        ["600000.XSHG"],
        {"symbol": "600000"},
    ]
    valid_keys = [
        "600000.XSHG",
        "600000.XSHE",
        "rb2410.XSGE",
        "430047.BJSE",
        "Au99.99.SGEX",
    ]

    async with _lifecycle_client(tmp_path, monkeypatch) as client:
        for bad_key in illegal_keys:
            response = await client.post(
                VALIDATE_URL,
                json=_sample_a(instrument_key=bad_key),
            )
            assert response.status_code == 422, bad_key
            body = response.json()
            assert body["error"]["code"] == "VALIDATION_ERROR"
            detail = _detail_at(body, ["body", "instrument_key"])
            assert detail["type"] in {"value_error", "string_type"}, bad_key
        for valid_key in valid_keys:
            response = await client.post(
                VALIDATE_URL,
                json=_sample_a(instrument_key=valid_key),
            )
            assert response.status_code == 200, valid_key
            assert response.json()["normalized_request"]["instrument_key"] == valid_key
    assert _snapshot(tmp_path) == before


async def test_validate_rejects_invalid_and_reversed_dates_with_field_location(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = _snapshot(tmp_path)
    invalid_start_values: list[object] = [
        "2024-02-30",
        "2024-13-01",
        "2024-00-10",
        "2024-1-01",
        "2024/01/01",
        "20240101",
        "2024-01-01T00:00:00",
        " 2024-01-01",
        "2024-01-01 ",
        "abcd-ef-gh",
        "",
        None,
        20240101,
        True,
        ["2024-01-01"],
    ]

    async with _lifecycle_client(tmp_path, monkeypatch) as client:
        reversed_response = await client.post(
            VALIDATE_URL,
            json=_sample_a(start_date="2024-01-24", end_date="2024-01-01"),
        )
        same_day_response = await client.post(
            VALIDATE_URL,
            json=_sample_a(start_date="2024-01-24", end_date="2024-01-24"),
        )
        both_invalid = await client.post(
            VALIDATE_URL,
            json=_sample_a(start_date="2024-13-01", end_date="2024-02-30"),
        )
        for bad_start in invalid_start_values:
            response = await client.post(
                VALIDATE_URL,
                json=_sample_a(start_date=bad_start, end_date="2024-12-31"),
            )
            assert response.status_code == 422, bad_start
            body = response.json()
            assert body["error"]["code"] == "VALIDATION_ERROR"
            assert _detail_at(body, ["body", "start_date"])["type"] == "date_string"
        for bad_end in ("2024-02-30", "2024-12-32", "2024/12/31", "", None, 12):
            response = await client.post(
                VALIDATE_URL,
                json=_sample_a(start_date="2024-01-01", end_date=bad_end),
            )
            assert response.status_code == 422, bad_end
            body = response.json()
            assert body["error"]["code"] == "VALIDATION_ERROR"
            assert _detail_at(body, ["body", "end_date"])["type"] == "date_string"

    assert reversed_response.status_code == 422
    reversed_body = reversed_response.json()
    assert _detail_at(reversed_body, ["body", "end_date"])["type"] == "date_order"
    assert same_day_response.status_code == 200
    assert both_invalid.status_code == 422
    both_locations = {tuple(location) for location in _locations(both_invalid.json())}
    assert {("body", "start_date"), ("body", "end_date")} <= both_locations
    assert _snapshot(tmp_path) == before


async def test_validate_enforces_trading_spec_and_strategy_parameter_boundaries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = _snapshot(tmp_path)
    cases: list[tuple[dict[str, Any], list[object], str]] = [
        ({"initial_capital": "0"}, ["body", "initial_capital"], "value_error"),
        ({"initial_capital": "-0.01"}, ["body", "initial_capital"], "value_error"),
        ({"initial_capital": "-0"}, ["body", "initial_capital"], "value_error"),
        (
            {"risk_free_rate_annual": "-0.0001"},
            ["body", "risk_free_rate_annual"],
            "value_error",
        ),
        ({"slippage": "-0.0001"}, ["body", "slippage"], "value_error"),
        ({"fee_per_unit": "-0.0001"}, ["body", "fee_per_unit"], "value_error"),
        ({"min_trade_unit": 0}, ["body", "min_trade_unit"], "value_error"),
        ({"min_trade_unit": -100}, ["body", "min_trade_unit"], "value_error"),
        ({"price_tick": "0"}, ["body", "price_tick"], "value_error"),
        ({"price_tick": "-0.01"}, ["body", "price_tick"], "value_error"),
        ({"lookback_bars": 0}, ["body", "lookback_bars"], "value_error"),
        ({"lookback_bars": -1}, ["body", "lookback_bars"], "value_error"),
        ({"lookback_bars": 20}, ["body", "lookback_bars"], "value_error"),
        (
            {"strategy_parameters": {"fast_period": 0, "slow_period": 20}},
            ["body", "strategy_parameters", "fast_period"],
            "value_error",
        ),
        (
            {"strategy_parameters": {"fast_period": -1, "slow_period": 20}},
            ["body", "strategy_parameters", "fast_period"],
            "value_error",
        ),
        (
            {"strategy_parameters": {"fast_period": 5, "slow_period": 1}},
            ["body", "strategy_parameters", "slow_period"],
            "value_error",
        ),
        (
            {"strategy_parameters": {"fast_period": 20, "slow_period": 20}},
            ["body", "strategy_parameters"],
            "value_error",
        ),
        (
            {"strategy_parameters": {"fast_period": 30, "slow_period": 20}},
            ["body", "strategy_parameters"],
            "value_error",
        ),
        (
            {"strategy_parameters": {"slow_period": 20}},
            ["body", "strategy_parameters", "fast_period"],
            "missing",
        ),
        (
            {"strategy_parameters": {"fast_period": 5}},
            ["body", "strategy_parameters", "slow_period"],
            "missing",
        ),
        (
            {"strategy_parameters": {"fast_period": 5, "slow_period": 20, "extra": 1}},
            ["body", "strategy_parameters", "extra"],
            "extra_forbidden",
        ),
        (
            {"strategy_parameters": ["fast_period"]},
            ["body", "strategy_parameters"],
            "dict_type",
        ),
        ({"strategy_id": "unknown-strategy"}, ["body", "strategy_id"], "value_error"),
        ({"strategy_id": 1}, ["body", "strategy_id"], "string_type"),
        ({"strategy_id": ""}, ["body", "strategy_id"], "string_type"),
        ({"strategy_version": "9"}, ["body", "strategy_version"], "value_error"),
        ({"strategy_version": 1}, ["body", "strategy_version"], "string_type"),
        ({"strategy_version": " "}, ["body", "strategy_version"], "string_type"),
        ({"source_task_id": ""}, ["body", "source_task_id"], "string_type"),
        ({"source_task_id": 7}, ["body", "source_task_id"], "string_type"),
        ({"source_run_id": ""}, ["body", "source_run_id"], "string_type"),
        ({"source_run_id": ["run"]}, ["body", "source_run_id"], "string_type"),
        (
            {"source_task_id": "task-a", "source_run_id": "run-b"},
            ["body", "source_run_id"],
            "value_error",
        ),
    ]
    boundary_payload = _sample_a(
        strategy_parameters={"fast_period": 1, "slow_period": 2},
        initial_capital="0.000001",
        lookback_bars=3,
        risk_free_rate_annual="0",
        min_trade_unit=1,
        price_tick="0.000001",
        slippage="0",
        fee_per_unit="0",
    )

    async with _lifecycle_client(tmp_path, monkeypatch) as client:
        for overrides, expected_loc, expected_type in cases:
            response = await client.post(VALIDATE_URL, json=_sample_a(**overrides))
            assert response.status_code == 422, overrides
            body = response.json()
            assert body["error"]["code"] == "VALIDATION_ERROR"
            detail = _detail_at(body, expected_loc)
            assert detail["type"] == expected_type, overrides
        boundary_response = await client.post(VALIDATE_URL, json=boundary_payload)

    assert boundary_response.status_code == 200
    assert boundary_response.json()["required_lookback_bars"] == 3
    assert _snapshot(tmp_path) == before


async def test_validate_keeps_explicit_price_tick_distinct_and_defers_metadata_conflict(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = _snapshot(tmp_path)
    omitted_payload = _sample_a()
    omitted_payload.pop("price_tick")

    async with _lifecycle_client(tmp_path, monkeypatch) as client:
        explicit_response = await client.post(
            VALIDATE_URL,
            json=_sample_a(price_tick="9.99"),
        )
        normalized_response = await client.post(
            VALIDATE_URL,
            json=_sample_a(price_tick="0.0100"),
        )
        omitted_response = await client.post(VALIDATE_URL, json=omitted_payload)
        explicit_null_response = await client.post(
            VALIDATE_URL,
            json=_sample_a(price_tick=None),
        )

    assert explicit_response.status_code == 200
    assert explicit_response.json()["normalized_request"]["price_tick"] == "9.99"
    assert normalized_response.status_code == 200
    assert normalized_response.json()["normalized_request"]["price_tick"] == "0.01"
    assert omitted_response.status_code == 200
    omitted_request = omitted_response.json()["normalized_request"]
    assert "price_tick" in omitted_request
    assert omitted_request["price_tick"] is None
    assert explicit_null_response.status_code == 422
    assert _detail_at(
        explicit_null_response.json(),
        ["body", "price_tick"],
    )["type"] == "string_type"
    assert _snapshot(tmp_path) == before


async def test_validate_aggregates_multiple_field_errors_without_leaking_or_writing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = _snapshot(tmp_path)
    secret_path = str(tmp_path / "secret-state")
    payload = _sample_a(
        initial_capital="NaN",
        lookback_bars=True,
        min_trade_unit=0,
        price_tick="0",
        instrument_key="600000.SHF",
        start_date="2024-01-24",
        end_date="2024-01-01",
        strategy_parameters={"fast_period": 20, "slow_period": 20},
        database_url=f"postgresql://user:pass@host/{secret_path}",
        code="raise RuntimeError()",
    )
    payload.pop("fee_per_unit")

    async with _lifecycle_client(tmp_path, monkeypatch) as client:
        response = await client.post(VALIDATE_URL, json=payload)

    assert response.status_code == 422
    body = response.json()
    assert body["error"]["code"] == "VALIDATION_ERROR"
    expected_locations = {
        ("body", "initial_capital"),
        ("body", "lookback_bars"),
        ("body", "min_trade_unit"),
        ("body", "price_tick"),
        ("body", "instrument_key"),
        ("body", "end_date"),
        ("body", "strategy_parameters"),
        ("body", "database_url"),
        ("body", "code"),
        ("body", "fee_per_unit"),
    }
    locations = {tuple(location) for location in _locations(body)}
    assert expected_locations <= locations
    assert all(set(detail) == {"loc", "msg", "type"} for detail in body["error"]["details"])
    assert "normalized_request" not in body
    assert secret_path not in response.text
    assert "raise RuntimeError()" not in response.text
    assert _snapshot(tmp_path) == before


async def test_validate_rejects_malformed_json_and_non_object_bodies(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = _snapshot(tmp_path)
    cases: list[tuple[bytes, str]] = [
        (b"", "json_invalid"),
        (b"{", "json_invalid"),
        (b'{"strategy_id":}', "json_invalid"),
        (b'{"strategy_id": "dual-ma-long",}', "json_invalid"),
        (b"\xff\xfe", "json_invalid"),
        (b"[]", "object_type"),
        (b"null", "object_type"),
        (b"true", "object_type"),
        (b"1", "object_type"),
        (b'"text"', "object_type"),
        (b"NaN", "object_type"),
        (b"Infinity", "object_type"),
    ]

    async with _lifecycle_client(tmp_path, monkeypatch) as client:
        for raw_body, expected_type in cases:
            response = await client.post(
                VALIDATE_URL,
                content=raw_body,
                headers={"Content-Type": "application/json"},
            )
            assert response.status_code == 422, raw_body
            body = response.json()
            assert body["error"]["code"] == "VALIDATION_ERROR"
            assert body["error"]["details"] == [
                {
                    "loc": ["body"],
                    "msg": body["error"]["details"][0]["msg"],
                    "type": expected_type,
                }
            ], raw_body
    assert _snapshot(tmp_path) == before
