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


def replay(dataset, monkeypatch, targets, *, start=START, **options):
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
    state = history.HistoricalState(dataset.dataset_id, PortfolioState(start, "USD", 10000, {}))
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


@pytest.mark.parametrize("opening,closing,valuation", [(10, 8, "open"), (8, 10, "close"), (10, 10, None)])
def test_study_spin_evidence_uses_only_eligible_dates(opening, closing, valuation):
    from aktien_oop.tools.qualify_sp500_spins import qualify
    day = "2015-03-02"
    seq = dict(anchor_date="2014-12-31", spins=[("A", "2014-10-01"), ("A", day)])
    actions = [dict(date=day, action=k, ticker=t, contraticker=c, value=v) for k, t, c, v in (
        ("spinoff", "A", "B", "0.5"), ("spunofffrom", "B", "A", "0.5"), ("spinoffdividend", "A", "B", "5"))]
    meta = [dict(ticker=t, currency="USD", firstpricedate="2014-01-01", lastpricedate="2016-01-01",
                 permaticker=str(i)) for i, t in enumerate("AB", 1)]
    bars = [dict(ticker="A", date="2015-02-27", close=100, closeunadj=100, closeadj=95),
            dict(ticker="A", date=day, close=95, closeunadj=95, closeadj=95),
            dict(ticker="B", date=day, open=opening, close=closing, closeunadj=closing)]
    proof = qualify(seq, actions, meta, bars, study_id="synthetic")
    assert proof["dataset_id"] == "synthetic" and proof["sequence_sha256"] == p.digest(p.json_bytes(seq))
    assert proof["contract"] == history.STUDY_CONTRACT
    item, = proof["blocked"] + proof["released"]
    assert item["date"] == day and item.get("valuation") == valuation
    assert bool(proof["released"]) == bool(valuation)


@pytest.mark.parametrize("fault", ["multiple", "missing", "parent", "child", "concurrent"])
def test_study_complex_spins_never_release_on_price_match(fault):
    from aktien_oop.tools.qualify_sp500_spins import qualify
    day = "2017-01-03"
    seq = dict(anchor_date="2016-12-30", spins=[("A", day)])
    actions = [dict(date=day, action=k, ticker=t, contraticker=c, value=v) for k, t, c, v in (
        ("spinoff", "A", "B", "0.5"), ("spunofffrom", "B", "A", "0.5"), ("spinoffdividend", "A", "B", "5"))]
    if fault == "multiple":
        actions.append(dict(actions[0], contraticker="C"))
    elif fault == "missing":
        actions = actions[-1:]
    elif fault == "concurrent":
        actions.append(dict(actions[0], action="dividend"))
    bars = [dict(ticker="A", date="2016-12-30", close=100, closeunadj=100, closeadj=95),
            dict(ticker="A", date=day, close=95, closeunadj=190 if fault == "parent" else 95, closeadj=95),
            dict(ticker="B", date=day, open=10, close=8, closeunadj=16 if fault == "child" else 8)]
    proof = qualify(seq, actions, [{"ticker": "B"}], bars, study_id="synthetic")
    assert not proof["released"]
    item, = proof["blocked"]
    assert (item["parent"], item["date"]) == ("A", day)
    assert item["reason"] == (fault + " price basis" if fault in ("parent", "child")
                              else "not a single isolated distribution")


def test_study_role_hash_keeps_terminal_and_alias_checks(monkeypatch):
    start, day = "2014-10-01", "2017-01-03"
    bars = {"A": {start: 1, day: 2}, "B": {day: 1}}
    roles = [(start, "dividend", "A", "", "1"), (day, "delisted", "A", "", ""),
             (day, "mergerfrom", "B", "A", ""), (day, "mergerto", "A", "B", "")]
    monkeypatch.setitem(builder.STUDY_ROLE_HASHES, start, p.digest(p.json_bytes(roles)))
    assert builder.study_roles(roles, {"A": day}, bars, start) == []
    with pytest.raises(ValueError, match="delistings"):
        builder.study_roles(roles, {}, bars, start)
    with pytest.raises(ValueError, match="merger predecessor"):
        builder.study_roles(roles[:-1], {"A": day}, bars, start)
    with pytest.raises(ValueError, match="unreviewed study roles"):
        builder.study_roles(roles[1:], {"A": day}, bars, start)
    with pytest.raises(ValueError, match="unpaired terminal"):
        builder.study_roles(roles + [(day, "acquisitionby", "A", "B", "")], {"A": day}, bars, start)
    with pytest.raises(ValueError, match="Unknown action"):
        builder.study_actions(roles + [(day, "unknown", "A", "", "")], {"A": day}, bars, start, set(bars))


