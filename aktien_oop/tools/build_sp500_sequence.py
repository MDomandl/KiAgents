"""Build fixed historical research unions from the verified local inventory. No strategy."""
import argparse
from collections import defaultdict
from datetime import date, timedelta
import gzip
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

import pandas as pd

from aktien_oop.core_calc import validate_prices
from aktien_oop.historical_research import (
    HistoricalState, SEQUENCE_DATES, YEAR_DATES, YEAR_REVIEW, prepare_history, sequence_dataset,
    YEARS, study_window,
)
from aktien_oop.portfolio_accounting import PortfolioState
from aktien_oop.tools import sharadar_pilot as p
from aktien_oop.tools.check_complex_actions import (
    PACKAGE, PIN, MINIMUM, norm, classify, check_return, identities,
)

DATES = tuple((str(signal), str(execution)) for signal, execution in SEQUENCE_DATES)
END = DATES[-1][1]
ANNUAL = tuple((str(signal), str(execution)) for signal, execution in YEAR_DATES)
YEAR_END = str(YEAR_REVIEW.end)
YEAR_OUTPUT = "M2.19b-sp500-2020-10-2021-10-v1"
OUTPUT = "M2.18i.1-sp500-2020-10-2021-01-v1"


def require(ok, label):
    if not ok:
        raise ValueError(label)


# M2.18i inspect_sequence: replay source rows in effective-date order.
def snapshots(raw, baseline, dates=DATES, end=END, *, study_year=None):
    anchor = f"{study_year - 1}-09-30" if study_year else p.SNAPSHOT
    quarters = {"2020-12-31"}
    if study_year:
        quarters = {f"{study_year - 1}-12-31"} | {
            f"{study_year}-{md}" for md in ("03-31", "06-30", "09-30", "12-31") if f"{study_year}-{md}" <= end}
    elif dates == ANNUAL:
        quarters.update(("2021-03-31", "2021-06-30", "2021-09-30"))
    events = defaultdict(list)
    year_end = f"{study_year}-12-31" if study_year else end
    confirmation = []
    for row in p.rows(raw, "sp500"):
        if anchor <= row["date"] <= end:
            events[row["date"]].append((row["action"], norm(row["ticker"])))
        elif end < row["date"] <= year_end:
            require(row["date"] == year_end and row["action"] == "historical", "post-close change")
            confirmation.append(norm(row["ticker"]))
    current, result, changes = set(), {}, []
    for day in sorted(set(events) | set(dict(dates)) | quarters | {anchor}):
        rows = events[day]
        require(len(set(rows)) == len(rows), "duplicate index row")
        snapshot = {t for k, t in rows if k == "historical"}
        if day == anchor:
            require(snapshot and (study_year or len(snapshot) == len(rows) == 505), "anchor")
            current = snapshot.copy()
        changed = set()
        for kind, ticker in rows:
            if kind == "historical":
                continue
            require(kind in ("added", "removed") and ticker not in changed, "unknown/conflicting change")
            if day == anchor:
                # The September 2016 close already includes changes effective that day.
                require((ticker in snapshot) == (kind == "added"), "anchor change")
                changed.add(ticker)
                continue
            require((ticker in current) == (kind == "removed"), "membership transition")
            changed.add(ticker)
            (current.add if kind == "added" else current.remove)(ticker)
            changes.append((day, kind, ticker))
        if day in quarters:
            require(snapshot and (study_year or len(snapshot) == 505), "missing quarter snapshot")
        if snapshot:
            require(snapshot == current, "quarter-end cross-check")
        if day in dict(dates):
            require(current and (study_year or len(current) == 505), "size")
            result[day] = current.copy()
    if year_end > end:
        # Weekend snapshot is an audit only. Never feed it into a signal or the union.
        require(sorted(confirmation) == sorted(current), "final weekend snapshot")
    if not study_year:
        require(result[p.SIGNAL] == result["2020-11-30"] == baseline, "baseline")
        require(result["2020-12-31"] == (baseline - {"AIV"}) | {"TSLA"}, "December")
    return result, sorted(changes)


