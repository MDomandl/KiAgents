"""Local M2.19c.1 checks. Read only the pinned funds archive and existing M2.19b evidence."""
from datetime import date
from hashlib import file_digest, sha256
import json
from math import isclose
from pathlib import Path

from aktien_oop.historical_research import YEAR_DATES, YEAR_ID, YEAR_REVIEW
from aktien_oop.market_data_validation import daily_bar_available_at, trading_calendar
from aktien_oop.price_datastore import load_price_package
from aktien_oop.tools import sharadar_pilot
from aktien_oop.tools.build_sp500_sequence import YEAR_OUTPUT
from aktien_oop.tools.research_metrics import YEARS, Window, benchmark, evaluate, study_window


def require(ok, message):
    if not ok:
        raise ValueError(message)


def check_windows(raw):
    inventory = (raw / "SHA256SUMS").read_bytes()
    require(sha256(inventory).hexdigest() == sharadar_pilot.INVENTORY, "inventory")
    hashes = {name: key for key, name in (line.split() for line in inventory.decode().splitlines())}
    with (raw / "funds.csv.zip").open("rb") as stream:
        require(file_digest(stream, "sha256").hexdigest() == hashes["funds.csv.zip"], "funds")
    windows = {year: study_window(year) for year in YEARS}
    prices = {}
    for row in sharadar_pilot.rows(raw, "funds", ("SPY",)):
        day = date.fromisoformat(row["date"])
        require(day not in prices, "duplicate SPY session")
        prices[day] = float(row["closeadj"])
    out = {}
    for year, w in windows.items():
        days = w.sessions
        spy = {d: prices[d] for d in sorted(prices) if days[0] <= d <= days[-1]}
        out[year] = dict(warmup=str(w.warmup), sessions=len(days), end=str(days[-1]),
                         schedule=[(str(s), str(x)) for s, x in w.schedule], **benchmark(w, spy))
    return out


def _evidence(path):
    data = path.read_bytes()
    checks = (path.parent / "SHA256SUMS").read_text().splitlines()
    require(f"{sha256(data).hexdigest()}  {path.as_posix()}" in checks, f"checksum: {path}")
    return json.loads(data)


def check_reference(root):
    package = load_price_package((root / YEAR_OUTPUT).resolve(), expected_dataset_id=YEAR_ID)
    first, end = YEAR_DATES[0][0], YEAR_REVIEW.end
    calendar = trading_calendar("XNYS", first, end, "research_metrics")
    days = tuple(calendar.sessions_in_range(first, end).date)
    window = Window(YEAR_REVIEW.start, days, YEAR_DATES)
    prices = package.read_prices(role="benchmark_close", price_basis="adjusted_close", tickers=("SPY",),
                                 start=first, end=end, observed_at=daily_bar_available_at(end)).prices.SPY
    spy = {day.date(): value for day, value in prices.items()}
    old, new = Path("artifacts/m219b"), Path("artifacts/m219b2")
    reference = _evidence(new / "comparison.json")
    out = {}
    for profile in ("balanced_v1", "balanced_v2"):
        for folder, contract in ((old, "M2.19b/B/1"), (new, "M2.19b/B/2")):
            saved = _evidence(folder / (profile + ".json"))
            result = evaluate(saved, window, spy, package.sectors, dataset_id=YEAR_ID,
                              contract=contract, profile=profile)
            out[contract, profile] = result
            if folder == old:
                require(result["status"] == "ABORTED" and result["booked"] == 10
                        and result["diagnostics"][0]["code"] == "UNRESOLVED_HELD_RESEARCH_EVENT"
                        and result["diagnostics"][0]["as_of"] == "2021-08-03", "B/1 abort")
                continue
            require(result["status"] == "COMPLETE", result.get("reason", "B/2 incomplete"))
            p, model, base = result["portfolio"], result["model"], result["spy"]
            actual = dict(final_nav=result["final_nav"], days=result["sessions"], cost=p["costs"],
                          fees=p["fees"], slippage=p["slippage"], d4_total=p["d4"],
                          model_pct=100 * model["net_return"], max_dd_pct=100 * model["max_drawdown"],
                          spy_pct=100 * base["primary"]["net_return"],
                          spy_from_execution_pct=100 * base["from_execution"],
                          spy_max_dd_pct=100 * base["primary"]["max_drawdown"])
            for key, value in actual.items():
                require(isclose(value, reference[profile][key], abs_tol=1e-8, rel_tol=0), key)
            require(result["actions"]["PROCEED"] == 12, "regime")
            require((p["positions_max"], p["sector_count_max"]) ==
                    ((40, 10) if profile == "balanced_v1" else (9, 2)), "concentration")
    return {f"{contract} {profile}": summary for (contract, profile), summary in out.items()}


if __name__ == "__main__":
    root = Path("../market-data/sharadar")
    print(json.dumps(dict(windows=check_windows(root / "raw/2026-12-17"),
                          reference=check_reference(root)), allow_nan=False, indent=2))