def test_study_builder_quarter_checks_and_union(tmp_path, monkeypatch):
    # Synthetic local archives, including an intramonth member and a December change after the last signal.
    from zipfile import ZipFile
    root = tmp_path / "data"
    raw = root / "raw/2026-12-17"
    raw.mkdir(parents=True)
    records = [("2014-09-30", "historical", "A"), ("2014-12-31", "historical", "A"),
               ("2015-01-05", "added", "B"), ("2015-01-09", "removed", "B"),
               ("2015-03-31", "historical", "A"), ("2015-06-30", "historical", "A"),
               ("2015-09-30", "historical", "A"), ("2015-12-11", "added", "C"),
               ("2015-12-31", "historical", "A"), ("2015-12-31", "historical", "C")]
    w = history.study_window(2015)
    days = trading_calendar("XNYS", w.first_session, w.sessions[-1], "test").sessions_in_range(
        w.first_session, w.sessions[-1]).strftime("%Y-%m-%d")
    inventory = []

    def archive(table, rows):
        path = raw / (table + ".csv.zip")
        with ZipFile(path, "w") as stream:
            stream.writestr(table + ".csv", p.csv_bytes(rows))
        inventory.append(f"{p.digest(path.read_bytes())}  {path.name}")

    archive("sp500", [("date", "action", "ticker"), *records])
    archive("actions", [("date", "action", "ticker", "contraticker", "value")])
    archive("tickers", [("ticker", "table", "permaticker", "currency", "sector", "firstpricedate", "lastpricedate"),
                        *((t, "stocks", i, "USD", "Tech", days[0], days[-1]) for i, t in enumerate("ABC", 1))])
    for table, tickers in (("stocks", "ABC"), ("funds", ("SPY", "^GSPC"))):
        archive(table, [("ticker", "date", "close", "closeadj", "closeunadj"),
                        *((t, d, 10, 10, 10) for t in tickers for d in days)])
    data = "\n".join(inventory).encode()
    (raw / "SHA256SUMS").write_bytes(data)
    monkeypatch.setattr(p, "INVENTORY", p.digest(data))
    original = builder.qualify

    def inspect(path, **kwargs):
        pin = history.StudyPin(2015, json.loads((path / "manifest.json").read_bytes())["dataset_id"],
                               p.digest((path / "sequence.json").read_bytes()), p.digest((path / "spins.json").read_bytes()))
        monkeypatch.setattr(history, "STUDY_PINS", (pin,))
        return original(path, **kwargs)

    monkeypatch.setattr(builder, "qualify", inspect)
    builder.build(root, study_year=2015)
    dest = root / "M2.19c-sp500-2015-v1"
    assert json.loads((dest / "universe.json").read_bytes())["tickers"] == ["A", "B", "C"]
    assert json.loads((dest / "sequence.json").read_bytes())["anchor"] == ["A"]
    # Factor failures must stop even before a pin lookup, leaving existing packages untouched.
    before = {f.name: f.read_bytes() for f in dest.iterdir()}
    read_prices = builder.prices

    def inconsistent(*args, **kwargs):
        bars = read_prices(*args, **kwargs)
        bars["A"][days[-1]] = (10, 11, 10)
        return bars

    with monkeypatch.context() as patch:
        patch.setattr(builder, "qualify", lambda *a, **kw: pytest.fail("accepted inconsistent factors"))
        patch.setattr(builder, "prices", inconsistent)
        with pytest.raises(ValueError, match="BLOCKED_DATA.*Adjusted factor mismatch"):
            builder.build(root, study_year=2015)
    assert before == {f.name: f.read_bytes() for f in dest.iterdir()}
    dates = [(str(s), str(x)) for s, x in w.schedule]
    for missing, reason in [(5, "missing quarter"), (9, "quarter-end cross-check"), (3, "quarter-end cross-check")]:
        rows = [dict(date=d, action=k, ticker=t) for i, (d, k, t) in enumerate(records) if i != missing]
        monkeypatch.setattr(p, "rows", lambda *_: rows)
        with pytest.raises(ValueError, match=reason):
            builder.snapshots(None, None, dates, days[-1], study_year=2015)


