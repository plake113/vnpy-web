"""V2 引擎完整执行事件账本测试（issue #39）。

只通过公开 ``run_backtest`` 入口验收：全运行账本按真实发生顺序覆盖成交与非成交
事件（``open`` / ``close`` / ``stop_loss`` / ``stop_update`` / ``skipped`` /
``expired`` / ``rejected`` / ``ended``）；每条带所属会话时间戳与运行内从 1 起
严格递增的唯一序号；延迟到下一根报告的整批拒绝挂在报告发生的会话；每根
``Observation.last_execution`` 与账本对应会话片段一致且无事件遗漏，最后一日事件
同样入账；相同输入重复运行结果确定。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from app.domain.backtest import BacktestResult, ExecutionEvent, run_backtest
from app.domain.environment import InstrumentSpec, Tradability
from app.domain.strategy import (
    Action,
    Bar,
    Close,
    ExecutionRecord,
    Observation,
    Open,
    StopUpdate,
)
from tests.backtest_env import environment_for_bars
from tests.tradability import ScriptedTradability

TZ = timezone(timedelta(hours=8))
BASE_TS = datetime(2026, 1, 5, 9, 0, tzinfo=TZ)
KEY = "rb2410.XSGE"


def make_spec(**overrides: Any) -> InstrumentSpec:
    values: dict[str, Any] = {
        "instrument_key": KEY,
        "price_tick": Decimal("1"),
        "min_trade_unit": 10,
        "slippage": Decimal("0"),
        "fee_per_unit": Decimal("0"),
    }
    values.update(overrides)
    return InstrumentSpec(**values)


def make_bar(index: int, **overrides: Any) -> Bar:
    values: dict[str, Any] = {
        "ts": BASE_TS + timedelta(minutes=index),
        "open": Decimal("100"),
        "high": Decimal("101"),
        "low": Decimal("99"),
        "close": Decimal("100"),
        "volume": Decimal("1000"),
        "amount": Decimal("100000"),
    }
    values.update(overrides)
    return Bar(**values)


class ScriptedPolicy:
    """按调用序号返回预设 Action，并记录收到的 Observation。"""

    def __init__(self, actions: dict[int, Action] | None = None) -> None:
        self.actions = actions or {}
        self.observations: list[Observation] = []

    def __call__(self, observation: Observation) -> Action:
        index = len(self.observations)
        self.observations.append(observation)
        return self.actions.get(index, Action())


def build_scenario() -> tuple[list[Bar], ScriptedPolicy, ScriptedTradability]:
    """构造覆盖全部执行事件类别的八根 bar 场景。

    bar1 开多批次 1；bar2 开盘跳空止损批次 1，随后排队平仓报告已结束，并在收盘
    决策开多批次 2；bar3 收盘决策调止损并发出两笔开仓（第二笔因月剩余额度不足
    缩为零跳过）；bar4 收盘决策发出非法放宽止损，bar5 被整批拒绝；bar5 收盘决策
    的平仓与开仓在不可交易的 bar6 过期；bar6 收盘决策的平仓在最后一日 bar7 成交。
    """
    bars = [
        make_bar(0),
        make_bar(1),
        # 开盘 90 低于批次 1 的止损 95，触发开盘跳空止损。
        make_bar(
            2,
            open=Decimal("90"),
            high=Decimal("100"),
            low=Decimal("88"),
            close=Decimal("100"),
        ),
        make_bar(3),
        make_bar(4, high=Decimal("102")),
        make_bar(5),
        # 显式不可买、不可卖：上一根排队平仓与开仓在本根过期。
        make_bar(6),
        # 最后一日：上一根决策的平仓在此成交。
        make_bar(7),
    ]
    policy = ScriptedPolicy(
        {
            0: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("95"))]),
            1: Action(closes=[Close(lot_id=1)]),
            2: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("90"))]),
            3: Action(
                stop_updates=[StopUpdate(lot_id=2, stop_price=Decimal("92"))],
                opens=[
                    Open(instrument_key=KEY, stop_price=Decimal("95")),
                    Open(instrument_key=KEY, stop_price=Decimal("95")),
                ],
            ),
            # 多头止损从 92 放宽到 80：整批非法，下一根只报告拒绝。
            4: Action(stop_updates=[StopUpdate(lot_id=2, stop_price=Decimal("80"))]),
            5: Action(
                closes=[Close(lot_id=2)],
                opens=[Open(instrument_key=KEY, stop_price=Decimal("90"))],
            ),
            6: Action(closes=[Close(lot_id=2)]),
        }
    )
    tradability = ScriptedTradability(by_time={bars[6].ts: (False, False)})
    return bars, policy, tradability


def run_scenario(
    bars: list[Bar],
    policy: ScriptedPolicy,
    tradability: Tradability,
) -> BacktestResult:
    return run_backtest(
        environment=environment_for_bars(
            bars,
            instrument_specs=make_spec(),
            tradability=tradability,
        ),
        bars=bars,
        initial_capital=Decimal("100000"),
        lookback_bars=5,
        policy=policy,
    )


def test_execution_ledger_covers_all_categories_in_actual_order() -> None:
    """账本按真实发生顺序覆盖全部成交与非成交类别，并携带会话时间戳与序号。"""
    bars, policy, tradability = build_scenario()

    result = run_scenario(bars, policy, tradability)
    ledger = result.execution_ledger

    assert all(isinstance(event, ExecutionEvent) for event in ledger)
    assert [event.seq for event in ledger] == list(range(1, len(ledger) + 1))
    assert len({event.seq for event in ledger}) == len(ledger)

    assert [
        (
            event.seq,
            event.session_ts,
            event.kind,
            event.reason,
            event.instrument_key,
            event.lot_id,
            event.price,
            event.qty,
            event.fee,
            event.realized_pnl,
        )
        for event in ledger
    ] == [
        (1, bars[1].ts, "open", None, KEY, 1, Decimal("100"), 400, Decimal("0"), None),
        (
            2,
            bars[2].ts,
            "stop_loss",
            "开盘跳空触发保护性止损",
            KEY,
            1,
            Decimal("90"),
            400,
            Decimal("0"),
            Decimal("-4000"),
        ),
        (3, bars[2].ts, "ended", "批次已结束", KEY, 1, None, None, None, None),
        (4, bars[3].ts, "open", None, KEY, 2, Decimal("100"), 190, Decimal("0"), None),
        (
            5,
            bars[4].ts,
            "stop_update",
            "止损收紧",
            KEY,
            2,
            Decimal("92"),
            None,
            None,
            None,
        ),
        (6, bars[4].ts, "open", None, KEY, 3, Decimal("100"), 90, Decimal("0"), None),
        (
            7,
            bars[4].ts,
            "skipped",
            "当月剩余风险额度不足一个最小交易单位",
            KEY,
            None,
            None,
            None,
            None,
            None,
        ),
        (
            8,
            bars[5].ts,
            "rejected",
            "整批拒绝：多头调止损必须严格高于当前止损",
            KEY,
            2,
            None,
            None,
            None,
            None,
        ),
        (
            9,
            bars[6].ts,
            "expired",
            "下一根不可卖出，平仓意图过期",
            KEY,
            2,
            None,
            None,
            None,
            None,
        ),
        (
            10,
            bars[6].ts,
            "expired",
            "下一根不可买入，开仓意图过期",
            KEY,
            None,
            None,
            None,
            None,
            None,
        ),
        (
            11,
            bars[7].ts,
            "close",
            "策略全量平仓",
            KEY,
            2,
            Decimal("100"),
            190,
            Decimal("0"),
            Decimal("0"),
        ),
    ]
    assert {event.kind for event in ledger} == {
        "open",
        "close",
        "stop_loss",
        "stop_update",
        "skipped",
        "expired",
        "rejected",
        "ended",
    }
    # 账本投影与既有 executions 访问方式保持一致。
    assert result.executions == tuple(event.record for event in ledger)
    assert all(isinstance(record, ExecutionRecord) for record in result.executions)
    assert [event.quantity for event in ledger] == [event.qty for event in ledger]


def test_last_execution_matches_ledger_session_segments_without_omission() -> None:
    """每根 last_execution 与账本对应会话片段一致，最后一日事件不遗漏。"""
    bars, policy, tradability = build_scenario()

    result = run_scenario(bars, policy, tradability)
    observations = [*policy.observations, result.final_observation]

    for bar, observation in zip(bars, observations, strict=True):
        session_events = tuple(
            event for event in result.execution_ledger if event.session_ts == bar.ts
        )
        expected = tuple(event.record for event in session_events)
        assert observation.as_of == bar.ts
        assert observation.last_execution == (expected if expected else None)

    # 最后一日（bar7）的平仓事件确实入账并出现在最终 Observation。
    final_events = [
        event
        for event in result.execution_ledger
        if event.session_ts == bars[7].ts
    ]
    assert [(event.kind, event.lot_id) for event in final_events] == [("close", 2)]
    assert result.final_observation.last_execution == tuple(
        event.record for event in final_events
    )
    assert len(result.execution_ledger) == 11


def test_delayed_rejection_is_stamped_on_reporting_session() -> None:
    """上一根动作的整批拒绝挂在报告发生的会话，而不是产出动作的会话。"""
    bars, policy, tradability = build_scenario()

    result = run_scenario(bars, policy, tradability)
    rejected = [event for event in result.execution_ledger if event.kind == "rejected"]

    assert len(rejected) == 1
    event = rejected[0]
    # 决策发生在 bar4 收盘，报告发生在 bar5。
    assert event.session_ts == bars[5].ts
    assert event.session_ts != bars[4].ts
    assert event.seq == 8
    # bar4 的 Observation 报告本根事件（调止损、开仓、跳过），尚无拒绝。
    assert [record.kind for record in policy.observations[4].last_execution or ()] == [
        "stop_update",
        "open",
        "skipped",
    ]
    assert policy.observations[5].last_execution == (event.record,)


def test_execution_ledger_is_deterministic_across_runs() -> None:
    """相同输入重复运行产生完全一致的账本与序号。"""
    first_bars, first_policy, first_tradability = build_scenario()
    first = run_scenario(first_bars, first_policy, first_tradability)

    second_bars, second_policy, second_tradability = build_scenario()
    second = run_scenario(second_bars, second_policy, second_tradability)

    assert second.execution_ledger == first.execution_ledger
    assert second.executions == first.executions
    assert second.final_observation == first.final_observation
