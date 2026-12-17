"""v1 纯内存回测核心的公开运行入口。

本模块是策略契约的第一个公开接缝：调用方提供初始本金、已收盘 bar 序列、
品种交易规格、``lookback_bars`` 与 ``Policy``，同步按统一 K 线时钟逐根推进。
当前切片建立只读 Observation 与固定长度回看窗口（每根观测只纳入可用时间不晚于
``as_of`` 的已收盘 bar，末尾为当根 bar，历史上限为 ``lookback_bars``；``atr14``
仍为空、账户为初始快照），不产生任何成交；后续票在此骨架上接入 ATR、多标的时钟与撮合。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from app.domain.strategy import (
    MONTHLY_RISK_LIMIT_RATIO,
    AccountSnapshot,
    Action,
    Bar,
    Close,
    ExecutionRecord,
    FeatureWindow,
    InstrumentSpec,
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
    "BacktestResult",
    "Bar",
    "Close",
    "ExecutionRecord",
    "FeatureWindow",
    "InstrumentSpec",
    "LotView",
    "Observation",
    "Open",
    "Policy",
    "StopUpdate",
    "run_backtest",
]


@dataclass(frozen=True, slots=True)
class BacktestResult:
    """一次运行的结果：最后一根 bar 的 Observation 与按发生顺序排列的执行记录。"""

    final_observation: Observation
    executions: tuple[ExecutionRecord, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "executions", tuple(self.executions))

    @property
    def observation(self) -> Observation:
        """最终 Observation 的别名。"""
        return self.final_observation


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


def _validate_instrument_spec(spec: object) -> InstrumentSpec:
    if not isinstance(spec, InstrumentSpec):
        raise ValueError(f"instrument_spec 必须是 InstrumentSpec：{spec!r}")
    if not isinstance(spec.instrument_key, str):
        raise ValueError(f"instrument_key 必须是字符串：{spec.instrument_key!r}")
    parse_instrument_key(spec.instrument_key)
    _require_decimal(spec.price_tick, "instrument_spec.price_tick", strictly_positive=True)
    _require_positive_int(spec.min_trade_unit, "instrument_spec.min_trade_unit")
    _require_decimal(spec.slippage, "instrument_spec.slippage", non_negative=True)
    _require_decimal(spec.fee_per_unit, "instrument_spec.fee_per_unit", non_negative=True)
    return spec


def _is_aware_datetime(value: object) -> bool:
    if not isinstance(value, datetime):
        return False
    return value.tzinfo is not None and value.utcoffset() is not None


def _validate_bar(bar: object, index: int) -> Bar:
    if not isinstance(bar, Bar):
        raise ValueError(f"bars[{index}] 必须是 Bar：{bar!r}")
    if not _is_aware_datetime(bar.ts):
        raise ValueError(f"bars[{index}].ts 必须是带时区的 datetime：{bar.ts!r}")
    prefix = f"bars[{index}]"
    _require_decimal(bar.open, f"{prefix}.open", strictly_positive=True)
    _require_decimal(bar.high, f"{prefix}.high", strictly_positive=True)
    _require_decimal(bar.low, f"{prefix}.low", strictly_positive=True)
    _require_decimal(bar.close, f"{prefix}.close", strictly_positive=True)
    _require_decimal(bar.volume, f"{prefix}.volume", non_negative=True)
    if not isinstance(bar.buyable, bool):
        raise ValueError(f"{prefix}.buyable 必须是 bool：{bar.buyable!r}")
    if not isinstance(bar.sellable, bool):
        raise ValueError(f"{prefix}.sellable 必须是 bool：{bar.sellable!r}")
    return bar


def _validate_bars(bars: object) -> list[Bar]:
    if isinstance(bars, (str, bytes, bytearray, Mapping)) or not isinstance(bars, Iterable):
        raise ValueError(f"bars 必须是可迭代的 bar 序列：{bars!r}")
    bar_list = [_validate_bar(item, index) for index, item in enumerate(bars)]
    if not bar_list:
        raise ValueError("bars 不能为空")

    previous_ts: datetime | None = None
    for index, bar in enumerate(bar_list):
        if previous_ts is not None and bar.ts <= previous_ts:
            raise ValueError(f"bars[{index}].ts 必须严格递增：{bar.ts!r} <= {previous_ts!r}")
        previous_ts = bar.ts
    return bar_list


def run_backtest(
    *,
    initial_capital: Decimal,
    bars: Sequence[Bar],
    instrument_spec: InstrumentSpec,
    lookback_bars: int,
    policy: Policy,
) -> BacktestResult:
    """同步、纯内存地逐根推进回测并返回最终 Observation 与运行记录。

    :param initial_capital: 初始本金，非负 ``Decimal``
    :param bars: 单个标的的已收盘 bar 序列，时间严格递增
    :param instrument_spec: 品种交易规格，与 ``bars`` 属于同一标的
    :param lookback_bars: 滚动观察窗口长度，正整数
    :param policy: 无状态 ``Policy``；只在仍有下一根 bar 时接收 Observation
    :raises ValueError: 任何输入契约错误都在推进状态前被拒绝
    """
    capital = _require_decimal(initial_capital, "initial_capital", non_negative=True)
    _require_positive_int(lookback_bars, "lookback_bars")
    if not callable(policy):
        raise ValueError(f"policy 必须可调用：{policy!r}")

    spec = _validate_instrument_spec(instrument_spec)
    bar_list = _validate_bars(bars)

    account = AccountSnapshot(
        initial_capital=capital,
        realized_equity=capital,
        available_funds=capital,
        month_start_equity=capital,
        monthly_limit=capital * MONTHLY_RISK_LIMIT_RATIO,
        month_realized_loss=Decimal("0"),
        month_reserved_risk=Decimal("0"),
    )

    final_observation: Observation | None = None
    history: list[Bar] = []
    for index, bar in enumerate(bar_list):
        history.append(bar)
        as_of = bar.ts
        # 点时边界：已收盘 bar 的可用时间就是收盘时刻，只纳入不晚于 as_of 的输入。
        visible_bars = [item for item in history if item.ts <= as_of]
        window_bars = tuple(visible_bars[-lookback_bars:])
        known_at = max(item.ts for item in window_bars)
        features = {
            spec.instrument_key: FeatureWindow(bars=window_bars, atr14=None),
        }
        observation = Observation(
            as_of=as_of,
            known_at=known_at,
            features=features,
            account=account,
            positions=(),
            last_execution=None,
        )
        if index + 1 < len(bar_list):
            policy(observation)
        final_observation = observation

    if final_observation is None:
        raise ValueError("bars 不能为空")
    return BacktestResult(final_observation=final_observation, executions=())