@pytest.mark.parametrize("year", [2017, 2022])
def test_study_weekend_confirmation_never_enters_selection(monkeypatch, year):
    w = history.study_window(year)
    dates = [(str(s), str(x)) for s, x in w.schedule]
    anchor, closing = f"{year-1}-09-30", f"{year}-12-31"
    records = [(anchor, "added", "A"), (anchor, "removed", "OLD"),
               (anchor, "historical", "A"), (f"{year-1}-12-31", "historical", "A"),
               *((f"{year}-{md}", "historical", "A") for md in ("03-31", "06-30", "09-30")),
               (f"{year}-12-15", "removed", "A"), (f"{year}-12-15", "added", "B"),
               (closing, "historical", "B")]
    monkeypatch.setattr(p, "rows", lambda *_: [dict(date=d, action=k, ticker=t) for d, k, t in records])

    def replay_changes():
        return builder.snapshots(None, None, dates, str(w.sessions[-1]), study_year=year)

    views, changes = replay_changes()
    assert list(views.values()) == [{"A"}] * 12
    assert sorted(changes) == sorted(records[-3:-1])
    records[-1] = (closing, "historical", "A")
    with pytest.raises(ValueError, match="final weekend snapshot"):
        replay_changes()
    records.append((closing, "added", "A"))
    with pytest.raises(ValueError, match="post-close change"):
        replay_changes()
    records.pop()
    records[0] = (anchor, "added", "B")
    with pytest.raises(ValueError, match="anchor change"):
        replay_changes()


def study_fixture(path, monkeypatch, year, fault=None):
    w = history.study_window(year)
    first, end = w.first_session, w.sessions[-1]
    days = list(trading_calendar("XNYS", first, end, "test")
                .sessions_in_range(first, end).strftime("%Y-%m-%d"))
    names = {"KEEP", "EXIT", "ENTRY", "PARENT"}
    anchor = names - {"ENTRY"}
    entry, exit_day, spin = map(str, (w.sessions[5], w.sessions[35], w.sessions[-2]))
    bars = {t: {d: (10, 10) for d in days if not (
        t == "EXIT" and (d < days[10] or fault != "exit" and d >= exit_day or fault == "gap" and d == days[15]))}
        for t in names | {"SPY", "^GSPC"}}
    proofs = {}
    for signal, _ in w.schedule:
        members = anchor.copy()
        if str(signal) >= entry:
            members.add("ENTRY")
        if str(signal) >= exit_day:
            members.remove("EXIT")
        proofs[str(signal)] = [p.digest(p.json_bytes(sorted(members))), "a" * 64, 0]
    if fault == "missing signal":
        proofs.popitem()
    evidence = p.json_bytes(dict(anchor=sorted(anchor), anchor_date=str(w.sessions[0]),
                                 changes=[(entry, "added", "ENTRY"), (exit_day, "removed", "EXIT")],
                                 late={"EXIT": days[10]}, ends={} if fault == "exit" else {"EXIT": str(w.sessions[34])},
                                 spins=[("PARENT", spin), ("KEEP", str(w.sessions[-3]))], signals=proofs))
    digest = p.digest(evidence)
    key, files = builder.package_files({t: {"sector": "Tech"} for t in names}, days, bars, digest, window=w)
    released = [dict(parent="KEEP", date=str(w.sessions[-3]))]
    blocked = [dict(parent="PARENT", date=spin)]
    proof = p.json_bytes(dict(dataset_id=key, sequence_sha256=digest, contract=history.STUDY_CONTRACT,
                              released=released, blocked=[] if fault == "incomplete" else blocked))
    for name, data in (files | {"sequence.json": evidence, "spins.json": proof}).items():
        (path / name).write_bytes(data)
    pin = history.StudyPin(year, key, digest, p.digest(proof))
    monkeypatch.setattr(history, "STUDY_PINS", (pin,))
    return w, history.sequence_dataset(path, study_year=year)


def study_replay(ds, w, monkeypatch, target="KEEP", **kwargs):
    return replay(ds, monkeypatch, [target] * 12, start=w.sessions[0], history_start=w.first_session,
                  end=w.sessions[-1], observed_at=daily_bar_available_at(w.sessions[-1]), **kwargs)


@pytest.mark.parametrize("year", history.YEARS)
def test_study_synthetic_schedule_membership_and_tail(tmp_path, monkeypatch, year):
    w, ds = study_fixture(tmp_path, monkeypatch, year)
    result, calls = study_replay(ds, w, monkeypatch)
    assert result["status"] == "qualified", result["diagnostics"]
    assert result["contract_version"] == "M2.19c/B/2" and result["union_size"] == 4
    assert result["adjustment_review"]["spins_sha256"] == history.STUDY_PINS[0].spin_hash
    assert [len(names) for names, _ in calls] == [3, 4] + [3] * 10
    assert "ENTRY" not in calls[0][0] and "EXIT" not in calls[2][0]
    assert [(e["signal_as_of"], e["execution_date"]) for e in result["events"]] == [
        (str(s), str(x)) for s, x in w.schedule]
    assert [r["session"] for r in result["daily"]] == list(map(str, w.sessions))
    assert not any(r["booking"] for r in result["daily"] if r["session"] > str(w.schedule[-1][1]))
    assert result["daily"][-1]["model_quantities"] == result["daily"][-4]["model_quantities"]


