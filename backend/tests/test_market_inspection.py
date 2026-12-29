"""隔离行情库的只读区间检查契约。"""

from datetime import datetime
from pathlib import Path

from httpx import AsyncClient

from tests.market_seed import minute_row, write_daily_attributed

URL = "/api/v1/market/inspection"
PARAMS = dict(
    instrument_key="600000.XSHG", interval="d", start_date="2024-01-01", end_date="2024-01-05"
)


def daily(symbol: str, day: int) -> tuple[object, ...]:
    return (*minute_row("XSHG", symbol, datetime(2024, 1, day, 7), 10)[:-1], 240)


async def test_daily_sessions_and_gaps(client: AsyncClient, market_root: Path) -> None:
    write_daily_attributed(
        market_root,
        [daily("000300", i) for i in (1, 2, 4, 5)] + [daily("600000", i) for i in (2, 5)],
    )
    response = await client.get(URL, params=PARAMS)
    assert response.status_code == 200
    result = response.json()
    assert [d["status"] for d in result["days"]] == [
        "uncovered",
        "complete",
        "closed",
        "missing",
        "complete",
    ]
    assert result["quality"] == "abnormal"
    assert result["backtest"] == "unavailable"
    assert result["evidence"] == "verified"
    assert result["batches"][0]["matched_rows"] == 2
    assert result["version"]


async def test_calendar_evidence(client: AsyncClient, market_root: Path) -> None:
    from datetime import timedelta

    from tests.market_seed import write_daily, write_minute_month

    write_daily(market_root, [daily("000300", 1), daily("000300", 2)])
    start = datetime(2024, 1, 1, 1, 31)
    rows = [
        minute_row("XSHG", "000300", start + timedelta(minutes=i + (90 if i >= 120 else 0)), 5)
        for i in range(240)
    ]
    rows += [minute_row("XSHG", "600000", r[2], 5) for r in rows if r[2] != start]
    write_minute_month(market_root, "2024-01", rows)
    write_minute_month(
        market_root, "2024-02", [minute_row("XSHG", "600000", datetime(2024, 2, 1, 7), 6)]
    )
    result = (
        await client.get(URL, params={**PARAMS, "interval": "1m", "end_date": "2024-02-01"})
    ).json()
    assert result["rows"] == 240 and len(result["days"]) == 32
    assert result["days"][0]["expected"] == 240
    assert result["days"][0]["status"] == "incomplete"
    assert result["days"][1]["expected"] is None
    assert result["days"][-1]["actual"] == 1
    assert result["backtest"] == "not_applicable"
    assert result["evidence"] == "unknown"