def check_identity(meta, events, bars):
    row = meta["VTRS"]
    require(row["permaticker"] == "168145" and row["relatedtickers"] == "MYL"
            and "MYL" not in meta, "MYL/VTRS identity")
    links = sorted((d, k, c) for d, k, t, c, _ in events if t == "VTRS" and k.startswith("tickerchange"))
    require(links == [("2020-11-17", "tickerchangefrom", "MYL"),
                      ("2020-11-17", "tickerchangeto", "VTRS")], "MYL/VTRS links")
    require({"2020-11-16", "2020-11-17"} <= bars["VTRS"].keys(), "MYL/VTRS price bridge")
    require(("2020-11-17", "spunofffrom", "VTRS", "PFE", "0.124079") in events, "PFE child")


def actions(raw, meta, end=END, *, start=p.START):
    names = set(meta) | {"SPY"}
    selected = {r["ticker"] for r in meta.values()} | {"SPY"}
    changes, events = defaultdict(dict), []
    for row in p.rows(raw, "actions"):
        d, k, t, c, v = (row[f] for f in ("date", "action", "ticker", "contraticker", "value"))
        if d >= start and k in ("tickerchangefrom", "tickerchangeto"):
            require(k not in changes[t, d], "duplicate alias")
            changes[t, d][k] = c
            if d <= end and c and norm(c) in names:
                selected.add(t)
        if start <= d <= end and {norm(t), norm(c) if c else ""} & names:
            events.append((d, k, norm(t), norm(c) if c else "", v))
    identities({key: pair for key, pair in changes.items() if key[0] in selected},
               {r["ticker"] for r in meta.values()} | {"SPY"}, events, end=end)
    return sorted(events)


def prices(raw, meta, days, end=END, *, study=False):
    bars = defaultdict(dict)
    for table, symbols in (("stocks", [r["ticker"] for r in meta.values()]), ("funds", ["SPY", "^GSPC"])):
        keys = {t.encode(): norm(t) for t in symbols}
        with ZipFile(raw / f"{table}.csv.zip") as archive, archive.open(f"{table}.csv") as stream:
            header = stream.readline().decode().strip().split(",")
            require(header[:2] == ["ticker", "date"], "schema")
            for line in stream:
                symbol, rest = line.split(b",", 1)
                if symbol in keys and days[0].encode() <= rest[:10] <= end.encode():
                    row = dict(zip(header, line.decode().strip().split(","), strict=True))
                    t, d = keys[symbol], row["date"]
                    require(d not in bars[t], "duplicate")
                    fields = ("close",) if t == "^GSPC" else ("close", "closeadj", "closeunadj")
                    bars[t][d] = tuple(float(row[k]) for k in fields)
    for ticker in set(meta) | {"SPY", "^GSPC"}:
        start = meta[ticker]["firstpricedate"] if ticker in meta else days[0]
        last = meta[ticker]["lastpricedate"] if ticker in meta and (study or end == YEAR_END) else end
        require(start and bars[ticker] and sorted(bars[ticker]) == [d for d in days if start <= d <= last],
                "coverage " + ticker)
        require(all(isfinite(v) and v > 0 for row in bars[ticker].values() for v in row), "bad price")
    return bars


# Exact subsets of the pinned inventory, keyed by first XNYS session. Includes
# all terminal references (also the two unnamed NLSN buyer references).
STUDY_ROLE_HASHES = {
    "2012-10-01": "3036de488dc07f5027e7c3c69d95d38b0b6d4e32da0333468cf04cbb1315e182",
    "2014-10-01": "324137d502dfc937f15e3ca2747235d8012ccbae0ab512dba7da5cbc2ae4e22a",
    "2017-10-02": "17ed4cd93416190967a09e31b252eef9de1e945ac24707fa90f2b80a51926fda",
    "2019-10-01": "36719d04521c8ec8f868218b99c7dfcd85f4f155924223baf068785702fb2c5e",
}


