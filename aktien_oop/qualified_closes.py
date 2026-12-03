"""Read the explicitly approved offline M1.80 model-close snapshot."""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import stat
from zoneinfo import ZoneInfo

from .core_calc import DataQualityError, quality_issue, trading_calendar
from .portfolio_accounting import ModelClose, ModelCosts, PortfolioState, RebalancePlan
from .rebalance import TRADING_TIMEZONE, TRADING_VENUE


# The prior offline qualification approved this exact manifest and only the
# BRK-B coverage below. The manifest pins the price and independent evidence
# files. Adding another release requires a reviewed code change.
_MANIFEST_SHA256 = "7fa2a6b06c3317273f751fb3d25ebd7543084949ea2c57ed0d771e2362193349"
_START = date(2025, 2, 7)
_END = date(2025, 2, 14)
_TICKER = "BRK-B"
_CURRENCY = "USD"
_LISTING = "Berkshire Hathaway Class B, NYSE"
_PRICE_BASIS = "session_close_usd_per_class_b_share"
_SOURCE = "Yahoo Finance via yfinance.Ticker.history and history_metadata"
_PROVENANCE = "provider_point_in_time_unverified"
_FILES = ("evidenz.json", "pruefplan.md", "qualify.py", "yahoo.json")
_CHECKS = ("issuer_2025_10k", "issuer_2025_q1_class_b_rollforward", "split_register_crosscheck",
           "close_crosscheck")
_CROSSCHECK_TOLERANCE = 0.0001
_MAX_FILE_BYTES = 64 * 1024


@dataclass(frozen=True)
class QualifiedCloseHistory:
    """Approved closes for the requested sessions, with reproducible origin."""

    dataset_id: str
    source: str
    price_history_provenance: str
    binding_eligible: bool
    listing: str
    price_basis: str
    closes: tuple[ModelClose, ...]


@dataclass(frozen=True)
class QualifiedAccountingReplay:
    manifest: Path
    initial_state: PortfolioState
    end: date
    schedule: tuple[tuple[RebalancePlan, ModelCosts], ...]
    valuation_costs: ModelCosts


@dataclass(frozen=True)
class QualifiedAccountingObservation:
    manifest: Path
    state: PortfolioState
    session: date
    observed_at: datetime
    costs: ModelCosts
    plan: RebalancePlan | None = None


def _fail(code, field, *, ticker=None, session=None):
    raise DataQualityError([quality_issue(code, session, "qualified_closes", ticker=ticker, field=field)])


def _read_file(path):
    try:
        info = path.lstat()
        is_regular = stat.S_ISREG(info.st_mode) and not _is_reparse_point(info)
        if is_regular:
            with path.open("rb") as stream:
                data = stream.read(_MAX_FILE_BYTES + 1)
    except (OSError, ValueError):
        _fail("QUALIFIED_FILE_UNREADABLE", path.name)
    if not is_regular:
        _fail("QUALIFIED_FILE_UNREADABLE", path.name)
    if len(data) > _MAX_FILE_BYTES:
        _fail("QUALIFIED_FILE_TOO_LARGE", path.name)
    return data


def _is_reparse_point(info):
    return bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _local_manifest(path):
    path = Path(path).absolute()
    if path.as_posix().startswith("//") or path.is_reserved():
        _fail("QUALIFIED_NONLOCAL_PATH", path.name)
    # Check ancestors from the root down without resolving symlinks or junctions.
    for parent in reversed(path.parents):
        try:
            info = parent.lstat()
        except (OSError, ValueError):
            _fail("QUALIFIED_FILE_UNREADABLE", path.name)
        if not stat.S_ISDIR(info.st_mode) or _is_reparse_point(info):
            _fail("QUALIFIED_NONLOCAL_PATH", path.name)
    return path


def _unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON field")
        result[key] = value
    return result


def _read_json(data, name):
    try:
        value = json.loads(data, object_pairs_hook=_unique_fields)
    except (ValueError, RecursionError):
        _fail("QUALIFIED_INVALID_JSON", name)
    if not isinstance(value, dict):
        _fail("QUALIFIED_INVALID_JSON", name)
    return value


