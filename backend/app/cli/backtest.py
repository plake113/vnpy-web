"""回测命令行：真实日线运行、只读结果查看、离线策略列表、结果对比与实验执行。

涉及 issue #50、#51、#72、#73、#75、#78、#79、#80、#90、#91、#92、#93、#94、#95、#96、#97。

``run`` 子命令通过显式本地策略登记表解析策略实例、标识与版本，调用服务层完成一次
真实日线回测并原子发布六类结果产物：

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
import json
import re
import sys
from collections.abc import Mapping, Sequence
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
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
    COMPARISON_STATUS_COMPARABLE,
    COMPARISON_STATUS_CONDITIONS_DIFFER,
    COMPARISON_STATUS_INSUFFICIENT_INFORMATION,
    DAILY_FILENAME,
    DIFFERENCE_STATUS_COMPUTED,
    DIFFERENCE_UNIT_COUNT,
    DIFFERENCE_UNIT_NUMERIC,
    DIFFERENCE_UNIT_PERCENTAGE_POINT,
    DRAWDOWN_DETAILS_KEY,
    EXECUTION_DIFF_KIND_A_MISSING,
    EXECUTION_DIFF_KIND_B_MISSING,
    EXECUTION_DIFF_KIND_FIELD_CHANGE,
    EXECUTION_DIFF_STATUS_IDENTICAL,
    EXECUTION_FILENAME,
    EXPERIMENT_FILENAME,
    EXPERIMENT_FREEZE_FILENAME,
    EXPERIMENT_OUT_OF_SAMPLE_RUN_FILENAME,
    EXPERIMENT_RETRY_FILENAME,
    EXPERIMENT_RUN_FILENAME,
    HISTORY_ATTEMPT_FAILURE_RETRY,
    HISTORY_ATTEMPT_FIRST_VALIDATION,
    HISTORY_ATTEMPT_PARAMETER_CHANGE_REVALIDATION,
    HISTORY_ATTEMPT_SAME_CONFIG_REVALIDATION,
    HISTORY_RESEARCH_HINT,
    MANIFEST_FILENAME,
    METRIC_STATUS_DEFINED,
    METRIC_STATUS_MISSING,
    METRICS_FILENAME,
    MONTHLY_RETURN_UNITS,
    MONTHLY_RETURNS_KEY,
    POSITION_FILENAME,
    POSITION_TIME_DETAILS_KEY,
    REPORT_STATUS_COMPLETED_NO_TRADES,
    REPORT_STATUS_COMPLETED_WITH_TRADES,
    REPORT_STATUS_FAILED,
    REPORT_STATUS_NOT_EXECUTED,
    REPORT_STATUS_NOT_RUN,
    RUN_STATUS_COMPLETED,
    RUN_STATUS_FAILED,
    RUN_STATUS_NOT_EXECUTED,
    SEASONAL_CALENDAR_MONTH_BUCKET_UNITS,
    SEASONAL_CALENDAR_MONTH_BUCKETS_KEY,
    SHORT_SAMPLE_KEY,
    SORT_DIRECTION_ASC,
    STAGE_IN_SAMPLE,
    STAGE_OUT_OF_SAMPLE,
    TRADE_FILENAME,
    BacktestComparison,
    ExecutionComparison,
    ExecutionEventRecord,
    ExperimentConditions,
    ExperimentFreezeRecord,
    ExperimentInterval,
    ExperimentOutOfSampleRunRecord,
    ExperimentRanking,
    ExperimentRecord,
    ExperimentReport,
    ExperimentRetryRecord,
    ExperimentRunRecord,
    ExplicitBacktestConfig,
    FieldComparison,
    HistoryParameterChange,
    InstrumentMetadata,
    InstrumentSpecPreset,
    IntervalHistoryAttempt,
    IntervalHistoryFreeze,
    LoadedExperimentPreview,
    MetricsComparison,
    MetricSide,
    ReportMetric,
    ReportResult,
    ReportShortSample,
    ResultView,
    RetryHistory,
    RunInput,
    ShortSampleInfo,
    ValidatedBacktestConfiguration,
    ValidationIntervalHistory,
    ValidationIntervalHistoryReport,
    assemble_instrument_spec,
    build_experiment_freeze_record,
    build_experiment_record,
    build_experiment_run_record,
    build_parameter_preview,
    build_result_package,
    compare_result_packages,
    execute_in_sample_combinations,
    execute_in_sample_retry,
    execute_out_of_sample_retry,
    execute_out_of_sample_run,
    find_experiment_freeze,
    find_experiment_preview,
    find_experiment_run,
    load_experiment_report,
    load_instrument_metadata,
    load_result_view,
    load_retry_history,
    load_validation_interval_history,
    parse_experiment_freeze_payload,
    parse_experiment_preview_payload,
    parse_experiment_run_payload,
    prepare_in_sample_retry,
    prepare_out_of_sample_retry,
    publish_experiment_freeze_record,
    publish_experiment_out_of_sample_run_record,
    publish_experiment_record,
    publish_experiment_retry_record,
    publish_experiment_run_record,
    publish_result_package,
    rank_experiment_run,
    require_retryable_target,
    resolve_retry_target,
    run_daily_backtest,
    serialize_parameter_value,
    validate_backtest_configuration,
    validate_experiment_freeze_descriptor,
    validate_experiment_interval_dates,
    validate_experiment_intervals,
    validate_experiment_ranking,
    verify_experiment_freeze_against_sources,
)
from app.services.backtest.encoding import canonical_decimal, format_utc_datetime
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

#: 执行事件账本中会形成真实成交的事件类型（开仓、策略平仓、保护性止损）。
_FILL_KINDS = frozenset({"open", "close", "stop_loss"})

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

#: 结果包对比的整体可比性状态展示名。
_COMPARISON_STATUS_LABELS: dict[str, str] = {
    COMPARISON_STATUS_COMPARABLE: "可比较（全部输入条件一致且关键信息完整）",
    COMPARISON_STATUS_CONDITIONS_DIFFER: "条件不同（运行条件存在差异）",
    COMPARISON_STATUS_INSUFFICIENT_INFORMATION: "信息不足（关键信息缺失）",
}

#: 单个字段对比状态的展示名。
_FIELD_STATUS_LABELS: dict[str, str] = {
    "same": "一致",
    "different": "不同",
    "missing": "信息不足",
}

#: 核心指标原值单位的展示名。
_METRIC_VALUE_UNIT_LABELS: dict[str, str] = {
    "return": "收益率（小数形式）",
    "ratio": "比率（小数形式）",
    "count": "笔",
}

#: 指标差值单位的展示名。
_DIFFERENCE_UNIT_LABELS: dict[str, str] = {
    DIFFERENCE_UNIT_PERCENTAGE_POINT: "百分点",
    DIFFERENCE_UNIT_COUNT: "笔",
    DIFFERENCE_UNIT_NUMERIC: "数值差",
}


def _parse_decimal(text: str) -> Decimal:
    stripped = text.strip()
    if not stripped:
        raise argparse.ArgumentTypeError("不能为空")
    try:
        value = Decimal(stripped)
    except InvalidOperation as exc:
        raise argparse.ArgumentTypeError(f"不是合法十进制数：{text!r}") from exc
    if not value.is_finite():
        raise argparse.ArgumentTypeError(f"必须是有限数值：{text!r}")
    return value


def _parse_positive_int(text: str) -> int:
    stripped = text.strip()
    try:
        value = int(stripped)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"不是整数：{text!r}") from exc
    if value <= 0:
        raise argparse.ArgumentTypeError(f"必须是正整数：{text!r}")
    return value


def _parse_date(text: str) -> date:
    try:
        return date.fromisoformat(text.strip())
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"不是 YYYY-MM-DD 日期：{text!r}"
        ) from exc


def _parse_path(text: str) -> Path:
    stripped = text.strip()
    if not stripped:
        raise argparse.ArgumentTypeError("路径不能为空")
    return Path(stripped)


def build_parser() -> argparse.ArgumentParser:
    """构造命令行解析器（独立函数便于测试参数）。"""
    parser = argparse.ArgumentParser(
        prog="python -m app.cli.backtest",
        description="回测命令行：真实日线运行、结果查看、策略列表、对比与实验执行",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    run = subparsers.add_parser(
        "run",
        help="使用本地已登记策略运行一条真实日线回测并原子发布结果包",
    )
    run.add_argument(
        "--strategy-id",
        default=None,
        help=(
            "已登记策略标识；必须与 --strategy-version 同时提供，"
            "完全省略时运行默认 smoke-long 版本 1"
        ),
    )
    run.add_argument(
        "--strategy-version",
        default=None,
        help="已登记策略版本；必须与 --strategy-id 同时提供",
    )
    run.add_argument(
        "--strategy-param",
        action="append",
        default=None,
        metavar="NAME=VALUE",
        help="策略专属参数（可重复）；须先显式选择策略版本",
    )
    run.add_argument(
        "--instrument-key",
        required=True,
        help="跨交易所合约键（symbol.MIC，按 ISO 10383 MIC）",
    )
    run.add_argument(
        "--start-date",
        required=True,
        type=_parse_date,
        help="起始交易日（Asia/Shanghai，含端点，YYYY-MM-DD）",
    )
    run.add_argument(
        "--end-date",
        required=True,
        type=_parse_date,
        help="结束交易日（Asia/Shanghai，含端点，YYYY-MM-DD）",
    )
    run.add_argument(
        "--initial-capital",
        required=True,
        type=_parse_decimal,
        help="正数初始资金",
    )
    run.add_argument(
        "--lookback-bars",
        required=True,
        type=_parse_positive_int,
        help="正整数回看窗口长度",
    )
    run.add_argument(
        "--risk-free-rate-annual",
        required=True,
        type=_parse_decimal,
        help="显式年化无风险利率（小数形式；0 必须显式给出）",
    )
    run.add_argument(
        "--min-trade-unit",
        required=True,
        type=_parse_positive_int,
        help="显式最小交易单位",
    )
    run.add_argument(
        "--slippage",
        required=True,
        type=_parse_decimal,
        help="显式每单位滑点",
    )
    run.add_argument(
        "--fee-per-unit",
        required=True,
        type=_parse_decimal,
        help="显式每单位费用",
    )
    run.add_argument(
        "--price-tick",
        default=None,
        type=_parse_decimal,
        help="价格最小变动；缺省时从 instruments 元数据读取",
    )
    run.add_argument(
        "--output-root",
        required=True,
        type=_parse_path,
        help="结果根目录（每次运行在其中原子发布唯一新目录）",
    )
    run.add_argument(
        "--market-root",
        default=None,
        type=_parse_path,
        help="行情库根目录（默认取 Settings.market_root）",
    )

    show = subparsers.add_parser(
        "show",
        help="只读查看一个已发布结果目录的摘要与明细入口",
    )
    show.add_argument(
        "result_directory",
        type=_parse_path,
        help="由 run 子命令发布的结果目录",
    )

    subparsers.add_parser(
        "strategies",
        help="离线列出本地显式登记的策略、版本与参数要求",
    )

    compare = subparsers.add_parser(
        "compare",
        help="离线对比两个已发布结果目录（基准 A、候选 B）的输入差异、可比性与指标差值",
    )
    compare.add_argument(
        "base_directory",
        type=_parse_path,
        help="基准运行 A 的结果目录",
    )
    compare.add_argument(
        "candidate_directory",
        type=_parse_path,
        help="候选运行 B 的结果目录",
    )

    experiment = subparsers.add_parser(
        "experiment",
        help=(
            "策略研究实验（执行前参数组合与区间预览、样本内批量执行、"
            "指标排序、候选选择冻结、独立样本外回测、分段报告、失败重试历史"
            "与验证区间复用 / 调参追溯）"
        ),
    )
    experiment_subparsers = experiment.add_subparsers(
        dest="experiment_command", required=True
    )
    preview = experiment_subparsers.add_parser(
        "preview",
        help=(
            "显式选择策略版本、有限参数候选、固定运行条件与两个区间，"
            "只核对配置和参考交易日历并发布不可变预览记录"
        ),
    )
    preview.add_argument(
        "--strategy-id",
        required=True,
        help="已登记策略标识（必须显式提供，不预选策略版本）",
    )
    preview.add_argument(
        "--strategy-version",
        required=True,
        help="已登记策略版本（必须显式提供，不回退到其他版本）",
    )
    preview.add_argument(
        "--strategy-param-candidates",
        action="append",
        default=None,
        metavar="NAME=V1,V2,...",
        help=(
            "参数候选值（可重复声明不同参数；每个已声明参数均需给出，"
            "无参数策略无需提供）"
        ),
    )
    preview.add_argument(
        "--instrument-key",
        required=True,
        help="跨交易所合约键（symbol.MIC，按 ISO 10383 MIC）",
    )
    preview.add_argument(
        "--initial-capital",
        required=True,
        type=_parse_decimal,
        help="正数初始资金",
    )
    preview.add_argument(
        "--lookback-bars",
        required=True,
        type=_parse_positive_int,
        help="正整数固定回看窗口长度（逐组合校验策略最小观察窗口）",
    )
    preview.add_argument(
        "--risk-free-rate-annual",
        required=True,
        type=_parse_decimal,
        help="显式年化无风险利率（小数形式；0 必须显式给出）",
    )
    preview.add_argument(
        "--min-trade-unit",
        required=True,
        type=_parse_positive_int,
        help="显式最小交易单位",
    )
    preview.add_argument(
        "--slippage",
        required=True,
        type=_parse_decimal,
        help="显式每单位滑点",
    )
    preview.add_argument(
        "--fee-per-unit",
        required=True,
        type=_parse_decimal,
        help="显式每单位费用",
    )
    preview.add_argument(
        "--price-tick",
        default=None,
        type=_parse_decimal,
        help="价格最小变动；缺省时从 instruments 元数据读取",
    )
    preview.add_argument(
        "--in-sample-start",
        required=True,
        type=_parse_date,
        help="样本内起始交易日（Asia/Shanghai，含端点，YYYY-MM-DD）",
    )
    preview.add_argument(
        "--in-sample-end",
        required=True,
        type=_parse_date,
        help="样本内结束交易日（Asia/Shanghai，含端点，YYYY-MM-DD）",
    )
    preview.add_argument(
        "--out-of-sample-start",
        required=True,
        type=_parse_date,
        help="样本外起始交易日（Asia/Shanghai，含端点，YYYY-MM-DD）",
    )
    preview.add_argument(
        "--out-of-sample-end",
        required=True,
        type=_parse_date,
        help="样本外结束交易日（Asia/Shanghai，含端点，YYYY-MM-DD）",
    )
    preview.add_argument(
        "--target-metric",
        required=True,
        help="可比较数值指标标识（不预选目标指标）",
    )
    preview.add_argument(
        "--sort-direction",
        required=True,
        help="排序方向：asc 或 desc（不预选排序方向）",
    )
    preview.add_argument(
        "--experiment-root",
        required=True,
        type=_parse_path,
        help="实验根目录（与结果根目录分开；每次预览原子发布唯一新实验目录）",
    )
    preview.add_argument(
        "--market-root",
        default=None,
        type=_parse_path,
        help="行情库根目录（默认取 Settings.market_root）",
    )
    run = experiment_subparsers.add_parser(
        "run",
        help=(
            "按已发布实验预览记录的稳定顺序执行样本内有效参数组合，"
            "为每组原子发布结果包并独立发布运行状态记录"
        ),
    )
    run.add_argument(
        "--experiment-id",
        required=True,
        help="已发布实验预览记录的 32 位小写十六进制实验标识",
    )
    run.add_argument(
        "--experiment-root",
        required=True,
        type=_parse_path,
        help="实验根目录（按实验标识发现预览记录，并原子发布唯一新运行记录目录）",
    )
    run.add_argument(
        "--output-root",
        required=True,
        type=_parse_path,
        help="回测结果根目录（每组结果包独立原子发布，不覆盖已有结果）",
    )
    run.add_argument(
        "--market-root",
        default=None,
        type=_parse_path,
        help="行情库根目录（默认取 Settings.market_root）",
    )
    rank = experiment_subparsers.add_parser(
        "rank",
        help=(
            "只读核对已发布样本内运行记录所引用结果包的快照与运行条件，"
            "按目标指标与指定方向稳定排序并保留排除原因"
        ),
    )
    rank.add_argument(
        "--experiment-run-id",
        required=True,
        help="已发布实验运行记录的 32 位小写十六进制运行记录标识",
    )
    rank.add_argument(
        "--experiment-root",
        required=True,
        type=_parse_path,
        help="实验根目录（按运行记录标识只读发现已发布运行记录）",
    )
    rank.add_argument(
        "--output-root",
        required=True,
        type=_parse_path,
        help="回测结果根目录（只读发现运行记录引用的已发布结果包）",
    )
    freeze = experiment_subparsers.add_parser(
        "freeze",
        help=(
            "依据已发布样本内运行记录与结果包显式选择一组合格候选并保存选择依据，"
            "原子发布不可变冻结记录（不读取样本外价格）"
        ),
    )
    freeze.add_argument(
        "--experiment-run-id",
        required=True,
        help="已发布实验运行记录的 32 位小写十六进制运行记录标识",
    )
    freeze.add_argument(
        "--combination-ordinal",
        "--ordinal",
        dest="combination_ordinal",
        required=True,
        type=_parse_positive_int,
        help="显式选择的候选组合序号（必须属于当前运行记录的合格候选）",
    )
    freeze.add_argument(
        "--selection-rationale",
        "--rationale",
        dest="selection_rationale",
        required=True,
        help="非空选择依据（仅作研究提示，不自动判定优劣）",
    )
    freeze.add_argument(
        "--experiment-root",
        required=True,
        type=_parse_path,
        help="实验根目录（读取预览与运行记录，并原子发布唯一新冻结记录目录）",
    )
    freeze.add_argument(
        "--output-root",
        required=True,
        type=_parse_path,
        help="回测结果根目录（只读核对所选候选的结果包与行情快照）",
    )
    show_freeze = experiment_subparsers.add_parser(
        "show-freeze",
        help="只读按冻结标识查回已发布候选选择与冻结记录并打印所选内容",
    )
    show_freeze.add_argument(
        "--freeze-id",
        required=True,
        help="已发布冻结记录的 32 位小写十六进制冻结标识",
    )
    show_freeze.add_argument(
        "--experiment-root",
        required=True,
        type=_parse_path,
        help="实验根目录（按冻结标识只读发现已发布冻结记录）",
    )
    run_out_of_sample = experiment_subparsers.add_parser(
        "run-out-of-sample",
        help=(
            "仅从有效冻结记录启动独立样本外回测：独立账户与观察窗口、"
            "复用归属校验与结果包原子发布，并追加不可变样本外运行记录"
        ),
    )
    run_out_of_sample.add_argument(
        "--freeze-id",
        required=True,
        help="已发布冻结记录的 32 位小写十六进制冻结标识",
    )
    run_out_of_sample.add_argument(
        "--experiment-root",
        required=True,
        type=_parse_path,
        help="实验根目录（读取冻结与来源记录，并原子发布唯一新样本外运行记录目录）",
    )
    run_out_of_sample.add_argument(
        "--output-root",
        required=True,
        type=_parse_path,
        help="回测结果根目录（样本外结果包独立原子发布，不覆盖已有结果）",
    )
    run_out_of_sample.add_argument(
        "--market-root",
        default=None,
        type=_parse_path,
        help="行情库根目录（默认取 Settings.market_root）",
    )
    report = experiment_subparsers.add_parser(
        "report",
        help=(
            "只读关联样本内选择、冻结依据与全部样本外验证尝试，"
            "独立分段展示区间、状态、指标与单位（不访问行情库或数据库）"
        ),
    )
    report.add_argument(
        "--freeze-id",
        required=True,
        help="已发布冻结记录的 32 位小写十六进制冻结标识",
    )
    report.add_argument(
        "--experiment-root",
        required=True,
        type=_parse_path,
        help="实验根目录（只读发现冻结、样本内运行与样本外尝试记录）",
    )
    report.add_argument(
        "--output-root",
        required=True,
        type=_parse_path,
        help="回测结果根目录（只读发现并校验已发布结果包）",
    )
    retry = experiment_subparsers.add_parser(
        "retry",
        help=(
            "按实验阶段与原尝试定位最新失败尝试并追加独立不可变重试记录；"
            "保留原参数、条件、区间与失败原因，不覆盖原记录或已完成结果"
        ),
    )
    retry.add_argument(
        "--stage",
        required=True,
        choices=(STAGE_IN_SAMPLE, STAGE_OUT_OF_SAMPLE),
        help="失败项所属阶段：in_sample 或 out_of_sample",
    )
    retry.add_argument(
        "--attempt-id",
        required=True,
        help=(
            "原尝试标识：样本内为 experiment_run_id，样本外为 "
            "out_of_sample_run_id，也可为最新失败重试记录标识"
        ),
    )
    retry.add_argument(
        "--combination-ordinal",
        default=None,
        type=_parse_positive_int,
        help="样本内目标组合序号（样本内必填；样本外不接受）",
    )
    retry.add_argument(
        "--experiment-root",
        required=True,
        type=_parse_path,
        help="实验根目录（只读定位原记录与追加唯一新重试记录目录）",
    )
    retry.add_argument(
        "--output-root",
        required=True,
        type=_parse_path,
        help="回测结果根目录（核对快照并独立发布成功重试结果包）",
    )
    retry.add_argument(
        "--market-root",
        default=None,
        type=_parse_path,
        help="行情库根目录（默认取 Settings.market_root）",
    )
    retry_history = experiment_subparsers.add_parser(
        "retry-history",
        help=(
            "只读按阶段与原尝试展示原尝试与完整重试链的关联、状态、"
            "运行标识、指标或失败原因（不访问行情库、数据库或执行策略）"
        ),
    )
    retry_history.add_argument(
        "--stage",
        required=True,
        choices=(STAGE_IN_SAMPLE, STAGE_OUT_OF_SAMPLE),
        help="原尝试所属阶段：in_sample 或 out_of_sample",
    )
    retry_history.add_argument(
        "--attempt-id",
        required=True,
        help=(
            "原尝试标识：样本内为 experiment_run_id，样本外为 "
            "out_of_sample_run_id，也可为重试记录标识"
        ),
    )
    retry_history.add_argument(
        "--combination-ordinal",
        default=None,
        type=_parse_positive_int,
        help="样本内目标组合序号（样本内必填；样本外不接受）",
    )
    retry_history.add_argument(
        "--experiment-root",
        required=True,
        type=_parse_path,
        help="实验根目录（只读发现原尝试与全部重试记录）",
    )
    interval_history = experiment_subparsers.add_parser(
        "interval-history",
        help=(
            "只读按冻结标识或显式样本外区间查询验证区间复用与调参追溯，"
            "列出相关实验、冻结、样本外尝试与失败重试（不访问行情库或数据库）"
        ),
    )
    interval_history.add_argument(
        "--experiment-root",
        required=True,
        type=_parse_path,
        help=(
            "实验根目录（只读扫描全部已发布冻结、样本外运行与失败重试记录）"
        ),
    )
    interval_history.add_argument(
        "--freeze-id",
        default=None,
        help=(
            "可选：冻结标识；按该冻结所在验证区间查回同区间全部相关记录"
            "（不能与显式区间同时使用）"
        ),
    )
    interval_history.add_argument(
        "--out-of-sample-start",
        default=None,
        type=_parse_date,
        help=(
            "可选：验证区间起始交易日（Asia/Shanghai，含端点，YYYY-MM-DD；"
            "须与结束日成对提供）"
        ),
    )
    interval_history.add_argument(
        "--out-of-sample-end",
        default=None,
        type=_parse_date,
        help=(
            "可选：验证区间结束交易日（Asia/Shanghai，含端点，YYYY-MM-DD；"
            "须与开始日成对提供）"
        ),
    )
    return parser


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
    _print_result_view(view)
    return 0


def compare_result_command(args: argparse.Namespace) -> int:
    """执行 ``compare`` 子命令：只读对比两个结果包的输入差异与可比性。"""
    comparison = compare_result_packages(
        args.base_directory,
        args.candidate_directory,
    )
    _print_comparison(comparison)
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


def _format_experiment_parameters(
    parameters: Mapping[str, int | Decimal],
) -> str:
    if not parameters:
        return "（无专属参数）"
    return "，".join(
        f"{name}={serialize_parameter_value(parameters[name])}"
        for name in sorted(parameters)
    )


def _print_experiment_preview(record: ExperimentRecord, directory: Path) -> None:
    """打印执行前实验预览的稳定中文摘要。"""
    preview = record.preview
    conditions = record.conditions
    resolved = conditions.resolved_spec
    print("实验预览（仅配置与参考交易日历校验，未执行策略、未读取样本外价格）")
    print(f"实验标识：{record.experiment_id}")
    print(f"创建时间：{format_utc_datetime(record.created_at)}")
    print(f"策略：{record.strategy_id}（版本 {record.strategy_version}）")
    print("参数候选（规范化后按参数名与数值升序）：")
    if preview.candidate_values:
        for name in sorted(preview.candidate_values):
            rendered = ", ".join(
                str(serialize_parameter_value(value))
                for value in preview.candidate_values[name]
            )
            print(f"  {name}：{rendered}")
    else:
        print("  无专属参数（单一空组合）")
    print("重复候选（按规范化值去重）：")
    if preview.duplicate_candidates:
        for duplicate in preview.duplicate_candidates:
            print(
                f"  {duplicate.parameter}="
                f"{serialize_parameter_value(duplicate.value)}"
                f"（出现 {duplicate.occurrences} 次）"
            )
    else:
        print("  无")
    print("固定运行条件：")
    print(f"  标的：{conditions.instrument_key}")
    print(
        "  初始资金："
        + canonical_decimal(conditions.initial_capital, name="initial_capital")
    )
    print(f"  回看窗口 lookback_bars：{conditions.lookback_bars}")
    print(
        "  年化无风险利率："
        + canonical_decimal(
            conditions.risk_free_rate_annual,
            name="risk_free_rate_annual",
        )
    )
    spec = resolved.spec
    print(
        "  交易规格："
        "price_tick="
        + canonical_decimal(spec.price_tick, name="instrument_spec.price_tick")
        + f"（来源 {resolved.sources.price_tick.value}），"
        "min_trade_unit="
        + str(spec.min_trade_unit)
        + f"（来源 {resolved.sources.min_trade_unit.value}），"
        "slippage="
        + canonical_decimal(spec.slippage, name="instrument_spec.slippage")
        + "，fee_per_unit="
        + canonical_decimal(
            spec.fee_per_unit, name="instrument_spec.fee_per_unit"
        )
    )
    if conditions.currency is not None:
        print(f"  币种：{conditions.currency}")
    else:
        print(
            "  币种：null（原因："
            f"{conditions.currency_unavailable_reason or '未提供'}）"
        )
    print("区间（Asia/Shanghai 本地交易日，端点包含）：")
    for label, interval in (
        ("样本内", record.in_sample),
        ("样本外", record.out_of_sample),
    ):
        print(
            f"  {label}：请求 {interval.start_date.isoformat()} → "
            f"{interval.end_date.isoformat()}；实际 "
            f"{format_utc_datetime(interval.first_session)} → "
            f"{format_utc_datetime(interval.last_session)}"
            f"（{interval.session_count} 个交易日）"
        )
    print(f"目标指标：{record.target_metric}")
    print(f"排序方向：{record.sort_direction}")
    print(
        "组合统计：去重前原始候选 "
        f"{preview.total_combinations_before_dedup} 个，规范化去重后 "
        f"{preview.total_combinations} 个；有效 "
        f"{len(preview.valid_combinations)} 个，无效 "
        f"{len(preview.invalid_combinations)} 个"
    )
    print(f"有效组合（{len(preview.valid_combinations)} 个，稳定排序）：")
    for combination in preview.valid_combinations:
        print(
            f"  序号 {combination.ordinal}："
            f"{_format_experiment_parameters(combination.parameters)}"
        )
    if preview.invalid_combinations:
        print(
            f"无效组合（{len(preview.invalid_combinations)} 个，含字段原因）："
        )
        for combination in preview.invalid_combinations:
            print(
                f"  序号 {combination.ordinal}："
                f"{_format_experiment_parameters(combination.parameters)}"
            )
            for issue in combination.issues:
                print(f"    字段 {issue.field}：{issue.reason}")
    print(f"实验记录：{directory / EXPERIMENT_FILENAME}")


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
    owns_store = market_store is None
    store = market_store or MarketStore(market_root)
    try:
        in_sample, out_of_sample = validate_experiment_intervals(
            store,
            args.in_sample_start,
            args.in_sample_end,
            args.out_of_sample_start,
            args.out_of_sample_end,
        )
    finally:
        if owns_store:
            store.close()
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
    _print_experiment_preview(record, directory)
    return 0


_RUN_STATUS_LABELS: dict[str, str] = {
    RUN_STATUS_COMPLETED: "已完成",
    RUN_STATUS_FAILED: "失败",
    RUN_STATUS_NOT_EXECUTED: "未执行（预览判定无效）",
}

_RUN_METRIC_KEYS = (
    "nav_total_return",
    "max_asset_drawdown_pct",
    "trade_count",
    "win_rate",
    "payoff_ratio",
    "sharpe",
)


def _format_run_metric_value(metrics: Mapping[str, Any], key: str) -> str:
    values = metrics.get("metrics")
    if isinstance(values, Mapping):
        value = values.get(key)
        if value is not None:
            return str(value)
    unavailable = metrics.get("unavailable")
    if isinstance(unavailable, Mapping):
        reason = unavailable.get(key)
        if isinstance(reason, str) and reason.strip():
            return f"null（{reason}）"
    return "null（未记录原因）"


def _print_experiment_run(
    preview: LoadedExperimentPreview,
    preview_directory: Path,
    record: ExperimentRunRecord,
    directory: Path,
) -> None:
    """打印样本内批量执行的稳定中文摘要。"""
    conditions = record.conditions
    completed = sum(
        1
        for item in record.combinations
        if item.status == RUN_STATUS_COMPLETED
    )
    failed = sum(
        1 for item in record.combinations if item.status == RUN_STATUS_FAILED
    )
    not_executed = sum(
        1
        for item in record.combinations
        if item.status == RUN_STATUS_NOT_EXECUTED
    )
    print("实验运行（样本内批量执行；仅读取样本内参考日历与候选价格）")
    print(f"运行记录标识：{record.experiment_run_id}")
    print(f"预览实验标识：{preview.experiment_id}")
    print(f"预览记录：{preview_directory / EXPERIMENT_FILENAME}")
    print(f"创建时间：{format_utc_datetime(record.created_at)}")
    print(f"策略：{record.strategy_id}（版本 {record.strategy_version}）")
    print(f"阶段：{record.stage}")
    print(
        "固定运行条件：标的 "
        f"{conditions.instrument_key}；初始资金 "
        f"{canonical_decimal(conditions.initial_capital, name='initial_capital')}；"
        f"lookback_bars={conditions.lookback_bars}；年化无风险利率="
        f"{canonical_decimal(conditions.risk_free_rate_annual, name='risk_free_rate_annual')}"
    )
    print(
        "样本内区间：请求 "
        f"{record.interval.start_date.isoformat()} → "
        f"{record.interval.end_date.isoformat()}；实际 "
        f"{format_utc_datetime(record.interval.first_session)} → "
        f"{format_utc_datetime(record.interval.last_session)}"
        f"（{record.interval.session_count} 个交易日）"
    )
    print(f"目标指标：{record.target_metric}")
    print(f"排序方向：{record.sort_direction}")
    print(
        f"组合统计：共 {len(record.combinations)} 个；已完成 {completed} 个，"
        f"失败 {failed} 个，未执行 {not_executed} 个"
    )
    print("逐组合状态（按预览序号）：")
    for combination in record.combinations:
        print(
            f"  序号 {combination.ordinal}："
            f"{_format_experiment_parameters(combination.parameters)} → "
            f"{_RUN_STATUS_LABELS[combination.status]}"
        )
        if combination.status == RUN_STATUS_COMPLETED:
            print(f"    运行标识：{combination.run_id}")
            print(f"    行情快照：{combination.data_snapshot_id}")
            metrics = combination.metrics or {}
            rendered = "；".join(
                f"{key}={_format_run_metric_value(metrics, key)}"
                for key in _RUN_METRIC_KEYS
            )
            print(f"    指标：{rendered}")
            print(
                f"    目标指标 {record.target_metric}："
                f"{_format_run_metric_value(metrics, record.target_metric)}"
            )
        elif combination.status == RUN_STATUS_FAILED:
            print(f"    失败原因：{combination.failure_reason}")
        else:
            for issue in combination.issues:
                print(f"    字段 {issue.field}：{issue.reason}")
    print(f"实验运行记录：{directory / EXPERIMENT_RUN_FILENAME}")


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
    owns_store = market_store is None
    store = market_store or MarketStore(market_root)
    try:
        combinations = execute_in_sample_combinations(
            store, selection, preview, args.output_root
        )
    finally:
        if owns_store:
            store.close()
    record = build_experiment_run_record(
        preview=preview, combinations=combinations
    )
    directory = publish_experiment_run_record(record, args.experiment_root)
    _print_experiment_run(preview, preview_directory, record, directory)
    if any(
        item.status == RUN_STATUS_FAILED for item in record.combinations
    ):
        return 1
    return 0


def _print_experiment_ranking(ranking: ExperimentRanking) -> None:
    """打印样本内指标排序的稳定中文摘要。"""
    conditions = ranking.conditions
    resolved = conditions.resolved_spec
    spec = resolved.spec
    direction_label = (
        "asc（升序）"
        if ranking.sort_direction == SORT_DIRECTION_ASC
        else "desc（降序）"
    )
    print(
        "样本内指标排序（只读已发布运行记录与结果包；"
        "未访问行情库、数据库或执行策略）"
    )
    print(f"运行记录标识：{ranking.experiment_run_id}")
    print(f"预览实验标识：{ranking.preview_experiment_id}")
    print(
        f"策略：{ranking.strategy_id}（版本 {ranking.strategy_version}）"
    )
    print("固定运行条件：")
    print(f"  标的：{conditions.instrument_key}")
    print(
        "  初始资金："
        + canonical_decimal(conditions.initial_capital, name="initial_capital")
    )
    print(f"  回看窗口 lookback_bars：{conditions.lookback_bars}")
    print(
        "  年化无风险利率："
        + canonical_decimal(
            conditions.risk_free_rate_annual,
            name="risk_free_rate_annual",
        )
    )
    print(
        "  交易规格：price_tick="
        + canonical_decimal(spec.price_tick, name="instrument_spec.price_tick")
        + f"（来源 {resolved.sources.price_tick.value}），min_trade_unit="
        + str(spec.min_trade_unit)
        + f"（来源 {resolved.sources.min_trade_unit.value}），slippage="
        + canonical_decimal(spec.slippage, name="instrument_spec.slippage")
        + "，fee_per_unit="
        + canonical_decimal(
            spec.fee_per_unit, name="instrument_spec.fee_per_unit"
        )
    )
    if conditions.currency is not None:
        print(f"  币种：{conditions.currency}")
    else:
        print(
            "  币种：null（原因："
            f"{conditions.currency_unavailable_reason or '未提供'}）"
        )
    print(
        "  行情 schema 版本："
        f"{conditions.to_payload()['market_data']['schema_version']}"
    )
    interval = ranking.interval
    print(
        "样本内区间：请求 "
        f"{interval.start_date.isoformat()} → "
        f"{interval.end_date.isoformat()}；实际 "
        f"{format_utc_datetime(interval.first_session)} → "
        f"{format_utc_datetime(interval.last_session)}"
        f"（{interval.session_count} 个交易日）"
    )
    if ranking.expected_snapshot_id is not None:
        print(f"行情快照：{ranking.expected_snapshot_id}")
    elif ranking.completed_count:
        print("行情快照：未唯一确定（见异常）")
    else:
        print("行情快照：无（没有已完成组合）")
    print(
        f"目标指标：{ranking.target_metric}"
        f"（单位 {ranking.target_metric_unit}）"
    )
    print(f"排序方向：{direction_label}")
    print(
        f"组合统计：已完成 {ranking.completed_count} 个；"
        f"参与排序 {len(ranking.ranked)} 个；"
        f"未参与排序 {len(ranking.excluded)} 个"
    )
    if ranking.anomalies:
        print(f"异常（{len(ranking.anomalies)} 个）：")
        for anomaly in ranking.anomalies:
            location = (
                "全局"
                if anomaly.ordinal is None
                else f"组合序号 {anomaly.ordinal}"
            )
            print(
                f"  {location}：{anomaly.message}（{anomaly.kind}）"
            )
        print(
            "已停止跨条件排序：不输出排名，不静默删除不匹配项；"
            "请先核对上述异常"
        )
    if ranking.ranked:
        print(
            f"排序结果（{len(ranking.ranked)} 个，"
            f"{ranking.target_metric} {ranking.sort_direction}）："
        )
        for item in ranking.ranked:
            print(
                f"  第 {item.rank} 名：序号 {item.ordinal}："
                f"{_format_experiment_parameters(item.parameters)}；"
                f"{ranking.target_metric}={item.value}；"
                f"运行标识={item.run_id}；"
                f"行情快照={item.data_snapshot_id}"
            )
    if ranking.excluded:
        print(f"未参与排序的组合（{len(ranking.excluded)} 个）：")
        for exclusion in ranking.excluded:
            print(
                f"  序号 {exclusion.ordinal}："
                f"{_format_experiment_parameters(exclusion.parameters)} → "
                f"{_RUN_STATUS_LABELS[exclusion.status]}"
            )
            print(f"    排除原因：{exclusion.reason}")
            if exclusion.status == RUN_STATUS_NOT_EXECUTED:
                for issue in exclusion.issues:
                    print(f"    字段 {issue.field}：{issue.reason}")
    if not ranking.anomalies and not ranking.ranked:
        print(
            "没有可选组合：没有已完成且目标指标有定义的组合；"
            "不会自动选择备用参数"
        )


def experiment_rank_command(args: argparse.Namespace) -> int:
    """执行 ``experiment rank``：发现运行记录 → 只读一致性核对 → 排序展示。"""
    _, payload = find_experiment_run(
        args.experiment_root, args.experiment_run_id
    )
    record = parse_experiment_run_payload(payload)
    if record.experiment_run_id != args.experiment_run_id:
        raise ValueError(
            "实验运行记录标识与请求不一致："
            f"{record.experiment_run_id!r} != {args.experiment_run_id!r}"
        )
    ranking = rank_experiment_run(record, args.output_root)
    _print_experiment_ranking(ranking)
    if ranking.anomalies or not ranking.ranked:
        return 1
    return 0


def _print_experiment_freeze(
    record: ExperimentFreezeRecord,
    directory: Path,
    *,
    readonly: bool,
) -> None:
    """打印候选选择冻结记录的稳定中文摘要。"""
    conditions = record.conditions
    resolved = conditions.resolved_spec
    spec = resolved.spec
    result = record.in_sample_result
    if readonly:
        print(
            "冻结记录（只读查回；未访问行情库、数据库或样本外价格）"
        )
    else:
        print(
            "候选参数选择与冻结（依据样本内运行记录与结果包；"
            "未访问行情库、数据库或样本外价格）"
        )
    print(f"冻结标识：{record.freeze_id}")
    print(f"创建时间：{format_utc_datetime(record.created_at)}")
    print(f"样本内运行记录标识：{record.experiment_run_id}")
    print(f"预览实验标识：{record.preview_experiment_id}")
    print(f"策略：{record.strategy_id}（版本 {record.strategy_version}）")
    print(f"所选参数：{_format_experiment_parameters(record.parameters)}")
    print(f"选择依据：{record.selection_rationale}")
    print(
        f"目标指标：{record.target_metric}"
        f"（单位 {result.target_metric_unit}）"
    )
    print(f"排序方向：{record.sort_direction}")
    print(
        f"样本内结果：运行标识 {result.run_id}；"
        f"组合序号 {result.ordinal}；第 {result.rank} 名；"
        f"{record.target_metric}={result.target_metric_value}；"
        f"行情快照 {result.data_snapshot_id}"
    )
    print("固定运行条件：")
    print(f"  标的：{conditions.instrument_key}")
    print(
        "  初始资金："
        + canonical_decimal(conditions.initial_capital, name="initial_capital")
    )
    print(f"  回看窗口 lookback_bars：{conditions.lookback_bars}")
    print(
        "  年化无风险利率："
        + canonical_decimal(
            conditions.risk_free_rate_annual,
            name="risk_free_rate_annual",
        )
    )
    print(
        "  交易规格：price_tick="
        + canonical_decimal(spec.price_tick, name="instrument_spec.price_tick")
        + f"（来源 {resolved.sources.price_tick.value}），min_trade_unit="
        + str(spec.min_trade_unit)
        + f"（来源 {resolved.sources.min_trade_unit.value}），slippage="
        + canonical_decimal(spec.slippage, name="instrument_spec.slippage")
        + "，fee_per_unit="
        + canonical_decimal(
            spec.fee_per_unit, name="instrument_spec.fee_per_unit"
        )
    )
    if conditions.currency is not None:
        print(f"  币种：{conditions.currency}")
    else:
        print(
            "  币种：null（原因："
            f"{conditions.currency_unavailable_reason or '未提供'}）"
        )
    print("区间（Asia/Shanghai 本地交易日，端点包含）：")
    for label, interval in (
        ("样本内", record.in_sample),
        ("样本外", record.out_of_sample),
    ):
        print(
            f"  {label}：请求 {interval.start_date.isoformat()} → "
            f"{interval.end_date.isoformat()}；实际 "
            f"{format_utc_datetime(interval.first_session)} → "
            f"{format_utc_datetime(interval.last_session)}"
            f"（{interval.session_count} 个交易日）"
        )
    print(f"冻结记录：{directory / EXPERIMENT_FREEZE_FILENAME}")


def experiment_freeze_command(
    args: argparse.Namespace,
    *,
    registry: StrategyRegistry | None = None,
) -> int:
    """执行 ``experiment freeze``：发现运行记录与预览 → 显式选择 → 冻结发布。"""
    _, run_payload = find_experiment_run(
        args.experiment_root, args.experiment_run_id
    )
    run_record = parse_experiment_run_payload(run_payload)
    if run_record.experiment_run_id != args.experiment_run_id:
        raise ValueError(
            "实验运行记录标识与请求不一致："
            f"{run_record.experiment_run_id!r} != {args.experiment_run_id!r}"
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
    _print_experiment_freeze(record, directory, readonly=False)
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
    _print_experiment_freeze(record, directory, readonly=True)
    return 0


_OUT_OF_SAMPLE_STATUS_LABELS: dict[str, str] = {
    RUN_STATUS_COMPLETED: "已完成",
    RUN_STATUS_FAILED: "失败",
}


def _print_experiment_out_of_sample_run(
    freeze: ExperimentFreezeRecord,
    freeze_directory: Path,
    record: ExperimentOutOfSampleRunRecord,
    directory: Path,
) -> None:
    """打印独立样本外回测的稳定中文摘要。"""
    conditions = record.conditions
    interval = record.interval
    print(
        "独立样本外回测（仅从有效冻结记录启动；独立账户与观察窗口，"
        "仅加载样本外区间日线预热）"
    )
    print(f"样本外运行记录标识：{record.out_of_sample_run_id}")
    print(f"冻结标识：{record.freeze_id}")
    print(f"冻结记录：{freeze_directory / EXPERIMENT_FREEZE_FILENAME}")
    print(f"样本内运行记录标识：{record.experiment_run_id}")
    print(f"预览实验标识：{record.preview_experiment_id}")
    print(f"创建时间：{format_utc_datetime(record.created_at)}")
    print(f"策略：{record.strategy_id}（版本 {record.strategy_version}）")
    print(f"所选参数：{_format_experiment_parameters(record.parameters)}")
    print("固定运行条件：")
    print(f"  标的：{conditions.instrument_key}")
    print(
        "  初始资金："
        + canonical_decimal(conditions.initial_capital, name="initial_capital")
    )
    print(f"  回看窗口 lookback_bars：{conditions.lookback_bars}")
    print(
        "  年化无风险利率："
        + canonical_decimal(
            conditions.risk_free_rate_annual,
            name="risk_free_rate_annual",
        )
    )
    print(
        "样本外区间：请求 "
        f"{interval.start_date.isoformat()} → {interval.end_date.isoformat()}；"
        f"实际 {format_utc_datetime(interval.first_session)} → "
        f"{format_utc_datetime(interval.last_session)}"
        f"（{interval.session_count} 个交易日）"
    )
    print(f"目标指标：{record.target_metric}")
    print(f"排序方向：{record.sort_direction}")
    print(f"状态：{_OUT_OF_SAMPLE_STATUS_LABELS[record.status]}")
    if record.status == RUN_STATUS_COMPLETED:
        print(f"运行标识：{record.run_id}")
        print(f"行情快照：{record.data_snapshot_id}")
        metrics = record.metrics or {}
        rendered = "；".join(
            f"{key}={_format_run_metric_value(metrics, key)}"
            for key in _RUN_METRIC_KEYS
        )
        print(f"指标：{rendered}")
        print(
            f"目标指标 {record.target_metric}："
            f"{_format_run_metric_value(metrics, record.target_metric)}"
        )
    else:
        print(f"失败原因：{record.failure_reason}")
    print(
        "样本外运行记录："
        f"{directory / EXPERIMENT_OUT_OF_SAMPLE_RUN_FILENAME}"
    )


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
    _, run_payload = find_experiment_run(
        args.experiment_root, freeze.experiment_run_id
    )
    run_record = parse_experiment_run_payload(run_payload)
    if run_record.experiment_run_id != freeze.experiment_run_id:
        raise ValueError(
            "冻结记录引用的样本内运行记录标识不一致："
            f"{run_record.experiment_run_id!r} != "
            f"{freeze.experiment_run_id!r}"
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
    owns_store = market_store is None
    store = market_store or MarketStore(market_root)
    try:
        record = execute_out_of_sample_run(
            store, selection, freeze, args.output_root
        )
    finally:
        if owns_store:
            store.close()
    directory = publish_experiment_out_of_sample_run_record(
        record, args.experiment_root
    )
    _print_experiment_out_of_sample_run(
        freeze, freeze_directory, record, directory
    )
    if record.status == RUN_STATUS_FAILED:
        return 1
    return 0


_REPORT_STATUS_LABELS: dict[str, str] = {
    REPORT_STATUS_COMPLETED_WITH_TRADES: "已完成（成功，有交易）",
    REPORT_STATUS_COMPLETED_NO_TRADES: "已完成（成功，零交易）",
    REPORT_STATUS_FAILED: "失败",
    REPORT_STATUS_NOT_EXECUTED: "未执行（预览判定无效）",
    REPORT_STATUS_NOT_RUN: "未运行（尚无样本外验证记录）",
}


def _format_report_metric(metric: ReportMetric) -> str:
    if metric.value is None:
        reason = metric.unavailable_reason or "未记录原因"
        raw = f"null（{reason}）"
    else:
        raw = str(metric.value)
    unit = metric.unit if metric.unit is not None else "未记录"
    return f"{metric.name}={raw}；单位 {unit}"


def _format_report_short_sample(short: ReportShortSample) -> str:
    if not short.recorded:
        return "未记录"
    flag = "是" if short.is_short_sample else "否"
    return (
        f"{flag}（已过 {short.elapsed_days} 天，"
        f"阈值 {short.threshold_days} 天；{short.reason}）"
    )


def _print_report_interval(interval: ExperimentInterval) -> None:
    print(
        f"  请求区间：{interval.start_date.isoformat()} → "
        f"{interval.end_date.isoformat()}（Asia/Shanghai，端点包含）"
    )
    print(
        "  实际区间："
        f"{format_utc_datetime(interval.first_session)} → "
        f"{format_utc_datetime(interval.last_session)}"
    )
    print(f"  会话数：{interval.session_count}")


def _print_report_conditions(conditions: ExperimentConditions) -> None:
    resolved = conditions.resolved_spec
    spec = resolved.spec
    print("固定运行条件：")
    print(f"  标的：{conditions.instrument_key}")
    print(
        "  初始资金："
        + canonical_decimal(
            conditions.initial_capital, name="initial_capital"
        )
    )
    print(f"  回看窗口 lookback_bars：{conditions.lookback_bars}")
    print(
        "  年化无风险利率："
        + canonical_decimal(
            conditions.risk_free_rate_annual,
            name="risk_free_rate_annual",
        )
    )
    print(
        "  交易规格：price_tick="
        + canonical_decimal(
            spec.price_tick, name="instrument_spec.price_tick"
        )
        + f"（来源 {resolved.sources.price_tick.value}），min_trade_unit="
        + str(spec.min_trade_unit)
        + f"（来源 {resolved.sources.min_trade_unit.value}），slippage="
        + canonical_decimal(
            spec.slippage, name="instrument_spec.slippage"
        )
        + "，fee_per_unit="
        + canonical_decimal(
            spec.fee_per_unit, name="instrument_spec.fee_per_unit"
        )
    )
    if conditions.currency is not None:
        print(f"  币种：{conditions.currency}")
    else:
        print(
            "  币种：null（原因："
            f"{conditions.currency_unavailable_reason or '未提供'}）"
        )
    print(
        f"  行情 schema 版本："
        f"{conditions.to_payload()['market_data']['schema_version']}；"
        "价格口径：无复权"
    )


def _print_report_result(result: ReportResult) -> None:
    print(f"  运行标识：{result.run_id}")
    print(f"  行情快照：{result.data_snapshot_id}")
    print(f"  平仓交易数：{result.trade_count}")
    print(f"  短样本标记：{_format_report_short_sample(result.short_sample)}")
    print("  指标（原值）：")
    for metric in result.metrics:
        print(f"    {_format_report_metric(metric)}")
    print(f"  目标指标：{_format_report_metric(result.target_metric)}")


def _print_experiment_report(report: ExperimentReport) -> None:
    """打印只读分段报告的稳定中文摘要。"""
    print(
        "样本内与样本外分段报告（只读实验记录与结果包；"
        "未访问行情库、数据库或执行策略）"
    )
    print(f"冻结标识：{report.freeze_id}")
    print(f"冻结创建时间：{format_utc_datetime(report.freeze_created_at)}")
    print(f"策略：{report.strategy_id}（版本 {report.strategy_version}）")
    print(
        "冻结所选参数："
        f"{_format_experiment_parameters(report.parameters)}"
    )
    print(f"选择依据：{report.selection_rationale}")
    print(
        f"目标指标：{report.target_metric}"
        f"（单位 {report.target_metric_unit}）"
    )
    print(f"排序方向：{report.sort_direction}")
    _print_report_conditions(report.conditions)

    print("========== 样本内段（冻结选择来源） ==========")
    in_sample = report.in_sample
    print(
        f"状态：{_REPORT_STATUS_LABELS[in_sample.result.status]}"
    )
    print(f"实验运行记录标识：{in_sample.experiment_run_id}")
    print(f"预览实验标识：{in_sample.preview_experiment_id}")
    print(f"创建时间：{format_utc_datetime(in_sample.created_at)}")
    print(
        f"参数：{_format_experiment_parameters(in_sample.parameters)}"
    )
    _print_report_interval(in_sample.interval)
    print(
        f"所选组合：序号 {in_sample.selected_ordinal}；"
        f"第 {in_sample.selected_rank} 名"
    )
    _print_report_result(in_sample.result)
    print("样本内运行组合状态（按预览顺序）：")
    for combination in in_sample.combinations:
        marker = "（冻结所选）" if combination.selected else ""
        print(
            f"  序号 {combination.ordinal}："
            f"{_format_experiment_parameters(combination.parameters)} → "
            f"{_REPORT_STATUS_LABELS[combination.status]}{marker}"
        )
        if combination.status in (
            REPORT_STATUS_COMPLETED_WITH_TRADES,
            REPORT_STATUS_COMPLETED_NO_TRADES,
        ):
            print(f"    运行标识：{combination.run_id}")
            print(f"    行情快照：{combination.data_snapshot_id}")
            print(f"    平仓交易数：{combination.trade_count}")
        elif combination.status == REPORT_STATUS_FAILED:
            print(f"    失败原因：{combination.failure_reason}")
        else:
            for issue in combination.issues:
                print(f"    字段 {issue.field}：{issue.reason}")

    print("========== 样本外验证段（冻结样本外区间） ==========")
    out_of_sample = report.out_of_sample
    print(
        "冻结样本外参数："
        f"{_format_experiment_parameters(report.parameters)}"
    )
    _print_report_interval(out_of_sample.interval)
    if not out_of_sample.attempts:
        print(
            f"状态：{_REPORT_STATUS_LABELS[REPORT_STATUS_NOT_RUN]}"
        )
        print("结果：无（未运行，不展示指标）")
        return
    total = len(out_of_sample.attempts)
    for index, attempt in enumerate(out_of_sample.attempts, start=1):
        print(f"--- 样本外验证尝试 {index}/{total} ---")
        print(f"样本外运行记录标识：{attempt.out_of_sample_run_id}")
        print(f"创建时间：{format_utc_datetime(attempt.created_at)}")
        print(f"状态：{_REPORT_STATUS_LABELS[attempt.status]}")
        print(
            f"参数：{_format_experiment_parameters(attempt.parameters)}"
        )
        _print_report_interval(attempt.interval)
        if attempt.result is not None:
            _print_report_result(attempt.result)
        else:
            print(
                "失败原因："
                f"{attempt.failure_reason or '未记录原因'}"
            )
            print("结果：无（失败尝试不展示指标）")


def experiment_report_command(args: argparse.Namespace) -> int:
    """执行 ``experiment report``：只读关联并发两段报告，不写文件。"""
    report = load_experiment_report(
        args.experiment_root,
        args.freeze_id,
        args.output_root,
    )
    _print_experiment_report(report)
    return 0


async def run_backtest_command(
    args: argparse.Namespace,
    *,
    market_store: MarketStore | None = None,
    database_url: str | None = None,
) -> int:
    """执行 ``run`` 子命令：统一校验配置 → 读元数据 → 组装规格 → 运行 → 打包 → 发布。"""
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

    preset = InstrumentSpecPreset(
        price_tick=config.price_tick,
        min_trade_unit=config.min_trade_unit,
        slippage=config.slippage,
        fee_per_unit=config.fee_per_unit,
    )
    metadata = await _load_metadata(
        config.instrument_key,
        database_url=database_url or settings.database_url,
    )
    resolved = assemble_instrument_spec(
        config.instrument_key,
        preset,
        metadata=metadata,
    )
    resolved_strategy = validated.selection.build(
        instrument_key=config.instrument_key,
        price_tick=resolved.spec.price_tick,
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

    owns_store = market_store is None
    store = market_store or MarketStore(market_root)
    try:
        result = run_daily_backtest(store, run_input)
    finally:
        if owns_store:
            store.close()

    package = build_result_package(result)
    directory = publish_result_package(package, args.output_root)
    _print_summary(directory)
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


def _read_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"结果文件不是 JSON 对象：{path}")
    return payload


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line:
            continue
        record = json.loads(line)
        if not isinstance(record, dict):
            raise ValueError(f"结果文件行不是 JSON 对象：{path}")
        records.append(record)
    return records


def _metrics_summary(payload: Mapping[str, Any]) -> str:
    metrics = payload.get("metrics")
    if isinstance(metrics, Mapping) and metrics:
        parts = []
        for key, value in sorted(metrics.items()):
            rendered = (
                value
                if isinstance(value, str)
                else json.dumps(value, ensure_ascii=False, sort_keys=True)
            )
            parts.append(f"{key}={rendered}")
        return "，".join(parts)
    note = payload.get("note")
    if isinstance(note, str) and note.strip():
        return f"尚无可计算指标（{note.strip()}）"
    return "尚无可计算指标"


def _format_metric_value(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return json.dumps(value, ensure_ascii=False, allow_nan=False)
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def _format_inapplicable(item: Any) -> str:
    if isinstance(item, str):
        return item
    return json.dumps(item, ensure_ascii=False, sort_keys=True, allow_nan=False)


def _print_metrics(payload: Mapping[str, Any]) -> None:
    """区分数值（含 0）、null 且有原因、未提供与不适用四类状态。"""
    values = payload["metrics"]
    unavailable = payload["unavailable"]
    inapplicable = payload["inapplicable"]
    note = payload.get("note")

    entries: list[str] = []
    for key in sorted(values):
        value = values[key]
        if value is None:
            entries.append(f"{key}：null（原因：{unavailable[key]}）")
        else:
            entries.append(f"{key}：{_format_metric_value(value)}")
    for key in sorted(unavailable):
        if key in values and values[key] is None:
            continue
        entries.append(f"{key}：null（原因：{unavailable[key]}）")

    if not entries:
        if isinstance(note, str) and note.strip():
            print(f"指标：未提供（{note.strip()}）")
        else:
            print("指标：未提供")
    else:
        print("指标：")
        for entry in entries:
            print(f"  {entry}")
        if isinstance(note, str) and note.strip():
            print(f"  未提供：{note.strip()}")
    if inapplicable:
        print("不适用：")
        for item in inapplicable:
            print(f"  {_format_inapplicable(item)}")
    notes = payload.get("notes")
    if isinstance(notes, Mapping) and notes:
        print("说明：")
        for key in sorted(notes):
            print(f"  {key}：{notes[key]}")


def _print_seasonal_calendar_month_buckets(payload: Mapping[str, Any]) -> None:
    """打印月历季节桶；与演示数值 0、null 且有原因同样区分。"""
    buckets = payload.get(SEASONAL_CALENDAR_MONTH_BUCKETS_KEY)
    if not isinstance(buckets, list) or not buckets:
        return
    print("月历季节桶（出场会话交易所本地日历月，跨年聚合）：")
    for bucket in buckets:
        if not isinstance(bucket, Mapping):
            continue
        unavailable = bucket.get("unavailable")
        if not isinstance(unavailable, Mapping):
            continue
        parts = [f"month={_format_metric_value(bucket.get('month'))}"]
        for key in SEASONAL_CALENDAR_MONTH_BUCKET_UNITS:
            value = bucket.get(key)
            if value is None:
                parts.append(f"{key}=null（原因：{unavailable[key]}）")
            else:
                parts.append(f"{key}={_format_metric_value(value)}")
        print(f"  {'，'.join(parts)}")


def _print_monthly_returns(payload: Mapping[str, Any]) -> None:
    """打印实际逐月收益序列；区分数值 0 与 null 且有原因。"""
    months = payload.get(MONTHLY_RETURNS_KEY)
    if not isinstance(months, list) or not months:
        return
    print("实际逐月收益（交易所本地日历月，与月历季节桶分开命名）：")
    for entry in months:
        if not isinstance(entry, Mapping):
            continue
        unavailable = entry.get("unavailable")
        if not isinstance(unavailable, Mapping):
            continue
        parts = [f"month={_format_metric_value(entry.get('month'))}"]
        for key in MONTHLY_RETURN_UNITS:
            value = entry.get(key)
            if value is None:
                parts.append(f"{key}=null（原因：{unavailable[key]}）")
            else:
                parts.append(f"{key}={_format_metric_value(value)}")
        print(f"  {'，'.join(parts)}")


def _format_optional_session(value: Any, *, empty_label: str) -> str:
    if value is None:
        return f"null（{empty_label}）"
    return _format_metric_value(value)


def _print_drawdown_details(payload: Mapping[str, Any]) -> None:
    """打印双曲线回撤明细；无回撤/无定义/null 峰值与未恢复均显式标注。"""
    details = payload.get(DRAWDOWN_DETAILS_KEY)
    if not isinstance(details, Mapping) or not details:
        return
    print(
        "双曲线回撤明细（asset=逐日盯市 nav；"
        "realized_equity=逐日已实现权益）："
    )
    for curve, curve_label in (
        ("asset", "资产"),
        ("realized_equity", "已实现"),
    ):
        block = details.get(curve)
        if not isinstance(block, Mapping):
            continue
        unavailable = block.get("unavailable")
        if not isinstance(unavailable, Mapping):
            continue
        for key in (
            "max_amount_episode",
            "max_pct_episode",
            "longest_duration_episode",
        ):
            episode = block.get(key)
            if episode is None:
                reason = unavailable.get(key, "未提供原因")
                print(f"  {curve_label}.{key}：null（原因：{reason}）")
                continue
            if not isinstance(episode, Mapping):
                continue
            peak_text = _format_optional_session(
                episode.get("peak_session"),
                empty_label="峰值仅来自 initial_capital，此前无会话达到",
            )
            recovered_at_text = _format_optional_session(
                episode.get("recovered_at"),
                empty_label="截至最后会话未恢复",
            )
            recovered_text = _format_metric_value(
                episode.get("recovered")
            )
            if key == "longest_duration_episode":
                parts = [
                    "duration_sessions="
                    + _format_metric_value(
                        episode.get("duration_sessions")
                    ),
                    "start_session="
                    + _format_metric_value(episode.get("start_session")),
                    "end_session="
                    + _format_metric_value(episode.get("end_session")),
                    f"peak_session={peak_text}",
                    f"recovered={recovered_text}",
                    f"recovered_at={recovered_at_text}",
                ]
            else:
                parts = [
                    f"peak_session={peak_text}",
                    "trough_session="
                    + _format_metric_value(episode.get("trough_session")),
                    f"recovered={recovered_text}",
                    f"recovered_at={recovered_at_text}",
                ]
            print(f"  {curve_label}.{key}：{'，'.join(parts)}")


def _print_position_time_details(payload: Mapping[str, Any]) -> None:
    """打印仓位与时间明细：最长空仓段起止与平均仓位被排除的会话及原因。"""
    details = payload.get(POSITION_TIME_DETAILS_KEY)
    if not isinstance(details, Mapping) or not details:
        return
    unavailable = details.get("unavailable")
    if not isinstance(unavailable, Mapping):
        return
    print("仓位与时间明细（逐日收盘快照）：")
    episode = details.get("max_flat_episode")
    if episode is None:
        reason = unavailable.get("max_flat_episode", "未提供原因")
        print(f"  max_flat_episode：null（原因：{reason}）")
    elif isinstance(episode, Mapping):
        print(
            "  max_flat_episode："
            "duration_sessions="
            f"{_format_metric_value(episode.get('duration_sessions'))}，"
            "start_session="
            f"{_format_metric_value(episode.get('start_session'))}，"
            "end_session="
            f"{_format_metric_value(episode.get('end_session'))}"
        )
    excluded = details.get("exposure_ratio_excluded_sessions")
    if isinstance(excluded, list):
        if not excluded:
            print("  exposure_ratio_excluded_sessions：无")
        else:
            print(
                "  exposure_ratio_excluded_sessions"
                "（当日 nav <= 0，仓位比无定义）："
            )
            for entry in excluded:
                if not isinstance(entry, Mapping):
                    continue
                print(
                    "    session="
                    f"{_format_metric_value(entry.get('session'))}，"
                    "nav="
                    f"{_format_metric_value(entry.get('nav'))}，"
                    f"原因：{entry.get('reason')}"
                )


def _print_short_sample(payload: Mapping[str, Any]) -> None:
    info = payload.get(SHORT_SAMPLE_KEY)
    if not isinstance(info, Mapping):
        return
    flag = "是" if info.get("is_short_sample") else "否"
    reason = info.get("reason")
    print(
        f"短样本标记：{flag}"
        f"（阈值 {info.get('threshold_days')} 自然日，{reason}）"
    )


def _strategy_purpose(strategy_id: object, version: object) -> str | None:
    """按已发布清单中的身份回查本地登记描述符用途；未登记时返回 ``None``。"""
    if not isinstance(strategy_id, str) or not isinstance(version, str):
        return None
    descriptor = builtin_strategy_registry().get(strategy_id, version)
    return descriptor.purpose if descriptor is not None else None


def _format_strategy_parameters(manifest: Mapping[str, Any]) -> str:
    """格式化清单中的生效策略参数；旧包缺失时明确标为“当时未记录”。"""
    schema_version = manifest.get("schema_version")
    strategy = manifest.get("strategy")
    if not isinstance(schema_version, int) or isinstance(schema_version, bool):
        return "当时未记录"
    if schema_version < 3:
        return "当时未记录"
    parameters = (
        strategy.get("parameters") if isinstance(strategy, Mapping) else None
    )
    if not isinstance(parameters, Mapping):
        return "当时未记录"
    if not parameters:
        return "无专属参数（空集合）"
    parts: list[str] = []
    for name in sorted(parameters):
        value = parameters[name]
        rendered = (
            ("true" if value else "false")
            if isinstance(value, bool)
            else str(value)
        )
        parts.append(f"{name}={rendered}")
    return "，".join(parts)


def _format_compare_value(value: Any) -> str:
    """格式化对比中的单个原值，保留字符串原样与 JSON 的零/空/布尔区分。"""
    if isinstance(value, str):
        return value
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def _format_compare_side(value: Any, *, missing: bool) -> str:
    if missing:
        return "未记录"
    return _format_compare_value(value)


def _print_compare_field(title: str, item: FieldComparison) -> None:
    if item.status == "same":
        print(f"  {title}：一致（{_format_compare_value(item.a_value)}）")
        return
    if item.status == "different":
        print(
            f"  {title}：不同（A={_format_compare_value(item.a_value)}，"
            f"B={_format_compare_value(item.b_value)}）"
        )
        return
    print(
        f"  {title}：信息不足（"
        f"A={_format_compare_side(item.a_value, missing=item.a_missing)}，"
        f"B={_format_compare_side(item.b_value, missing=item.b_missing)}）"
    )
    if item.reason:
        print(f"    原因：{item.reason}")


def _print_comparison(comparison: BacktestComparison) -> None:
    """把已校验的离线对比结果格式化为终端文本。"""
    print("回测对比（基准 A，候选 B）")
    print("运行身份：")
    for identity, view in (
        (comparison.base_identity, comparison.base),
        (comparison.candidate_identity, comparison.candidate),
    ):
        print(f"  {identity.side}：")
        print(f"    运行标识：{identity.run_id}")
        print(f"    创建时间：{identity.created_at}")
        print(f"    结果目录：{identity.directory}")
        print(
            f"    结果 schema 版本：{identity.schema_version}"
            f"（口径/公式版本：{identity.formula_version}）"
        )
        print(
            f"    策略：{identity.strategy_id}"
            f"（版本 {identity.strategy_version}）"
        )
        print(
            "    策略参数：" + _format_strategy_parameters(view.manifest)
        )

    print("输入差异与可比性：")
    same_count = sum(
        1 for item in comparison.conditions if item.status == "same"
    )
    different_count = sum(
        1 for item in comparison.conditions if item.status == "different"
    )
    missing_count = sum(
        1 for item in comparison.conditions if item.status == "missing"
    )
    print(
        f"  输入条件核对：共 {len(comparison.conditions)} 项，"
        f"一致 {same_count} 项，不同 {different_count} 项，"
        f"信息不足 {missing_count} 项"
    )
    for item in comparison.conditions:
        tag = _FIELD_STATUS_LABELS.get(item.status, item.status)
        print(
            f"  [{tag}] {item.label}（{item.field}）："
            f"A={_format_compare_side(item.a_value, missing=item.a_missing)}，"
            f"B={_format_compare_side(item.b_value, missing=item.b_missing)}"
        )
        if item.status != "same" and item.reason:
            print(f"        原因：{item.reason}")
    print(
        "  可比性："
        + _COMPARISON_STATUS_LABELS.get(
            comparison.status, comparison.status
        )
    )

    print("策略变化：")
    _print_compare_field("策略标识", comparison.strategy.strategy_id)
    _print_compare_field("策略版本", comparison.strategy.strategy_version)
    parameters_item = comparison.strategy.parameters
    print(
        "  生效策略参数："
        + _FIELD_STATUS_LABELS.get(
            parameters_item.status, parameters_item.status
        )
    )
    print(
        "    A：" + _format_strategy_parameters(comparison.base.manifest)
    )
    print(
        "    B：" + _format_strategy_parameters(comparison.candidate.manifest)
    )
    if parameters_item.status == "missing" and parameters_item.reason:
        print(f"    原因：{parameters_item.reason}")
    changes = comparison.strategy.parameter_changes
    if changes:
        print("  参数差异：")
        for change in changes:
            if change.status == "changed":
                print(
                    f"    - {change.name}："
                    f"A={_format_compare_value(change.a_value)}，"
                    f"B={_format_compare_value(change.b_value)}"
                )
            elif change.status == "added":
                print(
                    f"    - {change.name}：新增"
                    f"（A=未记录，B={_format_compare_value(change.b_value)}）"
                )
            else:
                print(
                    f"    - {change.name}：移除"
                    f"（A={_format_compare_value(change.a_value)}，"
                    "B=未记录）"
                )
    elif parameters_item.status == "same":
        print("  参数差异：无")
    elif parameters_item.status == "missing":
        print("  参数差异：无法比较（信息不足）")
    print(
        "  单参数对照："
        + ("是" if comparison.strategy.single_parameter_control else "否")
    )

    _print_metrics_comparison(comparison.metrics)
    _print_execution_comparison(comparison)


def _format_metric_side(side: MetricSide) -> str:
    if side.status == METRIC_STATUS_DEFINED:
        return _format_compare_value(side.value)
    if side.status == METRIC_STATUS_MISSING:
        return f"当时未记录（原因：{side.reason}）"
    return f"无定义（原因：{side.reason}）"


def _format_short_sample(info: ShortSampleInfo) -> str:
    if not info.recorded:
        return "当时未记录"
    flag = "是" if info.is_short_sample else "否"
    return f"{flag}（{info.reason}）"


def _print_metrics_comparison(metrics: MetricsComparison) -> None:
    """打印六项核心指标的两侧原值、短样本标记与差值状态。"""
    print("指标对比（基准 A，候选 B）：")
    print(
        "  短样本："
        f"A={_format_short_sample(metrics.base_short_sample)}，"
        f"B={_format_short_sample(metrics.candidate_short_sample)}"
    )
    for item in metrics.items:
        value_unit = _METRIC_VALUE_UNIT_LABELS.get(
            item.value_unit, item.value_unit
        )
        print(
            f"  - {item.label}（{item.metric}，原值单位：{value_unit}）："
            f"A={_format_metric_side(item.a)}，"
            f"B={_format_metric_side(item.b)}"
        )
        if item.difference_status == DIFFERENCE_STATUS_COMPUTED:
            difference_unit = _DIFFERENCE_UNIT_LABELS.get(
                item.difference_unit, item.difference_unit
            )
            print(
                f"    差值（B−A）={_format_compare_value(item.difference)}"
                f"（单位：{difference_unit}）"
            )
        else:
            print(
                "    差值（B−A）：留空"
                f"（原因：{item.difference_reason}）"
            )


def _print_execution_event(
    side: str,
    event: ExecutionEventRecord | None,
) -> None:
    if event is None:
        print(f"  {side}：该会话无对应事件")
        return
    print(
        f"  {side}：seq={event.seq}，会话={event.session_ts}，"
        f"事件类型={_format_compare_value(event.kind)}，"
        f"原因={_format_compare_value(event.reason)}，"
        f"标的={_format_compare_value(event.instrument_key)}，"
        f"仓位批次={_format_compare_value(event.lot_id)}，"
        f"价格={_format_compare_value(event.price)}，"
        f"数量={_format_compare_value(event.qty)}，"
        f"费用={_format_compare_value(event.fee)}，"
        f"已实现盈亏={_format_compare_value(event.realized_pnl)}"
    )


def _print_execution_comparison(comparison: BacktestComparison) -> None:
    """打印执行事件账本的首次差异定位；仅依据账本记录，不推断信号或优劣。"""
    executions: ExecutionComparison = comparison.executions
    print("执行事件差异：")
    print(
        f"  执行事件数：A={executions.base_event_count}，"
        f"B={executions.candidate_event_count}"
    )
    if executions.status == EXECUTION_DIFF_STATUS_IDENTICAL:
        print(
            "  未发现执行差异"
            "（两侧执行事件按会话时间与会话内顺序完全一致）"
        )
    else:
        difference = executions.first_difference
        assert difference is not None
        print(f"  首次执行差异会话：{difference.session_ts}")
        if difference.difference_kind == EXECUTION_DIFF_KIND_FIELD_CHANGE:
            print("  差异类型：同一会话两侧对应事件字段不同")
            for field in difference.field_differences:
                print(
                    f"    - {field.label}（{field.field}）："
                    f"A={_format_compare_value(field.a_value)}，"
                    f"B={_format_compare_value(field.b_value)}"
                )
        elif difference.difference_kind == EXECUTION_DIFF_KIND_B_MISSING:
            print("  差异类型：B 在该会话缺少对应事件（A 侧有记录）")
        elif difference.difference_kind == EXECUTION_DIFF_KIND_A_MISSING:
            print("  差异类型：A 在该会话缺少对应事件（B 侧有记录）")
        else:  # pragma: no cover - 防御未知差异类型
            print(f"  差异类型：{difference.difference_kind}")
        _print_execution_event("A", difference.a_event)
        _print_execution_event("B", difference.b_event)
    if comparison.status != COMPARISON_STATUS_COMPARABLE:
        print(
            "  提示：当前可比性为"
            + _COMPARISON_STATUS_LABELS.get(
                comparison.status, comparison.status
            )
            + "；执行事件差异仅定位账本记录，不作归因或优劣判断"
        )
    print(
        "  说明：仅核对执行事件账本记录，"
        "不以成交时刻反推未记录信号，不作优劣判断。"
    )


def _print_result_view(view: ResultView) -> None:
    """把已校验的只读结果视图格式化为终端文本。"""
    manifest = view.manifest
    sessions = manifest["actual_sessions"]
    requested = manifest["requested_date_range"]
    strategy = manifest["strategy"]
    engine = manifest["engine"]
    last_daily = view.daily[-1]
    fill_count = sum(
        1 for event in view.executions if event["kind"] in _FILL_KINDS
    )
    timezone_name = requested.get("timezone")
    timezone_suffix = (
        f"（{timezone_name}）"
        if isinstance(timezone_name, str) and timezone_name.strip()
        else ""
    )

    print("结果查看")
    print(
        f"结果 schema 版本：{manifest['schema_version']}"
        f"（口径/公式版本：{manifest['formula_version']}）"
    )
    print(f"运行标识：{manifest['run_id']}")
    print(f"创建时间：{manifest['created_at']}")
    print(
        f"策略：{strategy['id']}（版本 {strategy['version']}）"
        f"；引擎：{engine['id']}（版本 {engine['version']}）"
    )
    print(f"策略参数：{_format_strategy_parameters(manifest)}")
    purpose = _strategy_purpose(strategy.get("id"), strategy.get("version"))
    if purpose is not None:
        print(f"策略用途：{purpose}")
    print(f"标的：{manifest['instrument_key']}")
    print(
        f"请求区间：{requested['start_date']} → {requested['end_date']}"
        f"{timezone_suffix}"
    )
    print(
        f"实际区间：{sessions['first_session']} → {sessions['last_session']}"
        f"（{sessions['session_count']} 个交易日）"
    )
    print("净值摘要：")
    print(f"  初始资金：{manifest['initial_capital']}")
    print(f"  期末净值：{last_daily['nav']}")
    print(f"  期末已实现权益：{last_daily['realized_equity']}")
    print(f"  期末可用资金：{last_daily['available_funds']}")
    print(f"  期末持仓数量：{last_daily['position_qty']}")
    print("交易摘要：")
    print(f"  已平仓交易：{len(view.trades)} 笔")
    print(f"  成交笔数：{fill_count}")
    _print_metrics(view.metrics)
    _print_short_sample(view.metrics)
    _print_drawdown_details(view.metrics)
    _print_position_time_details(view.metrics)
    _print_monthly_returns(view.metrics)
    _print_seasonal_calendar_month_buckets(view.metrics)
    print("明细入口：")
    print(
        f"  逐日结果：{view.directory / DAILY_FILENAME}"
        f"（{len(view.daily)} 行）"
    )
    print(
        f"  逐日持仓：{view.directory / POSITION_FILENAME}"
        f"（{len(view.positions)} 行）"
    )
    print(
        f"  执行事件：{view.directory / EXECUTION_FILENAME}"
        f"（{len(view.executions)} 行）"
    )
    print(
        f"  平仓交易：{view.directory / TRADE_FILENAME}"
        f"（{len(view.trades)} 行）"
    )
    print(f"  运行配置：{view.directory / MANIFEST_FILENAME}")
    print(f"  指标汇总：{view.directory / METRICS_FILENAME}")


def _print_summary(directory: Path) -> None:
    """只读已发布产物并打印精简摘要，不重新计算指标。"""
    manifest = _read_json(directory / MANIFEST_FILENAME)
    metrics = _read_json(directory / METRICS_FILENAME)
    daily_records = _read_jsonl(directory / DAILY_FILENAME)
    executions = _read_jsonl(directory / EXECUTION_FILENAME)
    trades = _read_jsonl(directory / TRADE_FILENAME)
    if not daily_records:
        raise ValueError("daily.jsonl 为空，无法给出期末净值摘要")

    sessions = manifest["actual_sessions"]
    strategy = manifest["strategy"]
    fill_count = sum(
        1 for event in executions if event.get("kind") in _FILL_KINDS
    )
    print("运行完成")
    print(
        f"结果 schema 版本：{manifest['schema_version']}"
        f"（口径/公式版本：{manifest['formula_version']}）"
    )
    print(f"策略：{strategy['id']}（版本 {strategy['version']}）")
    print(f"策略参数：{_format_strategy_parameters(manifest)}")
    purpose = _strategy_purpose(strategy.get("id"), strategy.get("version"))
    if purpose is not None:
        print(f"策略用途：{purpose}")
    print(
        f"实际区间：{sessions['first_session']} → {sessions['last_session']}"
        f"（{sessions['session_count']} 个交易日）"
    )
    print(f"初始资金：{manifest['initial_capital']}")
    print(f"期末净值：{daily_records[-1]['nav']}")
    print(f"交易笔数：{len(trades)}")
    print(f"成交笔数：{fill_count}")
    print(f"指标摘要：{_metrics_summary(metrics)}")
    print(f"结果目录：{directory}")


_RETRY_STATUS_LABELS: dict[str, str] = {
    RUN_STATUS_COMPLETED: "已完成",
    RUN_STATUS_FAILED: "失败",
}

_RETRY_ATTEMPT_KIND_LABELS: dict[str, str] = {
    "experiment_run_combination": "样本内运行组合",
    "out_of_sample_run": "样本外运行",
    "experiment_retry": "重试尝试",
}


def _print_experiment_retry(
    record: ExperimentRetryRecord,
    directory: Path,
) -> None:
    """打印失败重试尝试记录的稳定中文摘要。"""
    print(
        "实验失败重试（追加独立不可变尝试记录；保留原参数、条件、区间"
        "与原失败原因，不覆盖已有记录或已完成结果包）"
    )
    print(f"重试记录标识：{record.retry_id}")
    print(f"创建时间：{format_utc_datetime(record.created_at)}")
    print(f"阶段：{record.stage}")
    print(f"策略：{record.strategy_id}（版本 {record.strategy_version}）")
    if record.freeze_id is not None:
        print(f"冻结标识：{record.freeze_id}")
        print(f"组合序号：{record.combination_ordinal}（冻结所选候选）")
    else:
        print(f"组合序号：{record.combination_ordinal}")
    print(f"样本内运行记录标识：{record.experiment_run_id}")
    print(f"预览实验标识：{record.preview_experiment_id}")
    print(f"参数：{_format_experiment_parameters(record.parameters)}")
    _print_report_conditions(record.conditions)
    print(
        "前一次尝试类型："
        f"{_RETRY_ATTEMPT_KIND_LABELS[record.previous_attempt_kind]}"
        f"（{record.previous_attempt_kind}）"
    )
    print(f"前一次尝试标识：{record.previous_attempt_id}")
    print(f"前一次失败原因：{record.previous_failure_reason}")
    interval = record.interval
    print(
        f"区间：请求 {interval.start_date.isoformat()} → "
        f"{interval.end_date.isoformat()}；实际 "
        f"{format_utc_datetime(interval.first_session)} → "
        f"{format_utc_datetime(interval.last_session)}"
        f"（{interval.session_count} 个交易日）"
    )
    print(f"目标指标：{record.target_metric}")
    print(f"排序方向：{record.sort_direction}")
    print(f"状态：{_RETRY_STATUS_LABELS[record.status]}")
    if record.status == RUN_STATUS_COMPLETED:
        print(f"运行标识：{record.run_id}")
        print(f"行情快照：{record.data_snapshot_id}")
        metrics = record.metrics or {}
        rendered = "；".join(
            f"{key}={_format_run_metric_value(metrics, key)}"
            for key in _RUN_METRIC_KEYS
        )
        print(f"指标：{rendered}")
        print(
            f"目标指标 {record.target_metric}："
            f"{_format_run_metric_value(metrics, record.target_metric)}"
        )
    else:
        print(f"失败原因：{record.failure_reason}")
    print(f"重试记录：{directory / EXPERIMENT_RETRY_FILENAME}")


def experiment_retry_command(
    args: argparse.Namespace,
    *,
    market_store: MarketStore | None = None,
    registry: StrategyRegistry | None = None,
) -> int:
    """执行 ``experiment retry``：定位最新失败尝试 → 复核 → 执行 → 追加记录。"""
    target = resolve_retry_target(
        args.experiment_root,
        stage=args.stage,
        attempt_id=args.attempt_id,
        combination_ordinal=args.combination_ordinal,
    )
    require_retryable_target(target)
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
    owns_store = market_store is None
    store = market_store or MarketStore(market_root)
    try:
        if plan_in_sample is not None:
            record = execute_in_sample_retry(
                store, selection, plan_in_sample
            )
        else:
            assert plan_out_of_sample is not None
            record = execute_out_of_sample_retry(
                store, selection, plan_out_of_sample
            )
    finally:
        if owns_store:
            store.close()
    directory = publish_experiment_retry_record(
        record, args.experiment_root
    )
    _print_experiment_retry(record, directory)
    if record.status == RUN_STATUS_FAILED:
        return 1
    return 0


def _print_retry_history(history: RetryHistory) -> None:
    """打印只读重试历史的稳定中文摘要。"""
    print(
        "重试历史（只读已发布实验记录；未访问行情库、数据库、结果包"
        "或当前策略声明，未执行策略）"
    )
    print(f"阶段：{history.stage}")
    print(
        f"策略：{history.strategy_id}（版本 {history.strategy_version}）"
    )
    print(f"样本内运行记录标识：{history.experiment_run_id}")
    print(f"预览实验标识：{history.preview_experiment_id}")
    if history.freeze_id is not None:
        print(f"冻结标识：{history.freeze_id}")
    if history.combination_ordinal is not None:
        print(f"组合序号：{history.combination_ordinal}")
    print(
        f"参数：{_format_experiment_parameters(history.attempts[0].parameters)}"
    )
    _print_report_conditions(history.conditions)
    interval = history.interval
    print(
        f"区间：请求 {interval.start_date.isoformat()} → "
        f"{interval.end_date.isoformat()}；实际 "
        f"{format_utc_datetime(interval.first_session)} → "
        f"{format_utc_datetime(interval.last_session)}"
        f"（{interval.session_count} 个交易日）"
    )
    print(
        f"目标指标：{history.target_metric}；"
        f"排序方向：{history.sort_direction}"
    )
    print(
        f"尝试记录统计：共 {len(history.attempts)} 次（按原尝试与追加顺序）"
    )
    for index, attempt in enumerate(history.attempts, start=1):
        print(
            f"--- 第 {index} 次尝试："
            f"{_RETRY_ATTEMPT_KIND_LABELS[attempt.attempt_kind]} ---"
        )
        print(f"尝试类型：{attempt.attempt_kind}")
        print(f"尝试标识：{attempt.attempt_id}")
        if attempt.combination_ordinal is not None:
            print(f"组合序号：{attempt.combination_ordinal}")
        print(f"创建时间：{format_utc_datetime(attempt.created_at)}")
        print(f"参数：{_format_experiment_parameters(attempt.parameters)}")
        if attempt.previous_attempt_kind is not None:
            print(
                "前一次尝试："
                f"{_RETRY_ATTEMPT_KIND_LABELS[attempt.previous_attempt_kind]}"
                f"（{attempt.previous_attempt_kind}）"
            )
            print(f"前一次尝试标识：{attempt.previous_attempt_id}")
            print(f"前一次失败原因：{attempt.previous_failure_reason}")
        print(f"状态：{_RETRY_STATUS_LABELS[attempt.status]}")
        if attempt.status == RUN_STATUS_COMPLETED:
            print(f"运行标识：{attempt.run_id}")
            print(f"行情快照：{attempt.data_snapshot_id}")
            if attempt.metrics is not None:
                rendered = "；".join(
                    f"{key}={_format_run_metric_value(attempt.metrics, key)}"
                    for key in _RUN_METRIC_KEYS
                )
                print(f"指标：{rendered}")
        else:
            if attempt.previous_attempt_kind is None:
                print(f"原失败原因：{attempt.failure_reason}")
            else:
                print(f"失败原因：{attempt.failure_reason}")
            for issue in attempt.issues:
                print(f"字段 {issue.field}：{issue.reason}")


def experiment_retry_history_command(args: argparse.Namespace) -> int:
    """执行 ``experiment retry-history``：只读按原尝试展示完整重试链。"""
    history = load_retry_history(
        args.experiment_root,
        stage=args.stage,
        attempt_id=args.attempt_id,
        combination_ordinal=args.combination_ordinal,
    )
    _print_retry_history(history)
    return 0

_HISTORY_CLASSIFICATION_LABELS: dict[str, str] = {
    HISTORY_ATTEMPT_FIRST_VALIDATION: "首次验证",
    HISTORY_ATTEMPT_FAILURE_RETRY: "原配置失败重试",
    HISTORY_ATTEMPT_PARAMETER_CHANGE_REVALIDATION: "改参复验",
    HISTORY_ATTEMPT_SAME_CONFIG_REVALIDATION: "同配置重复验证",
}


def _history_classification_label(
    classification: str,
    reviewed_prior_result: bool,
) -> str:
    if classification == HISTORY_ATTEMPT_PARAMETER_CHANGE_REVALIDATION:
        if reviewed_prior_result:
            return "看过样本外结果后的改参复验"
        return "改参复验（此前尚无已完成样本外结果）"
    return _HISTORY_CLASSIFICATION_LABELS.get(
        classification, classification
    )


def _format_history_change_value(value: int | str | None) -> str:
    if value is None:
        return "（无）"
    return str(value)


def _format_history_parameter_changes(
    changes: Sequence[HistoryParameterChange],
) -> str:
    if not changes:
        return "无"
    rendered: list[str] = []
    for change in changes:
        if change.field == "strategy_id":
            label = "策略标识"
        elif change.field == "strategy_version":
            label = "策略版本"
        elif change.field.startswith("parameters."):
            label = f"参数 {change.field.removeprefix('parameters.')}"
        else:
            label = change.field
        rendered.append(
            f"{label}: {_format_history_change_value(change.previous)} → "
            f"{_format_history_change_value(change.current)}"
        )
    return "；".join(rendered)


def _print_interval_history_freeze(
    freeze: IntervalHistoryFreeze,
    index: int,
    total: int,
) -> None:
    print(f"  --- 冻结记录 {index}/{total} ---")
    print(f"  冻结标识：{freeze.freeze_id}")
    print(f"  冻结创建时间：{format_utc_datetime(freeze.created_at)}")
    print(f"  预览实验标识：{freeze.preview_experiment_id}")
    print(f"  样本内运行记录标识：{freeze.experiment_run_id}")
    print(f"  策略：{freeze.strategy_id}（版本 {freeze.strategy_version}）")
    print(
        f"  冻结参数：{_format_experiment_parameters(freeze.parameters)}"
    )
    print(
        "  复验分类："
        f"{_history_classification_label(freeze.classification, freeze.reviewed_prior_result)}"
    )
    print(
        "  是否在已有已完成样本外结果后复验："
        f"{'是' if freeze.reviewed_prior_result else '否'}"
    )
    print(
        "  相对前一验证的参数变化："
        f"{_format_history_parameter_changes(freeze.parameter_changes)}"
    )
    print(f"  选择依据：{freeze.selection_rationale}")
    print(
        f"  目标指标：{freeze.target_metric}；"
        f"排序方向：{freeze.sort_direction}"
    )
    print(
        f"  样本内请求区间：{freeze.in_sample.start_date.isoformat()} → "
        f"{freeze.in_sample.end_date.isoformat()}"
    )
    print(
        f"  样本外请求区间：{freeze.out_of_sample.start_date.isoformat()} → "
        f"{freeze.out_of_sample.end_date.isoformat()}"
    )
    print(
        "  本冻结记录下独立样本外验证次数："
        f"{freeze.original_attempt_count}；"
        f"原配置失败重试次数：{freeze.retry_count}"
    )
    _print_report_conditions(freeze.conditions)


def _print_interval_history_attempt(
    attempt: IntervalHistoryAttempt,
    index: int,
    total: int,
) -> None:
    print(f"  --- 尝试记录 {index}/{total} ---")
    print(f"  尝试标识：{attempt.attempt_id}")
    print(
        "  尝试类型："
        f"{_RETRY_ATTEMPT_KIND_LABELS.get(attempt.record_kind, attempt.record_kind)}"
        f"（{attempt.record_kind}）"
    )
    print(
        "  复验分类："
        f"{_history_classification_label(attempt.classification, attempt.reviewed_prior_result)}"
    )
    print(f"  创建时间：{format_utc_datetime(attempt.created_at)}")
    print(f"  冻结标识：{attempt.freeze_id}")
    print(f"  预览实验标识：{attempt.preview_experiment_id}")
    print(f"  样本内运行记录标识：{attempt.experiment_run_id}")
    print(
        f"  策略：{attempt.strategy_id}（版本 {attempt.strategy_version}）"
    )
    print(f"  参数：{_format_experiment_parameters(attempt.parameters)}")
    print(
        f"  目标指标：{attempt.target_metric}；"
        f"排序方向：{attempt.sort_direction}"
    )
    if attempt.parameter_changes:
        print(
            "  相对前一验证的参数变化："
            f"{_format_history_parameter_changes(attempt.parameter_changes)}"
        )
    print(
        "  是否已有已完成样本外结果："
        f"{'是' if attempt.reviewed_prior_result else '否'}"
    )
    if attempt.previous_attempt_id is not None:
        previous_kind = attempt.previous_attempt_kind or "未记录"
        print(
            "  前一次尝试类型："
            f"{_RETRY_ATTEMPT_KIND_LABELS.get(previous_kind, previous_kind)}"
            f"（{previous_kind}）"
        )
        print(f"  前一次尝试标识：{attempt.previous_attempt_id}")
        print(f"  前一次失败原因：{attempt.previous_failure_reason}")
    print(f"  状态：{_RETRY_STATUS_LABELS[attempt.status]}")
    if attempt.status == RUN_STATUS_COMPLETED:
        print(f"  运行标识：{attempt.run_id}")
        print(f"  行情快照：{attempt.data_snapshot_id}")
        metrics = attempt.metrics or {}
        rendered = "；".join(
            f"{key}={_format_run_metric_value(metrics, key)}"
            for key in _RUN_METRIC_KEYS
        )
        print(f"  指标：{rendered}")
        print(
            f"  目标指标 {attempt.target_metric}："
            f"{_format_run_metric_value(metrics, attempt.target_metric)}"
        )
    else:
        print(f"  失败原因：{attempt.failure_reason}")


def _print_validation_interval_history(
    report: ValidationIntervalHistoryReport,
) -> None:
    """打印只读验证区间复用与调参追溯摘要。"""
    print(
        "验证区间复用与调参追溯（只读已发布实验记录；未访问行情库、数据库、"
        "结果包或当前策略声明，未执行策略）"
    )
    if report.freeze_id_filter is not None:
        print(
            f"筛选条件：冻结标识 {report.freeze_id_filter}"
            "（查回该冻结所在验证区间的全部相关记录）"
        )
    elif (
        report.out_of_sample_start_filter is not None
        and report.out_of_sample_end_filter is not None
    ):
        print(
            "筛选条件：验证区间 "
            f"{report.out_of_sample_start_filter.isoformat()} → "
            f"{report.out_of_sample_end_filter.isoformat()}"
        )
    else:
        print("筛选条件：全部验证区间")
    print(f"研究提示：{HISTORY_RESEARCH_HINT}")
    if not report.intervals:
        print("结果：未发现任何已发布验证区间记录")
        return
    total = len(report.intervals)
    for interval_index, history in enumerate(
        report.intervals, start=1
    ):
        _print_interval_history_section(
            history, interval_index, total
        )
    print(f"研究提示：{HISTORY_RESEARCH_HINT}")


def _print_interval_history_section(
    history: ValidationIntervalHistory,
    index: int,
    total: int,
) -> None:
    print(
        f"========== 验证区间 {index}/{total}："
        f"{history.start_date.isoformat()} → "
        f"{history.end_date.isoformat()} =========="
    )
    print(
        f"请求验证区间：{history.start_date.isoformat()} → "
        f"{history.end_date.isoformat()}（Asia/Shanghai，端点包含）"
    )
    print(
        "实际区间："
        f"{format_utc_datetime(history.first_session)} → "
        f"{format_utc_datetime(history.last_session)}"
    )
    print(f"会话数：{history.session_count}")
    print(
        f"区间复用标记：{'已复用' if history.reused else '未复用'}"
    )
    print(f"是否已复用：{'是' if history.reused else '否'}")
    print(f"复用说明：{history.reuse_reason}")
    print(
        "相关实验标识（预览实验）："
        + (
            "，".join(history.related_experiment_ids)
            if history.related_experiment_ids
            else "无"
        )
    )
    print(
        "相关样本内运行记录标识："
        + (
            "，".join(history.related_experiment_run_ids)
            if history.related_experiment_run_ids
            else "无"
        )
    )
    print(
        f"冻结记录数：{history.freeze_count}；"
        f"独立样本外验证次数：{history.original_attempt_count}；"
        f"原配置失败重试次数：{history.retry_count}"
    )
    print("冻结与选择记录（按验证先后顺序）：")
    for freeze_index, freeze in enumerate(history.freezes, start=1):
        _print_interval_history_freeze(
            freeze, freeze_index, len(history.freezes)
        )
    print(
        "样本外验证尝试记录（按时间顺序，含原尝试与失败重试；"
        "区分原配置失败重试与看过结果后的改参复验）："
    )
    if not history.attempts:
        print("  无（该验证区间尚无已发布样本外验证尝试）")
        return
    for attempt_index, attempt in enumerate(history.attempts, start=1):
        _print_interval_history_attempt(
            attempt, attempt_index, len(history.attempts)
        )


def experiment_interval_history_command(args: argparse.Namespace) -> int:
    """执行 ``experiment interval-history``：只读查询区间复用与调参追溯。"""
    report = load_validation_interval_history(
        args.experiment_root,
        freeze_id=args.freeze_id,
        out_of_sample_start=args.out_of_sample_start,
        out_of_sample_end=args.out_of_sample_end,
    )
    _print_validation_interval_history(report)
    return 0


if __name__ == "__main__":  # pragma: no cover - 入口
    raise SystemExit(main())
