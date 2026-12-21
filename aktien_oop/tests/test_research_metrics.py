"""Synthetic M2.19c.1 evaluation fixtures, without an importer or a strategy call."""
from datetime import date, timedelta
from math import prod, sqrt

import pytest

from aktien_oop.tools import research_metrics as m


@pytest.mark.parametrize("year,start,execution,end,n", [
    (2015, "2014-12-31", "2015-01-02", "2015-12-31", 253),
    (2017, "2016-12-30", "2017-01-03", "2017-12-29", 252),
    (2020, "2019-12-31", "2020-01-02", "2020-12-31", 254),
    (2022, "2021-12-31", "2022-01-03", "2022-12-30", 252),
])
def test_windows(year, start, execution, end, n):
    w = m.study_window(year)
    assert (str(w.sessions[0]), str(w.sessions[-1]), len(w.sessions)) == (start, end, n)
    assert (w.sessions[0] - w.warmup).days >= 800
    assert str(w.schedule[0][1]) == execution
    assert [s.month for s, _ in w.schedule] == [12, *range(1, 12)]
    assert [x.month for _, x in w.schedule] == list(range(1, 13))
    assert all(w.sessions[w.sessions.index(s) + 1] == x for s, x in w.schedule)


def test_return_risk_and_recovery():
    days = tuple(date(2017, 1, 1) + timedelta(days=i) for i in range(4))
    result = m.performance(days, dict(zip(days, [100, 120, 90, 126])))
    assert result["net_return"] == pytest.approx(.26)
    assert result["annualized_return"] == pytest.approx(1.26 ** (365.25 / 3) - 1)
    assert result["max_drawdown"] == -.25
    assert (result["peak"], result["trough"], result["recovered"]) == tuple(map(str, days[1:]))
    assert result["recovery_sessions"] == 1
    mean = .35 / 3
    sd = sqrt(((.2 - mean)**2 + (-.25 - mean)**2 + (.4 - mean)**2) / 2)
    assert result["volatility"] == pytest.approx(sd * sqrt(252))
    assert result["sharpe"] == pytest.approx(mean / sd * sqrt(252))


def test_unrecovered_flat_and_short():
    days = m.study_window(2015).sessions[:3]
    flat = m.performance(days, dict.fromkeys(days, 100))
    assert flat["volatility"] == flat["max_drawdown"] == 0
    assert flat["sharpe"] is flat["trough"] is None
    loss = m.performance(days[:2], dict(zip(days, [100, 50])))
    assert loss["max_drawdown"] == loss["net_return"] == -.5
    assert loss["recovered"] is loss["volatility"] is loss["sharpe"] is None


def test_common_prefix_never_annualizes_or_bridges_gaps():
    w = m.study_window(2022)
    days = w.sessions
    v1 = dict(zip(days, [100, 90, 80]))
    v2 = dict(zip(days, [100, 110, 125, 120]))
    spy = dict.fromkeys(days, 50)
    partial = m.common_prefix(w, v1, v2, spy)
    assert partial["scope"] == "PARTIAL" and partial["end"] == str(days[2])
    assert partial["returns"] == pytest.approx(dict(balanced_v1=-.2, balanced_v2=.25, SPY=0))
    assert "annualized_return" not in partial
    with pytest.raises(ValueError):
        m.common_prefix(w, spy, spy, spy)
    del v2[days[1]]
    with pytest.raises(ValueError):
        m.common_prefix(w, v1, v2, spy)


@pytest.fixture
def evidence():
    return _evidence(["HOLD", "PROCEED", "HOLD", "SELL"] + ["HOLD"] * 8)


