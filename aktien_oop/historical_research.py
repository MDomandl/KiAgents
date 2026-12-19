"""Pinned V1 inputs for exploratory USD model accounting, never actual executions."""

from dataclasses import dataclass
from datetime import date, datetime
from hashlib import sha256
import json
from math import isnan
from pathlib import Path
from types import MappingProxyType
from typing import Mapping

from .config import normalize_ticker
from .market_data_validation import DataQualityError, TRADING_VENUE, daily_bar_available_at, quality_issue
from .portfolio_accounting import PortfolioState
from .price_datastore import RESEARCH_PURPOSE, STRATEGY_ROLE, _local_directory, _verified_file, load_price_package


HISTORICAL_PRICE_BASIS = "historical_adjusted_close_usd_per_model_unit"
HISTORICAL_QUANTITY_BASIS = "dataset_model_unit"
SP500_PILOT_ID = "sha256:4c4a9090b3e25eb457eafa65e7b45886a12371ac167f0d7304f8d303438ed180"


@dataclass(frozen=True)
class EventRoles:
    """Counts of source rows by reviewed role, not separate model bookings."""

    signal: date
    adjusted_distributions: int
    metadata_and_relations: int
    acquirer_only: int
    child_only: int
    unresolved_parent_rows: int
    excluded_spinoff_parents: tuple[str, ...]


@dataclass(frozen=True)
class AdjustmentReview:
    """External assessment of ALL strategy names and SPY, including warmup."""

    dataset_id: str
    start: date
    end: date
    evidence: str
    currency: str
    coverage: str
    event_kinds: tuple[str, ...]
    treatment: str
    roles: EventRoles | None = None


# Exact external attestation reproduced by tools.check_complex_actions.
# A different snapshot or signal needs a new review, never a generic event waiver.
SP500_REVIEW = AdjustmentReview(
    SP500_PILOT_ID, date(2018, 8, 1), date(2020, 11, 2),
    "M2.18h.2 SHA256SUMS sha256:e0722134567a4ae5b1bafd8a0959c35fce87aa1fdc8ef66ace6577405974ad11",
    "USD", "complete", ("dividend", "split"), "included_in_adjusted_close_only",
    EventRoles(date(2020, 10, 30), 3637, 267, 244, 9, 42,
               ("DD", "FMC", "FTV", "GE", "HON", "HSIC", "HWM", "OXY", "RTX", "TT", "VFC")),
)


@dataclass(frozen=True)
class HistoryStartReview:
    """External first-price evidence for late starters only, never inferred from blanks."""

    dataset_id: str
    evidence: str
    first_prices: Mapping[str, date]

    def __post_init__(self):
        if isinstance(self.first_prices, Mapping):
            object.__setattr__(self, "first_prices", MappingProxyType(dict(self.first_prices)))


@dataclass(frozen=True)
class HistoricalDataset:
    package_dir: Path
    dataset_id: str
    review: AdjustmentReview | None
    purpose: str = RESEARCH_PURPOSE
    binding_eligible: bool = False
    history_starts: HistoryStartReview | None = None


@dataclass(frozen=True)
class HistoricalState:
    dataset_id: str
    model: PortfolioState
    price_basis: str = HISTORICAL_PRICE_BASIS
    quantity_basis: str = HISTORICAL_QUANTITY_BASIS

    def __post_init__(self):
        if type(self.model) is not PortfolioState:
            raise DataQualityError([quality_issue("INVALID_RESEARCH_MODEL_STATE", None, "strategy_research",
                                                  field="start_state")])


SEQUENCE_ID = "sha256:0d54f7bbd628a2dc5166b822651907fec2b3861ad6c12bc943b9bd59477a0d04"
SEQUENCE_HASH = "abb7cb2910857513cd5026256ad6d96c2feae75ce321b593ee78a770bf412c62"
SEQUENCE_REVIEW = AdjustmentReview(
    SEQUENCE_ID, date(2018, 8, 1), date(2021, 1, 4), f"M2.18i.1 sequence.json sha256:{SEQUENCE_HASH}",
    "USD", "complete", ("dividend", "split"), "included_in_adjusted_close_only",
)
SEQUENCE_DATES = ((date(2020, 10, 30), date(2020, 11, 2)),
                  (date(2020, 11, 30), date(2020, 12, 1)),
                  (date(2020, 12, 31), date(2021, 1, 4)))