def _package(path):
    data = _read_file(path)
    digest = sha256(data).hexdigest()
    if digest != _MANIFEST_SHA256:
        _fail("QUALIFIED_MANIFEST_NOT_APPROVED", path.name)
    manifest = _read_json(data, path.name)
    if manifest.get("base_currency") != _CURRENCY:
        _fail("QUALIFIED_CURRENCY_MISMATCH", "base_currency")
    expected = {"schema_version": 1, "source": _SOURCE, "session_calendar": TRADING_VENUE,
                "price_history_provenance": _PROVENANCE, "provider_revision": None,
                "interval_end_inclusive": _END.isoformat(), "universe": [_TICKER, "AAPL"]}
    if (any(key not in manifest or manifest[key] != value for key, value in expected.items())
            or type(manifest["schema_version"]) is not int or manifest.get("binding_eligible") is not False):
        _fail("QUALIFIED_MANIFEST_CONFLICT", path.name)
    request = manifest.get("request_parameters")
    if (not isinstance(request, dict) or request.get("start") != _START.isoformat()
            or request.get("end") != (_END + timedelta(days=1)).isoformat()
            or request.get("interval") != "1d" or request.get("actions") is not True):
        _fail("QUALIFIED_MANIFEST_CONFLICT", "request_parameters")
    if any(request.get(flag) is not False for flag in ("auto_adjust", "back_adjust", "repair")):
        _fail("QUALIFIED_PRICE_BASIS_CONFLICT", "request_parameters")

    hashes = manifest.get("sha256")
    if not isinstance(hashes, dict) or hashes.keys() != set(_FILES):
        _fail("QUALIFIED_MANIFEST_CONFLICT", "sha256")
    files = {}
    for name in _FILES:
        expected_digest = hashes[name]
        if not isinstance(expected_digest, str) or re.fullmatch(r"[0-9a-f]{64}", expected_digest) is None:
            _fail("QUALIFIED_MANIFEST_CONFLICT", name)
        files[name] = _read_file(path.parent / name)
        if sha256(files[name]).hexdigest() != expected_digest:
            _fail("QUALIFIED_FILE_HASH_MISMATCH", name)
    return digest, _read_json(files["evidenz.json"], "evidenz.json"), _read_json(files["yahoo.json"], "yahoo.json")


def _approved_instrument(ticker, evidence, quotes):
    if ticker == "AAPL":
        _fail("QUALIFIED_EVENT_UNSUPPORTED", "2025-02-10 cash dividend", ticker=ticker, session=date(2025, 2, 10))
    if ticker != _TICKER:
        _fail("QUALIFIED_INSTRUMENT_NOT_APPROVED", "ticker", ticker=ticker)
    reference = evidence.get(ticker)
    instrument = quotes.get(ticker)
    if not isinstance(reference, dict):
        _fail("QUALIFIED_EVENT_EVIDENCE_MISSING", "evidenz.json", ticker=ticker)
    if not isinstance(instrument, dict) or not isinstance(instrument.get("metadata"), dict):
        _fail("QUALIFIED_INSTRUMENT_CONFLICT", "metadata", ticker=ticker)
    metadata = instrument["metadata"]
    if metadata.get("currency") != _CURRENCY:
        _fail("QUALIFIED_CURRENCY_MISMATCH", "metadata.currency", ticker=ticker)
    identity = {"symbol": ticker, "exchangeName": "NYQ", "fullExchangeName": "NYSE", "instrumentType": "EQUITY",
                "exchangeTimezoneName": TRADING_TIMEZONE, "dataGranularity": "1d"}
    if (any(metadata.get(key) != value for key, value in identity.items())
            or reference.get("symbol_at_exchange") != "BRK.B" or reference.get("listing") != _LISTING
            or reference.get("yahoo_exchange") != identity["exchangeName"]):
        _fail("QUALIFIED_INSTRUMENT_CONFLICT", "listing", ticker=ticker)

    sources = reference.get("sources")
    if (not isinstance(sources, dict) or any(not isinstance(sources.get(key), str) or not sources[key].strip()
                                             for key in _CHECKS)
            or "events_in_window" not in reference):
        _fail("QUALIFIED_EVENT_EVIDENCE_MISSING", "sources/events_in_window", ticker=ticker)
    if reference["events_in_window"] != []:
        _fail("QUALIFIED_EVENT_EVIDENCE_CONFLICT", "events_in_window", ticker=ticker)
    return instrument, reference.get("usd_close_crosscheck")


def _number(value):
    # Accept JSON numbers only. Normalise overflow into the ordinary invalid-price path.
    if type(value) in (int, float):
        try:
            return float(value)
        except OverflowError:
            pass
    return math.nan


