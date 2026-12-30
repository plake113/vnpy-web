"""回测命令行：真实日线运行、只读结果查看、离线策略列表、结果对比与实验执行。

涉及 issue #50、#51、#72、#73、#75、#78、#79、#80、#90、#91、#92、#93、#94、#95、
#96、#97、#114、#115。

``run`` 子命令通过显式本地策略登记表解析策略实例、标识与版本，调用服务层共享的
单次运行与出包路径（``prepare_single_backtest`` / ``publish_prepared_single_backtest``）
完成一次真实日线回测并原子发布六类结果产物：

- 全部影响结果的输入必须显式给出：标的、Asia/Shanghai 起止交易日、初始资金、
  ``lookback``、无风险年化利率（0 也必须显式传入）、最小交易单位、每单位滑点、
  每单位费用与结果根目录；``price_tick`` 可缺省，缺省时从 ``instruments`` 元数据取；
- 策略通过 ``--strategy-id`` 与 ``--strategy-version`` 同时显式指定；完全省略策略选择
  与专属参数时继续运行默认 smoke-long 版本 1（链路验证），与显式选择该版本行为一致；
- 只给标识、只给版本、只给参数、未知策略或版本均在读取行情前报错，非零退出且不发布
  结果，不回退到其他版本；
- 策略专属参数按所选描述符校验：缺项、未知项、重复键、类型错误、非有限值、布尔冒充
  整数、越界值与跨参数关联约束均在读行情前失败且定位到字段；环境运行条件字段为保留名，
  不能作为策略参数覆盖资金、交易规格、观察窗口或风险额度；``lookback-bars`` 小于策略
  要求的最小滚动观察窗口属于配置错误，明确区别于运行初期正常预热；
- 参数、规格、非交易日、数据对齐或发布任一步失败都给出清晰错误与非零退出码，
  不留下最终结果目录；
- 成功后打印实际使用的策略、实际首末区间、初始/期末净值、交易/成交笔数、当前可用
  指标摘要与最终结果目录；计算和指标不在此重复实现。

``show`` 子命令只读一个已发布结果目录，打印结果 schema、口径/公式版本、运行身份
与区间、净值摘要、交易摘要、指标状态与明细查看入口；不访问行情库，也不重新计算
指标。

``strategies`` 子命令离线列出本地显式登记的策略、版本、用途、适用周期、最小滚动
观察窗口与参数声明；不访问数据库或行情库，不执行策略，也不产生任何回测结果。

``compare`` 子命令按基准 A、候选 B 的顺序只读打开两个已发布结果目录，先通过只读
契约校验，再逐项核对运行输入条件、单列策略标识 / 版本 / 生效参数变化并判定可比性
与单参数对照；随后并列展示六项核心指标的两侧原值、单位与短样本标记，仅在可比较且
两侧均有定义时按 B 减 A 计算差值（总收益率 / 最大资产回撤率 / 胜率用百分点，平仓
交易数用笔，盈亏比与夏普比率用数值差，保持十进制精度）；条件不同、关键信息缺失或
指标无定义时保留原值与原因、差值留空，不判断优劣。最后按会话时间与会话内执行顺序
核对两侧执行事件账本（事件类型、仓位批次、价格、数量、费用与原因，覆盖成交与非成交
事件），展示首次差异的会话与两侧记录、明确标注单侧缺少事件，完全一致时报告未发现
执行差异；只用账本记录，不由成交时刻反推未记录信号，不作优劣判断。它不访问行情库、
不重跑策略，也不修改结果包。

``experiment preview`` 子命令是执行前实验预览：显式选择策略版本、各声明参数的有限
候选值、固定运行条件、样本内与样本外两个区间、目标指标与排序方向；按声明类型
规范化候选值并按参数名与数值升序去重，稳定展开组合，逐组合校验参数范围、关联约束
与最小滚动观察窗口并列出无效原因的字段，报告重复候选；样本内末日必须严格早于样本外
首日，端点按参考交易日历校验，拒绝同日交界、重叠、逆序或非法边界。预览只读取参考日历
与 ``instruments`` 元数据，不执行策略、不读取候选或样本外价格；没有有效组合时停止且
不写记录；成功时把不可变预览记录原子发布到独立实验根目录，不改动已发布结果包。

``experiment run`` 子命令读取实验根下已发布的不可变预览记录，按预览顺序执行
样本内有效参数组合：每组独立构建策略实例与运行上下文，复用单标的日线运行、逐行
归属校验与原子发布规则，把成功结果包发布到结果根目录；单组失败保留可读原因并继续
后续组合，不留下半成品，也不覆盖或丢弃其他已完成结果。预览判定无效的组合保留字段
原因并标记为未执行，与失败状态区分；执行前只校验样本内参考日历，不读取样本外参考
日历或价格。运行结束后把含每组合参数、阶段、状态、成功运行标识、行情快照、指标与
失败原因的不可变运行记录原子发布到实验根的新目录，不改动预览记录或其他结果包；
存在失败组合时仍发布运行记录与非零退出。

``experiment rank`` 子命令读取实验根下已发布的不可变运行记录，只读核对其中已完成
组合引用的结果包：逐包核对实际行情快照、固定运行条件、策略 / 参数与样本内区间，
并检查各已完成结果包之间的行情快照、运行环境与指标记录是否一致；任何异常都列明
并停止跨条件排序，不静默删除不匹配项。仅已完成且目标指标有定义的组合按指定方向以
原数值精度排序（真实零值正常参与），同值按规范化参数顺序稳定展示；失败、未执行与
目标指标无定义的组合保留原状态与排除原因；没有可选组合时明确说明，不自动选择备用
参数。排序不访问行情库或数据库、不执行策略、不重算指标，也不改写任何已发布记录。

``experiment freeze`` 子命令依据已发布样本内运行记录与结果包显式选择一组合格候选：
必须给出组合序号与非空选择依据，拒绝不属于当前运行记录、失败、未执行、目标指标
无定义或快照一致性异常的选择，不自动回退到排名首位。成功时把策略版本、规范化
参数、固定运行条件、样本内 / 样本外两个区间、样本内结果运行标识与行情快照、目标
指标及单位、排序方向与选择依据原子发布为独立不可变冻结记录 ``experiment-freeze.json``；
不读取样本外价格，不访问行情库或数据库，也不改写已有记录或结果包。
``experiment show-freeze`` 只读按冻结标识查回已发布冻结记录并打印所选内容。

``experiment run-out-of-sample`` 子命令仅从有效冻结记录启动独立样本外回测：固定使用
冻结的策略版本、规范化参数、固定运行条件与样本外区间，不提供任何临时覆盖入口；
启动前只读复核冻结记录与其引用的样本内运行记录、预览记录和排序结果一致性，缺少
对应策略版本或校验失败时停止且不自动换参。样本外运行从相同初始资金与空仓开始，
新建账户、指标、滚动观察窗口、策略实例与风险状态，只加载样本外区间日线预热，
不继承样本内 ATR14、仓位或执行反馈；复用行情归属校验、日线执行规则、六文件结果包
构建与原子发布。成功或运行期失败都在实验根追加不可变
``experiment-out-of-sample-run.json``，记录对冻结候选与来源记录的引用；成功记录
运行标识、行情快照与指标，失败保留可读原因且不留下半成品结果包；不修改样本内
文件、单次运行未执行声明、排序或冻结内容。

``experiment report`` 子命令只读关联一份冻结记录、其引用的样本内运行记录与结果包，
以及所有引用该冻结记录的样本外验证尝试记录，并按样本内段与样本外段独立展示：
列出各段实际区间、会话数、参数、运行标识、行情快照、指标原值与单位、短样本标记与
无定义原因；区分未执行、失败、成功但零交易与有交易结果，尚无样本外尝试时明确标为
未运行且不展示指标。报告不访问行情库、数据库或当前策略登记表，不执行策略，不计算
跨区间同条件差值，不拼接连续资金曲线，也不判定策略优劣；来源缺失、重复、损坏或
不一致时拒绝且不改写任何已有文件。

``experiment retry`` 子命令按阶段（样本内 / 样本外）与原尝试标识定位最新一次失败
尝试并追加独立不可变重试记录 ``experiment-retry.json``：保留策略版本、规范化参数、
固定运行条件、区间、目标指标、排序方向与原失败原因，显式关联前一次尝试，不覆盖
原记录或已完成组合结果包。样本内重试必须显式给出原运行标识与目标组合序号，并继续
以已完成组合的行情快照作为一致性基准；样本外重试只能从有效冻结记录启动，必须复用
冻结候选与原样本外区间，缺少有效冻结或配置被更改时拒绝，不自动切换候选；两次重试
之间禁止临时覆盖策略版本、参数、区间或冻结标识。成功重试发布独立结果包并记录独立
运行标识、行情快照与指标；失败重试保留失败原因且不引用运行标识或快照。只允许重试
最新且状态为失败的尝试，已完成、未执行或已有后续重试的尝试拒绝重跑。
``experiment retry-history`` 子命令只读按阶段与原尝试定位完整重试链，逐次展示原尝试
与每次重试的关联、状态、运行标识、快照、指标或失败原因；不访问行情库、数据库、结果
包或当前策略登记表，也不改写任何文件。

``experiment interval-history`` 子命令只读按冻结标识、显式样本外区间或全部区间查询
验证区间复用与调参追溯：扫描实验根下全部已发布冻结、样本外运行与失败重试记录，按
样本外验证区间归组并逐项核对引用、固定配置、区间实际会话与重试链；标明同一验证区间
是否已复用及原因，列出相关实验标识、冻结记录与全部样本外尝试，区分首次验证、原配置
失败重试、看过样本外结果后的改参复验与同配置重复验证，并在改参复验中列出相对前一
验证的策略 / 参数变化。更换候选或新建实验不会抹掉区间使用事实；标记仅作研究提示，
不自动禁止实验、不调整排序、不替研究者作出取舍；不访问行情库、数据库、结果包或当前
策略声明，不执行策略，也不改写任何文件。

用法::

    cd backend

    python -m app.cli.backtest run \\
        --instrument-key '<instrument_key>' \\
        --start-date '<YYYY-MM-DD>' --end-date '<YYYY-MM-DD>' \\
        --initial-capital '<positive_decimal>' \\
        --lookback-bars '<positive_integer>' \\
        --risk-free-rate-annual '<non_negative_decimal>' \\
        --min-trade-unit '<positive_integer>' \\
        --slippage '<non_negative_decimal>' \\
        --fee-per-unit '<non_negative_decimal>' \\
        --output-root '<output_root>'

    python -m app.cli.backtest show '<result_directory>'

    python -m app.cli.backtest strategies

    python -m app.cli.backtest compare '<base_result_directory>' '<candidate_result_directory>'

    python -m app.cli.backtest experiment preview \\
        --strategy-id '<strategy_id>' --strategy-version '<strategy_version>' \\
        --strategy-param-candidates '<name>=<v1>,<v2>' \\
        --instrument-key '<instrument_key>' \\
        --initial-capital '<positive_decimal>' \\
        --lookback-bars '<positive_integer>' \\
        --risk-free-rate-annual '<non_negative_decimal>' \\
        --min-trade-unit '<positive_integer>' \\
        --slippage '<non_negative_decimal>' \\
        --fee-per-unit '<non_negative_decimal>' \\
        --in-sample-start '<YYYY-MM-DD>' --in-sample-end '<YYYY-MM-DD>' \\
        --out-of-sample-start '<YYYY-MM-DD>' --out-of-sample-end '<YYYY-MM-DD>' \\
        --target-metric '<metric_id>' --sort-direction '<asc|desc>' \\
        --experiment-root '<experiment_root>'

    python -m app.cli.backtest experiment run \
        --experiment-id '<preview_experiment_id>' \
        --experiment-root '<experiment_root>' \
        --output-root '<output_root>'

    python -m app.cli.backtest experiment rank \
        --experiment-run-id '<experiment_run_id>' \
        --experiment-root '<experiment_root>' \
        --output-root '<output_root>'

    python -m app.cli.backtest experiment freeze \
        --experiment-run-id '<experiment_run_id>' \
        --combination-ordinal '<ordinal>' \
        --selection-rationale '<selection_rationale>' \
        --experiment-root '<experiment_root>' \
        --output-root '<output_root>'

    python -m app.cli.backtest experiment show-freeze \
        --freeze-id '<freeze_id>' \
        --experiment-root '<experiment_root>'

    python -m app.cli.backtest experiment run-out-of-sample \
        --freeze-id '<freeze_id>' \
        --experiment-root '<experiment_root>' \
        --output-root '<output_root>'

    python -m app.cli.backtest experiment report \
        --freeze-id '<freeze_id>' \
        --experiment-root '<experiment_root>' \
        --output-root '<output_root>'

    python -m app.cli.backtest experiment retry \
        --stage '<in_sample|out_of_sample>' \
        --attempt-id '<attempt_id>' \
        [--combination-ordinal '<ordinal>'] \
        --experiment-root '<experiment_root>' \
        --output-root '<output_root>'

    python -m app.cli.backtest experiment retry-history \
        --stage '<in_sample|out_of_sample>' \
        --attempt-id '<attempt_id>' \
        [--combination-ordinal '<ordinal>'] \
        --experiment-root '<experiment_root>'

    python -m app.cli.backtest experiment interval-history \
        --experiment-root '<experiment_root>' \
        [--freeze-id '<freeze_id>'] \
        [--out-of-sample-start '<YYYY-MM-DD>' \
         --out-of-sample-end '<YYYY-MM-DD>']

    所有占位符由维护者运行时显式提供，没有内置标的、区间、筛选建议或默认数值。
"""

