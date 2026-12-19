"""Synthetic strategy interactions through the real M1 strategy and accounting."""

from dataclasses import replace
from datetime import date, timedelta
import json

import pandas as pd
import pytest

from aktien_oop import strategy_research as research
from aktien_oop.core_calc import CalcParams
from aktien_oop.market_data_validation import daily_bar_available_at, trading_calendar
from aktien_oop.portfolio_accounting import ModelCosts, PortfolioState, RebalancePlan


START = date(2025, 6, 26)
SIGNAL = date(2025, 6, 27)
EXECUTION = date(2025, 6, 30)
END = date(2025, 7, 1)
HISTORY_START = date(2024, 8, 1)
COSTS = ModelCosts(10, 5)
START_STATE = PortfolioState(START, "USD", 0, {"AAA": 1, "BBB": 1})
PARAMS = CalcParams("", "365d", False, 63, 10, top_k=2, buffer_k=2, rebalance="weekly", friction_eps=0.125)
PARAMS_WITH_COSTS = replace(PARAMS, cost_bps=10, slippage_bps=5)
TOL = dict(abs=1e-10, rel=0)
SECTORS = {"AAA": "Technology", "BBB": "Health Care"}


def close(day, a, b, **extra):
    return research.SyntheticClose(day, daily_bar_available_at(day), "USD", research.PRICE_BASIS,
                                   "event_free", {"a": a, "b": b, **extra})


@pytest.fixture
def synthetic():
    calendar = trading_calendar("XNYS", HISTORY_START, END, "stage_b_test")
    dates = calendar.sessions_in_range(HISTORY_START.isoformat(), START.isoformat())[:-1]
    warmup = tuple(close(day.date(), 2 * 1.001 ** (i - len(dates)), 2 * 1.002 ** (i - len(dates)))
                   for i, day in enumerate(dates))
    closes = (*warmup, close(START, 2, 2), close(SIGNAL, 1.75, 2.25),
              close(EXECUTION, 4.125, 1.875), close(END, 4.125, 2.25))
    return research.SyntheticDataset("core-friction-two-assets-v1", {"a": "AAA", "b": "BBB"}, closes)


def run(dataset, **overrides):
    options = dict(history_start=dataset.closes[0].session, end=END, quantity_basis=research.QUANTITY_BASIS,
                   observed_at=daily_bar_available_at(END), params=PARAMS, sectors=SECTORS,
                   profile=research.ResearchProfile("offensive_v1", False, "HOLD", 200))
    return research.run_stage_b(dataset, START_STATE, **(options | overrides))


def replace_close(dataset, day, **changes):
    return replace(dataset, closes=tuple(replace(row, **changes) if row.session == day else row
                                        for row in dataset.closes))


def test_synthetic_warmup_stays_strict_outside_required_tail(synthetic):
    first = synthetic.closes[0]
    assert first.session == HISTORY_START
    result = run(replace_close(synthetic, HISTORY_START, prices={"a": first.prices["a"]}))
    assert result["status"] == "blocked" and result["daily"] is result["final_state"] is None
    issue = result["diagnostics"][0]
    assert (issue["code"], issue["ticker"], issue["as_of"]) == (
        "MISSING_RESEARCH_PRICE", "BBB", HISTORY_START.isoformat())


