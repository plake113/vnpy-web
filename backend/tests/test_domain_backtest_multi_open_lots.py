"""v1 同一 Action 多笔开仓的独立批次与 ID 生命周期测试（issue #24）。

只通过公开 ``run_backtest`` 入口验收：同一 ``opens`` 列表里重复相同标的与止损价
合法且各形成独立批次；``lot_id`` 按创建顺序递增、运行内唯一且永不复用；``positions``
保持创建顺序；关闭、调止损与保护性止损只影响被引用批次；每笔开仓独立登记成交价、
数量、费用、初始／当前止损与从成交 bar 起算的有利极值。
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


def test_identical_opens_in_one_action_create_independent_lots_and_ids() -> None:
    bar0 = make_bar(0, close=Decimal("100"))
    bar1 = make_bar(
        1,
        open=Decimal("100"),
        high=Decimal("104"),
        low=Decimal("99"),
        close=Decimal("102"),
    )
    action = Action(
        opens=[
            Open(instrument_key=KEY, stop_price=Decimal("90")),
            Open(instrument_key=KEY, stop_price=Decimal("90")),
        ]
    )
    spec = make_spec(fee_per_unit=Decimal("2"))

    result = run(
        [bar0, bar1],
        spec=spec,
        policy=ScriptedPolicy({0: action}),
    )

    final = result.final_observation
    assert [lot.lot_id for lot in final.positions] == [1, 2]
    for lot in final.positions:
        assert lot.instrument_key == KEY
        assert lot.direction is Direction.LONG
        assert lot.entry_time == bar1.ts
        assert lot.entry_price == Decimal("100")
        assert lot.remaining_qty == 200
        assert lot.initial_stop == Decimal("90")
        assert lot.current_stop == Decimal("90")
        assert lot.favorable_extreme == Decimal("104")
    # 两笔各自按实际开盘价、数量与费用独立登记。
    assert final.account.realized_equity == Decimal("100000")
    assert final.account.available_funds == Decimal("59200")
    assert final.account.month_reserved_risk == Decimal("4000")
    assert final.last_execution is not None
    assert [record.kind for record in final.last_execution] == ["open", "open"]
    assert [record.lot_id for record in final.last_execution] == [1, 2]
    assert [record.price for record in final.last_execution] == [
        Decimal("100"),
        Decimal("100"),
    ]
    assert [record.qty for record in final.last_execution] == [200, 200]
    assert [record.fee for record in final.last_execution] == [
        Decimal("400"),
        Decimal("400"),
    ]
    assert result.executions == final.last_execution


def test_lot_ids_never_reused_after_close_or_stop_loss() -> None:
    bars = [
        make_bar(0, close=Decimal("100")),
        make_bar(1, open=Decimal("100"), high=Decimal("101"), low=Decimal("99")),
        make_bar(2, open=Decimal("100"), high=Decimal("101"), low=Decimal("99")),
        make_bar(3, open=Decimal("89"), high=Decimal("95"), low=Decimal("88"), close=Decimal("89")),
        make_bar(4, open=Decimal("89"), high=Decimal("95"), low=Decimal("88"), close=Decimal("89")),
    ]
    policy = ScriptedPolicy(
        {
            0: Action(
                opens=[
                    Open(instrument_key=KEY, stop_price=Decimal("90")),
                    Open(instrument_key=KEY, stop_price=Decimal("90")),
                ]
            ),
            1: Action(
                closes=[Close(lot_id=1)],
                opens=[Open(instrument_key=KEY, stop_price=Decimal("80"))],
            ),
            2: Action(
                closes=[Close(lot_id=3)],
                opens=[Open(instrument_key=KEY, stop_price=Decimal("70"))],
            ),
        }
    )

    result = run(bars, policy=policy)

    # 每根收盘观测里的在场批次按创建顺序排列，已退出批次的 ID 不再出现。
    assert [lot.lot_id for lot in policy.observations[1].positions] == [1, 2]
    assert [lot.lot_id for lot in policy.observations[2].positions] == [2, 3]
    assert [lot.lot_id for lot in policy.observations[3].positions] == [4]
    final = result.final_observation
    assert [lot.lot_id for lot in final.positions] == [4]
    assert final.positions[0].remaining_qty == 101
    assert final.positions[0].entry_price == Decimal("89")
    assert final.positions[0].initial_stop == Decimal("70")

    assert [(r.kind, r.lot_id) for r in result.executions] == [
        ("open", 1),
        ("open", 2),
        ("close", 1),
        ("open", 3),
        ("stop_loss", 2),
        ("close", 3),
        ("open", 4),
    ]
    assert [r.lot_id for r in result.executions if r.kind == "open"] == [1, 2, 3, 4]


def test_closing_or_stopping_one_lot_leaves_sibling_lots_unchanged() -> None:
    bars = [
        make_bar(0, close=Decimal("100")),
        make_bar(1, open=Decimal("100"), high=Decimal("101"), low=Decimal("99")),
        make_bar(2, open=Decimal("100"), high=Decimal("101"), low=Decimal("97")),
        make_bar(3, open=Decimal("100"), high=Decimal("102"), low=Decimal("99")),
    ]
    action0 = Action(
        opens=[
            Open(instrument_key=KEY, stop_price=Decimal("90")),
            Open(instrument_key=KEY, stop_price=Decimal("90")),
            Open(instrument_key=KEY, stop_price=Decimal("90")),
        ]
    )
    policy = ScriptedPolicy(
        {
            0: action0,
            1: Action(stop_updates=[StopUpdate(lot_id=2, stop_price=Decimal("98"))]),
            2: Action(closes=[Close(lot_id=1)]),
        }
    )

    result = run(bars, policy=policy)

    after_fill = policy.observations[1]
    assert [lot.lot_id for lot in after_fill.positions] == [1, 2, 3]
    views_by_id = {lot.lot_id: lot for lot in after_fill.positions}

    # 调止损只作用于 lot 2，盘中触发保护性止损后其余两个批次完全不变。
    after_stop = policy.observations[2]
    assert [lot.lot_id for lot in after_stop.positions] == [1, 3]
    for lot_id in (1, 3):
        assert after_stop.positions[[1, 3].index(lot_id)] == views_by_id[lot_id]
    assert after_stop.last_execution is not None
    assert [(r.kind, r.lot_id, r.price) for r in after_stop.last_execution] == [
        ("stop_update", 2, Decimal("98")),
        ("stop_loss", 2, Decimal("98")),
    ]

    # 全平 lot 1 后，lot 3 的批次身份、入场价、数量与止损保持原样，
    # 只按当根收盘正常更新有利极值。
    final = result.final_observation
    assert [lot.lot_id for lot in final.positions] == [3]
    survivor = final.positions[0]
    assert survivor.entry_price == views_by_id[3].entry_price
    assert survivor.remaining_qty == views_by_id[3].remaining_qty
    assert survivor.initial_stop == views_by_id[3].initial_stop
    assert survivor.current_stop == views_by_id[3].current_stop
    assert survivor.favorable_extreme == Decimal("102")
    assert final.last_execution is not None
    assert [(r.kind, r.lot_id) for r in final.last_execution] == [("close", 1)]


def test_each_open_registers_own_price_qty_fee_extreme_and_stops() -> None:
    bar0 = make_bar(0, close=Decimal("100"))
    bar1 = make_bar(
        1,
        open=Decimal("100"),
        high=Decimal("104"),
        low=Decimal("98"),
        close=Decimal("101"),
    )
    action = Action(
        opens=[
            Open(instrument_key=KEY, stop_price=Decimal("90")),
            Open(instrument_key=KEY, stop_price=Decimal("114")),
        ]
    )
    spec = make_spec(slippage=Decimal("0.5"), fee_per_unit=Decimal("2"))

    result = run(
        [bar0, bar1],
        spec=spec,
        policy=ScriptedPolicy({0: action}),
    )

    final = result.final_observation
    long_lot, short_lot = final.positions

    # 第一笔为多头：入场价 100 + 0.5，风险 10.5，2% 预算定量 190。
    assert long_lot.lot_id == 1
    assert long_lot.direction is Direction.LONG
    assert long_lot.entry_time == bar1.ts
    assert long_lot.entry_price == Decimal("100.5")
    assert long_lot.remaining_qty == 190
    assert long_lot.initial_stop == Decimal("90")
    assert long_lot.current_stop == Decimal("90")
    assert long_lot.favorable_extreme == Decimal("104")

    # 第二笔为同一根上的空头：入场价 100 − 0.5，风险 14.5，预算定量 137。
    assert short_lot.lot_id == 2
    assert short_lot.direction is Direction.SHORT
    assert short_lot.entry_time == bar1.ts
    assert short_lot.entry_price == Decimal("99.5")
    assert short_lot.remaining_qty == 137
    assert short_lot.initial_stop == Decimal("114")
    assert short_lot.current_stop == Decimal("114")
    assert short_lot.favorable_extreme == Decimal("98")

    assert final.account.realized_equity == Decimal("100000")
    assert final.account.available_funds == Decimal("66619.5")
    assert final.account.month_reserved_risk == Decimal("3981.5")
    assert final.last_execution is not None
    assert [
        (r.kind, r.lot_id, r.price, r.qty, r.fee)
        for r in final.last_execution
    ] == [
        ("open", 1, Decimal("100.5"), 190, Decimal("380")),
        ("open", 2, Decimal("99.5"), 137, Decimal("274")),
    ]