from __future__ import annotations

import argparse
import asyncio
import re
import sys
from collections.abc import Iterator, Mapping, Sequence
from contextlib import closing, contextmanager
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.cli.backtest_output import print_comparison, print_result_view, print_summary
from app.cli.backtest_parser import build_parser
from app.cli.experiment_output import _format_experiment_parameters as _format_experiment_parameters
from app.cli.experiment_output import (
    print_experiment_freeze,
    print_experiment_out_of_sample_run,
    print_experiment_preview,
    print_experiment_ranking,
    print_experiment_report,
    print_experiment_retry,
    print_experiment_run,
    print_retry_history,
    print_validation_interval_history,
)
from app.core.config import get_settings
from app.core.exceptions import AppException
from app.domain.enums import Interval
from app.domain.strategy_catalog import (
    DEFAULT_STRATEGY_ID,
    DEFAULT_STRATEGY_VERSION,
    builtin_strategy_registry,
)
from app.domain.strategy_registry import (
    StrategyDescriptor,
    StrategyParameterSpec,
    StrategyParameterType,
    StrategyRegistry,
    StrategySelection,
)
from app.services.backtest import (
    RUN_STATUS_FAILED,
    STAGE_IN_SAMPLE,
    ExperimentConditions,
    ExplicitBacktestConfig,
    InstrumentMetadata,
    InstrumentSpecPreset,
    ValidatedBacktestConfiguration,
    build_experiment_freeze_record,
    build_experiment_record,
    build_experiment_run_record,
    build_parameter_preview,
    compare_result_packages,
    execute_in_sample_combinations,
    execute_in_sample_retry,
    execute_out_of_sample_retry,
    execute_out_of_sample_run,
    find_experiment_freeze,
    find_experiment_preview,
    load_experiment_report,
    load_in_sample_results,
    load_instrument_metadata,
    load_result_view,
    load_retry_history,
    load_validation_interval_history,
    locked_retry_target,
    parse_experiment_freeze_payload,
    parse_experiment_preview_payload,
    prepare_in_sample_retry,
    prepare_out_of_sample_retry,
    prepare_single_backtest,
    publish_experiment_freeze_record,
    publish_experiment_out_of_sample_run_record,
    publish_experiment_record,
    publish_experiment_retry_record,
    publish_experiment_run_record,
    publish_prepared_single_backtest,
    rank_experiment_run,
    validate_backtest_configuration,
    validate_experiment_freeze_descriptor,
    validate_experiment_interval_dates,
    validate_experiment_intervals,
    validate_experiment_ranking,
    verify_experiment_freeze_against_sources,
)
from app.services.market_store import MarketStore

