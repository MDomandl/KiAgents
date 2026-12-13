"""M2 stage A qualification on synthetic closes, without a BT or RUN entry point."""

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
import json

import pytest

from aktien_oop import strategy_research as research
from aktien_oop.market_data_validation import daily_bar_available_at
from aktien_oop.portfolio_accounting import PortfolioState, RebalancePlan


FIRST = date(2025, 6, 27)
SECOND = date(2025, 6, 30)
THIRD = date(2025, 7, 1)
FOURTH = date(2025, 7, 2)
FIFTH = date(2025, 7, 3)
SIXTH = date(2025, 7, 7)
TOL = dict(abs=1e-10, rel=0)


def close(day, a, b):
    return research.SyntheticClose(day, daily_bar_available_at(day), "USD", research.PRICE_BASIS,
                                   "event_free", {"fixture-a": a, "fixture-b": b})


@pytest.fixture
def fixture():
    return research.SyntheticDataset("alternating-10pct-v1", {"fixture-a": "AAA", "fixture-b": "BBB"}, (
        close(FIRST, 1, 1), close(SECOND, 1.1, 1), close(THIRD, 1.1, 1.1),
    ))


@pytest.fixture
def start():
    return PortfolioState(FIRST, "USD", 0, {"AAA": 50, "BBB": 50})


def compare(fixture, start, **overrides):
    options = dict(end=THIRD, quantity_basis=research.QUANTITY_BASIS,
                   observed_at=daily_bar_available_at(THIRD), plans=(RebalancePlan(FIRST, "HOLD"),))
    return research.compare_stage_a(fixture, start, **(options | overrides))


def test_alternating_returns_compare_m1_fixed_weight_and_constant_quantities(fixture, start, monkeypatch):
    states_at_marks = []
    real_value = research.value_at_close

    def observe_mark(state, *args):
        states_at_marks.append(state)
        return real_value(state, *args)

    monkeypatch.setattr(research, "value_at_close", observe_mark)
    result = compare(fixture, start)
    assert result["status"] == "qualified" and result["diagnostics"] == []
    assert (result["kind"], result["stage"], result["binding_eligible"]) == ("strategy_research", "A", False)
    assert result["contract_version"] and set(result["model_versions"]) == {"fixed_weight", "weight_drift"}
    assert (result["dataset_id"], result["price_basis"], result["end"]) == (
        fixture.dataset_id, research.PRICE_BASIS, THIRD.isoformat(),
    )
    assert result["start_state"] == dict(session=FIRST.isoformat(), currency="USD", cash=0,
                                         quantities={"AAA": 50, "BBB": 50})
    assert result["costs"] == dict(fee_bps=0, slippage_bps=0, cash_yield_annual=0)
    assert result["events"] == [dict(
        signal_as_of="2025-06-27", decision_time="2025-06-28T04:00:00+00:00",
        execution_date="2025-06-30", execution_time="2025-06-30T20:00:00+00:00",
        execution_available_at="2025-07-01T04:00:00+00:00", action="HOLD", target_weights={},
    )]

    first, execution, last = result["daily"]
    assert [row["session"] for row in result["daily"]] == [d.isoformat() for d in (FIRST, SECOND, THIRD)]
    assert [row["fixed_weight"]["nav"] for row in result["daily"]] == pytest.approx([100, 105, 110.25], **TOL)
    assert [row["weight_drift"]["nav"] for row in result["daily"]] == pytest.approx([100, 105, 110], **TOL)
    assert first["weight_drift"]["return"] is None and first["fixed_weight"]["return"] is None
    assert execution["weight_drift"]["return"] == pytest.approx(0.05, **TOL)
    assert last["weight_drift"]["return"] == pytest.approx(5 / 105, **TOL)
    assert last["fixed_weight"]["return"] == pytest.approx(0.05, **TOL)
    assert execution["fixed_weight"]["weights"] == {"AAA": 0.5, "BBB": 0.5, "CASH": 0}
    assert execution["weight_drift"]["weights"] == pytest.approx({"AAA": 55 / 105, "BBB": 50 / 105, "CASH": 0}, **TOL)
    assert execution["booking"]["signal_as_of"] == FIRST.isoformat()
    assert all(execution["booking"][field] == 0 for field in ("fixed_turnover", "drift_turnover", "fees", "slippage"))
    assert first["booking"] is last["booking"] is None
    assert all(row["model_quantities"] == {"AAA": 50, "BBB": 50} for row in result["daily"])
    assert states_at_marks[0] is start and states_at_marks[1].as_of == SECOND
    assert states_at_marks[1].quantities == start.quantities and start.as_of == FIRST
    json.dumps(result, allow_nan=False)


