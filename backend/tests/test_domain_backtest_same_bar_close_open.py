"""v1 同根先平后开释放资金与额度测试（issue #26）。

只通过公开 ``run_backtest`` 入口验收：同一 Action 的所有平仓先于开仓执行；平仓成交
立即更新现金、空头冻结抵押、已实现权益、月已实现亏损与风险占用，随后同根开仓按
更新后的资源重新定量并可复用刚释放的资金、抵押与额度；调止损先于开仓适用，其释放
的风险占用同样参与同根开仓定量；若排队平仓因不可交易过期等业务原因未成交，后续
开仓不得假设资源已释放，只能按实际剩余资源缩仓或跳过；先平后开按发生顺序写入
执行报告，前一项已结算结果不因后一项跳过而回滚。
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
from tests.tradability import ScriptedTradability

TZ = timezone(timedelta(hours=8))
BASE_TS = datetime(2026, 1, 5, 9, 0, tzinfo=TZ)
KEY = "rb2410.XSGE"


def make_spec(**overrides: Any) -> InstrumentSpec:
    values: dict[str, Any] = {
        "instrument_key": KEY,
        "price_tick": Decimal("0.1"),
        "min_trade_unit": 1,
        "slippage": Decimal("0"),
        "fee_per_unit": Decimal("0"),
    }
    values.update(overrides)
    return InstrumentSpec(**values)


def make_bar(index: int = 0, **overrides: Any) -> Bar:
    values: dict[str, Any] = {
        "ts": BASE_TS + timedelta(minutes=index),
        "open": Decimal("10"),
        "high": Decimal("10"),
        "low": Decimal("10"),
        "close": Decimal("10"),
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
    capital: Decimal = Decimal("1000"),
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


def test_long_full_close_releases_funds_and_equity_for_same_bar_open() -> None:
    """多头全平释放的可用资金与已实现权益立即可供同根新开仓定量。"""
    bars = [
        make_bar(0),
        make_bar(
            1,
            open=Decimal("10"),
            high=Decimal("10.05"),
            low=Decimal("9.95"),
            close=Decimal("10"),
        ),
        make_bar(
            2,
            open=Decimal("10.5"),
            high=Decimal("10.6"),
            low=Decimal("10.4"),
            close=Decimal("10.5"),
        ),
    ]
    policy = ScriptedPolicy(
        {
            0: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("9.9"))]),
            1: Action(
                closes=[Close(lot_id=1)],
                opens=[Open(instrument_key=KEY, stop_price=Decimal("9.9"))],
            ),
        }
    )

    result = run(bars, policy=policy)

    # bar1 开多：预算 2% × 1000 = 20，每单位风险 0.1，预算上限 200 单位；
    # 可用资金 1000/10 = 100 单位封顶，成交 100 单位后可用资金为 0。
    after_open = policy.observations[1]
    assert after_open.account.available_funds == Decimal("0")
    assert after_open.account.month_reserved_risk == Decimal("10")

    # bar2 开盘 10.5：先平批次 1，实现盈亏 (10.5 − 10) × 100 = 50，
    # 权益 1050、可用资金 1050、风险占用清零；同根新开按 1050 计算预算 21，
    # 每单位风险 10.5 − 9.9 = 0.6，预算数量 21 / 0.6 = 35 单位（资金 100 单位不紧）。
    final = result.final_observation
    assert [(lot.lot_id, lot.remaining_qty) for lot in final.positions] == [(2, 35)]
    assert final.positions[0].entry_price == Decimal("10.5")
    assert final.positions[0].initial_stop == Decimal("9.9")
    assert final.account.realized_equity == Decimal("1050")
    assert final.account.available_funds == Decimal("1050") - Decimal("35") * Decimal("10.5")
    assert final.account.month_realized_loss == Decimal("0")
    assert final.account.month_reserved_risk == Decimal("0.6") * Decimal("35")
    assert [record.kind for record in result.executions] == ["open", "close", "open"]
    assert [record.lot_id for record in result.executions] == [1, 1, 2]
    close_record = result.executions[1]
    assert close_record.price == Decimal("10.5")
    assert close_record.qty == 100
    assert close_record.realized_pnl == Decimal("50")
    assert result.executions[2].qty == 35


def test_long_partial_close_releases_funds_and_risk_for_same_bar_open() -> None:
    """多头部分平仓按所平数量释放可用资金并减少风险占用，同根新开复用。"""
    bars = [
        make_bar(0),
        make_bar(
            1,
            open=Decimal("10"),
            high=Decimal("10.05"),
            low=Decimal("9.95"),
            close=Decimal("10"),
        ),
        make_bar(
            2,
            open=Decimal("10"),
            high=Decimal("10.05"),
            low=Decimal("9.95"),
            close=Decimal("10"),
        ),
    ]
    policy = ScriptedPolicy(
        {
            0: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("9.9"))]),
            1: Action(
                closes=[Close(lot_id=1, close_fraction=Decimal("0.5"))],
                opens=[Open(instrument_key=KEY, stop_price=Decimal("9.9"))],
            ),
        }
    )

    result = run(bars, policy=policy)

    # bar1 开多 100 单位后可用资金 0、风险占用 10。
    # bar2 先按 50% 部分平仓 50 单位 @10，释放可用资金 500、风险占用降到 5；
    # 同根新开每单位风险 0.1，单笔预算可开 200 单位、月剩余额度 55 允许 550 单位，
    # 但实际可用资金 500 只够 50 单位，说明刚释放的资金与风险占用均被计入。
    final = result.final_observation
    assert [(lot.lot_id, lot.remaining_qty) for lot in final.positions] == [
        (1, 50),
        (2, 50),
    ]
    assert final.positions[1].entry_price == Decimal("10")
    assert final.positions[1].initial_stop == Decimal("9.9")
    assert final.account.available_funds == Decimal("0")
    assert final.account.month_reserved_risk == Decimal("10")
    assert final.account.realized_equity == Decimal("1000")
    assert final.account.month_realized_loss == Decimal("0")
    assert [record.kind for record in result.executions] == ["open", "close", "open"]
    partial_close = result.executions[1]
    assert partial_close.lot_id == 1
    assert partial_close.qty == 50
    assert partial_close.reason == "策略部分平仓"
    assert result.executions[2].lot_id == 2
    assert result.executions[2].qty == 50


def test_short_close_releases_frozen_margin_for_same_bar_open() -> None:
    """空头平仓释放冻结抵押并结算价差盈亏，同根新开立即可用。"""
    bars = [
        make_bar(0),
        make_bar(
            1,
            open=Decimal("10"),
            high=Decimal("10.05"),
            low=Decimal("9.95"),
            close=Decimal("10"),
        ),
        make_bar(
            2,
            open=Decimal("9.5"),
            high=Decimal("9.6"),
            low=Decimal("9.45"),
            close=Decimal("9.5"),
        ),
    ]
    policy = ScriptedPolicy(
        {
            0: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("10.1"))]),
            1: Action(
                closes=[Close(lot_id=1)],
                opens=[Open(instrument_key=KEY, stop_price=Decimal("9.4"))],
            ),
        }
    )

    result = run(bars, policy=policy)

    # bar1 开空 100 单位 @10，冻结 1000 后可用资金 0。
    after_open = policy.observations[1]
    assert after_open.positions[0].direction is Direction.SHORT
    assert after_open.account.available_funds == Decimal("0")
    assert after_open.account.month_reserved_risk == Decimal("10")

    # bar2 开盘 9.5：先平空头，释放冻结抵押 10 × 100 = 1000 并实现价差
    # (10 − 9.5) × 100 = 50，可用资金与权益同为 1050，风险占用清零；
    # 同根新开多：风险 9.5 − 9.4 = 0.1，预算 2% × 1050 / 0.1 = 210 单位，
    # 可用资金 1050 / 9.5 = 110.5 单位向下取整为 110 单位。
    final = result.final_observation
    assert [(lot.lot_id, lot.direction, lot.remaining_qty) for lot in final.positions] == [
        (2, Direction.LONG, 110),
    ]
    assert final.positions[0].entry_price == Decimal("9.5")
    assert final.account.realized_equity == Decimal("1050")
    assert final.account.available_funds == Decimal("1050") - Decimal("110") * Decimal("9.5")
    assert final.account.month_realized_loss == Decimal("0")
    assert final.account.month_reserved_risk == Decimal("0.1") * Decimal("110")
    assert [record.kind for record in result.executions] == ["open", "close", "open"]
    assert result.executions[1].lot_id == 1
    assert result.executions[1].qty == 100
    assert result.executions[1].realized_pnl == Decimal("50")
    assert result.executions[2].lot_id == 2
    assert result.executions[2].qty == 110


def test_stop_update_releases_risk_quota_for_same_bar_open() -> None:
    """同 Action 的调止损减少风险占用，释放的月剩余额度参与同根开仓定量。"""
    bars = [
        make_bar(0),
        make_bar(
            1,
            open=Decimal("10"),
            high=Decimal("10.1"),
            low=Decimal("9.9"),
            close=Decimal("10"),
        ),
        make_bar(
            2,
            open=Decimal("10.5"),
            high=Decimal("10.6"),
            low=Decimal("10.4"),
            close=Decimal("10.5"),
        ),
    ]
    policy = ScriptedPolicy(
        {
            0: Action(
                opens=[Open(instrument_key=KEY, stop_price=Decimal("9")) for _ in range(3)]
            ),
            1: Action(
                stop_updates=[
                    StopUpdate(lot_id=1, stop_price=Decimal("9.5"))
                ],
                opens=[Open(instrument_key=KEY, stop_price=Decimal("9"))],
            ),
        }
    )

    result = run(bars, spec=make_spec(price_tick=Decimal("0.5")), policy=policy)

    # bar1 三笔多单各开 20 单位 @10、止损 9（每单位风险 1），合计占用月额度 60，
    # 月限额 60 已用满，可用资金 400。
    after_opens = policy.observations[1]
    assert [lot.remaining_qty for lot in after_opens.positions] == [20, 20, 20]
    assert after_opens.account.month_reserved_risk == Decimal("60")
    assert after_opens.account.available_funds == Decimal("400")

    # bar2 先把批次 1 止损从 9 收紧到 9.5：其占用从 20 降到 10，总占用 50，
    # 月剩余额度 10；同根新开多止损 9、开盘 10.5，每单位风险 1.5，
    # 预算 20/1.5=13 单位、月额度 10/1.5=6.66 向下取整为 6 单位，
    # 可用资金 400/10.5=38 单位不紧；若无调止损释放额度则剩余额度为 0 而跳过。
    final = result.final_observation
    assert [(lot.lot_id, lot.remaining_qty, lot.current_stop) for lot in final.positions] == [
        (1, 20, Decimal("9.5")),
        (2, 20, Decimal("9")),
        (3, 20, Decimal("9")),
        (4, 6, Decimal("9")),
    ]
    assert final.account.available_funds == Decimal("400") - Decimal("6") * Decimal("10.5")
    assert final.account.month_reserved_risk == Decimal("59")
    assert final.account.monthly_limit == Decimal("60")
    assert final.account.month_realized_loss == Decimal("0")
    assert [record.kind for record in final.last_execution or ()] == [
        "stop_update",
        "open",
    ]
    assert [record.kind for record in result.executions] == [
        "open",
        "open",
        "open",
        "stop_update",
        "open",
    ]


def test_expired_close_does_not_release_resources_to_same_bar_open() -> None:
    """排队平仓因不可交易过期时，同根开仓不得假设资金或风险额度已释放。"""
    bars = [
        make_bar(0),
        make_bar(
            1,
            open=Decimal("10"),
            high=Decimal("10.05"),
            low=Decimal("9.95"),
            close=Decimal("10"),
        ),
        make_bar(
            2,
            open=Decimal("10"),
            high=Decimal("10.1"),
            low=Decimal("9.9"),
            close=Decimal("10"),
        ),
    ]
    policy = ScriptedPolicy(
        {
            0: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("9.9"))]),
            1: Action(
                closes=[Close(lot_id=1)],
                opens=[Open(instrument_key=KEY, stop_price=Decimal("9.9"))],
            ),
        }
    )

    result = run(
        bars,
        policy=policy,
        tradability=ScriptedTradability(by_time={bars[2].ts: (True, False)}),
    )

    # bar1 开多 100 单位 @10 后可用资金 0、风险占用 10。
    # bar2 可买不可卖：批次 1 的平仓意图过期而不是成交，因此 0 可用资金与
    # 10 风险占用原封不动；同根开仓只能按实际剩余资金 0 判断，报告资金不足跳过。
    final = result.final_observation
    assert [(lot.lot_id, lot.remaining_qty) for lot in final.positions] == [(1, 100)]
    assert final.account.available_funds == Decimal("0")
    assert final.account.month_reserved_risk == Decimal("10")
    assert final.account.realized_equity == Decimal("1000")
    assert final.account.month_realized_loss == Decimal("0")
    assert final.last_execution is not None
    assert [
        (record.kind, record.lot_id, record.reason)
        for record in final.last_execution
    ] == [
        ("expired", 1, "下一根不可卖出，平仓意图过期"),
        ("skipped", None, "可用资金不足一个最小交易单位"),
    ]
    assert [record.kind for record in result.executions] == ["open", "expired", "skipped"]


def test_all_closes_precede_all_opens_and_settled_close_is_not_rolled_back() -> None:
    """两笔平仓都先于两笔开仓处理，后续开仓跳过不回滚已结算平仓。"""
    bars = [
        make_bar(0),
        make_bar(
            1,
            open=Decimal("10"),
            high=Decimal("10.05"),
            low=Decimal("9.95"),
            close=Decimal("10"),
        ),
        make_bar(
            2,
            open=Decimal("9.5"),
            high=Decimal("9.6"),
            low=Decimal("9.45"),
            close=Decimal("9.5"),
        ),
    ]
    policy = ScriptedPolicy(
        {
            0: Action(
                opens=[Open(instrument_key=KEY, stop_price=Decimal("9")) for _ in range(2)]
            ),
            1: Action(
                closes=[Close(lot_id=1), Close(lot_id=2)],
                opens=[
                    Open(instrument_key=KEY, stop_price=Decimal("9.4")),
                    Open(instrument_key=KEY, stop_price=Decimal("9.4")),
                ],
            ),
        }
    )

    result = run(bars, policy=policy)

    # bar1 两笔多单各开 20 单位 @10、止损 9，可用资金 600、风险占用 40。
    # bar2 开盘 9.5：两笔平仓依次各亏 (9.5 − 10) × 20 = −10，合计月亏损 20、
    # 权益 980，每笔释放 190 可用资金，最终可用资金 980、风险占用清零；
    # 随后两笔开仓按同一决策收盘 10 判为多头、止损 9.4，每单位风险 0.1：
    # 第一笔受可用资金 980/9.5=103 单位封顶成交，第二笔可用剩 1.5 不足一手跳过。
    after_opens = policy.observations[1]
    assert [lot.remaining_qty for lot in after_opens.positions] == [20, 20]
    assert after_opens.account.available_funds == Decimal("600")
    assert after_opens.account.month_reserved_risk == Decimal("40")

    final = result.final_observation
    assert [(lot.lot_id, lot.remaining_qty) for lot in final.positions] == [(3, 103)]
    assert final.account.realized_equity == Decimal("980")
    assert final.account.available_funds == Decimal("980") - Decimal("103") * Decimal("9.5")
    assert final.account.month_realized_loss == Decimal("20")
    assert final.account.month_reserved_risk == Decimal("0.1") * Decimal("103")
    assert [record.kind for record in result.executions] == [
        "open",
        "open",
        "close",
        "close",
        "open",
        "skipped",
    ]
    assert [record.lot_id for record in result.executions] == [1, 2, 1, 2, 3, None]
    assert [record.realized_pnl for record in result.executions[2:4]] == [
        Decimal("-10"),
        Decimal("-10"),
    ]
    assert result.executions[4].qty == 103
    assert result.executions[5].reason == "可用资金不足一个最小交易单位"


def test_close_remains_settled_when_later_open_skips_on_gap_through_stop() -> None:
    """同根先成交的平仓结果保留，不因后续开仓因开盘穿过止损被跳过而回滚。"""
    bars = [
        make_bar(0),
        make_bar(
            1,
            open=Decimal("10"),
            high=Decimal("10.05"),
            low=Decimal("9.95"),
            close=Decimal("10"),
        ),
        make_bar(
            2,
            open=Decimal("9.4"),
            high=Decimal("9.45"),
            low=Decimal("9.35"),
            close=Decimal("9.4"),
        ),
    ]
    policy = ScriptedPolicy(
        {
            0: Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("9"))]),
            1: Action(
                closes=[Close(lot_id=1)],
                opens=[Open(instrument_key=KEY, stop_price=Decimal("9.5"))],
            ),
        }
    )

    result = run(bars, policy=policy)

    # bar1 开多 20 单位 @10、止损 9，可用资金 800、风险占用 20。
    # bar2 开盘 9.4 未触发原止损 9，先按开盘价全平：盈亏 (9.4 − 10) × 20 = −12，
    # 权益 988、收回 188 后可用资金 988、风险占用清零；随后新开多止损 9.5
    # 因开盘 9.4 已穿过初始止损而跳过，但已结算的平仓不回滚。
    final = result.final_observation
    assert final.positions == ()
    assert final.account.realized_equity == Decimal("988")
    assert final.account.available_funds == Decimal("988")
    assert final.account.month_realized_loss == Decimal("12")
    assert final.account.month_reserved_risk == Decimal("0")
    assert final.last_execution is not None
    assert [(record.kind, record.lot_id) for record in final.last_execution] == [
        ("close", 1),
        ("skipped", None),
    ]
    assert final.last_execution[0].realized_pnl == Decimal("-12")
    assert final.last_execution[1].reason == "开盘已穿过初始止损"
    assert [record.kind for record in result.executions] == ["open", "close", "skipped"]
