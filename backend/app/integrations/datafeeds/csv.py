"""CSV 数据源：从本地文件导入 K 线 / Tick。

定位：**零依赖的参照实现**与**离线种子数据入口**。真实行情源（TuShare / XT）
需要凭证与网络，CSV 让整条「查询 → 清洗 → 入库 → 查询」管道在没有外部账号时也能验证，
同时作为其他适配器的行为基准。

与 vnpy 数据源包（如 ``vnpy_tushare``）的差异：

- 不打印中文提示、不返回空列表掩盖错误：文件缺失 / 列名不对 / 时间无法解析一律抛
  :class:`~app.integrations.datafeeds.errors.DataFeedConfigError`；
- **时间语义显式声明**：CSV 的 K 线 ``datetime`` 就是该 bar 的**收盘时刻**，
  不做加减周期的换算。日线请写完整的收盘时刻（例如 ``15:00:00``），不要只写日期，
  否则 ``00:00`` 会被当作调用方声明的零点收盘时刻；
- 时区由构造参数决定（默认取 ``Settings.datafeed_timezone``）：列里带时区就用列里的，不带按参数补；
- 一次读完整文件再过滤：CLI 导入的场景下单文件规模可控；
  超大文件应改成分片读取，留待真正需要时再做。

约定的列（表头，大小写敏感）：

- K 线必填：``datetime``、``symbol``、``exchange``、``open``、``high``、``low``、``close``；
- K 线选填：``volume``、``turnover``、``open_interest``、``interval``、``gateway_name``；
  请求没带周期时必须有 ``interval`` 列；
- Tick 必填：``datetime``、``symbol``、``exchange``、``last_price``；
- Tick 选填：其余 ``TickData`` 字段（``bid_price_1`` 等），缺省为 0。
"""

from __future__ import annotations

import asyncio
import csv
import logging
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from app.core.config import get_settings
from app.domain.enums import Exchange, Interval
from app.domain.market import (
    AdjustmentEvidenceType,
    AdjustmentMode,
    BarData,
    BarHistoryEvidence,
    HistoryRequest,
    TickData,
)
from app.integrations.datafeed import BarHistoryResult, DataFeed
from app.integrations.datafeeds.common import (
    as_float,
    dedupe_bars,
    dedupe_ticks,
    ensure_aware,
    parse_datetime,
)
from app.integrations.datafeeds.errors import DataFeedConfigError

__all__ = ["CsvDataFeed"]

logger = logging.getLogger(__name__)

#: Tick 的可选数值列（缺省为 0）。
_TICK_FLOAT_FIELDS = (
    "last_volume",
    "limit_up",
    "limit_down",
    "open_price",
    "high_price",
    "low_price",
    "pre_close",
    "volume",
    "turnover",
    "open_interest",
    "bid_price_1",
    "bid_price_2",
    "bid_price_3",
    "bid_price_4",
    "bid_price_5",
    "ask_price_1",
    "ask_price_2",
    "ask_price_3",
    "ask_price_4",
    "ask_price_5",
    "bid_volume_1",
    "bid_volume_2",
    "bid_volume_3",
    "bid_volume_4",
    "bid_volume_5",
    "ask_volume_1",
    "ask_volume_2",
    "ask_volume_3",
    "ask_volume_4",
    "ask_volume_5",
)


