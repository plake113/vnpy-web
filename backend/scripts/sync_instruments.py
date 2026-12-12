"""从公开数据源补全 ``instruments`` 的简称与上市日。

只做一件事：给**已登记的在市标的**填 ``name`` / ``list_date``。不动 ``asset_class``、
``tick_size``，也不碰行情数据（1m 全历史在 Parquet）——元数据与事实表分离，
所以随时可重跑、可重入。

数据源（全部是官网公开接口，无需 token）：

======================  ==========================================  ==========================
源                      URL                                          覆盖 / 能拿到
======================  ==========================================  ==========================
上交所 A 股             ``query.sse.com.cn`` 的 ``commonQuery.do``    主板 + 科创板，含上市日
深交所 A 股             ``szse.cn`` 的 ``ShowReport`` ``1105``→A股   主板 + 创业板，含上市日
中证指数                ``csindex.com.cn`` ``query-index-item``       上证 / 中证系列，含发布日期
深交所基金              ``szse.cn`` ``CATALOGID=1105``                场内基金，含上市日
上交所基金              ``sse.com.cn`` ``ssesuggestfunddata.js``      场内基金，**只有名字**
======================  ==========================================  ==========================

**没有覆盖的**：北交所（``bse.cn`` 只有行情接口，拿不到上市日）、深证系列指数
（``399xxx``，不在中证接口里）。这两类要靠 TuShare 的 ``stock_basic`` /
``index_basic``，但免费档是 **1 次/小时**，得分开跑。

接口字段属于交易所前端的「事实标准」而非契约，改版会失效；失效时脚本报错退出，
不会静默写脏数据。

用法::

    cd backend

    python scripts/sync_instruments.py --source stocks --dry-run   # 先看覆盖率
    python scripts/sync_instruments.py --source stocks
    python scripts/sync_instruments.py --source indices
    python scripts/sync_instruments.py --source funds
    python scripts/sync_instruments.py --source all
"""

from __future__ import annotations

import argparse
import asyncio
import re
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

import httpx

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import get_settings  # noqa: E402

__all__ = ["Record", "fetch_stocks", "fetch_indices", "fetch_funds", "main"]

# ------------------------------------------------------------------ 上交所 / 深交所 A 股
SSE_URL = "http://query.sse.com.cn/sseQuery/commonQuery.do"
SSE_HEADERS = {"User-Agent": "Mozilla/5.0", "Referer": "http://www.sse.com.cn/"}
SSE_STOCK_TYPES = ("1", "8")  # 1 = 主板 A 股，8 = 科创板

SZSE_URL = "http://www.szse.cn/api/report/ShowReport/data"
SZSE_HEADERS = {"User-Agent": "Mozilla/5.0", "Referer": "http://www.szse.cn/"}
SZSE_STOCK_CATALOG = "1110"
SZSE_FUND_CATALOG = "1105"

# ------------------------------------------------------------------ 基金 / 指数
SSE_FUND_JS = "http://www.sse.com.cn/js/common/ssesuggestfunddata.js"
CSI_URL = "https://www.csindex.com.cn/csindex-home/index-list/query-index-item"
CSI_HEADERS = {"User-Agent": "Mozilla/5.0", "Referer": "https://www.csindex.com.cn/"}
CSI_BODY = {
    "sorter": {"sortField": "null", "sortOrder": None},
    "pager": {"pageNum": 1, "pageSize": 4000},
    "indexFilter": {
        "ifCustomized": None,
        "ifTracked": None,
        "ifWeightCapped": None,
        "indexCompliance": None,
        "hotSpot": None,
        "indexClassify": None,
        "currency": None,
        "region": None,
        "indexSeries": None,
    },
}

#: 交易所把简称包在 ``<a ...><u>平安银行</u></a>`` 里。
_NAME_IN_ANCHOR = re.compile(r"<u>(.*?)</u>", re.S)
#: 上交所 suggest 文件是 ``val:"501001",val2:"财通精选混合LOF"``。
_SSE_FUND_PAIR = re.compile(r'val:"(\d{6})",val2:"([^"]+)"')