def study_roles(events, ends, bars, start):
    """Isolate reviewed terminal, predecessor, alias and initial-bar records.

    Nothing is converted, carried to a successor or paid out. The complete event
    list, including duplicate references, remains bound by the annual hash.
    """
    require({(t, d) for d, k, t, c, v in events if k == "delisted"} == set(ends.items()), "delistings")
    keys = {(d, k, t, c) for d, k, t, c, _ in events}
    roles, regular = [], []
    for event in events:
        d, k, t, c, v = event
        if k in {"mergerfrom", "mergerto"}:
            old, new = (t, c) if k == "mergerto" else (c, t)
            require((d, "mergerfrom", new, old) in keys and (d, "mergerto", old, new) in keys
                    and (old not in bars or ends.get(old) == d), "merger predecessor")
        elif k in {"dividend", "split"} and t in bars and d <= min(bars[t]):
            require(isfinite(float(v)) and float(v) > 0, "initial action")
        else:
            terminal = (k in {"acquisitionof", "acquisitionby", "acquisitioncash", "acquisitionstock",
                              "acquisitionelectstock"} and
                        (ends.get(c if k == "acquisitionof" else t) == d or (d, "mergerto", t, c) in keys))
            if terminal and k in {"acquisitionby", "acquisitionof"}:
                reverse = "acquisitionof" if k == "acquisitionby" else "acquisitionby"
                require((d, reverse, c, t) in keys, "unpaired terminal acquisition")
            if not (terminal or k == "delisted" or (k == "listed" and t not in bars)):
                regular.append(event)
                continue
        roles.append(event)
    if events:
        require(p.digest(p.json_bytes(roles)) == STUDY_ROLE_HASHES.get(start), "unreviewed study roles")
    return regular


def study_actions(events, ends, bars, start, tracked):
    regular = study_roles(events, ends, bars, start)
    # These are unresolved distributions, never a release. Include published
    # amounts for the vendor factor check only. No amount is imputed.
    exceptional = {
        ("TYC", "2012-10-01"), ("ADP", "2014-10-01"),  # first warmup bar
        ("GE", "2014-07-31"), ("GE", "2017-07-05"), ("YHOO", "2017-06-19"),  # no amount
        ("EXC", "2022-02-02"),  # no allocation
        ("CSC", "2015-11-30"), ("WINMQ", "2015-04-27"),  # concurrent dividends
    }
    other, unresolved = [], defaultdict(list)
    for event in regular:
        d, k, t, c, v = event
        pair = (c if k == "spunofffrom" else t, d)
        if k in {"spinoff", "spunofffrom", "spinoffdividend"} and pair in exceptional and pair[0] in tracked:
            unresolved[pair].append(event)
        else:
            other.append(event)
    cash, splits, spins = classify(other, bars, tracked)
    for pair, rows in unresolved.items():
        require(len(set(rows)) == len(rows), "duplicate distribution")
        spins[pair] = []  # only parent and date enter the sequence
        for _, kind, _, _, value in rows:
            if kind == "spinoffdividend":
                require(isfinite(float(value)) and float(value) > 0, "distribution amount")
                cash[pair] += float(value)
    return cash, splits, spins


def annual_actions(events, ends, changes):
    """Separate terminal targets from the existing acquirer-only checks."""
    require(len(ends) == 6, "terminal count")
    keys = {(d, k, t, c) for d, k, t, c, _ in events}
    require({(t, d) for d, k, t, c in keys if k == "delisted"} == set(ends.items()), "delistings")
    terminal = set()
    for t, last in ends.items():
        buyers = [c for d, k, name, c in keys if (d, k, name) == (last, "acquisitionby", t)]
        require(len(buyers) == 1 and any(d >= last and k == "removed" and name == t
                                         for d, k, name in changes), "terminal exit")
        buyer = buyers[0]
        require((last, "acquisitionof", buyer, t) in keys, "acquirer")
        terms = {(last, k, t, buyer) for k in ("acquisitionstock", "acquisitioncash")} & keys
        require(terms, "terminal terms")
        terminal.update(terms | {(last, "acquisitionby", t, buyer), (last, "acquisitionof", buyer, t)})
    # MTCH is already unresolved before index entry. METV is an external listing,
    # referencing the former symbol META, not a listing of the portfolio instrument.
    special = {("2020-06-30", "mergerfrom", "MTCH", "MTCH2"),
               ("2020-06-30", "mergerto", "MTCH2", "MTCH"),
               ("2020-06-30", "acquisitionstock", "MTCH2", "MTCH"),
               ("2021-06-30", "listed", "METV", "META")}
    require(special <= keys and ("2020-07-01", "spinoff", "MTCH", "PPLI") in keys
            and ("2021-09-20", "added", "MTCH") in changes, "special roles")
    return [e for e in events if e[1] != "delisted" and e[:4] not in terminal | special]