__all__ = [
    "build_parser",
    "compare_result_command",
    "experiment_freeze_command",
    "experiment_interval_history_command",
    "experiment_preview_command",
    "experiment_rank_command",
    "experiment_report_command",
    "experiment_retry_command",
    "experiment_retry_history_command",
    "experiment_run_command",
    "experiment_run_out_of_sample_command",
    "experiment_show_freeze_command",
    "list_strategies_command",
    "main",
    "run_backtest_command",
    "show_result_command",
]


#: 周期枚举的中文展示名。
_INTERVAL_LABELS: dict[Interval, str] = {
    Interval.MINUTE: "分钟",
    Interval.HOUR: "小时",
    Interval.DAILY: "日线",
    Interval.WEEKLY: "周线",
    Interval.TICK: "逐笔",
}

#: 参数类型枚举的中文展示名。
_PARAMETER_TYPE_LABELS: dict[StrategyParameterType, str] = {
    StrategyParameterType.INTEGER: "整数",
    StrategyParameterType.DECIMAL: "十进制数",
}


def main(argv: Sequence[str] | None = None) -> int:
    """CLI 入口；返回进程退出码。"""
    args = build_parser().parse_args(argv)
    return asyncio.run(_run(args))


async def _run(args: argparse.Namespace) -> int:
    try:
        if args.command == "run":
            return await run_backtest_command(args)
        if args.command == "show":
            return show_result_command(args)
        if args.command == "strategies":
            return list_strategies_command()
        if args.command == "compare":
            return compare_result_command(args)
        if args.command == "experiment":
            if args.experiment_command == "preview":
                return await experiment_preview_command(args)
            if args.experiment_command == "run":
                return await experiment_run_command(args)
            if args.experiment_command == "rank":
                return experiment_rank_command(args)
            if args.experiment_command == "freeze":
                return experiment_freeze_command(args)
            if args.experiment_command == "show-freeze":
                return experiment_show_freeze_command(args)
            if args.experiment_command == "run-out-of-sample":
                return experiment_run_out_of_sample_command(args)
            if args.experiment_command == "report":
                return experiment_report_command(args)
            if args.experiment_command == "retry":
                return experiment_retry_command(args)
            if args.experiment_command == "retry-history":
                return experiment_retry_history_command(args)
            if args.experiment_command == "interval-history":
                return experiment_interval_history_command(args)
            raise SystemExit(f"未知实验子命令：{args.experiment_command}")
        raise SystemExit(f"未知子命令：{args.command}")
    except (AppException, SQLAlchemyError, ValueError, OSError) as exc:
        # 参数之外的校验 / 数据 / 规格 / 发布失败：给可读错误，不打印 traceback
        print(f"失败：{exc}", file=sys.stderr)
        return 1