def test_real_core_signal_friction_and_d4_costs(synthetic, monkeypatch):
    real_core = research.calculate_portfolio
    calls = []

    def observe_core(universe, params, get_prices, get_sectors, **previous):
        frame = get_prices(universe, params.as_of, params.period, params.adjusted)
        calls.append((params.as_of, params.friction_eps, frame.index[-1], previous))
        return real_core(universe, params, get_prices, get_sectors, **previous)

    monkeypatch.setattr(research, "calculate_portfolio", observe_core)
    result = run(synthetic, params=PARAMS_WITH_COSTS)
    assert result["status"] == "qualified", result["diagnostics"]
    assert (result["kind"], result["stage"], result["binding_eligible"]) == ("strategy_research", "B", False)
    assert result["profile"]["name"] == "offensive_v1"
    assert result["effective_parameters"]["friction_eps"] == 0.125
    assert result["effective_parameters"]["cost_bps"] == 10
    assert result["effective_parameters"]["slippage_bps"] == 5
    assert result["costs"] == dict(fee_bps=10, slippage_bps=5, cash_yield_annual=0)
    event, = result["events"]
    assert (event["signal_as_of"], event["execution_date"], event["action"]) == (
        SIGNAL.isoformat(), EXECUTION.isoformat(), "PROCEED",
    )
    assert event["decision_time"] == "2025-06-28T04:00:00+00:00"
    assert event["execution_time"] == "2025-06-30T20:00:00+00:00"
    assert event["execution_status"] == "booked"
    signal_weights = {"AAA": 0.4375, "BBB": 0.5625, "CASH": 0.0}
    targets = {"AAA": 0.4375, "BBB": 0.5625}
    assert event["signal_weights"] == pytest.approx(signal_weights, **TOL)
    assert event["signal_holdings"] == ["AAA", "BBB"]
    assert event["friction"]["previous_weights"] == pytest.approx(signal_weights, **TOL)
    assert event["friction"]["candidate_weights"] == pytest.approx({"AAA": 0.5, "BBB": 0.5}, **TOL)
    assert event["friction"]["target_weights"] == event["target_weights"] == pytest.approx(targets, **TOL)
    assert [(day, eps, last) for day, eps, last, _ in calls] == [
        (SIGNAL.isoformat(), 0.125, pd.Timestamp(SIGNAL)), (SIGNAL.isoformat(), 0, pd.Timestamp(SIGNAL)),
    ]
    assert all(prev == dict(prev_holdings=["AAA", "BBB"], prev_weights=signal_weights) for *_, prev in calls)

    _, marked, executed, later = result["daily"]
    assert marked["model_quantities"] == START_STATE.quantities
    assert marked["booking"] is later["booking"] is None
    booking = executed["booking"]
    assert booking["pretrade_weights"] == pytest.approx({"AAA": 0.6875, "BBB": 0.3125, "CASH": 0.0}, **TOL)
    assert {key: booking[key] for key in ("d4_turnover", "pretrade_nav", "fees", "slippage", "net_nav")} == pytest.approx(
        dict(d4_turnover=0.25, pretrade_nav=6, fees=0.00150, slippage=0.00075, net_nav=5.99775), **TOL,
    )
    assert booking["state"]["quantities"] == pytest.approx({"AAA": 0.4375 * 5.99775 / 4.125,
                                                            "BBB": 0.5625 * 5.99775 / 1.875}, **TOL)
    assert executed["weight_drift"]["weights"] == pytest.approx(signal_weights, **TOL)
    assert later["model_quantities"] == executed["model_quantities"] == booking["state"]["quantities"]
    assert result["final_state"] == booking["state"]
    assert START_STATE.as_of == START and START_STATE.quantities == {"AAA": 1, "BBB": 1}
    assert later["weight_drift"]["nav"] == pytest.approx(5.99775 * 1.1125, **TOL)
    json.dumps(result, allow_nan=False)