def package_files(meta, days, bars, evidence, *, annual=False, window=None):
    names = sorted(meta)
    as_of = str(window.schedule[-1][0]) if window else (ANNUAL if annual else DATES)[-1][0]
    files = {"universe.json": p.json_bytes(dict(as_of=as_of, tickers=names)),
             "sectors.csv": p.csv_bytes([("ticker", "sector")] + [(t, meta[t]["sector"]) for t in names])}
    manifest = dict(schema_version=1, purpose="strategy_research", binding_eligible=False,
                    price_history_provenance="provider_point_in_time_unverified",
                    universe_provenance="universe_point_in_time_unverified",
                    source=f"Sharadar SHA256SUMS sha256:{p.INVENTORY} union only; evidence sha256:{evidence}",
                    library=dict(name="m219c" if window else "m219b" if annual else "m218i1", version="1"),
                    request=dict(start=days[0], end_exclusive=str(date.fromisoformat(days[-1]) + timedelta(days=1))),
                    retrieved_at="2026-12-17T20:38:00+00:00", series={})
    for role, (_, symbols, field, basis) in p.ROLES.items():
        cols = names if role == "strategy_close" else symbols
        index = 0 if field == "close" else 1
        matrix = [("date", *cols)]
        for day in days:
            matrix.append((day, *(bars[t][day][index] if day in bars[t] else "" for t in cols)))
        files["prices-" + role + ".csv.gz"] = gzip.compress(p.csv_bytes(matrix), mtime=0)
        manifest["series"][role] = dict(tickers=cols, calendar="XNYS", start=days[0], end=days[-1], price_basis=basis)
    manifest["sha256"] = {k: p.digest(v) for k, v in files.items()}
    manifest["dataset_id"] = p.compute_dataset_id(manifest)
    files["manifest.json"] = p.json_bytes(manifest)
    return manifest["dataset_id"], files


def qualify(path, *, annual=False, study_year=None):
    dataset = sequence_dataset(path, annual=annual, study_year=study_year)
    window = study_window(study_year) if study_year else None
    schedule = window.schedule if window else YEAR_DATES if annual else SEQUENCE_DATES
    state = HistoricalState(dataset.dataset_id, PortfolioState(schedule[0][0], "USD", 10000, {}))
    review = dataset.review
    package, sessions, rows, _ = prepare_history(
        dataset, state, review.start, review.end, p.daily_bar_available_at(review.end), None)
    if window:
        require(sessions[-len(window.sessions):] == window.sessions, "study calendar")
    else:
        require((len(package.universe), len(sessions)) == ((521, 819) if annual else (506, 611)), "universe or window")
    frame = pd.DataFrame([rows[d].prices for d in sessions], index=pd.DatetimeIndex(sessions))
    for signal, execution in schedule:
        view = rows[signal].universe
        candidates = sorted(view.members - view.unresolved)
        valid, issues = validate_prices(frame.loc[:str(signal), candidates], candidates,
                                        signal, MINIMUM, "M2.19c" if window else "M2.19b" if annual else "M2.18i.1")
        require((window or len(view.members) == 505) and sessions[sessions.index(signal) + 1] == execution, "schedule")
        short = {t for t in candidates if frame.loc[:str(signal), t].count() < MINIMUM}
        if not window and str(signal) <= DATES[-1][0]:
            require(short == {"CARR", "OTIS", "VNT"} and len(valid.columns) == (491 if str(signal) == p.SIGNAL else 490),
                    "original sequence candidates")
        require({i["ticker"] for i in issues} == short
                and all(i["code"] == "NONFINITE_PRICE" for i in issues)
                and len(valid.columns) == len(candidates) - len(short), "candidate qualification")
        print(signal, execution, len(view.members), len(candidates), len(valid.columns), view.signal_proof)
    return dataset, state


