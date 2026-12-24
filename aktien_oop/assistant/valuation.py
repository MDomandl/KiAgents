"""Depot valuation in the strategy currency, plus display-only conversion.

Rules (plan v4 §4, F2, F2.1, F3):

- Positions are valued with an unadjusted provider close per share in their
  trading currency. Strategy-currency positions on the XNYS calendar go
  through ``portfolio_accounting.value_at_close``; other positions use the
  same quantity-times-close rule with an FX rate at ``v``. In M3 only EUR
  titles are valued with FX (F2).
- Every quote must be the last session of its calendar on or before ``v``;
  an older close is stale and never used (M-21), whatever the port.
- Cash in another currency is converted at the FX rate of ``v``. That is a
  calculation for the valuation, not an actual currency exchange (F2.1).
- Anything without a valid price, rate or corporate-action evidence is "not
  valued" with a reason. ``total`` is then None; only ``valued_total`` is
  given, labelled "unvollständig (x von y bewertet)" (M-01, M-21).
- The display currency only converts values for presentation; the valuation
  record is never changed by it.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date, datetime
from decimal import Decimal
import math
from types import MappingProxyType
from typing import Mapping

from ..config import normalize_ticker
from ..market_data_validation import DataQualityError
from ..portfolio_accounting import ModelClose, ModelCosts, PortfolioState, value_at_close
from ..rebalance import validate_trading_symbols
from .holdings import HoldingsContent
from .market_data import (
    InvalidValuationRequest, MarketDataPort, MarketDataUnavailable, MarketSnapshot, Quote, Unavailable,
    last_session_on_or_before,
)
from .money import FxRate, currency

CONVERSION_NOTE = "rechnerisch umgerechnet, kein Währungstausch"
# F2: in M3, titles outside the strategy currency are valued with FX only for EUR.
FX_TITLE_CURRENCIES = frozenset({"EUR"})

REASONS = {
    "HOLDINGS_UNKNOWN": "Bestand unbekannt – zuerst einen Bestand erfassen oder bewusst leer melden.",
    "PROVIDER_UNAVAILABLE": "Kurslieferant nicht verfügbar – später erneut versuchen.",
    "INVALID_VALUATION_DATE": "Ungültiger Bewertungsstichtag.",
    "VALUATION_DATE_NOT_COMPLETE": "Für den gewählten Bewertungsstichtag liegt noch kein vollständiger Schlusskurs vor.",
    "VALUATION_DATE_NOT_SESSION": "Der gewählte Bewertungsstichtag ist kein Handelstag (XNYS).",
    "NO_VALUATION_DECLARATION": "Für das Instrument ist kein Bewertungskurs belegt.",
    "VALUATION_CONTRACT_MISSING": "Bewertungsvertrag fehlt – Datenpaket prüfen.",
    "VALUATION_CONTRACT_HASH_MISMATCH": "Bewertungsvertrag weicht von der gepinnten Fassung ab.",
    "VALUATION_CONTRACT_FOREIGN_DATASET": "Bewertungsvertrag gehört zu einem anderen Datenpaket.",
    "VALUATION_CONTRACT_INVALID": "Bewertungsvertrag ist ungültig.",
    "VALUATION_CONTRACT_PIN_INVALID": "Kein gültiger Pin für den Bewertungsvertrag.",
    "VALUATION_CONTRACT_UNREADABLE": "Bewertungsvertrag ist nicht lesbar.",
    "VALUATION_ROLE_MISSING": "Die deklarierte Kursreihe fehlt im Datenpaket.",
    "PRICE_BASIS_NOT_PROVIDER_CLOSE": "Kein unbereinigter Schlusskurs; ein bereinigter Kurs wird nicht ersatzweise verwendet.",
    "TICKER_NOT_IN_ROLE": "Das Instrument fehlt in der deklarierten Kursreihe.",
    "QUANTITY_BASIS_NOT_SHARE": "Die Mengenbasis ist nicht Stück.",
    "MISSING_PRICE": "Kein Kurs am Bewertungsstichtag.",
    "STALE_PRICE": "Kurs veraltet – kein Kurs zum Bewertungsstichtag.",
    "UNKNOWN_CALENDAR": "Handelskalender des Kurses ist unbekannt.",
    "FOREIGN_SOURCE": "Kurs stammt nicht aus der Quelle dieser Bewertung.",
    "PRICE_AFTER_VALUATION_DATE": "Kurs liegt nach dem Bewertungsstichtag.",
    "EVENTS_UNKNOWN": "Kapitalmaßnahmen sind nicht belegt.",
    "EVENTS_NOT_COVERED": "Kapitalmaßnahmen sind für den Zeitraum zwischen Bestand und Kurs nicht belegt.",
    "SPLIT_BETWEEN_HOLDINGS_AND_VALUATION": "Bestand nach Kapitalmaßnahme bestätigen (Split zwischen Bestands- und Kursstichtag).",
    "FX_CURRENCY_NOT_SUPPORTED": "Titel in dieser Währung werden in M3 nicht mit FX-Kurs bewertet (nur EUR).",
    "NO_FX_SOURCE": "Kein FX-Kurs für diese Währung verfügbar.",
    "NO_FX_RATE": "Kein FX-Kurs für diese Währung verfügbar.",
    "FX_DATE_MISMATCH": "FX-Kurs passt nicht zum Bewertungsstichtag.",
    "FX_FOREIGN_SOURCE": "FX-Kurs stammt nicht aus der Quelle dieser Bewertung.",
    "FX_PAIR_MISMATCH": "FX-Kurs hat das falsche Währungspaar.",
    "INVALID_FX_RATE": "FX-Kurs ist ungültig.",
    "TARGET_CURRENCY_MISMATCH": "Kursdaten wurden für eine andere Strategiewährung geliefert.",
}


def reason_text(code: str) -> str:
    return REASONS.get(code, f"Nicht bewertbar ({code}).")


def fx_text(rate: FxRate) -> str:
    return f"FX {rate.base}{rate.quote} {rate.rate} vom {rate.as_of.isoformat()} ({rate.source})"


@dataclass(frozen=True)
class LineValuation:
    """One position (``kind="position"``, key = symbol) or one cash line (key = currency)."""

    kind: str
    key: str
    amount: Decimal
    currency: str | None
    price: float | None = None
    price_session: date | None = None
    fx: FxRate | None = None
    value: float | None = None
    code: str = ""
    detail: str = ""

    @property
    def valued(self) -> bool:
        return self.value is not None

    @property
    def fx_dependent(self) -> bool:
        return self.fx is not None

    @property
    def note(self) -> str:
        if not self.valued:
            return reason_text(self.code)
        if self.fx is None:
            return ""
        prefix = f"{CONVERSION_NOTE}; " if self.kind == "cash" else ""
        return f"{prefix}FX-abhängig, {fx_text(self.fx)}"


@dataclass(frozen=True)
class DepotValuation:
    """The valuation record. ``total`` is set only when complete.

    ``display_rate`` is presentation input only: it is excluded from equality
    and must not be stored with the record, so the display currency never
    changes the valuation (F1(b), F2).
    """

    status: str  # complete | incomplete | unavailable | holdings_unknown
    strategy_currency: str
    holdings_as_of: date | None
    valuation_date: date | None = None
    observed_at: datetime | None = None
    last_complete_session: date | None = None
    source: str = ""
    lines: tuple[LineValuation, ...] = ()
    total: float | None = None
    valued_total: float | None = None
    weights: Mapping[str, float] | None = None
    fx_rates: Mapping[str, FxRate] = field(default_factory=lambda: MappingProxyType({}))
    stale: bool = False
    code: str = ""
    detail: str = ""
    display_rate: FxRate | None = field(default=None, compare=False)

    @property
    def complete(self) -> bool:
        return self.status == "complete"

    @property
    def valued_count(self) -> int:
        return sum(line.valued for line in self.lines)

    @property
    def fx_dependent(self) -> bool:
        return any(line.valued and line.fx_dependent for line in self.lines)

    @property
    def summary(self) -> str:
        if self.status in ("unavailable", "holdings_unknown"):
            return f"Nicht bewertbar: {reason_text(self.code)}"
        text = ("Bewertung vollständig" if self.status == "complete"
                else f"Bewertung unvollständig ({self.valued_count} von {len(self.lines)} bewertet)")
        if self.stale:
            text += (f"; Datenstand veraltet (Bewertung zum {self.valuation_date.isoformat()}, "
                     f"letzte vollständige Sitzung {self.last_complete_session.isoformat()})")
        return text


def value_depot(holdings: HoldingsContent | None, port: MarketDataPort, *, strategy_currency: str,
                display_currency: str | None = None, valuation_date: date | None = None) -> DepotValuation:
    """Observe market data once through ``port`` and value the holdings."""
    currency(strategy_currency, "strategy_currency")
    if holdings is None:
        return DepotValuation("holdings_unknown", strategy_currency, None, code="HOLDINGS_UNKNOWN")
    extra = [money.currency for money in holdings.cash]
    if display_currency is not None:
        extra.append(currency(display_currency, "display_currency"))
    try:
        snapshot = port.snapshot([position.symbol for position in holdings.positions],
                                 target_currency=strategy_currency, extra_currencies=extra,
                                 valuation_date=valuation_date)
    except InvalidValuationRequest as error:
        return DepotValuation("unavailable", strategy_currency, holdings.as_of, code=error.code, detail=error.detail)
    except MarketDataUnavailable as error:
        return DepotValuation("unavailable", strategy_currency, holdings.as_of,
                              code="PROVIDER_UNAVAILABLE", detail=f"{error.code} {error.detail}".strip())
    valuation = value_snapshot(holdings, snapshot, strategy_currency=strategy_currency)
    if display_currency is not None and display_currency != strategy_currency:
        rate = _rate(snapshot, display_currency, strategy_currency)
        if isinstance(rate, FxRate):
            valuation = replace(valuation, display_rate=rate)
    return valuation


def _rate(snapshot: MarketSnapshot, code: str, strategy_currency: str) -> FxRate | Unavailable:
    rate = snapshot.fx.get(code)
    if rate is None:
        return Unavailable("NO_FX_RATE", code)
    if isinstance(rate, Unavailable):
        return rate
    if not isinstance(rate, FxRate) or rate.base != code or rate.quote != strategy_currency:
        return Unavailable("FX_PAIR_MISMATCH", code)
    if rate.as_of != snapshot.valuation_date:
        return Unavailable("FX_DATE_MISMATCH", rate.as_of.isoformat())
    if rate.source != snapshot.source:
        return Unavailable("FX_FOREIGN_SOURCE", rate.source)
    return rate


def _quote_problem(quote, snapshot: MarketSnapshot, holdings_as_of: date) -> Unavailable | None:
    if quote is None:
        return Unavailable("NO_VALUATION_DECLARATION")
    if isinstance(quote, Unavailable):
        return quote
    if quote.source != snapshot.source:
        return Unavailable("FOREIGN_SOURCE", quote.source)
    if quote.session > snapshot.valuation_date:
        return Unavailable("PRICE_AFTER_VALUATION_DATE", quote.session.isoformat())
    try:
        expected = last_session_on_or_before(quote.calendar, snapshot.valuation_date)
    except DataQualityError:
        return Unavailable("UNKNOWN_CALENDAR", str(quote.calendar))
    if quote.session != expected:
        return Unavailable("STALE_PRICE", f"Kurs vom {quote.session.isoformat()}")
    if quote.events is None:
        return Unavailable("EVENTS_UNKNOWN")
    first, last = sorted((holdings_as_of, quote.session))
    if not quote.events.covers(first, last):
        return Unavailable("EVENTS_NOT_COVERED", f"{first.isoformat()}–{last.isoformat()}")
    splits = quote.events.splits_between(first, last)
    if splits:
        return Unavailable("SPLIT_BETWEEN_HOLDINGS_AND_VALUATION",
                           ", ".join(f"{split.day.isoformat()} {split.ratio}:1" for split in splits))
    return None


def _model_symbol(symbol: str, as_of: date) -> bool:
    """Whether ``value_at_close`` accepts the symbol unchanged (US listing, no alias drift)."""
    if normalize_ticker(symbol) != symbol:
        return False
    try:
        validate_trading_symbols((symbol,), as_of)
    except DataQualityError:
        return False
    return True


def value_snapshot(holdings: HoldingsContent, snapshot: MarketSnapshot, *, strategy_currency: str) -> DepotValuation:
    """Pure valuation of ``holdings`` against one ``snapshot``."""
    v = snapshot.valuation_date
    base = dict(strategy_currency=strategy_currency, holdings_as_of=holdings.as_of, valuation_date=v,
                observed_at=snapshot.observed_at, last_complete_session=snapshot.last_complete_session,
                source=snapshot.source, stale=snapshot.stale)
    if snapshot.target_currency != strategy_currency:
        return DepotValuation("unavailable", code="TARGET_CURRENCY_MISMATCH",
                              detail=snapshot.target_currency, **base)
    lines: list[LineValuation] = []
    model_quantities, model_prices = {}, {}
    for position in holdings.positions:
        quote = snapshot.quotes.get(position.symbol)
        problem = _quote_problem(quote, snapshot, holdings.as_of)
        if problem is not None:
            lines.append(LineValuation("position", position.symbol, position.quantity,
                                       quote.currency if isinstance(quote, Quote) else None,
                                       code=problem.code, detail=problem.detail))
            continue
        common = dict(kind="position", key=position.symbol, amount=position.quantity, currency=quote.currency,
                      price=quote.price, price_session=quote.session)
        if quote.currency == strategy_currency:
            if quote.session == v and _model_symbol(position.symbol, v):
                model_quantities[position.symbol] = float(position.quantity)
                model_prices[position.symbol] = quote.price
                lines.append(LineValuation(**common))  # value filled in from value_at_close below
            else:
                lines.append(LineValuation(**common, value=float(position.quantity) * quote.price))
            continue
        if quote.currency not in FX_TITLE_CURRENCIES:
            lines.append(LineValuation(**common, code="FX_CURRENCY_NOT_SUPPORTED", detail=quote.currency))
            continue
        rate = _rate(snapshot, quote.currency, strategy_currency)
        if isinstance(rate, Unavailable):
            lines.append(LineValuation(**common, code=rate.code, detail=rate.detail))
        else:
            lines.append(LineValuation(**common, fx=rate,
                                       value=float(position.quantity) * quote.price * float(rate.rate)))
    cash_values = []
    for money in holdings.cash:
        if money.currency == strategy_currency:
            line = LineValuation("cash", money.currency, money.amount, money.currency, value=float(money.amount))
        else:
            rate = _rate(snapshot, money.currency, strategy_currency)
            if isinstance(rate, Unavailable):
                line = LineValuation("cash", money.currency, money.amount, money.currency,
                                     code=rate.code, detail=rate.detail)
            else:
                line = LineValuation("cash", money.currency, money.amount, money.currency, fx=rate,
                                     value=float(money.amount) * float(rate.rate))
        if line.valued:
            cash_values.append(line.value)
        lines.append(line)
    if model_quantities:
        cash = math.fsum(cash_values)
        try:
            model = value_at_close(PortfolioState(v, strategy_currency, cash, model_quantities),
                                   ModelClose(v, strategy_currency, model_prices), snapshot.observed_at,
                                   ModelCosts(0.0, 0.0, 0.0))
        except DataQualityError as error:
            code = error.diagnostics[0]["code"] if error.diagnostics else "MODEL_VALUATION_FAILED"
            return DepotValuation("unavailable", code=code, detail=str(error), **base)
        lines = [line if line.kind != "position" or line.key not in model.position_values
                 else replace(line, value=model.position_values[line.key])
                 for line in lines]
    values = [line.value for line in lines if line.valued]
    valued_total = math.fsum(values) if values else 0.0
    complete = all(line.valued for line in lines)
    weights = None
    if complete and valued_total > 0:
        weights = {line.key: line.value / valued_total for line in lines if line.kind == "position"}
        weights["CASH"] = math.fsum(line.value for line in lines if line.kind == "cash") / valued_total
        weights = MappingProxyType(weights)
    # Only rates that the lines actually use belong to the record.
    used = {line.fx.base: line.fx for line in lines if line.fx is not None}
    return DepotValuation("complete" if complete else "incomplete", lines=tuple(lines),
                          total=valued_total if complete else None, valued_total=valued_total,
                          weights=weights, fx_rates=MappingProxyType(used), **base)


# --- display currency ----------------------------------------------------------------


@dataclass(frozen=True)
class DisplayValuation:
    """Presentation copy; ``values`` follows ``valuation.lines`` order (None = not valued).

    ``total`` is None unless the valuation is complete; ``summary`` repeats its
    completeness, so a partial sum is never shown as the depot value.
    """

    currency: str
    rate: FxRate | None
    note: str
    status: str
    summary: str
    total: float | None
    valued_total: float | None
    values: tuple[float | None, ...]


def display_amount(value: float | None, rate: FxRate) -> float | None:
    """A strategy-currency amount in ``rate.base`` for display only (None stays None)."""
    return None if value is None else value / float(rate.rate)


def display_view(valuation: DepotValuation, display_currency: str, rate: FxRate | None = None) -> DisplayValuation:
    """Convert strategy-currency values for display. Falls back to the strategy currency."""
    currency(display_currency, "display_currency")
    strategy = valuation.strategy_currency
    values = tuple(line.value for line in valuation.lines)
    common = dict(status=valuation.status, summary=valuation.summary)
    if display_currency == strategy:
        return DisplayValuation(strategy, None, "", total=valuation.total, valued_total=valuation.valued_total,
                                values=values, **common)
    if rate is None:
        rate = valuation.display_rate
    problem = ""
    if rate is None:
        problem = "kein FX-Kurs"
    elif rate.base != display_currency or rate.quote != strategy:
        problem = "falsches Währungspaar"
    elif rate.as_of != valuation.valuation_date:
        problem = f"FX-Kurs vom {rate.as_of.isoformat()} passt nicht zum Bewertungsstichtag"
    elif rate.source != valuation.source:
        problem = "FX-Kurs aus fremder Quelle"
    if problem:
        return DisplayValuation(strategy, None, f"Anzeige in {strategy}: {problem}", total=valuation.total,
                                valued_total=valuation.valued_total, values=values, **common)
    def convert(value):
        return display_amount(value, rate)

    note = f"Anzeige in {display_currency}, umgerechnet mit {fx_text(rate)}; nur Darstellung"
    return DisplayValuation(display_currency, rate, note, total=convert(valuation.total),
                            valued_total=convert(valuation.valued_total),
                            values=tuple(convert(v) for v in values), **common)
