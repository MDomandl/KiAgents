"""Write the fixed M2.19b/B/2 spin proof next to sequence.json. No strategy, no package rebuild.

Reproduces the reviewed sidecar byte for byte and refuses anything else (SPIN_HASH).
Released means only: vendor value equals ratio x child open or close within 0.0005 USD,
for exactly one of the two. This tests vendor consistency, not economic adequacy.
"""
import argparse
from hashlib import file_digest
import json
from pathlib import Path

from aktien_oop.historical_research import SPIN_HASH, YEAR_HASH, YEAR_ID, STUDY_CONTRACT
from aktien_oop.tools import sharadar_pilot as p
from aktien_oop.tools.build_sp500_sequence import YEAR_OUTPUT, require
from aktien_oop.tools.check_complex_actions import check_return

RAW = "raw/2026-12-17"
WINDOW = ("2020-11-01", "2021-10-29")
TOLERANCE_USD = .0005
EVENTS = 7
# Reviewed M2.19b.1 BBWI values (see qualify): sha256 of their canonical JSON list.
# Reviewed BBWI parent/child permatickers, bound the same way.
BBWI_IDS = "130e349465c8d7fa97fa512fff269ab1d585cdec9df032a4debbc34ed5bdb56a"
BBWI_VALUES = "882b0dae4c35284a74c74bf3ae9a64a08b618031d039dfa466f0b95fa061d644"


def _digest(obj):
    return p.digest(p.json_bytes(obj))


def source_rows(raw, spins, *, window=WINDOW):
    """The local extract formerly stored as inputs.local: actions, stock identities, daily bars."""
    inventory = (raw / "SHA256SUMS").read_bytes()
    require(p.digest(inventory) == p.INVENTORY, "inventory")
    for line in inventory.decode("ascii").splitlines():
        expected, name = line.split()
        with (raw / name).open("rb") as stream:
            require(file_digest(stream, "sha256").hexdigest() == expected, f"archive {name}")
    actions = [r for r in p.rows(raw, "actions")
               if (r["ticker"], r["date"]) in spins or (r["contraticker"], r["date"]) in spins]
    names = {r["ticker"] for r in actions} | {r["contraticker"] for r in actions if r["contraticker"]}
    meta = [r for r in p.rows(raw, "tickers") if r["table"] == "stocks" and r["ticker"] in names]
    bars = [r for r in p.rows(raw, "stocks", sorted(names)) if window[0] <= r["date"] <= window[1]]
    return actions, meta, bars


def _price(row):
    return tuple(float(row[k]) for k in ("close", "closeadj", "closeunadj"))


