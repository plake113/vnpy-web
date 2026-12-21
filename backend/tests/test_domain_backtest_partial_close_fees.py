"""v1 部分平仓的费用结转与已实现权益测试（issue #17）。

只通过公开 ``run_backtest`` 入口验收：开仓费用按已平数量占初始数量的比例结转，
未平数量继续携带剩余未结转成本，反复部分平仓与最后清尾（含止损退出）后全部开仓
费用恰好进入已实现盈亏一次；每笔部分平仓净盈亏为方向价差减本次结转开仓费用与
平仓费用；多头收到扣费净价款，空头释放所平数量对应的冻结抵押并结算价差，剩余
数量继续保留应有的冻结抵押与风险占用；部分平仓不改变入场价、初始止损与有利
极值，后续预算与退出核算使用最新已实现权益与剩余数量。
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


def standard_bar(index: int, **overrides: Any) -> Bar:
    values: dict[str, Any] = {
        "open": Decimal("100"),
        "high": Decimal("101"),
        "low": Decimal("99"),
        "close": Decimal("100"),
    }
    values.update(overrides)
    return make_bar(index, **values)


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


def test_long_repeated_partial_closes_allocate_open_fee_exactly_once() -> None:
    bars = [
        standard_bar(0),
        standard_bar(1),
        make_bar(2, open=Decimal("105"), high=Decimal("106"), low=Decimal("104"),
                 close=Decimal("105")),
        make_bar(3, open=Decimal("110"), high=Decimal("111"), low=Decimal("109"),
                 close=Decimal("110")),
        make_bar(4, open=Decimal("108"), high=Decimal("109"), low=Decimal("107"),
                 close=Decimal("108")),
    ]
    spec = make_spec(fee_per_unit=Decimal("1"))
    policy = ScriptedPolicy(
        {
            0: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("90"))]),
            1: Action(closes=[Close(lot_id=1, close_fraction=Decimal("0.33"))]),
            2: Action(closes=[Close(lot_id=1, close_fraction=Decimal("0.5"))]),
            3: Action(closes=[Close(lot_id=1)]),
        }
    )

    result = run(bars, spec=spec, policy=policy)

    # 手算：入场 100，止损 90，风险 10；预算 2000/10 -> 200 单位，开仓费用 200。
    # 首次 0.33 平 66，结转费用 200*66/200=66，价差 5*66=330，平仓费 66 -> 净 198。
    # 剩余 134；再平 0.5 得 67，结转 67，价差 10*67=670，平仓费 67 -> 净 536。
    # 剩余 67；全平结转剩余 67，价差 8*67=536，平仓费 67 -> 净 402。
    # 三次累计结转开仓费用 66+67+67=200，恰好等于开仓费用一次。
    assert [record.kind for record in result.executions] == [
        "open",
        "close",
        "close",
        "close",
    ]
    assert [record.qty for record in result.executions[1:]] == [66, 67, 67]
    assert [record.fee for record in result.executions[1:]] == [
        Decimal("66"),
        Decimal("67"),
        Decimal("67"),
    ]
    assert [record.realized_pnl for record in result.executions[1:]] == [
        Decimal("198"),
        Decimal("536"),
        Decimal("402"),
    ]
    assert [record.reason for record in result.executions[1:]] == [
        "策略部分平仓",
        "策略部分平仓",
        "策略全量平仓",
    ]

    # 每笔平仓结果都在下一次决策快照中可见。
    after_open = policy.observations[1]
    assert after_open.account.realized_equity == Decimal("100000")
    assert after_open.account.available_funds == Decimal("79800")
    assert after_open.account.month_reserved_risk == Decimal("2000")
    assert after_open.positions[0].remaining_qty == 200

    after_first_partial = policy.observations[2]
    assert after_first_partial.account.realized_equity == Decimal("100198")
    assert after_first_partial.account.available_funds == Decimal("86664")
    assert after_first_partial.account.month_reserved_risk == Decimal("1340")
    first_lot = after_first_partial.positions[0]
    assert first_lot.lot_id == 1
    assert first_lot.entry_price == Decimal("100")
    assert first_lot.initial_stop == Decimal("90")
    assert first_lot.current_stop == Decimal("90")
    assert first_lot.favorable_extreme == Decimal("106")
    assert first_lot.remaining_qty == 134

    after_second_partial = policy.observations[3]
    assert after_second_partial.account.realized_equity == Decimal("100734")
    assert after_second_partial.account.available_funds == Decimal("93967")
    assert after_second_partial.account.month_reserved_risk == Decimal("670")
    second_lot = after_second_partial.positions[0]
    assert second_lot.entry_price == Decimal("100")
    assert second_lot.initial_stop == Decimal("90")
    assert second_lot.favorable_extreme == Decimal("111")
    assert second_lot.remaining_qty == 67

    final = result.final_observation
    assert final.positions == ()
    assert final.account.realized_equity == Decimal("101136")
    assert final.account.available_funds == Decimal("101136")
    assert final.account.month_reserved_risk == Decimal("0")
    assert final.last_execution is not None
    assert final.last_execution[0].qty == 67
    assert final.last_execution[0].realized_pnl == Decimal("402")


def test_partial_close_then_stop_loss_settles_remaining_open_fee_once() -> None:
    bars = [
        standard_bar(0),
        standard_bar(1),
        make_bar(2, open=Decimal("105"), high=Decimal("106"), low=Decimal("104"),
                 close=Decimal("105")),
        make_bar(3, open=Decimal("95"), high=Decimal("96"), low=Decimal("88"),
                 close=Decimal("90")),
    ]
    spec = make_spec(fee_per_unit=Decimal("1"))
    policy = ScriptedPolicy(
        {
            0: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("90"))]),
            1: Action(closes=[Close(lot_id=1, close_fraction=Decimal("0.5"))]),
        }
    )

    result = run(bars, spec=spec, policy=policy)

    # 开仓 200 单位、开仓费用 200；部分平 100 单位结转 100，
    # 净盈亏 = (105-100)*100 - 100 - 100 = 300，剩余 100 携带 100 未结转成本。
    # 下一根盘中触及 90 止损：价差 (90-100)*100 = -1000，
    # 结转剩余开仓费用 100 与平仓费用 100 -> 净 -1200。
    assert [record.kind for record in result.executions] == [
        "open",
        "close",
        "stop_loss",
    ]
    partial, stopped = result.executions[1], result.executions[2]
    assert partial.reason == "策略部分平仓"
    assert partial.qty == 100
    assert partial.fee == Decimal("100")
    assert partial.realized_pnl == Decimal("300")
    assert stopped.reason == "最低价触及保护性止损"
    assert stopped.qty == 100
    assert stopped.price == Decimal("90")
    assert stopped.fee == Decimal("100")
    assert stopped.realized_pnl == Decimal("-1200")

    after_partial = policy.observations[2]
    assert after_partial.account.realized_equity == Decimal("100300")
    assert after_partial.account.available_funds == Decimal("90200")
    assert after_partial.account.month_reserved_risk == Decimal("1000")
    lot = after_partial.positions[0]
    assert lot.remaining_qty == 100
    assert lot.entry_price == Decimal("100")
    assert lot.initial_stop == Decimal("90")
    assert lot.favorable_extreme == Decimal("106")

    final = result.final_observation
    assert final.positions == ()
    assert final.account.realized_equity == Decimal("99100")
    assert final.account.available_funds == Decimal("99100")
    assert final.account.month_reserved_risk == Decimal("0")
    assert final.last_execution is not None
    assert final.last_execution[0].kind == "stop_loss"
    assert final.last_execution[0].realized_pnl == Decimal("-1200")


def test_short_partial_close_releases_collateral_and_keeps_remaining_risk() -> None:
    bars = [
        standard_bar(0),
        standard_bar(1),
        make_bar(2, open=Decimal("95"), high=Decimal("96"), low=Decimal("94"),
                 close=Decimal("95")),
        make_bar(3, open=Decimal("90"), high=Decimal("91"), low=Decimal("89"),
                 close=Decimal("90")),
    ]
    spec = make_spec(fee_per_unit=Decimal("1"))
    policy = ScriptedPolicy(
        {
            0: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("110"))]),
            1: Action(closes=[Close(lot_id=1, close_fraction=Decimal("0.5"))]),
            2: Action(closes=[Close(lot_id=1)]),
        }
    )

    result = run(bars, spec=spec, policy=policy)

    # 手算：空头入场 100，止损 110，风险 10 -> 200 单位；开仓费用 200，
    # 冻结抵押 20000，可用资金 100000-20000-200=79800。
    # 部分平 100 单位于 95：释放抵押 10000，价差 (100-95)*100=500，
    # 平仓费 100，结转开仓费 100 -> 净 300；可用资金 +10000+500-100=10400。
    # 剩余 100 单位继续占用风险 10*100=1000 且保留剩余成本 100。
    # 清尾于 90：释放抵押 10000，价差 (100-90)*100=1000，平仓费 100，
    # 结转剩余 100 -> 净 800。
    assert [record.kind for record in result.executions] == [
        "open",
        "close",
        "close",
    ]
    partial, final_close = result.executions[1], result.executions[2]
    assert partial.price == Decimal("95")
    assert partial.qty == 100
    assert partial.fee == Decimal("100")
    assert partial.realized_pnl == Decimal("300")
    assert final_close.reason == "策略全量平仓"
    assert final_close.price == Decimal("90")
    assert final_close.qty == 100
    assert final_close.fee == Decimal("100")
    assert final_close.realized_pnl == Decimal("800")

    after_partial = policy.observations[2]
    assert after_partial.account.realized_equity == Decimal("100300")
    assert after_partial.account.available_funds == Decimal("90200")
    assert after_partial.account.month_reserved_risk == Decimal("1000")
    lot = after_partial.positions[0]
    assert lot.lot_id == 1
    assert lot.direction is Direction.SHORT
    assert lot.entry_price == Decimal("100")
    assert lot.initial_stop == Decimal("110")
    assert lot.current_stop == Decimal("110")
    assert lot.favorable_extreme == Decimal("94")
    assert lot.remaining_qty == 100

    final = result.final_observation
    assert final.positions == ()
    assert final.account.realized_equity == Decimal("101100")
    assert final.account.available_funds == Decimal("101100")
    assert final.account.month_reserved_risk == Decimal("0")
    assert final.last_execution is not None
    assert final.last_execution[0].realized_pnl == Decimal("800")


def test_partial_close_updates_realized_equity_for_next_open_budget() -> None:
    bars = [
        standard_bar(0),
        standard_bar(1),
        make_bar(2, open=Decimal("120"), high=Decimal("121"), low=Decimal("119"),
                 close=Decimal("120")),
        standard_bar(3),
    ]
    policy = ScriptedPolicy(
        {
            0: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("90"))]),
            1: Action(closes=[Close(lot_id=1, close_fraction=Decimal("0.5"))]),
            2: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("90"))]),
        }
    )

    result = run(bars, policy=policy)

    # 首笔开仓 200 单位、入场 100、止损 90；部分平 100 单位于 120 ->
    # 已实现盈利 2000，已实现权益升至 102000，可用资金升至 92000。
    # 同一快照之后的第二笔开仓止损距离仍为 10，
    # 单笔预算 102000*2%=2040 -> 可开 204 单位，而不是按旧权益的 200。
    assert [record.kind for record in result.executions] == ["open", "close", "open"]
    assert result.executions[0].qty == 200
    assert result.executions[1].qty == 100
    assert result.executions[1].realized_pnl == Decimal("2000")
    assert result.executions[2].lot_id == 2
    assert result.executions[2].qty == 204

    after_partial = policy.observations[2]
    assert after_partial.account.realized_equity == Decimal("102000")
    assert after_partial.account.available_funds == Decimal("92000")
    assert len(after_partial.positions) == 1
    first = after_partial.positions[0]
    assert first.lot_id == 1
    assert first.entry_price == Decimal("100")
    assert first.initial_stop == Decimal("90")
    assert first.current_stop == Decimal("90")
    assert first.favorable_extreme == Decimal("121")
    assert first.remaining_qty == 100

    final = result.final_observation
    assert [lot.lot_id for lot in final.positions] == [1, 2]
    assert final.positions[0].remaining_qty == 100
    assert final.positions[1].remaining_qty == 204
    assert final.positions[1].entry_price == Decimal("100")
    assert final.positions[1].initial_stop == Decimal("90")
    assert final.account.realized_equity == Decimal("102000")
    assert final.account.available_funds == Decimal("71600")
    assert final.account.month_reserved_risk == (
        Decimal("10") * Decimal("100") + Decimal("10") * Decimal("204")
    )
