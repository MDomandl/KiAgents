"""Pinned V1 inputs for exploratory USD model accounting, never actual executions."""

from dataclasses import dataclass, replace
from datetime import date, datetime
from hashlib import sha256
import json
from math import isnan
from pathlib import Path
from types import MappingProxyType
from typing import Mapping

import pandas as pd

from .rebalance import rebalance_time, scheduled_signal_days
from .config import normalize_ticker
from .market_data_validation import DataQualityError, TRADING_VENUE, daily_bar_available_at, quality_issue, trading_calendar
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
    spin_proof_dir: Path | None = None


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
YEAR_ID = "sha256:94b32dad03bf2219cf6ba83a08605d5734bdea512f9064fd133e2000ecef6b11"
YEAR_HASH = "33fbb6ff6fc8279e1b7007853f409260932087cc09dc27493417edfb8f160ac8"
SPIN_HASH = "49a9b3fa175820da7086e8768f883a06e2bb514f62c00723291d03196c88c10e"
YEAR_REVIEW = AdjustmentReview(
    YEAR_ID, SEQUENCE_REVIEW.start, date(2021, 10, 29), f"M2.19b sequence.json sha256:{YEAR_HASH}",
    "USD", "complete", ("dividend", "split"), "included_in_adjusted_close_only",
)
SPIN_KIND = "spinoff"


def year_review(spins=False):
    """B/1 keeps dividends and splits only. B/2 adds exactly the spins released by the SPIN_HASH sidecar."""
    return replace(YEAR_REVIEW, event_kinds=YEAR_REVIEW.event_kinds + (SPIN_KIND,)) if spins else YEAR_REVIEW


YEAR_DATES = SEQUENCE_DATES + tuple(
    (date(2021, month, day), date(2021, month + 1, execution))
    for month, (day, execution) in enumerate(
        ((29, 1), (26, 1), (31, 1), (30, 3), (28, 1), (30, 1), (30, 2), (31, 1), (30, 1)), 1)
)
SEQUENCE_SOURCE_MARKER = "union only; evidence sha256:"


YEARS = (2015, 2017, 2020, 2022)


@dataclass(frozen=True)
class Window:
    warmup: date
    sessions: tuple[date, ...]
    schedule: tuple[tuple[date, date], ...]

    @property
    def first_session(self):
        calendar = trading_calendar(TRADING_VENUE, self.warmup, self.sessions[0], "study")
        return calendar.date_to_session(self.warmup, direction="next").date()


def study_window(year):
    """Fixed XNYS study calendar. Calendar selection alone never authorizes a dataset."""
    if type(year) is not int or year not in YEARS:
        raise ValueError("unplanned year")
    first, end = date(year - 1, 12, 1), date(year, 12, 31)
    calendar = trading_calendar(TRADING_VENUE, first, end, "research_metrics")
    signals = scheduled_signal_days(calendar, pd.Timestamp(first), pd.Timestamp(date(year, 11, 30)), "monthly")
    schedule = tuple((s.date(), rebalance_time(calendar, s).execution_date.date()) for s in signals)
    sessions = tuple(calendar.sessions_in_range(signals[0], end).date)
    if len(schedule) != 12 or schedule[-1][1] >= sessions[-1]:
        raise ValueError("incomplete calendar")
    return Window(date(year - 3, 10, 1), sessions, schedule)


@dataclass(frozen=True)
class StudyPin:
    year: int
    dataset_id: str
    sequence_hash: str
    spin_hash: str

    def review(self, window):
        return AdjustmentReview(
            self.dataset_id, window.first_session, window.sessions[-1],
            f"M2.19c/{self.year} sequence.json sha256:{self.sequence_hash}",
            "USD", "complete", ("dividend", "split", SPIN_KIND), "included_in_adjusted_close_only",
        )


