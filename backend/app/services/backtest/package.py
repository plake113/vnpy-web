"""版本化结果包与运行 manifest（issue #48）。

把一次已完成的 :class:`~app.services.backtest.run.RunResult` 组装成六个逻辑产物
（文件名 -> UTF-8 文本），供后续原子发布与只读查看复用：

- ``manifest.json``：运行身份、全部显式输入与假设、版本、数据快照标识与未执行验证；
- ``daily.jsonl``：每交易日一行收盘盯市结果（含两条曲线回撤，不含逐批持仓）；
- ``positions.jsonl``：每交易日每个在场批次一行，按交易日与批次创建顺序排列；
- ``executions.jsonl``：全运行执行事件账本，按 ``seq`` 顺序一行一个；
- ``trades.jsonl``：每次平仓成交一行，按平仓顺序排列；
- ``metrics.json``：由已序列化平仓交易记录派生的指标容器（口径/公式版本、单位
  约定、每指标数值或 null 原因、说明与不适用/未执行项），原始账本保持主体。

编码约定：UTF-8；时间归一为带偏移的 UTC ISO 8601；金额、价格、数量、费用、盈亏、
净值等十进制字段用规范十进制字符串；JSON 键顺序规范化（``sort_keys``）；无定义
数值保持 JSON ``null`` 并保留原因字段，不写 NaN / Infinity。本模块只构建内容，不写
文件系统，也不访问行情库或数据库。
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from types import MappingProxyType
from typing import Any

from app.domain.backtest import ClosedTrade, ExecutionEvent, TradeOutcome
from app.domain.enums import Direction, Exchange
from app.domain.strategy import MONTHLY_RISK_LIMIT_RATIO, PER_TRADE_RISK_RATIO
from app.domain.symbols import parse_instrument_key
from app.services.backtest.daily_range import RUN_TIMEZONE_NAME
from app.services.backtest.encoding import canonical_decimal, format_utc_datetime
from app.services.backtest.metrics import build_metrics_content
from app.services.backtest.report import (
    DailyPositionReport,
    DailyReportRow,
    build_daily_report,
)
from app.services.backtest.run import RunContext, RunResult
from app.services.backtest.spec import InstrumentMetadata

__all__ = [
    "ARTIFACT_FILENAMES",
    "DAILY_FILENAME",
    "ENGINE_ID",
    "ENGINE_VERSION",
    "EXECUTION_FILENAME",
    "FORMULA_VERSION",
    "MANIFEST_FILENAME",
    "METRICS_FILENAME",
    "POSITION_FILENAME",
    "RESULT_SCHEMA_VERSION",
    "TRADE_FILENAME",
    "ResultPackage",
    "build_result_package",
    "resolve_currency",
]

#: 结果包与六类产物的 schema 版本（字段或编码契约变化时递增）。
#: v1 → v2 增加 ``manifest.validation``；v2 → v3 在 ``manifest.strategy`` 中
#: 增加按名称排序的生效参数 ``parameters``（旧 v1 / v2 只读兼容，不改写）。
RESULT_SCHEMA_VERSION = 3

#: 指标口径 / 公式版本；随 manifest 与 metrics 留痕。
FORMULA_VERSION = "1"

#: 回测引擎标识与版本（写入 manifest）。
ENGINE_ID = "backtest-v2"
ENGINE_VERSION = "1"

MANIFEST_SCHEMA = "backtest.manifest"
DAILY_SCHEMA = "backtest.daily"
POSITION_SCHEMA = "backtest.position"
EXECUTION_SCHEMA = "backtest.execution"
TRADE_SCHEMA = "backtest.trade"
METRICS_SCHEMA = "backtest.metrics"

MANIFEST_FILENAME = "manifest.json"
DAILY_FILENAME = "daily.jsonl"
POSITION_FILENAME = "positions.jsonl"
EXECUTION_FILENAME = "executions.jsonl"
TRADE_FILENAME = "trades.jsonl"
METRICS_FILENAME = "metrics.json"

#: 六类逻辑产物的固定文件名（顺序稳定）。
ARTIFACT_FILENAMES: tuple[str, ...] = (
    MANIFEST_FILENAME,
    DAILY_FILENAME,
    POSITION_FILENAME,
    EXECUTION_FILENAME,
    TRADE_FILENAME,
    METRICS_FILENAME,
)

_CNY_EXCHANGES: tuple[Exchange, ...] = (
    Exchange.XSHG,
    Exchange.XSHE,
    Exchange.BJSE,
    Exchange.XSSC,
    Exchange.XSEC,
    Exchange.CCFX,
    Exchange.XSGE,
    Exchange.XZCE,
    Exchange.XDCE,
    Exchange.XINE,
    Exchange.GFEX,
    Exchange.SGEX,
    Exchange.CSSX,
    Exchange.XCFE,
)
_USD_EXCHANGES: tuple[Exchange, ...] = (
    Exchange.XNYS,
    Exchange.XNAS,
    Exchange.ARCX,
    Exchange.XASE,
    Exchange.BATS,
    Exchange.IEXG,
    Exchange.XCME,
    Exchange.XCBT,
    Exchange.XNYM,
    Exchange.XCEC,
    Exchange.XCBO,
    Exchange.IFUS,
)
_HKD_EXCHANGES: tuple[Exchange, ...] = (Exchange.XHKG, Exchange.XHKF)
_CAD_EXCHANGES: tuple[Exchange, ...] = (Exchange.XTSE,)

_EXCHANGE_CURRENCY: dict[Exchange, str] = {
    **dict.fromkeys(_CNY_EXCHANGES, "CNY"),
    **dict.fromkeys(_USD_EXCHANGES, "USD"),
    **dict.fromkeys(_HKD_EXCHANGES, "HKD"),
    **dict.fromkeys(_CAD_EXCHANGES, "CAD"),
}

_UNEXECUTED_VALIDATION_STAGES = (
    "monte_carlo",
    "out_of_sample",
    "small_capital_live",
    "capacity",
)


@dataclass(frozen=True, slots=True)
class ResultPackage:
    """一次已完成运行的六类版本化结果文件内容（文件名 -> UTF-8 文本）。"""

    run_id: str
    created_at: datetime
    files: Mapping[str, str]

    def __post_init__(self) -> None:
        if not isinstance(self.run_id, str) or not self.run_id.strip():
            raise ValueError(f"run_id 必须是非空字符串：{self.run_id!r}")
        if (
            not isinstance(self.created_at, datetime)
            or self.created_at.tzinfo is None
            or self.created_at.utcoffset() is None
        ):
            raise ValueError(
                f"created_at 必须是带时区的 datetime：{self.created_at!r}"
            )
        files = dict(self.files)
        if tuple(files) != ARTIFACT_FILENAMES:
            raise ValueError(
                "files 必须恰好包含并按固定顺序给出六类产物："
                f"期望 {ARTIFACT_FILENAMES!r}，实际 {tuple(files)!r}"
            )
        for name, content in files.items():
            if not isinstance(content, str):
                raise ValueError(f"产物 {name!r} 的内容必须是字符串：{content!r}")
        object.__setattr__(self, "files", MappingProxyType(files))


def _optional_decimal(value: object, *, name: str) -> str | None:
    if value is None:
        return None
    return canonical_decimal(value, name=name)


def _optional_str(value: object, *, name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{name} 必须是字符串或 None：{value!r}")
    return value


def _direction_value(value: object, *, name: str) -> str:
    if not isinstance(value, Direction):
        raise ValueError(f"{name} 必须是 Direction：{value!r}")
    return value.value


def _outcome_value(value: object, *, name: str) -> str:
    if not isinstance(value, TradeOutcome):
        raise ValueError(f"{name} 必须是 TradeOutcome：{value!r}")
    return value.value


def _daily_record(row: DailyReportRow) -> dict[str, Any]:
    if not isinstance(row, DailyReportRow):
        raise ValueError(f"逐日报告行必须是 DailyReportRow：{row!r}")
    return {
        "schema": DAILY_SCHEMA,
        "schema_version": RESULT_SCHEMA_VERSION,
        "as_of": format_utc_datetime(row.as_of, name="daily.as_of"),
        "initial_capital": canonical_decimal(
            row.initial_capital, name="daily.initial_capital"
        ),
        "realized_equity": canonical_decimal(
            row.realized_equity, name="daily.realized_equity"
        ),
        "available_funds": canonical_decimal(
            row.available_funds, name="daily.available_funds"
        ),
        "month_start_equity": canonical_decimal(
            row.month_start_equity, name="daily.month_start_equity"
        ),
        "monthly_limit": canonical_decimal(
            row.monthly_limit, name="daily.monthly_limit"
        ),
        "month_realized_loss": canonical_decimal(
            row.month_realized_loss, name="daily.month_realized_loss"
        ),
        "month_reserved_risk": canonical_decimal(
            row.month_reserved_risk, name="daily.month_reserved_risk"
        ),
        "unrealized_pnl": canonical_decimal(
            row.unrealized_pnl, name="daily.unrealized_pnl"
        ),
        "unamortized_open_fee": canonical_decimal(
            row.unamortized_open_fee, name="daily.unamortized_open_fee"
        ),
        "nav": canonical_decimal(row.nav, name="daily.nav"),
        "daily_pnl": canonical_decimal(row.daily_pnl, name="daily.daily_pnl"),
        "daily_return": _optional_decimal(
            row.daily_return, name="daily.daily_return"
        ),
        "daily_return_unavailable_reason": _optional_str(
            row.daily_return_unavailable_reason,
            name="daily.daily_return_unavailable_reason",
        ),
        "position_qty": row.position_qty,
        "market_value": canonical_decimal(
            row.market_value, name="daily.market_value"
        ),
        "gross_exposure": canonical_decimal(
            row.gross_exposure, name="daily.gross_exposure"
        ),
        "net_exposure": canonical_decimal(
            row.net_exposure, name="daily.net_exposure"
        ),
        "nav_peak": canonical_decimal(row.nav_peak, name="daily.nav_peak"),
        "nav_drawdown_amount": canonical_decimal(
            row.nav_drawdown_amount, name="daily.nav_drawdown_amount"
        ),
        "nav_drawdown_pct": _optional_decimal(
            row.nav_drawdown_pct, name="daily.nav_drawdown_pct"
        ),
        "nav_drawdown_pct_unavailable_reason": _optional_str(
            row.nav_drawdown_pct_unavailable_reason,
            name="daily.nav_drawdown_pct_unavailable_reason",
        ),
        "realized_equity_peak": canonical_decimal(
            row.realized_equity_peak, name="daily.realized_equity_peak"
        ),
        "realized_equity_drawdown_amount": canonical_decimal(
            row.realized_equity_drawdown_amount,
            name="daily.realized_equity_drawdown_amount",
        ),
        "realized_equity_drawdown_pct": _optional_decimal(
            row.realized_equity_drawdown_pct,
            name="daily.realized_equity_drawdown_pct",
        ),
        "realized_equity_drawdown_pct_unavailable_reason": _optional_str(
            row.realized_equity_drawdown_pct_unavailable_reason,
            name="daily.realized_equity_drawdown_pct_unavailable_reason",
        ),
    }


def _position_record(position: DailyPositionReport) -> dict[str, Any]:
    if not isinstance(position, DailyPositionReport):
        raise ValueError(
            f"逐日持仓明细必须是 DailyPositionReport：{position!r}"
        )
    return {
        "schema": POSITION_SCHEMA,
        "schema_version": RESULT_SCHEMA_VERSION,
        "as_of": format_utc_datetime(position.as_of, name="position.as_of"),
        "lot_id": position.lot_id,
        "instrument_key": position.instrument_key,
        "direction": _direction_value(
            position.direction, name="position.direction"
        ),
        "entry_time": format_utc_datetime(
            position.entry_time, name="position.entry_time"
        ),
        "entry_price": canonical_decimal(
            position.entry_price, name="position.entry_price"
        ),
        "remaining_qty": position.remaining_qty,
        "initial_stop": canonical_decimal(
            position.initial_stop, name="position.initial_stop"
        ),
        "current_stop": canonical_decimal(
            position.current_stop, name="position.current_stop"
        ),
        "favorable_extreme": canonical_decimal(
            position.favorable_extreme, name="position.favorable_extreme"
        ),
        "mark_price": canonical_decimal(
            position.mark_price, name="position.mark_price"
        ),
        "unrealized_pnl": canonical_decimal(
            position.unrealized_pnl, name="position.unrealized_pnl"
        ),
        "unamortized_open_fee": canonical_decimal(
            position.unamortized_open_fee,
            name="position.unamortized_open_fee",
        ),
    }


def _execution_record(event: ExecutionEvent) -> dict[str, Any]:
    if not isinstance(event, ExecutionEvent):
        raise ValueError(f"执行事件必须是 ExecutionEvent：{event!r}")
    return {
        "schema": EXECUTION_SCHEMA,
        "schema_version": RESULT_SCHEMA_VERSION,
        "seq": event.seq,
        "session_ts": format_utc_datetime(
            event.session_ts, name="execution.session_ts"
        ),
        "kind": event.kind,
        "reason": _optional_str(event.reason, name="execution.reason"),
        "instrument_key": _optional_str(
            event.instrument_key, name="execution.instrument_key"
        ),
        "lot_id": event.lot_id,
        "price": _optional_decimal(event.price, name="execution.price"),
        "qty": event.qty,
        "fee": _optional_decimal(event.fee, name="execution.fee"),
        "realized_pnl": _optional_decimal(
            event.realized_pnl, name="execution.realized_pnl"
        ),
    }


def _trade_record(trade: ClosedTrade) -> dict[str, Any]:
    if not isinstance(trade, ClosedTrade):
        raise ValueError(f"平仓交易必须是 ClosedTrade：{trade!r}")
    return {
        "schema": TRADE_SCHEMA,
        "schema_version": RESULT_SCHEMA_VERSION,
        "lot_id": trade.lot_id,
        "instrument_key": trade.instrument_key,
        "direction": _direction_value(trade.direction, name="trade.direction"),
        "entry_time": format_utc_datetime(
            trade.entry_time, name="trade.entry_time"
        ),
        "entry_price": canonical_decimal(
            trade.entry_price, name="trade.entry_price"
        ),
        "exit_time": format_utc_datetime(trade.exit_time, name="trade.exit_time"),
        "exit_price": canonical_decimal(trade.exit_price, name="trade.exit_price"),
        "qty": trade.qty,
        "allocated_open_fee": canonical_decimal(
            trade.allocated_open_fee, name="trade.allocated_open_fee"
        ),
        "close_fee": canonical_decimal(trade.close_fee, name="trade.close_fee"),
        "realized_pnl": canonical_decimal(
            trade.realized_pnl, name="trade.realized_pnl"
        ),
        "outcome": _outcome_value(trade.outcome, name="trade.outcome"),
        "holding_sessions": trade.holding_sessions,
        "holding_calendar_days": trade.holding_calendar_days,
    }


def resolve_currency(
    instrument_key: str,
    metadata: InstrumentMetadata | None,
) -> tuple[str | None, str | None]:
    """按元数据优先、交易所 MIC 映射兜底解析币种；不可得时保留原因。"""
    if not isinstance(instrument_key, str):
        raise ValueError(f"instrument_key 必须是字符串：{instrument_key!r}")
    if metadata is not None and not isinstance(metadata, InstrumentMetadata):
        raise ValueError(f"metadata 必须是 InstrumentMetadata 或 None：{metadata!r}")
    if metadata is not None and metadata.currency is not None:
        if not isinstance(metadata.currency, str) or not metadata.currency.strip():
            raise ValueError(
                f"metadata.currency 必须是非空字符串：{metadata.currency!r}"
            )
        return metadata.currency.strip(), None
    exchange = parse_instrument_key(instrument_key)[1]
    currency = _EXCHANGE_CURRENCY.get(exchange)
    if currency is not None:
        return currency, None
    return (
        None,
        f"交易所 {exchange.value} 未配置币种映射且元数据未提供 currency",
    )


def _resolve_currency(context: RunContext) -> tuple[str | None, str | None]:
    return resolve_currency(context.instrument_key, context.metadata)


def _artifact_ref(schema: str, *, record_count: int | None = None) -> dict[str, Any]:
    ref: dict[str, Any] = {
        "schema": schema,
        "schema_version": RESULT_SCHEMA_VERSION,
    }
    if record_count is not None:
        ref["record_count"] = record_count
    return ref


def _strategy_parameters_payload(
    parameters: Mapping[str, int | Decimal],
) -> dict[str, int | str]:
    """按参数名稳定排序序列化生效参数：整数保持整数，十进制用规范字符串。"""
    if not isinstance(parameters, Mapping):
        raise ValueError(
            f"运行上下文策略参数必须是映射：{parameters!r}"
        )
    serialized: dict[str, int | str] = {}
    for name in sorted(parameters):
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"策略参数名必须是非空字符串：{name!r}")
        value = parameters[name]
        if isinstance(value, bool) or not isinstance(value, (int, Decimal)):
            raise ValueError(
                f"策略参数 {name} 必须是整数或 Decimal：{value!r}"
            )
        if isinstance(value, Decimal):
            serialized[name] = canonical_decimal(
                value, name=f"strategy.parameters.{name}"
            )
        else:
            serialized[name] = value
    return serialized


def _manifest_payload(
    context: RunContext,
    *,
    run_id: str,
    created_at: datetime,
    record_counts: Mapping[str, int],
) -> dict[str, Any]:
    spec = context.instrument_spec
    if spec.instrument_key != context.instrument_key:
        raise ValueError(
            f"运行上下文标的 {context.instrument_key!r} 与规格 "
            f"{spec.instrument_key!r} 不一致"
        )
    currency, currency_reason = _resolve_currency(context)
    validation = context.attribution_validation
    if validation is None:
        raise ValueError(
            "运行上下文缺少候选日线归属校验结果，禁止发布结果包"
        )
    if validation.checked_rows != len(context.bar_attribution):
        raise ValueError(
            "运行上下文校验行数与归属行数不一致："
            f"{validation.checked_rows} != {len(context.bar_attribution)}"
        )
    return {
        "schema": MANIFEST_SCHEMA,
        "schema_version": RESULT_SCHEMA_VERSION,
        "formula_version": FORMULA_VERSION,
        "run_id": run_id,
        "created_at": format_utc_datetime(created_at, name="created_at"),
        "engine": {"id": ENGINE_ID, "version": ENGINE_VERSION},
        "strategy": {
            "id": context.strategy_id,
            "version": context.strategy_version,
            "parameters": _strategy_parameters_payload(
                context.strategy_parameters
            ),
        },
        "instrument_key": context.instrument_key,
        "requested_date_range": {
            "start_date": context.start_date.isoformat(),
            "end_date": context.end_date.isoformat(),
            "timezone": RUN_TIMEZONE_NAME,
        },
        "actual_sessions": {
            "first_session": format_utc_datetime(
                context.first_session, name="first_session"
            ),
            "last_session": format_utc_datetime(
                context.last_session, name="last_session"
            ),
            "session_count": context.session_count,
        },
        "initial_capital": canonical_decimal(
            context.initial_capital, name="initial_capital"
        ),
        "lookback_bars": context.lookback_bars,
        "risk_free_rate_annual": canonical_decimal(
            context.risk_free_rate_annual, name="risk_free_rate_annual"
        ),
        "instrument_spec": {
            "instrument_key": spec.instrument_key,
            "price_tick": canonical_decimal(
                spec.price_tick, name="instrument_spec.price_tick"
            ),
            "min_trade_unit": spec.min_trade_unit,
            "slippage": canonical_decimal(
                spec.slippage, name="instrument_spec.slippage"
            ),
            "fee_per_unit": canonical_decimal(
                spec.fee_per_unit, name="instrument_spec.fee_per_unit"
            ),
            "sources": context.spec_sources.as_dict(),
        },
        "tradability": {
            "name": context.tradability_name,
            "version": context.tradability_version,
            "note": "显式全可交易 overlay：真实停牌、涨跌停、T+1 等规则未验证",
        },
        "risk_constants": {
            "per_trade_risk_ratio": canonical_decimal(
                PER_TRADE_RISK_RATIO, name="per_trade_risk_ratio"
            ),
            "monthly_risk_limit_ratio": canonical_decimal(
                MONTHLY_RISK_LIMIT_RATIO, name="monthly_risk_limit_ratio"
            ),
        },
        "market_data": {
            "schema_version": context.market_schema_version,
            "snapshot_id": context.data_snapshot_id,
            "snapshot_id_algorithm": "sha256",
            "snapshot_id_basis": (
                "校验规则版本、instrument_key、参考交易日历会话、适配后的日线 "
                "OHLCVA、有序 (instrument_key, ts, ingest_batch_id) 与批次证据摘要"
            ),
        },
        "currency": currency,
        "currency_unavailable_reason": currency_reason,
        "price_adjustment": {"mode": "none", "description": "无复权"},
        "validation": validation.to_payload(),
        "unexecuted_validations": {
            stage: {"status": "not_executed", "description": "未执行"}
            for stage in _UNEXECUTED_VALIDATION_STAGES
        },
        "artifacts": {
            MANIFEST_FILENAME: _artifact_ref(MANIFEST_SCHEMA),
            DAILY_FILENAME: _artifact_ref(
                DAILY_SCHEMA, record_count=record_counts[DAILY_FILENAME]
            ),
            POSITION_FILENAME: _artifact_ref(
                POSITION_SCHEMA, record_count=record_counts[POSITION_FILENAME]
            ),
            EXECUTION_FILENAME: _artifact_ref(
                EXECUTION_SCHEMA, record_count=record_counts[EXECUTION_FILENAME]
            ),
            TRADE_FILENAME: _artifact_ref(
                TRADE_SCHEMA, record_count=record_counts[TRADE_FILENAME]
            ),
            METRICS_FILENAME: _artifact_ref(METRICS_SCHEMA),
        },
    }


def _metrics_payload(
    trade_records: Sequence[Mapping[str, Any]],
    daily_records: Sequence[Mapping[str, Any]],
    *,
    instrument_key: str,
    risk_free_rate_annual: Decimal,
) -> dict[str, Any]:
    content = build_metrics_content(
        trades=trade_records,
        daily=daily_records,
        instrument_key=instrument_key,
        risk_free_rate_annual=risk_free_rate_annual,
    )
    return {
        "schema": METRICS_SCHEMA,
        "schema_version": RESULT_SCHEMA_VERSION,
        "formula_version": FORMULA_VERSION,
        **content,
    }


def _dump_json(payload: Mapping[str, Any]) -> str:
    return (
        json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            indent=2,
            allow_nan=False,
        )
        + "\n"
    )


def _dump_jsonl(records: Sequence[Mapping[str, Any]]) -> str:
    return "".join(
        json.dumps(
            record,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        + "\n"
        for record in records
    )


def build_result_package(
    result: RunResult,
    *,
    run_id: str | None = None,
    created_at: datetime | None = None,
) -> ResultPackage:
    """把一次已完成的内存运行组装成六个逻辑产物文件内容。

    只读：不修改 ``result``、不写文件系统、不访问行情库或数据库。``run_id`` 缺省
    生成随机 UUID；``created_at`` 缺省取当前 UTC 时间；测试可显式传入固定值以断言
    除身份/时间外内容完全确定。

    :raises ValueError: 结果类型非法、输入身份非法、快照与运行会话/初始资金不一致、
        逐日时间未严格递增、标记价非法或出现非有限十进制值
    """
    if not isinstance(result, RunResult):
        raise ValueError(f"result 必须是 RunResult：{result!r}")
    context = result.context
    if not isinstance(context, RunContext):
        raise ValueError(f"result.context 必须是 RunContext：{context!r}")

    if run_id is None:
        checked_run_id = uuid.uuid4().hex
    else:
        if not isinstance(run_id, str) or not run_id.strip():
            raise ValueError(f"run_id 必须是非空字符串：{run_id!r}")
        checked_run_id = run_id

    if created_at is None:
        checked_created_at = datetime.now(UTC)
    else:
        if (
            not isinstance(created_at, datetime)
            or created_at.tzinfo is None
            or created_at.utcoffset() is None
        ):
            raise ValueError(
                f"created_at 必须是带时区的 datetime：{created_at!r}"
            )
        checked_created_at = created_at.astimezone(UTC)

    report = build_daily_report(result.backtest_result)
    if report.session_count != context.session_count:
        raise ValueError(
            "逐日报告行数与运行会话数不一致："
            f"{report.session_count} != {context.session_count}"
        )
    for index, (row, session) in enumerate(
        zip(report.rows, context.sessions, strict=True)
    ):
        if row.as_of != session:
            raise ValueError(
                f"逐日报告第 {index} 行时间 {row.as_of!r} 与会话 {session!r} 不一致"
            )
    if report.rows[0].initial_capital != context.initial_capital:
        raise ValueError(
            "报告首行初始资金与运行上下文不一致："
            f"{report.rows[0].initial_capital!r} != {context.initial_capital!r}"
        )

    daily_records = tuple(_daily_record(row) for row in report.rows)
    position_records = tuple(
        _position_record(position)
        for row in report.rows
        for position in row.positions
    )
    execution_records = tuple(
        _execution_record(event) for event in result.execution_ledger
    )
    trade_records = tuple(_trade_record(trade) for trade in result.trades)

    record_counts = {
        DAILY_FILENAME: len(daily_records),
        POSITION_FILENAME: len(position_records),
        EXECUTION_FILENAME: len(execution_records),
        TRADE_FILENAME: len(trade_records),
    }
    manifest = _manifest_payload(
        context,
        run_id=checked_run_id,
        created_at=checked_created_at,
        record_counts=record_counts,
    )
    metrics = _metrics_payload(
        trade_records,
        daily_records,
        instrument_key=context.instrument_key,
        risk_free_rate_annual=context.risk_free_rate_annual,
    )
    files = {
        MANIFEST_FILENAME: _dump_json(manifest),
        DAILY_FILENAME: _dump_jsonl(daily_records),
        POSITION_FILENAME: _dump_jsonl(position_records),
        EXECUTION_FILENAME: _dump_jsonl(execution_records),
        TRADE_FILENAME: _dump_jsonl(trade_records),
        METRICS_FILENAME: _dump_json(metrics),
    }
    return ResultPackage(
        run_id=checked_run_id,
        created_at=checked_created_at,
        files=files,
    )