def _session(row, market_timezone):
    try:
        stamp = datetime.fromisoformat(row["timestamp"])
    except (KeyError, TypeError, ValueError):
        _fail("QUALIFIED_INVALID_SESSION", "timestamp", ticker=_TICKER)
    midnight = datetime.combine(stamp.date(), time.min, market_timezone)
    if stamp.time() != time.min or stamp.utcoffset() != midnight.utcoffset():
        _fail("QUALIFIED_INVALID_SESSION", "timestamp", ticker=_TICKER, session=stamp.date())
    return stamp.date()


def _session_prices(instrument, crosscheck, sessions):
    if not isinstance(crosscheck, dict) or crosscheck.keys() != {day.isoformat() for day in sessions}:
        _fail("QUALIFIED_PRICE_BASIS_CONFLICT", "usd_close_crosscheck", ticker=_TICKER)
    rows = instrument.get("rows")
    if not isinstance(rows, list):
        _fail("QUALIFIED_MISSING_CLOSE", "rows", ticker=_TICKER)
    prices = {}
    market_timezone = ZoneInfo(TRADING_TIMEZONE)
    for row in rows:
        if not isinstance(row, dict):
            _fail("QUALIFIED_INVALID_CLOSE", "rows", ticker=_TICKER)
        day = _session(row, market_timezone)
        if day not in sessions:
            _fail("QUALIFIED_INVALID_SESSION", "timestamp", ticker=_TICKER, session=day)
        if day in prices:
            _fail("QUALIFIED_DUPLICATE_CLOSE", "Close", ticker=_TICKER, session=day)
        if any(_number(row.get(field)) != 0 for field in ("Dividends", "Stock Splits")) or (
            "Capital Gains" in row and _number(row["Capital Gains"]) != 0
        ):
            _fail("QUALIFIED_EVENT_EVIDENCE_CONFLICT", "provider_actions", ticker=_TICKER, session=day)
        close, adjusted, check = (_number(value) for value in
                                  (row.get("Close"), row.get("Adj Close"), crosscheck[day.isoformat()]))
        if not math.isfinite(close) or close <= 0:
            _fail("QUALIFIED_INVALID_CLOSE", "Close", ticker=_TICKER, session=day)
        if (not math.isfinite(adjusted) or adjusted <= 0 or not math.isfinite(check) or check <= 0
                or round(close, 2) <= 0 or round(close, 2) != check
                or abs(adjusted - close) > _CROSSCHECK_TOLERANCE or abs(check - close) > _CROSSCHECK_TOLERANCE):
            _fail("QUALIFIED_PRICE_BASIS_CONFLICT", "Close/Adj Close/usd_close_crosscheck", ticker=_TICKER, session=day)
        prices[day] = check  # Same observed close, represented at the published cent precision.
    missing = sessions - prices.keys()
    if missing:
        _fail("QUALIFIED_MISSING_CLOSE", "Close", ticker=_TICKER, session=min(missing))
    return prices


def load_qualified_model_closes(manifest_path: Path | str, ticker: str, *,
                                start: date, end: date) -> QualifiedCloseHistory:
    """Validate the whole approved window and return the inclusive session slice.

    Supply a local-disk snapshot and two approved XNYS session boundaries.
    The booking core enforces when a close is available under D6.
    """
    digest, evidence, quotes = _package(_local_manifest(manifest_path))
    instrument, crosscheck = _approved_instrument(ticker, evidence, quotes)
    if type(start) is not date or type(end) is not date or not _START <= start <= end <= _END:
        _fail("QUALIFIED_WINDOW_NOT_APPROVED", "start/end", ticker=ticker)
    calendar = trading_calendar(TRADING_VENUE, _START, _END, "qualified_closes")
    sessions = set(calendar.sessions_in_range(_START, _END).date)
    if start not in sessions or end not in sessions:
        _fail("QUALIFIED_INVALID_SESSION", "start/end", ticker=ticker)
    prices = _session_prices(instrument, crosscheck, sessions)
    closes = tuple(ModelClose(day, _CURRENCY, {ticker: prices[day]}) for day in sorted(sessions) if start <= day <= end)
    if any(ticker not in close.prices for close in closes):
        _fail("QUALIFIED_INSTRUMENT_CONFLICT", "model_ticker", ticker=ticker)
    return QualifiedCloseHistory(f"sha256:{digest}", _SOURCE, _PROVENANCE, False, _LISTING, _PRICE_BASIS, closes)
