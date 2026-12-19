"""M2.18h.2/3 local source audit and candidate qualification. No strategy run."""

import argparse
from collections import Counter, defaultdict
from datetime import date
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

import pandas as pd

from aktien_oop.config import normalize_ticker as norm
from aktien_oop.core_calc import validate_prices
from aktien_oop.historical_research import (
    AdjustmentReview, EventRoles, HistoricalDataset, HistoricalState, HistoryStartReview,
    SP500_REVIEW, prepare_history, read_strategy_history,
)
from aktien_oop.portfolio_accounting import PortfolioState
from aktien_oop.tools import sharadar_pilot as p
from aktien_oop.tools.check_history_starts import PACKAGE, PIN, MINIMUM


def source(root):
    package = p.load_price_package(root.resolve() / PACKAGE, expected_dataset_id=PIN)
    names = set(package.universe) | {"SPY"}
    bars = defaultdict(dict)
    events, changes, external = [], defaultdict(dict), set()
    with TemporaryDirectory() as tmp:
        raw = Path(tmp)
        p.verify(root / "raw/2026-12-17", raw)
        for r in p.rows(raw, "actions"):
            d, k, t, c, v = (r[f] for f in ("date", "action", "ticker", "contraticker", "value"))
            if d >= p.START and k in ("tickerchangefrom", "tickerchangeto"):
                changes[t, d].setdefault(k, []).append(c)
                if d <= p.END and norm(t) not in names and c and norm(c) in names:
                    external.add(t)
            if p.START <= d <= p.END and {norm(t), norm(c) if c else ""} & names:
                events.append((d, k, norm(t), norm(c) if c else "", v))
        meta = {r["ticker"]: r for r in p.rows(raw, "tickers")
                if r["table"] == "stocks" and norm(r["ticker"]) in names}
        children = {c for d, k, t, c, v in events if k == "spinoff" and t in names}
        if (len(meta) != 505 or {norm(t) for t in meta} != names - {"SPY"}
                or len({r["permaticker"] for r in meta.values() if r["permaticker"]}) != 505
                or any(r["currency"] != "USD" for r in meta.values())):
            raise ValueError("Unexpected identity or currency")
        selected = set(meta) | {"SPY"} | external
        changes = {key: pair for key, pair in changes.items() if key[0] in selected}
        if any(len(values) != 1 for pair in changes.values() for values in pair.values()):
            raise ValueError("Ambiguous alias")
        changes = {key: {k: v[0] for k, v in pair.items()} for key, pair in changes.items()}
        for table, tickers in [("stocks", set(meta) | children), ("funds", ["SPY"])]:
            keys = {t.encode(): norm(t) for t in tickers}
            with ZipFile(raw / f"{table}.csv.zip") as z, z.open(f"{table}.csv") as stream:
                header = stream.readline().decode().strip().split(",")
                for line in stream:
                    symbol, rest = line.split(b",", 1)
                    if symbol in keys and b"2018-08-01" <= rest[:10] <= b"2020-11-02":
                        row = dict(zip(header, line.decode().strip().split(","), strict=True))
                        series = bars[keys[symbol]]
                        if row["date"] in series:
                            raise ValueError("Duplicate bar")
                        series[row["date"]] = tuple(float(row[f]) for f in ("close", "closeadj", "closeunadj"))
    late = {norm(t): date.fromisoformat(r["firstpricedate"]) for t, r in meta.items()
            if r["firstpricedate"] > p.START}
    start, end = map(date.fromisoformat, (p.START, p.END))
    observed = p.daily_bar_available_at(end)
    frame = read_strategy_history(package, HistoryStartReview(PIN, p.INVENTORY, late), start, end, observed)
    frame["SPY"] = package.read_prices(role="benchmark_close", price_basis="adjusted_close",
        tickers=["SPY"], start=start, end=end, observed_at=observed).prices["SPY"]
    for t in names:
        actual = {d: bar[1] for d, bar in bars[t].items()}
        if actual != {d.date().isoformat(): v for d, v in frame[t].dropna().items()}:
            raise ValueError(f"V1 mismatch: {t}")
    return names, bars, events, changes, set(meta) | {"SPY"}, late


def check_return(prev, now, cash, split):
    """Compare gross factors by cross multiplication. Prices have 3 decimals.

    Each product lies in [(a-e)(b-e), (a+e)(b+e)] with e=0.0005.
    Action values are taken as published. This tests vendor consistency only.
    """
    x, y, z = prev  # split-adjusted, total-return adjusted, unadjusted
    u, w, q = now
    if not all(isfinite(v) and v > 0 for v in (*prev, *now, split)) or not isfinite(cash) or cash < 0:
        raise ValueError("Invalid input")
    e = 0.0005
    if abs(w*x - y*(u+cash)) > e*(w+x+y+u+cash) + 1e-10:
        raise ValueError("Adjusted factor mismatch")
    if abs(u*z - x*q*split) > e*(u+z+(x+q)*split) + e*e*abs(1-split) + 1e-10:
        raise ValueError("Split factor mismatch")
    return 10000 * (w/y - (u+cash)/x)


