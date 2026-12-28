"""行情 API（``/api/v1/market``）集成测试。

数据来自 ``tmp_path`` 里的微型 Parquet 行情库（``market_root``，见 ``conftest``），
不依赖 ``D:/data/market``，也不依赖 PostgreSQL——行情读取与主数据表已经完全解耦。

覆盖：

- K 线区间查询与分页（``Page<BarRead>``），``[start, end)`` 右开，UTC 序列化；
- 时间参数校验：naive 时间 / start > end / 合约键格式 / 不支持的周期；
- 空区间返回空页（不是 404）；
- 概览：月份级 ``bars`` + 单独一条 ``daily``。
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.crud.instruments import catalog_metadata
from app.models.market_data import InstrumentRecord
from tests.market_seed import minute_row, write_daily, write_minute_month, write_month_meta


def moment(day: int = 2, minute: int = 31) -> datetime:
    """naive UTC 收盘时刻（测试夹具直接按新口径造数）。"""
    return datetime(2024, 1, day, 1, minute)


def parse_ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def seed_market(market_root: Path, *, count: int = 3) -> None:
    """写一个月的分钟线（3 根）+ 一条日线 + 对应 ``_meta``。"""
    rows = [minute_row("XSHG", "600000", moment(minute=31 + i), 10.0 + i) for i in range(count)]
    write_minute_month(market_root, "2024-01", rows)
    write_daily(
        market_root,
        [
            (
                "XSHG",
                "600000",
                datetime(2024, 1, 2, 7, 0),
                10.0,
                10.1,
                9.9,
                10.05,
                30,
                300.0,
                3,
            )
        ],
    )
    write_month_meta(
        market_root,
        "2024-01",
        rows=len(rows),
        first_ts=rows[0][2],
        last_ts=rows[-1][2],
    )


async def test_directory_without_metadata(
    client: AsyncClient, market_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed_market(market_root)

    async def unavailable(session: AsyncSession) -> None:
        raise ConnectionError("private database details")

    monkeypatch.setattr("app.services.trading.queries.catalog_metadata", unavailable)
    response = await client.get("/api/v1/market/instruments", params={"code": "600000.XSHG"})
    assert response.status_code == 200
    body = response.json()
    assert not body["metadata_available"]
    assert body["items"][0]["name"] is None
    assert len(body["items"][0]["coverage"]) == 2
    assert "private" not in response.text


async def test_directory_missing_partition(client: AsyncClient, market_root: Path) -> None:
    seed_market(market_root)
    url = "/api/v1/market/instruments"
    assert (await client.get(url, params={"code": "00000.XSHG"})).json()["total"] == 0
    write_month_meta(market_root, "2024-02", rows=1, first_ts=moment(), last_ts=moment())
    response = await client.get(url)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "MARKET_CATALOG_UNAVAILABLE"
    assert str(market_root) not in response.text


async def test_instrument_directory(
    client: AsyncClient,
    market_root: Path,
    db_session: AsyncSession,
) -> None:
    seed_market(market_root)
    write_minute_month(
        market_root,
        "2024-02",
        [minute_row(mic, "600000", datetime(2024, 2, 1, 1, 31), 10.0) for mic in ("XSHE", "XSHG")],
    )
    for symbol in ("600000", "999999"):
        db_session.add(
            InstrumentRecord(
                symbol=symbol,
                mic="XSHG",
                asset_class="EQUITY",
                instrument_type="COMMON_STOCK",
                name="测试甲",
                source="sample",
                lot_size=100,
            )
        )
    await db_session.commit()
    before = {p: p.read_bytes() for p in market_root.rglob("*") if p.is_file()}
    url = "/api/v1/market/instruments"
    first = (await client.get(url, params={"page_size": 1})).json()
    assert first["scope"] == "published_ts_major" and first["metadata_available"]
    assert first["total"] == first["pages"] == 2
    unknown = first["items"][0]
    assert unknown["instrument_key"] == "600000.XSHE"
    assert unknown["name"] is unknown["lot_size"] is unknown["tick_size"] is None
    assert (await client.get(url, params={"code": "600000.XSHE"})).json()["items"] == [unknown]
    second = (await client.get(url, params={"page_size": 1, "page": 2})).json()["items"]
    params = dict(code="600", name="甲", market="XSHG", product="COMMON_STOCK", interval="d")
    assert (await client.get(url, params=params)).json()["items"] == second
    assert second[0]["lot_size"] == 100
    assert {c["interval"]: c["rows"] for c in second[0]["coverage"]} == {"1m": 4, "d": 1}
    assert (await client.get(url, params={"interval": "1h"})).status_code == 422
    assert set(await catalog_metadata(db_session)) == {("XSHG", "600000"), ("XSHG", "999999")}
    assert {p: p.read_bytes() for p in market_root.rglob("*") if p.is_file()} == before
    write_minute_month(
        market_root, "2024-03", [minute_row("XSHG", "600001", datetime(2024, 3, 1, 1, 31), 10.0)]
    )
    assert (await client.get(url)).json()["total"] == 3


def bars_params(**overrides: str) -> dict[str, str]:
    params = {
        "instrument_key": "600000.XSHG",
        "interval": "1m",
        "start": "2024-01-02T00:00:00Z",
        "end": "2024-01-03T00:00:00Z",
    }
    params.update(overrides)
    return params


async def test_list_bars_with_pagination(
    client: AsyncClient,
    market_root: Path,
) -> None:
    seed_market(market_root)

    response = await client.get(
        "/api/v1/market/bars",
        params={**bars_params(), "page": 1, "page_size": 2},
    )

    assert response.status_code == 200
    body = response.json()
    assert (body["total"], body["page"], body["page_size"], body["pages"]) == (3, 1, 2, 2)
    assert [item["close_price"] for item in body["items"]] == [10.0, 11.0]
    first = body["items"][0]
    assert first["instrument_key"] == "600000.XSHG"
    assert first["symbol"] == "600000"
    assert first["exchange"] == "XSHG"
    assert first["interval"] == "1m"
    assert parse_ts(first["datetime"]) == datetime(2024, 1, 2, 1, 31, tzinfo=UTC)
    # 行情库里没有来源与持仓量，契约里也不再出现这两个字段
    assert "gateway_name" not in first
    assert "open_interest" not in first


async def test_list_bars_second_page(
    client: AsyncClient,
    market_root: Path,
) -> None:
    seed_market(market_root)

    response = await client.get(
        "/api/v1/market/bars",
        params={**bars_params(), "page": 2, "page_size": 2},
    )

    body = response.json()
    assert [item["close_price"] for item in body["items"]] == [12.0]
    assert body["pages"] == 2


async def test_list_bars_end_is_exclusive(
    client: AsyncClient,
    market_root: Path,
) -> None:
    """``end`` 与最后一根的时间相同：那一根不算（右开区间）。"""
    seed_market(market_root)

    response = await client.get(
        "/api/v1/market/bars",
        params=bars_params(end="2024-01-02T01:33:00Z"),
    )

    body = response.json()
    assert body["total"] == 2
    assert [item["close_price"] for item in body["items"]] == [10.0, 11.0]


async def test_list_bars_empty_range(
    client: AsyncClient,
    market_root: Path,
) -> None:
    """空区间返回空页，而不是 404：行情库里没有数据不等于请求非法。"""
    seed_market(market_root)

    response = await client.get(
        "/api/v1/market/bars",
        params=bars_params(start="2024-02-01T00:00:00Z", end="2024-02-02T00:00:00Z"),
    )

    assert response.status_code == 200
    body = response.json()
    assert body["items"] == []
    assert body["total"] == 0
    assert body["pages"] == 0


async def test_list_bars_rejects_invalid_instrument_key(client: AsyncClient) -> None:
    """键格式不合法（缺交易所后缀）在服务层就是 400，不会落到 500。"""
    response = await client.get(
        "/api/v1/market/bars",
        params=bars_params(instrument_key="600000"),
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "INVALID_INSTRUMENT_KEY"


async def test_list_bars_rejects_naive_datetime(client: AsyncClient) -> None:
    response = await client.get(
        "/api/v1/market/bars",
        params=bars_params(start="2024-01-02T00:00:00"),
    )

    assert response.status_code == 400
    body = response.json()
    assert body["error"]["code"] == "INVALID_DATETIME"
    assert body["request_id"]


async def test_list_bars_rejects_reversed_range(client: AsyncClient) -> None:
    response = await client.get(
        "/api/v1/market/bars",
        params=bars_params(
            start="2024-01-03T00:00:00Z",
            end="2024-01-02T00:00:00Z",
        ),
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "INVALID_TIME_RANGE"


async def test_list_bars_rejects_interval_without_layout(client: AsyncClient) -> None:
    """小时线没有对应布局：明确 400，而不是静默返回空页。"""
    response = await client.get("/api/v1/market/bars", params=bars_params(interval="1h"))

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "INVALID_INTERVAL"


@pytest.mark.parametrize(
    "params",
    [
        {"instrument_key": "600000.XSHG", "interval": "bad", "start": "x", "end": "y"},
        {"instrument_key": "600000.XSHG", "interval": "1m"},
    ],
)
async def test_list_bars_validates_query_params(
    client: AsyncClient,
    params: dict[str, str],
) -> None:
    response = await client.get("/api/v1/market/bars", params=params)

    assert response.status_code == 422


async def test_market_overview(client: AsyncClient, market_root: Path) -> None:
    seed_market(market_root)

    response = await client.get("/api/v1/market/overview")

    assert response.status_code == 200
    body = response.json()
    assert "ticks" not in body

    month = body["bars"][0]
    assert month["month"] == "2024-01"
    assert month["rows"] == 3
    assert parse_ts(month["first_ts"]) == datetime(2024, 1, 2, 1, 31, tzinfo=UTC)
    assert parse_ts(month["last_ts"]) == datetime(2024, 1, 2, 1, 33, tzinfo=UTC)

    daily = body["daily"]
    assert daily["month"] == "d"
    assert daily["rows"] == 1
    assert parse_ts(daily["first_ts"]) == datetime(2024, 1, 2, 7, 0, tzinfo=UTC)


async def test_market_overview_without_daily(client: AsyncClient) -> None:
    """没有日线文件时 ``daily`` 是 null，不是空对象。"""
    response = await client.get("/api/v1/market/overview")

    assert response.status_code == 200
    body = response.json()
    assert body == {"bars": [], "daily": None}