def test_separate_valuation_strategy_and_cost_effects(synthetic):
    no_cost = run(synthetic, params=PARAMS_WITH_COSTS, costs=ModelCosts(0, 0))
    assert no_cost["status"] == "qualified"
    assert no_cost["costs"] == dict(fee_bps=0, slippage_bps=0, cash_yield_annual=0)
    assert no_cost["effective_parameters"]["cost_bps"] == no_cost["effective_parameters"]["slippage_bps"] == 0
    event, = no_cost["events"]
    window = replace(synthetic, closes=tuple(row for row in synthetic.closes if row.session >= START))

    def stage_a(target):
        return research.compare_stage_a(
            window, START_STATE, end=END, quantity_basis=research.QUANTITY_BASIS,
            plans=(RebalancePlan(SIGNAL, "PROCEED", target),), observed_at=daily_bar_available_at(END),
        )

    frozen_baseline = stage_a(event["friction"]["candidate_weights"])
    frozen_drift_target = stage_a(event["target_weights"])
    assert frozen_baseline["status"] == frozen_drift_target["status"] == "qualified"
    fixed_nav = frozen_baseline["daily"][-1]["fixed_weight"]["nav"]
    baseline_nav = frozen_baseline["daily"][-1]["weight_drift"]["nav"]
    assert fixed_nav == pytest.approx((134 / 21) * 1.1, **TOL)
    assert baseline_nav == pytest.approx(6.6, **TOL)
    assert no_cost["daily"][-1]["weight_drift"]["nav"] == pytest.approx(baseline_nav + 0.075, **TOL)
    for stage_a_row, stage_b_row in zip(frozen_drift_target["daily"], no_cost["daily"], strict=True):
        assert stage_a_row["weight_drift"] == stage_b_row["weight_drift"]

    with_cost = run(synthetic, params=PARAMS_WITH_COSTS)
    assert with_cost["events"] == no_cost["events"]
    assert no_cost["daily"][-1]["weight_drift"]["nav"] - with_cost["daily"][-1]["weight_drift"]["nav"] == pytest.approx(
        0.00225 * 1.1125, **TOL,
    )


def test_pending_and_execution_shock_keep_the_frozen_target(synthetic, monkeypatch):
    real_book = research.book_rebalance
    calls = []

    def observe_book(state, plan, *args):
        calls.append(plan.event_id)
        return real_book(state, plan, *args)

    monkeypatch.setattr(research, "book_rebalance", observe_book)
    before_signal = run(synthetic, observed_at=daily_bar_available_at(SIGNAL) - timedelta(seconds=1))
    assert before_signal["status"] == "pending" and before_signal["events"] == []
    late = daily_bar_available_at(EXECUTION) + timedelta(hours=5)
    delayed = replace_close(synthetic, EXECUTION, available_at=late)
    pending = run(delayed, observed_at=late - timedelta(seconds=1), costs=COSTS)
    assert pending["status"] == "pending" and pending["daily"] is pending["final_state"] is None
    assert pending["diagnostics"][0]["code"] == "RESEARCH_EXECUTION_NOT_AVAILABLE"
    assert calls == []

    normal = run(delayed, costs=COSTS)
    shocked = run(replace_close(delayed, EXECUTION, prices={"a": 4.5, "b": 1.5}), costs=COSTS)
    assert normal["status"] == shocked["status"] == "qualified"
    assert normal["events"] == shocked["events"]
    assert pending["events"][0] | {"execution_status": "booked"} == normal["events"][0]
    assert calls == [(SIGNAL, EXECUTION), (SIGNAL, EXECUTION)]  # One booking in each separate replay.
    assert shocked["daily"][2]["booking"]["d4_turnover"] == pytest.approx(0.3125, **TOL)
    assert shocked["daily"][2]["booking"]["fees"] == pytest.approx(6 * 0.3125 * 0.001, **TOL)


