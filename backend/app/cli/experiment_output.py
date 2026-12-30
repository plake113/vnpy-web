"""研究实验各阶段、分段报告与重试历史的终端展示。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.services.backtest import (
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
    REPORT_STATUS_COMPLETED_NO_TRADES,
    REPORT_STATUS_COMPLETED_WITH_TRADES,
    REPORT_STATUS_FAILED,
    REPORT_STATUS_NOT_EXECUTED,
    REPORT_STATUS_NOT_RUN,
    RUN_STATUS_COMPLETED,
    RUN_STATUS_FAILED,
    RUN_STATUS_NOT_EXECUTED,
    SORT_DIRECTION_ASC,
    ExperimentConditions,
    ExperimentFreezeRecord,
    ExperimentInterval,
    ExperimentOutOfSampleRunRecord,
    ExperimentRanking,
    ExperimentRecord,
    ExperimentReport,
    ExperimentRetryRecord,
    ExperimentRunRecord,
    HistoryParameterChange,
    IntervalHistoryAttempt,
    IntervalHistoryFreeze,
    LoadedExperimentPreview,
    ReportMetric,
    ReportResult,
    ReportShortSample,
    RetryHistory,
    ValidationIntervalHistory,
    ValidationIntervalHistoryReport,
    serialize_parameter_value,
)
from app.services.backtest.encoding import canonical_decimal, format_utc_datetime


def _format_experiment_parameters(
    parameters: Mapping[str, int | Decimal],
) -> str:
    if not parameters:
        return "（无专属参数）"
    return "，".join(
        f"{name}={serialize_parameter_value(parameters[name])}"
        for name in sorted(parameters)
    )


def print_experiment_preview(record: ExperimentRecord, directory: Path) -> None:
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


def print_experiment_run(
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


def print_experiment_ranking(ranking: ExperimentRanking) -> None:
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


def print_experiment_freeze(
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


_OUT_OF_SAMPLE_STATUS_LABELS: dict[str, str] = {
    RUN_STATUS_COMPLETED: "已完成",
    RUN_STATUS_FAILED: "失败",
}


def print_experiment_out_of_sample_run(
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


def print_experiment_report(report: ExperimentReport) -> None:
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
        if attempt.retry_id is not None:
            print(f"重试记录标识：{attempt.retry_id}")
            print(f"前一次尝试标识：{attempt.previous_attempt_id}")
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


_RETRY_STATUS_LABELS: dict[str, str] = {
    RUN_STATUS_COMPLETED: "已完成",
    RUN_STATUS_FAILED: "失败",
}

_RETRY_ATTEMPT_KIND_LABELS: dict[str, str] = {
    "experiment_run_combination": "样本内运行组合",
    "out_of_sample_run": "样本外运行",
    "experiment_retry": "重试尝试",
}


def print_experiment_retry(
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


def print_retry_history(history: RetryHistory) -> None:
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


def print_validation_interval_history(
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