def _evidence(actions):
    w = m.study_window(2020)
    identity = dict(dataset_id="fixture", purpose="strategy_research", binding_eligible=False,
                    price_basis=m.HISTORICAL_PRICE_BASIS, quantity_basis=m.HISTORICAL_QUANTITY_BASIS)
    start = dict(session=str(w.sessions[0]), cash=10000, quantities={}, currency="USD", dataset_id="fixture")
    result = dict(identity, stage="B", contract_version="test", status="qualified", profile=dict(name="balanced_v1"),
                  history_start=str(w.first_session), end=str(w.sessions[-1]), start_state=start, final_state=identity,
                  costs=dict(fee_bps=10, slippage_bps=5, cash_yield_annual=0),
                  benchmark="SPY/adjusted_close", regime="^GSPC/provider_close", diagnostics=[], events=[], daily=[])
    spy = dict.fromkeys(w.sessions, 110)
    spy.update(dict(zip(w.sessions, [100, 125, 75, 120])))
    weights, nav = {"CASH": 1}, 10000
    for day in w.sessions:
        booking = None
        for (signal, execution), action in zip(w.schedule, actions):
            if execution != day:
                continue
            target = {"A": .6, "B": .4} if action == "PROCEED" else {}
            result["events"].append(dict(action=action, signal_as_of=str(signal), execution_date=str(day),
                                         execution_status="booked", signal_weights=weights, target_weights=target))
            turnover = int(action == "PROCEED" or action == "SELL" and weights != {"CASH": 1})
            booking = dict(signal_as_of=str(signal), d4_turnover=turnover, pretrade_nav=nav,
                           fees=nav * .001 * turnover, slippage=nav * .0005 * turnover)
            nav -= booking["fees"] + booking["slippage"]
            booking["net_nav"] = nav
            if turnover:
                weights = target or {"CASH": 1}
        result["daily"].append(dict(identity, session=str(day), booking=booking,
                                    weight_drift=dict(weights=weights, nav=nav)))
    return dict(result=result, window=w, spy=spy, sectors={"A": "Tech", "B": " TECH "},
                dataset_id="fixture", contract="test", profile="balanced_v1")


def test_complete_hold_sell_costs_and_benchmark_only_segments(evidence):
    report = m.evaluate(**evidence)
    assert report["status"] == "COMPLETE"
    assert report["actions"] == dict(PROCEED=1, HOLD=10, SELL=1)
    assert report["final_nav"] == pytest.approx(10000 * .9985**2)
    assert report["spy"]["from_execution"] == pytest.approx(110 / 125 - 1)
    assert report["spy"]["primary"]["net_return"] == pytest.approx(.1)
    for name in ("model", "spy"):
        segments = report[name]["segments"]
        assert segments[1][:2] == tuple(map(str, evidence["window"].sessions[1:3]))
        expected = report["model"]["net_return"] if name == "model" else .1
        assert prod(1 + r for _, _, r in segments) - 1 == pytest.approx(expected)
    p = report["portfolio"]
    assert p["costs"] == pytest.approx(15 + 9985 * .0015)
    assert (p["d4"], p["d4_ex_initial"]) == (2, 1)
    assert (p["positions_max"], p["sector_count_max"], p["sector_weight_max"]) == (2, 2, 1)
    assert (p["entries"], p["continuing"], p["exits"]) == (2, 2, 2)


@pytest.mark.parametrize("defect", ["gap", "end", "duplicate", "nan", "zero", "pending", "booking", "wrong_id",
                                     "profile", "binding", "spy", "sector", "start", "diagnostic", "contract",
                                     "cost", "nav", "basis"])
def test_failed_validation_never_reports_return(evidence, defect):
    r = evidence["result"]
    days = r["daily"]
    if defect == "gap":
        days.pop(15)
    elif defect == "end":
        days.pop()
    elif defect == "duplicate":
        days.insert(5, days[5])
    elif defect in ("nan", "zero"):
        days[10]["weight_drift"]["nav"] = float("nan") if defect == "nan" else 0
    elif defect == "pending":
        r["events"][-1]["execution_status"] = "pending"
    elif defect == "booking":
        days[1]["booking"] = None
    elif defect == "cost":
        days[1]["booking"]["fees"] = 1
    elif defect == "nav":
        days[1]["weight_drift"]["nav"] += 1
    elif defect == "basis":
        days[-1]["price_basis"] = "raw"
    elif defect == "wrong_id":
        days[2]["dataset_id"] = "other"
    elif defect == "binding":
        r["binding_eligible"] = True
    elif defect == "spy":
        evidence["spy"].popitem()
    elif defect == "sector":
        evidence["sectors"].clear()
    elif defect == "start":
        r["start_state"]["quantities"] = {"A": 1}
    elif defect == "diagnostic":
        r["diagnostics"].append({"code": "error"})
    else:
        evidence[defect] = "other"
    report = m.evaluate(**evidence)
    assert report["status"] == "FAILED_VALIDATION" and "model" not in report


