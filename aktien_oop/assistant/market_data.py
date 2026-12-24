"""Market-data port for depot valuation, with a pinned local package adapter.

The port answers two questions: which unadjusted close, in which trading
currency, is valid for an instrument at the valuation date ``v``, and which
exchange rates are valid at ``v`` (``snapshot``); and which universe, sectors,
strategy and regime closes apply to a signal at ``s`` (``strategy_inputs``). Anything that is not evidenced is returned
as ``Unavailable`` with a stable code; nothing is estimated or replaced by
another price basis (no silent fallback to adjusted closes).

The local adapter reads a PricePackage V1 through the shared reader and a
supplementary valuation contract ``valuation.json``. The V1 role metadata has
no currency field, so trading currency, quantity basis and corporate-action
coverage are declared in that contract. It is bound to the package by its
``dataset_id`` and pinned by the caller's SHA-256 of its bytes.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from hashlib import sha256
import json
import re
from types import MappingProxyType
from typing import Protocol

import pandas as pd

from ..market_data_validation import (
    TRADING_VENUE, DataQualityError, daily_bar_available_at, quality_issue, trading_calendar,
)
# The package's hardened local-file helpers are reused on purpose for valuation.json,
# so the contract gets the same path and size protection as the package files.
from ..price_datastore import _local_directory, _read_file, load_price_package
from .holdings import _symbol_format
from .money import MAX_DECIMALS, AssistantInputError, FxRate, currency, decimal_value

VALUATION_FORMAT = "aktien_oop.valuation.v1"
VALUATION_FILE = "valuation.json"
VALUATION_PRICE_BASIS = "provider_close"
QUANTITY_BASIS = "share"
_CONTRACT_LIMIT = 1024 * 1024
_HASH = re.compile(r"[a-f0-9]{64}")
_DATASET_ID = re.compile(r"sha256:[a-f0-9]{64}")
_ROLE = re.compile(r"[a-z][a-z0-9_]{0,31}")
_TICKER = re.compile(r"[A-Z0-9^][A-Z0-9.^=_-]{0,31}")
STRATEGY_ROLE = "strategy_close"
REGIME_ROLE = "regime_close"
REGIME_TICKER = "^GSPC"


class InvalidValuationRequest(ValueError):
    """The caller asked for something invalid (e.g. a valuation date); not a provider failure."""

    def __init__(self, code: str, detail: str = ""):
        self.code = code
        self.detail = detail
        super().__init__(f"{code}" + (f" ({detail})" if detail else ""))


class MarketDataUnavailable(RuntimeError):
    """The provider as a whole could not deliver (M-23). ``code`` is stable."""

    def __init__(self, code: str, detail: str = ""):
        self.code = code
        self.detail = detail
        super().__init__(f"{code}" + (f" ({detail})" if detail else ""))


@dataclass(frozen=True)
class Unavailable:
    """No valid value; ``code`` names the reason, ``detail`` is for display only."""

    code: str
    detail: str = ""


@dataclass(frozen=True)
class Split:
    """``ratio`` new shares per old share, effective from session ``day`` on."""

    day: date
    ratio: Decimal


@dataclass(frozen=True)
class EventCoverage:
    """All splits with ``start <= day <= end`` are listed; nothing is known outside."""

    start: date
    end: date
    splits: tuple[Split, ...] = ()

    def covers(self, first: date, last: date) -> bool:
        return self.start <= first and last <= self.end

    def splits_between(self, first: date, last: date) -> tuple[Split, ...]:
        """Splits that change the quantity basis between two dates (``first < day <= last``)."""
        return tuple(split for split in self.splits if first < split.day <= last)


@dataclass(frozen=True)
class Quote:
    """An unadjusted provider close per share in the instrument's trading currency.

    ``session`` must be the last session of ``calendar`` on or before the
    valuation date; the valuation re-checks this for every port (M-21).
    """

    symbol: str
    price: float
    currency: str
    session: date
    calendar: str
    source: str
    events: EventCoverage | None


@dataclass(frozen=True)
class MarketSnapshot:
    """Everything one valuation needs, observed once at ``observed_at``.

    ``fx`` maps a currency to the rate from it into the requested target
    currency (``FxRate.base`` = key, ``FxRate.quote`` = target).
    """

    source: str
    observed_at: datetime
    valuation_date: date
    last_complete_session: date
    target_currency: str
    quotes: Mapping[str, Quote | Unavailable]
    fx: Mapping[str, FxRate | Unavailable]

    @property
    def stale(self) -> bool:
        """The valuation date is older than the last complete session (M-21)."""
        return self.valuation_date < self.last_complete_session


@dataclass(frozen=True)
class StrategyInputs:
    """Signal inputs at ``s``: universe, sectors, strategy and regime closes (MR4).

    ``prices`` holds adjusted strategy closes of the universe and ``regime``
    the unadjusted ^GSPC close, both on XNYS sessions up to ``signal_day``.
    ``sector_provenance`` says where the sector state comes from (F7.1); it
    is never presented as historical sector information.
    """

    source: str
    observed_at: datetime
    signal_day: date
    universe: tuple[str, ...]
    sectors: Mapping[str, str]
    universe_provenance: str
    sector_provenance: str
    prices: pd.DataFrame
    regime: pd.DataFrame


class MarketDataPort(Protocol):
    def snapshot(self, symbols: Sequence[str], *, target_currency: str,
                 extra_currencies: Sequence[str] = (), valuation_date: date | None = None) -> MarketSnapshot:
        """Quotes for ``symbols`` and rates into ``target_currency`` for every quote
        currency and every currency in ``extra_currencies``.

        Invariants: each ``Quote.session`` is the last session of its calendar
        on or before ``v``; each ``FxRate.as_of`` is ``v``; quotes and rates
        carry the snapshot's ``source``. Raises ``MarketDataUnavailable`` if
        the provider cannot deliver at all and ``InvalidValuationRequest`` for
        an invalid ``valuation_date``."""

    def strategy_inputs(self, *, signal_day: date, period_days: int) -> StrategyInputs:
        """Universe, sectors and closes for a signal at ``signal_day``.

        The closes cover at most ``period_days`` calendar days up to and
        including ``signal_day`` and must be available at the observation
        time. Raises ``MarketDataUnavailable`` if they cannot be delivered
        completely (F7: no partial universe)."""


def last_session_on_or_before(calendar_name: str, day: date) -> date | None:
    """Last session of ``calendar_name`` on or before ``day`` (None if none within 20 days).

    An unknown calendar name raises ``DataQualityError`` (UNRESOLVED_CALENDAR).
    """
    from exchange_calendars.errors import CalendarError

    first = day - timedelta(days=20)
    try:
        calendar = trading_calendar(calendar_name, first, day, "assistant_market_data")
    except CalendarError as error:
        raise DataQualityError([quality_issue("UNRESOLVED_CALENDAR", day, "assistant_market_data",
                                              field="calendar", calendar=str(calendar_name))]) from error
    sessions = calendar.sessions_in_range(pd.Timestamp(first), pd.Timestamp(day))
    return sessions[-1].date() if len(sessions) else None


def fx_decimal(value: float) -> Decimal:
    """Package/provider float rate as a Decimal, rounded half-even to MAX_DECIMALS places."""
    return Decimal(repr(value)).quantize(Decimal(1).scaleb(-MAX_DECIMALS), rounding=ROUND_HALF_EVEN)


def last_complete_session(observed_at: datetime) -> date:
    """Last XNYS session whose daily bar is available at ``observed_at`` (D6 convention)."""
    if not isinstance(observed_at, datetime) or observed_at.utcoffset() is None:
        raise MarketDataUnavailable("INVALID_OBSERVATION_TIME", repr(observed_at))
    day = observed_at.date()
    calendar = trading_calendar(TRADING_VENUE, day - timedelta(days=20), day, "assistant_market_data")
    sessions = calendar.sessions_in_range(pd.Timestamp(day - timedelta(days=20)), pd.Timestamp(day))
    complete = [s.date() for s in sessions if daily_bar_available_at(s) <= observed_at]
    if not complete:
        raise MarketDataUnavailable("NO_COMPLETE_SESSION", observed_at.isoformat())
    return complete[-1]


# --- valuation contract -------------------------------------------------------------


@dataclass(frozen=True)
class InstrumentDeclaration:
    symbol: str
    role: str
    ticker: str
    currency: str
    quantity_basis: str
    events: EventCoverage | None


@dataclass(frozen=True)
class FxDeclaration:
    base: str
    quote: str
    role: str
    ticker: str


@dataclass(frozen=True)
class ValuationContract:
    dataset_id: str
    instruments: Mapping[str, InstrumentDeclaration]
    fx: Mapping[tuple[str, str], FxDeclaration]


class ContractError(ValueError):
    def __init__(self, code: str, detail: str = ""):
        self.code = code
        self.detail = detail
        super().__init__(f"{code}" + (f" ({detail})" if detail else ""))


def _invalid(detail: str):
    raise ContractError("VALUATION_CONTRACT_INVALID", detail)


def _unique_pairs(pairs):
    keys = [key for key, _ in pairs]
    if len(keys) != len(set(keys)):
        _invalid("duplicate key")
    return dict(pairs)


def _reject_constant(name):
    _invalid(f"non-finite number {name}")


def _object(value, keys: set[str], field: str) -> dict:
    if not isinstance(value, dict) or value.keys() != keys:
        _invalid(field)
    return value


def _string(value, pattern: re.Pattern, field: str) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        _invalid(field)
    return value


def _contract_day(value, field: str) -> date:
    try:
        day = date.fromisoformat(value)
        if day.isoformat() == value:
            return day
    except (TypeError, ValueError):
        pass
    _invalid(field)


def _contract_currency(value, field: str) -> str:
    try:
        return currency(value, field)
    except AssistantInputError:
        _invalid(field)


def _events(value, field: str) -> EventCoverage | None:
    if not isinstance(value, dict) or "coverage" not in value:
        _invalid(field)
    if value["coverage"] == "unknown":
        _object(value, {"coverage"}, field)
        return None
    if value["coverage"] != "complete":
        _invalid(f"{field}.coverage")
    value = _object(value, {"coverage", "start", "end", "splits"}, field)
    start, end = _contract_day(value["start"], f"{field}.start"), _contract_day(value["end"], f"{field}.end")
    if end < start or not isinstance(value["splits"], list):
        _invalid(field)
    splits = []
    for item in value["splits"]:
        item = _object(item, {"date", "ratio"}, f"{field}.splits")
        day = _contract_day(item["date"], f"{field}.splits.date")
        if not isinstance(item["ratio"], str):
            _invalid(f"{field}.splits.ratio")
        try:
            ratio = decimal_value(item["ratio"], f"{field}.splits.ratio", positive=True)
        except AssistantInputError:
            _invalid(f"{field}.splits.ratio")
        if not start <= day <= end or any(split.day == day for split in splits) or ratio == 1:
            _invalid(f"{field}.splits")
        splits.append(Split(day, ratio))
    return EventCoverage(start, end, tuple(sorted(splits, key=lambda split: split.day)))


def parse_valuation_contract(data: bytes, *, expected_sha256: str, dataset_id: str) -> ValuationContract:
    """Validate pin, binding and structure. Raises ``ContractError``."""
    if not isinstance(expected_sha256, str) or not _HASH.fullmatch(expected_sha256):
        raise ContractError("VALUATION_CONTRACT_PIN_INVALID")
    if sha256(data).hexdigest() != expected_sha256:
        raise ContractError("VALUATION_CONTRACT_HASH_MISMATCH")
    try:
        raw = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_pairs, parse_constant=_reject_constant)
    except (UnicodeError, ValueError, RecursionError) as error:
        if isinstance(error, ContractError):
            raise
        _invalid("json")
    raw = _object(raw, {"format", "dataset_id", "instruments", "fx"}, "contract")
    if raw["format"] != VALUATION_FORMAT:
        _invalid("format")
    if _string(raw["dataset_id"], _DATASET_ID, "dataset_id") != dataset_id:
        raise ContractError("VALUATION_CONTRACT_FOREIGN_DATASET", raw["dataset_id"])
    if not isinstance(raw["instruments"], list) or not isinstance(raw["fx"], list):
        _invalid("instruments/fx")
    instruments = {}
    for item in raw["instruments"]:
        item = _object(item, {"symbol", "role", "ticker", "currency", "quantity_basis", "events"}, "instrument")
        try:
            symbol = _symbol_format(item["symbol"])
        except AssistantInputError:
            _invalid("instrument.symbol")
        if symbol != item["symbol"] or symbol in instruments:
            _invalid("instrument.symbol")
        if not isinstance(item["quantity_basis"], str):
            _invalid("instrument.quantity_basis")
        instruments[symbol] = InstrumentDeclaration(
            symbol, _string(item["role"], _ROLE, "instrument.role"),
            _string(item["ticker"], _TICKER, "instrument.ticker"),
            _contract_currency(item["currency"], "instrument.currency"),
            item["quantity_basis"], _events(item["events"], f"instrument[{symbol}].events"),
        )
    fx = {}
    for item in raw["fx"]:
        item = _object(item, {"base", "quote", "role", "ticker"}, "fx")
        pair = (_contract_currency(item["base"], "fx.base"), _contract_currency(item["quote"], "fx.quote"))
        if pair[0] == pair[1] or pair in fx:
            _invalid("fx")
        fx[pair] = FxDeclaration(*pair, _string(item["role"], _ROLE, "fx.role"),
                                 _string(item["ticker"], _TICKER, "fx.ticker"))
    return ValuationContract(dataset_id, MappingProxyType(instruments), MappingProxyType(fx))


# --- package adapter ---------------------------------------------------------------


def _first_code(error: DataQualityError) -> str:
    return error.diagnostics[0]["code"] if error.diagnostics else "PACKAGE_INVALID"


class PackageMarketData:
    """``MarketDataPort`` over a pinned local PricePackage V1 plus ``valuation.json``.

    ``clock`` returns the observation time ``o`` (timezone-aware); it is pinned
    for synthetic packages so results are reproducible.
    """

    def __init__(self, package_dir, *, dataset_id: str, valuation_sha256: str,
                 clock: Callable[[], datetime]):
        self.package_dir = package_dir
        self.dataset_id = dataset_id
        self.valuation_sha256 = valuation_sha256
        self.clock = clock

    @property
    def source(self) -> str:
        return f"package {self.dataset_id}"

    def _load(self):
        try:
            package = load_price_package(self.package_dir, expected_dataset_id=self.dataset_id)
        except DataQualityError as error:
            raise MarketDataUnavailable(_first_code(error), str(self.package_dir)) from error
        try:
            with _local_directory(self.package_dir) as directory:
                data = _read_file(directory, VALUATION_FILE, _CONTRACT_LIMIT)
            contract = parse_valuation_contract(data, expected_sha256=self.valuation_sha256,
                                                dataset_id=package.dataset_id)
        except DataQualityError as error:
            code = _first_code(error)
            return package, Unavailable("VALUATION_CONTRACT_MISSING" if code == "PACKAGE_FILE_MISSING"
                                        else "VALUATION_CONTRACT_UNREADABLE", code)
        except ContractError as error:
            return package, Unavailable(error.code, error.detail)
        return package, contract

    def _close(self, package, role: str, ticker: str, valuation_date: date, observed_at: datetime):
        """(price, session) of the role's last session <= v, or ``Unavailable``."""
        coverage = package.series.get(role)
        if coverage is None:
            return Unavailable("VALUATION_ROLE_MISSING", role)
        if coverage.price_basis != VALUATION_PRICE_BASIS:
            # Never substitute an adjusted series for an unadjusted close.
            return Unavailable("PRICE_BASIS_NOT_PROVIDER_CLOSE", f"{role}: {coverage.price_basis}")
        if ticker not in coverage.tickers:
            return Unavailable("TICKER_NOT_IN_ROLE", f"{role}: {ticker}")
        session = last_session_on_or_before(coverage.calendar, valuation_date)
        if session is None:
            return Unavailable("NO_SESSION", f"{coverage.calendar} <= {valuation_date}")
        if session > coverage.end:
            return Unavailable("STALE_PRICE", f"{role} endet {coverage.end.isoformat()}")
        if session < coverage.start:
            return Unavailable("MISSING_PRICE", f"{role} beginnt {coverage.start.isoformat()}")
        try:
            window = package.read_prices(role=role, price_basis=VALUATION_PRICE_BASIS, tickers=[ticker],
                                         start=session, end=session, observed_at=observed_at)
        except DataQualityError as error:
            code = _first_code(error)
            return Unavailable("MISSING_PRICE" if code == "PACKAGE_MISSING_PRICE" else code, ticker)
        return float(window.prices.iloc[-1][ticker]), session, coverage.calendar

    def snapshot(self, symbols, *, target_currency, extra_currencies=(), valuation_date=None) -> MarketSnapshot:
        try:
            return self._snapshot(symbols, target_currency, extra_currencies, valuation_date)
        except DataQualityError as error:  # e.g. an unresolvable calendar range
            raise MarketDataUnavailable(_first_code(error), str(error)) from error

    def strategy_inputs(self, *, signal_day: date, period_days: int) -> StrategyInputs:
        if type(signal_day) is not date or type(period_days) is not int or period_days < 1:
            raise InvalidValuationRequest("INVALID_SIGNAL_REQUEST", f"{signal_day!r} {period_days!r}")
        observed_at = self.clock()
        # Read without ``history_starts``: a leading gap of any universe title is not evidenced
        # as a short history here and blocks the whole signal (F7). Evidenced short histories
        # follow with the live adapter (MR7, M330-403).
        try:
            package = load_price_package(self.package_dir, expected_dataset_id=self.dataset_id)
            frames = {}
            for role, basis, tickers in ((STRATEGY_ROLE, "adjusted_close", package.universe),
                                         (REGIME_ROLE, VALUATION_PRICE_BASIS, (REGIME_TICKER,))):
                coverage = package.series.get(role)
                if coverage is None:
                    raise MarketDataUnavailable("STRATEGY_ROLE_MISSING", role)
                if coverage.calendar != TRADING_VENUE or coverage.end < signal_day:
                    raise MarketDataUnavailable("STRATEGY_DATA_NOT_COVERED",
                                                f"{role} endet {coverage.end.isoformat()}")
                start = max(coverage.start, signal_day - timedelta(days=period_days))
                frames[role] = package.read_prices(role=role, price_basis=basis, tickers=list(tickers),
                                                   start=start, end=signal_day, observed_at=observed_at).prices
        except DataQualityError as error:
            raise MarketDataUnavailable(_first_code(error), str(error)) from error
        prices = frames[STRATEGY_ROLE]
        if not len(prices.index) or prices.index[-1].date() != signal_day:
            raise MarketDataUnavailable("STRATEGY_DATA_NOT_COVERED", f"kein Kurs am {signal_day.isoformat()}")
        provenance = f"Datenpaket, Stand {package.universe_as_of.isoformat()} ({package.universe_provenance})"
        return StrategyInputs(self.source, observed_at, signal_day, tuple(package.universe),
                              MappingProxyType(dict(package.sectors)), provenance,
                              f"Sektorstand laut Datenpaket vom {package.universe_as_of.isoformat()}, "
                              "nicht als historischer Sektorstand belegt",
                              prices, frames[REGIME_ROLE])

    def _snapshot(self, symbols, target_currency, extra_currencies, valuation_date) -> MarketSnapshot:
        currency(target_currency, "target_currency")
        observed_at = self.clock()
        last_complete = last_complete_session(observed_at)
        if valuation_date is None:
            valuation_date = last_complete
        elif type(valuation_date) is not date:
            raise InvalidValuationRequest("INVALID_VALUATION_DATE", repr(valuation_date))
        elif valuation_date > last_complete:
            raise InvalidValuationRequest("VALUATION_DATE_NOT_COMPLETE", valuation_date.isoformat())
        elif last_session_on_or_before(TRADING_VENUE, valuation_date) != valuation_date:
            raise InvalidValuationRequest("VALUATION_DATE_NOT_SESSION", valuation_date.isoformat())
        package, contract = self._load()
        quotes = {}
        currencies = {currency(code, "extra_currencies") for code in extra_currencies}
        for symbol in dict.fromkeys(symbols):
            if isinstance(contract, Unavailable):
                quotes[symbol] = contract
                continue
            declaration = contract.instruments.get(symbol)
            if declaration is None:
                quotes[symbol] = Unavailable("NO_VALUATION_DECLARATION", symbol)
                continue
            if declaration.quantity_basis != QUANTITY_BASIS:
                quotes[symbol] = Unavailable("QUANTITY_BASIS_NOT_SHARE", declaration.quantity_basis)
                continue
            close = self._close(package, declaration.role, declaration.ticker, valuation_date, observed_at)
            if isinstance(close, Unavailable):
                quotes[symbol] = close
                continue
            price, session, calendar = close
            quotes[symbol] = Quote(symbol, price, declaration.currency, session, calendar, self.source,
                                   declaration.events)
            currencies.add(declaration.currency)
        fx = {}
        for code in sorted(currencies - {target_currency}):
            if isinstance(contract, Unavailable):
                fx[code] = contract
                continue
            declaration = contract.fx.get((code, target_currency))
            if declaration is None:
                fx[code] = Unavailable("NO_FX_SOURCE", f"{code}{target_currency}")
                continue
            close = self._close(package, declaration.role, declaration.ticker, valuation_date, observed_at)
            if isinstance(close, Unavailable):
                fx[code] = close
            elif close[1] != valuation_date:
                fx[code] = Unavailable("FX_DATE_MISMATCH", close[1].isoformat())
            else:
                try:
                    fx[code] = FxRate(code, target_currency, fx_decimal(close[0]), close[1], self.source)
                except AssistantInputError as error:
                    fx[code] = Unavailable("INVALID_FX_RATE", error.code)
        return MarketSnapshot(self.source, observed_at, valuation_date, last_complete, target_currency,
                              MappingProxyType(quotes), MappingProxyType(fx))