def test_proceed_and_sell_chain_use_old_weights_through_execution(fixture):
    fixture = replace(fixture, closes=(
        close(FIRST, 10, 20), close(SECOND, 20, 20), close(THIRD, 30, 20),
        close(FOURTH, 40, 20), close(FIFTH, 40, 40), replace(close(SIXTH, 1, 1), prices={}),
    ))
    enter = RebalancePlan(FIRST, "PROCEED", {"AAA": 0.5, "BBB": 0.25, "CASH": 0.25})
    rotate = RebalancePlan(THIRD, "PROCEED", {"BBB": 0.5, "CASH": 0.5})
    sell = RebalancePlan(FOURTH, "SELL")
    result = compare(fixture, PortfolioState(FIRST, "USD", 100, {}), end=SIXTH,
                     observed_at=daily_bar_available_at(SIXTH), plans=(enter, rotate, sell))
    assert result["status"] == "qualified"
    assert [(event["signal_as_of"], event["execution_date"], event["action"], event["target_weights"])
            for event in result["events"]] == [
        (FIRST.isoformat(), SECOND.isoformat(), "PROCEED", dict(enter.target_weights)),
        (THIRD.isoformat(), FOURTH.isoformat(), "PROCEED", dict(rotate.target_weights)),
        (FOURTH.isoformat(), FIFTH.isoformat(), "SELL", {}),
    ]
    _, entered, marked, rotated, sold, after_sale = result["daily"]
    assert entered["model_quantities"] == marked["model_quantities"] == {"AAA": 2.5, "BBB": 1.25}
    assert entered["model_cash"] == marked["model_cash"] == 25
    assert rotated["fixed_weight"]["nav"] == pytest.approx(125 * (1 + 0.5 / 3), **TOL)
    assert rotated["weight_drift"]["nav"] == pytest.approx(150, **TOL)
    assert rotated["booking"]["fixed_pretrade_weights"] == enter.target_weights
    assert rotated["booking"]["drift_pretrade_weights"] == pytest.approx({"AAA": 2/3, "BBB": 1/6, "CASH": 1/6}, **TOL)
    assert rotated["weight_drift"]["weights"] == rotated["fixed_weight"]["weights"] == rotate.target_weights
    assert rotated["model_quantities"] == {"BBB": 3.75}
    assert sold["model_quantities"] == after_sale["model_quantities"] == {}
    assert sold["model_cash"] == after_sale["model_cash"] == pytest.approx(225, **TOL)
    assert sold["fixed_weight"]["nav"] == after_sale["fixed_weight"]["nav"] == pytest.approx(218.75, **TOL)


def test_pending_at_d6_close_and_late_fixture_publication_replays_unchanged(fixture, start, monkeypatch):
    target = {"BBB": 1}
    plan = RebalancePlan(FIRST, "PROCEED", target)
    target["BBB"] = 0
    late = daily_bar_available_at(SECOND) + timedelta(hours=5)
    fixture = replace(fixture, closes=(fixture.closes[0], replace(fixture.closes[1], available_at=late)))
    calls = []
    real_book = research.book_rebalance

    def count_book(state, received_plan, *args):
        calls.append((state, received_plan))
        return real_book(state, received_plan, *args)

    monkeypatch.setattr(research, "book_rebalance", count_book)
    for cutoff in (plan.timing.execution_time, late - timedelta(seconds=1)):
        pending = compare(fixture, start, end=SECOND, plans=(plan,), observed_at=cutoff)
        assert pending["status"] == "pending" and pending["daily"] is None
        assert pending["diagnostics"][0]["code"] == "RESEARCH_EXECUTION_NOT_AVAILABLE"
        assert pending["events"][0]["target_weights"] == {"BBB": 1}
    assert calls == []

    ready = compare(fixture, start, end=SECOND, plans=(plan,), observed_at=late)
    assert ready["status"] == "qualified" and calls == [(start, plan)]
    assert ready["events"] == pending["events"]
    assert ready["daily"][-1]["model_quantities"] == pytest.approx({"BBB": 105}, **TOL)
    assert start.quantities == {"AAA": 50, "BBB": 50} and start.as_of == FIRST

    duplicate = compare(fixture, start, end=SECOND, plans=(plan, plan), observed_at=late)
    assert duplicate["status"] == "blocked" and duplicate["daily"] is None
    assert duplicate["diagnostics"][0]["code"] == "DUPLICATE_RESEARCH_EVENT"
    assert calls == [(start, plan)]