def identities(changes, names, events, *, end=p.END):
    # Later metadata explains vendor labels only. Never feed these aliases into a signal.
    # Keep raw symbols (including punctuation) through every link.
    current = {t: t for t, d in changes}
    direct, external = Counter(), Counter()
    after = set()
    for (t, d), pair in sorted(changes.items(), reverse=True):
        if pair.get("tickerchangeto") != current[t] or not pair.get("tickerchangefrom"):
            raise ValueError(f"Broken alias chain: {t} {d}")
        current[t] = pair["tickerchangefrom"]
        if d > end:
            if t in names:
                after.add(t)
        else:
            for k, c in pair.items():
                if t in names:
                    direct[d, k, norm(t), norm(c)] += 1
                elif norm(c) in {norm(name) for name in names}:
                    external[d, k, norm(t), norm(c)] += 1
    if direct + external != Counter((d, k, t, c) for d, k, t, c, _ in events
                                    if k in {"tickerchangefrom", "tickerchangeto"}):
        raise ValueError("Alias coverage")
    print("ticker pairs / external references / later labels", direct.total() // 2, external.total(), len(after))
    return external


def classify(events, bars, names):
    if len(set(events)) != len(events):
        raise ValueError("Duplicate action")
    rows = set(events)
    keys = {(d, k, t, c) for d, k, t, c, v in events}
    cash, splits, spins = defaultdict(float), {}, defaultdict(list)
    for d, k, t, c, v in events:
        if k in {"dividend", "split", "spinoffdividend"}:
            if k == "spinoffdividend" and (d, "spinoff", t, c) not in keys:
                raise ValueError("Missing distribution ratio")
            if t not in names and k == "spinoffdividend":
                continue  # only the child is in scope
            if t not in names or d not in bars[t] or d == min(bars[t]) or not float(v) > 0:
                raise ValueError("Uncheckable entitlement")
            if k == "split":
                if (t, d) in splits:
                    raise ValueError("Multiple splits")
                splits[t, d] = float(v)
            else:
                cash[t, d] += float(v)
        elif k == "spinoff":
            if ((d, "spunofffrom", c, t, v) not in rows or (d, "spinoffdividend", t, c) not in keys
                    or not isfinite(float(v)) or float(v) <= 0):
                raise ValueError("Incomplete spin")
            if t in names:
                spins[t, d].append((c, float(v)))
        elif k == "spunofffrom":
            if (d, "spinoff", c, t, v) not in rows:
                raise ValueError("Missing parent")
        elif k == "listed":
            if d != min(bars[t]):
                raise ValueError("Listing vs inception")
        elif k == "relation":
            if (d, k, c, t, v) not in rows:
                raise ValueError("One-sided relation")
        elif k in {"acquisitionof", "acquisitionby"}:
            buyer, target = (t, c) if k == "acquisitionof" else (c, t)
            if (buyer not in names or target in names or (d, "acquisitionof", buyer, target, v) not in rows
                    or (d, "acquisitionby", target, buyer, v) not in rows):
                raise ValueError("Unsupported acquisition")
        elif k in {"acquisitionstock", "acquisitioncash", "acquisitionelectstock", "acquisitionelectcash"}:
            if c not in names or t in names:
                raise ValueError("Target entitlement")
            if (d, "acquisitionby", t, c) not in keys:
                if d >= min(bars[c]):
                    raise ValueError("Unpaired acquisition terms")
                print("pre-inception terms", d, c, t)
        elif k in {"namechangefrom", "namechangeto", "exchangefrom", "exchangeto",
                   "sicchangefrom", "sicchangeto"}:
            other = k[:-4] + "to" if k.endswith("from") else k[:-2] + "from"
            if not any(day == d and kind == other and name == t for day, kind, name, _ in keys):
                raise ValueError("Unpaired metadata")
        elif k not in {"tickerchangefrom", "tickerchangeto"}:
            raise ValueError(f"Unknown action: {k}")
    if any(k == "dividend" and (t, d) in spins for d, k, t, c, v in events):
        raise ValueError("Mixed distribution proxy unsupported")
    return cash, splits, spins


def momentum_windows(sessions, signal, d):
    return [label for label, left, right in
            [("long", 200, 21), ("mid", 100, 0), ("short", 50, 0)]
            if sessions[signal-left] < d <= sessions[signal-right]]


def reviewed_roles(events, names, spins):
    """Only after identities, classify and factor checks. Count each source row once."""
    counts = Counter()
    parents = set()
    for t, d in spins:
        if t == "SPY" or not p.START <= d <= p.SIGNAL:
            raise ValueError("Unresolved benchmark or out-of-signal distribution")
        parents.add(t)
    for d, k, t, c, _ in events:
        if k in {"dividend", "split"}:
            role = "adjusted_distributions"
        elif k in {"spinoff", "spinoffdividend", "spunofffrom"}:
            parent = c if k == "spunofffrom" else t
            if parent in names and (parent, d) not in spins:
                raise ValueError("Missing parent assessment")
            role = "unresolved_parent_rows" if parent in names else "child_only"
        elif k in {"acquisitionof", "acquisitionby", "acquisitioncash", "acquisitionstock",
                   "acquisitionelectstock", "acquisitionelectcash"}:
            role = "acquirer_only"
        elif k in {"relation", "listed", "namechangefrom", "namechangeto", "tickerchangefrom",
                   "tickerchangeto", "exchangefrom", "exchangeto", "sicchangefrom", "sicchangeto"}:
            role = "metadata_and_relations"
        else:
            raise ValueError("Unknown event role")
        counts[role] += 1
    return EventRoles(date.fromisoformat(p.SIGNAL), excluded_spinoff_parents=tuple(sorted(parents)), **counts)


def audit(names, bars, events, changes, raw_names):
    identities(changes, raw_names, events)
    cash, splits, spins = classify(events, bars, names)
    sessions = sorted(bars["SPY"])
    signal = sessions.index(p.SIGNAL)
    short = {t for t in names if sum(d <= p.SIGNAL for d in bars[t]) < MINIMUM}
    residuals, spin_errors = [], []
    print(PIN, len(events), Counter(k for d, k, t, c, v in events))
    for t in sorted(names):
        days = sorted(bars[t])
        for before, d in zip(days, days[1:]):
            prev, now = bars[t][before], bars[t][d]
            error = abs(check_return(prev, now, cash.get((t, d), 0), splits.get((t, d), 1)))
            residuals.append(error)
            if (t, d) not in spins:
                continue
            spin_errors.append(error)
            # Sensitivity only: value delivered units per OLD share at same-day raw close.
            # No assertion that this is the provider's valuation instant or an executable trade.
            parts = spins[t, d]
            delta = None
            if all(d in bars.get(child, {}) for child, _ in parts):
                value = sum(ratio * bars[child][d][2] for child, ratio in parts)
                delta = round(10000 * (now[1]/prev[1] - now[0]/prev[0] - value/prev[2]), 2)
            windows = momentum_windows(sessions, signal, d)
            print("parent / date / legs / proxy delta bp / momentum", t, d, len(parts), delta, windows)
    parents = {t for t, d in spins}
    recent = {t for t, d in spins if sessions[signal-MINIMUM+1] < d <= p.SIGNAL}
    print("transitions / max abs bp / spin max bp", len(residuals), round(max(residuals), 4),
          round(max(spin_errors), 4))
    print("short", sorted(short), "parents", len(parents), "recent", sorted(recent),
          "remaining stocks", len(names - parents - short - {"SPY"}))
    return reviewed_roles(events, names, spins)


def qualify(root):
    names, bars, events, changes, raw_names, late = source(root)
    roles = audit(names, bars, events, changes, raw_names)
    print(roles)
    first, end = map(date.fromisoformat, (p.START, p.END))
    review = AdjustmentReview(PIN, first, end, f"M2.18h.2 SHA256SUMS sha256:{p.INVENTORY}",
                              "USD", "complete", ("dividend", "split"), "included_in_adjusted_close_only", roles)
    if review != SP500_REVIEW:
        raise ValueError("Unexpected event assessment")
    dataset = HistoricalDataset(root.resolve() / PACKAGE, PIN, review,
                                history_starts=HistoryStartReview(PIN, review.evidence, late))
    state = HistoricalState(PIN, PortfolioState(roles.signal, "USD", 10000, {}))
    package, sessions, rows, ids = prepare_history(dataset, state, first, end, p.daily_bar_available_at(end), None)
    candidates = sorted(ids.keys() - {"^GSPC"})
    frame = pd.DataFrame([rows[d].prices for d in sessions], index=pd.DatetimeIndex(sessions), columns=candidates)
    valid, issues = validate_prices(frame.loc[:p.SIGNAL], candidates, roles.signal, MINIMUM, "M2.18h.3")
    short = {"CARR", "OTIS", "VNT"}
    if (package.universe_as_of != roles.signal or len(package.universe) != 505
            or set(package.universe) - set(candidates) != set(roles.excluded_spinoff_parents)
            or {issue["ticker"] for issue in issues} != short or set(valid) != set(candidates) - short
            or any(i["code"] != "NONFINITE_PRICE" or i["required_rows"] != MINIMUM for i in issues)
            or len(valid.columns) != 491):
        raise ValueError("Unexpected candidate qualification")
    print("cash start", state.model.as_of, "members", len(package.universe), "before minimum", len(candidates),
          "short", sorted(short), "qualified", len(valid.columns))
    return dataset, state


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    qualify(parser.parse_args().root)