# Only reviewed constants belong here (M2.19c.3). No pins supplied by callers or manifests.
# 2015 is deliberately absent: failed vendor factor checks (BLOCKED_DATA).
STUDY_PINS: tuple[StudyPin, ...] = (
    StudyPin(2017, "sha256:8a258dd95819c8aa473b203f0bde615a5c7eb886318bd04e43dcd1f6c30941cb",
             "b632a3dffcd0a000016c73284bd25874ca9f3439c803f09210e2ae49f638769a",
             "9bdbeeaa6977565a507375138afc51860799f55919b818939796a4666ca1845c"),
    StudyPin(2020, "sha256:7152d6e1319cd0613545d2805079681b6684d6fc2ec27d44233b7737d62752e4",
             "19ff91ad988e45a69a8cc302e5289c67622578efa0aa879bdd6541f49c78f7b1",
             "835b26ec88c2a9cf75e48d44e14a9b6612e3d2e9e12f192f73d5e0a5209f1774"),
    StudyPin(2022, "sha256:245c905a4f316b1ef024dc7d9782c1204eb4d7df0476e9239aeb24d17af4874d",
             "959dfd16f845638d7788f0fdca1a5ce7ee455364596512304725251b9963dbb8",
             "f613248200ed8f6e0a9c982bba46d1abd891dc5e9634daa3859090d9a00022f6"),
)
STUDY_CONTRACT = "M2.19c/B/2"


def _study_pins():
    if (len({pin.year for pin in STUDY_PINS}) != len(STUDY_PINS)
            or len({pin.dataset_id for pin in STUDY_PINS}) != len(STUDY_PINS)):
        raise ValueError("ambiguous study year or dataset ID")
    return STUDY_PINS


def study_pin(dataset_id):
    return next((pin for pin in _study_pins() if pin.dataset_id == dataset_id), None)


def is_sequence_package(package):
    """The shared price pool has no static universe: identify it by pin or by its source marker."""
    return (package.dataset_id in (SEQUENCE_ID, YEAR_ID) or study_pin(package.dataset_id) is not None
            or SEQUENCE_SOURCE_MARKER in package.source)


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


def _sequence_evidence(path, annual=False, pin=None):
    digest = pin.sequence_hash if pin else YEAR_HASH if annual else SEQUENCE_HASH
    with _local_directory(path) as directory:
        return json.loads(_verified_file(directory, "sequence.json", {"sequence.json": digest}))


def _sequence_starts(evidence, review):
    return HistoryStartReview(review.dataset_id, review.evidence,
                              {t: date.fromisoformat(d) for t, d in evidence["late"].items()})


def sequence_dataset(path, *, annual=False, spin_proof_dir=None, study_year=None):
    """Fixed V1 unions. Read the bound proof again on every preparation."""
    if study_year is not None:
        window = study_window(study_year)
        pins = [pin for pin in _study_pins() if pin.year == study_year]
        if annual or spin_proof_dir is not None or len(pins) != 1:
            raise ValueError("unapproved or ambiguous study")
        pin, = pins
        review = pin.review(window)
        evidence = _sequence_evidence(path, pin=pin)
        return HistoricalDataset(path, pin.dataset_id, review, spin_proof_dir=path,
                                 history_starts=_sequence_starts(evidence, review))
    if spin_proof_dir is not None and not annual:
        raise ValueError("M2.19b/B/2 requires the annual package")
    review = year_review(spin_proof_dir is not None) if annual else SEQUENCE_REVIEW
    return HistoricalDataset(path, review.dataset_id, review,
                             spin_proof_dir=spin_proof_dir,
                             history_starts=_sequence_starts(_sequence_evidence(path, annual), review))


def _apply_spin_proof(path, evidence, pin=None):
    """Only the fixed B/2 sidecar can release exact parent/date pairs. No cash or child booking."""
    with _local_directory(path) as directory:
        proof = json.loads(_verified_file(directory, "spins.json", {"spins.json": pin.spin_hash if pin else SPIN_HASH}))
    released = [(item["parent"], item["date"]) for item in proof["released"]]
    spins = [tuple(pair) for pair in evidence["spins"]]
    if pin:
        blocked = [(item["parent"], item["date"]) for item in proof["blocked"]]
        expected = [pair for pair in spins if pair[1] >= evidence["anchor_date"]]
        valid = sorted(released + blocked) == sorted(expected)
    else:
        valid = bool(released)
    if (proof["dataset_id"] != (pin.dataset_id if pin else YEAR_ID)
            or proof["sequence_sha256"] != (pin.sequence_hash if pin else YEAR_HASH)
            or proof["contract"] != (STUDY_CONTRACT if pin else "M2.19b/B/2")
            or not valid or len(set(released)) != len(released)
            or any(spins.count(pair) != 1 for pair in released)):
        raise DataQualityError([quality_issue("INVALID_RESEARCH_SPIN_PROOF", evidence.get("anchor_date", YEAR_REVIEW.start),
                                              "strategy_research")])
    return dict(evidence, spins=[pair for pair in spins if pair not in released])