def show_result_command(args: argparse.Namespace) -> int:
    """执行 ``show`` 子命令：只读结果目录并打印摘要与明细入口。"""
    view = load_result_view(args.result_directory)
    print_result_view(view)
    return 0


def compare_result_command(args: argparse.Namespace) -> int:
    """执行 ``compare`` 子命令：只读对比两个结果包的输入差异与可比性。"""
    comparison = compare_result_packages(
        args.base_directory,
        args.candidate_directory,
    )
    print_comparison(comparison)
    return 0


def _format_parameter_range(parameter: StrategyParameterSpec) -> str:
    """把参数声明区间格式化为闭区间文本；未限定的端点显式标出。"""
    minimum = parameter.minimum
    maximum = parameter.maximum
    if minimum is None and maximum is None:
        return "未限定"
    if minimum is not None and maximum is not None:
        return f"[{minimum}, {maximum}]"
    if minimum is not None:
        return f"[{minimum}, +∞)"
    return f"(-∞, {maximum}]"


def _format_strategy_descriptor(descriptor: StrategyDescriptor) -> list[str]:
    """把一个策略描述符格式化为稳定文本行。"""
    lines = [
        f"策略：{descriptor.strategy_id}（版本 {descriptor.version}）",
        f"  用途：{descriptor.purpose}",
        (
            f"  适用周期：{descriptor.interval.value}"
            f"（{_INTERVAL_LABELS[descriptor.interval]}）"
        ),
        (
            f"  最小滚动观察窗口：{descriptor.minimum_lookback_bars} 根"
            + (
                "（下限；实际按策略参数计算）"
                if descriptor.minimum_lookback_bars_resolver is not None
                else ""
            )
        ),
    ]
    if descriptor.parameters:
        lines.append("  参数：")
        for parameter in descriptor.parameters:
            required = "是" if parameter.required else "否"
            lines.append(f"    - {parameter.name}")
            lines.append(
                f"      类型：{parameter.value_type.value}"
                f"（{_PARAMETER_TYPE_LABELS[parameter.value_type]}）"
            )
            lines.append(f"      必填：{required}")
            lines.append(
                f"      取值范围：{_format_parameter_range(parameter)}"
            )
            lines.append(f"      说明：{parameter.description}")
    else:
        lines.append("  参数：无专属参数")
    if descriptor.constraints:
        lines.append("  关联约束：")
        for constraint in descriptor.constraints:
            parameters = "、".join(constraint.parameters)
            lines.append(
                f"    - {constraint.code}（{parameters}）："
                f"{constraint.description}"
            )
    else:
        lines.append("  关联约束：无")
    return lines


