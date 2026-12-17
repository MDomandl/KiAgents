"""Local, fixed M2.18c research fixture. Never call a provider or run a strategy."""
import argparse
import csv
from datetime import date
import gzip
from hashlib import file_digest
from io import TextIOWrapper
from pathlib import Path
from shutil import copyfileobj
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from aktien_oop.market_data_validation import daily_bar_available_at, trading_calendar
from aktien_oop.price_datastore import compute_dataset_id, load_price_package
from aktien_oop.tools.m180_research_package import SECTORS, csv_bytes, digest, json_bytes

# Pin the accepted M2.18b inventory (including its original CRLF encoding).
INVENTORY = "e0722134567a4ae5b1bafd8a0959c35fce87aa1fdc8ef66ace6577405974ad11"
START, END = "2018-08-01", "2020-11-02"
SNAPSHOT, SIGNAL = "2020-09-30", "2020-10-30"
SYMBOLS = tuple(SECTORS)  # Only the AP2a names, never Yahoo sector assignments.
ROLES = {
    "strategy_close": ("stocks", SYMBOLS, "closeadj", "adjusted_close"),
    "benchmark_close": ("funds", ("SPY",), "closeadj", "adjusted_close"),
    "regime_close": ("funds", ("^GSPC",), "close", "provider_close"),
}


def verify(raw, snapshot):
    inventory = (raw / "SHA256SUMS").read_bytes()
    if digest(inventory) != INVENTORY:
        raise ValueError("Unexpected M2.18b inventory")
    for line in inventory.decode("ascii").splitlines():
        expected, name = line.split()
        # Consume only private copies, even if a download is replaced during import.
        with (raw / name).open("rb") as source, (snapshot / name).open("x+b") as stream:
            copyfileobj(source, stream, 1024 * 1024)
            stream.seek(0)
            if file_digest(stream, "sha256").hexdigest() != expected:
                raise ValueError(f"SHA256 mismatch: {name}")


def rows(raw, table, symbols=None):
    with ZipFile(raw / f"{table}.csv.zip") as archive:
        with archive.open(f"{table}.csv") as stream:
            if symbols is None:
                yield from csv.DictReader(TextIOWrapper(stream, encoding="utf-8"))
                return
            # The pinned stock/fund exports use unquoted ticker as the first field.
            header = stream.readline().decode("ascii").strip().split(",")
            if header[:2] != ["ticker", "date"]:
                raise ValueError("Unexpected price schema")
            prefixes = tuple((name + ",").encode("ascii") for name in symbols)
            selected = (line.decode("ascii") for line in stream if line.startswith(prefixes))
            yield from csv.DictReader(selected, fieldnames=header)


def sectors(raw):
    members = []
    for row in rows(raw, "sp500"):
        if row["ticker"] not in SYMBOLS:
            continue
        if row["date"] == SNAPSHOT and row["action"] == "historical":
            members.append(row["ticker"])
        if SNAPSHOT < row["date"] <= END and row["action"] in ("added", "removed"):
            raise ValueError("Membership changed during pilot")
    if sorted(members) != sorted(SYMBOLS):
        raise ValueError("Historical membership missing or ambiguous")
    result = {}
    for row in rows(raw, "tickers"):
        name = row["ticker"]
        if row["table"] == "stocks" and name in SYMBOLS:
            if name in result or not row["sector"].strip() or row["currency"] != "USD":
                raise ValueError("Invalid stock metadata")
            result[name] = row["sector"]
    if set(result) != set(SYMBOLS):
        raise ValueError("Missing stock metadata")
    return result


def matrices(raw, days):
    data = {}
    for table in ("stocks", "funds"):
        fields = {name: field for source, names, field, _ in ROLES.values()
                  if source == table for name in names}
        for row in rows(raw, table, fields):
            day, name = row["date"], row["ticker"]
            if START <= day <= END:
                if day not in days or (day, name) in data:
                    raise ValueError(f"Unexpected or duplicate session: {table} {day}")
                data[day, name] = row[fields[name]]
    for role, (_, names, _, basis) in ROLES.items():
        matrix = [("date", *names)]
        for day in days:
            values = [data.get((day, name)) for name in names]
            if not all(values):
                raise ValueError(f"Missing price: {role} {day}")
            matrix.append((day, *values))
        yield role, dict(tickers=names, calendar="XNYS", start=START, end=END,
                         price_basis=basis), gzip.compress(csv_bytes(matrix), mtime=0)


def build(raw, output):
    if output.exists():
        raise FileExistsError(output)
    with TemporaryDirectory(dir=output.parent) as temp:
        snapshot = Path(temp)
        verify(raw, snapshot)
        return _build_verified(snapshot, output)


def _build_verified(raw, output):
    mapping = sectors(raw)
    calendar = trading_calendar("XNYS", START, END, "sharadar")
    days = dict.fromkeys(calendar.sessions_in_range(START, END).strftime("%Y-%m-%d"))
    manifest = dict(
        schema_version=1, purpose="strategy_research", binding_eligible=False,
        price_history_provenance="provider_point_in_time_unverified",
        universe_provenance="universe_point_in_time_unverified",
        source=f"Sharadar 2026-12-17 SHA256SUMS sha256:{INVENTORY}; AP2a subset; sectors unverified",
        library=dict(name="sharadar_pilot", version="1"),
        request=dict(start=START, end_exclusive="2020-11-03"),
        retrieved_at="2026-12-17T20:38:00+00:00",  # latest ZIP modification, UTC, seconds
        series={},
    )
    files = {
        "universe.json": json_bytes(dict(as_of=SNAPSHOT, tickers=SYMBOLS)),
        "sectors.csv": csv_bytes([("ticker", "sector"), *((n, mapping[n]) for n in SYMBOLS)]),
    }
    for role, metadata, payload in matrices(raw, days):
        manifest["series"][role] = metadata
        files[f"prices-{role}.csv.gz"] = payload
    manifest["sha256"] = {name: digest(payload) for name, payload in files.items()}
    key = manifest["dataset_id"] = compute_dataset_id(manifest)
    files["manifest.json"] = json_bytes(manifest)
    with TemporaryDirectory(dir=output.parent) as temp:
        stage = Path(temp) / "package"
        stage.mkdir()
        for name, payload in files.items():
            (stage / name).write_bytes(payload)
        package = load_price_package(stage, expected_dataset_id=key)
        for role, info in package.series.items():
            for end in (date.fromisoformat(SIGNAL), info.end):
                package.read_prices(role=role, price_basis=info.price_basis, tickers=info.tickers,
                                    start=info.start, end=end,
                                    observed_at=daily_bar_available_at(end, calendar.tz))
        stage.rename(output)
    return key, len(days), sum(day < "2020-10-13" for day in days)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("raw", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    print("dataset_id, sessions, warmup:", build(args.raw, args.output))
