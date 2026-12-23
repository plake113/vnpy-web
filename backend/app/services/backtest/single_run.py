"""单次日线回测共享运行与出包路径（issue #115，BT02）。

命令行 ``run`` 与后续其他调用方共用这一条服务层路径，避免各自重复编排配置
校验、交易规格解析、策略构建、日线运行、结果包构建与原子发布：

- :func:`prepare_single_backtest` 只读运行：校验显式配置与可选运行身份，解析
  交易规格，构建策略实例，调用 V2 日线引擎并生成完整 v3 六文件结果包；调用方
  在发布前即可拿到完整包与显式指定的 ``run_id`` / ``created_at``，且本步骤不写
  文件系统；
- :func:`publish_prepared_single_backtest` 只负责把已准备好的完整包交给既有
  原子发布：先写隐藏临时目录，全部成功后以不覆盖语义改名；缺失行情归属在运行
  阶段失败、写入或改名失败在发布阶段清理，均不产生半包、不覆盖已有结果；
- 不导入 CLI，不访问数据库；元数据由调用方读取后显式传入，缺失时由显式预设补齐。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from app.domain.strategy_registry import StrategyRegistry
from app.services.backtest.configuration import (
    ExplicitBacktestConfig,
    ValidatedBacktestConfiguration,
    validate_backtest_configuration,
)
from app.services.backtest.package import (
    ResultPackage,
    build_result_package,
)
from app.services.backtest.publish import publish_result_package
from app.services.backtest.rejections import BacktestInputRejection
from app.services.backtest.run import (
    RunInput,
    RunResult,
    run_daily_backtest,
)
from app.services.backtest.spec import (
    InstrumentMetadata,
    InstrumentSpecPreset,
    ResolvedInstrumentSpec,
    assemble_instrument_spec,
)
from app.services.market_store import MarketStore

__all__ = [
    "PreparedSingleBacktest",
    "prepare_single_backtest",
    "publish_prepared_single_backtest",
]


def _validate_run_identity(
    run_id: str | None,
    created_at: datetime | None,
) -> None:
    """在读取行情前校验可选运行标识与生成时刻，避免运行后才发现身份非法。"""
    if run_id is not None and (not isinstance(run_id, str) or not run_id.strip()):
        raise ValueError(f"run_id 必须是非空字符串：{run_id!r}")
    if created_at is not None and (
        not isinstance(created_at, datetime)
        or created_at.tzinfo is None
        or created_at.utcoffset() is None
    ):
        raise ValueError(f"created_at 必须是带时区的 datetime：{created_at!r}")


@dataclass(frozen=True, slots=True)
class PreparedSingleBacktest:
    """已运行并打包、但尚未发布的一次日线回测完整结果。

    ``package`` 含固定顺序的 v3 六类产物内容；发布前调用方可读取全部内容或显式
    指定 ``run_id`` / ``created_at``，再经 :func:`publish_prepared_single_backtest`
    原子写入结果根。
    """

    configuration: ValidatedBacktestConfiguration
    resolved_spec: ResolvedInstrumentSpec
    result: RunResult
    package: ResultPackage

    def __post_init__(self) -> None:
        if not isinstance(self.configuration, ValidatedBacktestConfiguration):
            raise ValueError(
                "configuration 必须是 ValidatedBacktestConfiguration："
                f"{self.configuration!r}"
            )
        if not isinstance(self.resolved_spec, ResolvedInstrumentSpec):
            raise ValueError(
                f"resolved_spec 必须是 ResolvedInstrumentSpec：{self.resolved_spec!r}"
            )
        if not isinstance(self.result, RunResult):
            raise ValueError(f"result 必须是 RunResult：{self.result!r}")
        if not isinstance(self.package, ResultPackage):
            raise ValueError(f"package 必须是 ResultPackage：{self.package!r}")
        if self.result.context.instrument_spec != self.resolved_spec.spec:
            raise ValueError("运行结果交易规格与已解析规格不一致")

    @property
    def run_id(self) -> str:
        """结果包实际使用的运行标识。"""
        return self.package.run_id

    @property
    def data_snapshot_id(self) -> str:
        """本次运行实际消费行情的行情快照标识。"""
        return self.result.context.data_snapshot_id


def prepare_single_backtest(
    store: MarketStore,
    configuration: ExplicitBacktestConfig | ValidatedBacktestConfiguration,
    *,
    metadata: InstrumentMetadata | None = None,
    registry: StrategyRegistry | None = None,
    run_id: str | None = None,
    created_at: datetime | None = None,
    on_stage: Callable[[str], None] | None = None,
    on_progress: Callable[[int, int], None] | None = None,
    on_checkpoint: Callable[[str], None] | None = None,
) -> PreparedSingleBacktest:
    """运行一次日线回测并在发布前返回完整 v3 结果包（只读、不写文件）。

    :param store: 已打开的 Parquet 行情库（调用方负责关闭）
    :param configuration: 显式配置；未校验配置会先按统一入口校验，已校验配置直接复用
    :param metadata: 可选的合约元数据子集；缺失字段由显式预设补齐
    :param registry: 可选策略登记表（仅校验未校验配置时使用）
    :param run_id: 可选显式运行标识；缺省由结果包生成随机标识
    :param created_at: 可选带时区的生成时刻；缺省取当前 UTC 时间
    :param on_stage: 可选阶段回调；按准备、加载、模拟、打包顺序接收阶段名
    :param on_progress: 可选进度回调；日历确定后与每个逐日快照完成后接收
        ``(已完成会话数, 总会话数)``，不改变运行结果
    :param on_checkpoint: 可选检查点回调；透传行情读取前后、会话边界与打包前后
        （``before_packaging`` / ``after_packaging``）检查点，供调用方投递协作式取消
    :returns: 完整结果包与运行结果，尚未写入任何结果目录
    :raises ValueError: 配置、运行身份、交易规格、策略实例或行情归属校验失败
    """
    if not isinstance(store, MarketStore):
        raise ValueError(f"store 必须是 MarketStore：{store!r}")
    if on_stage is not None and not callable(on_stage):
        raise ValueError(f"on_stage 必须可调用或为空：{on_stage!r}")
    if on_progress is not None and not callable(on_progress):
        raise ValueError(f"on_progress 必须可调用或为空：{on_progress!r}")
    if on_checkpoint is not None and not callable(on_checkpoint):
        raise ValueError(f"on_checkpoint 必须可调用或为空：{on_checkpoint!r}")
    if on_stage is not None:
        on_stage("preparing")
    if isinstance(configuration, ExplicitBacktestConfig):
        validated = validate_backtest_configuration(
            configuration,
            registry=registry,
        )
    elif isinstance(configuration, ValidatedBacktestConfiguration):
        validated = configuration
    else:
        raise ValueError(
            "configuration 必须是 ExplicitBacktestConfig 或 "
            f"ValidatedBacktestConfiguration：{configuration!r}"
        )
    _validate_run_identity(run_id, created_at)

    config = validated.config
    preset = InstrumentSpecPreset(
        price_tick=config.price_tick,
        min_trade_unit=config.min_trade_unit,
        slippage=config.slippage,
        fee_per_unit=config.fee_per_unit,
    )
    try:
        resolved_spec = assemble_instrument_spec(
            config.instrument_key,
            preset,
            metadata=metadata,
        )
    except BacktestInputRejection as exc:
        raise exc.with_context(
            instrument_key=config.instrument_key,
            start_date=config.start_date,
            end_date=config.end_date,
        ) from exc
    resolved_strategy = validated.selection.build(
        instrument_key=config.instrument_key,
        price_tick=resolved_spec.spec.price_tick,
        parameters=validated.strategy_parameters,
    )
    run_input = RunInput(
        instrument_key=config.instrument_key,
        start_date=config.start_date,
        end_date=config.end_date,
        initial_capital=config.initial_capital,
        lookback_bars=config.lookback_bars,
        risk_free_rate_annual=config.risk_free_rate_annual,
        spec_preset=preset,
        policy=resolved_strategy.policy,
        strategy_id=resolved_strategy.strategy_id,
        strategy_version=resolved_strategy.version,
        strategy_parameters=resolved_strategy.parameters,
        metadata=metadata,
    )
    result = run_daily_backtest(
        store,
        run_input,
        on_stage=on_stage,
        on_progress=on_progress,
        on_checkpoint=on_checkpoint,
    )
    if on_stage is not None:
        on_stage("packaging")
    if on_checkpoint is not None:
        on_checkpoint("before_packaging")
    package = build_result_package(
        result,
        run_id=run_id,
        created_at=created_at,
    )
    if on_checkpoint is not None:
        on_checkpoint("after_packaging")
    return PreparedSingleBacktest(
        configuration=validated,
        resolved_spec=resolved_spec,
        result=result,
        package=package,
    )


def publish_prepared_single_backtest(
    prepared: PreparedSingleBacktest,
    output_root: Path | str,
) -> Path:
    """把已准备好的完整结果包原子发布到结果根下的唯一新目录。

    :param prepared: :func:`prepare_single_backtest` 返回的完整结果
    :param output_root: 结果根目录（不存在时创建）
    :returns: 发布后的最终结果目录（六类产物已完整可读）
    :raises ValueError: 准备结果类型或 ``output_root`` 参数非法
    :raises OSError: 写入或改名失败（临时目录已清理，已有结果不被覆盖）
    """
    if not isinstance(prepared, PreparedSingleBacktest):
        raise ValueError(
            f"prepared 必须是 PreparedSingleBacktest：{prepared!r}"
        )
    return publish_result_package(prepared.package, output_root)