async def test_mixed_batches_and_maintenance(client: AsyncClient, market_root: Path) -> None:
    from app.domain.market import AdjustmentEvidenceType
    from app.services.market_ledger import MarketLedger
    from tests.market_seed import write_daily

    write_daily_attributed(
        market_root,
        [daily("600000", 2)],
        source="XT",
        parameters={"dividend_type": "none", "local": "secret-token"},
    )
    ledger = MarketLedger(market_root)
    a = ledger.iter_records()[0]
    write_daily_attributed(
        market_root,
        [daily("600000", 3)],
        source="CSV",
        source_label="D:/private.csv",
        evidence_type=AdjustmentEvidenceType.OPERATOR_ASSERTION,
    )
    b = ledger.iter_records()[-1]
    write_daily(
        market_root,
        [daily("000300", i) for i in range(1, 6)]
        + [
            (*daily("600000", 2), a.batch_id),
            (*daily("600000", 3), b.batch_id),
            daily("600000", 4),
        ],
    )
    index = next(market_root.rglob("index-*.jsonl"))
    index.write_bytes(index.read_bytes()[:-5])

    def snapshot() -> dict[Path, bytes]:
        return {p: p.read_bytes() for p in market_root.rglob("*") if p.is_file()}

    old = snapshot()
    response = await client.get(URL, params={**PARAMS, "end_date": "2024-01-04"})
    result = response.json()
    assert result["unverified_rows"] == 1 and result["evidence"] == "unknown"
    assert {b["evidence_type"] for b in result["batches"]} == {
        "provider_parameter",
        "operator_assertion",
    }
    assert result["backtest"] == "unavailable"
    history = await client.get("/api/v1/market/maintenance?page_size=1")
    assert history.status_code == 200 and history.json()["total"] == 2
    assert history.json()["items"][0]["batch_id"] == b.batch_id
    batch = history.json()["items"][0]
    assert batch["operation"] == "unknown"
    assert batch["actual_start"] == batch["actual_end"] == "2024-01-03T07:00:00Z"
    assert batch["written_rows"] == 1 and batch["matched_rows"] is None
    assert next(item for item in result["batches"] if item["batch_id"] == b.batch_id) == {
        **batch,
        "matched_rows": 1,
    }
    for token in ("secret-token", "private.csv", "parameters", "source_label", "tests.market_seed"):
        assert token not in response.text + history.text
    assert snapshot() == old
    write_daily(
        market_root, [daily("000300", i) for i in range(1, 6)] + [(*daily("600000", 2), b.batch_id)]
    )
    assert (await client.get(URL, params=PARAMS)).json()["evidence"] == "rejected"


async def test_unknown_calendar_and_invalid_data(client: AsyncClient, market_root: Path) -> None:
    from tests.market_seed import write_daily

    result = (await client.get(URL, params=PARAMS)).json()
    assert result["rows"] == 0 and result["days"][0]["status"] == "unknown"
    assert result["backtest"] == "unknown"
    assert (await client.get(URL, params={**PARAMS, "end_date": "2023-01-01"})).status_code == 422
    bad = list(daily("600000", 2))
    bad[4], bad[7], bad[2] = 1, -1, datetime(2024, 1, 2, 6)
    write_daily(market_root, [bad, bad])
    result = (await client.get(URL, params=PARAMS)).json()
    assert result["quality"] == "abnormal"
    assert len(result["days"][1]["problems"]) == 5
    assert result["version"]
    write_daily_attributed(
        market_root,
        [daily("000300", i) for i in (1, 2, 4, 5)] + [daily("600000", i) for i in (4, 5)],
    )
    passed = (await client.get(URL, params=PARAMS)).json()
    assert passed["quality"] == "passed" and passed["backtest"] == "available"
    assert result["version"] != passed["version"]
    assert (await client.get(URL, params={**PARAMS, "start_date": "2024-01-03"})).json()[
        "backtest"
    ] == "unavailable"


async def test_version_and_ledger_failure(client: AsyncClient, market_root: Path) -> None:
    from app.services.market_ledger import MarketLedger
    from tests.market_seed import write_daily

    write_daily_attributed(market_root, [daily(s, 1) for s in ("000300", "600000")])
    params = {**PARAMS, "end_date": "2024-01-01"}
    before = (await client.get(URL, params=params)).json()
    record = next(
        r
        for r in MarketLedger(market_root).iter_records()
        if r.instrument_key == PARAMS["instrument_key"]
    )
    changed = (
        *minute_row("XSHG", "600000", datetime(2024, 1, 1, 7), 11)[:-1],
        240,
        record.batch_id,
    )
    write_daily(market_root, [daily("000300", 1), changed])
    after = (await client.get(URL, params=params)).json()
    assert before["bars_checksum"] != after["bars_checksum"]
    assert before["version"] != after["version"]
    index = next(market_root.rglob("index-*.jsonl"))
    index.write_bytes(b"invalid\n")
    result = (await client.get(URL, params=params)).json()
    assert result["evidence"] == "error" and result["version"] is None
    assert result["quality"] == "unknown" and result["backtest"] == "unknown"
    assert result["days"][0]["status"] == "complete"
    assert index.read_bytes() == b"invalid\n"
