"""回测输入检查、交易日历对齐和交易所本地月界。"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from app.domain.enums import Exchange
from app.domain.environment import (
    BacktestEnvironment,
    InstrumentSpec,
    Tradability,
    TradingCalendar,
    _validate_tradability,
    validate_instrument_spec,
)
from app.domain.market import validate_ohlc_prices
from app.domain.strategy import Bar, Policy
from app.domain.symbols import parse_instrument_key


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


def decision_month(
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


@dataclass(frozen=True, slots=True)
class BacktestInputs:
    """推进会话前已校验的环境与行情。首个会话下标允许各标的上市时间不同。"""

    capital: Decimal
    tradability: Tradability
    specs: dict[str, InstrumentSpec]
    bar_series: dict[str, list[Bar]]
    first_index_by_key: dict[str, int]
    exchanges_by_key: dict[str, Exchange]


def prepare_backtest_inputs(
    *,
    initial_capital: Decimal,
    bars: Sequence[Bar] | Mapping[str, Sequence[Bar]],
    environment: BacktestEnvironment,
    lookback_bars: int,
    policy: Policy,
    on_progress: Callable[[int, int], None] | None = None,
    on_checkpoint: Callable[[str], None] | None = None,
) -> BacktestInputs:
    """按调用契约依次校验参数、环境、行情和日历，在初始化账户前拒绝无效输入。"""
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
    exchanges_by_key = {
        key: parse_instrument_key(key)[1] for key in specs
    }
    return BacktestInputs(
        capital=capital,
        tradability=checked_tradability,
        specs=specs,
        bar_series=bar_series,
        first_index_by_key=first_index_by_key,
        exchanges_by_key=exchanges_by_key,
    )
