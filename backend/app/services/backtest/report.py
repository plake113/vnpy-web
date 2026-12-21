"""报告层收盘盯市估值与逐日结果（issue #46）。

本模块是独立于回测引擎的报告层：只读取 :class:`BacktestResult` 的逐日收盘快照与
在场批次，不修改快照、账户、执行账本、成交或止损行为，也不访问行情库与数据库。

盯市口径：

- 批次浮动盈亏（gross，不含费用）＝ 方向符号 ×（收盘标记价 − 入场价）× 剩余数量，
  多头符号 +1、空头符号 −1；
- 未摊销开仓费 ＝ 全部在场批次仍挂账的剩余开仓费之和；
- 盯市净值 ``nav = realized_equity + 未实现盈亏合计 − 未摊销开仓费``；
- 每日盈亏 ``daily_pnl = nav_t − 前值``，首日前值取 ``initial_capital``，此后取前
  一交易日 ``nav``；前值非正时当日收益率无定义，置 ``None`` 并在同一行记录原因；
- 暴露按收盘标记价计算：``gross_exposure = Σ |remaining_qty| × mark_price``，
  ``net_exposure = Σ 方向符号 × remaining_qty × mark_price``；``market_value`` 与
  ``gross_exposure`` 同按收盘市值绝对值合计；
- 逐日回撤分别为盯市 ``nav`` 曲线与已实现权益曲线独立计算，两条曲线都以
  ``initial_capital`` 作为历史峰值起点：``peak_t = max(initial, values_1..t)``，
  ``drawdown_amount = peak_t − value_t``，``drawdown_pct = 1 − value_t / peak_t``；
  ``peak_t <= 0`` 时幅度无定义，置 ``None`` 并在同一行记录原因；
- 盯市结果只存在于报告层对象，不写回 :class:`AccountSnapshot`。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from app.domain.backtest import BacktestResult, DailySnapshot, LotReport
from app.domain.enums import Direction

__all__ = [
    "DailyPositionReport",
    "DailyReport",
    "DailyReportRow",
    "build_daily_report",
]


@dataclass(frozen=True, slots=True)
class DailyPositionReport:
    """某交易日收盘时一个在场批次的盯市明细。"""

    as_of: datetime
    lot_id: int
    instrument_key: str
    direction: Direction
    entry_time: datetime
    entry_price: Decimal
    remaining_qty: int
    initial_stop: Decimal
    current_stop: Decimal
    favorable_extreme: Decimal
    mark_price: Decimal
    unrealized_pnl: Decimal
    unamortized_open_fee: Decimal


@dataclass(frozen=True, slots=True)
class DailyReportRow:
    """某个交易日的收盘盯市结果，并保留完整 v1 账户与月度风险字段。

    :param unrealized_pnl: 全部在场批次浮动盈亏（gross，不含费用）之和
    :param unamortized_open_fee: 全部在场批次剩余未摊销开仓费之和
    :param nav: ``realized_equity + unrealized_pnl - unamortized_open_fee``
    :param daily_pnl: 当日 ``nav`` 减前值（首日取 ``initial_capital``）
    :param daily_return: ``nav / 前值 - 1``；前值非正时为 ``None``
    :param daily_return_unavailable_reason: 收益率无定义时的原因；有定义时为 ``None``
    :param position_qty: 持仓数量绝对值合计 ``Σ |remaining_qty|``
    :param market_value: 收盘持仓市值 ``Σ |remaining_qty| × mark_price``
    :param gross_exposure: 总敞口 ``Σ |remaining_qty| × mark_price``
    :param net_exposure: 净敞口 ``Σ 方向符号 × remaining_qty × mark_price``
    :param nav_peak: 盯市净值历史峰值 ``max(initial_capital, nav_1..nav_t)``
    :param nav_drawdown_amount: 盯市净值回撤金额 ``nav_peak − nav``
    :param nav_drawdown_pct: 盯市净值回撤幅度 ``1 − nav / nav_peak``；峰值非正时为 ``None``
    :param nav_drawdown_pct_unavailable_reason: 盯市净值回撤幅度无定义时的原因
    :param realized_equity_peak: 已实现权益历史峰值
    :param realized_equity_drawdown_amount: 已实现权益回撤金额 ``peak − realized_equity``
    :param realized_equity_drawdown_pct: 已实现权益回撤幅度；峰值非正时为 ``None``
    :param realized_equity_drawdown_pct_unavailable_reason: 已实现权益回撤幅度无定义时的原因
    :param positions: 按批次创建顺序排列的逐日持仓明细
    """

    as_of: datetime
    initial_capital: Decimal
    realized_equity: Decimal
    available_funds: Decimal
    month_start_equity: Decimal
    monthly_limit: Decimal
    month_realized_loss: Decimal
    month_reserved_risk: Decimal
    unrealized_pnl: Decimal
    unamortized_open_fee: Decimal
    nav: Decimal
    daily_pnl: Decimal
    daily_return: Decimal | None
    daily_return_unavailable_reason: str | None
    position_qty: int
    market_value: Decimal
    gross_exposure: Decimal
    net_exposure: Decimal
    nav_peak: Decimal
    nav_drawdown_amount: Decimal
    nav_drawdown_pct: Decimal | None
    nav_drawdown_pct_unavailable_reason: str | None
    realized_equity_peak: Decimal
    realized_equity_drawdown_amount: Decimal
    realized_equity_drawdown_pct: Decimal | None
    realized_equity_drawdown_pct_unavailable_reason: str | None
    positions: tuple[DailyPositionReport, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "positions", tuple(self.positions))


@dataclass(frozen=True, slots=True)
class DailyReport:
    """一次运行的逐日盯市报告：每个交易日一行，持仓明细附在对应日行内。"""

    rows: tuple[DailyReportRow, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "rows", tuple(self.rows))

    @property
    def session_count(self) -> int:
        """报告覆盖的交易日数量。"""
        return len(self.rows)

    @property
    def positions(self) -> tuple[DailyPositionReport, ...]:
        """按交易日与批次创建顺序展开的全部逐日持仓明细。"""
        return tuple(position for row in self.rows for position in row.positions)


def _is_aware_datetime(value: object) -> bool:
    return (
        isinstance(value, datetime)
        and value.tzinfo is not None
        and value.utcoffset() is not None
    )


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


def _direction_sign(direction: Direction) -> Decimal:
    if direction is Direction.LONG:
        return Decimal("1")
    if direction is Direction.SHORT:
        return Decimal("-1")
    raise ValueError(f"批次方向必须是 LONG 或 SHORT：{direction!r}")


def _mark_position(snapshot: DailySnapshot, lot: LotReport) -> DailyPositionReport:
    if not isinstance(lot, LotReport):
        raise ValueError(f"快照持仓必须是 LotReport：{lot!r}")
    if (
        isinstance(lot.remaining_qty, bool)
        or not isinstance(lot.remaining_qty, int)
        or lot.remaining_qty <= 0
    ):
        raise ValueError(
            f"批次 {lot.lot_id} 的剩余数量必须为正整数：{lot.remaining_qty!r}"
        )
    mark_price = snapshot.mark_prices.get(lot.instrument_key)
    if mark_price is None:
        raise ValueError(
            f"快照 {snapshot.as_of!r} 缺少品种 {lot.instrument_key!r} 的收盘标记价"
        )
    _require_decimal(
        mark_price,
        f"mark_prices[{lot.instrument_key!r}]",
        strictly_positive=True,
    )
    _require_decimal(
        lot.entry_price,
        f"批次 {lot.lot_id} 的 entry_price",
        strictly_positive=True,
    )
    _require_decimal(
        lot.unamortized_open_fee,
        f"批次 {lot.lot_id} 的 unamortized_open_fee",
        non_negative=True,
    )
    sign = _direction_sign(lot.direction)
    unrealized_pnl = (
        sign
        * (mark_price - lot.entry_price)
        * Decimal(lot.remaining_qty)
    )
    return DailyPositionReport(
        as_of=snapshot.as_of,
        lot_id=lot.lot_id,
        instrument_key=lot.instrument_key,
        direction=lot.direction,
        entry_time=lot.entry_time,
        entry_price=lot.entry_price,
        remaining_qty=lot.remaining_qty,
        initial_stop=lot.initial_stop,
        current_stop=lot.current_stop,
        favorable_extreme=lot.favorable_extreme,
        mark_price=mark_price,
        unrealized_pnl=unrealized_pnl,
        unamortized_open_fee=lot.unamortized_open_fee,
    )


def _drawdown_fields(
    value: Decimal,
    previous_peak: Decimal,
    *,
    curve_name: str,
) -> tuple[Decimal, Decimal, Decimal | None, str | None]:
    peak = max(previous_peak, value)
    amount = peak - value
    if peak > 0:
        pct: Decimal | None = Decimal("1") - value / peak
        reason: str | None = None
    else:
        pct = None
        reason = f"{curve_name}历史峰值非正数（{peak}），回撤幅度无定义"
    return peak, amount, pct, reason


def _build_row(
    snapshot: DailySnapshot,
    *,
    previous_nav: Decimal,
    previous_nav_peak: Decimal,
    previous_realized_equity_peak: Decimal,
) -> tuple[DailyReportRow, Decimal, Decimal, Decimal]:
    account = snapshot.account
    positions = tuple(_mark_position(snapshot, lot) for lot in snapshot.positions)
    unrealized_pnl = sum(
        (position.unrealized_pnl for position in positions), Decimal("0")
    )
    unamortized_open_fee = sum(
        (position.unamortized_open_fee for position in positions), Decimal("0")
    )
    nav = account.realized_equity + unrealized_pnl - unamortized_open_fee
    daily_pnl = nav - previous_nav
    if previous_nav > 0:
        daily_return: Decimal | None = nav / previous_nav - Decimal("1")
        unavailable_reason: str | None = None
    else:
        daily_return = None
        unavailable_reason = (
            f"前值为非正数（{previous_nav}），当日收益率无定义"
        )
    position_qty = sum(position.remaining_qty for position in positions)
    market_value = sum(
        (
            position.mark_price * Decimal(position.remaining_qty)
            for position in positions
        ),
        Decimal("0"),
    )
    net_exposure = sum(
        (
            _direction_sign(position.direction)
            * position.mark_price
            * Decimal(position.remaining_qty)
            for position in positions
        ),
        Decimal("0"),
    )
    nav_peak, nav_dd_amount, nav_dd_pct, nav_dd_reason = _drawdown_fields(
        nav,
        previous_nav_peak,
        curve_name="盯市净值",
    )
    (
        realized_peak,
        realized_dd_amount,
        realized_dd_pct,
        realized_dd_reason,
    ) = _drawdown_fields(
        account.realized_equity,
        previous_realized_equity_peak,
        curve_name="已实现权益",
    )
    row = DailyReportRow(
        as_of=snapshot.as_of,
        initial_capital=account.initial_capital,
        realized_equity=account.realized_equity,
        available_funds=account.available_funds,
        month_start_equity=account.month_start_equity,
        monthly_limit=account.monthly_limit,
        month_realized_loss=account.month_realized_loss,
        month_reserved_risk=account.month_reserved_risk,
        unrealized_pnl=unrealized_pnl,
        unamortized_open_fee=unamortized_open_fee,
        nav=nav,
        daily_pnl=daily_pnl,
        daily_return=daily_return,
        daily_return_unavailable_reason=unavailable_reason,
        position_qty=position_qty,
        market_value=market_value,
        gross_exposure=market_value,
        net_exposure=net_exposure,
        nav_peak=nav_peak,
        nav_drawdown_amount=nav_dd_amount,
        nav_drawdown_pct=nav_dd_pct,
        nav_drawdown_pct_unavailable_reason=nav_dd_reason,
        realized_equity_peak=realized_peak,
        realized_equity_drawdown_amount=realized_dd_amount,
        realized_equity_drawdown_pct=realized_dd_pct,
        realized_equity_drawdown_pct_unavailable_reason=realized_dd_reason,
        positions=positions,
    )
    return row, nav, nav_peak, realized_peak


def build_daily_report(result: BacktestResult) -> DailyReport:
    """由内存运行结果的逐日收盘快照构建收盘盯市报告。

    只做只读派生：不修改 ``result``、账户快照或策略可见对象。首日前值取
    ``initial_capital``，其后以前一交易日 ``nav`` 为前值；每个交易日的
    ``nav`` 均可由 ``realized_equity + 未实现盈亏合计 − 未摊销开仓费`` 逐批复算。
    盯市净值与已实现权益的回撤各自以 ``initial_capital`` 为峰值起点独立派生，
    互不混用，也不计算最大回撤、修复日、最长水下期或补偿比率。

    :raises ValueError: 结果类型非法、没有快照、时间未严格递增、初始资金不一致
        或持仓缺少/带有非法收盘标记价等输入契约错误
    """
    if not isinstance(result, BacktestResult):
        raise ValueError(f"result 必须是 BacktestResult：{result!r}")
    snapshots = tuple(result.snapshots)
    if not snapshots:
        raise ValueError("回测结果没有逐日快照，无法生成每日盯市报告")

    initial_capital = snapshots[0].account.initial_capital
    _require_decimal(initial_capital, "initial_capital", non_negative=True)

    rows: list[DailyReportRow] = []
    previous_ts: datetime | None = None
    previous_nav = initial_capital
    previous_nav_peak = initial_capital
    previous_realized_equity_peak = initial_capital
    for index, snapshot in enumerate(snapshots):
        if not isinstance(snapshot, DailySnapshot):
            raise ValueError(f"snapshots[{index}] 必须是 DailySnapshot：{snapshot!r}")
        if not _is_aware_datetime(snapshot.as_of):
            raise ValueError(
                f"snapshots[{index}].as_of 必须是带时区的 datetime："
                f"{snapshot.as_of!r}"
            )
        if previous_ts is not None and snapshot.as_of <= previous_ts:
            raise ValueError(
                f"snapshots[{index}].as_of 必须严格递增："
                f"{snapshot.as_of!r} <= {previous_ts!r}"
            )
        if snapshot.account.initial_capital != initial_capital:
            raise ValueError(
                f"snapshots[{index}].account.initial_capital 必须与首份快照一致："
                f"{snapshot.account.initial_capital!r} != {initial_capital!r}"
            )
        row, nav, previous_nav_peak, previous_realized_equity_peak = _build_row(
            snapshot,
            previous_nav=previous_nav,
            previous_nav_peak=previous_nav_peak,
            previous_realized_equity_peak=previous_realized_equity_peak,
        )
        rows.append(row)
        previous_ts = snapshot.as_of
        previous_nav = nav
    return DailyReport(rows=tuple(rows))
