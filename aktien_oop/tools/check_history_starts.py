"""M2.18h.1 price-only check. Run with the local Sharadar root, no strategy or event release."""

import argparse
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from aktien_oop.config import normalize_ticker
from aktien_oop.core_calc import validate_prices
from aktien_oop.historical_research import HistoryStartReview, read_strategy_history
from aktien_oop.market_data_validation import daily_bar_available_at
from aktien_oop.price_datastore import load_price_package
from aktien_oop.tools import sharadar_pilot as pilot


PACKAGE = "M2.18h-sp500-2020-10-v1"
PIN = "sha256:4c4a9090b3e25eb457eafa65e7b45886a12371ac167f0d7304f8d303438ed180"
MINIMUM = 260  # effective balanced_v1 minimum at this signal


def check(root):
    package = load_price_package(root / PACKAGE, expected_dataset_id=PIN)
    names = set(package.universe)
    raw = root / "raw/2026-12-17"
    inventory = (raw / "SHA256SUMS").read_bytes()
    if pilot.digest(inventory) != pilot.INVENTORY:
        raise ValueError("Unexpected M2.18b inventory")
    hashes = {name: key for key, name in map(str.split, inventory.decode("ascii").splitlines())}
    archive = "tickers.csv.zip"
    data = (raw / archive).read_bytes()
    if pilot.digest(data) != hashes[archive]:
        raise ValueError("Ticker metadata checksum mismatch")
    with TemporaryDirectory() as temp:
        (Path(temp) / archive).write_bytes(data)
        meta = [r for r in pilot.rows(Path(temp), "tickers")
                if r["table"] == "stocks" and normalize_ticker(r["ticker"]) in names]
    dates = {normalize_ticker(r["ticker"]): date.fromisoformat(r["firstpricedate"]) for r in meta}
    if (len(meta) != 505 or dates.keys() != names or len(names) != 505
            or len({r["permaticker"] for r in meta if r["permaticker"]}) != 505):
        raise ValueError("Ambiguous historical identity")
    first, signal, end = map(date.fromisoformat, (pilot.START, pilot.SIGNAL, pilot.END))
    late = {k: v for k, v in dates.items() if v > first}
    review = HistoryStartReview(PIN, f"{archive} sha256:{hashes[archive]} stocks.firstpricedate", late)
    prices = read_strategy_history(package, review, first, end, daily_bar_available_at(end))
    history = prices.loc[:pilot.SIGNAL]
    valid, issues = validate_prices(history, package.universe, signal, MINIMUM, "M2.18h.1")
    short = names - set(valid.columns)
    if (not short <= late.keys() or {d["ticker"] for d in issues} != short
            or short != set(history.columns[history.count() < MINIMUM])):
        raise ValueError("Unexpected strategy diagnostics")
    print(PIN, review.evidence)
    print("universe", len(names), "complete", len(names - late.keys()), "eligible", len(valid.columns),
          "prefix blanks", int(prices.isna().sum().sum()))
    for label, group in (("late eligible", late.keys() - short), ("short", short)):
        print(label, len(group), {t: int(history[t].count()) for t in sorted(group)})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    check(parser.parse_args().root.resolve())
