"""Use cases and view models for the Streamlit UI (plan v4 §8 MR6).

The UI only calls this module (§4: "die UI kennt nur die Use Cases"). Every
figure shown comes from a use case or a stored record; nothing is computed
twice (N-01). Amounts stay in the strategy currency; the display currency is
applied here at the edge with ``display_amount`` and the rate the valuation
delivered (MR2-10):

- current holdings: ``value_depot(..., display_currency=…)`` and ``display_view``
- stored records: the record keeps no display rate (MR5), so the rate is
  observed again at the record's valuation date ``v`` through the same port
  (decision 24.12.2026) and accepted only for that date and the record's
  source; otherwise the strategy currency is shown with a note.

MR6 offers the synthetic data source only. Each demo scenario lives in its
own directory ``<data-dir>/demo/<scenario>`` (decision 24.12.2026), so the
append-only personal store is never touched and a demo can be reset. The
clock is pinned to the package's observation time, so the demo is
reproducible (records included).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
import json
import math
from pathlib import Path
import re
import shutil

from .demo.synthetic_package import OTHER_EUR, OTHER_USD, build_synthetic_package
from .evaluation import ACTIONS, universe_hints
from .exchange_csv import format_holdings, parse_holdings
from .holdings import (
    COST_MODES, Area, Depot, DepotSettings, HoldingsContent, Position, StrategyAssignment,
)
from .market_data import MarketDataUnavailable, InvalidValuationRequest, PackageMarketData, last_complete_session
from .money import AssistantInputError, FxRate, Money, decimal_text
from .proposals import (
    EDITING_TEXT, REASON_TEXT, STRATEGY_CHANGE_NOTICE, assess, depot_overview, editing_status, effective_assignment,
    record_editing, run_evaluation,
)
from .repository import (
    DATA_DIR_ENV, ConcurrentUpdateError, NotFoundError, Repository, check_storage_location, default_data_dir,
)
from .strategies import CATALOG, StrategyEntry
from .timing import TimingRules, strategy_dates
from .valuation import display_amount, display_view, value_depot

DEMO_FORMAT = "aktien_oop.assistant.demo.v1"
DEMO_MARKER = "demo.json"
DEMO_END = date(2026, 12, 22)
DEMO_VALID_FROM = date(2026, 1, 1)
BIND_ADDRESS = "127.0.0.1"
DISPLAY_CURRENCIES = ("EUR", "USD")

DATA_SOURCE_LABEL = "Synthetische Demo-Daten – keine Marktdaten"
PROTOTYPE_NOTICE = (
    "Unverbindlicher Prototyp – wirtschaftlich nicht qualifiziert. Der Assistent berechnet und erklärt "
    "regelbasierte Ergebnisse der von Ihnen gewählten Strategie; er gibt keine Anlageempfehlung, führt keine "
    "Orders aus und verspricht keinen Erfolg. Entscheidung und Umsetzung liegen allein bei Ihnen. "
    "Nicht für die Bereitstellung an Dritte. Dieser Hinweis ist kein rechtlich geprüfter Haftungsausschluss."
)
NUMBER_HINT = ("Zahlen mit Komma als Dezimaltrennzeichen und ohne Tausendertrennzeichen eingeben, "
               "z. B. 1000, 12,5 oder 16,071.")
HISTORY_NOTICE = (
    "Historische Strategiebewertung zur Auswahl und Information – keine Zukunftsaussage und nicht die "
    "Entwicklung Ihres eigenen Portfolios."
)
VIEW_LABELS = {
    "actual": "Ist – tatsächlicher Bestand (Grundlage jeder Auswertung)",
    "target": "Soll – strategisches Ziel",
}

COST_MODE_TEXT = {
    "included": "einberechnet – Kosten mindern das investierbare Kapital und gehen in die Gegenwerte ein",
    "display_only": "nur anzeigen – Kosten werden ausgewiesen, aber nicht abgezogen; ein zusätzlicher "
                    "Kapitalbedarf wird gesondert genannt",
}
ORIGIN_TEXT = {"manual": "manuell erfasst", "import": "Import", "adoption": "Vorschlagsübernahme",
               "inflow": "Zufluss"}
HOLDINGS_STATUS_TEXT = {"explicit_empty": "bewusst leer (nur Cash)", "listed": "Positionen erfasst"}
LIMIT_TEXT = {"max_titles": "Anzahl Titel", "max_per_sector": "Titel je Sektor", "budget": "Budget",
              "positive_weights": "positive Gewichte", "cash": "Cash"}
SCOPE_TEXT = {"target": "Soll", "actual": "Ist"}
SORT_OPTIONS = ("Titel", "Maßnahme", "Gewichtsdifferenz (größte zuerst)", "Gegenwert (größte zuerst)")

INPUT_ERRORS = {
    "INVALID_SYMBOL": "Ungültiges Wertpapierkürzel",
    "INVALID_NUMBER": "Keine gültige Zahl",
    "NONPOSITIVE_NUMBER": "Die Menge muss größer als null sein",
    "NEGATIVE_NUMBER": "Der Betrag darf nicht negativ sein",
    "NUMBER_TOO_LARGE": "Zahl zu groß",
    "NUMBER_TOO_PRECISE": "Zu viele Nachkommastellen",
    "INVALID_CURRENCY": "Ungültige Währung (drei Großbuchstaben, z. B. EUR)",
    "DUPLICATE_SYMBOL": "Ein Wertpapier ist doppelt erfasst",
    "DUPLICATE_CASH_CURRENCY": "Eine Cash-Währung ist doppelt erfasst",
    "EMPTY_STATUS_WITH_POSITIONS": "„Bewusst leer“ ist gewählt, es sind aber Positionen erfasst",
    "LISTED_WITHOUT_POSITIONS": "Keine Positionen erfasst – einen reinen Cash-Bestand bitte als „bewusst leer“ "
                                "kennzeichnen",
    "INVALID_DATE": "Ungültiges Datum",
    "FILE_TOO_LARGE": "Datei zu groß",
    "INVALID_ENCODING": "Die Datei ist nicht UTF-8-kodiert",
    "UNKNOWN_HEADER": "Unbekannte Kopfzeile",
    "CONFLICTING_HEADER": "Kopfzeile mehrfach angegeben",
    "MISSING_HEADER": "Kopfzeile fehlt",
    "UNSUPPORTED_FORMAT": "Nicht unterstütztes Dateiformat",
    "CURRENCY_MISMATCH": "Die Währung der Datei passt nicht zur Strategiewährung des Depots",
    "INVALID_CSV": "Die CSV-Datei ist fehlerhaft",
    "INVALID_COLUMNS": "Unerwartete Spalten",
    "INVALID_ROW": "Fehlerhafte Zeile",
    "INVALID_ROW_TYPE": "Unbekannter Zeilentyp",
    "INVALID_HOLDINGS_STATUS": "Ungültiger Bestandsstatus",
    "INVALID_COST_MODE": "Ungültiger Kostenmodus",
    "ASSIGNMENT_BEFORE_PREVIOUS": "Eine neue Zuordnung darf nicht vor der bisherigen gelten",
    "DUPLICATE_ID": "Die Kennung ist bereits vergeben",
    "INVALID_NOTE": "Notiz zu lang",
    "NOT_A_PROPOSAL": "Nur Vorschläge mit Handlungsbedarf haben einen Bearbeitungsstatus",
    "INVALID_NAME": "Ungültiger Name",
    "NUMBER_FORMAT": ("Zahl nicht eindeutig – bitte mit Komma als Dezimaltrennzeichen und ohne "
                      "Tausendertrennzeichen eingeben (z. B. 1000, 12,5 oder 16,071)"),
    "NOT_A_NUMBER": ("Keine gültige Zahl – bitte nur Ziffern, mit Komma als Dezimaltrennzeichen, eingeben "
                     "(z. B. 1000, 12,5 oder 16,071)"),
    "INVALID_CASH": "Cash-Beträge dürfen nicht negativ sein",
}


_PREVIEW = object()


class ServiceError(RuntimeError):
    """A rejected action with a text for the user; nothing was changed."""


def input_error_text(error: AssistantInputError) -> str:
    text = INPUT_ERRORS.get(error.code, error.code)
    where = f" ({error.field})" if error.field else ""
    detail = f": {error.detail}" if error.detail else ""
    return f"{text}{where}{detail}"


def _service_error(error: Exception) -> ServiceError:
    if isinstance(error, AssistantInputError):
        return ServiceError(input_error_text(error))
    if isinstance(error, ConcurrentUpdateError):
        return ServiceError("Der Stand hat sich zwischenzeitlich geändert – bitte die Seite neu laden und "
                            "die Eingabe prüfen. Es wurde nichts gespeichert.")
    if isinstance(error, NotFoundError):
        return ServiceError(f"Nicht gefunden: {error}")
    return ServiceError(str(error))


# --- formatting (presentation only) --------------------------------------------------


def number_text(value: float | Decimal | None, decimals: int = 2) -> str:
    if value is None:
        return "–"
    text = f"{float(value):,.{decimals}f}"
    return text.replace(",", "\0").replace(".", ",").replace("\0", ".")


def money_text(value: float | None, code: str) -> str:
    return "–" if value is None else f"{number_text(value)} {code}"


def percent_text(weight: float | None) -> str:
    return "–" if weight is None else f"{number_text(weight * 100)} %"


def quantity_text(value) -> str:
    text = decimal_text(Decimal(str(value)))
    return text.replace(".", ",")


def _cell(value) -> str:
    """A table cell as text; empty cells of new editor rows (None, NaN) become ``""``."""
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return ""
    return str(value).strip()


def _rows(value) -> list[dict]:
    """Editor rows as a list of dicts, whatever table type the editor returned."""
    if hasattr(value, "to_dict"):
        return value.to_dict("records")
    return list(value or [])


_GERMAN_NUMBER = re.compile(r"[+-]?[0-9]+(?:,[0-9]+)?")
_SEPARATED_NUMBER = re.compile(r"[+-]?[0-9][0-9.,'\s]*[0-9]")


def input_number(value) -> str:
    """A stored decimal as form text in the input format of the UI (``16,071``)."""
    return quantity_text(value)


def _decimal_input(text, field: str) -> str:
    """Form text in the German input format to a decimal string (MR6-06, N1).

    The comma is the only decimal separator and thousands separators are not
    allowed, so ``16,071`` is always sixteen point zero seven one. Anything else
    (``1.000``, ``1.5``, ``1 000``, ``1.000,5``) is refused instead of being
    guessed; text that is no number at all (``abc``, ``1e3``) gets its own
    message. The CSV exchange format keeps its own rules.
    """
    value = _cell(text)
    if not value:
        return value
    if not _GERMAN_NUMBER.fullmatch(value):
        code = "NUMBER_FORMAT" if _SEPARATED_NUMBER.fullmatch(value) else "NOT_A_NUMBER"
        raise AssistantInputError(code, field, value)
    return value.replace(",", ".")


def runtime_problem(address, gather_usage_stats) -> str:
    """The app runs only bound to 127.0.0.1 and without usage statistics (§4, M-26)."""
    problems = []
    if address != BIND_ADDRESS:
        problems.append(f"Server nicht an {BIND_ADDRESS} gebunden (server.address = {address!r})")
    if gather_usage_stats is not False:
        problems.append("Nutzungsstatistik nicht abgeschaltet (browser.gatherUsageStats muss false sein)")
    if not problems:
        return ""
    return ("Start abgebrochen: " + "; ".join(problems)
            + ". Bitte über `python -m aktien_oop.assistant.ui` starten.")


# --- demo scenarios ------------------------------------------------------------------


@dataclass(frozen=True)
class Scenario:
    key: str
    title: str
    regime: str
    description: str


SCENARIOS = {
    "invest": Scenario("invest", "Datenstand A – Regime investiert", "rising",
                       "Synthetischer Regimeindex über der 200-Tage-Linie: reguläre Umschichtungen."),
    "hold": Scenario("hold", "Datenstand B – Regimeregel HOLD", "falling",
                     "Synthetischer Regimeindex unter der 200-Tage-Linie: keine Umschichtung, Bestand bleibt."),
}

# Holdings at v of the demo depot without changes: the target of the cash-only demo depot at
# 10,000 USD in data state A, quantities rounded down to 0.001 (computed once, kept as data).
_ALIGNED = (("ZZAC", "16.071"), ("ZZBA", "11.775"), ("ZZCB-B", "9.054"), ("ZZDA", "7.561"), ("ZZDB", "6.608"),
            ("ZZEA", "5.822"), ("ZZFA", "5.195"), ("ZZFB", "4.895"), ("ZZGA", "4.481"))


@dataclass(frozen=True)
class DemoDepot:
    depot_id: str
    area_id: str
    name: str
    settings: DepotSettings
    content: HoldingsContent | None
    purpose: str


DEMO_AREAS = (Area("bereich-a", "Bereich A – Altersvorsorge (Demo)"),
              Area("bereich-b", "Bereich B – Ausbildung (Demo)"))


def _demo_depots() -> tuple[DemoDepot, ...]:
    usd = lambda amount: Money(Decimal(amount), "USD")  # noqa: E731
    return (
        DemoDepot("demo-neuaufbau", "bereich-a", "Neuaufbau aus Cash",
                  DepotSettings(Decimal(10), Decimal(5), cost_mode="included"),
                  HoldingsContent(DEMO_END, "explicit_empty", (), (usd("10000"),)),
                  "Bewusst leerer Bestand mit 10.000 USD Cash, Kosten einberechnet"),
        DemoDepot("demo-umschichtung", "bereich-a", "Umschichtung mit Fremdtiteln",
                  DepotSettings(Decimal(10), Decimal(5), cost_mode="display_only"),
                  HoldingsContent(DEMO_END, "listed",
                                  (Position("ZZAA", Decimal(40)), Position("ZZBA", Decimal(60)),
                                   Position("ZZDA", Decimal(30)), Position(OTHER_USD, Decimal(25)),
                                   Position(OTHER_EUR, Decimal(15))),
                                  (usd("1500"), Money(Decimal(800), "EUR"))),
                  "Bestand mit zwei Fremdtiteln und EUR-Cash, Kosten nur angezeigt"),
        DemoDepot("demo-ausgerichtet", "bereich-b", "Ausgerichtet (keine Änderung)",
                  DepotSettings(),
                  HoldingsContent(DEMO_END, "listed", tuple(Position(s, Decimal(q)) for s, q in _ALIGNED),
                                  (usd("0.70"),)),
                  "Bestand entspricht dem Ziel innerhalb der Handelstoleranz"),
        DemoDepot("demo-ohne-bestand", "bereich-b", "Fehlerfall: Bestand unbekannt",
                  DepotSettings(), None,
                  "Kein Bestand erfasst – unterscheidet sich von einem bewusst leeren Depot"),
    )


def data_root(data_dir: Path | str | None = None) -> Path:
    """The given directory, else ``AKTIEN_OOP_ASSISTANT_DATA_DIR``, else the user data directory."""
    return Path(data_dir) if data_dir else default_data_dir()


def demo_directory(data_dir: Path | str | None, scenario: str) -> Path:
    if scenario not in SCENARIOS:
        raise ServiceError(f"Unbekanntes Demo-Szenario: {scenario}")
    return data_root(data_dir) / "demo" / scenario


@dataclass(frozen=True)
class Workspace:
    """One prepared demo scenario: its directory, pinned market data and pinned clock."""

    scenario: Scenario
    directory: Path
    dataset_id: str
    valuation_sha256: str
    observed_at: datetime

    @property
    def db_path(self) -> Path:
        return self.directory / "assistant.db"

    def port(self) -> PackageMarketData:
        return PackageMarketData(self.directory / "package", dataset_id=self.dataset_id,
                                 valuation_sha256=self.valuation_sha256, clock=lambda: self.observed_at)

    def repository(self) -> Repository:
        stamp = self.observed_at.isoformat(timespec="microseconds")
        return Repository(self.db_path, clock=lambda: stamp)


def _seed(workspace: Workspace):
    with workspace.repository() as repository:
        entry = CATALOG["balanced_v2"]
        for area in DEMO_AREAS:
            repository.create_area(area)
        for item in _demo_depots():
            repository.create_depot(Depot(item.depot_id, item.area_id, item.name, entry.strategy_currency),
                                    item.settings)
            repository.assign_strategy(StrategyAssignment(item.depot_id, entry.strategy_id, entry.version,
                                                          DEMO_VALID_FROM), expected_no=None)
            if item.content is not None:
                repository.append_revision(item.depot_id, item.content, origin="manual", expected_predecessor=None)


def prepare_demo(data_dir: Path | str | None, scenario: str) -> Workspace:
    """Build the scenario directory on first use (package, store, demo depots), then reuse it."""
    directory = demo_directory(data_dir, scenario)
    try:
        check_storage_location(directory / "assistant.db")
    except AssistantInputError:
        raise ServiceError(f"Das Datenverzeichnis {directory} liegt im Repository – bitte ein Verzeichnis "
                           "außerhalb wählen.") from None
    _own_directory(data_dir, scenario, directory)
    marker = directory / DEMO_MARKER
    if marker.exists():
        try:
            data = json.loads(marker.read_text(encoding="utf-8"))
            if data.get("format") != DEMO_FORMAT or data.get("scenario") != scenario:
                raise ValueError(data.get("format"))
            return Workspace(SCENARIOS[scenario], directory, data["dataset_id"], data["valuation_sha256"],
                             datetime.fromisoformat(data["observed_at"]))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            raise ServiceError(f"Demo-Verzeichnis {directory} ist nicht lesbar – bitte zurücksetzen.") from None
    if directory.exists() and any(directory.iterdir()):
        raise ServiceError(f"Demo-Verzeichnis {directory} ist unvollständig oder wird gerade aufgebaut – "
                           "bitte neu laden oder zurücksetzen.")
    try:
        package = build_synthetic_package(directory / "package", end=DEMO_END, regime=SCENARIOS[scenario].regime)
        workspace = Workspace(SCENARIOS[scenario], directory, package.dataset_id, package.valuation_sha256,
                              package.observed_at)
        _seed(workspace)
    except (OSError, AssistantInputError, ConcurrentUpdateError) as error:
        raise ServiceError(f"Demo-Aufbau in {directory} fehlgeschlagen ({error}) – bitte neu laden oder "
                           "zurücksetzen.") from None
    text = json.dumps({"format": DEMO_FORMAT, "scenario": scenario, "dataset_id": package.dataset_id,
                       "valuation_sha256": package.valuation_sha256,
                       "observed_at": package.observed_at.isoformat()}, indent=2, sort_keys=True) + "\n"
    temporary = directory / (DEMO_MARKER + ".tmp")
    temporary.write_bytes(text.encode("utf-8"))
    temporary.replace(marker)
    return workspace


def _own_directory(data_dir, scenario: str, directory: Path):
    """The scenario directory must be the real ``<data-dir>/demo/<scenario>``, reached without a link
    or junction (MR6-03); otherwise nothing is read, built or deleted."""
    expected = data_root(data_dir).resolve() / "demo" / scenario
    if (directory.exists() or directory.is_symlink()) and (directory.is_symlink() or directory.resolve() != expected):
        raise ServiceError(f"Demo-Verzeichnis {directory} ist ein Verweis auf einen anderen Ort – abgelehnt.")
    if directory.parent.exists() and directory.parent.resolve() != expected.parent:
        raise ServiceError(f"Demo-Verzeichnis {directory.parent} ist ein Verweis auf einen anderen Ort – abgelehnt.")


def reset_demo(data_dir: Path | str | None, scenario: str) -> Workspace:
    """Delete only the scenario's own directory and build it again."""
    directory = demo_directory(data_dir, scenario)
    _own_directory(data_dir, scenario, directory)
    if directory.exists():
        try:
            shutil.rmtree(directory)
        except OSError as error:
            raise ServiceError(f"Zurücksetzen nicht möglich ({error.strerror or error}) – ist die Demo noch in "
                               "einem anderen Fenster geöffnet? Bitte erneut versuchen.") from None
    return prepare_demo(data_dir, scenario)


