"""v1 纯内存回测核心的公开运行入口。

本模块是策略契约的第一个公开接缝：调用方提供初始本金、已收盘 bar 序列、
品种交易规格、``lookback_bars`` 与 ``Policy``，同步按统一 K 线时钟逐根推进。
当前切片建立只读 Observation、固定长度回看窗口与全历史 ATR14（每根观测只纳入可用
时间不晚于 ``as_of`` 的已收盘 bar，末尾为当根 bar，历史上限为 ``lookback_bars``；
``atr14`` 用该标的截至 ``as_of`` 的完整已收盘历史按 TA-Lib Wilder ATR(14) 计算，
预热不足或非有限值为空；账户为初始快照），支持多标的共用同一决策时钟与晚上市标的，
不产生任何成交；后续票在此骨架上接入撮合与风险规则。
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from app.domain.indicators import wilder_atr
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


def _validate_bar(bar: object, index: int, *, label: str = "bars") -> Bar:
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
    if not isinstance(bar.buyable, bool):
        raise ValueError(f"{prefix}.buyable 必须是 bool：{bar.buyable!r}")
    if not isinstance(bar.sellable, bool):
        raise ValueError(f"{prefix}.sellable 必须是 bool：{bar.sellable!r}")
    return bar


def _validate_bars(bars: object, *, label: str = "bars") -> list[Bar]:
    if isinstance(bars, (str, bytes, bytearray, Mapping)) or not isinstance(bars, Iterable):
        raise ValueError(f"{label} 必须是可迭代的 bar 序列：{bars!r}")
    bar_list = [_validate_bar(item, index, label=label) for index, item in enumerate(bars)]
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


def _resolve_instrument_specs(
    instrument_spec: object, *, multi: bool
) -> dict[str, InstrumentSpec]:
    """把单个规格或按 instrument_key 索引的规格集合归一为映射。"""
    if isinstance(instrument_spec, InstrumentSpec):
        if multi:
            raise ValueError(
                "多标的 bars 必须按 instrument_key 提供 instrument_spec 映射或规格列表"
            )
        spec = _validate_instrument_spec(instrument_spec)
        return {spec.instrument_key: spec}

    if isinstance(instrument_spec, Mapping):
        if not multi:
            raise ValueError("单标的 bars 只接受单个 InstrumentSpec")
        if not instrument_spec:
            raise ValueError("instrument_spec 不能为空")
        specs: dict[str, InstrumentSpec] = {}
        for key, raw_spec in instrument_spec.items():
            if not isinstance(key, str):
                raise ValueError(f"instrument_spec 键必须是 instrument_key 字符串：{key!r}")
            spec = _validate_instrument_spec(raw_spec)
            if spec.instrument_key != key:
                raise ValueError(
                    f"instrument_spec 键 {key!r} 与规格的 instrument_key "
                    f"{spec.instrument_key!r} 不一致"
                )
            specs[key] = spec
        return specs

    if (
        multi
        and not isinstance(instrument_spec, (str, bytes, bytearray))
        and isinstance(instrument_spec, Iterable)
    ):
        specs = {}
        for index, raw_spec in enumerate(instrument_spec):
            spec = _validate_instrument_spec(raw_spec)
            if spec.instrument_key in specs:
                raise ValueError(
                    f"instrument_spec[{index}] 重复的 instrument_key：{spec.instrument_key!r}"
                )
            specs[spec.instrument_key] = spec
        if not specs:
            raise ValueError("instrument_spec 不能为空")
        return specs

    raise ValueError(
        f"instrument_spec 必须是 InstrumentSpec 或按 instrument_key 索引的映射：{instrument_spec!r}"
    )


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
            series_by_key[key] = _validate_bars(series, label=f"bars[{key!r}]")
        return series_by_key

    if multi:
        raise ValueError("多标的 instrument_spec 需要配合按 instrument_key 索引的 bars 映射")
    spec_key = next(iter(specs))
    return {spec_key: _validate_bars(bars)}


_ATR_PERIOD = 14


def _decimal_atr14(
    highs: list[float], lows: list[float], closes: list[float]
) -> Decimal | None:
    """用截至当前 bar 的完整历史算 ATR14 并转成 Decimal；非有限值为空。"""
    raw = wilder_atr(highs, lows, closes, _ATR_PERIOD)
    if not math.isfinite(raw):
        return None
    return Decimal(str(raw))


def _decision_clock(bar_series: Mapping[str, list[Bar]]) -> list[datetime]:
    """合并全部标的的收盘时刻并校验每个标的与其首次出现后的时钟完全对齐。"""
    decision_times = sorted(
        {bar.ts for series in bar_series.values() for bar in series}
    )
    index_by_ts = {ts: index for index, ts in enumerate(decision_times)}
    for key, series in bar_series.items():
        first_index = index_by_ts[series[0].ts]
        expected = decision_times[first_index:]
        actual = [bar.ts for bar in series]
        if actual != expected:
            raise ValueError(
                f"标的 {key!r} 的 bar 时间未能与统一决策时钟对齐："
                "从首次出现到运行结束每个决策时刻都必须有该标的的 bar"
            )
    return decision_times


def run_backtest(
    *,
    initial_capital: Decimal,
    bars: Sequence[Bar] | Mapping[str, Sequence[Bar]],
    instrument_spec: InstrumentSpec | Mapping[str, InstrumentSpec] | Iterable[InstrumentSpec],
    lookback_bars: int,
    policy: Policy,
) -> BacktestResult:
    """同步、纯内存地按统一决策时钟逐根推进回测并返回最终 Observation 与运行记录。

    :param initial_capital: 初始本金，非负 ``Decimal``
    :param bars: 单个标的的 bar 序列，或按 ``instrument_key`` 索引的多标的 bar 映射；
        每个序列时间严格递增，同一决策时刻各启用标的都须有 bar
    :param instrument_spec: 品种交易规格；单标的传 ``InstrumentSpec``，多标的传按
        ``instrument_key`` 索引的映射或规格序列
    :param lookback_bars: 每个标的各自的滚动观察窗口长度，正整数
    :param policy: 无状态 ``Policy``；只在仍有下一个决策时刻时接收 Observation
    :raises ValueError: 任何输入契约错误都在推进状态前被拒绝
    """
    capital = _require_decimal(initial_capital, "initial_capital", non_negative=True)
    _require_positive_int(lookback_bars, "lookback_bars")
    if not callable(policy):
        raise ValueError(f"policy 必须可调用：{policy!r}")

    multi = isinstance(bars, Mapping)
    specs = _resolve_instrument_specs(instrument_spec, multi=multi)
    bar_series = _resolve_bar_series(bars, specs, multi=multi)
    decision_times = _decision_clock(bar_series)
    decision_index_by_ts = {ts: index for index, ts in enumerate(decision_times)}
    first_index_by_key = {
        key: decision_index_by_ts[series[0].ts] for key, series in bar_series.items()
    }
    ordered_keys = sorted(bar_series)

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
    histories: dict[str, list[Bar]] = {key: [] for key in bar_series}
    atr_history: dict[str, tuple[list[float], list[float], list[float]]] = {
        key: ([], [], []) for key in bar_series
    }
    for step, as_of in enumerate(decision_times):
        features: dict[str, FeatureWindow] = {}
        for key in ordered_keys:
            first_index = first_index_by_key[key]
            if step < first_index:
                # 晚上市标的在首次出现前不进入特征页。
                continue
            series = bar_series[key]
            bar = series[step - first_index]
            histories[key].append(bar)
            highs, lows, closes = atr_history[key]
            highs.append(float(bar.high))
            lows.append(float(bar.low))
            closes.append(float(bar.close))
            # 点时边界：已收盘 bar 的可用时间就是收盘时刻，只纳入不晚于 as_of 的输入。
            window_bars = tuple(histories[key][-lookback_bars:])
            atr_value = _decimal_atr14(highs, lows, closes)
            features[key] = FeatureWindow(bars=window_bars, atr14=atr_value)
        known_at = max(bar.ts for window in features.values() for bar in window.bars)
        observation = Observation(
            as_of=as_of,
            known_at=known_at,
            features=features,
            account=account,
            positions=(),
            last_execution=None,
        )
        if step + 1 < len(decision_times):
            policy(observation)
        final_observation = observation

    if final_observation is None:
        raise ValueError("bars 不能为空")
    return BacktestResult(final_observation=final_observation, executions=())