def list_strategies_command(
    *,
    registry: StrategyRegistry | None = None,
) -> int:
    """执行 ``strategies`` 子命令：离线打印已登记策略，不访问数据库或行情库。"""
    active = builtin_strategy_registry() if registry is None else registry
    descriptors = active.descriptors()
    print(f"已登记策略：{len(descriptors)} 个")
    for descriptor in descriptors:
        print()
        for line in _format_strategy_descriptor(descriptor):
            print(line)
    return 0


def _parse_strategy_param_assignments(
    values: Sequence[str] | None,
) -> dict[str, str]:
    """把重复的 ``NAME=VALUE`` 策略参数解析为按名称去重的原始字符串映射。"""
    assignments: dict[str, str] = {}
    for raw in values or ():
        if "=" not in raw:
            raise ValueError(f"策略参数必须是 NAME=VALUE 形式：{raw!r}")
        name, text = raw.split("=", 1)
        name = name.strip()
        text = text.strip()
        if not name:
            raise ValueError(f"策略参数名不能为空：{raw!r}")
        if not text:
            raise ValueError(f"策略参数 {name} 的值不能为空：{raw!r}")
        if name in assignments:
            raise ValueError(f"策略参数重复：{name}")
        assignments[name] = text
    return assignments


def _convert_strategy_parameters(
    descriptor: StrategyDescriptor,
    assignments: Mapping[str, str],
) -> dict[str, int | Decimal]:
    """按所选策略描述符解析命令行文本参数，保留未知项字段定位。"""
    declared = {spec.name: spec for spec in descriptor.parameters}
    unknown = sorted(set(assignments) - set(declared))
    if unknown:
        raise ValueError(
            f"策略 {descriptor.strategy_id} 版本 {descriptor.version} "
            f"未声明参数：{', '.join(unknown)}"
        )
    converted: dict[str, int | Decimal] = {}
    for name, spec in declared.items():
        if name not in assignments:
            continue
        text = assignments[name]
        value: int | Decimal
        if spec.value_type is StrategyParameterType.INTEGER:
            if re.fullmatch(r"[+-]?\d+", text) is None:
                raise ValueError(f"策略参数 {name} 必须是整数：{text!r}")
            value = int(text)
        else:
            try:
                value = Decimal(text)
            except InvalidOperation as exc:
                raise ValueError(
                    f"策略参数 {name} 不是合法十进制数：{text!r}"
                ) from exc
            if not value.is_finite():
                raise ValueError(f"策略参数 {name} 必须是有限数值：{text!r}")
        converted[name] = value
    return converted


def _select_strategy(
    args: argparse.Namespace,
) -> ValidatedBacktestConfiguration:
    """解析命令行默认策略与文本参数后交给共享显式配置校验；失败不回退。"""
    strategy_id = getattr(args, "strategy_id", None)
    version = getattr(args, "strategy_version", None)
    assignments = _parse_strategy_param_assignments(
        getattr(args, "strategy_param", None)
    )
    if strategy_id is None and version is None:
        if assignments:
            raise ValueError(
                "提供了策略专属参数但未选择策略：必须同时提供 "
                "--strategy-id 与 --strategy-version，不回退到默认策略"
            )
        strategy_id = DEFAULT_STRATEGY_ID
        version = DEFAULT_STRATEGY_VERSION
    elif strategy_id is None or version is None:
        missing = "--strategy-id" if strategy_id is None else "--strategy-version"
        raise ValueError(
            f"策略选择不完整：必须同时提供 --strategy-id 与 "
            f"--strategy-version（缺少 {missing}），不回退到默认策略"
        )
    registry = builtin_strategy_registry()
    selection = registry.select(strategy_id, version)
    if selection.descriptor.interval is not Interval.DAILY:
        raise ValueError(
            f"策略 {selection.strategy_id} 版本 {selection.version} 的适用周期是 "
            f"{selection.descriptor.interval.value}，当前日线运行仅支持 "
            f"{Interval.DAILY.value}"
        )
    parameters = _convert_strategy_parameters(
        selection.descriptor, assignments
    )
    config = ExplicitBacktestConfig(
        strategy_id=strategy_id,
        strategy_version=version,
        strategy_parameters=parameters,
        instrument_key=args.instrument_key,
        start_date=args.start_date,
        end_date=args.end_date,
        initial_capital=args.initial_capital,
        lookback_bars=args.lookback_bars,
        risk_free_rate_annual=args.risk_free_rate_annual,
        min_trade_unit=args.min_trade_unit,
        price_tick=args.price_tick,
        slippage=args.slippage,
        fee_per_unit=args.fee_per_unit,
    )
    return validate_backtest_configuration(config, registry=registry)


def _parse_strategy_candidate_assignments(
    values: Sequence[str] | None,
) -> dict[str, list[str]]:
    """把重复的 ``NAME=V1,V2`` 候选声明解析为按名称唯一的原始候选列表。"""
    candidates: dict[str, list[str]] = {}
    for raw in values or ():
        if "=" not in raw:
            raise ValueError(
                f"策略参数候选必须是 NAME=V1[,V2...] 形式：{raw!r}"
            )
        name, text = raw.split("=", 1)
        name = name.strip()
        text = text.strip()
        if not name:
            raise ValueError(f"策略参数候选名不能为空：{raw!r}")
        if not text:
            raise ValueError(f"策略参数候选 {name} 的值列表不能为空：{raw!r}")
        if name in candidates:
            raise ValueError(f"策略参数候选重复声明：{name}")
        tokens: list[str] = []
        for part in text.split(","):
            token = part.strip()
            if not token:
                raise ValueError(
                    f"策略参数候选 {name} 包含空候选值：{raw!r}"
                )
            tokens.append(token)
        candidates[name] = tokens
    return candidates


