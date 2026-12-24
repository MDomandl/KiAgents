"""Strategy evaluation of one depot (plan v4 §4, §5 F1, F3, F3.1, F4, F5; MR4).

Flow: valuation at ``v`` → dates ``s``, ``e``, ``n`` → classification of the
positions (F3) → strategically managed capital (F3.1 A) → frozen target at
``s`` (F1(a)) → limits (M-08) → tolerance (F5) → measures with cost
projection (F4, S-11) → reasons from evidenced sources only (M-07).

The target comes from the unchanged V2 core (``core_calc.calculate_portfolio``)
with the regime gate of the research path. Nothing here changes holdings or
writes state (M-02); the frozen target is returned for the caller to keep
(MR5 persists it).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date
import math
from types import MappingProxyType, SimpleNamespace
from typing import Mapping

from ..core_calc import (
    WEIGHT_BUDGET_TOLERANCE, _norm_sector, _period_to_days, calculate_portfolio, require_confirmed_regime,
)
from ..data_client import decide_regime, regime_above_sma
from ..market_data_validation import DataQualityError, quality_issue
from ..portfolio_accounting import ModelClose, ModelCosts, PortfolioState, RebalancePlan, book_rebalance
from .holdings import Depot, DepotSettings, HoldingsRevision, StrategyAssignment
from .market_data import (
    InvalidValuationRequest, MarketDataPort, MarketDataUnavailable, MarketSnapshot, Quote, StrategyInputs,
)
from .money import AssistantInputError
from .orders import order_costs
from .strategies import StrategyEntry, strategy_entry
from .timing import StrategyDates, TimingRules, previous_session, strategy_dates
from .valuation import (
    CONVERSION_NOTE, DepotValuation, LineValuation, _model_symbol, _quote_problem, reason_text, value_depot,
)

NOT_QUALIFIED = "wirtschaftlich nicht qualifiziert"
SCOPE_NOTE = ("Regelkonformität nur für den strategiegesteuerten Teil geprüft; "
              "das Gesamtdepot ist nicht als strategiekonform geprüft")

STATUS_TEXT = MappingProxyType({
    "action_required": "Handlungsbedarf",
    "no_change": "Keine Änderungen erforderlich",
    # Reserved: with the M3 default timing a completed monthly signal always exists (F1(d)).
    "no_regular_date": "Kein regulärer Termin – noch kein abgeschlossenes Signal",
    "not_computable": "Nicht berechenbar",
    "stale": "Kurse veraltet – neu bewerten",
    "invalid_input": "Ungültige Eingabe",
    "not_compliant": "Nicht regelkonform/nicht lösbar",
})

ACTIONS = ("neu", "aufstocken", "reduzieren", "halten", "entfernen")

MESSAGES = {
    "NO_STRATEGY_ASSIGNED": "Dem Depot ist keine Strategie zugeordnet.",
    "STRATEGY_NOT_YET_ASSIGNED": "Die Strategiezuordnung gilt erst ab einem späteren Datum.",
    "UNKNOWN_STRATEGY_VERSION": "Die zugeordnete Strategieversion ist nicht im Katalog.",
    "FOREIGN_DEPOT": "Bestand oder Zuordnung gehört zu einem anderen Depot.",
    "STRATEGY_CURRENCY_MISMATCH": "Die Strategiewährung des Depots passt nicht zur Strategie.",
    "UNSUPPORTED_TIMING_RULE": "In M3 sind nur die Standard-Zeitregeln zulässig.",
    "STALE_VALUATION": ("Kurse veraltet – das eingefrorene Ziel bleibt gültig, Gegenwerte und Kosten sind "
                        "nicht aktuell und nicht übernehmbar; neu bewerten."),
    "VALUATION_BEFORE_SIGNAL": "Der Bewertungsstichtag liegt vor dem Signalstichtag – neu bewerten.",
    "STRATEGIC_PART_NOT_VALUED": "Der strategiegesteuerte Teil ist nicht vollständig bewertet.",
    "STRATEGY_DATA_UNAVAILABLE": "Strategiedaten zum Signalstichtag nicht verfügbar.",
    "STRATEGY_NOT_COMPUTABLE": "Die Strategie ist mit den vorliegenden Daten nicht berechenbar.",
    "TARGET_PRICE_MISSING": "Für einen Zieltitel fehlt ein gültiger Kurs am Bewertungsstichtag.",
    "OBSERVATION_CHANGED": "Die Marktdaten haben sich während der Auswertung geändert – erneut auswerten.",
    "INSUFFICIENT_NAV_AFTER_COSTS": "Nach Kosten bleibt kein positives Kapital – Kosten prüfen.",
    "COST_PROJECTION_FAILED": "Die Kostenprojektion ist fehlgeschlagen.",
    "REASON_MISSING": "Für eine Maßnahme fehlt ein belegter Grund – kein gültiger Vorschlag.",
    "TARGET_LIMIT_VIOLATED": "Das Ziel verletzt eine Strategiegrenze (Vertragsverletzung).",
    "HOLD_WITH_LIMIT_VIOLATION": "Regimeregel HOLD lässt keine Umschichtung zu, der Ist-Bestand verletzt eine Grenze.",
    "NO_STRATEGIC_CAPITAL": "Kein strategisch verwaltetes Kapital – keine Anlage möglich.",
    "REGIME_HOLD": "Regimeregel HOLD: S&P 500 nicht über der 200-Tage-Linie – keine Umschichtung, Bestand bleibt.",
    "WITHIN_TOLERANCE": "Alle Titelgewichte liegen innerhalb der Handelstoleranz.",
}


def message(code: str) -> str:
    return MESSAGES.get(code) or reason_text(code)


# --- result types ----------------------------------------------------------------------


@dataclass(frozen=True)
class Reason:
    """A reason from an evidenced source: selection_evidence | regime | friction | drift | cost_projection | tolerance."""

    source: str
    text: str


@dataclass(frozen=True)
class Measure:
    symbol: str
    action: str
    sector: str | None
    current_value: float
    current_weight: float
    target_weight: float
    trade_value: float       # Gegenwert in the strategy currency (> 0 buy, < 0 sell)
    reasons: tuple[Reason, ...]

    @property
    def weight_difference(self) -> float:
        return self.target_weight - self.current_weight


@dataclass(frozen=True)
class LimitCheck:
    scope: str               # target | actual
    name: str                # max_titles | max_per_sector | budget | positive_weights | cash
    limit: str
    value: str
    passed: bool
    positions: tuple[str, ...] = ()


@dataclass(frozen=True)
class ForeignPosition:
    symbol: str
    value: float | None
    reason: str


@dataclass(frozen=True)
class CapitalSplit:
    """F3.1: every line belongs to exactly one sum; the total is never the strategy NAV."""

    strategic_capital: float               # universe positions + cash (strategy NAV)
    other_assets: float                    # valued foreign titles
    other_assets_complete: bool
    depot_total: float | None              # only if everything is valued
    strategic_symbols: tuple[str, ...]
    cash_currencies: tuple[str, ...]


@dataclass(frozen=True)
class CostProjection:
    mode: str                 # included | display_only
    path: str                 # book_rebalance | order_costs
    fee_bps: float
    slippage_bps: float
    turnover: float
    fees: float
    slippage: float
    gross_nav: float
    net_nav: float            # NAV after costs (included) or the gross NAV (display only)
    cash_after: float         # cash after the measures (display only: before costs)
    additional_capital: float  # display only: max(0, costs − cash after the measures)

    @property
    def total(self) -> float:
        return self.fees + self.slippage


@dataclass(frozen=True)
class Convention:
    code: str
    text: str
    qualification: str = NOT_QUALIFIED


@dataclass(frozen=True)
class FrozenTarget:
    """Target, keeper and friction basis frozen for ``s`` and one revision at ``v0`` (F1(a))."""

    strategy_id: str
    strategy_version: str
    depot_id: str
    revision_no: int
    revision_sha256: str
    assignment_valid_from: date
    signal_day: date
    v0: date
    action: str                                  # PROCEED | HOLD
    target_weights: Mapping[str, float]
    keeper_input: tuple[str, ...]
    basis_weights: Mapping[str, float]           # strategic weights at v0, including CASH
    regime_reason: str
    selection_evidence: Mapping | None
    universe: tuple[str, ...]
    sectors: Mapping[str, str]
    universe_provenance: str
    sector_provenance: str
    source: str
    # Decision 23.12.2026 (MR4-04): a stale evaluation shows its target for information
    # only; it is not frozen, so v0 always comes from current prices.
    provisional: bool = False

    def applies_to(self, entry: StrategyEntry, depot_id: str, revision: HoldingsRevision,
                   assignment: StrategyAssignment, signal_day: date, valuation_date: date) -> bool:
        return (not self.provisional
                and self.strategy_id == entry.strategy_id and self.strategy_version == entry.version
                and self.depot_id == depot_id and self.revision_no == revision.revision_no
                and self.revision_sha256 == revision.content_sha256
                and self.assignment_valid_from == assignment.valid_from and self.signal_day == signal_day
                and valuation_date >= self.v0)


@dataclass(frozen=True)
class Evaluation:
    status: str
    code: str = ""
    detail: str = ""
    depot_id: str = ""
    strategy_id: str = ""
    strategy_version: str = ""
    qualification: str = ""
    dates: StrategyDates | None = None
    valuation: DepotValuation | None = None
    frozen: FrozenTarget | None = None
    frozen_reused: bool = False
    capital: CapitalSplit | None = None
    measures: tuple[Measure, ...] = ()
    foreign: tuple[ForeignPosition, ...] = ()
    limits: tuple[LimitCheck, ...] = ()
    costs: CostProjection | None = None
    cost_mode: str = ""
    tolerance_pp: str = ""
    conventions: tuple[Convention, ...] = ()
    notes: tuple[str, ...] = ()

    @property
    def status_text(self) -> str:
        return STATUS_TEXT[self.status]

    @property
    def valid(self) -> bool:
        """A current, rule-conforming result (action required or no change)."""
        return self.status in ("action_required", "no_change")

    @property
    def summary(self) -> str:
        text = self.status_text
        return f"{text}: {message(self.code)}" if self.code else text


# --- helpers ---------------------------------------------------------------------------


def _pct(value: float) -> str:
    return f"{value * 100:.2f} %"


def _sector(sectors: Mapping[str, str], symbol: str) -> str | None:
    """The sector as delivered, or None if the core treats it as unknown."""
    sector = sectors.get(symbol)
    return sector.strip() if _norm_sector(sector) is not None else None


def _frozen_copy(value):
    """Deep, read-only copy (MR4-03): frozen evidence must not change after freezing."""
    if isinstance(value, Mapping):
        return MappingProxyType({key: _frozen_copy(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_frozen_copy(item) for item in value)
    return value


def _diagnostic_detail(error: DataQualityError) -> str:
    parts = []
    for item in error.diagnostics or ():
        text = str(item.get("code", ""))
        ticker = item.get("ticker") or item.get("tickers")
        if ticker:
            text += f" {ticker}"
        parts.append(text)
    return "; ".join(dict.fromkeys(parts)) or str(error)


def _classify(valuation: DepotValuation, universe: set[str], sectors: Mapping[str, str], strategy_currency: str):
    """Split the lines into strategic positions, cash and foreign titles (F3, F3.1)."""
    strategic: list[LineValuation] = []
    foreign: list[ForeignPosition] = []
    unvalued: list[str] = []
    cash: list[LineValuation] = []
    for line in valuation.lines:
        if line.kind == "cash":
            cash.append(line)
            if not line.valued:
                unvalued.append(f"Cash {line.key}: {line.note}")
            continue
        if line.key not in universe:
            reason = "außerhalb des Strategieuniversums"
        elif line.currency is not None and line.currency != strategy_currency:
            reason = f"Handelswährung {line.currency} ist nicht die Strategiewährung {strategy_currency}"
        elif _sector(sectors, line.key) is None:
            reason = "ohne Sektorzuordnung"
        elif not line.valued:
            unvalued.append(f"{line.key}: {line.note}")
            continue
        else:
            strategic.append(line)
            continue
        text = f"Fremdtitel ({reason}) – bleibt außerhalb des strategiegesteuerten Teils, keine automatische Entfernung"
        if not line.valued:
            text += f"; nicht bewertbar: {line.note}"
        foreign.append(ForeignPosition(line.key, line.value, text))
    return strategic, cash, foreign, unvalued


def _limit_checks(scope: str, weights: Mapping[str, float], sectors: Mapping[str, str], params,
                  cash: float | None = None) -> list[LimitCheck]:
    titles = sorted(t for t in weights if t != "CASH")
    checks = [LimitCheck(scope, "max_titles", f"≤ {params.max_active_names}", str(len(titles)),
                         len(titles) <= params.max_active_names, tuple(titles) if len(titles) > params.max_active_names else ())]
    # Count by the core's normalized sector key; show the delivered spelling.
    by_sector: dict[str | None, list[str]] = {}
    labels: dict[str | None, str] = {None: "unbekannt"}
    for ticker in titles:
        key = _norm_sector(sectors.get(ticker))
        by_sector.setdefault(key, []).append(ticker)
        labels.setdefault(key, _sector(sectors, ticker) or "unbekannt")
    worst = max(by_sector.items(), key=lambda item: (len(item[1]), labels[item[0]]), default=(None, []))
    over = sorted(t for names in by_sector.values() if len(names) > params.max_per_sector for t in names)
    unknown = by_sector.get(None, [])
    checks.append(LimitCheck(scope, "max_per_sector", f"≤ {params.max_per_sector} je Sektor",
                             f"{len(worst[1])} ({labels[worst[0]]})" if worst[1] else "0",
                             not over and not unknown, tuple(over or unknown)))
    non_positive = tuple(t for t in titles if not (math.isfinite(weights[t]) and weights[t] > 0))
    checks.append(LimitCheck(scope, "positive_weights", "> 0", "ja" if not non_positive else "nein",
                             not non_positive, non_positive))
    total = math.fsum(weights.values())
    checks.append(LimitCheck(scope, "budget", "Summe = 100 %", _pct(total),
                             abs(total - 1) <= WEIGHT_BUDGET_TOLERANCE))
    if cash is not None:
        checks.append(LimitCheck(scope, "cash", "≥ 0", f"{cash:.2f}", cash >= 0))
    return checks


def _regime(entry: StrategyEntry, inputs: StrategyInputs, params) -> tuple[str, str]:
    gate = SimpleNamespace()

    def above_sma(*, as_of, sma_days, period):
        above, gate.regime_diagnostics = regime_above_sma(inputs.regime, as_of, sma_days, "assistant_regime_close")
        return above

    gate.sp500_above_200dma = above_sma
    config = SimpleNamespace(**asdict(entry.profile), period=params.period)
    decision = decide_regime(gate, config, params.as_of)
    return require_confirmed_regime(decision, params.as_of), decision.get("reason", "")


def _freeze(entry, depot_id, revision, assignment, dates, valuation, inputs: StrategyInputs,
            strategic_weights: Mapping[str, float]) -> FrozenTarget:
    params = entry.params(dates.signal_day.isoformat())
    action, regime_reason = _regime(entry, inputs, params)
    keeper_input = tuple(sorted(t for t in strategic_weights if t != "CASH"))
    target, evidence = {}, None
    if action == "PROCEED":
        weights, scores = calculate_portfolio(
            list(inputs.universe), params, lambda *_: inputs.prices, lambda _: dict(inputs.sectors),
            prev_holdings=list(keeper_input), prev_weights=dict(strategic_weights),
        )
        target = dict(weights)
        # MR3-06: take the evidence out once instead of carrying it on the scores.
        evidence = scores.attrs.get("selection_evidence")
    return FrozenTarget(
        entry.strategy_id, entry.version, depot_id, revision.revision_no, revision.content_sha256,
        assignment.valid_from, dates.signal_day, valuation.valuation_date, action,
        MappingProxyType(target), keeper_input, MappingProxyType(dict(strategic_weights)), regime_reason,
        _frozen_copy(evidence), tuple(inputs.universe), MappingProxyType(dict(inputs.sectors)),
        inputs.universe_provenance, inputs.sector_provenance, inputs.source, provisional=valuation.stale,
    )


def _selection_reason(evidence: Mapping | None, symbol: str) -> Reason | None:
    if not evidence:
        return None
    item = evidence.get("candidates", {}).get(symbol)
    if item is None:
        return None
    rules = evidence.get("rules", {})
    status = item.get("status")
    rank = item.get("rank")
    if status == "selected":
        if item.get("picked") == "keeper":
            text = (f"ausgewählt: Rang {rank}, bisheriger Titel im Puffer bis Rang {rules.get('buffer_cutoff')} "
                    "(Keeper)")
        else:
            text = f"ausgewählt: Rang {rank}, Auswahlplatz {item.get('position')}"
    elif status == "gap_excluded":
        text = (f"Gap-Filter: Tagesrendite {item.get('return_1d', 0.0) * 100:+.2f} % über "
                f"±{rules.get('gap_filter', 0) * 100:.0f} % – ausgeschlossen")
    elif status == "cut_after_nine":
        text = (f"nicht im Ziel: Auswahlplatz {item.get('position')} nach dem Schnitt bei "
                f"{rules.get('max_active_names')} Titeln")
    elif status == "sector_blocked":
        text = (f"nicht im Ziel: Sektorgrenze {rules.get('max_per_sector')} je Sektor "
                f"({item.get('sector')}) erreicht")
    elif status == "below_cut":
        text = f"nicht im Ziel: Rang {rank}"
        if item.get("keeper_outcome") == "top_k_full":
            text += ", Keeper-Plätze bereits voll"
        elif item.get("in_buffer") is False:
            text += f", außerhalb des Puffers bis Rang {rules.get('buffer_cutoff')}"
    elif status == "data_excluded":
        text = f"Datenausschluss ({', '.join(item.get('codes') or ()) or 'ohne Kurs'})"
    elif status == "no_score":
        text = "kein Score berechenbar"
    else:
        return None
    return Reason("selection_evidence", text)


def _friction_reason(evidence: Mapping | None, symbol: str) -> Reason | None:
    item = (evidence or {}).get("candidates", {}).get(symbol)
    if not item or not item.get("friction_kept"):
        return None
    eps = (evidence.get("rules") or {}).get("friction_eps", 0.0)
    return Reason("friction", f"Friction-Regel: bisheriges Gewicht {_pct(item['previous_weight'])} beibehalten "
                              f"(Abweichung zum Kandidatengewicht unter {eps * 100:.2f} pp)")


# --- use cases -------------------------------------------------------------------------


def universe_hints(symbols, universe, sectors: Mapping[str, str]) -> tuple[ForeignPosition, ...]:
    """Hint for foreign titles when adding, importing or switching strategy (F3 class 1).

    Only membership and sector are known here; the trading currency is checked
    with the valuation. Nothing is removed automatically.
    """
    members = set(universe)
    hints = []
    for symbol in dict.fromkeys(symbols):
        if symbol not in members:
            hints.append(ForeignPosition(symbol, None, "Fremdtitel: außerhalb des Strategieuniversums – "
                                                       "bleibt außerhalb des strategiegesteuerten Teils"))
        elif _sector(sectors, symbol) is None:
            hints.append(ForeignPosition(symbol, None, "Fremdtitel: ohne Sektorzuordnung – "
                                                       "bleibt außerhalb des strategiegesteuerten Teils"))
    return tuple(hints)


def evaluate_depot(depot: Depot, settings: DepotSettings, assignment: StrategyAssignment | None,
                   revision: HoldingsRevision | None, port: MarketDataPort, *,
                   valuation_date: date | None = None, frozen: FrozenTarget | None = None) -> Evaluation:
    """Evaluate the current holdings revision of ``depot`` with its assigned strategy."""
    base = dict(depot_id=depot.depot_id, cost_mode=settings.cost_mode, tolerance_pp=str(settings.tolerance_pp))

    def stop(status, code, detail="", **extra):
        return Evaluation(status, code, detail, **{**base, **extra})

    if assignment is None:
        return stop("invalid_input", "NO_STRATEGY_ASSIGNED")
    if assignment.depot_id != depot.depot_id or (revision is not None and revision.depot_id != depot.depot_id):
        return stop("invalid_input", "FOREIGN_DEPOT")
    entry = strategy_entry(assignment.strategy_id, assignment.strategy_version)
    if entry is None:
        return stop("invalid_input", "UNKNOWN_STRATEGY_VERSION",
                    f"{assignment.strategy_id} {assignment.strategy_version}")
    base.update(strategy_id=entry.strategy_id, strategy_version=entry.version, qualification=entry.qualification)
    if depot.strategy_currency != entry.strategy_currency:
        return stop("invalid_input", "STRATEGY_CURRENCY_MISMATCH",
                    f"{depot.strategy_currency} ≠ {entry.strategy_currency}")
    try:
        rules = TimingRules.from_settings(settings)
    except AssistantInputError as error:
        return stop("invalid_input", "UNSUPPORTED_TIMING_RULE", error.field)
    if revision is None:
        return stop("invalid_input", "HOLDINGS_UNKNOWN")

    valuation = value_depot(revision.content, port, strategy_currency=entry.strategy_currency,
                            display_currency=depot.display_currency, valuation_date=valuation_date)
    base["valuation"] = valuation
    if valuation.status == "unavailable":
        return stop("not_computable", valuation.code, valuation.detail)
    dates = strategy_dates(rules, valuation.last_complete_session)
    base["dates"] = dates
    if assignment.valid_from > valuation.last_complete_session:
        return stop("invalid_input", "STRATEGY_NOT_YET_ASSIGNED", assignment.valid_from.isoformat())
    v = valuation.valuation_date
    if v < dates.signal_day:
        return stop("stale", "VALUATION_BEFORE_SIGNAL", f"v={v.isoformat()}, s={dates.signal_day.isoformat()}")

    reuse = frozen is not None and frozen.applies_to(entry, depot.depot_id, revision, assignment,
                                                     dates.signal_day, v)
    inputs = None
    if reuse:
        universe, sectors = frozen.universe, frozen.sectors
    else:
        params = entry.params(dates.signal_day.isoformat())
        try:
            inputs = port.strategy_inputs(signal_day=dates.signal_day, period_days=_period_to_days(params.period))
        except (MarketDataUnavailable, InvalidValuationRequest) as error:
            return stop("not_computable", "STRATEGY_DATA_UNAVAILABLE", f"{error.code} {error.detail}".strip())
        universe, sectors = inputs.universe, inputs.sectors

    strategic, cash_lines, foreign, unvalued = _classify(valuation, set(universe), sectors, entry.strategy_currency)
    base["foreign"] = tuple(foreign)
    if unvalued:
        return stop("not_computable", "STRATEGIC_PART_NOT_VALUED", "; ".join(unvalued))
    strategic_nav = math.fsum([line.value for line in (*strategic, *cash_lines)])
    cash_value = math.fsum(line.value for line in cash_lines)
    other = math.fsum(f.value for f in foreign if f.value is not None)
    capital = CapitalSplit(strategic_nav, other, all(f.value is not None for f in foreign),
                           valuation.total, tuple(line.key for line in strategic),
                           tuple(line.key for line in cash_lines))
    base["capital"] = capital
    if strategic_nav <= 0:
        return _finish("no_change", "NO_STRATEGIC_CAPITAL", base, (), (), None, valuation)
    current_values = {line.key: line.value for line in strategic}
    current_weights = {key: value / strategic_nav for key, value in current_values.items()}
    current_weights["CASH"] = cash_value / strategic_nav

    if not reuse:
        try:
            frozen = _freeze(entry, depot.depot_id, revision, assignment, dates, valuation, inputs, current_weights)
        except DataQualityError as error:
            return stop("not_computable", "STRATEGY_NOT_COMPUTABLE", _diagnostic_detail(error))
    base.update(frozen=frozen, frozen_reused=reuse)
    params = entry.params(frozen.signal_day.isoformat())
    conventions = _conventions(entry, settings, frozen, foreign, valuation)
    base["conventions"] = conventions
    notes = [SCOPE_NOTE] if foreign else []
    if any(line.fx is not None for line in cash_lines):
        notes.append(f"Cash in Fremdwährung: {CONVERSION_NOTE}")
    base["notes"] = tuple(notes)

    actual_limits = _limit_checks("actual", current_weights, sectors, params, cash_value)
    actual_ok = all(check.passed for check in actual_limits)

    if frozen.action == "HOLD":
        regime = Reason("regime", f"Regimeregel HOLD am Signalstichtag {frozen.signal_day.isoformat()}: "
                                  "S&P 500 nicht über der 200-Tage-Linie – Bestand bleibt unverändert")
        measures = tuple(Measure(key, "halten", _sector(sectors, key), value, current_weights[key],
                                 current_weights[key], 0.0, (regime,)) for key, value in current_values.items())
        status, code = ("no_change", "REGIME_HOLD") if actual_ok else ("not_compliant", "HOLD_WITH_LIMIT_VIOLATION")
        return _finish(status, code, base, measures, tuple(actual_limits), None, valuation)

    target = dict(frozen.target_weights)
    target_limits = _limit_checks("target", target, sectors, params)
    limits = (*target_limits, *actual_limits)
    if not all(check.passed for check in target_limits):
        return stop("not_compliant", "TARGET_LIMIT_VIOLATED",
                    ", ".join(c.name for c in target_limits if not c.passed), limits=limits)

    tolerance = float(settings.tolerance_pp) / 100.0
    titles_now = set(current_values)
    titles_target = {ticker for ticker in target if ticker != "CASH"}
    # F5 (decision 23.12.2026): only title weights count; a cash remainder alone triggers nothing.
    # With identical titles the actual book has the target's counts and sectors and cash >= 0, so
    # ``actual_ok`` cannot fail here today; it stays as the binding-limit precedence of F5.
    if (titles_now == titles_target and actual_ok
            and all(abs(target[t] - current_weights[t]) < tolerance for t in titles_now)):
        within = Reason("tolerance", f"alle Titelgewichte innerhalb der Handelstoleranz {settings.tolerance_pp} pp")
        measures = []
        for key in sorted(titles_now):
            reasons = [r for r in (_selection_reason(frozen.selection_evidence, key),
                                   _friction_reason(frozen.selection_evidence, key)) if r]
            measures.append(Measure(key, "halten", _sector(sectors, key), current_values[key], current_weights[key],
                                    target[key], 0.0, (*reasons, within)))
        status = "no_change"
        if any(not any(r.source == "selection_evidence" for r in m.reasons) for m in measures):
            return stop("not_computable", "REASON_MISSING", limits=limits)
        return _finish(status, "WITHIN_TOLERANCE", base, tuple(measures), limits, None, valuation)

    # Full rebalance onto the target: prices at v for every current and target title.
    prices = {line.key: line.price for line in strategic}
    missing = sorted(titles_target - set(prices))
    if missing:
        quotes = _target_quotes(port, missing, valuation, entry.strategy_currency)
        if isinstance(quotes, tuple):
            return stop("not_computable", *quotes, limits=limits)
        prices.update(quotes)
    quantities = {line.key: float(line.amount) for line in strategic}
    try:
        costs, trade_values = _project_costs(settings, valuation, current_values, quantities, cash_value,
                                             strategic_nav, target, prices, entry.strategy_currency)
    except DataQualityError as error:
        code = error.diagnostics[0]["code"] if error.diagnostics else ""
        if code == "INSUFFICIENT_MODEL_NAV":  # a rule result: the costs consume the capital
            return stop("not_compliant", "INSUFFICIENT_NAV_AFTER_COSTS", _diagnostic_detail(error), limits=limits)
        return stop("not_computable", "COST_PROJECTION_FAILED", _diagnostic_detail(error), limits=limits)

    measures = []
    missing_reasons = []
    for key in sorted(titles_now | titles_target):
        current = current_values.get(key, 0.0)
        weight_now = current_weights.get(key, 0.0)
        weight_target = target.get(key, 0.0)
        trade = trade_values.get(key, 0.0)
        if weight_target > 0 and key not in current_values:
            action = "neu"
        elif weight_target == 0:
            action = "entfernen"
        elif trade > 0:
            action = "aufstocken"
        elif trade < 0:
            action = "reduzieren"
        else:
            action = "halten"
        selection = _selection_reason(frozen.selection_evidence, key)
        reasons = [selection] if selection else []
        if action in ("aufstocken", "reduzieren", "halten"):
            friction = _friction_reason(frozen.selection_evidence, key)
            if friction:
                reasons.append(friction)
            reasons.extend(_amount_reasons(key, frozen, weight_now, weight_target, current, strategic_nav,
                                           costs, trade, v))
        if selection is None:
            missing_reasons.append(key)
        measures.append(Measure(key, action, _sector(sectors, key), current, weight_now, weight_target, trade,
                                tuple(reasons)))
    if missing_reasons:
        return stop("not_computable", "REASON_MISSING", ", ".join(missing_reasons), limits=limits,
                    measures=tuple(measures), costs=costs)
    return _finish("action_required", "", base, tuple(measures), limits, costs, valuation)


def _finish(status, code, base, measures, limits, costs, valuation: DepotValuation) -> Evaluation:
    if valuation.stale and status in ("action_required", "no_change"):
        status, code = "stale", "STALE_VALUATION"
    return Evaluation(status, code, "", measures=measures, limits=tuple(limits), costs=costs, **base)


def _target_quotes(port: MarketDataPort, symbols, valuation: DepotValuation, strategy_currency: str):
    """Prices at ``v`` for target titles that are not held; same source and observation."""
    try:
        snapshot: MarketSnapshot = port.snapshot(symbols, target_currency=strategy_currency,
                                                 valuation_date=valuation.valuation_date)
    except (MarketDataUnavailable, InvalidValuationRequest) as error:
        return ("TARGET_PRICE_MISSING", f"{error.code} {error.detail}".strip())
    if (snapshot.source != valuation.source or snapshot.valuation_date != valuation.valuation_date
            or snapshot.last_complete_session != valuation.last_complete_session):
        return ("OBSERVATION_CHANGED", snapshot.source)
    prices = {}
    for symbol in symbols:
        quote = snapshot.quotes.get(symbol)
        problem = _quote_problem(quote, snapshot, valuation.valuation_date)
        if problem is not None:
            return ("TARGET_PRICE_MISSING", f"{symbol}: {reason_text(problem.code)}")
        if (quote.currency != strategy_currency or quote.session != valuation.valuation_date
                or not _model_symbol(symbol, valuation.valuation_date)):
            return ("TARGET_PRICE_MISSING", f"{symbol}: kein XNYS-Kurs in {strategy_currency} am Bewertungsstichtag")
        prices[symbol] = quote.price
    return prices


def _project_costs(settings: DepotSettings, valuation: DepotValuation, current_values, quantities, cash_value,
                   nav, target, prices, strategy_currency) -> tuple[CostProjection, dict]:
    fee, slip = float(settings.fee_bps), float(settings.slippage_bps)
    v = valuation.valuation_date
    if settings.cost_mode == "included":
        # Reference path (§4): an isolated hypothetical booking at v, never stored.
        p = previous_session(v)
        plan = RebalancePlan(p, "PROCEED", dict(target))
        if plan.event_id[1] != v:
            raise DataQualityError([quality_issue("COST_PROJECTION_EXECUTION_MISMATCH", v, "assistant_costs")])
        state = PortfolioState(p, strategy_currency, cash_value, dict(quantities))
        booking = book_rebalance(state, plan, ModelClose(v, strategy_currency, dict(prices)),
                                 valuation.observed_at, ModelCosts(fee, slip, 0.0))
        # Invariant: the booking's before-valuation is the valuation at v.
        if booking is None or not math.isclose(booking.before.nav, nav, rel_tol=0, abs_tol=8 * math.ulp(nav)):
            raise DataQualityError([quality_issue("COST_PROJECTION_BEFORE_MISMATCH", v, "assistant_costs")])
        trades = {key: booking.after.position_values.get(key, 0.0) - booking.before.position_values.get(key, 0.0)
                  for key in set(booking.before.position_values) | set(booking.after.position_values)}
        return CostProjection("included", "book_rebalance", fee, slip, booking.turnover, booking.fees,
                              booking.slippage, nav, booking.after.nav, booking.after.cash, 0.0), trades
    trades = {key: target.get(key, 0.0) * nav - current_values.get(key, 0.0)
              for key in set(current_values) | set(target) if key != "CASH"}
    after = {key: target[key] * nav for key in target if key != "CASH"}
    cash_after = target.get("CASH", 0.0) * nav
    costs = order_costs(current_values, cash_value, after, cash_after, fee_bps=fee, slippage_bps=slip)
    return CostProjection("display_only", "order_costs", fee, slip, costs.turnover, costs.fees, costs.slippage,
                          nav, nav, cash_after, max(0.0, costs.total - cash_after)), trades


def _amount_reasons(key, frozen: FrozenTarget, weight_now, weight_target, current, nav, costs: CostProjection,
                    trade, v) -> list[Reason]:
    reasons = [Reason("drift", f"Gewicht {_pct(weight_now)} gegenüber Ziel {_pct(weight_target)}")]
    basis = frozen.basis_weights.get(key)
    if v != frozen.v0 and basis is not None:
        reasons.append(Reason("drift", f"Drift seit v₀ {frozen.v0.isoformat()}: {_pct(basis)} → {_pct(weight_now)}"))
    if costs.mode == "included" and costs.total > 0:
        gross = weight_target * nav - current
        share = weight_target * (costs.gross_nav - costs.net_nav)
        text = f"Kostenanteil {-share:,.2f} (Kosten einberechnet)"
        if abs(gross) <= 1e-9 * nav and trade != 0:
            text = f"Maßnahme ausschließlich aus Kosten: {trade:,.2f} (Kosten einberechnet)"
        reasons.append(Reason("cost_projection", text))
    return reasons


def _conventions(entry: StrategyEntry, settings: DepotSettings, frozen: FrozenTarget, foreign, valuation):
    items = [
        Convention("ENTRY_ACTUAL_HOLDINGS",
                   f"Einstieg mit tatsächlichem Bestand bei v₀ {frozen.v0.isoformat()} für das Signal "
                   f"{frozen.signal_day.isoformat()} (Forschung: Signalgewichte bei s)"),
        Convention("TOLERANCE", f"Handelstoleranz {settings.tolerance_pp} pp als Gesamtschwelle, nur Titelgewichte"),
        Convention("COST_MODE", "Kostenmodus: " + ("einberechnet" if settings.cost_mode == "included"
                                                   else "nur anzeigen")
                   + f", Gebühr {settings.fee_bps} bp, Slippage {settings.slippage_bps} bp"),
        Convention("UNROUNDED", "Gegenwerte rechnerisch ohne Stückelung und Rundung"),
        Convention("SECTOR_STATE", frozen.sector_provenance),
    ]
    if foreign:
        items.append(Convention("FOREIGN_TITLES", "Fremdtitel bleiben außerhalb des strategiegesteuerten Teils (F3.1 A)"))
    if valuation.fx_dependent:
        items.append(Convention("FX_CONVERSION", f"FX-Umrechnung bei v: {CONVERSION_NOTE}"))
    return tuple(items)
