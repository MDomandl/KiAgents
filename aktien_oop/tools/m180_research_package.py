"""Capture the fixed AP2a reference universe and build its Datastore V1 package."""

import argparse
import csv
from datetime import date, datetime, timedelta, timezone
import gzip
from hashlib import sha256
from io import BytesIO, StringIO
import json
import math
import os
from pathlib import Path
import platform
import subprocess
from tempfile import TemporaryDirectory
from urllib.parse import quote, urlencode
from zoneinfo import ZoneInfo
import zlib

import exchange_calendars
import pandas as pd

from aktien_oop.market_data_validation import daily_bar_available_at, trading_calendar
from aktien_oop.price_datastore import compute_dataset_id, load_price_package


UNIVERSE_DATE = "2026-11-30"
SECTORS = {
    "AAPL": "Information Technology",
    "AMT": "Real Estate",
    "APD": "Materials",
    "CAT": "Industrials",
    "CVX": "Energy",
    "DUK": "Utilities",
    "HD": "Consumer Discretionary",
    "JNJ": "Health Care",
    "JPM": "Financials",
    "MSFT": "Information Technology",
    "PG": "Consumer Staples",
    "VZ": "Communication Services",
}
START = date(2018, 8, 1)
END_EXCLUSIVE = date(2025, 10, 11)
ROLES = {
    "strategy_close": (tuple(SECTORS), "XNYS", "adjusted_close", "USD", "EQUITY"),
    "regime_close": (("^GSPC",), "XNYS", "provider_close", "USD", "INDEX"),
    "benchmark_close": (("SPY",), "XNYS", "adjusted_close", "USD", "ETF"),
    "benchmark2_close": (("SXR8.DE",), "XETR", "adjusted_close", "EUR", "ETF"),
}
TIMEZONES = {"XNYS": "America/New_York", "XETR": "Europe/Berlin"}
EXCHANGES = {"AAPL": "NMS", "MSFT": "NMS", "^GSPC": "SNP", "SPY": "PCX", "SXR8.DE": "GER"}
ENDPOINT = "https://query2.finance.yahoo.com/v8/finance/chart/"
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"


def digest(data):
    return sha256(data).hexdigest()