def test_missing_available_price_blocks_before_later_pending_execution(fixture, start, monkeypatch):
    plan = RebalancePlan(FIRST, "HOLD")
    first = replace(fixture.closes[0], prices={"fixture-a": 1})
    broken = replace(fixture, closes=(first, fixture.closes[1]))

    def unexpected_booking(*args):
        pytest.fail("A missing start price must block before execution")

    monkeypatch.setattr(research, "book_rebalance", unexpected_booking)
    result = compare(broken, start, end=SECOND, plans=(plan,), observed_at=plan.timing.execution_time)
    assert result["status"] == "blocked" and result["daily"] is None
    issue, = result["diagnostics"]
    assert (issue["code"], issue["as_of"], issue["ticker"]) == ("MISSING_RESEARCH_PRICE", FIRST.isoformat(), "BBB")


@pytest.mark.parametrize(("updates", "code", "details"), [
    ({"prices": {"fixture-a": 1.1}}, "MISSING_RESEARCH_PRICE", {"ticker": "BBB", "instrument_id": "fixture-b"}),
    ({"prices": {"fixture-a": 1.1, "fixture-b": None}}, "MISSING_RESEARCH_PRICE", {"ticker": "BBB"}),
    ({"price_basis": "adjusted"}, "INCONSISTENT_RESEARCH_PRICE_BASIS", {}),
    ({"currency": "EUR"}, "INCONSISTENT_RESEARCH_PRICE_BASIS", {}),
    ({"event_coverage": None}, "UNKNOWN_RESEARCH_EVENT_COVERAGE", {}),
    ({"event_kind": "delisting"}, "UNSUPPORTED_RESEARCH_EVENT", {"event_kind": "delisting"}),
    ({"available_at": None}, "INVALID_MODEL_OBSERVATION_TIME", {}),
    ({"available_at": datetime(2025, 6, 30, 20, tzinfo=timezone.utc)}, "RESEARCH_CLOSE_BEFORE_FINALITY", {}),
])
def test_bad_close_has_session_diagnostic_and_no_performance(fixture, start, updates, code, details):
    broken = replace(fixture, closes=(fixture.closes[0], replace(fixture.closes[1], **updates), fixture.closes[2]))
    result = compare(broken, start)
    assert result["status"] == "blocked" and result["daily"] is None
    issue, = result["diagnostics"]
    assert issue["as_of"] == SECOND.isoformat() and issue["code"] == code
    assert {field: issue[field] for field in details} == details


def test_missing_expected_session_even_when_no_event_is_scheduled(fixture, start):
    result = compare(replace(fixture, closes=(fixture.closes[0], fixture.closes[2])), start, plans=())
    assert result["status"] == "blocked" and result["daily"] is None
    issue, = result["diagnostics"]
    assert (issue["code"], issue["as_of"]) == ("MISSING_RESEARCH_SESSION", SECOND.isoformat())


def test_wrong_start_basis_and_ambiguous_instrument_mapping_block(fixture, start):
    wrong_basis = compare(fixture, start, quantity_basis="other_unit")
    duplicate = compare(replace(fixture, instruments={"fixture-a": "AAA", "fixture-b": "AAA"}), start)
    for result, code in ((wrong_basis, "INCONSISTENT_RESEARCH_START_BASIS"),
                         (duplicate, "INVALID_RESEARCH_INSTRUMENT")):
        assert result["status"] == "blocked" and result["daily"] is None
        assert result["diagnostics"][0]["code"] == code