def _select_experiment_strategy(
    args: argparse.Namespace,
    *,
    registry: StrategyRegistry | None = None,
) -> StrategySelection:
    """离线定位实验预览策略版本并确认日线周期；不构建或执行策略实例。"""
    active = builtin_strategy_registry() if registry is None else registry
    selection = active.select(args.strategy_id, args.strategy_version)
    if selection.descriptor.interval is not Interval.DAILY:
        raise ValueError(
            f"策略 {selection.strategy_id} 版本 {selection.version} 的适用周期是 "
            f"{selection.descriptor.interval.value}，当前日线实验预览仅支持 "
            f"{Interval.DAILY.value}"
        )
    return selection


@contextmanager
def _read_market(
    root: Path, market_store: MarketStore | None
) -> Iterator[MarketStore]:
    """回测命令只读行情，仅关闭自己打开的实例。"""
    if market_store is not None:
        yield market_store
    else:
        with closing(MarketStore(root, recover=False)) as store:
            yield store


async def experiment_preview_command(
    args: argparse.Namespace,
    *,
    market_store: MarketStore | None = None,
    database_url: str | None = None,
    registry: StrategyRegistry | None = None,
) -> int:
    """执行 ``experiment preview``：配置与区间校验 → 只读参考日历 → 发布预览记录。"""
    selection = _select_experiment_strategy(args, registry=registry)
    raw_candidates = _parse_strategy_candidate_assignments(
        args.strategy_param_candidates
    )
    preview = build_parameter_preview(
        selection.descriptor,
        raw_candidates,
        lookback_bars=args.lookback_bars,
    )
    target_metric, sort_direction = validate_experiment_ranking(
        args.target_metric, args.sort_direction
    )
    if not preview.valid_combinations:
        raise ValueError(
            "没有有效参数组合：所有候选组合都未通过参数范围、关联约束或"
            "最小滚动观察窗口校验；已停止，不生成运行结果或实验记录"
        )
    validate_experiment_interval_dates(
        args.in_sample_start,
        args.in_sample_end,
        args.out_of_sample_start,
        args.out_of_sample_end,
    )
    settings = get_settings()
    market_root = (
        Path(args.market_root)
        if args.market_root is not None
        else settings.market_root
    )
    if not market_root.is_dir():
        raise ValueError(f"行情库目录不存在：{market_root}")
    preset = InstrumentSpecPreset(
        price_tick=args.price_tick,
        min_trade_unit=args.min_trade_unit,
        slippage=args.slippage,
        fee_per_unit=args.fee_per_unit,
    )
    metadata = await _load_metadata(
        args.instrument_key,
        database_url=database_url or settings.database_url,
    )
    conditions = ExperimentConditions(
        instrument_key=args.instrument_key,
        initial_capital=args.initial_capital,
        lookback_bars=args.lookback_bars,
        risk_free_rate_annual=args.risk_free_rate_annual,
        spec_preset=preset,
        metadata=metadata,
    )
    with _read_market(market_root, market_store) as store:
        in_sample, out_of_sample = validate_experiment_intervals(
            store,
            args.in_sample_start,
            args.in_sample_end,
            args.out_of_sample_start,
            args.out_of_sample_end,
        )
    record = build_experiment_record(
        strategy_id=selection.strategy_id,
        strategy_version=selection.version,
        preview=preview,
        conditions=conditions,
        in_sample=in_sample,
        out_of_sample=out_of_sample,
        target_metric=target_metric,
        sort_direction=sort_direction,
    )
    directory = publish_experiment_record(record, args.experiment_root)
    print_experiment_preview(record, directory)
    return 0


def _preview_strategy_identity(payload: Mapping[str, Any]) -> tuple[str, str]:
    strategy_payload = payload.get("strategy")
    if not isinstance(strategy_payload, Mapping):
        raise ValueError("实验预览记录缺少策略身份：strategy 必须是对象")
    strategy_id = strategy_payload.get("id")
    strategy_version = strategy_payload.get("version")
    if not isinstance(strategy_id, str) or not strategy_id.strip():
        raise ValueError(f"实验预览记录策略标识非法：{strategy_id!r}")
    if not isinstance(strategy_version, str) or not strategy_version.strip():
        raise ValueError(f"实验预览记录策略版本非法：{strategy_version!r}")
    return strategy_id, strategy_version


