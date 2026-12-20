"""Artificial data only. Exercise the fixed sequence through the research entry point."""
from dataclasses import replace
from datetime import date
import json

import pandas as pd
import pytest

from aktien_oop import historical_research as history, strategy_research as research
from aktien_oop.core_calc import CalcParams, balanced_v2_params
from aktien_oop.market_data_validation import daily_bar_available_at, trading_calendar
from aktien_oop.portfolio_accounting import PortfolioState
from aktien_oop.tools import build_sp500_sequence as builder
from aktien_oop.tools import sharadar_pilot as p


START = date(2020, 10, 30)
END = date(2021, 1, 4)
PARAMS = CalcParams("", "800d", True, 63, 10, rebalance="monthly", friction_eps=0)
NAMES = {"AIV", "TSLA", "PFE", "VTRS", "NEW"}


def fixture_dataset(tmp_path, monkeypatch, spins, *, stale_december=False):
    days = list(trading_calendar("XNYS", p.START, builder.END, "test")
                .sessions_in_range(p.START, builder.END).strftime("%Y-%m-%d"))
    bars = {t: {d: (10, 10) for d in days if t != "NEW" or d >= "2020-09-24"}
            for t in NAMES | {"SPY", "^GSPC"}}
    proofs = {}
    for i, (signal, _) in enumerate(builder.DATES):
        members = NAMES - ({"TSLA"} if i < 2 else {"AIV"})
        proofs[signal] = [p.digest(p.json_bytes(sorted(members))), str(i) * 64, i]
    if stale_december:
        # Pin a valid file containing November's membership digest for December.
        proofs["2020-12-31"][0] = proofs["2020-11-30"][0]
    proof = p.json_bytes(dict(signals=proofs, late={"NEW": "2020-09-24"}, spins=spins,
                              changes=[("2020-12-21", "added", "TSLA"), ("2020-12-21", "removed", "AIV")]))
    key, files = builder.package_files({t: {"sector": "test"} for t in NAMES}, days, bars, p.digest(proof))
    files["sequence.json"] = proof
    for name, data in files.items():
        (tmp_path / name).write_bytes(data)
    for module in (history, research):
        monkeypatch.setattr(module, "SEQUENCE_ID", key)
    monkeypatch.setattr(history, "SEQUENCE_HASH", p.digest(proof))
    monkeypatch.setattr(history, "SEQUENCE_REVIEW", replace(history.SEQUENCE_REVIEW, dataset_id=key,
                                                          evidence=p.digest(proof)))
    return history.sequence_dataset(tmp_path)


def replay(dataset, monkeypatch, targets, **options):
    calls = []

    def calculate(universe, params, prices, sectors, **previous):
        frame = prices()
        assert set(universe) == set(frame) == set(sectors(None))
        assert str(frame.index[-1].date()) == params.as_of
        calls.append((set(universe), previous["prev_holdings"]))
        target = {targets[len(calls) - 1]: 1.0}
        scores = pd.Series(dtype=float)
        scores.attrs["candidate_weights"] = target
        return target, scores

    monkeypatch.setattr(research, "calculate_portfolio", calculate)
    state = history.HistoricalState(dataset.dataset_id, PortfolioState(START, "USD", 10000, {}))
    args = dict(history_start=date.fromisoformat(p.START), end=END, observed_at=daily_bar_available_at(END),
                quantity_basis=history.HISTORICAL_QUANTITY_BASIS, params=PARAMS, sectors=None,
                profile=research.ResearchProfile("fixture", False, "HOLD", 200))
    return research.run_stage_b(dataset, state, **(args | options)), calls


SPINS = [("PFE", "2020-11-17"), ("AIV", "2020-12-15")]


def test_stale_membership_digest_blocks_before_signal_calculation(tmp_path, monkeypatch):
    dataset = fixture_dataset(tmp_path, monkeypatch, SPINS, stale_december=True)
    result, calls = replay(dataset, monkeypatch, ["VTRS"] * 3)
    assert result["status"] == "blocked" and not calls
    assert result["daily"] is result["final_state"] is None
    issue = result["diagnostics"][0]
    assert (issue["code"], issue["as_of"]) == ("RESEARCH_MEMBERSHIP_MISMATCH", "2020-12-31")


