"""v1 月已实现亏损毛额与盈利不回补测试（issue #20）。

只通过公开 ``run_backtest`` 入口验收：每次平仓（全平、部分平仓或保护性止损触发）
结算为净亏损时，其绝对值计入 ``month_realized_loss``，包含实际滑点、结转的开仓
费用与本次平仓费用；净盈利的平仓不减少已累计的月亏损，也不回补额度；已实现权益
仍按盈亏净额累计；本票只覆盖月内累计，不涉及月界清零（由重置票验收）。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from app.domain.backtest import BacktestResult, run_backtest
from app.domain.environment import AlwaysTradable, InstrumentSpec, Tradability
from app.domain.strategy import (
    Action,
    Bar,
    Close,
    Observation,
    Open,
    StopUpdate,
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


def make_bar(index: int = 0, **overrides: Any) -> Bar:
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


def test_losing_close_records_gross_loss_including_slippage_and_fees() -> None:
    """全平净亏损计入毛额，含实际滑点、结转开仓费用与本次平仓费用。"""
    bars = [
        make_bar(0),
        make_bar(1),
        make_bar(2, open=Decimal("95"), high=Decimal("96"), low=Decimal("94"),
                 close=Decimal("95")),
    ]
    spec = make_spec(slippage=Decimal("1"), fee_per_unit=Decimal("1"))
    policy = ScriptedPolicy(
        {
            0: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("90"))]),
            1: Action(closes=[Close(lot_id=1)]),
        }
    )

    result = run(bars, spec=spec, policy=policy)

    # 手算：开仓于 open=100，滑点后入场 101；止损 90 风险 11，
    # 预算 100000*2%=2000 -> 数量 floor(2000/11)=181，开仓费 181。
    # 平仓 open=95，滑点后 94；价差 (94-101)*181=-1267，
    # 结转开仓费 181 + 平仓费 181 -> 净亏 1629。
    records = result.executions
    assert [record.kind for record in records] == ["open", "close"]
    assert records[0].qty == 181
    assert records[0].price == Decimal("101")
    assert records[0].fee == Decimal("181")
    assert records[1].price == Decimal("94")
    assert records[1].qty == 181
    assert records[1].fee == Decimal("181")
    assert records[1].realized_pnl == Decimal("-1629")

    after_open = policy.observations[1]
    assert after_open.account.month_realized_loss == Decimal("0")
    assert after_open.account.realized_equity == Decimal("100000")
    assert after_open.account.available_funds == Decimal("81538")

    final_account = result.final_observation.account
    assert final_account.month_realized_loss == Decimal("1629")
    assert final_account.realized_equity == Decimal("98371")
    assert final_account.available_funds == Decimal("98371")


def test_profitable_closes_do_not_offset_month_loss() -> None:
    """先亏后盈再亏：月亏损毛额只累计亏损，盈利不回补；权益仍按净额累计。"""
    bars = [
        make_bar(0),
        make_bar(1),
        make_bar(2, open=Decimal("95"), high=Decimal("101"), low=Decimal("94"),
                 close=Decimal("100")),
        make_bar(3),
        make_bar(4, open=Decimal("110"), high=Decimal("111"), low=Decimal("99"),
                 close=Decimal("100")),
        make_bar(5),
        make_bar(6, open=Decimal("95"), high=Decimal("96"), low=Decimal("94"),
                 close=Decimal("95")),
    ]
    policy = ScriptedPolicy(
        {
            0: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("90"))]),
            1: Action(closes=[Close(lot_id=1)]),
            2: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("90"))]),
            3: Action(closes=[Close(lot_id=2)]),
            4: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("90"))]),
            5: Action(closes=[Close(lot_id=3)]),
        }
    )

    result = run(bars, policy=policy)

    # 手算：三笔均于 open=100 入场、止损 90，初始风险 10。
    # 第 1 笔权益 100000 -> 预算 2000 -> 数量 200，95 平仓 -> -1000，
    #   月亏损 1000，已实现权益 99000。
    # 第 2 笔预算 1980 -> 数量 198，110 平仓 -> +1980，
    #   月亏损仍 1000，已实现权益 100980。
    # 第 3 笔预算 2019.6 -> 数量 201，95 平仓 -> -1005，
    #   月亏损 1000+1005=2005，已实现权益 99975。
    closes = [record for record in result.executions if record.kind == "close"]
    assert [(record.qty, record.realized_pnl) for record in closes] == [
        (200, Decimal("-1000")),
        (198, Decimal("1980")),
        (201, Decimal("-1005")),
    ]
    assert policy.observations[2].account.month_realized_loss == Decimal("1000")
    assert policy.observations[2].account.realized_equity == Decimal("99000")
    assert policy.observations[4].account.month_realized_loss == Decimal("1000")
    assert policy.observations[4].account.realized_equity == Decimal("100980")
    assert policy.observations[5].account.month_realized_loss == Decimal("1000")
    assert policy.observations[5].account.realized_equity == Decimal("100980")

    final_account = result.final_observation.account
    assert final_account.month_realized_loss == Decimal("2005")
    assert final_account.realized_equity == Decimal("99975")


def test_partial_close_and_stop_loss_losses_accumulate_across_directions() -> None:
    """部分平仓亏损逐笔计入，后续止损亏损继续累计；空头部分盈利不回补。"""
    bars = [
        make_bar(0),
        make_bar(1),
        make_bar(2, open=Decimal("95"), high=Decimal("96"), low=Decimal("94"),
                 close=Decimal("95")),
        make_bar(3, open=Decimal("100"), high=Decimal("101"), low=Decimal("85"),
                 close=Decimal("100")),
        make_bar(4),
        make_bar(5, open=Decimal("90"), high=Decimal("91"), low=Decimal("89"),
                 close=Decimal("90")),
        make_bar(6, open=Decimal("100"), high=Decimal("115"), low=Decimal("99"),
                 close=Decimal("100")),
    ]
    policy = ScriptedPolicy(
        {
            0: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("90"))]),
            1: Action(closes=[Close(lot_id=1, close_fraction=Decimal("0.5"))]),
            3: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("110"))]),
            4: Action(closes=[Close(lot_id=2, close_fraction=Decimal("0.5"))]),
        }
    )

    result = run(bars, policy=policy)

    # 手算：多头 200 单位于 100 入场、止损 90，bar2 开盘 95 部分平 100 -> -500。
    # 剩余 100 在 bar3 最低 85 触及止损 90 -> -1000；累计月亏损 1500，
    # 已实现权益 98500。策略于 bar3 收盘发空头（止损 110，风险 10），
    # 预算 1970 -> 数量 197，bar4 于 100 成交。
    # bar5 开盘 90 部分平 98 -> 盈利 +980，月亏损仍 1500，权益 99480。
    # 剩余 99 在 bar6 最高 115 触及止损 110 -> -990，月亏损 2490，权益 98490。
    kinds = [record.kind for record in result.executions]
    assert kinds == ["open", "close", "stop_loss", "open", "close", "stop_loss"]
    assert result.executions[1].realized_pnl == Decimal("-500")
    assert result.executions[2].realized_pnl == Decimal("-1000")
    assert result.executions[4].realized_pnl == Decimal("980")
    assert result.executions[5].realized_pnl == Decimal("-990")

    after_long_stop = policy.observations[3].account
    assert after_long_stop.month_realized_loss == Decimal("1500")
    assert after_long_stop.realized_equity == Decimal("98500")

    after_short_partial = policy.observations[5].account
    assert after_short_partial.month_realized_loss == Decimal("1500")
    assert after_short_partial.realized_equity == Decimal("99480")

    final_account = result.final_observation.account
    assert final_account.month_realized_loss == Decimal("2490")
    assert final_account.realized_equity == Decimal("98490")


def test_partial_close_loss_includes_allocated_open_fee_and_close_fee() -> None:
    """部分平仓净亏损按比例结转开仓费并计入平仓费，清尾后累计正确。"""
    bars = [
        make_bar(0),
        make_bar(1),
        make_bar(2, open=Decimal("98"), high=Decimal("99"), low=Decimal("97"),
                 close=Decimal("98")),
        make_bar(3, open=Decimal("97"), high=Decimal("98"), low=Decimal("96"),
                 close=Decimal("97")),
    ]
    spec = make_spec(fee_per_unit=Decimal("2"))
    policy = ScriptedPolicy(
        {
            0: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("90"))]),
            1: Action(closes=[Close(lot_id=1, close_fraction=Decimal("0.5"))]),
            2: Action(closes=[Close(lot_id=1)]),
        }
    )

    result = run(bars, spec=spec, policy=policy)

    # 手算：入场 100，风险 10，预算 2000 -> 数量 200，开仓费 400。
    # 首次平 100：价差 -200，结转开仓费 200，平仓费 200 -> 净亏 -600。
    # 清尾 100：价差 -300，结转剩余开仓费 200，平仓费 200 -> 净亏 -700。
    # 开仓费用 400 只进入已实现盈亏一次，月亏损毛额 600+700=1300。
    closes = [record for record in result.executions if record.kind == "close"]
    assert [(record.qty, record.fee, record.realized_pnl) for record in closes] == [
        (100, Decimal("200"), Decimal("-600")),
        (100, Decimal("200"), Decimal("-700")),
    ]

    final_account = result.final_observation.account
    assert final_account.month_realized_loss == Decimal("1300")
    assert final_account.realized_equity == Decimal("98700")
    assert final_account.available_funds == Decimal("98700")


def test_profitable_stop_loss_after_loss_does_not_reduce_loss() -> None:
    """锁定利润的保护性止损不减少月亏损毛额。"""
    bars = [
        make_bar(0),
        make_bar(1),
        make_bar(2, open=Decimal("95"), high=Decimal("96"), low=Decimal("94"),
                 close=Decimal("95")),
        make_bar(3, open=Decimal("100"), high=Decimal("101"), low=Decimal("99"),
                 close=Decimal("100")),
        make_bar(4, open=Decimal("102"), high=Decimal("112"), low=Decimal("99"),
                 close=Decimal("110")),
    ]
    policy = ScriptedPolicy(
        {
            0: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("90"))]),
            1: Action(closes=[Close(lot_id=1)]),
            # 第二笔开仓后于下一根收盘调高止损到 104，下一根开盘 102 低于止损，
            # 按开盘跳空保护性止损成交并锁定利润。
            2: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("90"))]),
            3: Action(stop_updates=[StopUpdate(lot_id=2, stop_price=Decimal("104"))]),
        }
    )

    result = run(bars, policy=policy)

    # 第一笔：200 单位 100->95 亏 -1000，月亏损 1000。
    # 第二笔权益 99000 -> 预算 1980 -> 数量 198，止损上调到 104 后
    # 下一根开盘 102 触发跳空止损，价差 (102-100)*198=+396，
    # 盈利不回补月亏损，月亏损仍为 1000，权益 99396。
    assert result.executions[1].realized_pnl == Decimal("-1000")
    stop = result.executions[4]
    assert stop.kind == "stop_loss"
    assert stop.price == Decimal("102")
    assert stop.reason == "开盘跳空触发保护性止损"
    assert stop.realized_pnl == Decimal("396")
    final_account = result.final_observation.account
    assert final_account.month_realized_loss == Decimal("1000")
    assert final_account.realized_equity == Decimal("99396")