async def experiment_run_command(
    args: argparse.Namespace,
    *,
    market_store: MarketStore | None = None,
    registry: StrategyRegistry | None = None,
) -> int:
    """执行 ``experiment run``：发现预览 → 重算校验 → 样本内逐组合执行 → 发布记录。"""
    preview_directory, payload = find_experiment_preview(
        args.experiment_root, args.experiment_id
    )
    strategy_id, strategy_version = _preview_strategy_identity(payload)
    active_registry = (
        builtin_strategy_registry() if registry is None else registry
    )
    selection = active_registry.select(strategy_id, strategy_version)
    if selection.descriptor.interval is not Interval.DAILY:
        raise ValueError(
            f"策略 {selection.strategy_id} 版本 {selection.version} 的适用周期是 "
            f"{selection.descriptor.interval.value}，样本内批量执行仅支持 "
            f"{Interval.DAILY.value}"
        )
    preview = parse_experiment_preview_payload(
        payload, descriptor=selection.descriptor
    )
    if preview.experiment_id != args.experiment_id:
        raise ValueError(
            "实验预览记录标识与请求不一致："
            f"{preview.experiment_id!r} != {args.experiment_id!r}"
        )
    settings = get_settings()
    market_root = (
        Path(args.market_root)
        if args.market_root is not None
        else settings.market_root
    )
    if not market_root.is_dir():
        raise ValueError(f"行情库目录不存在：{market_root}")
    with _read_market(market_root, market_store) as store:
        combinations = execute_in_sample_combinations(
            store, selection, preview, args.output_root
        )
    record = build_experiment_run_record(
        preview=preview, combinations=combinations
    )
    directory = publish_experiment_run_record(record, args.experiment_root)
    print_experiment_run(preview, preview_directory, record, directory)
    if any(
        item.status == RUN_STATUS_FAILED for item in record.combinations
    ):
        return 1
    return 0


def experiment_rank_command(args: argparse.Namespace) -> int:
    """执行 ``experiment rank``：发现运行记录 → 只读一致性核对 → 排序展示。"""
    record = load_in_sample_results(
        args.experiment_root, args.experiment_run_id
    )
    ranking = rank_experiment_run(record, args.output_root)
    print_experiment_ranking(ranking)
    if ranking.anomalies or not ranking.ranked:
        return 1
    return 0


def experiment_freeze_command(
    args: argparse.Namespace,
    *,
    registry: StrategyRegistry | None = None,
) -> int:
    """执行 ``experiment freeze``：发现运行记录与预览 → 显式选择 → 冻结发布。"""
    run_record = load_in_sample_results(
        args.experiment_root, args.experiment_run_id
    )
    active_registry = (
        builtin_strategy_registry() if registry is None else registry
    )
    selection = active_registry.select(
        run_record.strategy_id, run_record.strategy_version
    )
    if selection.descriptor.interval is not Interval.DAILY:
        raise ValueError(
            f"策略 {selection.strategy_id} 版本 {selection.version} 的适用周期是 "
            f"{selection.descriptor.interval.value}，候选选择冻结仅支持 "
            f"{Interval.DAILY.value}"
        )
    _, preview_payload = find_experiment_preview(
        args.experiment_root, run_record.preview_experiment_id
    )
    preview = parse_experiment_preview_payload(
        preview_payload, descriptor=selection.descriptor
    )
    if preview.experiment_id != run_record.preview_experiment_id:
        raise ValueError(
            "运行记录引用的预览实验标识与预览记录不一致："
            f"{run_record.preview_experiment_id!r} != "
            f"{preview.experiment_id!r}"
        )
    ranking = rank_experiment_run(run_record, args.output_root)
    record = build_experiment_freeze_record(
        run_record=run_record,
        preview=preview,
        ranking=ranking,
        descriptor=selection.descriptor,
        combination_ordinal=args.combination_ordinal,
        selection_rationale=args.selection_rationale,
    )
    directory = publish_experiment_freeze_record(
        record, args.experiment_root
    )
    print_experiment_freeze(record, directory, readonly=False)
    return 0


def experiment_show_freeze_command(args: argparse.Namespace) -> int:
    """执行 ``experiment show-freeze``：只读发现冻结记录并打印所选内容。"""
    directory, payload = find_experiment_freeze(
        args.experiment_root, args.freeze_id
    )
    record = parse_experiment_freeze_payload(payload)
    if record.freeze_id != args.freeze_id:
        raise ValueError(
            "冻结记录标识与请求不一致："
            f"{record.freeze_id!r} != {args.freeze_id!r}"
        )
    print_experiment_freeze(record, directory, readonly=True)
    return 0


def experiment_run_out_of_sample_command(
    args: argparse.Namespace,
    *,
    market_store: MarketStore | None = None,
    registry: StrategyRegistry | None = None,
) -> int:
    """执行 ``experiment run-out-of-sample``：复核冻结来源 → 独立样本外执行 → 发布。"""
    freeze_directory, freeze_payload = find_experiment_freeze(
        args.experiment_root, args.freeze_id
    )
    freeze = parse_experiment_freeze_payload(freeze_payload)
    if freeze.freeze_id != args.freeze_id:
        raise ValueError(
            "冻结记录标识与请求不一致："
            f"{freeze.freeze_id!r} != {args.freeze_id!r}"
        )
    active_registry = (
        builtin_strategy_registry() if registry is None else registry
    )
    selection = active_registry.select(
        freeze.strategy_id, freeze.strategy_version
    )
    if selection.descriptor.interval is not Interval.DAILY:
        raise ValueError(
            f"策略 {selection.strategy_id} 版本 {selection.version} 的适用周期是 "
            f"{selection.descriptor.interval.value}，独立样本外回测仅支持 "
            f"{Interval.DAILY.value}"
        )
    validate_experiment_freeze_descriptor(freeze, selection.descriptor)
    run_record = load_in_sample_results(
        args.experiment_root, freeze.experiment_run_id, as_of=freeze.created_at
    )
    _, preview_payload = find_experiment_preview(
        args.experiment_root, freeze.preview_experiment_id
    )
    preview = parse_experiment_preview_payload(
        preview_payload, descriptor=selection.descriptor
    )
    if preview.experiment_id != freeze.preview_experiment_id:
        raise ValueError(
            "冻结记录引用的预览实验标识不一致："
            f"{preview.experiment_id!r} != "
            f"{freeze.preview_experiment_id!r}"
        )
    ranking = rank_experiment_run(run_record, args.output_root)
    verify_experiment_freeze_against_sources(
        freeze,
        run_record=run_record,
        preview=preview,
        ranking=ranking,
        descriptor=selection.descriptor,
    )
    settings = get_settings()
    market_root = (
        Path(args.market_root)
        if args.market_root is not None
        else settings.market_root
    )
    if not market_root.is_dir():
        raise ValueError(f"行情库目录不存在：{market_root}")
    with _read_market(market_root, market_store) as store:
        record = execute_out_of_sample_run(
            store, selection, freeze, args.output_root
        )
    directory = publish_experiment_out_of_sample_run_record(
        record, args.experiment_root
    )
    print_experiment_out_of_sample_run(
        freeze, freeze_directory, record, directory
    )
    if record.status == RUN_STATUS_FAILED:
        return 1
    return 0


