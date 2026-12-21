"""v1 固定 bar 内事件顺序综合测试（issue #27）。

只通过公开 ``run_backtest`` 入口验收：在一个跨月综合场景中钉死每根 bar 的固定
处理顺序——当月第一根先做月初重置，随后应用上一 Action 的调止损，再用更新后的
止损检查并成交已有批次的开盘跳空止损，接着按顺序执行排队平仓（已被跳空止损结束
的批次报告 ``ended``），再按顺序逐笔开仓（后笔继承前笔结算后的资金与额度并依次
缩仓、跳过），所有开仓完成后才统一检查全部仍在场批次（含本根新成交批次）的盘中
保护性止损，最后在收盘更新存活批次有利极值并形成 Observation，仅在仍有下一根时
调用 Policy。每一步造成的现金、空头冻结抵押、已实现权益、月已实现亏损与月风险
占用都在下一步可见；完整执行记录按实际发生顺序列出开仓、平仓、止损触发、调止损、
缩仓后的实际成交数量、跳过、过期、已结束与整批拒绝及原因；同一输入重复运行结果
完全一致。
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from app.domain.backtest import BacktestResult, run_backtest
from app.domain.enums import Direction
from app.domain.environment import InstrumentSpec, Tradability
from app.domain.strategy import (
    Action,
    Bar,
    Close,
    Observation,
    Open,
    StopUpdate,
)
from tests.backtest_env import environment_for_bars
from tests.tradability import ScriptedTradability

KEY = "rb2410.XSGE"


def make_spec(**overrides: Any) -> InstrumentSpec:
    values: dict[str, Any] = {
        "instrument_key": KEY,
        "price_tick": Decimal("1"),
        "min_trade_unit": 1,
        "slippage": Decimal("0"),
        "fee_per_unit": Decimal("0"),
    }
    values.update(overrides)
    return InstrumentSpec(**values)


class ScriptedPolicy:
    """按调用序号返回预设 Action，并记录收到的 Observation。"""

    def __init__(self, actions: dict[int, Action] | None = None) -> None:
        self.actions = actions or {}
        self.observations: list[Observation] = []

    def __call__(self, observation: Observation) -> Action:
        index = len(self.observations)
        self.observations.append(observation)
        return self.actions.get(index, Action())


def build_scenario() -> tuple[list[Bar], ScriptedPolicy]:
    """构造跨月的六根 bar 综合场景与脚本 Policy。

    bar0 收盘决策在 bar1 开盘建立多头 1（止损 90）、多头 2（止损 96）与
    空头 3（止损 120）；bar1 收盘决策在 bar2 开盘部分平掉多头 2；bar2 收盘
    （交易所本地 1 月最后）发出调止损、排队平仓与三笔开仓；bar3 是交易所
    本地 2 月第一根，开盘跳空先按更新后的止损平掉多头 1、再平掉多头 2，
    排队平仓多头 2 报告已结束，空头 3 正常平仓并释放冻结抵押；bar3 收盘
    决策在 bar4 不可交易 bar 上过期；bar4 收盘决策因放宽多头止损被整批
    拒绝；bar5 为最后一根且不调用 Policy。
    """
    bars = [
        Bar(
            ts=datetime(2026, 1, 29, 1, 0, tzinfo=UTC),
            open=Decimal("100"),
            high=Decimal("100"),
            low=Decimal("100"),
            close=Decimal("100"),
            volume=Decimal("1000"),
            amount=Decimal("100000"),
        ),
        # 交易所本地（Asia/Shanghai）2026-01-30 09:00。
        Bar(
            ts=datetime(2026, 1, 30, 1, 0, tzinfo=UTC),
            open=Decimal("100"),
            high=Decimal("101"),
            low=Decimal("99"),
            close=Decimal("100"),
            volume=Decimal("1000"),
            amount=Decimal("100000"),
        ),
        # 交易所本地 2026-01-31 09:00，1 月最后一个决策时刻。
        Bar(
            ts=datetime(2026, 1, 31, 1, 0, tzinfo=UTC),
            open=Decimal("99"),
            high=Decimal("100"),
            low=Decimal("97"),
            close=Decimal("99"),
            volume=Decimal("1000"),
            amount=Decimal("100000"),
        ),
        # UTC 仍是 1 月 31 日，但交易所本地已是 2026-02-01 00:30。
        Bar(
            ts=datetime(2026, 1, 31, 16, 30, tzinfo=UTC),
            open=Decimal("95"),
            high=Decimal("97"),
            low=Decimal("88"),
            close=Decimal("92"),
            volume=Decimal("1000"),
            amount=Decimal("100000"),
        ),
        # 交易所本地 2026-02-01 09:00：显式不可买、不可卖。
        Bar(
            ts=datetime(2026, 2, 1, 1, 0, tzinfo=UTC),
            open=Decimal("95"),
            high=Decimal("96"),
            low=Decimal("89"),
            close=Decimal("92"),
            volume=Decimal("1000"),
            amount=Decimal("100000"),
        ),
        # 交易所本地 2026-02-01 10:00：最后一根，不再调用 Policy。
        Bar(
            ts=datetime(2026, 2, 1, 2, 0, tzinfo=UTC),
            open=Decimal("93"),
            high=Decimal("99"),
            low=Decimal("92"),
            close=Decimal("95"),
            volume=Decimal("1000"),
            amount=Decimal("100000"),
        ),
    ]
    policy = ScriptedPolicy(
        {
            0: Action(
                opens=[
                    Open(instrument_key=KEY, stop_price=Decimal("90")),
                    Open(instrument_key=KEY, stop_price=Decimal("96")),
                    Open(instrument_key=KEY, stop_price=Decimal("120")),
                ]
            ),
            1: Action(closes=[Close(lot_id=2, close_fraction=Decimal("0.5"))]),
            2: Action(
                stop_updates=[StopUpdate(lot_id=1, stop_price=Decimal("97"))],
                closes=[Close(lot_id=2), Close(lot_id=3)],
                opens=[
                    Open(instrument_key=KEY, stop_price=Decimal("85")),
                    Open(instrument_key=KEY, stop_price=Decimal("90")),
                    Open(instrument_key=KEY, stop_price=Decimal("94")),
                ],
            ),
            3: Action(
                closes=[Close(lot_id=4)],
                opens=[Open(instrument_key=KEY, stop_price=Decimal("90"))],
            ),
            4: Action(stop_updates=[StopUpdate(lot_id=4, stop_price=Decimal("80"))]),
        }
    )
    return bars, policy


def scenario_tradability(bars: list[Bar]) -> ScriptedTradability:
    return ScriptedTradability(by_time={bars[4].ts: (False, False)})


def run_scenario(
    bars: list[Bar],
    policy: ScriptedPolicy,
    *,
    tradability: Tradability | None = None,
) -> BacktestResult:
    backtest_environment = environment_for_bars(
        bars,
        instrument_specs=make_spec(),
        tradability=scenario_tradability(bars) if tradability is None else tradability,
    )
    return run_backtest(
        environment=backtest_environment,
        bars=bars,
        initial_capital=Decimal("100000"),
        lookback_bars=5,
        policy=policy,
    )


def test_comprehensive_event_order_across_month_reset_and_execution_records() -> None:
    """跨月综合场景按固定顺序结算并可逐步核对账户、批次与完整执行记录。"""
    bars, policy = build_scenario()

    result = run_scenario(bars, policy)
    observations = [*policy.observations, result.final_observation]

    # Policy 只在仍有下一根时被调用：6 根 bar 只收到前 5 根收盘的 Observation。
    assert len(policy.observations) == 5
    assert [observation.as_of for observation in policy.observations] == [
        bar.ts for bar in bars[:5]
    ]
    assert result.final_observation.as_of == bars[5].ts
    assert observations[0].positions == ()
    assert observations[0].account.month_start_equity == Decimal("100000")
    assert observations[0].account.monthly_limit == Decimal("6000")

    # bar1：多头 1 风险 10 -> 200 单位；多头 2 风险 4 -> 500 单位；
    # 空头 3 风险 20 -> 100 单位，冻结名义 10000 且卖券所得不进入可用资金。
    after_bar1 = observations[1]
    assert [
        (
            lot.lot_id,
            lot.direction,
            lot.entry_price,
            lot.remaining_qty,
            lot.initial_stop,
            lot.current_stop,
        )
        for lot in after_bar1.positions
    ] == [
        (1, Direction.LONG, Decimal("100"), 200, Decimal("90"), Decimal("90")),
        (2, Direction.LONG, Decimal("100"), 500, Decimal("96"), Decimal("96")),
        (3, Direction.SHORT, Decimal("100"), 100, Decimal("120"), Decimal("120")),
    ]
    assert after_bar1.account.realized_equity == Decimal("100000")
    assert after_bar1.account.available_funds == Decimal("20000")
    assert after_bar1.account.month_start_equity == Decimal("100000")
    assert after_bar1.account.monthly_limit == Decimal("6000")
    assert after_bar1.account.month_realized_loss == Decimal("0")
    assert after_bar1.account.month_reserved_risk == Decimal("6000")

    # bar2：多头 2 部分平仓 250 单位 @99，实现亏损 250；空头冻结抵押与批次不变。
    after_bar2 = observations[2]
    assert [(lot.lot_id, lot.remaining_qty) for lot in after_bar2.positions] == [
        (1, 200),
        (2, 250),
        (3, 100),
    ]
    assert after_bar2.account.realized_equity == Decimal("99750")
    assert after_bar2.account.available_funds == Decimal("44750")
    assert after_bar2.account.month_start_equity == Decimal("100000")
    assert after_bar2.account.monthly_limit == Decimal("6000")
    assert after_bar2.account.month_realized_loss == Decimal("250")
    assert after_bar2.account.month_reserved_risk == Decimal("5000")

    # bar3 是交易所本地 2 月第一根：先以重置前的已实现权益 99750 重设月基准，
    # 月限 6% = 5985，并把 1 月的 250 月亏损清零；随后才执行本根事件。
    after_bar3 = observations[3]
    assert [
        (
            lot.lot_id,
            lot.direction,
            lot.entry_time,
            lot.entry_price,
            lot.remaining_qty,
            lot.initial_stop,
            lot.current_stop,
            lot.favorable_extreme,
        )
        for lot in after_bar3.positions
    ] == [
        (
            4,
            Direction.LONG,
            bars[3].ts,
            Decimal("95"),
            196,
            Decimal("85"),
            Decimal("85"),
            Decimal("97"),
        ),
    ]
    # 调止损把多头 1 止损抬到 97 后，开盘 95 先跳空平掉多头 1（亏 1000）与
    # 多头 2（亏 1250），排队平仓多头 2 报告 ended，空头 3 正常平仓释放冻结
    # 抵押 10000 并实现盈利 500（不回补月亏损）。平仓释放资源后逐笔开仓：
    # 单笔预算 1960，月剩余额度 3735。多头 4 风险 10 -> 196 单位（占用 1960）；
    # 多头 5 受剩余额度 1775 封顶从预算 392 缩到 355 单位（占用 1775）；
    # 第三笔因剩余额度为 0 跳过；盘中最低 88 触发多头 5 止损（亏 1775），
    # 多头 4 存活且收盘有利极值为 97。
    assert after_bar3.account.initial_capital == Decimal("100000")
    assert after_bar3.account.realized_equity == Decimal("96225")
    assert after_bar3.account.available_funds == Decimal("77605")
    assert after_bar3.account.month_start_equity == Decimal("99750")
    assert after_bar3.account.monthly_limit == Decimal("5985")
    assert after_bar3.account.month_realized_loss == Decimal("4025")
    assert after_bar3.account.month_reserved_risk == Decimal("1960")

    # bar4 不可交易：排队平仓与开仓均在紧邻下一根过期，止损等待且账户/批次不变。
    after_bar4 = observations[4]
    assert after_bar4.positions == after_bar3.positions
    assert after_bar4.account == after_bar3.account

    # bar5 只报告上一根整批拒绝；止损未触发，收盘更新存活批次有利极值至 99。
    final = result.final_observation
    assert [
        (
            lot.lot_id,
            lot.remaining_qty,
            lot.initial_stop,
            lot.current_stop,
            lot.favorable_extreme,
        )
        for lot in final.positions
    ] == [(4, 196, Decimal("85"), Decimal("85"), Decimal("99"))]
    assert final.account == after_bar3.account

    # 完整执行记录严格按实际发生顺序排列，逐项带类别与原因。
    assert [
        (
            record.kind,
            record.reason,
            record.instrument_key,
            record.lot_id,
            record.price,
            record.qty,
            record.fee,
            record.realized_pnl,
        )
        for record in result.executions
    ] == [
        ("open", None, KEY, 1, Decimal("100"), 200, Decimal("0"), None),
        ("open", None, KEY, 2, Decimal("100"), 500, Decimal("0"), None),
        ("open", None, KEY, 3, Decimal("100"), 100, Decimal("0"), None),
        ("close", "策略部分平仓", KEY, 2, Decimal("99"), 250, Decimal("0"), Decimal("-250")),
        ("stop_update", "止损收紧", KEY, 1, Decimal("97"), None, None, None),
        (
            "stop_loss",
            "开盘跳空触发保护性止损",
            KEY,
            1,
            Decimal("95"),
            200,
            Decimal("0"),
            Decimal("-1000"),
        ),
        (
            "stop_loss",
            "开盘跳空触发保护性止损",
            KEY,
            2,
            Decimal("95"),
            250,
            Decimal("0"),
            Decimal("-1250"),
        ),
        ("ended", "批次已结束", KEY, 2, None, None, None, None),
        ("close", "策略全量平仓", KEY, 3, Decimal("95"), 100, Decimal("0"), Decimal("500")),
        ("open", None, KEY, 4, Decimal("95"), 196, Decimal("0"), None),
        ("open", None, KEY, 5, Decimal("95"), 355, Decimal("0"), None),
        ("skipped", "当月剩余风险额度不为正", KEY, None, None, None, None, None),
        (
            "stop_loss",
            "最低价触及保护性止损",
            KEY,
            5,
            Decimal("90"),
            355,
            Decimal("0"),
            Decimal("-1775"),
        ),
        ("expired", "下一根不可卖出，平仓意图过期", KEY, 4, None, None, None, None),
        ("expired", "下一根不可买入，开仓意图过期", KEY, None, None, None, None, None),
        ("rejected", "整批拒绝：多头调止损必须严格高于当前止损", KEY, 4, None, None, None, None),
    ]

    # 每根 bar 的 Observation.last_execution 只包含该根产生的记录。
    assert observations[1].last_execution == tuple(result.executions[0:3])
    assert observations[2].last_execution == tuple(result.executions[3:4])
    assert observations[3].last_execution == tuple(result.executions[4:13])
    assert observations[4].last_execution == tuple(result.executions[13:15])
    assert final.last_execution == tuple(result.executions[15:16])

    # 同一输入与同一 Policy 重复运行：Observation、成交与账户结果逐项一致。
    second_bars, second_policy = build_scenario()
    second = run_scenario(second_bars, second_policy)
    assert second.final_observation == result.final_observation
    assert second_policy.observations == policy.observations
    assert second.executions == result.executions