@dataclass(frozen=True, slots=True)
class Record:
    """一条待写入的标的元数据。

    不带 ``mic``：中证指数接口不区分交易所，而 ``(symbol, asset_class)`` 在 A 股里
    已经能唯一定位（``000001`` 的股票在深市、指数在沪市，靠 ``asset_class`` 分开）。
    """

    symbol: str
    asset_class: str
    name: str
    list_date: date | None


def _clean_name(raw: str) -> str:
    """去掉 HTML 包裹与多余空白（深交所的「万  科Ａ」会带双空格）。"""
    match = _NAME_IN_ANCHOR.search(raw)
    text = match.group(1) if match else raw
    return re.sub(r"\s+", " ", text).strip()


def _parse_date(raw: str | None) -> date | None:
    """``19991110`` / ``1991-04-03`` / ``-`` 三种形态。"""
    if not raw or raw.strip() in {"-", ""}:
        return None
    text = raw.strip()
    for fmt in ("%Y%m%d", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


# ------------------------------------------------------------------ 各数据源


async def fetch_stocks(client: httpx.AsyncClient) -> list[Record]:
    """沪深 A 股：主板 + 创业板 + 科创板。"""
    records: list[Record] = []

    for stock_type in SSE_STOCK_TYPES:
        response = await client.get(
            SSE_URL,
            params={
                "sqlId": "COMMON_SSE_CP_GPJCTPZ_GPLB_GP_L",
                "type": "inParams",
                "STOCK_TYPE": stock_type,
                "COMPANY_STATUS": "2,4,5,7,8",
                "pageHelp.pageSize": "10000",
                "pageHelp.pageNo": "1",
            },
            headers=SSE_HEADERS,
        )
        response.raise_for_status()
        rows = response.json().get("result") or []
        if not rows:
            raise SystemExit(f"上交所 STOCK_TYPE={stock_type} 返回空结果，接口可能已改版")
        for row in rows:
            symbol = (row.get("A_STOCK_CODE") or "").strip()
            name = _clean_name(row.get("SEC_NAME_CN") or row.get("COMPANY_ABBR") or "")
            if symbol and name:
                records.append(Record(symbol, "EQUITY", name, _parse_date(row.get("LIST_DATE"))))

    page, pages = 1, 1
    while page <= pages:
        response = await client.get(
            SZSE_URL,
            params={
                "SHOWTYPE": "JSON",
                "CATALOGID": SZSE_STOCK_CATALOG,
                "TABKEY": "tab1",
                "PAGENO": str(page),
                "random": "0.5",
            },
            headers=SZSE_HEADERS,
        )
        response.raise_for_status()
        payload = response.json()
        if not payload:
            raise SystemExit("深交所 A 股返回空结构，接口可能已改版")
        block = payload[0]
        pages = int(block["metadata"]["pagecount"])
        rows = block.get("data") or []
        if not rows:
            break
        for row in rows:
            symbol = (row.get("agdm") or "").strip()
            name = _clean_name(row.get("agjc") or "")
            if symbol and name:
                records.append(Record(symbol, "EQUITY", name, _parse_date(row.get("agssrq"))))
        page += 1
        await asyncio.sleep(0.15)

    return records


async def fetch_indices(client: httpx.AsyncClient) -> list[Record]:
    """上证 / 中证系列指数（深证 399xxx 不在这里）。"""
    response = await client.post(CSI_URL, headers=CSI_HEADERS, json=CSI_BODY)
    response.raise_for_status()
    payload = response.json()
    rows = payload.get("data") or []
    if not rows:
        raise SystemExit("中证指数返回空结果，接口可能已改版")
    return [
        Record(row["indexCode"], "INDEX", row["indexName"], _parse_date(row.get("publishDate")))
        for row in rows
        if row.get("indexCode") and row.get("indexName")
    ]


async def fetch_funds(client: httpx.AsyncClient) -> list[Record]:
    """场内基金：深交所带上市日，上交所只有名字。"""
    records: list[Record] = []

    page, pages = 1, 1
    while page <= pages:
        response = await client.get(
            SZSE_URL,
            params={
                "SHOWTYPE": "JSON",
                "CATALOGID": SZSE_FUND_CATALOG,
                "TABKEY": "tab1",
                "PAGENO": str(page),
                "random": "0.5",
            },
            headers=SZSE_HEADERS,
        )
        response.raise_for_status()
        payload = response.json()
        if not payload:
            raise SystemExit("深交所基金返回空结构，接口可能已改版")
        block = payload[0]
        pages = int(block["metadata"]["pagecount"])
        rows = block.get("data") or []
        if not rows:
            break
        for row in rows:
            symbol = _clean_name(row.get("sys_key") or "")
            name = _clean_name(row.get("jjjcurl") or "")
            if symbol and name:
                records.append(Record(symbol, "FUND", name, _parse_date(row.get("ssrq"))))
        page += 1
        await asyncio.sleep(0.15)

    response = await client.get(SSE_FUND_JS, headers=SSE_HEADERS)
    response.raise_for_status()
    for symbol, name in _SSE_FUND_PAIR.findall(response.text):
        records.append(Record(symbol, "FUND", name, None))

    return records


SOURCES = {
    "stocks": fetch_stocks,
    "indices": fetch_indices,
    "funds": fetch_funds,
}

# ------------------------------------------------------------------ 写库


def _dsn(url: str) -> dict[str, object]:
    from sqlalchemy import make_url

    parsed = make_url(url)
    return {
        "host": parsed.host or "localhost",
        "port": parsed.port or 5432,
        "database": parsed.database,
        "user": parsed.username,
        "password": parsed.password,
    }


_UPDATE_SQL = """
UPDATE instruments
SET name = $1,
    list_date = COALESCE($2, list_date),
    updated_at = now()
WHERE symbol = $3 AND asset_class = $4 AND delist_date IS NULL
"""

_EXISTS_SQL = """
SELECT 1 FROM instruments
WHERE symbol = $1 AND asset_class = $2 AND delist_date IS NULL
"""


async def apply(records: list[Record], dsn: dict[str, object], *, dry_run: bool) -> None:
    import asyncpg

    conn = await asyncpg.connect(**dsn)  # type: ignore[arg-type]
    try:
        matched = 0
        unmatched: list[Record] = []
        async with conn.transaction():
            for record in records:
                if dry_run:
                    exists = await conn.fetchval(
                        _EXISTS_SQL, record.symbol, record.asset_class
                    )
                    if exists:
                        matched += 1
                    else:
                        unmatched.append(record)
                    continue

                status = await conn.execute(
                    _UPDATE_SQL,
                    record.name,
                    record.list_date,
                    record.symbol,
                    record.asset_class,
                )
                if status.endswith(" 0"):
                    unmatched.append(record)
                else:
                    matched += 1

        by_class = Counter(record.asset_class for record in records)
        print(f"抓取：{dict(by_class)}，共 {len(records):,} 条")
        print(f"{'可匹配' if dry_run else '已更新'}：{matched:,} 个标的")
        print(f"未匹配：{len(unmatched):,} 个（库里没有，或已标记退市）")
        if unmatched:
            print(f"  样例：{', '.join(r.symbol for r in unmatched[:15])}")
    finally:
        await conn.close()


async def run(args: argparse.Namespace) -> None:
    names = list(SOURCES) if args.source == "all" else [args.source]
    dsn = _dsn(get_settings().database_url)

    async with httpx.AsyncClient(
        timeout=60.0,
        follow_redirects=True,
        # 交易所的公开接口偶尔会掐连接；让 transport 层自己重试，别把翻页打断
        transport=httpx.AsyncHTTPTransport(retries=3),
    ) as client:
        for name in names:
            print(f"--- {name} ---")
            records = await SOURCES[name](client)
            await apply(records, dsn, dry_run=args.dry_run)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="从公开接口补全简称与上市日")
    parser.add_argument(
        "--source",
        default="all",
        choices=[*SOURCES, "all"],
        help="数据源：stocks / indices / funds / all",
    )
    parser.add_argument("--dry-run", action="store_true", help="只统计覆盖率，不写库")
    asyncio.run(run(parser.parse_args(argv)))
    return 0


if __name__ == "__main__":  # pragma: no cover - 入口
    raise SystemExit(main())