def json_bytes(value):
    return (json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")


def csv_bytes(rows):
    output = StringIO(newline="")
    csv.writer(output, lineterminator="\n").writerows(rows)
    return output.getvalue().encode("utf-8")


def chart_url(ticker, venue):
    tz = ZoneInfo(TIMEZONES[venue])
    params = {
        "period1": int(datetime.combine(START, datetime.min.time(), tz).timestamp()),
        "period2": int(datetime.combine(END_EXCLUSIVE, datetime.min.time(), tz).timestamp()),
        "interval": "1d",
        "includeAdjustedClose": "true",
        "events": "div,splits",
    }
    return ENDPOINT + quote(ticker, safe="") + "?" + urlencode(params)


def capture(directory):
    """Save unchanged Yahoo responses and evidence in a fresh local directory."""
    curl = "curl.exe" if os.name == "nt" else "curl"
    version = subprocess.check_output([curl, "--disable", "--version"], text=True).split()[1]
    directory.mkdir(parents=True, exist_ok=False)
    capture_info = {"client": {"name": "curl", "version": version}, "user_agent": USER_AGENT,
                    "responses": {}}
    for tickers, venue, _, _, _ in ROLES.values():
        for ticker in tickers:
            url = chart_url(ticker, venue)
            started_at = datetime.now(timezone.utc).isoformat()
            data = subprocess.check_output([
                curl, "--disable", "--fail", "--silent", "--show-error", "--connect-timeout", "10",
                "--max-time", "40", "--user-agent", USER_AGENT, url,
            ])
            filename = f"{ticker}.json"
            (directory / filename).write_bytes(data)
            capture_info["responses"][ticker] = {
                "url": url, "retrieval_started_at": started_at,
                "retrieved_at": datetime.now(timezone.utc).isoformat(),
                "file": filename, "sha256": digest(data), "bytes": len(data),
            }
            print(f"{ticker}: {len(data)} bytes", flush=True)
    (directory / "capture.json").write_bytes(json_bytes(capture_info))


def decode_series(data, ticker, venue, price_basis, currency, instrument):
    chart = json.loads(data)["chart"]
    if chart["error"] is not None or len(chart["result"] or []) != 1:
        raise ValueError(f"{ticker}: Yahoo chart did not return a single successful result")
    result, = chart["result"]
    meta = result["meta"]
    tz_name = TIMEZONES[venue]
    identity = {"symbol": ticker, "currency": currency, "exchangeTimezoneName": tz_name,
                "instrumentType": instrument, "exchangeName": EXCHANGES.get(ticker, "NYQ")}
    if any(meta.get(key) != value for key, value in identity.items()):
        raise ValueError(f"{ticker}: unexpected Yahoo identity/market metadata {meta!r}")
    dates = pd.to_datetime(result["timestamp"], unit="s", utc=True).tz_convert(tz_name).date
    indicators = result["indicators"]
    prices = (indicators["adjclose"][0]["adjclose"] if price_basis == "adjusted_close"
              else indicators["quote"][0]["close"])
    if not len(dates) == len(prices) or len(set(dates)) != len(dates):
        raise ValueError(f"{ticker}: inconsistent observations or duplicate local session dates")
    source_identity = {**identity, "fullExchangeName": meta["fullExchangeName"]}
    if venue == "XETR" and source_identity["fullExchangeName"] != "XETRA":
        raise ValueError(f"{ticker}: expected Yahoo XETRA listing, got {source_identity!r}")
    return dict(zip(dates, prices, strict=True)), source_identity, result.get("events", {})


def matrix_for_role(directory, records, role, spec):
    tickers, venue, price_basis, currency, instrument = spec
    last_day = END_EXCLUSIVE - timedelta(days=1)
    calendar = trading_calendar(venue, START, last_day, role)
    sessions = list(calendar.sessions_in_range(pd.Timestamp(START), pd.Timestamp(last_day)).date)
    series = {}
    diagnostics = {}
    for ticker in tickers:
        record = records[ticker]
        filename = f"{ticker}.json"
        if record["file"] != filename or record["url"] != chart_url(ticker, venue):
            raise ValueError(f"{ticker}: capture metadata differs from the fixed request")
        data = (directory / filename).read_bytes()
        if digest(data) != record["sha256"] or len(data) != record["bytes"]:
            raise ValueError(f"{ticker}: capture hash or size differs")
        completed = datetime.fromisoformat(record["retrieved_at"])
        started = datetime.fromisoformat(record["retrieval_started_at"])
        if not daily_bar_available_at(sessions[-1], calendar.tz) <= started <= completed:
            raise ValueError(f"{ticker}: capture dates violate the final-session availability boundary")
        values, identity, events = decode_series(data, ticker, venue, price_basis, currency, instrument)
        missing = [day.isoformat() for day in sessions if values.get(day) is None]
        invalid = [day.isoformat() for day, value in values.items()
                   if value is not None and (type(value) not in (int, float) or not 0 < value < math.inf)]
        extra = sorted(values.keys() - set(sessions))
        diagnostics[ticker] = {
            "provider_identity": identity,
            "provider_rows": len(values),
            "missing_sessions": missing,
            "invalid_observations": invalid,
            "excluded_non_session_observations": [day.isoformat() for day in extra],
            "dividends_reported": len(events.get("dividends", {})),
            "splits_reported": list(events.get("splits", {}).values()),
        }
        series[ticker] = values
    metadata = {"tickers": tickers, "calendar": venue, "price_basis": price_basis,
                "start": sessions[0].isoformat(), "end": sessions[-1].isoformat()}
    rows = ([day.isoformat(), *(series[ticker].get(day) for ticker in tickers)] for day in sessions)
    return metadata, csv_bytes([("date", *tickers), *rows]), {
        "expected_sessions": len(sessions), "tickers": diagnostics,
    }


def build(directory, output, diagnostics_path):
    """Rebuild from verified capture bytes without making network requests."""
    capture_info = json.loads((directory / "capture.json").read_bytes())
    records = capture_info["responses"]
    if set(records) != set().union(*(spec[0] for spec in ROLES.values())):
        raise ValueError("Capture symbols differ from the preselected universe and auxiliary series")
    manifest = {
        "schema_version": 1,
        "purpose": "strategy_research",
        "binding_eligible": False,
        "price_history_provenance": "provider_point_in_time_unverified",
        "universe_provenance": "universe_point_in_time_unverified",
        "source": "Yahoo Finance Chart API (query2.finance.yahoo.com)",
        "library": capture_info["client"],
        "request": {"start": START.isoformat(), "end_exclusive": END_EXCLUSIVE.isoformat()},
        "retrieved_at": max(datetime.fromisoformat(record["retrieved_at"])
                            for record in records.values()).isoformat(),
        "series": {},
    }
    files = {
        "universe.json": json_bytes({"as_of": UNIVERSE_DATE, "tickers": tuple(SECTORS)}),
        "sectors.csv": csv_bytes([("ticker", "sector"), *SECTORS.items()]),
    }
    diagnostics = {"build_environment": {"python": platform.python_version(),
                    "pandas": pd.__version__, "exchange_calendars": exchange_calendars.__version__,
                    "zlib": zlib.ZLIB_RUNTIME_VERSION}, "roles": {}}
    for role, spec in ROLES.items():
        manifest["series"][role], csv_data, diagnostics["roles"][role] = matrix_for_role(
            directory, records, role, spec,
        )
        buffer = BytesIO()
        with gzip.GzipFile(fileobj=buffer, mode="wb", filename="", mtime=0) as stream:
            stream.write(csv_data)
        files[f"prices-{role}.csv.gz"] = buffer.getvalue()
    with diagnostics_path.open("xb") as stream:
        stream.write(json_bytes(diagnostics))
    if any(info["missing_sessions"] or info["invalid_observations"]
           for role in diagnostics["roles"].values() for info in role["tickers"].values()):
        raise ValueError(f"Required series contain gaps or invalid prices. See {diagnostics_path}")

    manifest["sha256"] = {name: digest(data) for name, data in files.items()}
    dataset_id = manifest["dataset_id"] = compute_dataset_id(manifest)
    files["manifest.json"] = json_bytes(manifest)
    output.mkdir(parents=True, exist_ok=True)
    destination = output / dataset_id.replace(":", "-")
    with TemporaryDirectory(dir=output) as scratch:
        staging = Path(scratch) / "package"
        staging.mkdir()
        for name, data in files.items():
            (staging / name).write_bytes(data)
        load_price_package(staging, expected_dataset_id=dataset_id)
        if destination.exists():
            raise FileExistsError(destination)
        staging.rename(destination)
    print(f"{dataset_id}\n{destination}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    capture_cmd = commands.add_parser("capture")
    capture_cmd.add_argument("directory", type=Path)
    build_cmd = commands.add_parser("build")
    build_cmd.add_argument("directory", type=Path)
    build_cmd.add_argument("output", type=Path)
    build_cmd.add_argument("diagnostics", type=Path)
    args = parser.parse_args()
    if args.command == "capture":
        capture(args.directory.resolve())
    else:
        build(args.directory.resolve(), args.output.resolve(), args.diagnostics.resolve())


if __name__ == "__main__":
    main()
