"""V2 日线内存运行服务与运行输入（issue #44）。

把一次日线回测所需的显式输入编排成可复现的 V2 引擎调用：

1. 在推进任何数据读取前校验全部运行输入（缺失无风险利率、非法资金/回看/利率、
   非法日期与策略标识等都拒绝，不设隐式默认）；
2. 载入参考日历 → 校验本地起止交易日区间 → 读取并适配候选日线 → 校验逐会话对齐；
3. 用 ``instruments`` 元数据子集与运行时规格预设组装 :class:`InstrumentSpec`，
   记录四项字段的实际来源；
4. 显式选择 :class:`AlwaysTradable` 作为首版全可交易 overlay 并记入运行上下文，
   不把这一假设藏成引擎默认；
5. 调用纯内存 V2 引擎，返回带运行上下文、最终 ``Observation``、逐日快照、执行事件
   账本与平仓交易明细的内存结果。

服务本身同步、只读：既不写结果文件也不访问数据库，策略通过 ``Policy`` 协议传入。
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from types import MappingProxyType

from app.domain.backtest import (
    BacktestResult,
    ClosedTrade,
    DailySnapshot,
    ExecutionEvent,
    Observation,
    run_backtest,
)
from app.domain.environment import AlwaysTradable, BacktestEnvironment, InstrumentSpec
from app.domain.strategy import ExecutionRecord, Policy
from app.domain.symbols import parse_instrument_key
from app.services.backtest.attribution import (
    AttributionValidation,
    BarAttribution,
)
from app.services.backtest.daily_range import ValidatedDailyInput, load_validated_daily_input
from app.services.backtest.encoding import canonical_decimal, format_utc_datetime
from app.services.backtest.rejections import BacktestInputRejection
from app.services.backtest.spec import (
    InstrumentMetadata,
    InstrumentSpecPreset,
    InstrumentSpecSources,
    assemble_instrument_spec,
)
from app.services.market_store import MARKET_SCHEMA_VERSION, MarketStore

__all__ = [
    "ALWAYS_TRADABLE_NAME",
    "ALWAYS_TRADABLE_VERSION",
    "SNAPSHOT_ALGORITHM",
    "SNAPSHOT_BASIS",
    "RunContext",
    "RunInput",
    "RunResult",
    "compute_data_snapshot_id",
    "run_daily_backtest",
]

#: 首版显式全可交易 overlay 的名称与版本（写入运行上下文与后续 manifest）。
ALWAYS_TRADABLE_NAME = "AlwaysTradable"
ALWAYS_TRADABLE_VERSION = "1"


def _require_date(value: object, name: str) -> date:
    if isinstance(value, datetime) or not isinstance(value, date):
        raise ValueError(f"{name} 必须是 date 日期：{value!r}")
    return value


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


def _require_non_empty_str(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{name} 必须是字符串：{value!r}")
    if not value.strip():
        raise ValueError(f"{name} 不能为空：{value!r}")
    return value


def _validate_strategy_parameters(
    value: object,
) -> Mapping[str, int | Decimal]:
    """校验策略生效参数：名称为非空字符串，值为非布尔整数或有限 Decimal。"""
    if not isinstance(value, Mapping):
        raise ValueError(f"strategy_parameters 必须是映射：{value!r}")
    validated: dict[str, int | Decimal] = {}
    for name, parameter in value.items():
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"策略参数名必须是非空字符串：{name!r}")
        if name != name.strip():
            raise ValueError(f"策略参数名不能包含首尾空白：{name!r}")
        if isinstance(parameter, bool) or not isinstance(parameter, (int, Decimal)):
            raise ValueError(
                f"策略参数 {name} 必须是整数或 Decimal：{parameter!r}"
            )
        if isinstance(parameter, Decimal) and not parameter.is_finite():
            raise ValueError(f"策略参数 {name} 必须是有限数值：{parameter!r}")
        validated[name] = parameter
    return MappingProxyType(dict(sorted(validated.items())))


@dataclass(frozen=True, slots=True)
class RunInput:
    """一次日线回测运行的全部显式输入；构造时即完成校验，不设隐式默认。

    :param instrument_key: 跨交易所合约键，如 ``600000.XSHG``
    :param start_date: 起始交易日（Asia/Shanghai 本地日期，含端点）
    :param end_date: 结束交易日（Asia/Shanghai 本地日期，含端点）
    :param initial_capital: 正的初始资金（``Decimal``）
    :param lookback_bars: 正整数回看窗口长度
    :param risk_free_rate_annual: 必须显式给出的年化无风险利率（十进制小数，
        0 可以但必须明确传入）
    :param spec_preset: 运行时显式交易规格预设
    :param policy: 任意实现 ``Policy`` 协议的可调用策略
    :param strategy_id: 策略标识（写入运行上下文）
    :param strategy_version: 策略版本（写入运行上下文）
    :param strategy_parameters: 实际生效的策略专属参数（写入运行上下文与结果包）
    :param metadata: 可选的 ``instruments`` 元数据子集；缺失项仍由预设补齐
    """

    instrument_key: str
    start_date: date
    end_date: date
    initial_capital: Decimal
    lookback_bars: int
    risk_free_rate_annual: Decimal
    spec_preset: InstrumentSpecPreset
    policy: Policy
    strategy_id: str
    strategy_version: str
    strategy_parameters: Mapping[str, int | Decimal] = field(
        default_factory=dict
    )
    metadata: InstrumentMetadata | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.instrument_key, str):
            raise ValueError(f"instrument_key 必须是字符串：{self.instrument_key!r}")
        parse_instrument_key(self.instrument_key)
        _require_date(self.start_date, "start_date")
        _require_date(self.end_date, "end_date")
        if self.start_date > self.end_date:
            raise ValueError(
                f"起始交易日 {self.start_date.isoformat()} 不能晚于结束交易日 "
                f"{self.end_date.isoformat()}"
            )
        _require_decimal(
            self.initial_capital, "initial_capital", strictly_positive=True
        )
        _require_positive_int(self.lookback_bars, "lookback_bars")
        _require_decimal(
            self.risk_free_rate_annual, "risk_free_rate_annual", non_negative=True
        )
        if not isinstance(self.spec_preset, InstrumentSpecPreset):
            raise ValueError(
                f"spec_preset 必须是 InstrumentSpecPreset：{self.spec_preset!r}"
            )
        if not callable(self.policy):
            raise ValueError(f"policy 必须可调用：{self.policy!r}")
        _require_non_empty_str(self.strategy_id, "strategy_id")
        _require_non_empty_str(self.strategy_version, "strategy_version")
        policy_id = getattr(self.policy, "strategy_id", None)
        if policy_id is not None and policy_id != self.strategy_id:
            raise ValueError(
                f"strategy_id 与策略实例标识不一致："
                f"{self.strategy_id!r} != {policy_id!r}"
            )
        policy_version = getattr(self.policy, "strategy_version", None)
        if policy_version is not None and policy_version != self.strategy_version:
            raise ValueError(
                f"strategy_version 与策略实例版本不一致："
                f"{self.strategy_version!r} != {policy_version!r}"
            )
        object.__setattr__(
            self,
            "strategy_parameters",
            _validate_strategy_parameters(self.strategy_parameters),
        )
        if self.metadata is not None and not isinstance(
            self.metadata, InstrumentMetadata
        ):
            raise ValueError(
                f"metadata 必须是 InstrumentMetadata 或 None：{self.metadata!r}"
            )


@dataclass(frozen=True, slots=True)
class RunContext:
    """已校验的运行输入、实际会话区间、规格来源与显式环境假设。"""

    instrument_key: str
    start_date: date
    end_date: date
    initial_capital: Decimal
    lookback_bars: int
    risk_free_rate_annual: Decimal
    spec_preset: InstrumentSpecPreset
    policy: Policy
    strategy_id: str
    strategy_version: str
    metadata: InstrumentMetadata | None
    sessions: tuple[datetime, ...]
    instrument_spec: InstrumentSpec
    spec_sources: InstrumentSpecSources
    tradability_name: str
    tradability_version: str
    market_schema_version: int
    data_snapshot_id: str
    bar_attribution: tuple[BarAttribution, ...] = ()
    attribution_validation: AttributionValidation | None = None
    strategy_parameters: Mapping[str, int | Decimal] = field(
        default_factory=dict
    )

    def __post_init__(self) -> None:
        sessions = tuple(self.sessions)
        if not sessions:
            raise ValueError("sessions 不能为空")
        object.__setattr__(self, "sessions", sessions)
        object.__setattr__(self, "bar_attribution", tuple(self.bar_attribution))
        object.__setattr__(
            self,
            "strategy_parameters",
            _validate_strategy_parameters(self.strategy_parameters),
        )
        if (
            isinstance(self.market_schema_version, bool)
            or not isinstance(self.market_schema_version, int)
            or self.market_schema_version <= 0
        ):
            raise ValueError(
                "market_schema_version 必须是正整数："
                f"{self.market_schema_version!r}"
            )
        _require_non_empty_str(self.data_snapshot_id, "data_snapshot_id")

    @property
    def first_session(self) -> datetime:
        """实际运行区间的首个交易日会话（UTC 收盘时刻）。"""
        return self.sessions[0]

    @property
    def last_session(self) -> datetime:
        """实际运行区间的最后一个交易日会话（UTC 收盘时刻）。"""
        return self.sessions[-1]

    @property
    def session_count(self) -> int:
        """实际运行的交易日数量。"""
        return len(self.sessions)


@dataclass(frozen=True, slots=True)
class RunResult:
    """内存运行结果：运行上下文与完整 V2 引擎结果。"""

    context: RunContext
    backtest_result: BacktestResult

    @property
    def final_observation(self) -> Observation:
        """最终 Observation（保留既有只读最终状态用法）。"""
        return self.backtest_result.final_observation

    @property
    def snapshots(self) -> tuple[DailySnapshot, ...]:
        """逐日收盘快照。"""
        return self.backtest_result.snapshots

    @property
    def execution_ledger(self) -> tuple[ExecutionEvent, ...]:
        """全运行有序执行事件账本。"""
        return self.backtest_result.execution_ledger

    @property
    def executions(self) -> tuple[ExecutionRecord, ...]:
        """账本记录投影。"""
        return self.backtest_result.executions

    @property
    def trades(self) -> tuple[ClosedTrade, ...]:
        """逐笔平仓交易明细。"""
        return self.backtest_result.trades


_DATA_SNAPSHOT_PREFIX = b"vnpy-web:backtest-daily-data-snapshot:v2\n"
SNAPSHOT_ALGORITHM = "sha256"
SNAPSHOT_BASIS = (
    "校验规则版本、instrument_key、参考交易日历会话、适配后的日线 "
    "OHLCVA、有序 (instrument_key, ts, ingest_batch_id) 与批次证据摘要"
)


def compute_data_snapshot_id(data: ValidatedDailyInput) -> str:
    """对实际消费的日历、适配后 OHLCVA、有序逐行归属与批次证据计算确定性摘要。"""
    instrument_key, sessions, bars = data.instrument_key, data.sessions, data.bars
    attribution, validation = data.attribution, data.validation
    if validation is None:
        raise ValueError("日线缺少归属证据，无法计算快照")
    if len(attribution) != len(bars):
        raise ValueError(
            "快照归属数量与日线数量不一致："
            f"{len(attribution)} != {len(bars)}"
        )
    digest = hashlib.sha256()
    digest.update(_DATA_SNAPSHOT_PREFIX)
    digest.update(b"validation_rule_version:")
    digest.update(validation.rule_version.encode("utf-8"))
    digest.update(b"\n")
    digest.update(instrument_key.encode("utf-8"))
    for moment in sessions:
        digest.update(b"\nsession:")
        digest.update(format_utc_datetime(moment, name="session").encode("utf-8"))
    for bar in bars:
        digest.update(b"\nbar:")
        digest.update(format_utc_datetime(bar.ts, name="bar.ts").encode("utf-8"))
        for label, value in (
            ("open", bar.open),
            ("high", bar.high),
            ("low", bar.low),
            ("close", bar.close),
            ("volume", bar.volume),
            ("amount", bar.amount),
        ):
            digest.update(b",")
            digest.update(
                canonical_decimal(value, name=f"bar.{label}").encode("utf-8")
            )
    for item in attribution:
        digest.update(b"\nattribution:")
        digest.update(item.instrument_key.encode("utf-8"))
        digest.update(b",")
        digest.update(format_utc_datetime(item.ts, name="attribution.ts").encode("utf-8"))
        digest.update(b",")
        digest.update((item.ingest_batch_id or "").encode("utf-8"))
    for batch in validation.batches:
        digest.update(b"\nbatch_evidence:")
        digest.update(batch.batch_id.encode("utf-8"))
        digest.update(b",")
        digest.update(batch.evidence_digest.encode("utf-8"))
        digest.update(b",")
        digest.update(batch.content_digest.encode("utf-8"))
    return f"{SNAPSHOT_ALGORITHM}:{digest.hexdigest()}"


def run_daily_backtest(
    store: MarketStore,
    run_input: RunInput,
    *,
    on_stage: Callable[[str], None] | None = None,
    on_progress: Callable[[int, int], None] | None = None,
    on_checkpoint: Callable[[str], None] | None = None,
) -> RunResult:
    """运行一次单标的日线 V2 内存回测并返回运行上下文与结果。

    调用链固定为：参考日历 → 区间与逐会话完整性校验 → 日线适配 → 规格组装 →
    显式 ``AlwaysTradable`` → V2 引擎。策略实例在调用前已由 :class:`RunInput`
    校验为可调用，本服务不写结果文件、不访问数据库。可选的 ``on_stage`` 在数据
    加载前与引擎运行前分别接收 ``loading``、``simulating``；可选的 ``on_progress``
    在日历确定后以 ``(0, 总会话数)`` 开始，并在每个逐日快照完成后以
    ``(已完成会话数, 总会话数)`` 调用，不影响默认调用与运行结果。可选的
    ``on_checkpoint`` 在读取行情前后（``before_load`` / ``after_load``）、进入模拟前
    （``before_simulating``）以及每个交易会话边界（``session_boundary``）调用，供
    调用方投递协作式取消；抛出异常即中止运行，不影响默认调用与结果。

    :raises ValueError: 运行输入非法、区间/数据/规格校验失败
    """
    if not isinstance(run_input, RunInput):
        raise ValueError(f"run_input 必须是 RunInput：{run_input!r}")
    if on_stage is not None and not callable(on_stage):
        raise ValueError(f"on_stage 必须可调用或为空：{on_stage!r}")
    if on_progress is not None and not callable(on_progress):
        raise ValueError(f"on_progress 必须可调用或为空：{on_progress!r}")
    if on_checkpoint is not None and not callable(on_checkpoint):
        raise ValueError(f"on_checkpoint 必须可调用或为空：{on_checkpoint!r}")
    if on_stage is not None:
        on_stage("loading")
    if on_checkpoint is not None:
        on_checkpoint("before_load")

    validated = load_validated_daily_input(
        store,
        run_input.instrument_key,
        run_input.start_date,
        run_input.end_date,
    )
    if on_checkpoint is not None:
        on_checkpoint("after_load")
    if on_progress is not None:
        on_progress(0, len(validated.sessions))
    validation = validated.validation
    if validation is None:
        raise ValueError("候选日线缺少归属校验结果，拒绝运行")
    try:
        resolved_spec = assemble_instrument_spec(
            run_input.instrument_key,
            run_input.spec_preset,
            metadata=run_input.metadata,
        )
    except BacktestInputRejection as exc:
        raise exc.with_context(
            instrument_key=run_input.instrument_key,
            start_date=run_input.start_date,
            end_date=run_input.end_date,
        ) from exc
    if on_stage is not None:
        on_stage("simulating")
    if on_checkpoint is not None:
        on_checkpoint("before_simulating")
    overlay = AlwaysTradable()
    environment = BacktestEnvironment(
        calendar=validated.calendar,
        instrument_specs={run_input.instrument_key: resolved_spec.spec},
        tradability=overlay,
    )
    backtest_result = run_backtest(
        initial_capital=run_input.initial_capital,
        bars=validated.bars,
        environment=environment,
        lookback_bars=run_input.lookback_bars,
        policy=run_input.policy,
        on_progress=on_progress,
        on_checkpoint=on_checkpoint,
    )
    context = RunContext(
        instrument_key=run_input.instrument_key,
        start_date=run_input.start_date,
        end_date=run_input.end_date,
        initial_capital=run_input.initial_capital,
        lookback_bars=run_input.lookback_bars,
        risk_free_rate_annual=run_input.risk_free_rate_annual,
        spec_preset=run_input.spec_preset,
        policy=run_input.policy,
        strategy_id=run_input.strategy_id,
        strategy_version=run_input.strategy_version,
        metadata=run_input.metadata,
        sessions=validated.sessions,
        instrument_spec=resolved_spec.spec,
        spec_sources=resolved_spec.sources,
        tradability_name=ALWAYS_TRADABLE_NAME,
        tradability_version=ALWAYS_TRADABLE_VERSION,
        market_schema_version=MARKET_SCHEMA_VERSION,
        data_snapshot_id=compute_data_snapshot_id(validated),
        bar_attribution=validated.attribution,
        attribution_validation=validation,
        strategy_parameters=run_input.strategy_parameters,
    )
    return RunResult(context=context, backtest_result=backtest_result)
