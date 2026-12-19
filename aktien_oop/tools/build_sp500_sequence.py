"""Build the fixed M2.18i.1 research union from the verified local inventory. No strategy."""
import argparse
from collections import defaultdict
import gzip
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

import pandas as pd

from aktien_oop.core_calc import validate_prices
from aktien_oop.historical_research import (
    HistoricalState, SEQUENCE_DATES, SEQUENCE_ID, prepare_history, sequence_dataset,
)
from aktien_oop.portfolio_accounting import PortfolioState
from aktien_oop.tools import sharadar_pilot as p
from aktien_oop.tools.check_complex_actions import (
    PACKAGE, PIN, MINIMUM, norm, classify, check_return, identities,
)

DATES = tuple((str(signal), str(execution)) for signal, execution in SEQUENCE_DATES)
END = DATES[-1][1]
OUTPUT = "M2.18i.1-sp500-2020-10-2021-01-v1"


def require(ok, label):
    if not ok:
        raise ValueError(label)


# M2.18i inspect_sequence: replay source rows in effective-date order.
def snapshots(raw, baseline):
    events = defaultdict(list)
    for row in p.rows(raw, "sp500"):
        if p.SNAPSHOT <= row["date"] <= END:
            events[row["date"]].append((row["action"], norm(row["ticker"])))
    current, result, changes = set(), {}, []
    for day in sorted(set(events) | set(dict(DATES)) | {"2020-12-31"}):
        rows = events[day]
        require(len(set(rows)) == len(rows), "duplicate index row")
        snapshot = {t for k, t in rows if k == "historical"}
        if day == p.SNAPSHOT:
            require(len(snapshot) == len(rows) == 505, "anchor")
            current = snapshot.copy()
        changed = set()
        for kind, ticker in rows:
            if kind == "historical":
                continue
            require(kind in ("added", "removed") and ticker not in changed, "unknown/conflicting change")
            require((ticker in current) == (kind == "removed"), "membership transition")
            changed.add(ticker)
            (current.add if kind == "added" else current.remove)(ticker)
            changes.append((day, kind, ticker))
        if day == "2020-12-31":
            require(len(snapshot) == 505, "missing December snapshot")
        if snapshot:
            require(snapshot == current, "quarter-end cross-check")
        if day in dict(DATES):
            require(len(current) == 505, "size")
            result[day] = current.copy()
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


def actions(raw, meta):
    names = set(meta) | {"SPY"}
    selected = {r["ticker"] for r in meta.values()} | {"SPY"}
    changes, events = defaultdict(dict), []
    for row in p.rows(raw, "actions"):
        d, k, t, c, v = (row[f] for f in ("date", "action", "ticker", "contraticker", "value"))
        if d >= p.START and k in ("tickerchangefrom", "tickerchangeto"):
            require(k not in changes[t, d], "duplicate alias")
            changes[t, d][k] = c
            if d <= END and c and norm(c) in names:
                selected.add(t)
        if p.START <= d <= END and {norm(t), norm(c) if c else ""} & names:
            events.append((d, k, norm(t), norm(c) if c else "", v))
    identities({key: pair for key, pair in changes.items() if key[0] in selected},
               {r["ticker"] for r in meta.values()} | {"SPY"}, events, end=END)
    return sorted(events)


def prices(raw, meta, days):
    bars = defaultdict(dict)
    for table, symbols in (("stocks", [r["ticker"] for r in meta.values()]), ("funds", ["SPY", "^GSPC"])):
        keys = {t.encode(): norm(t) for t in symbols}
        with ZipFile(raw / f"{table}.csv.zip") as archive, archive.open(f"{table}.csv") as stream:
            header = stream.readline().decode().strip().split(",")
            require(header[:2] == ["ticker", "date"], "schema")
            for line in stream:
                symbol, rest = line.split(b",", 1)
                if symbol in keys and p.START.encode() <= rest[:10] <= END.encode():
                    row = dict(zip(header, line.decode().strip().split(","), strict=True))
                    t, d = keys[symbol], row["date"]
                    require(d not in bars[t], "duplicate")
                    fields = ("close",) if t == "^GSPC" else ("close", "closeadj", "closeunadj")
                    bars[t][d] = tuple(float(row[k]) for k in fields)
    for ticker in set(meta) | {"SPY", "^GSPC"}:
        start = meta[ticker]["firstpricedate"] if ticker in meta else p.START
        require(start and sorted(bars[ticker]) == [d for d in days if d >= start], "coverage " + ticker)
        require(all(isfinite(v) and v > 0 for row in bars[ticker].values() for v in row), "bad price")
    return bars