def test_sequence_package_blocked_in_stage_a(tmp_path, monkeypatch):
    dataset = fixture_dataset(tmp_path, monkeypatch, SPINS)
    state = history.HistoricalState(dataset.dataset_id, PortfolioState(START, "USD", 10000, {}))
    result = research.compare_stage_a(
        dataset, state, end=END, plans=(), quantity_basis=history.HISTORICAL_QUANTITY_BASIS,
        observed_at=daily_bar_available_at(END),
    )
    assert result["status"] == "blocked" and result["daily"] is None and not result["events"]
    issue = result["diagnostics"][0]
    assert (issue["code"], issue["field"]) == ("INVALID_RESEARCH_SEQUENCE", "review/start_state")


def test_sequence_signal_inputs_and_confirmed_state(tmp_path, monkeypatch):
    dataset = fixture_dataset(tmp_path, monkeypatch, SPINS)
    result, calls = replay(dataset, monkeypatch, ["VTRS", "VTRS", "TSLA"])
    assert result["status"] == "qualified", result["diagnostics"]
    assert calls == [(NAMES - {"TSLA"}, []), (NAMES - {"TSLA", "PFE"}, ["VTRS"]),
                     (NAMES - {"AIV", "PFE"}, ["VTRS"])]
    assert [e["universe"]["action_rows"] for e in result["events"]] == [0, 1, 2]
    assert [(e["signal_as_of"], e["execution_date"]) for e in result["events"]] == list(builder.DATES)
    assert result["final_state"]["dataset_id"] == dataset.dataset_id
    assert set(result["daily"][-1]["model_quantities"]) == {"TSLA"}
    assert result["point_in_time_verified"] is result["binding_eligible"] is False


@pytest.mark.parametrize("ticker,spins,day,code", [
    ("PFE", SPINS, "2020-11-17", "UNRESOLVED_HELD_RESEARCH_EVENT"),
    ("AIV", SPINS, "2020-12-15", "UNRESOLVED_HELD_RESEARCH_EVENT"),
    ("AIV", [], "2020-12-21", "RESEARCH_MEMBERSHIP_EXIT"),
    ("VTRS", [("VTRS", "2020-11-02")], "2020-11-02", "UNRESOLVED_HELD_RESEARCH_EVENT"),
])
@pytest.mark.parametrize("v2", [False, True])
def test_stop_before_mark_or_booking(tmp_path, monkeypatch, ticker, spins, day, code, v2):
    dataset = fixture_dataset(tmp_path, monkeypatch, spins)
    original = research._model_close

    def before_boundary(row, *args):
        assert str(row.session) < day
        return original(row, *args)

    monkeypatch.setattr(research, "_model_close", before_boundary)
    options = {}
    if v2:
        monkeypatch.setattr(research, "regime_above_sma", lambda *_: (True, []))
        options.update(profile=research.BALANCED_V2_PROFILE, params=balanced_v2_params("", adjusted=True))
    result, _ = replay(dataset, monkeypatch, [ticker] * 3, **options)
    assert result["status"] == "blocked" and result["daily"] is result["final_state"] is None
    issue = result["diagnostics"][0]
    assert (issue["code"], issue["as_of"], issue["ticker"]) == (code, day, ticker)


@pytest.mark.parametrize("fault,code", [
    ("proof", "PACKAGE_HASH_MISMATCH"), ("review", "INVALID_RESEARCH_SEQUENCE"),
    ("starts", "INVALID_RESEARCH_HISTORY_START"), ("weekly", "INVALID_RESEARCH_SEQUENCE"),
    ("future", "INVALID_RESEARCH_TARGET"),
])
def test_sequence_binding(tmp_path, monkeypatch, fault, code):
    dataset = fixture_dataset(tmp_path, monkeypatch, SPINS)
    params = PARAMS
    if fault == "proof":
        (tmp_path / "sequence.json").write_bytes(b"{}")
    elif fault == "review":
        dataset = replace(dataset, review=replace(dataset.review, evidence="unbound"))
    elif fault == "starts":
        dataset = replace(dataset, history_starts=None)
    elif fault == "weekly":
        params = replace(params, rebalance="weekly")
    result, _ = replay(dataset, monkeypatch, ["TSLA"], params=params)
    assert result["status"] == "blocked" and result["diagnostics"][0]["code"] == code


def test_vendor_identity_requires_paired_alias_and_price_bridge():
    meta = {"VTRS": {"permaticker": "168145", "relatedtickers": "MYL"}}
    bars = {"VTRS": {"2020-11-16": 10, "2020-11-17": 11}}
    events = [("2020-11-17", "tickerchangefrom", "VTRS", "MYL", ""),
              ("2020-11-17", "tickerchangeto", "VTRS", "VTRS", ""),
              ("2020-11-17", "spunofffrom", "VTRS", "PFE", "0.124079")]
    builder.check_identity(meta, events, bars)
    with pytest.raises(ValueError, match="links"):
        builder.check_identity(meta, events[1:], bars)
    with pytest.raises(ValueError, match="identity"):
        builder.check_identity(meta | {"MYL": meta["VTRS"]}, events, bars)
    with pytest.raises(ValueError, match="bridge"):
        builder.check_identity(meta, events, {"VTRS": {}})