class CsvDataFeed(DataFeed):
    """本地 CSV 的 K 线 / Tick 数据源。"""

    datafeed_name = "CSV"

    #: K 线必填列；查询前校验，避免逐行报错。
    bar_columns: tuple[str, ...] = (
        "datetime",
        "symbol",
        "exchange",
        "open",
        "high",
        "low",
        "close",
    )
    #: Tick 必填列。
    tick_columns: tuple[str, ...] = (
        "datetime",
        "symbol",
        "exchange",
        "last_price",
    )

    def __init__(
        self,
        path: str | Path,
        *,
        timezone: str | None = None,
        source_label: str,
        no_adjustment_declaration: str,
    ) -> None:
        """绑定文件路径、时区与操作者提供的无复权声明。

        ``source_label`` 与 ``no_adjustment_declaration`` 必须由操作者显式给出，
        两者均无默认值；声明只能是精确的 ``"none"``（不复权）。

        :param timezone: 时间列时区；为空时读 ``Settings.datafeed_timezone``
        """
        if not isinstance(source_label, str) or not source_label.strip():
            raise DataFeedConfigError("CSV 导入必须显式提供非空的来源标签（source_label）")
        if not isinstance(no_adjustment_declaration, str) or not (
            no_adjustment_declaration.strip().lower() == "none"
        ):
            raise DataFeedConfigError(
                "CSV 导入必须显式声明不复权（no_adjustment_declaration='none'）；"
                f"实际为 {no_adjustment_declaration!r}"
            )
        self._path = Path(path)
        self._tz = ZoneInfo(timezone or get_settings().datafeed_timezone)
        self._source_label = source_label.strip()
        self._no_adjustment_declaration = "none"
        self._headers: list[str] | None = None

    # ------------------------------------------------------------------ 生命周期

    async def init(self) -> None:
        """校验文件存在并读取表头。

        :raises DataFeedConfigError: 文件不存在、为空或没有表头
        """
        if not self._path.is_file():
            raise DataFeedConfigError(f"CSV 文件不存在：{self._path}")

        self._headers = await asyncio.to_thread(self._read_headers)

    async def close(self) -> None:
        """无状态，无需释放资源。"""
        return None

    # ------------------------------------------------------------------ 查询

    async def query_bar_history(self, request: HistoryRequest) -> BarHistoryResult:
        """读取 K 线行并返回目标合约在请求区间内的结构化批次（升序、去重）。"""
        self._require_columns(self.bar_columns)

        rows = await asyncio.to_thread(self._read_rows)
        bars: list[BarData] = []

        for row in rows:
            if not self._matches(row, request):
                continue

            bar = self._to_bar(row, request)
            if bar is None:
                continue

            bars.append(bar)

        evidence = BarHistoryEvidence(
            source=self.datafeed_name,
            source_label=self._source_label,
            adjustment_mode=AdjustmentMode.NONE,
            evidence_type=AdjustmentEvidenceType.OPERATOR_ASSERTION,
            parameters={
                "declaration": self._no_adjustment_declaration,
            },
        )
        return BarHistoryResult(
            bars=tuple(dedupe_bars(bars)), input_rows=len(bars), evidence=evidence
        )

    async def query_tick_history(self, request: HistoryRequest) -> list[TickData]:
        """读取 Tick 行并返回目标合约在请求区间内的数据（升序、去重）。"""
        self._require_columns(self.tick_columns)

        rows = await asyncio.to_thread(self._read_rows)
        ticks: list[TickData] = []

        for row in rows:
            if not self._matches(row, request):
                continue

            tick = self._to_tick(row)
            if tick is None:
                continue

            ticks.append(tick)

        return dedupe_ticks(ticks)

    # ------------------------------------------------------------------ 行解析

    def _to_bar(self, row: dict[str, str], request: HistoryRequest) -> BarData | None:
        """把一行 CSV 转成 ``BarData``；缺价格的行返回 ``None``（与「丢弃空 open」一致）。"""
        if not row.get("open", "").strip():
            return None

        interval = self._resolve_interval(row, request)

        return BarData(
            gateway_name=row.get("gateway_name", "").strip() or self.datafeed_name,
            symbol=row["symbol"].strip(),
            exchange=self._parse_exchange(row["exchange"]),
            datetime=self._parse_time(row["datetime"]),
            interval=interval,
            volume=as_float(row.get("volume")),
            turnover=as_float(row.get("turnover")),
            open_interest=as_float(row.get("open_interest")),
            open_price=as_float(row["open"]),
            high_price=as_float(row["high"]),
            low_price=as_float(row["low"]),
            close_price=as_float(row["close"]),
        )

    def _to_tick(self, row: dict[str, str]) -> TickData | None:
        """把一行 CSV 转成 ``TickData``；缺最新价的行返回 ``None``。"""
        if not row.get("last_price", "").strip():
            return None

        values: dict[str, Any] = {
            field: as_float(row.get(field)) for field in _TICK_FLOAT_FIELDS
        }

        return TickData(
            gateway_name=row.get("gateway_name", "").strip() or self.datafeed_name,
            symbol=row["symbol"].strip(),
            exchange=self._parse_exchange(row["exchange"]),
            datetime=self._parse_time(row["datetime"]),
            last_price=as_float(row["last_price"]),
            **values,
        )

    def _matches(self, row: dict[str, str], request: HistoryRequest) -> bool:
        """按合约与闭区间 ``[start, end]`` 过滤；区间边界缺失视为不限。"""
        if row.get("symbol", "").strip() != request.symbol:
            return False

        if self._parse_exchange(row["exchange"]) is not request.exchange:
            return False

        moment = self._parse_time(row["datetime"])
        start = ensure_aware(request.start, self._tz)
        if moment < start:
            return False

        return request.end is None or moment <= ensure_aware(request.end, self._tz)

    def _parse_time(self, text: str) -> datetime:
        return ensure_aware(parse_datetime(text), self._tz)

    @staticmethod
    def _parse_exchange(text: str) -> Exchange:
        try:
            return Exchange(text.strip().upper())
        except ValueError as exc:
            raise DataFeedConfigError(f"未知交易所：{text!r}") from exc

    def _resolve_interval(self, row: dict[str, str], request: HistoryRequest) -> Interval:
        """优先用行内 ``interval`` 列，其次用请求的周期。"""
        raw = row.get("interval", "").strip()
        if raw:
            try:
                return Interval(raw)
            except ValueError as exc:
                raise DataFeedConfigError(f"未知 K 线周期：{raw!r}") from exc

        if request.interval is None or request.interval is Interval.TICK:
            raise DataFeedConfigError("CSV 缺少 interval 列，且请求未指定 K 线周期")

        return request.interval

    # ------------------------------------------------------------------ 文件读取

    def _read_headers(self) -> list[str]:
        with self._path.open(encoding="utf-8-sig", newline="") as handle:
            reader = csv.reader(handle)
            try:
                return [cell.strip() for cell in next(reader)]
            except StopIteration:
                raise DataFeedConfigError(f"CSV 文件为空：{self._path}") from None

    def _read_rows(self) -> list[dict[str, str]]:
        """读全部数据行，并把多余的 ``None``（短行）归一成空串。"""
        with self._path.open(encoding="utf-8-sig", newline="") as handle:
            return [
                {key: (value or "") for key, value in row.items()}
                for row in csv.DictReader(handle)
            ]

    def _require_columns(self, required: tuple[str, ...]) -> None:
        if self._headers is None:
            raise DataFeedConfigError("CSV 数据源未初始化，请先调用 init()")

        missing = [name for name in required if name not in self._headers]
        if missing:
            raise DataFeedConfigError(
                f"CSV 缺少必需列：{missing}；文件表头：{self._headers}"
            )