def _session_universe(day, union, evidence):
    members = set(evidence["anchor"]) if "anchor" in evidence else set(union) - {"TSLA"}
    for effective, action, ticker in evidence["changes"]:
        if evidence.get("anchor_date", "2020-10-30") < effective <= day.isoformat():
            (members.add if action == "added" else members.remove)(ticker)
    unresolved = frozenset(t for t, effective in evidence["spins"] if effective <= day.isoformat())
    unresolved |= frozenset(t for t, last in evidence.get("ends", {}).items() if last <= day.isoformat())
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
    # Spins only under the fixed B/2 contract; its sidecar is verified below.
    pin = study_pin(dataset.dataset_id)
    window = study_window(pin.year) if pin else None
    if pin:
        expected = pin.review(window)
    elif dataset.dataset_id == YEAR_ID:
        expected = year_review(dataset.spin_proof_dir is not None)
    else:
        expected = SEQUENCE_REVIEW
    spins = dataset.spin_proof_dir is not None and review == expected and SPIN_KIND in expected.event_kinds
    if (review.treatment != "included_in_adjusted_close_only"
            or any(kind not in ("dividend", "split", *(SPIN_KIND,) * spins) for kind in review.event_kinds)):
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
    annual = dataset.dataset_id == YEAR_ID or pin is not None
    if dataset.spin_proof_dir is not None and not annual:
        fail("INVALID_RESEARCH_SPIN_PROOF", "dataset_id")
    if pin and dataset.spin_proof_dir != dataset.package_dir:
        fail("INVALID_RESEARCH_SPIN_PROOF", "spin_proof_dir")
    if (review.evidence in (SEQUENCE_REVIEW.evidence, YEAR_REVIEW.evidence) or review.evidence.startswith("M2.19c/")
            or is_sequence_package(package)):
        if (dataset.dataset_id != expected.dataset_id or type(review) is not AdjustmentReview or review != expected
                or first != review.start or end != review.end
                or state.model.as_of != (window.sessions[0] if pin else SEQUENCE_DATES[0][0])
                or state.model.quantities or state.model.cash != 10000):
            fail("INVALID_RESEARCH_SEQUENCE", "review/start_state")
        evidence = _sequence_evidence(dataset.package_dir, annual, pin)
        if pin and (evidence.get("anchor_date") != str(state.model.as_of) or not evidence.get("anchor")
                    or set(evidence["signals"]) != {str(s) for s, _ in window.schedule}
                    or package.universe_as_of != window.schedule[-1][0]
                    or not package.source.endswith(SEQUENCE_SOURCE_MARKER + pin.sequence_hash)):
            fail("INVALID_RESEARCH_SEQUENCE", "study evidence")
        if dataset.spin_proof_dir is not None:
            evidence = _apply_spin_proof(dataset.spin_proof_dir, evidence, pin)
        if dataset.history_starts != _sequence_starts(evidence, expected):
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

    if annual:
        # Strict reads between each pinned inception and terminal session.
        ends = evidence["ends"]
        starts = dataset.history_starts.first_prices
        prices = package._read_prices(
            role=STRATEGY_ROLE, price_basis="adjusted_close",
            tickers=sorted(set(package.universe) - ends.keys()), start=first, end=end,
            observed_at=observed_at, history_starts={t: d for t, d in starts.items() if t not in ends}).prices
        for ticker, last in ends.items():
            prices[ticker] = package._read_prices(
                role=STRATEGY_ROLE, price_basis="adjusted_close", tickers=[ticker], start=first,
                end=date.fromisoformat(last), observed_at=observed_at,
                history_starts={ticker: starts[ticker]} if ticker in starts else {}).prices[ticker]
    else:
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