@pytest.mark.parametrize("keep_source", [True, False])
def test_rehashed_union_cannot_reuse_sequence_attestation(tmp_path, monkeypatch, keep_source):
    dataset = fixture_dataset(tmp_path, monkeypatch, SPINS)
    universe = tmp_path / "universe.json"
    universe.write_bytes(p.json_bytes(dict(as_of=str(START), tickers=sorted(NAMES))))
    manifest = tmp_path / "manifest.json"
    contents = json.loads(manifest.read_bytes())
    contents["sha256"]["universe.json"] = p.digest(universe.read_bytes())
    if not keep_source:
        contents["source"] = "fixture"
    key = contents["dataset_id"] = p.compute_dataset_id(contents)
    manifest.write_bytes(p.json_bytes(contents))
    review = replace(dataset.review, dataset_id=key, evidence="generic" if keep_source else dataset.review.evidence)
    dataset = replace(dataset, dataset_id=key, review=review,
                      history_starts=replace(dataset.history_starts, dataset_id=key))
    result, calls = replay(dataset, monkeypatch, ["TSLA"] * 3)
    assert not calls and result["status"] == "blocked"
    assert result["diagnostics"][0]["code"] == "INVALID_RESEARCH_SEQUENCE"


def test_membership_replay_requires_december_reconciliation(monkeypatch):
    baseline = {str(i) for i in range(504)} | {"AIV"}
    anchor = [dict(date=p.SNAPSHOT, action="historical", ticker=t) for t in baseline]
    changes = [dict(date="2020-12-21", action="removed", ticker="AIV"),
               dict(date="2020-12-21", action="added", ticker="TSLA")]
    december = [dict(date="2020-12-31", action="historical", ticker=t)
                for t in baseline - {"AIV"} | {"TSLA"}]
    rows = anchor + changes + december
    monkeypatch.setattr(p, "rows", lambda *_: rows)
    views, _ = builder.snapshots(None, baseline)
    assert views["2020-11-30"] == baseline
    assert views["2020-12-31"] == baseline - {"AIV"} | {"TSLA"}
    for rows in (anchor + changes, anchor + december, anchor + changes * 2 + december):
        with pytest.raises(ValueError):
            builder.snapshots(None, baseline)


@pytest.mark.parametrize("stop", [None, "terminal", "spin", "gap", "weekly", "released",
                                  "changed", "missing", "other_date", "other_spin", "exit", "end",
                                  "b1_review", "b2_review"])