@pytest.mark.parametrize("fault,code", [
    ("gap", "PACKAGE_MISSING_PRICE"), ("missing signal", "INVALID_RESEARCH_SEQUENCE"),
    ("incomplete", "INVALID_RESEARCH_SPIN_PROOF"), ("spins.json", "PACKAGE_HASH_MISMATCH"),
    ("sequence.json", "PACKAGE_HASH_MISMATCH"), ("weekly", "INVALID_RESEARCH_SEQUENCE"),
    ("unregistered", "UNSUPPORTED_RESEARCH_EVENT"), ("future", "INVALID_RESEARCH_TARGET"),
    ("terminal", "UNRESOLVED_HELD_RESEARCH_EVENT"), ("tail", "UNRESOLVED_HELD_RESEARCH_EVENT"),
])
def test_study_strict_binding_and_stops(tmp_path, monkeypatch, fault, code):
    w, ds = study_fixture(tmp_path, monkeypatch, 2017, fault)
    if fault.endswith(".json"):
        (tmp_path / fault).write_bytes(b"{}")
    if fault == "unregistered":
        monkeypatch.setattr(history, "STUDY_PINS", ())
    params = replace(PARAMS, rebalance="weekly") if fault == "weekly" else PARAMS
    target = {"terminal": "EXIT", "tail": "PARENT", "future": "ENTRY"}.get(fault, "KEEP")
    result, calls = study_replay(ds, w, monkeypatch, target, params=params)
    assert result["status"] == "blocked" and result["daily"] is None
    issue = result["diagnostics"][0]
    assert issue["code"] == code
    if fault in ("terminal", "tail"):
        assert issue["as_of"] == str(w.sessions[34 if fault == "terminal" else -2])
    elif fault != "future":
        assert not calls


def test_study_held_exit_even_with_continuous_prices(tmp_path, monkeypatch):
    w, ds = study_fixture(tmp_path, monkeypatch, 2017, "exit")
    result, calls = study_replay(ds, w, monkeypatch, "EXIT")
    assert result["status"] == "blocked" and result["daily"] is None
    issue = result["diagnostics"][0]
    assert (issue["code"], issue["as_of"], issue["ticker"]) == (
        "RESEARCH_MEMBERSHIP_EXIT", str(w.sessions[35]), "EXIT")
    assert len(calls) == len(result["events"]) == 2
    assert "EXIT" in calls[-1][1]


@pytest.mark.parametrize("collision", ["year", "dataset_id"])
def test_study_pin_ambiguity_fails_both_lookups(tmp_path, monkeypatch, collision):
    first = history.StudyPin(2015, "a", "seq", "spin")
    second = history.StudyPin(2017, "b", "seq2", "spin2")
    second = replace(second, **{collision: getattr(first, collision)})
    monkeypatch.setattr(history, "STUDY_PINS", (first, second))
    with pytest.raises(ValueError, match="ambiguous study"):
        history.sequence_dataset(tmp_path, study_year=2015)
    with pytest.raises(ValueError, match="ambiguous study"):
        history.study_pin("a")


def test_study_registry_excludes_failed_factor_audit(tmp_path):
    assert sorted(pin.year for pin in history.STUDY_PINS) == [2017, 2020, 2022]
    with pytest.raises(ValueError, match="unapproved"):
        history.sequence_dataset(tmp_path, study_year=2015)
    for pin in history.STUDY_PINS:
        assert history.study_pin(pin.dataset_id) == pin
        assert pin.dataset_id.startswith("sha256:")
        for value in (pin.dataset_id[7:], pin.sequence_hash, pin.spin_hash):
            assert len(value) == 64 and bytes.fromhex(value).hex() == value


def test_study_explicit_admission_and_stage_a(tmp_path, monkeypatch):
    monkeypatch.setattr(history, "STUDY_PINS", ())
    with pytest.raises(ValueError, match="unapproved"):
        history.sequence_dataset(tmp_path, study_year=2015)
    with pytest.raises(ValueError, match="unplanned year"):
        history.sequence_dataset(tmp_path, study_year=2016)
    w, ds = study_fixture(tmp_path, monkeypatch, 2015)
    with pytest.raises(ValueError, match="ambiguous"):
        history.sequence_dataset(tmp_path, study_year=2015, annual=True)
    state = history.HistoricalState(ds.dataset_id, PortfolioState(w.sessions[0], "USD", 10000, {}))
    result = research.compare_stage_a(ds, state, end=w.sessions[-1], plans=(),
                                      quantity_basis=history.HISTORICAL_QUANTITY_BASIS,
                                      observed_at=daily_bar_available_at(w.sessions[-1]))
    assert result["status"] == "blocked" and result["diagnostics"][0]["code"] == "INVALID_RESEARCH_SEQUENCE"