SEQUENCE_SOURCE_MARKER = "union only; evidence sha256:"


def is_sequence_package(package):
    """The shared price pool has no static universe: identify it by pin or by its source marker."""
    return package.dataset_id == SEQUENCE_ID or SEQUENCE_SOURCE_MARKER in package.source


@dataclass(frozen=True)
class SessionUniverse:
    members: frozenset[str]
    unresolved: frozenset[str]
    signal_proof: tuple[str, str, int] | None

    def check_positions(self, day, required):
        for invalid, code in ((required - self.members, "RESEARCH_MEMBERSHIP_EXIT"),
                              (required & self.unresolved, "UNRESOLVED_HELD_RESEARCH_EVENT")):
            if invalid:
                raise DataQualityError([quality_issue(code, day, "strategy_research", ticker=min(invalid))])


def _sequence_evidence(path):
    with _local_directory(path) as directory:
        return json.loads(_verified_file(directory, "sequence.json", {"sequence.json": SEQUENCE_HASH}))


def _sequence_starts(evidence):
    return HistoryStartReview(SEQUENCE_ID, SEQUENCE_REVIEW.evidence,
                              {t: date.fromisoformat(d) for t, d in evidence["late"].items()})


def sequence_dataset(path):
    """Fixed three-signal V1 union. Read the bound proof again on every preparation."""
    return HistoricalDataset(path, SEQUENCE_ID, SEQUENCE_REVIEW,
                             history_starts=_sequence_starts(_sequence_evidence(path)))


def _session_universe(day, union, evidence):
    # The verified October anchor contains every series except the December entrant.
    members = set(union) - {"TSLA"}
    for effective, action, ticker in evidence["changes"]:
        if "2020-10-30" < effective <= day.isoformat():
            (members.add if action == "added" else members.remove)(ticker)
    unresolved = frozenset(t for t, effective in evidence["spins"] if effective <= day.isoformat())
    proof = evidence["signals"].get(day.isoformat())
    if proof:
        encoded = (json.dumps(sorted(members), indent=2) + "\n").encode()
        if sha256(encoded).hexdigest() != proof[0]:
            raise DataQualityError([quality_issue("RESEARCH_MEMBERSHIP_MISMATCH", day, "strategy_research")])
    return SessionUniverse(frozenset(members), unresolved, tuple(proof) if proof else None)


@dataclass(frozen=True)
class _HistoricalClose:
    session: date
    available_at: datetime
    prices: Mapping[str, float]
    currency: str = "USD"
    universe: SessionUniverse | None = None


def read_strategy_history(package, review, first, end, observed_at):
    """Price-only qualification. Does not release the universe or corporate actions."""
    starts = {}
    if review is not None:
        if (not isinstance(review, HistoryStartReview) or review.dataset_id != package.dataset_id
                or not isinstance(review.evidence, str) or not review.evidence.strip()
                or not isinstance(review.first_prices, Mapping) or not review.first_prices):
            raise DataQualityError([quality_issue("INVALID_RESEARCH_HISTORY_START", first,
                                                  "strategy_research", field="history_starts")])
        starts = review.first_prices
    return package._read_prices(role=STRATEGY_ROLE, price_basis="adjusted_close", tickers=package.universe,
                                start=first, end=end, observed_at=observed_at, history_starts=starts).prices