def test_year_sequence_holding_tail_and_stops(tmp_path, monkeypatch, stop):
    end = history.YEAR_REVIEW.end
    days = list(trading_calendar("XNYS", p.START, end, "test")
                .sessions_in_range(p.START, end).strftime("%Y-%m-%d"))
    names = NAMES | {"EXIT", "ENTRY"}
    bars = {t: {d: (10, 10) for d in days if not (
        (t == "NEW" and d < "2020-09-24") or (t == "EXIT" and d > "2021-01-15") or
        (t == "EXIT" and stop == "gap" and d == "2021-01-14"))}
        for t in names | {"SPY", "^GSPC"}}
    anchor = names - {"TSLA", "ENTRY"}
    proofs = {}
    for i, (signal, _) in enumerate(builder.ANNUAL):
        members = anchor.copy()
        if i >= 2:
            members = members - {"AIV"} | {"TSLA"}
        if i >= 3:
            members = members - {"EXIT"} | {"ENTRY"}
        proofs[signal] = [p.digest(p.json_bytes(sorted(members))), "a" * 64, i]
    spins = [("PFE", "2021-10-12")]
    if stop == "other_spin":
        spins.append(("PFE", "2021-10-14"))
    proof = p.json_bytes(dict(signals=proofs, anchor=sorted(anchor), late={"NEW": "2020-09-24"},
                              ends={"EXIT": "2021-01-15"}, spins=spins,
                              changes=[("2020-12-21", "added", "TSLA"), ("2020-12-21", "removed", "AIV"),
                                       ("2021-01-21", "added", "ENTRY"), ("2021-01-21", "removed", "EXIT")]))
    key, files = builder.package_files({t: {"sector": "test"} for t in names}, days, bars,
                                       p.digest(proof), annual=True)
    for name, data in (files | {"sequence.json": proof}).items():
        (tmp_path / name).write_bytes(data)
    for module in (history, research):
        monkeypatch.setattr(module, "YEAR_ID", key)
    monkeypatch.setattr(history, "YEAR_HASH", p.digest(proof))
    monkeypatch.setattr(history, "YEAR_REVIEW", replace(history.YEAR_REVIEW, dataset_id=key, evidence=p.digest(proof)))
    ds = history.sequence_dataset(tmp_path, annual=True)
    targets = ["EXIT" if stop == "terminal" else "PFE" if stop == "spin" else "VTRS"] * 12
    if stop in ("released", "changed", "missing", "other_date", "other_spin", "exit", "end", "b1_review"):
        spin = p.json_bytes(dict(dataset_id=key, sequence_sha256=p.digest(proof), contract="M2.19b/B/2",
                                 released=[dict(parent="PFE", date="2021-10-11" if stop == "other_date"
                                                else "2021-10-12")]))
        for module in (history, research):
            monkeypatch.setattr(module, "SPIN_HASH", p.digest(spin))
        ds = history.sequence_dataset(tmp_path, annual=True, spin_proof_dir=tmp_path)
        if stop != "missing":
            (tmp_path / "spins.json").write_bytes(spin if stop != "changed" else spin[:-1])
        targets = [{"exit": "AIV", "end": "EXIT"}.get(stop, "PFE")] * 12
    if stop == "b1_review":  # B/2 sidecar with the B/1 contract
        ds = replace(ds, review=history.YEAR_REVIEW)
    elif stop == "b2_review":  # B/2 contract without the sidecar
        ds = replace(ds, review=history.year_review(True))
    params = replace(PARAMS, rebalance="weekly") if stop == "weekly" else PARAMS
    result, calls = replay(ds, monkeypatch, targets, end=end, observed_at=daily_bar_available_at(end), params=params)
    if stop == "released":
        assert result["status"] == "qualified" and result["contract_version"] == "M2.19b/B/2"
        assert result["adjustment_review"]["spins_sha256"] == p.digest(spin)
        assert list(result["adjustment_review"]["event_kinds"]) == ["dividend", "split", "spinoff"]
        before, during = [x for x in result["daily"] if x["session"] in ("2021-10-11", "2021-10-12")]
        assert not during["booking"] and during["model_cash"] == before["model_cash"]
        assert during["model_quantities"] == before["model_quantities"]
        assert during["weight_drift"]["nav"] == before["weight_drift"]["nav"]
    elif stop:
        assert result["status"] == "blocked" and result["daily"] is result["final_state"] is None
        issue = result["diagnostics"][0]
        if stop in ("terminal", "spin"):
            assert issue["code"] == "UNRESOLVED_HELD_RESEARCH_EVENT"
            assert issue["as_of"] == ("2021-01-15" if stop == "terminal" else "2021-10-12")
        elif stop in ("changed", "missing", "other_date"):
            assert not calls
            assert issue["code"] == {"changed": "PACKAGE_HASH_MISMATCH", "missing": "PACKAGE_FILE_MISSING",
                                     "other_date": "INVALID_RESEARCH_SPIN_PROOF"}[stop]
        elif stop in ("other_spin", "exit", "end"):
            assert issue["code"] == ("RESEARCH_MEMBERSHIP_EXIT" if stop == "exit"
                                      else "UNRESOLVED_HELD_RESEARCH_EVENT")
            assert issue["as_of"] == {"other_spin": "2021-10-14", "exit": "2020-12-21", "end": "2021-01-15"}[stop]
        else:
            assert not calls
            assert issue["code"] == {"gap": "PACKAGE_MISSING_PRICE",
                                     "b2_review": "UNSUPPORTED_RESEARCH_EVENT"}.get(stop, "INVALID_RESEARCH_SEQUENCE")
        return
    else:
        assert result["status"] == "qualified" and result["contract_version"] == "M2.19b/B/1"
        assert list(result["adjustment_review"]["event_kinds"]) == ["dividend", "split"]
        assert "spins_sha256" not in result["adjustment_review"]
    assert len(calls) == 12 and "ENTRY" not in calls[2][0] and "ENTRY" in calls[3][0]
    assert "EXIT" in calls[2][0] and "EXIT" not in calls[3][0]
    assert result["events"][-1]["execution_date"] == "2021-10-01"
    assert result["daily"][-1]["session"] == "2021-10-29"
    assert not any(row["booking"] for row in result["daily"] if row["session"] > "2021-10-01")