# --- view models ---------------------------------------------------------------------


@dataclass(frozen=True)
class Display:
    """Display currency decision for one view; values stay in the strategy currency until shown."""

    currency: str
    strategy_currency: str
    rate: FxRate | None
    note: str

    def money(self, value: float | None) -> str:
        if value is None:
            return "–"
        if self.rate is None:
            return money_text(value, self.strategy_currency)
        return money_text(display_amount(value, self.rate), self.currency)


@dataclass(frozen=True)
class MeasureRow:
    symbol: str
    action: str
    current_weight: float
    target_weight: float
    difference: float
    trade_value: float
    cells: dict


@dataclass(frozen=True)
class EvaluationItem:
    evaluation_no: int
    label: str
    kind: str


@dataclass
class EvaluationView:
    evaluation_no: int
    kind: str
    kind_label: str
    simulation_reason: str | None
    status: str
    status_text: str
    summary: str
    detail: str
    validity: str
    validity_reasons: list[str]
    current: bool
    editing: str | None
    editing_status: str | None
    expected_event_no: int
    editing_history: list[dict]
    strategy: str
    qualification: str
    dates: list[tuple[str, str]]
    provenance: list[tuple[str, str]]
    display: Display
    capital: list[tuple[str, str]]
    measures: list[MeasureRow]
    chart: list[dict]
    limits: list[dict]
    costs: list[tuple[str, str]]
    cost_mode: str
    foreign: list[dict]
    conventions: list[dict]
    notes: list[str]
    valuation_lines: list[dict]
    settings: list[tuple[str, str]]
    holdings: list[tuple[str, str]]
    frozen: list[tuple[str, str]]
    created_at: str