@pytest.mark.parametrize("events,status", [(0, "BLOCKED_DATA"), (3, "ABORTED")])
def test_blocked_preserves_cause_and_no_year_metrics(evidence, events, status):
    r = evidence["result"]
    r.update(status="blocked", diagnostics=[{"code": "blocked"}], daily=None, events=r["events"][:events])
    report = m.evaluate(**evidence)
    assert report["status"] == status and report["booked"] == events
    assert report["diagnostics"] == r["diagnostics"]
    assert "model" not in report and "final_nav" not in report


def test_drift_through_hold_and_daily_exposure(evidence):
    result, w = evidence["result"], evidence["window"]
    first, last = w.schedule[1][1], w.schedule[3][1]
    fraction = (w.sessions.index(last) - w.sessions.index(first)) / len(w.sessions)
    for event in result["events"][2:4]:
        event["signal_weights"] = {"A": .72, "B": .28}
    for row in result["daily"]:
        if str(w.schedule[2][0]) <= row["session"] < str(last):
            row["weight_drift"]["weights"] = {"A": .72, "B": .28}
    p = m.evaluate(**evidence)["portfolio"]
    assert p["signal_drift_max"] == pytest.approx(.12)
    assert p["positions_mean"] == pytest.approx(2 * fraction)
    assert p["cash_mean"] == pytest.approx(1 - fraction)
    assert p["invested_mean"] == pytest.approx(fraction)
    assert p["cost_fraction"] == pytest.approx((15 + 9985 * .0015) / 10000)


@pytest.mark.parametrize("events", [0, 3])
@pytest.mark.parametrize("status", ["blocked", "pending"])
def test_stopped_result_rejects_daily_and_wrong_count(evidence, events, status):
    r = evidence["result"]
    r.update(status=status, diagnostics=[{"code": "stop"}], events=r["events"][:events])
    report = m.evaluate(**evidence)
    assert (report["status"], report["reason"]) == ("FAILED_VALIDATION", "daily series on stopped run")
    r.update(daily=None, booked=events + 1)
    report = m.evaluate(**evidence)
    assert (report["status"], report["reason"]) == ("FAILED_VALIDATION", "incorrect booking count")


@pytest.mark.parametrize("field,value,reason", [
    ("signal_as_of", "2019-12-31", "invalid event prefix"),
    ("execution_date", "2020-03-03", "invalid event prefix"),
    ("action", "unknown", "invalid event prefix"),
    ("execution_status", "pending", "invalid booking sequence"),
    ("execution_status", "unknown", "invalid booking sequence"),
])
def test_stopped_event_prefix(evidence, field, value, reason):
    r = evidence["result"]
    r.update(status="blocked", diagnostics=[{"code": "stop"}], daily=None, events=r["events"][:3])
    r["events"][1][field] = value
    report = m.evaluate(**evidence)
    assert (report["status"], report["reason"]) == ("FAILED_VALIDATION", reason)


@pytest.mark.parametrize("status", ["blocked", "pending"])
@pytest.mark.parametrize("stop", ["2020-01-02", "2020-01-31", "2020-01-04", "2021-01-04"])
def test_stop_date_without_events(evidence, status, stop):
    r = evidence["result"]
    r.update(status=status, daily=None, events=[], diagnostics=[dict(as_of=stop, code="stop")])
    report = m.evaluate(**evidence)
    assert (report["status"], report["reason"]) == ("FAILED_VALIDATION", "inconsistent stop date")
    r["diagnostics"][0]["as_of"] = str(evidence["window"].sessions[0])
    report = m.evaluate(**evidence)
    assert (report["status"], report["booked"]) == ("BLOCKED_DATA", 0)


