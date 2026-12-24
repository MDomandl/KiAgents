"""Deterministic synthetic PricePackage V1 with a bound valuation contract.

All tickers are fictitious (``ZZ…``); prices follow closed-form curves, so the
same arguments always produce byte-identical files and the same
``dataset_id``. Roles:

- ``strategy_close``: adjusted closes of the universe (XNYS)
- ``regime_close``: synthetic regime index under the ``^GSPC`` key (XNYS, provider close);
  ``regime="falling"`` lets it fall steadily below its 200-session average (HOLD demo)
- ``valuation_close``: unadjusted closes of the universe and one non-universe USD title (XNYS)
- ``valuation_close_xetr``: unadjusted close of one EUR title (XETR)
- ``fx_close``: ``EURUSD=X``, USD per EUR (XNYS)

``valuation.json`` declares currency, quantity basis "share" and complete
split coverage per instrument and is bound by ``dataset_id``; its SHA-256 is
returned for pinning.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import gzip
from hashlib import sha256
import json
import math
from pathlib import Path

import pandas as pd

from ...market_data_validation import TRADING_VENUE, daily_bar_available_at, trading_calendar
from ...price_datastore import compute_dataset_id
from ..market_data import VALUATION_FILE, VALUATION_FORMAT

UNIVERSE = (
    ("ZZAA", "Technology"), ("ZZAB", "Technology"), ("ZZAC", "Technology"),
    ("ZZBA", "Health Care"), ("ZZBB", "Health Care"),
    ("ZZCA", "Financials"), ("ZZCB-B", "Financials"),
    ("ZZDA", "Energy"), ("ZZDB", "Energy"),
    ("ZZEA", "Industrials"), ("ZZEB", "Industrials"),
    ("ZZFA", "Utilities"), ("ZZFB", "Utilities"),
    ("ZZGA", "Consumer Staples"),
)
OTHER_USD = "ZZXU"
OTHER_EUR = "ZZXE.DE"
REGIME = "^GSPC"
REGIME_CURVES = ("rising", "falling")
FX = "EURUSD=X"
SOURCE = "synthetic (aktien_oop.assistant.demo, keine Marktdaten)"


@dataclass(frozen=True)
class SyntheticPackage:
    path: Path
    dataset_id: str
    valuation_sha256: str
    observed_at: datetime

    def clock(self) -> datetime:
        """Pinned observation time for reproducible results."""
        return self.observed_at


def _curve(index: int, t: int) -> float:
    base = 40.0 + 13.0 * index
    drift = 0.0002 + 0.00007 * (index % 5)
    amplitude = 0.05 + 0.01 * (index % 4)
    period = 40.0 + 7.0 * index
    return base * math.exp(drift * t + amplitude * math.sin(2 * math.pi * t / period + index))


def _sessions(venue: str, start: date, end: date) -> list[date]:
    calendar = trading_calendar(venue, start, end, "synthetic_package")
    return [s.date() for s in calendar.sessions_in_range(pd.Timestamp(start), pd.Timestamp(end))]


def _matrix(sessions: list[date], columns: Mapping[str, list[str]]) -> bytes:
    lines = [",".join(["date", *columns])]
    for row, day in enumerate(sessions):
        lines.append(",".join([day.isoformat(), *(values[row] for values in columns.values())]))
    return gzip.compress(("\n".join(lines) + "\n").encode("ascii"), mtime=0)


def _json(value) -> bytes:
    return (json.dumps(value, sort_keys=True, indent=2, ensure_ascii=True, allow_nan=False) + "\n").encode("ascii")


def build_synthetic_package(target: Path, *, end: date, sessions: int = 300,
                            splits: Mapping[str, tuple[date, int]] | None = None,
                            events_end: date | None = None, regime: str = "rising") -> SyntheticPackage:
    """Write the package into the new or empty directory ``target``.

    ``end`` must be an XNYS session. ``splits`` maps a valuation ticker to
    (effective session, ratio); unadjusted closes before that session are
    ``ratio`` times higher, adjusted closes are unaffected. ``events_end``
    bounds the declared split coverage; by default it reaches the pinned
    observation date, so holdings entered on that day can still be valued.
    ``regime`` selects the regime curve; the default ``"rising"`` keeps the
    package byte-identical to earlier versions.
    """
    if regime not in REGIME_CURVES:
        raise ValueError(f"unknown regime curve {regime!r}")
    target = Path(target)
    if target.exists() and any(target.iterdir()):
        raise FileExistsError(target)
    splits = dict(splits or {})
    us_days = _sessions(TRADING_VENUE, end - timedelta(days=int(sessions * 1.6) + 30), end)
    if not us_days or us_days[-1] != end or len(us_days) < sessions:
        raise ValueError("end must be an XNYS session")
    us_days = us_days[-sessions:]
    start = us_days[0]
    eu_days = _sessions("XETR", start, end)
    tickers = [ticker for ticker, _ in UNIVERSE]
    valuation_tickers = [*tickers, OTHER_USD]
    unknown = set(splits) - {*valuation_tickers, OTHER_EUR}
    if unknown:
        raise ValueError(f"unknown split ticker {sorted(unknown)}")

    def series(index: int, days: list[date], ticker: str | None = None, digits: int = 4) -> list[str]:
        split = splits.get(ticker) if ticker else None
        values = []
        for t, day in enumerate(days):
            price = _curve(index, t)
            if split is not None and day < split[0]:
                price *= split[1]
            values.append(f"{price:.{digits}f}")
        return values

    strategy = {ticker: series(i, us_days) for i, ticker in enumerate(tickers)}
    valuation = {ticker: series(i, us_days, ticker) for i, ticker in enumerate(valuation_tickers)}
    xetr = {OTHER_EUR: series(len(valuation_tickers), eu_days, OTHER_EUR)}
    drift = 0.0003 if regime == "rising" else -0.001
    regime_close = {REGIME: [f"{4000 * math.exp(drift * t + 0.03 * math.sin(2 * math.pi * t / 120)):.2f}"
                             for t in range(len(us_days))]}
    fx = {FX: [f"{1.08 + 0.04 * math.sin(2 * math.pi * t / 90):.6f}" for t in range(len(us_days))]}

    files = {
        "universe.json": _json({"as_of": end.isoformat(), "tickers": tickers}),
        "sectors.csv": ("ticker,sector\n" + "".join(f"{t},{s}\n" for t, s in UNIVERSE)).encode("ascii"),
    }
    roles = {
        "strategy_close": ("adjusted_close", TRADING_VENUE, us_days, strategy),
        "regime_close": ("provider_close", TRADING_VENUE, us_days, regime_close),
        "valuation_close": ("provider_close", TRADING_VENUE, us_days, valuation),
        "valuation_close_xetr": ("provider_close", "XETR", eu_days, xetr),
        "fx_close": ("provider_close", TRADING_VENUE, us_days, fx),
    }
    metadata = {}
    for role, (basis, venue, days, columns) in roles.items():
        files[f"prices-{role}.csv.gz"] = _matrix(days, columns)
        metadata[role] = {"tickers": list(columns), "start": days[0].isoformat(), "end": days[-1].isoformat(),
                          "calendar": venue, "price_basis": basis}
    available = max(daily_bar_available_at(us_days[-1]),
                    daily_bar_available_at(eu_days[-1], trading_calendar("XETR", start, end, "synthetic").tz))
    observed_at = available.to_pydatetime().astimezone(timezone.utc)
    manifest = {
        "schema_version": 1, "purpose": "strategy_research", "binding_eligible": False,
        "price_history_provenance": "provider_point_in_time_unverified",
        "universe_provenance": "universe_point_in_time_unverified",
        "source": SOURCE, "library": {"name": "aktien_oop.assistant.demo", "version": "1"},
        "request": {"start": start.isoformat(), "end_exclusive": (end + timedelta(days=1)).isoformat()},
        "retrieved_at": observed_at.isoformat(), "series": metadata,
        "sha256": {name: sha256(data).hexdigest() for name, data in files.items()},
    }
    manifest["dataset_id"] = compute_dataset_id(manifest)

    coverage_end = (events_end or observed_at.date()).isoformat()

    def events(ticker: str) -> dict:
        listed = [{"date": splits[ticker][0].isoformat(), "ratio": str(splits[ticker][1])}] if ticker in splits else []
        return {"coverage": "complete", "start": start.isoformat(), "end": coverage_end, "splits": listed}

    contract = {
        "format": VALUATION_FORMAT, "dataset_id": manifest["dataset_id"],
        "instruments": [
            *({"symbol": ticker, "role": "valuation_close", "ticker": ticker, "currency": "USD",
               "quantity_basis": "share", "events": events(ticker)} for ticker in valuation_tickers),
            {"symbol": OTHER_EUR, "role": "valuation_close_xetr", "ticker": OTHER_EUR, "currency": "EUR",
             "quantity_basis": "share", "events": events(OTHER_EUR)},
        ],
        "fx": [{"base": "EUR", "quote": "USD", "role": "fx_close", "ticker": FX}],
    }
    files["manifest.json"] = _json(manifest)
    files[VALUATION_FILE] = _json(contract)
    target.mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        (target / name).write_bytes(data)
    return SyntheticPackage(target, manifest["dataset_id"], sha256(files[VALUATION_FILE]).hexdigest(), observed_at)