@dataclass
class HoldingsView:
    known: bool
    revision: list[tuple[str, str]]
    revision_no: int | None
    as_of: date | None
    explicit_empty: bool
    positions: list[dict]
    cash: list[dict]
    lines: list[dict]
    summary: str
    total: str
    display_note: str
    data_state: list[tuple[str, str]]
    hints: list[str]
    hint_problem: str


@dataclass
class ImportPreview:
    ok: bool
    error: str = ""
    as_of: str = ""
    status: str = ""
    rows: list[dict] = field(default_factory=list)
    hints: list[str] = field(default_factory=list)
    unchanged: bool = False
    expected_predecessor: int | None = None
    data: bytes = b""
    depot_id: str = ""


def _slug(name: str, fallback: str) -> str:
    text = name.strip().lower()
    for old, new in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
        text = text.replace(old, new)
    text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")[:48].strip("-")
    return text or fallback


def _unique(base: str, taken: set[str]) -> str:
    candidate, number = base, 2
    while candidate in taken:
        candidate, number = f"{base}-{number}", number + 1
    return candidate


def _strategy_label(entry: StrategyEntry) -> str:
    return f"{entry.name} – Version {entry.version}"


class Session:
    """One UI run on one workspace: opens its own repository connection (not shared across threads)."""

    def __init__(self, workspace: Workspace):
        self.workspace = workspace
        self.repository = workspace.repository()
        self.port = workspace.port()
        self._universe = None

    @classmethod
    def open(cls, scenario: str, data_dir: Path | str | None = None) -> "Session":
        return cls(prepare_demo(data_dir, scenario))

    def close(self):
        self.repository.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # -- context ----------------------------------------------------------
    @property
    def observed_at(self) -> datetime:
        return self.workspace.observed_at

    @property
    def scenario_title(self) -> str:
        return self.workspace.scenario.title

    def data_state(self) -> list[tuple[str, str]]:
        session = last_complete_session(self.observed_at)
        dates = strategy_dates(TimingRules(), session)
        return [("Datenquelle", DATA_SOURCE_LABEL),
                ("Szenario", self.workspace.scenario.title),
                ("Datensatz", self.workspace.dataset_id),
                ("Beobachtungszeitpunkt (gepinnt)", self.observed_at.isoformat()),
                ("Letzte vollständige Sitzung", session.isoformat()),
                ("Signalstichtag s", dates.signal_day.isoformat()),
                ("Nächster regulärer Termin n", dates.next_execution_day.isoformat())]

    def today(self) -> date:
        return last_complete_session(self.observed_at)

    def _universe_state(self):
        if self._universe is None:
            try:
                dates = strategy_dates(TimingRules(), self.today())
                inputs = self.port.strategy_inputs(signal_day=dates.signal_day, period_days=1)
                self._universe = (inputs.universe, inputs.sectors, "")
            except (MarketDataUnavailable, InvalidValuationRequest) as error:
                self._universe = ((), {}, f"Universumsprüfung nicht möglich: {error.code} {error.detail}".strip())
        return self._universe

    def universe_check(self, symbols) -> tuple[list[str], str]:
        """F3 class 1: hints for foreign titles; nothing is removed."""
        universe, sectors, problem = self._universe_state()
        if problem:
            return [], problem
        return [f"{hint.symbol}: {hint.reason}" for hint in universe_hints(symbols, universe, sectors)], ""

    # -- areas and depots (S-01) -------------------------------------------
    def areas(self) -> list[tuple[str, str]]:
        return [(area.area_id, area.name) for area in self.repository.areas()]

    def create_area(self, name: str) -> str:
        try:
            area_id = _unique(_slug(name, "bereich"), {a.area_id for a in self.repository.areas()})
            self.repository.create_area(Area(area_id, name))
        except (AssistantInputError, NotFoundError, ConcurrentUpdateError) as error:
            raise _service_error(error) from None
        return area_id

    def rename_area(self, area_id: str, name: str):
        try:
            self.repository.rename_area(area_id, name)
        except (AssistantInputError, NotFoundError) as error:
            raise _service_error(error) from None

    def depots(self, area_id: str | None = None) -> list[tuple[str, str]]:
        return [(depot.depot_id, depot.name) for depot in self.repository.depots(area_id)]

    def depot_label(self, depot_id: str) -> str:
        depot = self.repository.depot(depot_id)
        areas = dict(self.areas())
        return f"{depot.name} ({areas.get(depot.area_id, depot.area_id)})"

    def strategies(self) -> list[tuple[str, str]]:
        return [(key, _strategy_label(entry)) for key, entry in CATALOG.items()]

    def create_depot(self, area_id: str, name: str, *, strategy_key: str, valid_from: date,
                     display_currency: str = "EUR") -> str:
        """A new depot with a deliberately chosen strategy (M-19); the strategy currency comes from the catalog."""
        entry = CATALOG.get(strategy_key)
        if entry is None:
            raise ServiceError(f"Unbekannte Strategie: {strategy_key}")
        try:
            depot_id = _unique(_slug(name, "depot"), {d.depot_id for d in self.repository.depots()})
            self.repository.create_depot(Depot(depot_id, area_id, name, entry.strategy_currency, display_currency))
            self.repository.assign_strategy(StrategyAssignment(depot_id, entry.strategy_id, entry.version,
                                                               valid_from), expected_no=None)
        except (AssistantInputError, NotFoundError, ConcurrentUpdateError) as error:
            raise _service_error(error) from None
        return depot_id

    def rename_depot(self, depot_id: str, name: str):
        try:
            self.repository.rename_depot(depot_id, name)
        except (AssistantInputError, NotFoundError) as error:
            raise _service_error(error) from None

    # -- holdings (M-13, M-14, M-15) ---------------------------------------
    def holdings_view(self, depot_id: str) -> HoldingsView:
        depot = self.repository.depot(depot_id)
        revision = self.repository.latest_revision(depot_id)
        if revision is None:
            return HoldingsView(False, [], None, None, False, [], [], [],
                                "Bestand unbekannt – noch nicht erfasst. Ein unbekannter Bestand ist kein leeres "
                                "Depot und wird nicht ausgewertet.", "–", "", self.data_state(), [], "")
        content = revision.content
        valuation = value_depot(content, self.port, strategy_currency=depot.strategy_currency,
                                display_currency=depot.display_currency)
        view = display_view(valuation, depot.display_currency)
        lines = []
        for line, value in zip(valuation.lines, view.values):
            lines.append({
                "Art": "Position" if line.kind == "position" else "Cash",
                "Titel/Währung": line.key,
                "Menge/Betrag": quantity_text(line.amount),
                "Handelswährung": line.currency or "–",
                "Kurs": "–" if line.price is None else number_text(line.price, 4),
                "Kursstichtag": "–" if line.price_session is None else line.price_session.isoformat(),
                f"Wert ({view.currency})": money_text(value, view.currency),
                "Hinweis": line.note,
            })
        hints, problem = self.universe_check([p.symbol for p in content.positions])
        total = ("unvollständig – kein Gesamtwert" if view.total is None and valuation.lines
                 else money_text(view.total, view.currency))
        return HoldingsView(
            True,
            [("Revision", str(revision.revision_no)), ("Bestandsstichtag t_b", content.as_of.isoformat()),
             ("Status", HOLDINGS_STATUS_TEXT[content.status]), ("Herkunft", ORIGIN_TEXT.get(revision.origin,
                                                                                           revision.origin)),
             ("Korrekturgrund", revision.correction_reason or "–"), ("Erfasst am", revision.created_at)],
            revision.revision_no, content.as_of, content.status == "explicit_empty",
            [{"Symbol": p.raw_symbol or p.symbol, "Menge": input_number(p.quantity),
              "Abrechnungswährung": p.settlement_currency or ""} for p in content.positions],
            [{"Betrag": input_number(m.amount), "Währung": m.currency} for m in content.cash],
            lines, valuation.summary, total, view.note,
            [("Bewertungsstichtag v", valuation.valuation_date.isoformat() if valuation.valuation_date else "–"),
             ("Quelle", valuation.source or "–"),
             ("Abgerufen", valuation.observed_at.isoformat() if valuation.observed_at else "–")],
            hints, problem,
        )

    def revision_history(self, depot_id: str) -> list[dict]:
        return [{"Revision": r.revision_no, "t_b": r.content.as_of.isoformat(),
                 "Status": HOLDINGS_STATUS_TEXT[r.content.status], "Herkunft": ORIGIN_TEXT.get(r.origin, r.origin),
                 "Positionen": len(r.content.positions), "Korrekturgrund": r.correction_reason or "–",
                 "Erfasst am": r.created_at}
                for r in reversed(self.repository.revision_history(depot_id))]

    @staticmethod
    def _content(as_of: date, explicit_empty: bool, positions, cash) -> HoldingsContent:
        parsed = []
        for row in _rows(positions):
            symbol = _cell(row.get("Symbol"))
            quantity = _decimal_input(row.get("Menge"), f"Menge {symbol}".strip())
            settlement = _cell(row.get("Abrechnungswährung")).upper() or None
            if not symbol and not quantity:
                continue
            parsed.append(Position.from_input(symbol, quantity, settlement))
        money = []
        for row in _rows(cash):
            amount = _decimal_input(row.get("Betrag"), "Betrag")
            code = _cell(row.get("Währung")).upper()
            if not amount and not code:
                continue
            money.append(Money(amount, code))
        return HoldingsContent(as_of, "explicit_empty" if explicit_empty else "listed", tuple(parsed), tuple(money))

    def save_holdings(self, depot_id: str, *, as_of: date, explicit_empty: bool, positions, cash,
                      correction_reason: str, expected_predecessor: int | None) -> tuple[str, list[str]]:
        """A new manual revision (M-13/M-14). An identical state is a no-op; nothing else changes."""
        try:
            content = self._content(as_of, explicit_empty, positions, cash)
            revision, created = self.repository.append_revision(
                depot_id, content, origin="manual", expected_predecessor=expected_predecessor,
                correction_reason=correction_reason.strip() or None)
        except (AssistantInputError, NotFoundError, ConcurrentUpdateError) as error:
            raise _service_error(error) from None
        hints, problem = self.universe_check([p.symbol for p in content.positions])
        text = (f"Revision {revision.revision_no} gespeichert." if created
                else f"Unverändert – Revision {revision.revision_no} bleibt aktuell.")
        return text, hints + ([problem] if problem else [])

    def preview_import(self, depot_id: str, data: bytes) -> ImportPreview:
        """Check a CSV before anything is stored (M-15)."""
        depot = self.repository.depot(depot_id)
        current = self.repository.latest_revision(depot_id)
        expected = None if current is None else current.revision_no
        try:
            content = parse_holdings(data, strategy_currency=depot.strategy_currency)
        except AssistantInputError as error:
            return ImportPreview(False, input_error_text(error), expected_predecessor=expected, depot_id=depot_id)
        rows = ([{"Art": "Position", "Symbol (Eingabe)": p.raw_symbol, "Gespeichert als": p.symbol,
                  "Menge/Betrag": quantity_text(p.quantity), "Währung": p.settlement_currency or "–"}
                 for p in content.positions]
                + [{"Art": "Cash", "Symbol (Eingabe)": "", "Gespeichert als": "",
                    "Menge/Betrag": quantity_text(m.amount), "Währung": m.currency} for m in content.cash])
        hints, problem = self.universe_check([p.symbol for p in content.positions])
        unchanged = current is not None and current.content_sha256 == content.content_hash()
        return ImportPreview(True, "", content.as_of.isoformat(), HOLDINGS_STATUS_TEXT[content.status], rows,
                             hints + ([problem] if problem else []), unchanged, expected, bytes(data), depot_id)

    def apply_import(self, depot_id: str, preview: ImportPreview, *, expected_predecessor=_PREVIEW) -> str:
        """Store the previewed file as a new replacing revision; a repeat is a no-op (no duplication).

        ``expected_predecessor`` is the revision the user saw with the preview
        (default: the one the preview was made on); a newer revision meanwhile
        refuses the import instead of overwriting it unseen (M-15).
        """
        if not preview.ok:
            raise ServiceError("Die Datei ist fehlerhaft und wurde nicht übernommen.")
        if preview.depot_id != depot_id:
            raise ServiceError("Die Vorschau gehört zu einem anderen Depot und wurde nicht übernommen.")
        if expected_predecessor is _PREVIEW:
            expected_predecessor = preview.expected_predecessor
        depot = self.repository.depot(depot_id)
        try:
            content = parse_holdings(preview.data, strategy_currency=depot.strategy_currency)
            revision, created = self.repository.append_revision(
                depot_id, content, origin="import", expected_predecessor=expected_predecessor)
        except (AssistantInputError, NotFoundError, ConcurrentUpdateError) as error:
            raise _service_error(error) from None
        return (f"Import als Revision {revision.revision_no} gespeichert." if created
                else f"Unverändert – Revision {revision.revision_no} bleibt aktuell (keine Verdopplung).")

    def export_csv(self, depot_id: str) -> tuple[str, str] | None:
        depot = self.repository.depot(depot_id)
        revision = self.repository.latest_revision(depot_id)
        if revision is None:
            return None
        name = f"{depot.depot_id}-bestand-{revision.content.as_of.isoformat()}.csv"
        return name, format_holdings(revision.content, strategy_currency=depot.strategy_currency)

    # -- settings ------------------------------------------------------------
    def settings_view(self, depot_id: str) -> dict:
        version, settings = self.repository.settings(depot_id)
        depot = self.repository.depot(depot_id)
        return {"version": version, "fee_bps": input_number(settings.fee_bps),
                "slippage_bps": input_number(settings.slippage_bps),
                "tolerance_pp": input_number(settings.tolerance_pp), "cost_mode": settings.cost_mode,
                "display_currency": depot.display_currency, "strategy_currency": depot.strategy_currency,
                "cost_modes": {mode: COST_MODE_TEXT[mode] for mode in COST_MODES}}

    def update_settings(self, depot_id: str, *, fee_bps: str, slippage_bps: str, tolerance_pp: str,
                        cost_mode: str, expected_version: int) -> str:
        """A new settings version; denomination and timing stay as they are (S-11: no silent change)."""
        _, current = self.repository.settings(depot_id)
        try:
            settings = DepotSettings(_decimal_input(fee_bps, "Gebühr"), _decimal_input(slippage_bps, "Slippage"),
                                     _decimal_input(tolerance_pp, "Handelstoleranz"), cost_mode, current.quantity_decimals,
                                     current.interval, current.rebalance_date, current.entry)
            version = self.repository.update_settings(depot_id, settings, expected_version=expected_version)
        except (AssistantInputError, NotFoundError, ConcurrentUpdateError) as error:
            raise _service_error(error) from None
        if version == expected_version:
            return "Unverändert."
        return (f"Einstellungen als Version {version} gespeichert – vorhandene Vorschläge gelten als nicht "
                "mehr aktuell; Maßnahmen neu berechnen.")

    def set_display_currency(self, depot_id: str, code: str) -> str:
        if code not in DISPLAY_CURRENCIES:
            raise ServiceError(f"Nicht unterstützte Anzeigewährung: {code}")
        try:
            self.repository.set_display_currency(depot_id, code)
        except (AssistantInputError, NotFoundError) as error:
            raise _service_error(error) from None
        return f"Anzeigewährung {code} – reine Darstellung, Strategiewerte bleiben unverändert."

    # -- strategy (M-16, M-17, M-19) -----------------------------------------
    def strategy_view(self, strategy_key: str) -> dict:
        entry = CATALOG[strategy_key]
        evidence = entry.evidence
        years = []
        for item in evidence.years:
            years.append({
                "Jahr": item.year,
                "Zeitraum": f"{item.signal_start.isoformat()} – {item.end.isoformat()}",
                "Status": item.status,
                "Rendite netto": percent_text(item.net_return),
                "SPY im Fenster": percent_text(item.spy_window_return),
                "Max. Drawdown": percent_text(item.max_drawdown),
                "Max. Drawdown SPY": percent_text(item.spy_max_drawdown),
                "Volatilität SPY": percent_text(item.spy_volatility),
                "PROCEED/HOLD/SELL": item.proceed_hold_sell or "–",
                "Turnover (D4)": number_text(item.d4_turnover, 4),
                "Kosten (USD)": number_text(item.costs_usd),
                "Hinweis": item.note,
            })
        return {
            "title": _strategy_label(entry),
            "qualification": entry.qualification,
            "approval": entry.approval,
            "description": entry.description,
            "facts": [("Kennung", entry.strategy_id), ("Version", entry.version),
                      ("Strategiewährung", entry.strategy_currency),
                      ("Intervall", "monatlich – Signal am letzten Handelstag, Ausführung am ersten Handelstag "
                                    "des Folgemonats"),
                      ("Qualifikation", entry.qualification), ("Freigabe", entry.approval)],
            "evidence": [("Quelle", evidence.source), ("Benchmark", evidence.benchmark),
                         ("Startkapital", money_text(evidence.start_capital_usd, "USD")),
                         ("Kostenannahmen der Studie", f"Gebühr {number_text(evidence.fee_bps, 0)} bp, Slippage "
                                                       f"{number_text(evidence.slippage_bps, 0)} bp – unabhängig "
                                                       "von Ihren Depotkosten"),
                         ("Verbindlich verwendbar", "nein" if not evidence.binding_eligible else "ja")],
            "years": years,
            "gaps": list(evidence.gaps),
            "notice": HISTORY_NOTICE,
        }

    def assignment_view(self, depot_id: str) -> dict:
        assignments = self.repository.strategy_assignments(depot_id)
        effective_no, _ = effective_assignment(assignments, self.today())
        rows = []
        for number, assignment in reversed(assignments):
            entry = CATALOG.get(assignment.strategy_id)
            label = (_strategy_label(entry) if entry and entry.version == assignment.strategy_version
                     else f"{assignment.strategy_id} {assignment.strategy_version} (nicht im Katalog)")
            state = ("wirksam" if number == effective_no
                     else "wartet bis Gültigkeitsdatum" if assignment.valid_from > self.today() else "abgelöst")
            rows.append({"Nr.": number, "Strategie": label, "gültig ab": assignment.valid_from.isoformat(),
                         "Zustand": state})
        current = next((a for n, a in assignments if n == effective_no), None)
        return {"rows": rows, "latest_no": assignments[-1][0] if assignments else None,
                "current_key": current.strategy_id if current else None, "notice": STRATEGY_CHANGE_NOTICE}

    def assign_strategy(self, depot_id: str, strategy_key: str, valid_from: date, *, confirmed: bool,
                        expected_no: int | None) -> tuple[str, list[str]]:
        """A deliberate, dated assignment; a change needs the confirmed M-19 notice. Never automatic."""
        entry = CATALOG.get(strategy_key)
        if entry is None:
            raise ServiceError(f"Unbekannte Strategie: {strategy_key}")
        if expected_no is not None and not confirmed:
            raise ServiceError("Bitte den Hinweis zum Strategiewechsel ausdrücklich bestätigen.")
        depot = self.repository.depot(depot_id)
        if depot.strategy_currency != entry.strategy_currency:
            raise ServiceError("Die Strategiewährung des Depots passt nicht zur gewählten Strategie.")
        try:
            number = self.repository.assign_strategy(
                StrategyAssignment(depot_id, entry.strategy_id, entry.version, valid_from), expected_no=expected_no)
        except (AssistantInputError, NotFoundError, ConcurrentUpdateError) as error:
            raise _service_error(error) from None
        revision = self.repository.latest_revision(depot_id)
        hints, problem = self.universe_check([] if revision is None else [p.symbol for p in revision.content.positions])
        return (f"Zuordnung {number}: {_strategy_label(entry)} gültig ab {valid_from.isoformat()}.",
                hints + ([problem] if problem else []))

    # -- evaluations (M-09, M-11, M-12, M-23) ----------------------------------
    def _run(self, depot_id: str, **kwargs) -> tuple[int, str]:
        before = self.repository.evaluations(depot_id)
        last = before[-1].evaluation_no if before else 0
        try:
            stored = run_evaluation(self.repository, depot_id, self.port, **kwargs)
        except (AssistantInputError, NotFoundError, ConcurrentUpdateError) as error:
            raise _service_error(error) from None
        prefix = (f"Auswertung {stored.evaluation_no} gespeichert" if stored.evaluation_no > last
                  else f"Unverändert – Auswertung {stored.evaluation_no} gilt weiter")
        return stored.evaluation_no, f"{prefix}: {stored.record['summary']}"

    def evaluate(self, depot_id: str) -> tuple[int, str]:
        """A regular evaluation of the current state; the holdings are never changed (M-02)."""
        return self._run(depot_id)

    def simulate(self, depot_id: str, valuation_date: date, reason: str = "") -> tuple[int, str]:
        """A back calculation at a chosen valuation date – always a simulation, never a proposal (MR5-03)."""
        return self._run(depot_id, valuation_date=valuation_date, simulation_reason=reason.strip() or None)

    def overview_notice(self, depot_id: str) -> tuple[str, bool]:
        overview = depot_overview(self.repository, depot_id, observed_at=self.observed_at)
        current = overview.validity is not None and overview.validity.current
        if overview.latest is None and overview.last_successful is None:
            return "Noch keine reguläre Auswertung.", False
        if current:
            return (f"Aktuelle Auswertung {overview.last_successful.evaluation_no}: "
                    f"{overview.last_successful.record['summary']}"), True
        return overview.notice, False

    def evaluation_items(self, depot_id: str, *, kinds=("proposal", "simulation")) -> list[EvaluationItem]:
        items = []
        for stored in reversed(self.repository.evaluations(depot_id)):
            if stored.kind not in kinds:
                continue
            validity = assess(self.repository, stored, observed_at=self.observed_at)
            valuation = stored.record["valuation"] or {}
            kind = "Simulation" if stored.kind == "simulation" else "Auswertung"
            items.append(EvaluationItem(stored.evaluation_no,
                                        f"{stored.evaluation_no} · {kind} · v {valuation.get('valuation_date', '–')} · "
                                        f"{stored.record['status_text']} · {validity.text}", stored.kind))
        return items

    def _record_display(self, record, depot: Depot) -> Display:
        valuation = record["valuation"]
        display_currency = depot.display_currency
        strategy = (valuation or {}).get("strategy_currency") or depot.strategy_currency
        if display_currency == strategy or not valuation or not valuation.get("valuation_date"):
            return Display(strategy, strategy, None, "")
        v = date.fromisoformat(valuation["valuation_date"])
        probe = value_depot(HoldingsContent(v, "explicit_empty"), self.port, strategy_currency=strategy,
                            display_currency=display_currency, valuation_date=v)
        if probe.status == "unavailable":
            return Display(strategy, strategy, None, f"Anzeige in {strategy}: FX-Kurs zum {v.isoformat()} nicht "
                                                     f"abrufbar ({probe.code})")
        if probe.valuation_date != v:
            return Display(strategy, strategy, None, f"Anzeige in {strategy}: FX-Kurs nicht zum Stichtag {v.isoformat()}")
        if probe.source != valuation["source"]:
            return Display(strategy, strategy, None, f"Anzeige in {strategy}: FX-Kurs aus fremder Quelle")
        view = display_view(probe, display_currency)
        return Display(view.currency, strategy, view.rate, view.note)

    def evaluation_view(self, depot_id: str, evaluation_no: int) -> EvaluationView:
        depot = self.repository.depot(depot_id)
        stored = self.repository.evaluation(depot_id, evaluation_no)
        record = stored.record
        validity = assess(self.repository, stored, observed_at=self.observed_at)
        display = self._record_display(record, depot)
        strategy_currency = display.strategy_currency
        valuation = record["valuation"] or {}
        dates = record["dates"] or {}
        frozen = record["frozen_target"]

        measures = []
        for item in record["measures"]:
            reasons = "; ".join(f"{r['text']} [{r['source']}]" for r in item["reasons"]) or "kein belegter Grund"
            cells = {
                "Titel": item["symbol"], "Sektor": item["sector"] or "–", "Maßnahme": item["action"],
                "Ist-Gewicht": percent_text(item["current_weight"]),
                "Soll-Gewicht": percent_text(item["target_weight"]),
                "Differenz": percent_text(item["weight_difference"]),
                "Ist-Wert": display.money(item["current_value"]),
                "Gegenwert": display.money(item["trade_value"]),
                f"Gründe (Beträge in {strategy_currency})": reasons,
            }
            measures.append(MeasureRow(item["symbol"], item["action"], item["current_weight"],
                                       item["target_weight"], item["weight_difference"], item["trade_value"], cells))
        chart = [{"Titel": item["symbol"], "Ist (%)": round(item["current_weight"] * 100, 4),
                  "Soll (%)": round(item["target_weight"] * 100, 4)} for item in record["measures"]]

        capital = []
        if record["capital"]:
            c = record["capital"]
            capital = [("Strategisch verwaltetes Kapital (Strategie-NAV)", display.money(c["strategic_capital"])),
                       ("Übriges Vermögen (Fremdtitel)", display.money(c["other_assets"])
                        + ("" if c["other_assets_complete"] else " – unvollständig bewertet")),
                       ("Gesamtdepotwert", display.money(c["depot_total"]) if c["depot_total"] is not None
                        else "unvollständig – kein Gesamtwert")]

        costs = []
        mode = record["cost_mode"]
        if record["costs"]:
            k = record["costs"]
            costs = [("Kostenmodus", COST_MODE_TEXT.get(k["mode"], k["mode"])),
                     ("Rechenweg", k["path"]),
                     ("Gebühr / Slippage", f"{number_text(k['fee_bps'])} bp / {number_text(k['slippage_bps'])} bp"),
                     ("Turnover (halbe L1-Distanz inkl. Cash)", number_text(k["turnover"], 4)),
                     ("Gebühren", display.money(k["fees"])), ("Slippage", display.money(k["slippage"])),
                     ("Kosten gesamt", display.money(k["total"])),
                     ("NAV vor Kosten", display.money(k["gross_nav"])),
                     ("NAV nach Kosten" if k["mode"] == "included" else "NAV (Kosten nicht abgezogen)",
                      display.money(k["net_nav"])),
                     ("Cash nach Maßnahmen" + ("" if k["mode"] == "included" else " (vor Kosten)"),
                      display.money(k["cash_after"]))]
            if k["mode"] == "display_only":
                costs.append(("Zusätzlicher Kapitalbedarf", display.money(k["additional_capital"])))
        elif mode:
            costs = [("Kostenmodus", COST_MODE_TEXT.get(mode, mode)),
                     ("Kosten", "keine Kostenprojektion (keine Umschichtung)")]

        lines = []
        for line in valuation.get("lines", []):
            lines.append({"Art": "Position" if line["kind"] == "position" else "Cash", "Titel/Währung": line["key"],
                          "Menge/Betrag": quantity_text(line["amount"]), "Handelswährung": line["currency"] or "–",
                          "Kurs": number_text(line["price"], 4) if line["price"] is not None else "–",
                          "Kursstichtag": line["price_session"] or "–",
                          f"Wert ({display.currency})": display.money(line["value"]), "Hinweis": line["note"]})

        settings = record["settings"]["values"]
        holdings = record["holdings"]
        events = self.repository.proposal_events(depot_id, evaluation_no) if stored.kind == "proposal" else []
        editing = editing_status(self.repository, depot_id, evaluation_no)
        return EvaluationView(
            evaluation_no=evaluation_no, kind=stored.kind, kind_label=record["kind_label"],
            simulation_reason=record["simulation_reason"], status=record["status"],
            status_text=record["status_text"], summary=record["summary"], detail=record["detail"],
            validity=validity.text,
            validity_reasons=[REASON_TEXT[code] for code in validity.reasons]
            + ([] if validity.invalidation is None else [f"Grund: {validity.invalidation.reason}"]),
            current=validity.current, editing=None if editing is None else EDITING_TEXT[editing],
            editing_status=editing, expected_event_no=events[-1].event_no if events else 0,
            editing_history=[{"Nr.": e.event_no, "Status": EDITING_TEXT[e.status], "Notiz": e.note or "",
                              "Zeitpunkt": e.created_at} for e in events],
            strategy=(f"{record['strategy']['strategy_id']} Version {record['strategy']['version']}"
                      if record["strategy"]["strategy_id"] else "–"),
            qualification=record["strategy"]["qualification"] or "–",
            dates=[("Signalstichtag s", dates.get("signal_day", "–")),
                   ("Regulärer Ausführungstermin e", dates.get("execution_day", "–")),
                   ("Bewertungsstichtag v", valuation.get("valuation_date") or "–"),
                   ("Eingefrorener Bewertungsstichtag v₀", frozen["v0"] if frozen else "–"),
                   ("Nächster regulärer Termin n", dates.get("next_execution_day", "–")),
                   ("Letzte vollständige Sitzung", dates.get("last_complete_session", "–")),
                   ("Bestandsstichtag t_b", holdings["content"]["as_of"] if holdings else "–")],
            provenance=[("Quelle", valuation.get("source") or "–"),
                        ("Abgerufen", valuation.get("observed_at") or "–"),
                        ("Bewertung", valuation.get("summary") or "–"),
                        ("Universum", frozen["universe_provenance"] if frozen else "–"),
                        ("Sektorstand", frozen["sector_provenance"] if frozen else "–"),
                        ("Codeversion", record["code_version"]["source_sha256"][:16]),
                        ("Gespeichert am", stored.created_at)],
            display=display, capital=capital, measures=measures, chart=chart,
            limits=[{"Bezug": SCOPE_TEXT.get(c["scope"], c["scope"]), "Grenze": LIMIT_TEXT.get(c["name"], c["name"]),
                     "Grenzwert": f"{c['limit']} {strategy_currency}" if c["name"] == "cash" else c["limit"],
                     "Wert": f"{c['value']} {strategy_currency}" if c["name"] == "cash" else c["value"],
                     "Prüfstatus": "eingehalten" if c["passed"] else "verletzt",
                     "Betroffen": ", ".join(c["positions"]) or "–"} for c in record["limits"]],
            costs=costs, cost_mode=COST_MODE_TEXT.get(mode, mode or "–"),
            foreign=[{"Titel": f["symbol"], "Wert": display.money(f["value"]) if f["value"] is not None
                      else "nicht bewertbar", "Einordnung": f["reason"]} for f in record["foreign"]],
            conventions=[{"Konvention": c["text"], "Einstufung": c["qualification"]} for c in record["conventions"]],
            notes=list(record["notes"]),
            valuation_lines=lines,
            settings=[("Einstellungsversion", str(record["settings"]["version_no"])),
                      ("Gebühr", f"{settings['fee_bps']} bp"), ("Slippage", f"{settings['slippage_bps']} bp"),
                      ("Handelstoleranz", f"{settings['tolerance_pp']} pp"),
                      ("Kostenmodus", COST_MODE_TEXT.get(settings["cost_mode"], settings["cost_mode"])),
                      ("Strategiewährung", strategy_currency)],
            holdings=[] if not holdings else [
                ("Revision", str(holdings["revision_no"])), ("Herkunft", ORIGIN_TEXT.get(holdings["origin"],
                                                                                       holdings["origin"])),
                ("Status", HOLDINGS_STATUS_TEXT[holdings["content"]["status"]]),
                ("Positionen", ", ".join(f"{p['symbol']} {quantity_text(p['quantity'])}"
                                         for p in holdings["content"]["positions"]) or "–"),
                ("Cash", ", ".join(f"{quantity_text(m['amount'])} {m['currency']}"
                                   for m in holdings["content"]["cash"]) or "–")],
            frozen=[] if not frozen else [
                ("Regimeentscheidung", frozen["action"]), ("Regimegrund", frozen["regime_reason"]),
                ("Ziel eingefroren bei v₀", frozen["v0"]),
                ("Nur informativ (nicht eingefroren)", "ja" if frozen["provisional"] else "nein")],
            created_at=stored.created_at,
        )

    def set_editing(self, depot_id: str, evaluation_no: int, status: str, *, note: str = "",
                    expected_event_no: int) -> str:
        """Log the editing status (M-12): validity and the holdings stay unchanged (F1(c))."""
        try:
            record_editing(self.repository, depot_id, evaluation_no, status, expected_event_no=expected_event_no,
                           note=note or None)
        except (AssistantInputError, NotFoundError, ConcurrentUpdateError) as error:
            raise _service_error(error) from None
        return (f"Bearbeitungsstatus „{EDITING_TEXT[status]}“ vermerkt. Der Bestand bleibt unverändert – "
                "bitte tatsächliche Umsetzungen unter „Mein Portfolio“ erfassen.")