def test_blocked_during_warmup(evidence):
    r = evidence["result"]
    r.update(status="blocked", daily=None, events=[], diagnostics=[dict(as_of=r["history_start"], code="stop")])
    assert m.evaluate(**evidence)["status"] == "BLOCKED_DATA"
    for day in ("2017-09-29", "2017-10-07"):
        r["diagnostics"][0]["as_of"] = day
        assert m.evaluate(**evidence)["reason"] == "inconsistent stop date"


def test_pending_on_execution_day(evidence):
    r = evidence["result"]
    r.update(status="pending", daily=None, events=r["events"][:2],
             diagnostics=[dict(as_of="2020-02-03", code="RESEARCH_EXECUTION_NOT_AVAILABLE")])
    r["events"][-1]["execution_status"] = "pending"
    report = m.evaluate(**evidence)
    assert (report["status"], report["source_status"], report["booked"]) == ("ABORTED", "pending", 1)
    r["events"][-1]["execution_status"] = "booked"
    report = m.evaluate(**evidence)
    assert (report["status"], report["reason"]) == ("FAILED_VALIDATION", "inconsistent stop date")


def test_common_prefix_names_more_profiles():
    w = m.study_window(2022)
    days = w.sessions
    a, b, c = (dict(zip(days, levels)) for levels in ([100, 90], [100, 100, 80], [100, 110, 121]))
    spy = dict(zip(days, [50, 55, 60]))
    names = ("balanced_v1", "conservative_v1", "offensive_v1", "SPY")
    partial = m.common_prefix(w, a, b, c, spy, names=names)
    assert (partial["sessions"], partial["end"]) == (2, str(days[1]))
    assert partial["returns"] == pytest.approx(dict(balanced_v1=-.1, conservative_v1=0, offensive_v1=.1, SPY=.1))
    for bad in (names[:3], ("SPY", *names[1:3], "balanced_v1"), ("x", "x", "x", "SPY")):
        with pytest.raises(ValueError, match="comparison names"):
            m.common_prefix(w, a, b, c, spy, names=bad)


def test_regime_phases_hold_then_sell(evidence):
    w, regime = evidence["window"], m.evaluate(**evidence)["regime"]
    x = [x for _, x in w.schedule]
    before = lambda day: w.sessions[w.sessions.index(day) - 1]
    first, second = regime["phases"]
    assert (first["start"], first["end"], first["reentry"]) == (str(x[0]), str(before(x[1])), str(x[1]))
    assert first["actions"] == dict(HOLD=1, SELL=0)
    assert (first["model"], first["worst_vs_start"]) == (0, 0)
    assert first["spy"] == pytest.approx(110 / 125 - 1)
    assert (first["exit_costs"], first["reentry_costs"]) == pytest.approx((0, 15))
    assert (second["start"], second["end"], second["reentry"]) == (str(x[2]), str(w.sessions[-1]), None)
    assert second["actions"] == dict(HOLD=9, SELL=1)
    assert second["closes"] == len(w.sessions) - w.sessions.index(x[2])
    assert second["model"] == second["worst_vs_start"] == pytest.approx(-.0015)
    assert (second["spy"], second["exit_costs"], second["reentry_costs"]) == pytest.approx((0, 9985 * .0015, 0))
    assert (regime["risk_off_signals"], regime["reentries"], regime["open_at_end"]) == (11, 1, True)
    assert regime["spy_gain_phases"] == 0
    assert regime["cash_sessions"] == w.sessions.index(x[1]) + len(w.sessions) - w.sessions.index(x[3])
    assert (regime["exit_costs"], regime["reentry_costs"]) == pytest.approx((9985 * .0015, 15))
    evidence["spy"][before(x[1])] = 150
    assert m.evaluate(**evidence)["regime"]["spy_gain_phases"] == 1


