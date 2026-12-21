"""v1 同根多笔开仓的资金与月额度顺序竞争测试（issue #25）。

只通过公开 ``run_backtest`` 入口验收：同一 Action 的 ``opens`` 按列表顺序逐笔定量，
后一笔使用此前同根成交更新后的可用资金、空头冻结抵押与月风险占用，而不是按批开始
快照分别定仓；前面的开仓使后面的可开数量缩小或跳过，跳过该笔后后续意图仍按当前
账户状态判断，已成交的前项不回滚或改量；每笔成交按发生顺序记录实际价格、数量、
费用与风险占用，``last_execution`` 保持 ``opens`` 顺序，成功批次按创建顺序获得新
``lot_id`` 并可独立退出。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from app.domain.backtest import BacktestResult, run_backtest
from app.domain.enums import Direction
from app.domain.environment import AlwaysTradable, InstrumentSpec, Tradability
from app.domain.strategy import (
    Action,
    Bar,
    Close,
    Observation,
    Open,
)
from tests.backtest_env import environment_for_bars

TZ = timezone(timedelta(hours=8))
BASE_TS = datetime(2026, 1, 5, 9, 0, tzinfo=TZ)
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


def run(
    bars: list[Bar],
    *,
    spec: InstrumentSpec | None = None,
    capital: Decimal = Decimal("100000"),
    lookback_bars: int = 5,
    policy: Any = None,
    tradability: Tradability | None = None,
) -> BacktestResult:
    backtest_environment = environment_for_bars(
        bars,
        instrument_specs=make_spec() if spec is None else spec,
        tradability=AlwaysTradable() if tradability is None else tradability,
    )
    return run_backtest(
        environment=backtest_environment,
        bars=bars,
        initial_capital=capital,
        lookback_bars=lookback_bars,
        policy=ScriptedPolicy() if policy is None else policy,
    )


def test_short_frozen_margin_shrinks_then_blocks_later_same_bar_opens() -> None:
    """空头开仓冻结抵押立即减少可用资金，同根后续开仓依次缩仓与跳过。"""
    bars = [
        make_bar(0, close=Decimal("100")),
        make_bar(
            1,
            open=Decimal("100"),
            high=Decimal("102"),
            low=Decimal("99"),
            close=Decimal("100"),
        ),
    ]
    action = Action(
        opens=[
            Open(instrument_key=KEY, stop_price=Decimal("103")),
            Open(instrument_key=KEY, stop_price=Decimal("103")),
            Open(instrument_key=KEY, stop_price=Decimal("97")),
        ]
    )

    result = run(
        bars,
        capital=Decimal("1000"),
        policy=ScriptedPolicy({0: action}),
    )

    # 单笔预算 2% × 1000 = 20，每单位风险 3：预算上限 6 单位，
    # 月限额 60 / 3 = 20 单位，初始可用资金 1000 / 100 = 10 单位。
    # 第一笔空头开 6 单位冻结 600，可用剩 400、风险占用 18；
    # 第二笔预算仍为 6，但可用资金只够 4 单位，风险占用增到 30；
    # 第三笔可用资金 0，即使月剩余额度 30 仍为正也因资金不足跳过。
    final = result.final_observation
    assert [(lot.lot_id, lot.direction, lot.remaining_qty) for lot in final.positions] == [
        (1, Direction.SHORT, 6),
        (2, Direction.SHORT, 4),
    ]
    assert [lot.entry_price for lot in final.positions] == [Decimal("100"), Decimal("100")]
    assert [lot.initial_stop for lot in final.positions] == [Decimal("103"), Decimal("103")]
    assert final.account.available_funds == Decimal("0")
    assert final.account.month_reserved_risk == Decimal("30")
    assert final.account.monthly_limit == Decimal("60")
    assert final.last_execution is not None
    assert [
        (record.kind, record.lot_id, record.qty, record.reason)
        for record in final.last_execution
    ] == [
        ("open", 1, 6, None),
        ("open", 2, 4, None),
        ("skipped", None, None, "可用资金不足一个最小交易单位"),
    ]
    # 第一笔成交数量保持 6，不因第二笔缩量或第三笔跳过被回滚改量。
    assert final.last_execution[0].qty == 6


def test_remaining_monthly_quota_shrinks_then_blocks_later_same_bar_opens() -> None:
    """同一 Action 内前一笔开仓占用月额度，后一笔缩仓，额度用尽后再跳过。"""
    bars = [
        make_bar(0, close=Decimal("100")),
        make_bar(
            1,
            open=Decimal("100"),
            high=Decimal("600"),
            low=Decimal("99"),
            close=Decimal("600"),
        ),
        make_bar(
            2,
            open=Decimal("600"),
            high=Decimal("600"),
            low=Decimal("600"),
            close=Decimal("600"),
        ),
        make_bar(
            3,
            open=Decimal("600"),
            high=Decimal("601"),
            low=Decimal("599"),
            close=Decimal("600"),
        ),
    ]
    policy = ScriptedPolicy(
        {
            0: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("90"))]),
            1: Action(closes=[Close(lot_id=1)]),
            2: Action(
                opens=[
                    Open(instrument_key=KEY, stop_price=Decimal("576")),
                    Open(instrument_key=KEY, stop_price=Decimal("576")),
                    Open(instrument_key=KEY, stop_price=Decimal("576")),
                ]
            ),
        }
    )

    result = run(bars, policy=policy)

    # bar1 开多 200 单位，bar2 开盘 600 全平，已实现权益翻倍到 200000，
    # 但月限额仍固定为月初 6000；bar3 单笔预算 = 2% × 200000 = 4000，
    # 每单位风险 = 600 − 576 = 24。
    # 第一笔：预算上限 166 单位（风险 3984），月剩余额度 6000 / 24 = 250；
    # 第二笔：剩余额度 2016 / 24 = 84 单位，缩仓后占用总额达到 6000；
    # 第三笔：剩余额度为 0，跳过并报告原因。
    observations = [*policy.observations, result.final_observation]
    assert observations[2].account.realized_equity == Decimal("200000")
    assert observations[2].account.monthly_limit == Decimal("6000")

    final = result.final_observation
    assert [(lot.lot_id, lot.remaining_qty, lot.initial_stop) for lot in final.positions] == [
        (2, 166, Decimal("576")),
        (3, 84, Decimal("576")),
    ]
    assert final.account.realized_equity == Decimal("200000")
    assert final.account.available_funds == Decimal("50000")
    assert final.account.month_reserved_risk == Decimal("6000")
    assert final.account.monthly_limit == Decimal("6000")
    assert final.last_execution is not None
    assert [
        (record.kind, record.lot_id, record.qty, record.reason)
        for record in final.last_execution
    ] == [
        ("open", 2, 166, None),
        ("open", 3, 84, None),
        ("skipped", None, None, "当月剩余风险额度不为正"),
    ]
    # 第一笔实际数量为 166，不随第二笔缩仓而改动。
    assert final.last_execution[0].qty == 166


def test_skipped_open_in_middle_does_not_block_later_same_bar_intent() -> None:
    """中间开仓因开盘穿过止损跳过，后续开仓仍按当前状态继续并成交。"""
    bars = [
        make_bar(0, close=Decimal("100")),
        make_bar(
            1,
            open=Decimal("95"),
            high=Decimal("96"),
            low=Decimal("94"),
            close=Decimal("95"),
        ),
    ]
    action = Action(
        opens=[
            Open(instrument_key=KEY, stop_price=Decimal("90")),
            Open(instrument_key=KEY, stop_price=Decimal("96")),
            Open(instrument_key=KEY, stop_price=Decimal("90")),
        ]
    )

    result = run(bars, policy=ScriptedPolicy({0: action}))

    # 第一笔在开盘 95 按止损 90 成交 400 单位；第二笔止损 96 在开盘 95 已被
    # 穿过而跳过且不改变账户；第三笔仍按剩余资金与额度正常成交，得到新批次 ID 2。
    final = result.final_observation
    assert [(lot.lot_id, lot.remaining_qty, lot.entry_price) for lot in final.positions] == [
        (1, 400, Decimal("95")),
        (2, 400, Decimal("95")),
    ]
    assert [lot.current_stop for lot in final.positions] == [Decimal("90"), Decimal("90")]
    assert final.account.available_funds == Decimal("24000")
    assert final.account.month_reserved_risk == Decimal("4000")
    assert final.last_execution is not None
    assert [
        (record.kind, record.lot_id, record.qty, record.reason)
        for record in final.last_execution
    ] == [
        ("open", 1, 400, None),
        ("skipped", None, None, "开盘已穿过初始止损"),
        ("open", 2, 400, None),
    ]


def test_same_bar_opens_settle_fees_and_slippage_in_order_and_exit_independently() -> None:
    """逐笔按实际入场价与费用结算；已成交前项不变，各批次可按 ID 独立平仓。"""
    bars = [
        make_bar(0, close=Decimal("100")),
        make_bar(
            1,
            open=Decimal("100"),
            high=Decimal("102"),
            low=Decimal("99"),
            close=Decimal("100"),
        ),
        make_bar(
            2,
            open=Decimal("102"),
            high=Decimal("103"),
            low=Decimal("101"),
            close=Decimal("102"),
        ),
        make_bar(
            3,
            open=Decimal("102"),
            high=Decimal("103"),
            low=Decimal("101"),
            close=Decimal("102"),
        ),
    ]
    spec = make_spec(slippage=Decimal("1"), fee_per_unit=Decimal("2"))
    policy = ScriptedPolicy(
        {
            0: Action(
                opens=[
                    Open(instrument_key=KEY, stop_price=Decimal("98")),
                    Open(instrument_key=KEY, stop_price=Decimal("98")),
                    Open(instrument_key=KEY, stop_price=Decimal("98")),
                ]
            ),
            1: Action(closes=[Close(lot_id=1)]),
            2: Action(closes=[Close(lot_id=2)]),
        }
    )

    result = run(
        bars,
        spec=spec,
        capital=Decimal("1000"),
        policy=policy,
    )

    # bar1 多头入场价 100 + 1 = 101，风险 101 − 98 = 3，单笔预算 20 -> 上限 6 单位；
    # 第一笔成交 6 单位，费用 12，可用 1000 − 6 × 101 − 12 = 382；
    # 第二笔同一入场价与风险，预算仍为 6 单位，但可用资金只够 3 单位，费用 6；
    # 第三笔可用资金 73 不足一个单位（入场价 + 费用 = 103），跳过。
    observations = [*policy.observations, result.final_observation]
    assert observations[1].last_execution is not None
    assert [
        (record.kind, record.lot_id, record.price, record.qty, record.fee, record.reason)
        for record in observations[1].last_execution
    ] == [
        ("open", 1, Decimal("101"), 6, Decimal("12"), None),
        ("open", 2, Decimal("101"), 3, Decimal("6"), None),
        ("skipped", None, None, None, None, "可用资金不足一个最小交易单位"),
    ]
    # 两个批次独立存在于观测中；随后分别按 ID 平掉 1 与 2。
    assert [(lot.lot_id, lot.remaining_qty) for lot in observations[1].positions] == [
        (1, 6),
        (2, 3),
    ]
    assert [lot.lot_id for lot in observations[2].positions] == [2]
    assert result.final_observation.positions == ()

    assert [
        (r.kind, r.lot_id, r.price, r.qty, r.fee, r.realized_pnl)
        for r in result.executions
    ] == [
        ("open", 1, Decimal("101"), 6, Decimal("12"), None),
        ("open", 2, Decimal("101"), 3, Decimal("6"), None),
        ("skipped", None, None, None, None, None),
        ("close", 1, Decimal("101"), 6, Decimal("12"), Decimal("-24")),
        ("close", 2, Decimal("101"), 3, Decimal("6"), Decimal("-12")),
    ]
    final = result.final_observation
    assert final.account.realized_equity == Decimal("964")
    assert final.account.available_funds == Decimal("964")
    assert final.account.month_realized_loss == Decimal("36")
    assert final.account.month_reserved_risk == Decimal("0")