def test_next_signal_and_booking_use_the_previous_confirmed_state(synthetic, monkeypatch):
    second_signal, second_execution, end = date(2025, 7, 3), date(2025, 7, 7), date(2025, 7, 8)
    dataset = replace(synthetic, closes=(*synthetic.closes, close(date(2025, 7, 2), 4, 2),
                                        close(second_signal, 4, 2), close(second_execution, 3, 3), close(end, 3, 3)))
    real_book = research.book_rebalance
    transitions = []

    def observe_book(state, plan, *args):
        confirmed = real_book(state, plan, *args)
        transitions.append((plan.event_id, state, confirmed.state))
        return confirmed

    monkeypatch.setattr(research, "book_rebalance", observe_book)
    result = run(dataset, end=end, observed_at=daily_bar_available_at(end), costs=COSTS)
    assert result["status"] == "qualified", result["diagnostics"]
    assert [event for event, _, _ in transitions] == [(SIGNAL, EXECUTION), (second_signal, second_execution)]
    assert transitions[0][1] is START_STATE and transitions[1][1] is transitions[0][2]
    assert result["final_state"]["session"] == second_execution.isoformat()
    quantities = transitions[0][2].quantities
    expected_a = quantities["AAA"] * 4 / (quantities["AAA"] * 4 + quantities["BBB"] * 2)
    assert result["events"][1]["signal_weights"]["AAA"] == pytest.approx(expected_a, **TOL)
    assert sum(row["booking"] is not None for row in result["daily"]) == 2

    late_state = replace_close(dataset, EXECUTION, available_at=daily_bar_available_at(second_signal) + timedelta(hours=1))
    blocked = run(late_state, end=end, observed_at=daily_bar_available_at(end), costs=COSTS)
    assert blocked["status"] == "blocked" and blocked["daily"] is blocked["final_state"] is None
    issue, = blocked["diagnostics"]
    assert (issue["code"], issue["as_of"], issue["state_as_of"]) == (
        "RESEARCH_STATE_NOT_AVAILABLE_AT_DECISION", second_signal.isoformat(), EXECUTION.isoformat(),
    )
    assert len(blocked["events"]) == 1


@pytest.mark.parametrize(("name", "action", "cash", "turnover"), [
    ("balanced_v1", "HOLD", 0, 0), ("conservative_v1", "SELL", 5.991, 1),
])
def test_gate_reuses_profile_actions_and_honors_model_state(name, action, cash, turnover, monkeypatch):
    def unexpected_core(*args, **kwargs):
        pytest.fail("A confirmed HOLD or SELL should bypass selection")

    monkeypatch.setattr(research, "calculate_portfolio", unexpected_core)
    dataset = research.SyntheticDataset("gate-v1", {"a": "AAA", "b": "BBB", "regime": "^GSPC"}, (
        close(START, 2, 2, regime=2), close(SIGNAL, 1.75, 2.25, regime=1),
        close(EXECUTION, 4.125, 1.875), close(END, 4.125, 2.25),
    ))
    result = run(dataset, profile=research.ResearchProfile(name, True, action, 2), costs=COSTS)
    assert result["status"] == "qualified", result["diagnostics"]
    event, = result["events"]
    assert event["action"] == action and event["friction"] is None
    assert event["target_weights"] == {}
    booking = result["daily"][2]["booking"]
    assert booking["d4_turnover"] == turnover
    assert booking["state"]["quantities"] == (dict(START_STATE.quantities) if action == "HOLD" else {})
    assert result["daily"][-1]["model_cash"] == pytest.approx(cash, **TOL)
    assert result["final_state"]["session"] == EXECUTION.isoformat()


@pytest.mark.parametrize(("day", "changes", "code"), [
    (SIGNAL, {"prices": {"a": 1.75}}, "MISSING_RESEARCH_PRICE"),
    (SIGNAL, {"available_at": daily_bar_available_at(SIGNAL) + timedelta(hours=1)},
     "RESEARCH_SIGNAL_PRICE_UNAVAILABLE_AT_DECISION"),
    (EXECUTION, {"prices": {"a": 4.125}}, "MISSING_RESEARCH_PRICE"),
    (EXECUTION, {"event_kind": "delisting"}, "UNSUPPORTED_RESEARCH_EVENT"),
])
def test_blocked_data_has_no_performance(synthetic, day, changes, code):
    result = run(replace_close(synthetic, day, **changes))
    assert result["status"] == "blocked" and result["daily"] is result["final_state"] is None
    assert (result["diagnostics"][0]["as_of"], result["diagnostics"][0]["code"]) == (day.isoformat(), code)
