"""v1 整批 Action 原子校验与拒绝报告测试（issue #18）。

只通过公开 ``run_backtest`` 入口验收：每次 Policy 返回的整批 Action 在决策快照上
先校验全部引用与取值，未知／重复批次、closes 与 stop_updates 冲突、未知品种、
非法止损价、非法平仓比例或部分平仓取整为零都使整批拒绝且不改变任何状态；
下一份 ``last_execution`` 报告确定的整批拒绝原因，拒绝后没有可执行的半批动作，
``lot_id`` 也不被消耗；业务上的缩仓、资金不足跳过与不可交易过期不被误报为拒绝。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest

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


def open_long_action(stop_price: Decimal = Decimal("90")) -> Action:
    return Action(opens=[Open(instrument_key=KEY, stop_price=stop_price)])


def open_then(action: Action, *, bar_count: int = 4) -> tuple[BacktestResult, ScriptedPolicy]:
    """bar0 决策开多、bar1 成交后，在 bar1 决策发出 action 由 bar2 检验。"""
    bars = [standard_bar(index) for index in range(bar_count)]
    policy = ScriptedPolicy({0: open_long_action(), 1: action})
    return run(bars, policy=policy), policy


INVALID_ACTIONS = [
    pytest.param(Action(closes=[Close(lot_id=99)]), "未知批次", id="unknown-close-lot"),
    pytest.param(
        Action(stop_updates=[StopUpdate(lot_id=99, stop_price=Decimal("95"))]),
        "未知批次",
        id="unknown-stop-update-lot",
    ),
    pytest.param(
        Action(closes=[Close(lot_id=1), Close(lot_id=1, close_fraction=Decimal("0.5"))]),
        "重复",
        id="duplicate-close-lot",
    ),
    pytest.param(
        Action(
            stop_updates=[
                StopUpdate(lot_id=1, stop_price=Decimal("95")),
                StopUpdate(lot_id=1, stop_price=Decimal("96")),
            ]
        ),
        "重复",
        id="duplicate-stop-update-lot",
    ),
    pytest.param(
        Action(
            closes=[Close(lot_id=1)],
            stop_updates=[StopUpdate(lot_id=1, stop_price=Decimal("95"))],
        ),
        "closes 与 stop_updates",
        id="lot-in-both-groups",
    ),
    pytest.param(
        Action(opens=[Open(instrument_key="rb9999.XSGE", stop_price=Decimal("90"))]),
        "未知品种",
        id="unknown-open-instrument",
    ),
    pytest.param(
        Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("0"))]),
        "正数",
        id="open-stop-non-positive",
    ),
    pytest.param(
        Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("-1"))]),
        "正数",
        id="open-stop-negative",
    ),
    pytest.param(
        Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("98.5"))]),
        "tick",
        id="open-stop-unaligned",
    ),
    pytest.param(
        Action(opens=[Open(instrument_key=KEY, stop_price=Decimal("100"))]),
        "保护侧",
        id="open-stop-equals-close",
    ),
    pytest.param(
        Action(stop_updates=[StopUpdate(lot_id=1, stop_price=Decimal("0"))]),
        "正数",
        id="stop-update-non-positive",
    ),
    pytest.param(
        Action(stop_updates=[StopUpdate(lot_id=1, stop_price=Decimal("98.5"))]),
        "tick",
        id="stop-update-unaligned",
    ),
    pytest.param(
        Action(stop_updates=[StopUpdate(lot_id=1, stop_price=Decimal("90"))]),
        "严格高于",
        id="stop-update-equal-current",
    ),
    pytest.param(
        Action(stop_updates=[StopUpdate(lot_id=1, stop_price=Decimal("89"))]),
        "严格高于",
        id="stop-update-loosened",
    ),
    pytest.param(
        Action(closes=[Close(lot_id=1, close_fraction=Decimal("0"))]),
        "平仓比例",
        id="close-fraction-zero",
    ),
    pytest.param(
        Action(closes=[Close(lot_id=1, close_fraction=Decimal("-0.5"))]),
        "平仓比例",
        id="close-fraction-negative",
    ),
    pytest.param(
        Action(closes=[Close(lot_id=1, close_fraction=Decimal("1.01"))]),
        "平仓比例",
        id="close-fraction-above-one",
    ),
    pytest.param(
        Action(closes=[Close(lot_id=1, close_fraction=Decimal("0.04"))]),
        "最小交易单位",
        id="partial-close-rounds-to-zero",
    ),
]


@pytest.mark.parametrize(("action", "expected_reason"), INVALID_ACTIONS)
def test_invalid_action_is_rejected_as_a_whole_without_state_change(
    action: Action, expected_reason: str
) -> None:
    result, policy = open_then(action)

    after_open = policy.observations[1]
    rejected_observation = policy.observations[2]
    assert rejected_observation.last_execution is not None
    assert len(rejected_observation.last_execution) == 1
    rejection = rejected_observation.last_execution[0]
    assert rejection.kind == "rejected"
    assert rejection.reason is not None
    assert "整批拒绝" in rejection.reason
    assert expected_reason in rejection.reason
    assert rejection.qty is None
    assert rejection.price is None
    assert rejection.fee is None
    assert rejection.realized_pnl is None

    assert rejected_observation.positions == after_open.positions
    assert rejected_observation.account == after_open.account
    assert rejected_observation.positions[0].lot_id == 1
    assert rejected_observation.positions[0].remaining_qty == 200
    assert rejected_observation.positions[0].initial_stop == Decimal("90")
    assert rejected_observation.positions[0].current_stop == Decimal("90")
    assert [record.kind for record in result.executions] == ["open", "rejected"]
    assert result.final_observation.positions == after_open.positions


def test_atomic_rejection_blocks_valid_sibling_stop_update() -> None:
    action = Action(
        stop_updates=[StopUpdate(lot_id=1, stop_price=Decimal("95"))],
        opens=[Open(instrument_key=KEY, stop_price=Decimal("100"))],
    )

    result, policy = open_then(action)

    after_open = policy.observations[1]
    rejected_observation = policy.observations[2]
    assert rejected_observation.last_execution is not None
    rejection = rejected_observation.last_execution[0]
    assert rejection.kind == "rejected"
    assert rejection.reason is not None
    assert "保护侧" in rejection.reason
    # 合法调止损不得单独生效：整批没有任何半执行。
    assert rejected_observation.positions == after_open.positions
    assert rejected_observation.positions[0].current_stop == Decimal("90")
    assert rejected_observation.account == after_open.account
    assert [record.kind for record in result.executions] == ["open", "rejected"]


def test_rejection_with_other_valid_intents_changes_nothing_and_keeps_lot_id() -> None:
    bars = [standard_bar(index) for index in range(5)]
    policy = ScriptedPolicy(
        {
            0: open_long_action(),
            # 合法平仓 + 非法开仓（止损未对齐 tick）：整批拒绝，平仓也不执行。
            1: Action(
                closes=[Close(lot_id=1)],
                opens=[Open(instrument_key=KEY, stop_price=Decimal("98.5"))],
            ),
            2: Action(closes=[Close(lot_id=1)]),
            3: open_long_action(),
        }
    )

    result = run(bars, policy=policy)

    rejected_observation = policy.observations[2]
    assert rejected_observation.last_execution is not None
    rejection = rejected_observation.last_execution[0]
    assert rejection.kind == "rejected"
    assert rejection.reason is not None
    assert "tick" in rejection.reason
    assert len(rejected_observation.positions) == 1
    assert rejected_observation.positions[0].lot_id == 1
    assert rejected_observation.account.realized_equity == Decimal("100000")
    assert rejected_observation.account.available_funds == Decimal("80000")
    assert rejected_observation.account.month_reserved_risk == Decimal("2000")

    # 拒绝后的下一根（bar3）正常平掉 lot 1；再下一根（bar4）的新开仓必须是 lot 2，
    # 证明被拒绝批次没有消耗 lot_id，也没有半批 Action 延迟执行。
    after_valid_close = policy.observations[3]
    assert after_valid_close.positions == ()
    after_new_open = result.final_observation
    assert len(after_new_open.positions) == 1
    assert after_new_open.positions[0].lot_id == 2
    kinds = [record.kind for record in result.executions]
    assert kinds == ["open", "rejected", "close", "open"]
    assert result.executions[3].lot_id == 2


def test_valid_business_skip_and_expiry_are_not_reported_as_batch_rejection() -> None:
    # 合法开仓止损但单笔预算不足一个最小单位：跳过，不是整批拒绝。
    budget_policy = ScriptedPolicy({0: open_long_action(Decimal("70"))})
    budget_spec = make_spec(min_trade_unit=10)
    budget_result = run(
        [standard_bar(0), standard_bar(1)],
        spec=budget_spec,
        capital=Decimal("1000"),
        policy=budget_policy,
    )
    budget_record = budget_result.final_observation.last_execution
    assert budget_record is not None
    assert budget_record[0].kind == "skipped"
    assert budget_record[0].reason is not None
    assert "预算" in budget_record[0].reason

    # 合法开仓止损但下一根不可买：过期，不是整批拒绝。
    expired_policy = ScriptedPolicy({0: open_long_action()})
    expired_bars = [standard_bar(0), standard_bar(1), standard_bar(2)]
    expired_result = run(
        expired_bars,
        policy=expired_policy,
        tradability=ScriptedTradability(by_time={expired_bars[1].ts: (False, True)}),
    )
    expired_record = expired_policy.observations[1].last_execution
    assert expired_record is not None
    assert expired_record[0].kind == "expired"
    assert expired_record[0].reason is not None
    assert "不可买入" in expired_record[0].reason
    assert expired_result.final_observation.positions == ()

    # 合法部分平仓取整到最小单位：正常成交，不是拒绝。
    partial_policy = ScriptedPolicy(
        {
            0: open_long_action(),
            1: Action(closes=[Close(lot_id=1, close_fraction=Decimal("0.05"))]),
        }
    )
    partial_result = run(
        [
            standard_bar(0),
            standard_bar(1),
            standard_bar(2, open=Decimal("105"), high=Decimal("106")),
        ],
        policy=partial_policy,
    )
    partial_records = partial_result.final_observation.last_execution
    assert partial_records is not None
    assert partial_records[0].kind == "close"
    assert partial_records[0].qty == 10
    assert partial_result.final_observation.positions[0].remaining_qty == 190


def test_full_close_fraction_one_clears_all_remaining_after_partial_close() -> None:
    bars = [
        standard_bar(0),
        standard_bar(1),
        standard_bar(2, open=Decimal("105"), high=Decimal("106")),
        standard_bar(3, open=Decimal("106"), high=Decimal("107")),
    ]
    policy = ScriptedPolicy(
        {
            0: open_long_action(),
            1: Action(closes=[Close(lot_id=1, close_fraction=Decimal("0.5"))]),
            2: Action(closes=[Close(lot_id=1, close_fraction=Decimal("1"))]),
        }
    )

    result = run(bars, policy=policy)

    after_partial = policy.observations[2]
    assert after_partial.positions[0].remaining_qty == 100
    final = result.final_observation
    assert final.positions == ()
    assert final.last_execution is not None
    assert final.last_execution[0].kind == "close"
    assert final.last_execution[0].qty == 100