def experiment_report_command(args: argparse.Namespace) -> int:
    """执行 ``experiment report``：只读关联并发两段报告，不写文件。"""
    report = load_experiment_report(
        args.experiment_root,
        args.freeze_id,
        args.output_root,
    )
    print_experiment_report(report)
    return 0


async def run_backtest_command(
    args: argparse.Namespace,
    *,
    market_store: MarketStore | None = None,
    database_url: str | None = None,
) -> int:
    """执行 ``run`` 子命令：校验配置 → 读元数据 → 共享单次运行与出包 → 原子发布。"""
    validated = _select_strategy(args)
    config = validated.config
    settings = get_settings()
    market_root = (
        Path(args.market_root)
        if args.market_root is not None
        else settings.market_root
    )
    if not market_root.is_dir():
        raise ValueError(f"行情库目录不存在：{market_root}")

    metadata = await _load_metadata(
        config.instrument_key,
        database_url=database_url or settings.database_url,
    )
    with _read_market(market_root, market_store) as store:
        prepared = prepare_single_backtest(
            store,
            validated,
            metadata=metadata,
        )

    directory = publish_prepared_single_backtest(prepared, args.output_root)
    print_summary(directory)
    return 0


async def _load_metadata(
    instrument_key: str,
    *,
    database_url: str,
) -> InstrumentMetadata | None:
    """从 ``instruments`` 读取在市元数据；无行时返回 ``None``。"""
    engine = create_async_engine(database_url)
    try:
        session_factory = async_sessionmaker(
            engine,
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
        )
        async with session_factory() as session:
            return await load_instrument_metadata(session, instrument_key)
    finally:
        await engine.dispose()


def experiment_retry_command(
    args: argparse.Namespace,
    *,
    market_store: MarketStore | None = None,
    registry: StrategyRegistry | None = None,
) -> int:
    """执行 ``experiment retry``：定位最新失败尝试 → 复核 → 执行 → 追加记录。"""
    with locked_retry_target(
        args.experiment_root,
        stage=args.stage,
        attempt_id=args.attempt_id,
        combination_ordinal=args.combination_ordinal,
    ) as target:
        active_registry = (
            builtin_strategy_registry() if registry is None else registry
        )
        selection = active_registry.select(
            target.strategy_id, target.strategy_version
        )
        if selection.descriptor.interval is not Interval.DAILY:
            raise ValueError(
                f"策略 {selection.strategy_id} 版本 {selection.version} 的适用周期是 "
                f"{selection.descriptor.interval.value}，实验重试仅支持 "
                f"{Interval.DAILY.value}"
            )
        if target.stage == STAGE_IN_SAMPLE:
            plan_in_sample = prepare_in_sample_retry(
                target, selection, args.output_root
            )
            plan_out_of_sample = None
        else:
            plan_out_of_sample = prepare_out_of_sample_retry(
                target, selection, args.output_root
            )
            plan_in_sample = None
        settings = get_settings()
        market_root = (
            Path(args.market_root)
            if args.market_root is not None
            else settings.market_root
        )
        if not market_root.is_dir():
            raise ValueError(f"行情库目录不存在：{market_root}")
        with _read_market(market_root, market_store) as store:
            if plan_in_sample is not None:
                record = execute_in_sample_retry(
                    store, selection, plan_in_sample
                )
            else:
                assert plan_out_of_sample is not None
                record = execute_out_of_sample_retry(
                    store, selection, plan_out_of_sample
                )
        directory = publish_experiment_retry_record(
            record, args.experiment_root
        )
    print_experiment_retry(record, directory)
    if record.status == RUN_STATUS_FAILED:
        return 1
    return 0


def experiment_retry_history_command(args: argparse.Namespace) -> int:
    """执行 ``experiment retry-history``：只读按原尝试展示完整重试链。"""
    history = load_retry_history(
        args.experiment_root,
        stage=args.stage,
        attempt_id=args.attempt_id,
        combination_ordinal=args.combination_ordinal,
    )
    print_retry_history(history)
    return 0


def experiment_interval_history_command(args: argparse.Namespace) -> int:
    """执行 ``experiment interval-history``：只读查询区间复用与调参追溯。"""
    report = load_validation_interval_history(
        args.experiment_root,
        freeze_id=args.freeze_id,
        out_of_sample_start=args.out_of_sample_start,
        out_of_sample_end=args.out_of_sample_end,
    )
    print_validation_interval_history(report)
    return 0


if __name__ == "__main__":  # pragma: no cover - 入口
    raise SystemExit(main())