def prepare_history(dataset, state, first, end, observed_at, sectors):
    """Load afresh by pin. V1 contains neither a currency field nor a corporate action ledger."""
    def fail(code, field):
        raise DataQualityError([quality_issue(code, first, "strategy_research", field=field)])

    if dataset.purpose != RESEARCH_PURPOSE or dataset.binding_eligible is not False:
        fail("RESEARCH_ONLY", "purpose/binding_eligible")
    if not isinstance(state, HistoricalState) or state.dataset_id != dataset.dataset_id:
        fail("RESEARCH_STATE_DATASET_MISMATCH", "start_state")
    if state.price_basis != HISTORICAL_PRICE_BASIS or state.quantity_basis != HISTORICAL_QUANTITY_BASIS:
        fail("INCONSISTENT_RESEARCH_START_BASIS", "start_state")
    review = dataset.review
    if (not isinstance(review, AdjustmentReview) or review.dataset_id != dataset.dataset_id
            or type(review.start) is not date or type(review.end) is not date
            or review.start > first or review.end < end or review.coverage != "complete"
            or not isinstance(review.evidence, str) or not review.evidence.strip()
            or type(review.event_kinds) is not tuple):
        fail("UNKNOWN_RESEARCH_EVENT_COVERAGE", "review")
    if review.currency != "USD":
        fail("INCONSISTENT_RESEARCH_PRICE_BASIS", "currency")
    if (review.treatment != "included_in_adjusted_close_only"
            or any(kind not in ("dividend", "split") for kind in review.event_kinds)):
        fail("UNSUPPORTED_RESEARCH_EVENT", "review")
    excluded = ()
    if dataset.dataset_id == SP500_PILOT_ID or review.roles is not None:
        if (type(review) is not AdjustmentReview or type(review.roles) is not EventRoles
                or review != SP500_REVIEW or first != review.start or end != review.end
                or state.model.as_of != review.roles.signal):
            fail("INVALID_RESEARCH_EVENT_ROLES", "review")
        excluded = review.roles.excluded_spinoff_parents
        if state.model.quantities.keys() & set(excluded):
            fail("UNRESOLVED_HELD_RESEARCH_EVENT", "quantities")
        if state.model.quantities or state.model.cash != 10000:
            fail("INVALID_RESEARCH_PILOT_CASH_START", "start_state")
        if (type(dataset.history_starts) is not HistoryStartReview
                or dataset.history_starts.evidence != review.evidence):
            fail("INVALID_RESEARCH_HISTORY_START", "history_starts")
    package = load_price_package(dataset.package_dir, expected_dataset_id=dataset.dataset_id)
    evidence = None
    if (dataset.dataset_id == SEQUENCE_ID or review.evidence == SEQUENCE_REVIEW.evidence
            or is_sequence_package(package)):
        if (dataset.dataset_id != SEQUENCE_ID or type(review) is not AdjustmentReview or review != SEQUENCE_REVIEW
                or first != review.start or end != review.end or state.model.as_of != SEQUENCE_DATES[0][0]
                or state.model.quantities or state.model.cash != 10000):
            fail("INVALID_RESEARCH_SEQUENCE", "review/start_state")
        evidence = _sequence_evidence(dataset.package_dir)
        if dataset.history_starts != _sequence_starts(evidence):
            fail("INVALID_RESEARCH_HISTORY_START", "history_starts")
    elif package.universe_as_of > state.model.as_of:
        fail("RESEARCH_FUTURE_UNIVERSE", "universe_as_of")
    if sectors is not None and (not isinstance(sectors, Mapping) or dict(sectors) != package.sectors):
        fail("RESEARCH_SECTOR_MISMATCH", "sectors")
    if any(name in {"SPY", "^GSPC", "CASH"} or name != normalize_ticker(name) for name in package.universe):
        fail("INVALID_RESEARCH_INSTRUMENT", "universe")

    def read(role, basis, tickers):
        window = package.read_prices(role=role, price_basis=basis, tickers=tickers,
                                     start=first, end=end, observed_at=observed_at)
        if window.calendar != TRADING_VENUE:
            fail("INVALID_RESEARCH_CALENDAR", role)
        return window.prices

    prices = read_strategy_history(package, dataset.history_starts, first, end, observed_at)
    prices["^GSPC"] = read("regime_close", "provider_close", ("^GSPC",))["^GSPC"]
    read("benchmark_close", "adjusted_close", ("SPY",))
    sessions = tuple(prices.index.date)
    if not sessions or sessions[0] != first or sessions[-1] != end:
        fail("INVALID_RESEARCH_WINDOW", "sessions")
    rows = {day: _HistoricalClose(day, daily_bar_available_at(day),
                                  {k: v for k, v in values.items() if not isnan(v)},
                                  universe=_session_universe(day, package.universe, evidence)
                                  if evidence and day >= state.model.as_of else None)
            for day, values in zip(sessions, prices.to_dict("records"), strict=True)}
    return package, sessions, rows, {name: name for name in prices.columns if name not in excluded}
