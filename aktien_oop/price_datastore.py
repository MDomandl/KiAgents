"""Read explicitly pinned, versioned daily research prices from local files."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import ExitStack, contextmanager
import csv
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone, tzinfo
import errno
import gzip
from hashlib import sha256
from io import BytesIO, StringIO
import json
import math
import os
from pathlib import Path, PureWindowsPath
import re
import stat
from types import MappingProxyType
import zlib

import pandas as pd

from .market_data_validation import (
    TRADING_VENUE,
    DataQualityError,
    daily_bar_available_at,
    quality_issue,
    trading_calendar,
)


STRATEGY_ROLE = "strategy_close"
RESEARCH_PURPOSE = "strategy_research"
NAV_PURPOSE = "qualified_model_nav"
_PRICE_BASES = ("adjusted_close", "provider_close")
_CALENDARS = (TRADING_VENUE, "XETR")
_HASH = re.compile(r"[a-f0-9]{64}")
_DATASET_ID = re.compile(r"sha256:[a-f0-9]{64}")
_ROLE = re.compile(r"[a-z][a-z0-9_]{0,31}")
_TICKER = re.compile(r"[A-Z0-9^][A-Z0-9.^=_-]{0,31}")
_MANIFEST_FIELDS = {
    "schema_version", "dataset_id", "purpose", "binding_eligible", "price_history_provenance",
    "universe_provenance", "source", "library", "request", "retrieved_at", "series", "sha256",
}
_METADATA_LIMIT = 1024 * 1024
_COMPRESSED_LIMIT = 64 * 1024 * 1024
_CSV_LIMIT = 128 * 1024 * 1024


def _fail(code: str, field: str, *, session=None, **details):
    raise DataQualityError([quality_issue(code, session, "price_datastore", field=field, **details)])


@dataclass(frozen=True, eq=False)
class PriceWindow:
    dataset_id: str
    role: str
    price_basis: str
    calendar: str
    prices: pd.DataFrame = field(repr=False, compare=False)


@dataclass(frozen=True)
class _PriceSeries:
    price_basis: str
    calendar: str
    market_timezone: tzinfo
    prices: pd.DataFrame


@dataclass(frozen=True)
class SeriesCoverage:
    tickers: tuple[str, ...]
    calendar: str
    price_basis: str
    start: date
    end: date


@dataclass(frozen=True)
class PricePackage:
    dataset_id: str
    source: str
    retrieved_at: datetime
    universe_as_of: date
    universe: tuple[str, ...]
    sectors: Mapping[str, str]
    price_history_provenance: str
    universe_provenance: str
    _series: Mapping[str, _PriceSeries] = field(repr=False, compare=False)
    purpose: str = field(init=False, default=RESEARCH_PURPOSE)
    binding_eligible: bool = field(init=False, default=False)

    @property
    def series(self) -> Mapping[str, SeriesCoverage]:
        """Coverage and roles from the validated package, without reopening its files."""
        return MappingProxyType({
            role: SeriesCoverage(tuple(series.prices.columns), series.calendar, series.price_basis,
                                 series.prices.index[0].date(), series.prices.index[-1].date())
            for role, series in self._series.items()
        })

    def read_prices(self, *, role: str, price_basis: str, tickers: Sequence[str],
                    start: date, end: date, observed_at: datetime) -> PriceWindow:
        """Return required prices for an inclusive date window, subject to D6."""
        return self._read_prices(role=role, price_basis=price_basis, tickers=tickers, start=start,
                                 end=end, observed_at=observed_at, history_starts={})

    def _read_prices(self, *, role, price_basis, tickers, start, end, observed_at,
                     history_starts: Mapping[str, date]) -> PriceWindow:
        series = self._series.get(role) if isinstance(role, str) else None
        if series is None:
            _fail("PACKAGE_UNKNOWN_ROLE", "role", role=role)
        if price_basis != series.price_basis:
            _fail("PACKAGE_PRICE_BASIS_MISMATCH", "price_basis", role=role, expected=series.price_basis)
        if (type(start) is not date or type(end) is not date
                or not series.prices.index[0].date() <= start <= end <= series.prices.index[-1].date()):
            _fail("PACKAGE_WINDOW_OUTSIDE_COVERAGE", "start/end", role=role)
        if not isinstance(observed_at, datetime) or pd.isna(observed_at) or observed_at.utcoffset() is None:
            _fail("PACKAGE_INVALID_OBSERVATION_TIME", "observed_at", role=role)
        if isinstance(tickers, (str, bytes)) or not isinstance(tickers, Sequence):
            _fail("PACKAGE_INVALID_TICKERS", "tickers", role=role)
        names = _tickers(tickers, role=role)
        for ticker in names:
            if ticker not in series.prices.columns:
                _fail("PACKAGE_TICKER_NOT_IN_ROLE", "tickers", role=role, ticker=ticker)
        prices = series.prices.loc[pd.Timestamp(start):pd.Timestamp(end), list(names)]
        if not prices.empty and observed_at < daily_bar_available_at(prices.index[-1], series.market_timezone):
            _fail("PACKAGE_CLOSE_NOT_YET_AVAILABLE", "observed_at", role=role, session=prices.index[-1])
        missing = prices.isna()
        for ticker, first in history_starts.items():
            # Check the package prefix, even when the requested slice starts later.
            if (role != STRATEGY_ROLE or ticker not in names or type(first) is not date
                    or not series.prices.index[0].date() < first <= end
                    or series.prices.loc[:pd.Timestamp(end), ticker].first_valid_index() != pd.Timestamp(first)):
                _fail("INVALID_RESEARCH_HISTORY_START", "first", role=role, ticker=ticker)
            missing.loc[prices.index < pd.Timestamp(first), ticker] = False
        missing_rows, missing_cols = missing.to_numpy().nonzero()
        if len(missing_rows):
            _fail("PACKAGE_MISSING_PRICE", "price", role=role,
                  ticker=names[missing_cols[0]], session=prices.index[missing_rows[0]])
        return PriceWindow(self.dataset_id, role, series.price_basis, series.calendar, prices.copy())


def compute_dataset_id(manifest: Mapping[str, object]) -> str:
    """Hash canonical JSON of the manifest excluding its dataset_id field."""
    payload = dict(manifest)
    payload.pop("dataset_id", None)
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    return f"sha256:{sha256(canonical.encode('ascii')).hexdigest()}"


def _is_reparse_point(info: os.stat_result) -> bool:
    return bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _local_path(path: str | Path) -> Path:
    raw = os.fspath(path)
    if not isinstance(raw, str) or "\0" in raw or raw.replace("\\", "/").startswith("//"):
        _fail("PACKAGE_UNSAFE_PATH", "package_dir")
    directory = Path(raw)
    if not directory.is_absolute() or not directory.name or ".." in directory.parts:
        _fail("PACKAGE_UNSAFE_PATH", "package_dir")
    if os.name == "nt":
        from ctypes import windll

        if (any(PureWindowsPath(part).is_reserved() or ":" in part or part.endswith((" ", "."))
                for part in directory.parts[1:]) or windll.kernel32.GetDriveTypeW(directory.anchor) != 3):
            _fail("PACKAGE_UNSAFE_PATH", "package_dir")
    return directory


def _windows_handle(path: Path, *, directory: bool = False):
    import _winapi

    # Open the entry itself and deny write/delete sharing while it is inspected.
    share_read = 0x00000001
    open_reparse_point = 0x00200000
    backup_semantics = 0x02000000 if directory else 0
    return _winapi.CreateFile(str(path), _winapi.GENERIC_READ, share_read,
                              0, _winapi.OPEN_EXISTING, open_reparse_point | backup_semantics, 0)


@dataclass(frozen=True)
class _PackageDirectory:
    path: Path
    fd: int | None


@contextmanager
def _local_directory(path: str | Path):
    directory = _local_path(path)
    with ExitStack() as stack:
        fd = None
        try:
            if os.name == "nt":
                from _winapi import CloseHandle

                # Hold each parent before opening its child so a junction cannot
                # be installed in an already checked path during the read.
                for parent in (*reversed(directory.parents), directory):
                    if parent.name:
                        handle = _windows_handle(parent, directory=True)
                        stack.callback(CloseHandle, handle)
                    info = parent.lstat()
                    if not stat.S_ISDIR(info.st_mode) or _is_reparse_point(info):
                        _fail("PACKAGE_UNSAFE_PATH", "package_dir")
            else:
                flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
                for part in directory.parts:
                    info = os.stat(part, dir_fd=fd, follow_symlinks=False)
                    if not stat.S_ISDIR(info.st_mode):
                        _fail("PACKAGE_UNSAFE_PATH", "package_dir")
                    fd = os.open(part, flags, dir_fd=fd)
                    stack.callback(os.close, fd)
        except OSError:
            _fail("PACKAGE_DIRECTORY_UNREADABLE", "package_dir")
        yield _PackageDirectory(directory, fd)


def _open_file(directory: _PackageDirectory, name: str) -> int:
    if directory.fd is not None:
        return os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory.fd)
    from _winapi import CloseHandle
    import msvcrt

    handle = _windows_handle(directory.path / name)
    try:
        return msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except OSError:
        CloseHandle(handle)
        raise


def _read_file(directory: _PackageDirectory, name: str, limit: int) -> bytes:
    try:
        info = os.stat(directory.path / name if directory.fd is None else name,
                       dir_fd=directory.fd, follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode) or _is_reparse_point(info) or info.st_nlink != 1:
            _fail("PACKAGE_UNSAFE_PATH", name)
        if info.st_size > limit:
            _fail("PACKAGE_FILE_TOO_LARGE", name)
        with os.fdopen(_open_file(directory, name), "rb") as stream:
            opened = os.fstat(stream.fileno())
            if (not os.path.samestat(info, opened) or not stat.S_ISREG(opened.st_mode)
                    or _is_reparse_point(opened) or opened.st_nlink != 1):
                _fail("PACKAGE_UNSAFE_PATH", name)
            data = stream.read(limit + 1)
    except FileNotFoundError:
        _fail("PACKAGE_FILE_MISSING", name)
    except OSError as error:
        if error.errno == errno.ELOOP:
            _fail("PACKAGE_UNSAFE_PATH", name)
        _fail("PACKAGE_FILE_UNREADABLE", name)
    if len(data) > limit:
        _fail("PACKAGE_FILE_TOO_LARGE", name)
    return data


def _unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON field")
    return result


def _json(data: bytes, name: str, fields: set[str]) -> dict:
    try:
        value = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_fields)
    except (ValueError, RecursionError):
        _fail("PACKAGE_INVALID_JSON", name)
    return _record(value, fields, name)


def _record(value, fields: set[str], field: str) -> dict:
    if not isinstance(value, dict) or value.keys() != fields:
        _fail("PACKAGE_INVALID_METADATA", field)
    return value


def _text(value, field: str) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        _fail("PACKAGE_INVALID_METADATA", field)
    return value


def _day(value, field: str, *, role: str | None = None) -> date:
    try:
        day = date.fromisoformat(value)
        if day.isoformat() == value:
            return day
    except (TypeError, ValueError):
        pass
    _fail("PACKAGE_INVALID_DATE", field, role=role)


def _tickers(values: Sequence, *, role: str | None = None) -> tuple[str, ...]:
    if not values or any(not isinstance(value, str) or not _TICKER.fullmatch(value) for value in values):
        _fail("PACKAGE_INVALID_TICKERS", "tickers", role=role)
    if len(set(values)) != len(values):
        _fail("PACKAGE_DUPLICATE_TICKER", "tickers", role=role)
    return tuple(values)


def _ticker_list(value, *, role: str | None = None) -> tuple[str, ...]:
    if not isinstance(value, list):
        _fail("PACKAGE_INVALID_TICKERS", "tickers", role=role)
    return _tickers(value, role=role)


def _read_manifest(directory: _PackageDirectory, expected_dataset_id: str) -> dict:
    manifest = _json(_read_file(directory, "manifest.json", _METADATA_LIMIT), "manifest.json", _MANIFEST_FIELDS)
    try:
        actual_id = compute_dataset_id(manifest)
    except (ValueError, RecursionError):
        _fail("PACKAGE_INVALID_JSON", "manifest.json")
    if manifest["dataset_id"] != actual_id or expected_dataset_id != actual_id:
        _fail("PACKAGE_DATASET_ID_MISMATCH", "dataset_id", expected=expected_dataset_id, calculated=actual_id)
    if type(manifest["schema_version"]) is not int or manifest["schema_version"] != 1:
        _fail("PACKAGE_INVALID_METADATA", "schema_version")
    if manifest["purpose"] == NAV_PURPOSE or manifest["binding_eligible"] is not False:
        _fail("PACKAGE_NAV_NOT_AUTHORIZED", "purpose/binding_eligible")
    if manifest["purpose"] != RESEARCH_PURPOSE:
        _fail("PACKAGE_INVALID_METADATA", "purpose")
    if manifest["price_history_provenance"] != "provider_point_in_time_unverified":
        _fail("PACKAGE_INVALID_METADATA", "price_history_provenance")
    if manifest["universe_provenance"] != "universe_point_in_time_unverified":
        _fail("PACKAGE_INVALID_METADATA", "universe_provenance")
    return manifest


def _verified_file(directory: _PackageDirectory, name: str, hashes: dict, limit: int = _METADATA_LIMIT) -> bytes:
    expected = hashes[name]
    if not isinstance(expected, str) or not _HASH.fullmatch(expected):
        _fail("PACKAGE_INVALID_HASH", name)
    data = _read_file(directory, name, limit)
    if sha256(data).hexdigest() != expected:
        _fail("PACKAGE_HASH_MISMATCH", name)
    return data


def _csv(data: bytes):
    return csv.reader(StringIO(data.decode("utf-8"), newline=""), strict=True)


def _sector_map(data: bytes, universe: tuple[str, ...]) -> Mapping[str, str]:
    sectors = {}
    try:
        rows = _csv(data)
        if next(rows, None) != ["ticker", "sector"]:
            _fail("PACKAGE_INVALID_CSV", "sectors.csv")
        for row in rows:
            if len(row) != 2 or row[0] in sectors:
                _fail("PACKAGE_SECTOR_CONFLICT", "sectors.csv")
            ticker, sector = row
            sectors[ticker] = _text(sector, "sectors.csv")
    except (csv.Error, UnicodeError):
        _fail("PACKAGE_INVALID_CSV", "sectors.csv")
    if sectors.keys() != set(universe):
        _fail("PACKAGE_SECTOR_CONFLICT", "sectors.csv")
    return MappingProxyType(sectors)


def _matrix_name(role: str) -> str:
    return f"prices-{role}.csv.gz"


def _price(value: str, role: str, ticker: str, session: date) -> float:
    if value == "":
        return math.nan  # Explicit research gaps are checked when the ticker is requested.
    try:
        number = float(value)
    except ValueError:
        _fail("PACKAGE_NONNUMERIC_PRICE", "price", role=role, ticker=ticker, session=session)
    if not math.isfinite(number):
        _fail("PACKAGE_NONFINITE_PRICE", "price", role=role, ticker=ticker, session=session)
    if number <= 0:
        _fail("PACKAGE_NONPOSITIVE_PRICE", "price", role=role, ticker=ticker, session=session)
    return number


def _matrix(data: bytes, role: str, tickers: tuple[str, ...], sessions: pd.DatetimeIndex) -> pd.DataFrame:
    name = _matrix_name(role)
    try:
        with gzip.GzipFile(fileobj=BytesIO(data)) as stream:
            csv_bytes = stream.read(_CSV_LIMIT + 1)
        if len(csv_bytes) > _CSV_LIMIT:
            _fail("PACKAGE_FILE_TOO_LARGE", name, role=role)
        rows = _csv(csv_bytes)
        header = next(rows, [])
        if not header or header[0] != "date":
            _fail("PACKAGE_INVALID_CSV", name, role=role)
        if _tickers(header[1:], role=role) != tickers:
            _fail("PACKAGE_TICKER_METADATA_CONFLICT", name, role=role)
        values = {}
        for row in rows:
            if len(row) != len(header):
                _fail("PACKAGE_INVALID_CSV", name, role=role)
            session = _day(row[0], "date", role=role)
            if session in values:
                _fail("PACKAGE_DUPLICATE_SESSION", "date", role=role, session=session)
            values[session] = [_price(value, role, ticker, session) for ticker, value in zip(tickers, row[1:])]
    except (csv.Error, UnicodeError, OSError, EOFError, zlib.error):
        _fail("PACKAGE_INVALID_CSV", name, role=role)
    expected = set(sessions.date)
    if values.keys() - expected:
        _fail("PACKAGE_UNEXPECTED_SESSION", "date", role=role, session=min(values.keys() - expected))
    if expected - values.keys():
        _fail("PACKAGE_MISSING_SESSION", "date", role=role, session=min(expected - values.keys()))
    if tuple(values) != tuple(sessions.date):
        _fail("PACKAGE_UNSORTED_SESSIONS", "date", role=role)
    return pd.DataFrame(values.values(), index=sessions.rename("date"), columns=tickers, dtype=float)


def _load_series(directory: _PackageDirectory, role: str, metadata, hashes: dict, universe: tuple[str, ...],
                 request_start: date, request_end: date, retrieved_at: datetime) -> _PriceSeries:
    metadata = _record(metadata, {"tickers", "start", "end", "calendar", "price_basis"}, role)
    tickers = _ticker_list(metadata["tickers"], role=role)
    price_basis, venue = metadata["price_basis"], metadata["calendar"]
    if price_basis not in _PRICE_BASES or (role == STRATEGY_ROLE and price_basis != "adjusted_close"):
        _fail("PACKAGE_PRICE_BASIS_MISMATCH", "price_basis", role=role)
    if venue not in _CALENDARS or (role == STRATEGY_ROLE and venue != TRADING_VENUE):
        _fail("PACKAGE_INVALID_METADATA", "calendar", role=role)
    if role == STRATEGY_ROLE and set(tickers) != set(universe):
        _fail("PACKAGE_TICKER_METADATA_CONFLICT", "universe", role=role)
    start, end = (_day(metadata[key], key, role=role) for key in ("start", "end"))
    if not request_start <= start <= end < request_end:
        _fail("PACKAGE_INVALID_METADATA", "request/coverage", role=role)
    calendar = trading_calendar(venue, start, end, "price_datastore")
    sessions = calendar.sessions_in_range(pd.Timestamp(start), pd.Timestamp(end)).tz_localize(None)
    if not len(sessions) or sessions[0].date() != start or sessions[-1].date() != end:
        _fail("PACKAGE_INVALID_METADATA", "coverage_sessions", role=role)
    if retrieved_at < daily_bar_available_at(sessions[-1], calendar.tz):
        _fail("PACKAGE_INVALID_METADATA", "retrieved_at", role=role, session=end)
    frame = _matrix(_verified_file(directory, _matrix_name(role), hashes, _COMPRESSED_LIMIT), role, tickers, sessions)
    return _PriceSeries(price_basis, venue, calendar.tz, frame)


def load_price_package(package_dir: str | Path, *, expected_dataset_id: str) -> PricePackage:
    """Validate and load a local V1 research package pinned by the caller."""
    if not isinstance(expected_dataset_id, str) or not _DATASET_ID.fullmatch(expected_dataset_id):
        _fail("PACKAGE_INVALID_DATASET_ID", "expected_dataset_id")
    with _local_directory(package_dir) as directory:
        return _load_package(directory, expected_dataset_id)


def _load_package(directory: _PackageDirectory, expected_dataset_id: str) -> PricePackage:
    manifest = _read_manifest(directory, expected_dataset_id)
    source = _text(manifest["source"], "source")
    library = _record(manifest["library"], {"name", "version"}, "library")
    for key, value in library.items():
        _text(value, f"library.{key}")
    request = _record(manifest["request"], {"start", "end_exclusive"}, "request")
    request_start, request_end = (_day(request[key], f"request.{key}") for key in ("start", "end_exclusive"))
    try:
        retrieved_at = datetime.fromisoformat(manifest["retrieved_at"])
        if retrieved_at.utcoffset() != timedelta(0):
            raise ValueError("expected UTC timestamp")
    except (TypeError, ValueError):
        _fail("PACKAGE_INVALID_METADATA", "retrieved_at")
    series = manifest["series"]
    if not isinstance(series, dict) or STRATEGY_ROLE not in series or any(not _ROLE.fullmatch(role) for role in series):
        _fail("PACKAGE_INVALID_METADATA", "series")
    required = {"universe.json", "sectors.csv"} | {_matrix_name(role) for role in series}
    hashes = _record(manifest["sha256"], required, "sha256")
    universe_data = _json(_verified_file(directory, "universe.json", hashes), "universe.json", {"as_of", "tickers"})
    universe = _ticker_list(universe_data["tickers"])
    universe_as_of = _day(universe_data["as_of"], "universe.as_of")
    sectors = _sector_map(_verified_file(directory, "sectors.csv", hashes), universe)
    loaded = {
        role: _load_series(directory, role, metadata, hashes, universe, request_start, request_end, retrieved_at)
        for role, metadata in series.items()
    }
    return PricePackage(expected_dataset_id, source, retrieved_at.astimezone(timezone.utc), universe_as_of,
                        universe, sectors, manifest["price_history_provenance"], manifest["universe_provenance"],
                        MappingProxyType(loaded))