def filter_measures(rows: list[MeasureRow], actions, sort: str) -> list[dict]:
    """N-01: filter by measure and sort; the values themselves come from the record."""
    chosen = [row for row in rows if not actions or row.action in actions]
    if sort == SORT_OPTIONS[1]:
        chosen.sort(key=lambda row: (ACTIONS.index(row.action) if row.action in ACTIONS else len(ACTIONS),
                                     row.symbol))
    elif sort == SORT_OPTIONS[2]:
        chosen.sort(key=lambda row: (-abs(row.difference), row.symbol))
    elif sort == SORT_OPTIONS[3]:
        chosen.sort(key=lambda row: (-abs(row.trade_value), row.symbol))
    else:
        chosen.sort(key=lambda row: row.symbol)
    return [row.cells for row in chosen]


__all__ = [
    "ACTIONS", "BIND_ADDRESS", "COST_MODE_TEXT", "DATA_DIR_ENV", "DATA_SOURCE_LABEL", "DISPLAY_CURRENCIES",
    "EDITING_TEXT", "HISTORY_NOTICE", "NUMBER_HINT", "PROTOTYPE_NOTICE", "SCENARIOS", "SORT_OPTIONS",
    "STRATEGY_CHANGE_NOTICE", "VIEW_LABELS", "Display", "EvaluationView", "HoldingsView", "ImportPreview", "ServiceError", "Session",
    "data_root", "filter_measures", "prepare_demo", "reset_demo", "runtime_problem",
]