def test_regime_sell_round_trip_and_always_invested():
    evidence = _evidence(["PROCEED", "SELL", "SELL", "PROCEED"] + ["PROCEED"] * 8)
    w, report = evidence["window"], m.evaluate(**evidence)
    x = [x for _, x in w.schedule]
    regime = report["regime"]
    (phase,) = regime["phases"]
    assert (phase["start"], phase["reentry"], phase["actions"]) == (str(x[1]), str(x[3]), dict(HOLD=0, SELL=2))
    assert phase["model"] == phase["worst_vs_start"] == phase["spy"] == 0
    nav = 10000 * .9985
    assert (phase["exit_costs"], phase["reentry_costs"]) == pytest.approx((nav * .0015, nav * .9985 * .0015))
    assert (regime["reentries"], regime["open_at_end"], regime["spy_gain_phases"]) == (1, False, 0)
    assert regime["cash_sessions"] == 1 + w.sessions.index(x[3]) - w.sessions.index(x[1])
    assert report["portfolio"]["d4"] == 11
    invested = m.evaluate(**_evidence(["PROCEED"] * 12))["regime"]
    assert (invested["risk_off_signals"], invested["phases"], invested["cash_sessions"]) == (0, [], 1)
    assert invested["open_at_end"] is False


def test_sell_must_end_in_cash(evidence):
    w, r = evidence["window"], evidence["result"]
    row = r["daily"][w.sessions.index(w.schedule[3][1])]
    row["weight_drift"]["weights"] = {"A": .5, "CASH": .5}
    report = m.evaluate(**evidence)
    assert (report["status"], report["reason"]) == ("FAILED_VALIDATION", "SELL not in cash")
    assert "regime" not in report


@pytest.mark.parametrize("eps,ok", [(5e-11, True), (5e-10, False)])
def test_weight_budget_uses_absolute_tolerance_only(evidence, eps, ok):
    w, r = evidence["window"], evidence["result"]
    row = r["daily"][w.sessions.index(w.schedule[1][1]) + 1]
    row["weight_drift"]["weights"] = {"A": .6, "B": .4 + eps}
    report = m.evaluate(**evidence)
    assert report["status"] == ("COMPLETE" if ok else "FAILED_VALIDATION")
    assert ok or report["reason"] == "weight budget"


@pytest.mark.parametrize("eps,ok", [(5e-11, True), (5e-10, False)])
def test_one_cash_tolerance_for_sell_and_cash_sessions(evidence, eps, ok):
    w, r = evidence["window"], evidence["result"]
    baseline = m.evaluate(**evidence)["regime"]["cash_sessions"]
    near_cash = lambda: {"CASH": 1 - eps, "A": eps}
    r["daily"][1]["weight_drift"]["weights"] = near_cash()
    counted = m.evaluate(**evidence)["regime"]["cash_sessions"]
    assert counted == baseline - (not ok)
    r["daily"][w.sessions.index(w.schedule[3][1])]["weight_drift"]["weights"] = near_cash()
    report = m.evaluate(**evidence)
    if ok:
        assert report["status"] == "COMPLETE" and report["regime"]["cash_sessions"] == baseline
    else:
        assert (report["status"], report["reason"]) == ("FAILED_VALIDATION", "SELL not in cash")


@pytest.mark.parametrize("weights", [{"CASH": 1 - 8e-11, "A": 1.6e-10},
                                     {"CASH": 1, "A": 1.005e-10, "B": -1e-12}])
def test_residual_position_is_not_cash(evidence, weights):
    w, r = evidence["window"], evidence["result"]
    baseline = m.evaluate(**evidence)["regime"]["cash_sessions"]
    r["daily"][1]["weight_drift"]["weights"] = dict(weights)
    assert m.evaluate(**evidence)["regime"]["cash_sessions"] == baseline - 1
    r["daily"][w.sessions.index(w.schedule[3][1])]["weight_drift"]["weights"] = dict(weights)
    report = m.evaluate(**evidence)
    assert (report["status"], report["reason"]) == ("FAILED_VALIDATION", "SELL not in cash")
