"""V2 纯内存回测核心的公开运行入口。

本模块是策略契约的第一个公开接缝：调用方提供初始本金、已收盘 OHLCVA bar 序列、
品种交易规格、``lookback_bars``、``Policy`` 与显式 ``Tradability``，同步按统一 K 线
时钟逐根推进。
当前切片建立只读 Observation、固定长度回看窗口与全历史 ATR14（每根观测只纳入可用
时间不晚于 ``as_of`` 的已收盘 bar，末尾为当根 bar，历史上限为 ``lookback_bars``；
``atr14`` 用该标的截至 ``as_of`` 的完整已收盘历史逐根递推计算，与 TA-Lib Wilder
ATR(14) 全历史口径逐根等价，预热不足或非有限值为空），支持多标的共用同一决策时钟与
晚上市标的；上一根收盘的
开仓意图按止损位于决策收盘价的多空侧在紧邻下一根开盘按滑点成交，按 2% 单笔预算、
可用资金与最小交易单位定量并登记独立批次：同一 Action 的 ``opens`` 按列表顺序逐笔
处理，后一笔使用此前所有同根成交结算后的可用资金、空头冻结抵押与月风险占用重新
定量，不按批开始快照分别定仓；前一笔成交可使后一笔缩仓或因剩余额度不为正、资金
不足、不足最小交易单位而跳过，跳过不阻止后续意图，已成交前项不回滚或改量，每笔
结果按 ``opens`` 顺序写入执行报告；即使同标的、同止损价的重复开仓也合法并各形成
独立批次，各自按成交时实际开盘价、数量、费用、初始／当前止损与成交 bar 起算的
有利极值记录；``lot_id`` 按批次创建顺序递增、运行内唯一且永不复用，完全平仓或
止损退出后的 ID 不会给后续新批次重新使用；
``positions`` 始终按创建顺序排列，关闭、调止损与保护性止损只影响被引用批次，兄弟批次
保留各自的入场价、数量与止损；空头冻结名义金额且卖券所得不进入可用
资金；全平意图在紧邻下一根按环境可交易性判定开盘成交（多头减、空头加不利滑点），
结算结转的开仓费用、平仓费用与已实现盈亏，空头平仓释放冻结抵押；空头跳空尾部亏损
超过冻结抵押时可用资金与已实现权益如实允许为负，不截零、不做逐日盯市或强制平仓，
后续新开仓由非正预算或不足可用资金挡住；已在场多头批次在后续可卖 bar 上按当前止损
检查保护性止损（开盘不高于止损以开盘为触发基准，否则最低触及止损以止损价为基准），
空头批次在后续可买 bar 上镜像检查（开盘不低于止损以开盘为触发基准，否则最高触及止损
以止损价为基准）；触发基准施加不利滑点并扣平仓费用后全量退出，多头结转批次开仓费用，
空头释放冻结抵押并结算价差，更新已实现权益与可用资金；平仓意图支持
``close_fraction`` 数量语义：省略或为 1 时清空全部剩余数量（含零股尾量），
小于 1 时按执行前剩余数量乘比例向下取到 ``min_trade_unit``，只减少目标批次
的剩余数量而保留其 ``lot_id``、入场价、止损与有利极值，并按已平数量占初始
数量的比例结转开仓费用，未平数量继续携带剩余未结转成本，最终全平或止损退出
时恰好清零、全部开仓费用只进入已实现盈亏一次；部分平仓净盈亏为方向价差减本次
结转开仓费用与平仓费用，多头按平掉数量收到扣费净价款，空头按平掉数量释放冻结
抵押并结算价差，剩余数量继续保留应有的冻结抵押与风险占用；新开批次从成交后的同一根 bar
起即接受保护性止损检查（当根高低价触及初始止损则按盘中止损规则退出并结算开平仓两次
费用）；环境可交易性判定为不可交易时不产生任何成交：开平仓市价意图在紧邻下一根
过期并报告、不占用更晚 bar，保护性止损跳过该根 OHLC 继续等待，直到之后第一个
真正可交易的 bar 按自身开盘与高低价重新判断；上一 Action 的 ``stop_updates`` 在下一根任何撮合前
校验并应用：只有正数、对齐 ``price_tick``、多头严格高于当前止损或空头严格低于
当前止损的新价才更新 ``current_stop``（``initial_stop`` 永远不变），随后该根用
新止损执行开盘跳空与盘中止损；调止损可位于上一收盘价的非保护侧，仍按保护性止损
规则成交而非限价；每根 bar 的既有事件顺序为：当月第一根先做月初重置、应用调止损、
已有批次开盘跳空保护性止损、按顺序执行排队平仓、按顺序执行开仓、用当根高低价检查
全部仍在场批次（含本根新开批次）的盘中止损、收盘更新存活批次有利极值并形成
Observation，最后仅在仍有下一根时调用 Policy；开仓缩仓体现为成交记录中按资金或
月剩余额度封顶后的实际数量，跳过、过期、已结束与整批拒绝按发生顺序附带原因写入
执行报告；开盘跳空止损先结算的现金、权益与风险占用对同根后续平仓与开仓可见，同一
Action 再到达已被先平掉批次的平仓时报告 ``ended``（批次已结束）且不重复成交、
收费或计盈亏，其他仍有效意图继续按顺序处理；同一根内已通过校验的 ``closes``
全部先于 ``opens`` 执行，每笔平仓成交立即结算现金、空头释放的冻结抵押、已实现
权益、月已实现亏损与风险占用，随后同根开仓按结算后的可用资金与月剩余额度重新
定量，因此可复用刚释放的资金、抵押与额度，调止损先于开仓生效时其减少的风险占用
也参与同一根开仓定量，排队平仓若因不可交易过期或其他业务原因未成交则不释放任何
资源、后续开仓只能按实际剩余资源缩仓或跳过，先平后开按发生顺序写入执行报告且
前项已结算结果不因后项跳过而回滚；每次 Policy 返回的整批 Action 在决策
快照上先整体校验全部引用与取值，任意一项非法即整批拒绝且不改变任何状态，下一根
``last_execution`` 报告唯一拒绝记录且不留下半批可执行动作；每次平仓（策略全平、
部分平仓或保护性止损触发）净盈亏为负时，其绝对值计入 ``month_realized_loss``
（含实际滑点、结转开仓费用与本次平仓费用），净盈利不回补月亏损，已实现权益仍按
盈亏净额累计；``month_reserved_risk`` 始终按全部在场批次的当前止损即时重算：多头为
``max(0, 入场价 − 当前止损) × 剩余数量``、空头为
``max(0, 当前止损 − 入场价) × 剩余数量`` 之和，止损在成本或更有利一侧时该批次
占用为零且不产生负占用，调止损、部分平仓、完全退出与新开仓后立即可见，并与只表示
已平仓净亏损毛额的 ``month_realized_loss`` 分开展示；新开仓定量再受月度剩余风险额度
封顶：剩余额度 = ``monthly_limit − month_realized_loss − month_reserved_risk``，
可为负且不截为零，与新仓每单位风险的比值和单笔预算、可用资金一起取最小并向下取到
最小交易单位；剩余额度不为正时当月不再新开仓，额度不足时向下缩仓，缩到不足一个
最小交易单位就跳过并说明原因，已有持仓不被自动平仓、止损／调止损／平仓不受月额度
阻挡；月界按品种规格所指交易所的本地日历月识别，新月第一根 bar 的任何事件之前先
重置月度计量：``month_start_equity`` 设为当时累计已实现权益、``monthly_limit`` 设为
该值的 6% 并在月内固定、``month_realized_loss`` 清零，累计已实现权益、可用资金、
冻结抵押与结转批次都不被月界改动，结转批次按当前止损重新占用新月份额度；上月最后
一个收盘发出的 Action 仍在新月第一根按既定顺序执行（先重置，再调止损、开盘跳空止损、
排队平仓与开仓），在新月发生的平仓亏损计入新月，月初跳空止损不改变重置基准；
从月中开始的首月以起始已实现权益为基准，不虚构月初历史或上月已用亏损。
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import ROUND_FLOOR, Decimal
from enum import StrEnum
from types import MappingProxyType
from zoneinfo import ZoneInfo

from app.domain.enums import Direction, Exchange
from app.domain.environment import (
    BacktestEnvironment,
    InstrumentSpec,
    Tradability,
    TradingCalendar,
    _validate_tradability,
    validate_instrument_spec,
)
from app.domain.indicators import WilderATRState
from app.domain.market import validate_ohlc_prices
from app.domain.strategy import (
    MONTHLY_RISK_LIMIT_RATIO,
    PER_TRADE_RISK_RATIO,
    AccountSnapshot,
    Action,
    Bar,
    Close,
    ExecutionRecord,
    FeatureWindow,
    LotView,
    Observation,
    Open,
    Policy,
    StopUpdate,
)
from app.domain.symbols import parse_instrument_key

__all__ = [
    "AccountSnapshot",
    "Action",
    "BacktestEnvironment",
    "BacktestResult",
    "ClosedTrade",
    "DailySnapshot",
    "exchange_local_month",
    "TradingCalendar",
    "TradeOutcome",
    "Bar",
    "Close",
    "ExecutionEvent",
    "ExecutionRecord",
    "FeatureWindow",
    "LotReport",
    "LotView",
    "Observation",
    "Open",
    "Policy",
    "StopUpdate",
    "run_backtest",
]


@dataclass(frozen=True, slots=True)
class LotReport:
    """报告层可见的在场批次视图：在 :class:`LotView` 字段之外附剩余未摊销开仓费。

    只出现在 :class:`DailySnapshot` 中，不进入策略可见的 :class:`Observation`，
    也不改变 :class:`LotView` 的字段。
    """

    lot_id: int
    instrument_key: str
    direction: Direction
    entry_time: datetime
    entry_price: Decimal
    remaining_qty: int
    initial_stop: Decimal
    current_stop: Decimal
    favorable_extreme: Decimal
    unamortized_open_fee: Decimal


@dataclass(frozen=True, slots=True)
class DailySnapshot:
    """每个交易日事件全部处理完、调用策略之前的收盘快照。

    :param as_of: 该交易日的收盘时刻（与环境交易日历会话一致）
    :param account: 完整账户快照
    :param positions: 按创建顺序排列的在场批次报告视图
    :param mark_prices: 该交易日活跃标的的收盘标记价
    """

    as_of: datetime
    account: AccountSnapshot
    positions: tuple[LotReport, ...] = ()
    mark_prices: Mapping[str, Decimal] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "positions", tuple(self.positions))
        object.__setattr__(self, "mark_prices", MappingProxyType(dict(self.mark_prices)))


@dataclass(frozen=True, slots=True)
class ExecutionEvent:
    """全运行执行事件账本的一条记录。

    保留 :class:`ExecutionRecord` 的全部执行语义字段，并补充：

    :param seq: 运行内从 1 起严格递增、唯一且按真实发生顺序排序的序号
    :param session_ts: 事件所属交易日会话时间戳（该 bar 的收盘时刻）；在下一根
        才报告的整批拒绝挂在报告发生的会话，而不是产出动作的会话
    """

    seq: int
    session_ts: datetime
    kind: str
    reason: str | None = None
    instrument_key: str | None = None
    lot_id: int | None = None
    price: Decimal | None = None
    qty: int | None = None
    fee: Decimal | None = None
    realized_pnl: Decimal | None = None

    @property
    def quantity(self) -> int | None:
        """成交数量的别名（与 ``qty`` 等价）。"""
        return self.qty

    @property
    def record(self) -> ExecutionRecord:
        """去掉账本定位信息后的原执行记录。"""
        return ExecutionRecord(
            kind=self.kind,
            reason=self.reason,
            instrument_key=self.instrument_key,
            lot_id=self.lot_id,
            price=self.price,
            qty=self.qty,
            fee=self.fee,
            realized_pnl=self.realized_pnl,
        )


class TradeOutcome(StrEnum):
    """平仓交易的净盈亏分类：严格按已实现净盈亏与 0 比较。"""

    WIN = "WIN"
    LOSS = "LOSS"
    BREAKEVEN = "BREAKEVEN"


@dataclass(frozen=True, slots=True)
class ClosedTrade:
    """由一次平仓成交派生的独立平仓交易明细。

    每次 ``close`` 或 ``stop_loss`` 成交各形成一条；同一批次多次部分平仓各占一行
    并共享 ``lot_id``。金额口径与执行账本、账户已实现权益一致：

    :param entry_time: 原批次入场成交所属会话的收盘时刻
    :param entry_price: 原批次入场成交价（已含不利滑点）
    :param exit_time: 本次出场成交所属会话的收盘时刻
    :param exit_price: 本次出场成交价（已含不利滑点）
    :param allocated_open_fee: 本次平仓按比例结转的原批次开仓费用
    :param close_fee: 本次平仓费用
    :param realized_pnl: 已实现净盈亏＝方向价差 − 分摊开仓费 − 平仓费
    :param outcome: 净盈亏分类：>0 盈利、<0 亏损、=0 保本
    :param holding_sessions: 出场会话序号 − 入场会话序号（同会话为 0）
    :param holding_calendar_days: 出场时刻 − 入场时刻的整自然日数（同会话为 0）
    """

    lot_id: int
    instrument_key: str
    direction: Direction
    entry_time: datetime
    entry_price: Decimal
    exit_time: datetime
    exit_price: Decimal
    qty: int
    allocated_open_fee: Decimal
    close_fee: Decimal
    realized_pnl: Decimal
    outcome: TradeOutcome
    holding_sessions: int
    holding_calendar_days: int


@dataclass(frozen=True, slots=True)
class BacktestResult:
    """一次运行的结果：最终 Observation、执行事件账本、逐日收盘快照与平仓交易明细。"""

    final_observation: Observation
    execution_ledger: tuple[ExecutionEvent, ...] = ()
    snapshots: tuple[DailySnapshot, ...] = ()
    trades: tuple[ClosedTrade, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "execution_ledger", tuple(self.execution_ledger))
        object.__setattr__(self, "snapshots", tuple(self.snapshots))
        object.__setattr__(self, "trades", tuple(self.trades))

    @property
    def observation(self) -> Observation:
        """最终 Observation 的别名。"""
        return self.final_observation

    @property
    def executions(self) -> tuple[ExecutionRecord, ...]:
        """账本中全部执行记录的只读投影（保留既有访问方式）。"""
        return tuple(event.record for event in self.execution_ledger)


def _require_decimal(
    value: object,
    name: str,
    *,
    strictly_positive: bool = False,
    non_negative: bool = False,
) -> Decimal:
    if not isinstance(value, Decimal):
        raise ValueError(f"{name} 必须是 Decimal：{value!r}")
    if not value.is_finite():
        raise ValueError(f"{name} 必须是有限数值：{value!r}")
    if strictly_positive and value <= 0:
        raise ValueError(f"{name} 必须为正数：{value!r}")
    if non_negative and value < 0:
        raise ValueError(f"{name} 不能为负数：{value!r}")
    return value


def _require_positive_int(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} 必须是整数：{value!r}")
    if value <= 0:
        raise ValueError(f"{name} 必须为正整数：{value!r}")
    return value


def _can_buy(tradability: Tradability, instrument_key: str, as_of: datetime) -> bool:
    value = tradability.can_buy(instrument_key, as_of)
    if not isinstance(value, bool):
        raise ValueError(f"tradability.can_buy 必须返回 bool：{value!r}")
    return value


def _can_sell(tradability: Tradability, instrument_key: str, as_of: datetime) -> bool:
    value = tradability.can_sell(instrument_key, as_of)
    if not isinstance(value, bool):
        raise ValueError(f"tradability.can_sell 必须返回 bool：{value!r}")
    return value


def _is_aware_datetime(value: object) -> bool:
    if not isinstance(value, datetime):
        return False
    return value.tzinfo is not None and value.utcoffset() is not None


def _validate_bar(
    bar: object,
    index: int,
    *,
    label: str = "bars",
    instrument_key: str | None = None,
) -> Bar:
    prefix = f"{label}[{index}]"
    if not isinstance(bar, Bar):
        raise ValueError(f"{prefix} 必须是 Bar：{bar!r}")
    if not _is_aware_datetime(bar.ts):
        raise ValueError(f"{prefix}.ts 必须是带时区的 datetime：{bar.ts!r}")
    _require_decimal(bar.open, f"{prefix}.open", strictly_positive=True)
    _require_decimal(bar.high, f"{prefix}.high", strictly_positive=True)
    _require_decimal(bar.low, f"{prefix}.low", strictly_positive=True)
    _require_decimal(bar.close, f"{prefix}.close", strictly_positive=True)
    _require_decimal(bar.volume, f"{prefix}.volume", non_negative=True)
    _require_decimal(bar.amount, f"{prefix}.amount", non_negative=True)
    context = prefix if instrument_key is None else f"标的 {instrument_key} 的 {prefix}"
    validate_ohlc_prices(
        bar.open,
        bar.high,
        bar.low,
        bar.close,
        label=f"{context}（ts={bar.ts.isoformat()}）",
    )
    return bar


def _validate_bars(
    bars: object,
    *,
    label: str = "bars",
    instrument_key: str | None = None,
) -> list[Bar]:
    if isinstance(bars, (str, bytes, bytearray, Mapping)) or not isinstance(bars, Iterable):
        raise ValueError(f"{label} 必须是可迭代的 bar 序列：{bars!r}")
    bar_list = [
        _validate_bar(item, index, label=label, instrument_key=instrument_key)
        for index, item in enumerate(bars)
    ]
    if not bar_list:
        raise ValueError(f"{label} 不能为空")

    previous_ts: datetime | None = None
    for index, bar in enumerate(bar_list):
        if previous_ts is not None and bar.ts <= previous_ts:
            raise ValueError(
                f"{label}[{index}].ts 必须严格递增：{bar.ts!r} <= {previous_ts!r}"
            )
        previous_ts = bar.ts
    return bar_list


def _resolve_bar_series(
    bars: object,
    specs: Mapping[str, InstrumentSpec],
    *,
    multi: bool,
) -> dict[str, list[Bar]]:
    """把单标的或按 instrument_key 索引的 bar 序列归一为映射并逐项校验。"""
    if isinstance(bars, Mapping):
        if not multi:
            raise ValueError("单标的 bars 只接受单个 bar 序列")
        if not bars:
            raise ValueError("bars 不能为空")
        series_by_key: dict[str, list[Bar]] = {}
        for key, series in bars.items():
            if not isinstance(key, str):
                raise ValueError(f"bars 的键必须是 instrument_key 字符串：{key!r}")
            if key not in specs:
                raise ValueError(f"未知品种或缺失品种规格：{key!r}")
            series_by_key[key] = _validate_bars(
                series,
                label=f"bars[{key!r}]",
                instrument_key=key,
            )
        return series_by_key

    if multi:
        raise ValueError("多标的 instrument_spec 需要配合按 instrument_key 索引的 bars 映射")
    if len(specs) != 1:
        raise ValueError(
            "单标的 bars 需要环境中恰好一个品种规格："
            f"{sorted(specs)}"
        )
    spec_key = next(iter(specs))
    return {spec_key: _validate_bars(bars, instrument_key=spec_key)}


_ATR_PERIOD = 14

# 月界按交易所所在地的本地日历月判断；无明确场所的 XOFF / XXXX 沿用 bar 自带时区。
_EXCHANGE_TIMEZONE_NAMES: dict[Exchange, str] = {
    # 中国内地
    Exchange.XSHG: "Asia/Shanghai",
    Exchange.XSHE: "Asia/Shanghai",
    Exchange.BJSE: "Asia/Shanghai",
    Exchange.XSSC: "Asia/Shanghai",
    Exchange.XSEC: "Asia/Shanghai",
    Exchange.CCFX: "Asia/Shanghai",
    Exchange.XSGE: "Asia/Shanghai",
    Exchange.XZCE: "Asia/Shanghai",
    Exchange.XDCE: "Asia/Shanghai",
    Exchange.XINE: "Asia/Shanghai",
    Exchange.GFEX: "Asia/Shanghai",
    Exchange.SGEX: "Asia/Shanghai",
    Exchange.CSSX: "Asia/Shanghai",
    Exchange.XCFE: "Asia/Shanghai",
    # 北美
    Exchange.XNYS: "America/New_York",
    Exchange.XNAS: "America/New_York",
    Exchange.ARCX: "America/New_York",
    Exchange.XASE: "America/New_York",
    Exchange.BATS: "America/New_York",
    Exchange.IEXG: "America/New_York",
    Exchange.XCME: "America/Chicago",
    Exchange.XCBT: "America/Chicago",
    Exchange.XNYM: "America/Chicago",
    Exchange.XCEC: "America/Chicago",
    Exchange.XCBO: "America/Chicago",
    Exchange.XTSE: "America/Toronto",
    Exchange.IFUS: "America/New_York",
    # 欧洲
    Exchange.XEUR: "Europe/Berlin",
    Exchange.XLME: "Europe/London",
    Exchange.IFEU: "Europe/London",
    # 亚太
    Exchange.XHKG: "Asia/Hong_Kong",
    Exchange.XHKF: "Asia/Hong_Kong",
    Exchange.XSES: "Asia/Singapore",
    Exchange.XKLS: "Asia/Kuala_Lumpur",
    Exchange.APEX: "Asia/Singapore",
    Exchange.XKRX: "Asia/Seoul",
}

_ZONEINFO_CACHE: dict[str, ZoneInfo] = {}


def _zoneinfo(name: str) -> ZoneInfo:
    tz = _ZONEINFO_CACHE.get(name)
    if tz is None:
        tz = ZoneInfo(name)
        _ZONEINFO_CACHE[name] = tz
    return tz


def exchange_local_month(moment: datetime, exchange: Exchange) -> tuple[int, int]:
    """返回某个交易所在该时刻的本地日历月 ``(year, month)``。"""
    tz_name = _EXCHANGE_TIMEZONE_NAMES.get(exchange)
    local = moment if tz_name is None else moment.astimezone(_zoneinfo(tz_name))
    return (local.year, local.month)


def _decision_month(
    as_of: datetime,
    current_bars: Mapping[str, Bar],
    exchanges_by_key: Mapping[str, Exchange],
) -> tuple[int, int]:
    """取当前在场标的中最靠前的交易所本地月份，兼容跨时区多标的时钟。"""
    if not current_bars:
        return max(
            exchange_local_month(as_of, exchange)
            for exchange in exchanges_by_key.values()
        )
    return max(
        exchange_local_month(as_of, exchanges_by_key[key]) for key in current_bars
    )


def _align_bar_series_to_calendar(
    bar_series: Mapping[str, list[Bar]],
    calendar: TradingCalendar,
) -> dict[str, int]:
    """校验每个启用品种从首个有效会话到运行结束与交易日历逐会话对齐。"""
    sessions = calendar.sessions
    index_by_ts = {ts: index for index, ts in enumerate(sessions)}
    first_index_by_key: dict[str, int] = {}
    for key, series in bar_series.items():
        for bar in series:
            if bar.ts not in index_by_ts:
                raise ValueError(
                    f"标的 {key!r} 的 bar 时间 {bar.ts!r} 不在交易日历中："
                    "不允许多余时刻或非会话日 bar"
                )
        first_index = index_by_ts[series[0].ts]
        expected = sessions[first_index:]
        actual = [bar.ts for bar in series]
        if len(actual) != len(expected):
            if len(actual) < len(expected):
                actual_set = set(actual)
                missing = [ts for ts in expected if ts not in actual_set]
                raise ValueError(
                    f"标的 {key!r} 自首个有效会话起缺少交易日 bar：{missing!r}"
                )
            raise ValueError(
                f"标的 {key!r} 自首个有效会话起的 bar 数量与交易日历不一致："
                f"期望 {len(expected)} 根，实际 {len(actual)} 根"
            )
        for expected_ts, actual_ts in zip(expected, actual, strict=True):
            if expected_ts != actual_ts:
                raise ValueError(
                    f"标的 {key!r} 的 bar 未与交易日历对齐："
                    f"期望 {expected_ts!r}，实际 {actual_ts!r}"
                )
        first_index_by_key[key] = first_index
    return first_index_by_key


@dataclass(slots=True)
class _Lot:
    """回测内部的可变批次状态；对外只暴露只读 :class:`LotView`。"""

    lot_id: int
    instrument_key: str
    direction: Direction
    entry_time: datetime
    entry_price: Decimal
    remaining_qty: int
    initial_qty: int
    initial_stop: Decimal
    current_stop: Decimal
    favorable_extreme: Decimal
    open_fee_total: Decimal
    open_fee: Decimal
    entry_session_index: int

    def view(self) -> LotView:
        return LotView(
            lot_id=self.lot_id,
            instrument_key=self.instrument_key,
            direction=self.direction,
            entry_time=self.entry_time,
            entry_price=self.entry_price,
            remaining_qty=self.remaining_qty,
            initial_stop=self.initial_stop,
            current_stop=self.current_stop,
            favorable_extreme=self.favorable_extreme,
        )

    def report(self) -> LotReport:
        return LotReport(
            lot_id=self.lot_id,
            instrument_key=self.instrument_key,
            direction=self.direction,
            entry_time=self.entry_time,
            entry_price=self.entry_price,
            remaining_qty=self.remaining_qty,
            initial_stop=self.initial_stop,
            current_stop=self.current_stop,
            favorable_extreme=self.favorable_extreme,
            unamortized_open_fee=self.open_fee,
        )


@dataclass(slots=True)
class _RunState:
    """一次回测运行的可变现金、权益与批次状态。"""

    initial_capital: Decimal
    realized_equity: Decimal
    available_funds: Decimal
    month_start_equity: Decimal
    monthly_limit: Decimal
    month_realized_loss: Decimal
    month_key: tuple[int, int] | None = None
    lots: list[_Lot] = field(default_factory=list)
    next_lot_id: int = 1
    ended_instruments: dict[int, str] = field(default_factory=dict)
    trades: list[ClosedTrade] = field(default_factory=list)

    def reset_month(self, month: tuple[int, int]) -> None:
        """月界重置：按当时累计已实现权益重设基准与月限，并清零当月已实现亏损。"""
        self.month_key = month
        self.month_start_equity = self.realized_equity
        self.monthly_limit = self.realized_equity * MONTHLY_RISK_LIMIT_RATIO
        self.month_realized_loss = Decimal("0")

    def mark_ended(self, lot: _Lot) -> None:
        """记录已退出批次及其品种，供同根排队平仓报告“批次已结束”。"""
        self.ended_instruments[lot.lot_id] = lot.instrument_key

    def month_reserved_risk(self) -> Decimal:
        """全部在场批次按当前止损计算的潜在亏损之和；锁定利润的批次贡献为零。"""
        total = Decimal("0")
        for lot in self.lots:
            if lot.direction is Direction.LONG:
                risk_per_unit = lot.entry_price - lot.current_stop
            else:
                risk_per_unit = lot.current_stop - lot.entry_price
            if risk_per_unit > 0:
                total += risk_per_unit * Decimal(lot.remaining_qty)
        return total

    def snapshot(self) -> AccountSnapshot:
        return AccountSnapshot(
            initial_capital=self.initial_capital,
            realized_equity=self.realized_equity,
            available_funds=self.available_funds,
            month_start_equity=self.month_start_equity,
            monthly_limit=self.monthly_limit,
            month_realized_loss=self.month_realized_loss,
            month_reserved_risk=self.month_reserved_risk(),
        )


def _trade_outcome(realized_pnl: Decimal) -> TradeOutcome:
    """净盈亏严格大于/小于/等于零对应盈利/亏损/保本。"""
    if realized_pnl > 0:
        return TradeOutcome.WIN
    if realized_pnl < 0:
        return TradeOutcome.LOSS
    return TradeOutcome.BREAKEVEN


def _closed_trade(
    *,
    lot: _Lot,
    exit_time: datetime,
    session_index: int,
    exit_price: Decimal,
    qty: int,
    allocated_open_fee: Decimal,
    close_fee: Decimal,
    realized_pnl: Decimal,
) -> ClosedTrade:
    """由原批次状态与本次平仓成交构造一条平仓交易明细。"""
    return ClosedTrade(
        lot_id=lot.lot_id,
        instrument_key=lot.instrument_key,
        direction=lot.direction,
        entry_time=lot.entry_time,
        entry_price=lot.entry_price,
        exit_time=exit_time,
        exit_price=exit_price,
        qty=qty,
        allocated_open_fee=allocated_open_fee,
        close_fee=close_fee,
        realized_pnl=realized_pnl,
        outcome=_trade_outcome(realized_pnl),
        holding_sessions=session_index - lot.entry_session_index,
        holding_calendar_days=(exit_time - lot.entry_time).days,
    )


def _action_has_intents(action: Action) -> bool:
    return bool(action.closes or action.stop_updates or action.opens)


def _floor_qty(limit: Decimal, min_trade_unit: int) -> int:
    """把数量上限向下取到 ``min_trade_unit`` 的整数倍；非正上限返回 0。"""
    if limit <= 0:
        return 0
    units = (limit / Decimal(min_trade_unit)).to_integral_value(rounding=ROUND_FLOOR)
    return int(units) * min_trade_unit


def _rejected(
    reason: str,
    *,
    instrument_key: str | None = None,
    lot_id: int | None = None,
) -> ExecutionRecord:
    """构造一条整批拒绝记录；原因统一带确定前缀便于与业务跳过区分。"""
    return ExecutionRecord(
        kind="rejected",
        reason=f"整批拒绝：{reason}",
        instrument_key=instrument_key,
        lot_id=lot_id,
    )


def _validate_action(
    action: Action,
    *,
    positions: Sequence[LotView],
    decision_closes: Mapping[str, Decimal],
    specs: Mapping[str, InstrumentSpec],
) -> ExecutionRecord | None:
    """在决策快照上整批校验 Action；非法返回唯一拒绝记录，合法返回 ``None``。

    只读观察快照与品种规格，不修改任何运行状态。引用完整性（类型、未知／重复批次、
    closes 与 stop_updates 冲突、未知品种）先于取值校验（止损价、平仓比例与数量取整），
    任意一项非法都拒绝整批，不留下半批可执行动作。
    """
    if not isinstance(action, Action):
        return _rejected("Action 类型非法")
    lots = {lot.lot_id: lot for lot in positions}

    close_entries: list[tuple[Close, LotView]] = []
    close_ids: set[int] = set()
    for close_intent in action.closes:
        if not isinstance(close_intent, Close):
            return _rejected("平仓意图类型非法")
        lot_id = close_intent.lot_id
        if isinstance(lot_id, bool) or not isinstance(lot_id, int):
            return _rejected("未知批次")
        if lot_id in close_ids:
            return _rejected(f"重复的 lot_id：{lot_id}", lot_id=lot_id)
        close_ids.add(lot_id)
        lot = lots.get(lot_id)
        if lot is None:
            return _rejected("未知批次", lot_id=lot_id)
        close_entries.append((close_intent, lot))

    stop_entries: list[tuple[StopUpdate, LotView]] = []
    stop_ids: set[int] = set()
    for update_intent in action.stop_updates:
        if not isinstance(update_intent, StopUpdate):
            return _rejected("调止损意图类型非法")
        lot_id = update_intent.lot_id
        if isinstance(lot_id, bool) or not isinstance(lot_id, int):
            return _rejected("未知批次")
        if lot_id in stop_ids:
            return _rejected(f"重复的 lot_id：{lot_id}", lot_id=lot_id)
        if lot_id in close_ids:
            return _rejected(
                f"批次 {lot_id} 同时出现在 closes 与 stop_updates", lot_id=lot_id
            )
        stop_ids.add(lot_id)
        lot = lots.get(lot_id)
        if lot is None:
            return _rejected("未知批次", lot_id=lot_id)
        stop_entries.append((update_intent, lot))

    open_entries: list[tuple[Open, str, InstrumentSpec]] = []
    for open_intent in action.opens:
        if not isinstance(open_intent, Open):
            return _rejected("开仓意图类型非法")
        key = open_intent.instrument_key
        if not isinstance(key, str) or key not in specs:
            return _rejected(
                "未知品种", instrument_key=key if isinstance(key, str) else None
            )
        if key not in decision_closes:
            return _rejected("决策时无可见特征窗口", instrument_key=key)
        open_entries.append((open_intent, key, specs[key]))

    for close_intent, lot in close_entries:
        fraction = close_intent.close_fraction
        if (
            not isinstance(fraction, Decimal)
            or not fraction.is_finite()
            or fraction <= 0
            or fraction > 1
        ):
            return _rejected(
                "平仓比例必须在 (0, 1] 内",
                instrument_key=lot.instrument_key,
                lot_id=lot.lot_id,
            )
        if fraction < Decimal("1"):
            spec = specs[lot.instrument_key]
            qty = _floor_qty(Decimal(lot.remaining_qty) * fraction, spec.min_trade_unit)
            if qty <= 0:
                return _rejected(
                    "部分平仓取整后数量不足一个最小交易单位",
                    instrument_key=lot.instrument_key,
                    lot_id=lot.lot_id,
                )

    for update_intent, lot in stop_entries:
        spec = specs[lot.instrument_key]
        stop_price = update_intent.stop_price
        if (
            not isinstance(stop_price, Decimal)
            or not stop_price.is_finite()
            or stop_price <= 0
        ):
            return _rejected(
                "止损价必须为正数",
                instrument_key=lot.instrument_key,
                lot_id=lot.lot_id,
            )
        if stop_price % spec.price_tick != Decimal("0"):
            return _rejected(
                "止损价未对齐价格 tick",
                instrument_key=lot.instrument_key,
                lot_id=lot.lot_id,
            )
        if lot.direction is Direction.LONG:
            if stop_price <= lot.current_stop:
                return _rejected(
                    "多头调止损必须严格高于当前止损",
                    instrument_key=lot.instrument_key,
                    lot_id=lot.lot_id,
                )
        elif stop_price >= lot.current_stop:
            return _rejected(
                "空头调止损必须严格低于当前止损",
                instrument_key=lot.instrument_key,
                lot_id=lot.lot_id,
            )

    for open_intent, key, spec in open_entries:
        stop_price = open_intent.stop_price
        if (
            not isinstance(stop_price, Decimal)
            or not stop_price.is_finite()
            or stop_price <= 0
        ):
            return _rejected("开仓止损价必须为正数", instrument_key=key)
        if stop_price % spec.price_tick != Decimal("0"):
            return _rejected("开仓止损价未对齐价格 tick", instrument_key=key)
        if stop_price == decision_closes[key]:
            return _rejected(
                "开仓止损价必须严格位于决策收盘价保护侧", instrument_key=key
            )
    return None


def _execute_open_intent(
    state: _RunState,
    intent: Open,
    *,
    session_index: int,
    decision_closes: Mapping[str, Decimal],
    current_bars: Mapping[str, Bar],
    specs: Mapping[str, InstrumentSpec],
    tradability: Tradability,
) -> ExecutionRecord:
    key = intent.instrument_key
    spec = specs.get(key)
    if spec is None:
        return ExecutionRecord(kind="skipped", reason="未知品种", instrument_key=key)
    decision_close = decision_closes.get(key)
    if decision_close is None:
        return ExecutionRecord(kind="skipped", reason="决策时无可见特征窗口", instrument_key=key)
    stop_price = intent.stop_price
    if not isinstance(stop_price, Decimal) or not stop_price.is_finite() or stop_price <= 0:
        return ExecutionRecord(kind="skipped", reason="止损价必须为正数", instrument_key=key)
    if stop_price == decision_close:
        return ExecutionRecord(
            kind="skipped", reason="止损价必须严格位于决策收盘价保护侧", instrument_key=key
        )
    direction = Direction.LONG if stop_price < decision_close else Direction.SHORT
    bar = current_bars.get(key)
    if bar is None:
        return ExecutionRecord(kind="skipped", reason="当前决策时刻无可用 bar", instrument_key=key)
    if direction is Direction.LONG:
        if not _can_buy(tradability, key, bar.ts):
            return ExecutionRecord(
                kind="expired", reason="下一根不可买入，开仓意图过期", instrument_key=key
            )
        entry_price = bar.open + spec.slippage
        if bar.open <= stop_price or entry_price <= stop_price:
            return ExecutionRecord(
                kind="skipped", reason="开盘已穿过初始止损", instrument_key=key
            )
        risk_per_unit = entry_price - stop_price
    else:
        if not _can_sell(tradability, key, bar.ts):
            return ExecutionRecord(
                kind="expired", reason="下一根不可卖出，开仓意图过期", instrument_key=key
            )
        entry_price = bar.open - spec.slippage
        if bar.open >= stop_price or entry_price >= stop_price:
            return ExecutionRecord(
                kind="skipped", reason="开盘已穿过初始止损", instrument_key=key
            )
        risk_per_unit = stop_price - entry_price

    # 当月剩余风险额度 = 月限额 − 当月已实现亏损毛额 − 全部在场批次当前风险占用；
    # 可为负且不截为零。月额度只约束新开仓，不阻止既有批次的止损、调止损或平仓。
    remaining_monthly_risk = (
        state.monthly_limit
        - state.month_realized_loss
        - state.month_reserved_risk()
    )
    budget = state.realized_equity * PER_TRADE_RISK_RATIO
    budget_qty = _floor_qty(budget / risk_per_unit, spec.min_trade_unit)
    quota_qty = _floor_qty(
        remaining_monthly_risk / risk_per_unit, spec.min_trade_unit
    )
    fund_denom = entry_price + spec.fee_per_unit
    funds_qty = _floor_qty(state.available_funds / fund_denom, spec.min_trade_unit)
    qty = min(budget_qty, quota_qty, funds_qty)
    if qty < spec.min_trade_unit:
        if budget <= 0:
            reason = "单笔预算不为正"
        elif remaining_monthly_risk <= 0:
            reason = "当月剩余风险额度不为正"
        elif (
            budget_qty < spec.min_trade_unit
            and quota_qty < spec.min_trade_unit
            and funds_qty < spec.min_trade_unit
        ):
            reason = "单笔预算、当月剩余风险额度与可用资金均不足一个最小交易单位"
        elif budget_qty < spec.min_trade_unit and funds_qty < spec.min_trade_unit:
            reason = "单笔预算与可用资金均不足一个最小交易单位"
        elif budget_qty < spec.min_trade_unit and quota_qty < spec.min_trade_unit:
            reason = "单笔预算与当月剩余风险额度均不足一个最小交易单位"
        elif funds_qty < spec.min_trade_unit and quota_qty < spec.min_trade_unit:
            reason = "可用资金与当月剩余风险额度均不足一个最小交易单位"
        elif budget_qty < spec.min_trade_unit:
            reason = "单笔预算不足一个最小交易单位"
        elif funds_qty < spec.min_trade_unit:
            reason = "可用资金不足一个最小交易单位"
        elif quota_qty < spec.min_trade_unit:
            reason = "当月剩余风险额度不足一个最小交易单位"
        else:
            reason = "可开数量不足一个最小交易单位"
        return ExecutionRecord(kind="skipped", reason=reason, instrument_key=key)

    fee = Decimal(qty) * spec.fee_per_unit
    notional = Decimal(qty) * entry_price
    # 多头扣名义金额；空头冻结等额名义金额并扣费用，卖券所得不进入可用资金。
    state.available_funds -= notional + fee
    lot_id = state.next_lot_id
    state.next_lot_id += 1
    favorable_extreme = bar.high if direction is Direction.LONG else bar.low
    state.lots.append(
        _Lot(
            lot_id=lot_id,
            instrument_key=key,
            direction=direction,
            entry_time=bar.ts,
            entry_price=entry_price,
            remaining_qty=qty,
            initial_qty=qty,
            initial_stop=stop_price,
            current_stop=stop_price,
            favorable_extreme=favorable_extreme,
            open_fee_total=fee,
            open_fee=fee,
            entry_session_index=session_index,
        )
    )
    return ExecutionRecord(
        kind="open",
        instrument_key=key,
        lot_id=lot_id,
        price=entry_price,
        qty=qty,
        fee=fee,
    )


def _execute_stop_updates(
    state: _RunState,
    updates: Iterable[StopUpdate],
    specs: Mapping[str, InstrumentSpec],
) -> list[ExecutionRecord]:
    """校验并应用上一 Action 的调止损意图；非法更新不修改当前止损。"""
    records: list[ExecutionRecord] = []
    for intent in updates:
        lot = next((item for item in state.lots if item.lot_id == intent.lot_id), None)
        if lot is None:
            records.append(
                ExecutionRecord(kind="skipped", reason="未知批次", lot_id=intent.lot_id)
            )
            continue
        spec = specs[lot.instrument_key]
        stop_price = intent.stop_price
        if (
            not isinstance(stop_price, Decimal)
            or not stop_price.is_finite()
            or stop_price <= 0
        ):
            records.append(
                ExecutionRecord(
                    kind="skipped",
                    reason="止损价必须为正数",
                    instrument_key=lot.instrument_key,
                    lot_id=lot.lot_id,
                )
            )
            continue
        if stop_price % spec.price_tick != Decimal("0"):
            records.append(
                ExecutionRecord(
                    kind="skipped",
                    reason="止损价未对齐价格 tick",
                    instrument_key=lot.instrument_key,
                    lot_id=lot.lot_id,
                )
            )
            continue
        if lot.direction is Direction.LONG:
            if stop_price <= lot.current_stop:
                records.append(
                    ExecutionRecord(
                        kind="skipped",
                        reason="多头调止损必须严格高于当前止损",
                        instrument_key=lot.instrument_key,
                        lot_id=lot.lot_id,
                    )
                )
                continue
        elif stop_price >= lot.current_stop:
            records.append(
                ExecutionRecord(
                    kind="skipped",
                    reason="空头调止损必须严格低于当前止损",
                    instrument_key=lot.instrument_key,
                    lot_id=lot.lot_id,
                )
            )
            continue
        lot.current_stop = stop_price
        records.append(
            ExecutionRecord(
                kind="stop_update",
                reason="止损收紧",
                instrument_key=lot.instrument_key,
                lot_id=lot.lot_id,
                price=stop_price,
            )
        )
    return records


def _close_quantity(
    lot: _Lot, fraction: Decimal, min_trade_unit: int
) -> tuple[int, bool] | None:
    """按比例算平仓数量；非默认比例向下取到最小交易单位，取整为零返回空。"""
    if fraction == Decimal("1"):
        return lot.remaining_qty, True
    qty = _floor_qty(Decimal(lot.remaining_qty) * fraction, min_trade_unit)
    if qty <= 0:
        return None
    if qty >= lot.remaining_qty:
        return lot.remaining_qty, True
    return qty, False


def _allocate_open_fee(lot: _Lot, qty: int, *, full: bool) -> Decimal:
    """按已平数量占初始数量的比例结转批次成本；清尾时一次性结转剩余费用。"""
    if full:
        return lot.open_fee
    allocated = lot.open_fee_total * Decimal(qty) / Decimal(lot.initial_qty)
    if allocated > lot.open_fee:
        return lot.open_fee
    return allocated


def _record_realized_pnl(state: _RunState, realized_pnl: Decimal) -> None:
    """按净额累计已实现权益；月已实现亏损毛额只增加净亏损的绝对值，盈利不回补。"""
    state.realized_equity += realized_pnl
    if realized_pnl < 0:
        state.month_realized_loss += -realized_pnl


def _execute_close_intent(
    state: _RunState,
    intent: Close,
    *,
    session_index: int,
    current_bars: Mapping[str, Bar],
    specs: Mapping[str, InstrumentSpec],
    tradability: Tradability,
) -> ExecutionRecord:
    lot = next((item for item in state.lots if item.lot_id == intent.lot_id), None)
    if lot is None:
        # 已通过整批校验的平仓引用在决策时必然在场；执行前消失只可能是被同根
        # 开盘跳空保护性止损先平掉，报告为已结束且不重复成交或改账。
        ended_key = state.ended_instruments.get(intent.lot_id)
        if ended_key is not None:
            return ExecutionRecord(
                kind="ended",
                reason="批次已结束",
                instrument_key=ended_key,
                lot_id=intent.lot_id,
            )
        return ExecutionRecord(
            kind="skipped", reason="未知批次", lot_id=intent.lot_id
        )
    fraction = intent.close_fraction
    if (
        not isinstance(fraction, Decimal)
        or not fraction.is_finite()
        or fraction <= 0
        or fraction > 1
    ):
        return ExecutionRecord(
            kind="skipped",
            reason="平仓比例必须在 (0, 1] 内",
            instrument_key=lot.instrument_key,
            lot_id=lot.lot_id,
        )
    spec = specs[lot.instrument_key]
    bar = current_bars.get(lot.instrument_key)
    if bar is None:
        return ExecutionRecord(
            kind="skipped",
            reason="当前决策时刻无可用 bar",
            instrument_key=lot.instrument_key,
            lot_id=lot.lot_id,
        )

    quantity = _close_quantity(lot, fraction, spec.min_trade_unit)
    if quantity is None:
        return ExecutionRecord(
            kind="skipped",
            reason="部分平仓取整后数量不足一个最小交易单位",
            instrument_key=lot.instrument_key,
            lot_id=lot.lot_id,
        )
    qty, full = quantity
    close_fee = Decimal(qty) * spec.fee_per_unit
    # 开仓费用在开仓时已从可用资金扣除，平仓只按比例结转批次成本进入已实现盈亏，
    # 不重复扣减现金；空头按所平数量释放对应冻结抵押。
    if lot.direction is Direction.LONG:
        if not _can_sell(tradability, lot.instrument_key, bar.ts):
            return ExecutionRecord(
                kind="expired",
                reason="下一根不可卖出，平仓意图过期",
                instrument_key=lot.instrument_key,
                lot_id=lot.lot_id,
            )
        exit_price = bar.open - spec.slippage
        gross_pnl = (exit_price - lot.entry_price) * Decimal(qty)
        state.available_funds += exit_price * Decimal(qty) - close_fee
    else:
        if not _can_buy(tradability, lot.instrument_key, bar.ts):
            return ExecutionRecord(
                kind="expired",
                reason="下一根不可买入，平仓意图过期",
                instrument_key=lot.instrument_key,
                lot_id=lot.lot_id,
            )
        exit_price = bar.open + spec.slippage
        gross_pnl = (lot.entry_price - exit_price) * Decimal(qty)
        # 释放冻结抵押，结算空头价差盈亏并扣本次平仓费用。
        state.available_funds += (
            lot.entry_price * Decimal(qty) + gross_pnl - close_fee
        )
    allocated_open_fee = _allocate_open_fee(lot, qty, full=full)
    realized_pnl = gross_pnl - allocated_open_fee - close_fee
    _record_realized_pnl(state, realized_pnl)
    state.trades.append(
        _closed_trade(
            lot=lot,
            exit_time=bar.ts,
            session_index=session_index,
            exit_price=exit_price,
            qty=qty,
            allocated_open_fee=allocated_open_fee,
            close_fee=close_fee,
            realized_pnl=realized_pnl,
        )
    )
    if full:
        state.lots.remove(lot)
        state.mark_ended(lot)
    else:
        lot.remaining_qty -= qty
        lot.open_fee -= allocated_open_fee
    return ExecutionRecord(
        kind="close",
        reason="策略全量平仓" if full else "策略部分平仓",
        instrument_key=lot.instrument_key,
        lot_id=lot.lot_id,
        price=exit_price,
        qty=qty,
        fee=close_fee,
        realized_pnl=realized_pnl,
    )


def _execute_action(
    state: _RunState,
    action: Action,
    *,
    session_index: int,
    decision_closes: Mapping[str, Decimal],
    current_bars: Mapping[str, Bar],
    specs: Mapping[str, InstrumentSpec],
    tradability: Tradability,
) -> list[ExecutionRecord]:
    records: list[ExecutionRecord] = []
    for intent in action.closes:
        records.append(
            _execute_close_intent(
                state,
                intent,
                session_index=session_index,
                current_bars=current_bars,
                specs=specs,
                tradability=tradability,
            )
        )
    for open_intent in action.opens:
        records.append(
            _execute_open_intent(
                state,
                open_intent,
                session_index=session_index,
                decision_closes=decision_closes,
                current_bars=current_bars,
                specs=specs,
                tradability=tradability,
            )
        )
    return records


def _update_favorable_extremes(state: _RunState, current_bars: Mapping[str, Bar]) -> None:
    for lot in state.lots:
        bar = current_bars.get(lot.instrument_key)
        if bar is None:
            continue
        if lot.direction is Direction.LONG:
            if bar.high > lot.favorable_extreme:
                lot.favorable_extreme = bar.high
        elif bar.low < lot.favorable_extreme:
            lot.favorable_extreme = bar.low


def _settle_protective_exit(
    state: _RunState,
    lot: _Lot,
    spec: InstrumentSpec,
    *,
    exit_time: datetime,
    session_index: int,
    trigger_price: Decimal,
    reason: str,
) -> ExecutionRecord:
    """按触发基准施加不利滑点、扣费并全量退出目标批次。"""
    qty = lot.remaining_qty
    close_fee = Decimal(qty) * spec.fee_per_unit
    if lot.direction is Direction.LONG:
        exit_price = trigger_price - spec.slippage
        gross_pnl = (exit_price - lot.entry_price) * Decimal(qty)
        state.available_funds += exit_price * Decimal(qty) - close_fee
    else:
        exit_price = trigger_price + spec.slippage
        gross_pnl = (lot.entry_price - exit_price) * Decimal(qty)
        # 释放冻结抵押，结算空头价差盈亏并扣本次平仓费用。
        state.available_funds += (
            lot.entry_price * Decimal(qty) + gross_pnl - close_fee
        )
    allocated_open_fee = lot.open_fee
    realized_pnl = gross_pnl - allocated_open_fee - close_fee
    _record_realized_pnl(state, realized_pnl)
    state.trades.append(
        _closed_trade(
            lot=lot,
            exit_time=exit_time,
            session_index=session_index,
            exit_price=exit_price,
            qty=qty,
            allocated_open_fee=allocated_open_fee,
            close_fee=close_fee,
            realized_pnl=realized_pnl,
        )
    )
    state.lots.remove(lot)
    state.mark_ended(lot)
    return ExecutionRecord(
        kind="stop_loss",
        reason=reason,
        instrument_key=lot.instrument_key,
        lot_id=lot.lot_id,
        price=exit_price,
        qty=qty,
        fee=close_fee,
        realized_pnl=realized_pnl,
    )


def _trigger_opening_gap_stops(
    state: _RunState,
    *,
    session_index: int,
    current_bars: Mapping[str, Bar],
    specs: Mapping[str, InstrumentSpec],
    tradability: Tradability,
) -> list[ExecutionRecord]:
    """在应用调止损后、执行排队平仓与开仓前处理已有批次的开盘跳空止损。"""
    records: list[ExecutionRecord] = []
    for lot in tuple(state.lots):
        bar = current_bars.get(lot.instrument_key)
        if bar is None:
            continue
        spec = specs[lot.instrument_key]
        if lot.direction is Direction.LONG:
            if not _can_sell(tradability, lot.instrument_key, bar.ts):
                continue
            if bar.open > lot.current_stop:
                continue
        else:
            if not _can_buy(tradability, lot.instrument_key, bar.ts):
                continue
            if bar.open < lot.current_stop:
                continue
        records.append(
            _settle_protective_exit(
                state,
                lot,
                spec,
                exit_time=bar.ts,
                session_index=session_index,
                trigger_price=bar.open,
                reason="开盘跳空触发保护性止损",
            )
        )
    return records


def _trigger_intraday_protective_stops(
    state: _RunState,
    *,
    session_index: int,
    current_bars: Mapping[str, Bar],
    specs: Mapping[str, InstrumentSpec],
    tradability: Tradability,
) -> list[ExecutionRecord]:
    """用当根高低价对全部仍在场批次（含本根新开批次）检查盘中保护性止损。"""
    records: list[ExecutionRecord] = []
    for lot in tuple(state.lots):
        bar = current_bars.get(lot.instrument_key)
        if bar is None:
            continue
        spec = specs[lot.instrument_key]
        if lot.direction is Direction.LONG:
            if not _can_sell(tradability, lot.instrument_key, bar.ts):
                continue
            if bar.low > lot.current_stop:
                continue
            reason = "最低价触及保护性止损"
        else:
            if not _can_buy(tradability, lot.instrument_key, bar.ts):
                continue
            if bar.high < lot.current_stop:
                continue
            reason = "最高价触及保护性止损"
        records.append(
            _settle_protective_exit(
                state,
                lot,
                spec,
                exit_time=bar.ts,
                session_index=session_index,
                trigger_price=lot.current_stop,
                reason=reason,
            )
        )
    return records


def _validate_environment(environment: object) -> BacktestEnvironment:
    if not isinstance(environment, BacktestEnvironment):
        raise ValueError(
            "environment 必须显式提供 BacktestEnvironment（含交易日历、规格与可交易性）："
            f"{environment!r}"
        )
    if not isinstance(environment.calendar, TradingCalendar):
        raise ValueError(f"environment.calendar 必须是 TradingCalendar：{environment.calendar!r}")
    if not environment.instrument_specs:
        raise ValueError("environment.instrument_specs 不能为空")
    for key, spec in environment.instrument_specs.items():
        checked = validate_instrument_spec(spec)
        if checked.instrument_key != key:
            raise ValueError(
                f"environment.instrument_specs 键 {key!r} 与规格的 instrument_key "
                f"{checked.instrument_key!r} 不一致"
            )
    _validate_tradability(environment.tradability)
    return environment


def run_backtest(
    *,
    initial_capital: Decimal,
    bars: Sequence[Bar] | Mapping[str, Sequence[Bar]],
    environment: BacktestEnvironment,
    lookback_bars: int,
    policy: Policy,
    on_progress: Callable[[int, int], None] | None = None,
    on_checkpoint: Callable[[str], None] | None = None,
) -> BacktestResult:
    """同步、纯内存地按环境交易日历逐会话推进回测并返回最终 Observation 与运行记录。

    :param initial_capital: 初始本金，非负 ``Decimal``
    :param bars: 单个标的的 bar 序列，或按 ``instrument_key`` 索引的多标的 bar 映射；
        每个序列时间严格递增，且自首个有效会话直至日历结束每个会话恰好一根 bar
    :param environment: 显式提供的完整环境：交易日历、按品种交易规格与 ``Tradability``；
        引擎不使用 bar 并集推导决策时钟，也不把 ``AlwaysTradable`` 当作缺省回退
    :param lookback_bars: 每个标的各自的滚动观察窗口长度，正整数
    :param policy: 无状态 ``Policy``；只在仍有下一个决策时刻时接收 Observation
    :param on_progress: 可选进度回调；每完成一个逐日快照后以
        ``(已完成会话数, 总会话数)`` 调用，包含末个不调用策略的会话；
        回调只读，不改变观察、成交、净值或返回结果
    :param on_checkpoint: 可选检查点回调；在每个交易会话开始处理前调用，接收
        ``"session_boundary"``；用于调用方投递协作式取消等控制，抛出异常即中止运行、
        不改变默认调用与已产生的内存结果
    :raises ValueError: 任何输入契约错误都在推进状态前被拒绝
    """
    capital = _require_decimal(initial_capital, "initial_capital", non_negative=True)
    _require_positive_int(lookback_bars, "lookback_bars")
    if not callable(policy):
        raise ValueError(f"policy 必须可调用：{policy!r}")
    if on_progress is not None and not callable(on_progress):
        raise ValueError(f"on_progress 必须可调用或为空：{on_progress!r}")
    if on_checkpoint is not None and not callable(on_checkpoint):
        raise ValueError(f"on_checkpoint 必须可调用或为空：{on_checkpoint!r}")
    checked_environment = _validate_environment(environment)
    checked_tradability = checked_environment.tradability

    multi = isinstance(bars, Mapping)
    specs = dict(checked_environment.instrument_specs)
    bar_series = _resolve_bar_series(bars, specs, multi=multi)
    first_index_by_key = _align_bar_series_to_calendar(
        bar_series, checked_environment.calendar
    )
    decision_times = list(checked_environment.calendar.sessions)
    total_sessions = len(decision_times)
    ordered_keys = sorted(bar_series)
    exchanges_by_key = {
        key: parse_instrument_key(key)[1] for key in specs
    }

    state = _RunState(
        initial_capital=capital,
        realized_equity=capital,
        available_funds=capital,
        month_start_equity=capital,
        monthly_limit=capital * MONTHLY_RISK_LIMIT_RATIO,
        month_realized_loss=Decimal("0"),
    )

    final_observation: Observation | None = None
    ledger: list[ExecutionEvent] = []
    snapshots: list[DailySnapshot] = []
    histories: dict[str, list[Bar]] = {key: [] for key in bar_series}
    atr_states: dict[str, WilderATRState] = {
        key: WilderATRState(_ATR_PERIOD) for key in bar_series
    }
    pending_action: Action | None = None
    pending_rejection: ExecutionRecord | None = None
    pending_closes: dict[str, Decimal] = {}
    for step, as_of in enumerate(decision_times):
        if on_checkpoint is not None:
            on_checkpoint("session_boundary")
        features: dict[str, FeatureWindow] = {}
        current_bars: dict[str, Bar] = {}
        for key in ordered_keys:
            first_index = first_index_by_key[key]
            if step < first_index:
                # 晚上市标的在首次出现前不进入特征页。
                continue
            series = bar_series[key]
            bar = series[step - first_index]
            current_bars[key] = bar
            histories[key].append(bar)
            # 点时边界：已收盘 bar 的可用时间就是收盘时刻，只纳入不晚于 as_of 的输入。
            window_bars = tuple(histories[key][-lookback_bars:])
            atr_value = atr_states[key].update(
                float(bar.high), float(bar.low), float(bar.close)
            )
            features[key] = FeatureWindow(bars=window_bars, atr14=atr_value)

        current_month = _decision_month(as_of, current_bars, exchanges_by_key)
        if state.month_key is None:
            state.month_key = current_month
        elif current_month > state.month_key:
            state.reset_month(current_month)

        bar_records: list[ExecutionRecord] = []
        if pending_rejection is not None:
            bar_records.append(pending_rejection)
            pending_rejection = None
        if pending_action is not None:
            # 调止损先于开盘跳空检查与本根任何撮合生效。
            bar_records.extend(
                _execute_stop_updates(state, pending_action.stop_updates, specs)
            )
        # 已有批次的开盘跳空止损先于排队平仓与开仓结算并更新资源。
        bar_records.extend(
            _trigger_opening_gap_stops(
                state,
                session_index=step,
                current_bars=current_bars,
                specs=specs,
                tradability=checked_tradability,
            )
        )
        if pending_action is not None and _action_has_intents(pending_action):
            bar_records.extend(
                _execute_action(
                    state,
                    pending_action,
                    session_index=step,
                    decision_closes=pending_closes,
                    current_bars=current_bars,
                    specs=specs,
                    tradability=checked_tradability,
                )
            )
        # 盘中止损在开平仓之后检查全部仍在场批次，包含本根新开批次。
        bar_records.extend(
            _trigger_intraday_protective_stops(
                state,
                session_index=step,
                current_bars=current_bars,
                specs=specs,
                tradability=checked_tradability,
            )
        )
        for record in bar_records:
            ledger.append(
                ExecutionEvent(
                    seq=len(ledger) + 1,
                    session_ts=as_of,
                    kind=record.kind,
                    reason=record.reason,
                    instrument_key=record.instrument_key,
                    lot_id=record.lot_id,
                    price=record.price,
                    qty=record.qty,
                    fee=record.fee,
                    realized_pnl=record.realized_pnl,
                )
            )
        last_execution: tuple[ExecutionRecord, ...] | None = (
            tuple(bar_records) if bar_records else None
        )
        _update_favorable_extremes(state, current_bars)

        known_at = (
            max(bar.ts for window in features.values() for bar in window.bars)
            if features
            else as_of
        )
        account_snapshot = state.snapshot()
        observation = Observation(
            as_of=as_of,
            known_at=known_at,
            features=features,
            account=account_snapshot,
            positions=tuple(lot.view() for lot in state.lots),
            last_execution=last_execution,
        )
        # 收盘快照与 Observation 同一时点：当日全部事件与有利极值更新完成后、
        # 调用策略之前；报告视图带未摊销开仓费，但不进入 Observation。
        snapshots.append(
            DailySnapshot(
                as_of=as_of,
                account=account_snapshot,
                positions=tuple(lot.report() for lot in state.lots),
                mark_prices={
                    key: current_bars[key].close
                    for key in ordered_keys
                    if key in current_bars
                },
            )
        )
        if on_progress is not None:
            on_progress(step + 1, total_sessions)
        if step + 1 < len(decision_times):
            action = policy(observation)
            decision_closes = {
                key: window.bars[-1].close for key, window in features.items()
            }
            rejection = _validate_action(
                action,
                positions=observation.positions,
                decision_closes=decision_closes,
                specs=specs,
            )
            if rejection is not None:
                # 整批拒绝：下一根只报告拒绝，不执行任何半批动作，也不消耗 lot_id。
                pending_action = None
                pending_rejection = rejection
                pending_closes = {}
            else:
                pending_action = action
                pending_rejection = None
                pending_closes = decision_closes
        final_observation = observation

    if final_observation is None:
        raise ValueError("bars 不能为空")
    return BacktestResult(
        final_observation=final_observation,
        execution_ledger=tuple(ledger),
        snapshots=tuple(snapshots),
        trades=tuple(state.trades),
    )