def package_files(meta, days, bars, evidence):
    names = sorted(meta)
    files = {"universe.json": p.json_bytes(dict(as_of=DATES[-1][0], tickers=names)),
             "sectors.csv": p.csv_bytes([("ticker", "sector")] + [(t, meta[t]["sector"]) for t in names])}
    manifest = dict(schema_version=1, purpose="strategy_research", binding_eligible=False,
                    price_history_provenance="provider_point_in_time_unverified",
                    universe_provenance="universe_point_in_time_unverified",
                    source=f"Sharadar SHA256SUMS sha256:{p.INVENTORY} union only; evidence sha256:{evidence}",
                    library=dict(name="m218i1", version="1"),
                    request=dict(start=p.START, end_exclusive="2021-01-05"),
                    retrieved_at="2026-12-17T20:38:00+00:00", series={})
    for role, (_, symbols, field, basis) in p.ROLES.items():
        cols = names if role == "strategy_close" else symbols
        index = 0 if field == "close" else 1
        matrix = [("date", *cols)]
        for day in days:
            matrix.append((day, *(bars[t][day][index] if day in bars[t] else "" for t in cols)))
        files["prices-" + role + ".csv.gz"] = gzip.compress(p.csv_bytes(matrix), mtime=0)
        manifest["series"][role] = dict(tickers=cols, calendar="XNYS", start=p.START, end=END, price_basis=basis)
    manifest["sha256"] = {k: p.digest(v) for k, v in files.items()}
    manifest["dataset_id"] = p.compute_dataset_id(manifest)
    files["manifest.json"] = p.json_bytes(manifest)
    return manifest["dataset_id"], files


def qualify(path):
    dataset = sequence_dataset(path)
    state = HistoricalState(SEQUENCE_ID, PortfolioState(SEQUENCE_DATES[0][0], "USD", 10000, {}))
    review = dataset.review
    package, sessions, rows, _ = prepare_history(
        dataset, state, review.start, review.end, p.daily_bar_available_at(review.end), None)
    require(len(package.universe) == 506 and len(sessions) == 611, "universe or window")
    frame = pd.DataFrame([rows[d].prices for d in sessions], index=pd.DatetimeIndex(sessions))
    for (signal, execution), expected in zip(SEQUENCE_DATES, (491, 490, 490), strict=True):
        view = rows[signal].universe
        candidates = sorted(view.members - view.unresolved)
        valid, issues = validate_prices(frame.loc[:str(signal), candidates], candidates,
                                        signal, MINIMUM, "M2.18i.1")
        require(len(view.members) == 505 and sessions[sessions.index(signal) + 1] == execution, "schedule")
        require({i["ticker"] for i in issues} == {"CARR", "OTIS", "VNT"}
                and all(i["code"] == "NONFINITE_PRICE" for i in issues)
                and len(valid.columns) == expected, "candidate qualification")
        print(signal, execution, len(view.members), len(candidates), len(valid.columns), view.signal_proof)
    return dataset, state


def build(root):
    root = root.resolve()
    baseline = p.load_price_package(root / PACKAGE, expected_dataset_id=PIN)
    with TemporaryDirectory(dir=root) as tmp:
        raw = Path(tmp)
        p.verify(root / "raw/2026-12-17", raw)
        views, changes = snapshots(raw, set(baseline.universe))
        names = set.union(*views.values())
        identity_scope = names | {"MYL"}
        rows = [r for r in p.rows(raw, "tickers") if r["table"] == "stocks"
                and (norm(r["ticker"]) in identity_scope or r["permaticker"] == "168145")]
        meta = {norm(r["ticker"]): r for r in rows}
        require(set(meta) == names and len(rows) == len(meta) == len({r["permaticker"] for r in rows if r["permaticker"]}) == 506
                and all(r["currency"] == "USD" and r["sector"].strip() for r in rows), "metadata")
        events = actions(raw, meta)
        days = list(p.trading_calendar("XNYS", p.START, END, "sharadar")
                    .sessions_in_range(p.START, END).strftime("%Y-%m-%d"))
        bars = prices(raw, meta, days)
        check_identity(meta, events, bars)
        tracked = names | {"SPY"}
        cash, splits, spins = classify(events, bars, tracked)
        require(all(t in names and d in days for t, d in spins), "unsupported spin")
        for ticker in tracked:
            seq = sorted(bars[ticker])
            for prev, day in zip(seq, seq[1:]):
                check_return(bars[ticker][prev], bars[ticker][day],
                             cash.get((ticker, day), 0), splits.get((ticker, day), 1))
        late = {t: r["firstpricedate"] for t, r in meta.items() if r["firstpricedate"] > p.START}
        evidence = dict(changes=changes, spins=sorted(spins), late=late, identity=["168145", "MYL", "VTRS", "2020-11-17"],
                        actions=p.digest(p.json_bytes(events)), signals={})
        for signal, execution in DATES:
            require(days[days.index(signal) + 1] == execution, "calendar")
            scoped = [e for e in events if e[0] <= signal and {e[2], e[3]} & (views[signal] | {"SPY"})]
            evidence["signals"][signal] = [p.digest(p.json_bytes(sorted(views[signal]))),
                                           p.digest(p.json_bytes(scoped)), len(scoped)]
        digest = p.digest(p.json_bytes(evidence))
        key, files = package_files(meta, days, bars, digest)
        print(key, digest, len(days), len(events), flush=True)
        files["sequence.json"] = p.json_bytes(evidence)
        stage = raw / "v1"
        stage.mkdir()
        for name, data in files.items():
            (stage / name).write_bytes(data)
        qualify(stage)
        dest = root / OUTPUT
        if dest.exists():
            require(all((dest / k).read_bytes() == v for k, v in files.items()), "destination differs")
        else:
            stage.rename(dest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    build(parser.parse_args().root)
