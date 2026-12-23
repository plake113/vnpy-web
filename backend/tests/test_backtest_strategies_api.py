"""离线策略目录 HTTP API 契约测试（issue #116，BT03）。

通过真实应用生命周期与进程内 HTTP 客户端验证：

- ``GET /api/v1/backtest-strategies`` 返回已登记日线策略，沿用统一 ``Page`` 分页，
  按策略标识与版本升序稳定排列；响应包含标识、版本、用途、适用周期、静态窗口下限、
  参数声明（类型、必填性、上下界与说明）和关联约束代码及说明；
- 双均线与冒烟策略的用途差异清晰可见，参数声明不暴露实例工厂、约束校验回调、
  最小窗口计算回调或本机路径；
- 请求不依赖数据库、行情库、结果根或写入开关，查询前后不产生任何文件；
- 非法分页参数返回统一错误结构与字段位置提示；非日线策略不进入列表，十进制参数
  上下界以规范十进制字符串返回，越界页返回空页。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from decimal import Decimal
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.deps import get_db, get_market_store
from app.domain.enums import Interval
from app.domain.strategy_registry import (
    StrategyConstraint,
    StrategyDescriptor,
    StrategyParameterSpec,
    StrategyParameterType,
    StrategyRegistry,
)
from app.main import create_app, lifespan
from app.services.backtest.strategy_discovery import list_backtest_strategies


@asynccontextmanager
async def _lifecycle_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[AsyncClient]:
    """启动真实应用生命周期，并把数据库 / 行情库依赖替换为一访问就失败。"""
    monkeypatch.chdir(tmp_path)
    application = create_app()

    async def _forbidden_db() -> AsyncIterator[None]:
        raise AssertionError("策略目录查询不应访问数据库")
        yield  # pragma: no cover

    def _forbidden_market_store() -> object:
        raise AssertionError("策略目录查询不应访问行情库")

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


async def test_backtest_strategies_lists_registered_daily_strategies_offline(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = _snapshot(tmp_path)

    async with _lifecycle_client(tmp_path, monkeypatch) as client:
        response = await client.get("/api/v1/backtest-strategies")

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"items", "total", "page", "page_size", "pages"}
    assert body["total"] == 2
    assert body["page"] == 1
    assert body["page_size"] == 20
    assert body["pages"] == 1
    items = body["items"]
    assert [item["strategy_id"] for item in items] == ["dual-ma-long", "smoke-long"]
    assert [item["strategy_version"] for item in items] == ["1", "1"]

    dual_ma, smoke = items
    assert dual_ma["interval"] == "d"
    assert dual_ma["minimum_lookback_bars"] == 3
    assert "双均线" in dual_ma["purpose"]
    assert "链路验证" not in dual_ma["purpose"]
    assert dual_ma["constraints"] == [
        {
            "code": "fast_lt_slow",
            "parameters": ["fast_period", "slow_period"],
            "description": "fast_period 必须严格小于 slow_period",
        }
    ]
    assert dual_ma["parameters"] == [
        {
            "name": "fast_period",
            "value_type": "integer",
            "required": True,
            "description": "快线简单移动平均周期",
            "minimum": 1,
            "maximum": None,
        },
        {
            "name": "slow_period",
            "value_type": "integer",
            "required": True,
            "description": "慢线简单移动平均周期",
            "minimum": 2,
            "maximum": None,
        },
    ]

    assert smoke["interval"] == "d"
    assert smoke["minimum_lookback_bars"] == 1
    assert "链路验证" in smoke["purpose"]
    assert smoke["parameters"] == []
    assert smoke["constraints"] == []

    text = response.text
    for forbidden in (
        "_factory",
        "check",
        "minimum_lookback_bars_resolver",
        "callable",
        "function",
        str(tmp_path),
        "/workspace",
        "D:/",
    ):
        assert forbidden not in text
    assert _snapshot(tmp_path) == before


async def test_backtest_strategies_supports_stable_pagination(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _lifecycle_client(tmp_path, monkeypatch) as client:
        first = await client.get(
            "/api/v1/backtest-strategies", params={"page": 1, "page_size": 1}
        )
        second = await client.get(
            "/api/v1/backtest-strategies", params={"page": 2, "page_size": 1}
        )
        beyond = await client.get(
            "/api/v1/backtest-strategies", params={"page": 3, "page_size": 1}
        )
        repeated = await client.get(
            "/api/v1/backtest-strategies", params={"page": 1, "page_size": 1}
        )

    assert first.status_code == second.status_code == beyond.status_code == 200
    assert first.json()["items"] == repeated.json()["items"]
    assert first.json()["pages"] == 2
    assert first.json()["total"] == 2
    assert [item["strategy_id"] for item in first.json()["items"]] == ["dual-ma-long"]
    assert [item["strategy_id"] for item in second.json()["items"]] == ["smoke-long"]
    assert second.json()["pages"] == 2
    assert beyond.json()["items"] == []
    assert beyond.json()["total"] == 2
    assert beyond.json()["page"] == 3


@pytest.mark.parametrize(
    ("params", "field"),
    [
        ({"page": 0}, "page"),
        ({"page": -1}, "page"),
        ({"page": "abc"}, "page"),
        ({"page_size": 0}, "page_size"),
        ({"page_size": 101}, "page_size"),
        ({"page_size": "abc"}, "page_size"),
    ],
)
async def test_backtest_strategies_rejects_invalid_pagination_with_field_details(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    params: dict[str, object],
    field: str,
) -> None:
    async with _lifecycle_client(tmp_path, monkeypatch) as client:
        response = await client.get("/api/v1/backtest-strategies", params=params)

    assert response.status_code == 422
    body = response.json()
    assert body["error"]["code"] == "VALIDATION_ERROR"
    assert body["request_id"]
    locations = [detail["loc"] for detail in body["error"]["details"]]
    assert any(location[-1] == field and "query" in location for location in locations)


def test_list_backtest_strategies_filters_non_daily_sorts_and_serializes_decimal_bounds() -> None:
    def _always_true(parameters: object) -> bool:
        return True

    def _resolver(parameters: object) -> int:
        return 99

    registry = StrategyRegistry()
    registry.register(
        StrategyDescriptor(
            strategy_id="zeta-daily",
            version="1",
            purpose="较晚标识",
            interval=Interval.DAILY,
            minimum_lookback_bars=3,
        )
    )
    registry.register(
        StrategyDescriptor(
            strategy_id="minute-only",
            version="1",
            purpose="非日线策略不应返回",
            interval=Interval.MINUTE,
            minimum_lookback_bars=1,
        )
    )
    registry.register(
        StrategyDescriptor(
            strategy_id="alpha-daily",
            version="10",
            purpose="较新版本",
            interval=Interval.DAILY,
            minimum_lookback_bars=5,
            parameters=(
                StrategyParameterSpec(
                    name="threshold",
                    value_type=StrategyParameterType.DECIMAL,
                    required=False,
                    description="阈值",
                    minimum=Decimal("0.000"),
                    maximum=Decimal("0.0500"),
                ),
                StrategyParameterSpec(
                    name="offset",
                    value_type=StrategyParameterType.INTEGER,
                    required=True,
                    description="偏移",
                    minimum=2,
                    maximum=8,
                ),
            ),
            constraints=(
                StrategyConstraint(
                    code="offset_within_threshold",
                    parameters=("offset", "threshold"),
                    description="偏移与阈值需同时满足",
                    check=_always_true,
                ),
            ),
            minimum_lookback_bars_resolver=_resolver,
        )
    )
    registry.register(
        StrategyDescriptor(
            strategy_id="alpha-daily",
            version="2",
            purpose="较旧版本",
            interval=Interval.DAILY,
            minimum_lookback_bars=3,
        )
    )

    page = list_backtest_strategies(registry=registry, page=1, page_size=10)

    assert page.total == 3
    assert page.pages == 1
    assert [item.strategy_id for item in page.items] == [
        "alpha-daily",
        "alpha-daily",
        "zeta-daily",
    ]
    assert [item.strategy_version for item in page.items] == ["10", "2", "1"]

    first = page.items[0]
    assert first.minimum_lookback_bars == 5
    threshold, offset = first.parameters
    assert threshold.minimum == "0"
    assert threshold.maximum == "0.05"
    assert offset.minimum == 2
    assert offset.maximum == 8
    assert first.constraints[0].code == "offset_within_threshold"
    assert first.constraints[0].parameters == ["offset", "threshold"]

    second_page = list_backtest_strategies(registry=registry, page=2, page_size=2)
    assert second_page.total == 3
    assert second_page.pages == 2
    assert [item.strategy_id for item in second_page.items] == ["zeta-daily"]


def test_openapi_exposes_backtest_strategies_path() -> None:
    paths = create_app().openapi()["paths"]

    assert "/api/v1/backtest-strategies" in paths
    assert "get" in paths["/api/v1/backtest-strategies"]