def qualify(seq, actions, meta_rows, bar_rows, *, study_id=None):
    bars = {(r["ticker"], r["date"]): r for r in bar_rows}
    meta = {r["ticker"]: r for r in meta_rows}
    require(len(bars) == len(bar_rows) and len(meta) == len(meta_rows), "duplicate rows")
    proof = dict(dataset_id=YEAR_ID, sequence_sha256=YEAR_HASH, contract="M2.19b/B/2", inventory=p.INVENTORY,
                 source_sha256=_digest([actions, meta_rows, bar_rows]), tolerance_usd=TOLERANCE_USD,
                 released=[], blocked=[])
    signal = seq["anchor_date"] if study_id else p.SIGNAL
    if study_id:
        proof.update(dataset_id=study_id, sequence_sha256=_digest(seq), contract=STUDY_CONTRACT)
    for t, d in seq["spins"]:
        if d < signal:
            continue  # Warmup spins keep excluding their parents.
        events = [r for r in actions if r["date"] == d and t in (r["ticker"], r["contraticker"])]
        if study_id:
            require(events, f"{t} missing source events")
            kinds = sorted(r["action"] for r in events)
            if kinds != ["spinoff", "spinoffdividend", "spunofffrom"]:
                # Neither combined events nor incomplete or multiple allocations
                # can release a parent. The builder checks other roles separately.
                proof["blocked"].append(dict(parent=t, date=d, actions_sha256=_digest(events),
                                             reason="not a single isolated distribution", roles=kinds))
                continue

        def one(kind):
            found = [r for r in events if r["action"] == kind]
            require(len(found) == 1, f"{t} {d} {kind}")
            return found[0]

        parent, child, cash = one("spinoff"), one("spunofffrom"), one("spinoffdividend")
        c = parent["contraticker"]
        require(parent["ticker"] == cash["ticker"] == child["contraticker"] == t, f"{t} relation")
        require(c == cash["contraticker"] == child["ticker"] and parent["value"] == child["value"], f"{t} relation")
        ratio, value = float(parent["value"]), float(cash["value"])
        rename = (t, d) == ("BBWI", "2021-08-03")
        require(ratio > 0 and value > 0 and len(events) == (7 if rename else 3), f"{t} events")
        prev = max(day for name, day in bars if name == t and day < d)
        x, y = bars[t, prev], bars[t, d]
        if study_id and any(r["close"] != r["closeunadj"] for r in (x, y)):
            proof["blocked"].append(dict(parent=t, date=d, actions_sha256=_digest(events),
                                         reason="parent price basis"))
            continue
        require(x["close"] == x["closeunadj"] and y["close"] == y["closeunadj"], f"{t} split")
        item = dict(parent=t, child=c, date=d, actions_sha256=_digest(events), parent_bars_sha256=_digest([x, y]),
                    residual_bp=check_return(_price(x), _price(y), value, 1))
        if c not in meta or (c, d) not in bars:
            proof["blocked"].append(dict(item, reason="missing child identity or same-day quote"))
            continue
        z = bars[c, d]
        if study_id and z["close"] != z["closeunadj"]:
            proof["blocked"].append(dict(item, reason="child price basis"))
            continue
        require(z["close"] == z["closeunadj"], f"{c} split")
        for name in (c, t):
            r = meta[name]
            require(r["currency"] == "USD" and r["firstpricedate"] <= d <= r["lastpricedate"], f"{name} identity")
            require(r["permaticker"] and sum(q["permaticker"] == r["permaticker"] for q in meta_rows) == 1,
                    f"{name} permaticker")
        item.update(parent_id=meta[t]["permaticker"], child_id=meta[c]["permaticker"],
                    identity_sha256=_digest([meta[t], meta[c]]), child_bar_sha256=_digest(z),
                    allocation_sha256=_digest([parent["value"], cash["value"]]))
        matches = [f for f in ("open", "close") if abs(float(z[f]) * ratio - value) <= TOLERANCE_USD]
        if len(matches) != 1:
            proof["blocked"].append(dict(item, reason="no unique valuation within tolerance"))
            continue
        if rename:  # Reviewed in M2.19b.1: LB renamed on the event day, child VSCO (later VSXY).
            require(one("tickerchangefrom")["contraticker"] == "LB" and one("tickerchangeto")["contraticker"] == t,
                    "BBWI rename")
            require("LB" in meta[t]["relatedtickers"].split() and "VSCO" in meta[c]["relatedtickers"].split(),
                    "BBWI aliases")
            require(_digest([item["parent_id"], item["child_id"]]) == BBWI_IDS, "BBWI ids")
            # Ratio, cash value, child open/close, parent closes, vendor and cash-only factors,
            # bound by hash so that no vendor quote is written into the repository.
            values = [ratio, value, float(z["open"]), float(z["close"]), _price(x)[0], _price(y)[0],
                      round(_price(y)[1] / _price(x)[1] * _price(x)[0] / _price(y)[0], 6),
                      round(1 + value / _price(y)[0], 6)]
            require(_digest(values) == BBWI_VALUES, "BBWI values")
        proof["released"].append(dict(item, valuation=matches[0]))
    count = sum(d >= signal for _, d in seq["spins"]) if study_id else EVENTS
    require(len(proof["released"]) + len(proof["blocked"]) == count, "event count")
    return proof


def build(root):
    root = Path(root).resolve()  # The package loader refuses relative paths.
    dest = root / YEAR_OUTPUT
    p.load_price_package(dest, expected_dataset_id=YEAR_ID)
    data = (dest / "sequence.json").read_bytes()
    require(p.digest(data) == YEAR_HASH, "sequence.json")
    seq = json.loads(data)
    spins = {(t, d) for t, d in seq["spins"] if d >= p.SIGNAL}
    out = p.json_bytes(qualify(seq, *source_rows(root / RAW, spins)))
    require(p.digest(out) == SPIN_HASH, "spins.json differs from SPIN_HASH")
    target = dest / "spins.json"
    if target.exists():
        require(target.read_bytes() == out, "destination differs")
    else:
        stage = dest / "spins.json.tmp"
        stage.write_bytes(out)
        stage.rename(target)
    print(SPIN_HASH, target)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    build(parser.parse_args().root)