def build(root, *, annual=False, study_year=None):
    require(not (annual and study_year is not None), "ambiguous sequence")
    window = study_window(study_year) if study_year is not None else None
    dates, end = (ANNUAL, YEAR_END) if annual else (DATES, END)
    start = p.START
    if window:
        dates = tuple((str(s), str(x)) for s, x in window.schedule)
        start, end = str(window.first_session), str(window.sessions[-1])
    signal_start = dates[0][0]
    root = root.resolve()
    baseline = None if window else set(p.load_price_package(root / PACKAGE, expected_dataset_id=PIN).universe)
    with TemporaryDirectory(dir=root) as tmp:
        raw = Path(tmp)
        p.verify(root / "raw/2026-12-17", raw)
        views, changes = snapshots(raw, baseline, dates, end, study_year=study_year)
        names = set.union(*views.values())
        if window:
            names.update(t for d, k, t in changes if d > signal_start and k == "added")
        identity_scope = names if window else names | {"MYL"}
        rows = [r for r in p.rows(raw, "tickers") if r["table"] == "stocks"
                and (norm(r["ticker"]) in identity_scope or (not window and r["permaticker"] == "168145"))]
        meta = {norm(r["ticker"]): r for r in rows}
        count = len(names) if window else 521 if annual else 506
        require(set(meta) == names and len(rows) == len(meta) == len({r["permaticker"] for r in rows if r["permaticker"]}) == count
                and all(r["currency"] == "USD" and r["sector"].strip() for r in rows), "metadata")
        events = actions(raw, meta, end, start=start)
        days = list(p.trading_calendar("XNYS", start, end, "sharadar")
                    .sessions_in_range(start, end).strftime("%Y-%m-%d"))
        bars = prices(raw, meta, days, end, study=bool(window))
        if not window:
            check_identity(meta, events, bars)
        tracked = names | {"SPY"}
        ends = {t: r["lastpricedate"] for t, r in meta.items() if r["lastpricedate"] < end}
        if window:
            cash, splits, spins = study_actions(events, ends, bars, start, tracked)
        else:
            checked = annual_actions(events, ends, changes) if annual else events
            cash, splits, spins = classify(checked, bars, tracked)
        require(all(t in names and d in days for t, d in spins), "unsupported spin")
        failures = defaultdict(int)
        for ticker in sorted(tracked):
            seq = sorted(bars[ticker])
            for prev, day in zip(seq, seq[1:]):
                try:
                    check_return(bars[ticker][prev], bars[ticker][day],
                                 cash.get((ticker, day), 0), splits.get((ticker, day), 1))
                except ValueError as exc:
                    if not window:
                        raise
                    failures[ticker, str(exc)] += 1
        late = {t: r["firstpricedate"] for t, r in meta.items() if r["firstpricedate"] > start}
        evidence = dict(changes=changes, spins=sorted(spins), late=late,
                        actions=p.digest(p.json_bytes(events)), signals={})
        if window:
            evidence.update(anchor_date=signal_start)
        else:
            evidence.update(identity=["168145", "MYL", "VTRS", "2020-11-17"])
        if annual or window:
            evidence.update(anchor=sorted(views[signal_start]), ends=ends,
                            identities=p.digest(p.json_bytes({t: meta[t]["permaticker"] for t in sorted(meta)})))
        for signal, execution in dates:
            require(days[days.index(signal) + 1] == execution, "calendar")
            scoped = [e for e in events if e[0] <= signal and {e[2], e[3]} & (views[signal] | {"SPY"})]
            evidence["signals"][signal] = [p.digest(p.json_bytes(sorted(views[signal]))),
                                           p.digest(p.json_bytes(scoped)), len(scoped)]
        digest = p.digest(p.json_bytes(evidence))
        key, files = package_files(meta, days, bars, digest, annual=annual, window=window)
        print(key, digest, len(days), len(events), flush=True)
        files["sequence.json"] = p.json_bytes(evidence)
        if window:
            from aktien_oop.tools import qualify_sp500_spins as spin
            pairs = {(t, d) for t, d in spins if d >= signal_start}
            (raw / "SHA256SUMS").write_bytes((root / spin.RAW / "SHA256SUMS").read_bytes())
            inputs = spin.source_rows(raw, pairs, window=(days[days.index(signal_start) - 1], end))
            files["spins.json"] = p.json_bytes(spin.qualify(evidence, *inputs, study_id=key))
            print("spins.json", p.digest(files["spins.json"]), flush=True)
            require(not failures, f"BLOCKED_DATA, unqualified draft only: {dict(failures)}")
        stage = raw / "v1"
        stage.mkdir()
        for name, data in files.items():
            (stage / name).write_bytes(data)
        qualify(stage, annual=annual, study_year=study_year)
        dest = root / (f"M2.19c-sp500-{study_year}-v1" if window else YEAR_OUTPUT if annual else OUTPUT)
        if dest.exists():
            require(all((dest / k).read_bytes() == v for k, v in files.items()), "destination differs")
        else:
            stage.rename(dest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--annual", action="store_true")
    mode.add_argument("--study-year", type=int, choices=YEARS)
    args = parser.parse_args()
    build(args.root, annual=args.annual, study_year=args.study_year)
