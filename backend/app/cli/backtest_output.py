"""单次回测、已发布结果与离线对比的终端展示。"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from app.domain.strategy_catalog import builtin_strategy_registry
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
    MANIFEST_FILENAME,
    METRIC_STATUS_DEFINED,
    METRIC_STATUS_MISSING,
    METRICS_FILENAME,
    MONTHLY_RETURN_UNITS,
    MONTHLY_RETURNS_KEY,
    POSITION_FILENAME,
    POSITION_TIME_DETAILS_KEY,
    SEASONAL_CALENDAR_MONTH_BUCKET_UNITS,
    SEASONAL_CALENDAR_MONTH_BUCKETS_KEY,
    SHORT_SAMPLE_KEY,
    TRADE_FILENAME,
    BacktestComparison,
    ExecutionComparison,
    ExecutionEventRecord,
    FieldComparison,
    MetricsComparison,
    MetricSide,
    ResultView,
    ShortSampleInfo,
)

#: 执行事件账本中会形成真实成交的事件类型（开仓、策略平仓、保护性止损）。
_FILL_KINDS = frozenset({"open", "close", "stop_loss"})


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


def print_comparison(comparison: BacktestComparison) -> None:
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


def print_result_view(view: ResultView) -> None:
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


def print_summary(directory: Path) -> None:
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
