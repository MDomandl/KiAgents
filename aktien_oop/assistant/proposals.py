"""Evaluation records, validity, editing and the last successful evaluation (plan v4 §8 MR5).

A record keeps the actual values of one evaluation, not only hashes (M-09):
settings, holdings revision, valuation with prices, currencies, FX and price
sessions per title, frozen target, measures, reasons, limit checks, costs and
cost mode, conventions, provenance, code version and the content hash.

Validity (M-11) is derived on reading from the record and the current state;
it never changes the record. Editing (open, partial, complete, discarded) is a
separate event log and never influences an evaluation (F1(c), M-12): only the
current holdings revision is the basis of the next run.

Whether a run froze or reused the target is not part of the record: the
target is identified by ``target_id`` and ``v0``, so an unchanged repeat
stays one record. The store keeps the target's origin beside the record.

A simulation is stored, but it is never a proposal: it is not editable, not
the last successful evaluation and never provides a frozen target (F1(e)).
A run with an explicit valuation date is always a simulation (MR5-03).

The strategy assignment in effect is the newest one whose ``valid_from`` is
on or before the last complete session; a future-dated assignment waits
(MR5-01). Only successful runs provide a frozen target (MR5-02). The code
version is informational; invalidation is a separate, deliberate
declaration per record or per code version (F1(g)).
"""

from __future__ import annotations

from dataclasses import dataclass, fields, is_dataclass
from datetime import date, datetime
from decimal import Decimal
from functools import lru_cache
from hashlib import sha256
from importlib import metadata
import math
from pathlib import Path
from types import MappingProxyType
from typing import Mapping

from .evaluation import Evaluation, FrozenTarget, _frozen_copy, evaluate_depot, message
from .holdings import DepotSettings, HoldingsRevision, StrategyAssignment
from .market_data import MarketDataPort, last_complete_session
from .money import AssistantInputError
from .repository import (
    EDITING_STATUSES, SUCCESSFUL_STATUSES, Invalidation, Repository, StoredEvaluation, code_version_id,
    record_text,
)
from .timing import TimingRules, strategy_dates
from .valuation import value_depot

RECORD_SCHEMA = "aktien_oop.assistant.evaluation.v1"

KIND_LABELS = MappingProxyType({
    "proposal": "Vorschlag – hypothetisch bis zur Umsetzung, ändert den Bestand nicht",
    "simulation": "Simulation – kein Vorschlag, nicht strategiekonform bestätigt, nicht übernehmbar",
})

EDITING_TEXT = MappingProxyType({
    "open": "offen",
    "partial": "teilweise umgesetzt",
    "complete": "vollständig umgesetzt",
    "discarded": "verworfen",
})

VALIDITY_TEXT = MappingProxyType({
    "current": "aktuell",
    "outdated": "nicht mehr aktuell",
    "not_valid": "kein gültiges Ergebnis",
    "simulation": "Simulation – kein Vorschlag",
})

REASON_TEXT = MappingProxyType({
    "HOLDINGS_CHANGED": "Bestand geändert (neue Revision: Transaktion, Kapitaländerung oder Korrektur)",
    "STRATEGY_CHANGED": "Strategiezuordnung geändert",
    "SETTINGS_CHANGED": "Einstellungen geändert – Maßnahmen neu berechnen",
    "NEW_SIGNAL": "Neuer Signalstichtag – neue reguläre Auswertung erforderlich",
    "PRICES_STALE": "Kurse veraltet – neu bewerten",
    "SUPERSEDED": "Durch eine neuere Auswertung ersetzt",
    "LATER_ATTEMPT_FAILED": "Spätere Auswertung ohne gültiges Ergebnis – Datenstand nicht bestätigt",
    "INVALIDATED": "Für ungültig erklärt",
})

# M-19: a deliberate, dated change only; never automatic.
STRATEGY_CHANGE_NOTICE = (
    "Eine Strategie wirkt nur bei langfristig konsistenter Anwendung. Ein Wechsel kann Umschichtungen "
    "auslösen, verändert das Risiko, und historische Bewertungen sind nur begrenzt übertragbar. "
    "Es gibt keine Sperrfrist und keine automatische Wechselentscheidung."
)

_NONFINITE = "$nonfinite"
_CORE_MODULES = ("config.py", "core_calc.py", "data_client.py", "historical_research.py",
                 "market_data_validation.py", "portfolio_accounting.py", "price_datastore.py", "rebalance.py",
                 "strategy_research.py")
_LIBRARIES = ("exchange_calendars", "numpy", "pandas")


# --- encoding ------------------------------------------------------------------------


def plain(value):
    """JSON-ready copy of a result. Fields excluded from equality (display input) are left out."""
    if is_dataclass(value) and not isinstance(value, type):
        return {f.name: plain(getattr(value, f.name)) for f in fields(value) if f.compare}
    if isinstance(value, Mapping):
        if not all(isinstance(key, str) for key in value):
            raise TypeError("record mapping keys must be strings")
        return {key: plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(item) for item in value]
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, bool) or value is None or isinstance(value, (int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else {_NONFINITE: repr(value)}
    if hasattr(value, "item"):  # numpy scalar
        return plain(value.item())
    raise TypeError(f"not storable in a record: {type(value).__name__}")


def _restore(value):
    if isinstance(value, Mapping):
        if set(value) == {_NONFINITE}:
            return float(value[_NONFINITE])
        return {key: _restore(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_restore(item) for item in value]
    return value


def _sha(value) -> str:
    return sha256(record_text(value).encode("utf-8")).hexdigest()


@lru_cache(maxsize=1)
def code_version() -> Mapping:
    """Code version for traceability (F1(g)): source hash of the assistant and the reused
    core modules (line endings normalized) plus the versions of the computing libraries.

    A different code version never invalidates a stored record or frozen target by
    itself; a calculation fix declares affected results invalid deliberately
    (``Repository.invalidate_code_version(code_version_id(code_version()), reason)``).
    """
    assistant = Path(__file__).resolve().parent
    package = assistant.parent
    digest = sha256()
    for path in sorted(assistant.glob("*.py")) + [package / name for name in _CORE_MODULES]:
        digest.update(path.relative_to(package).as_posix().encode("utf-8") + b"\0")
        digest.update(path.read_bytes().replace(b"\r\n", b"\n") + b"\0")
    return MappingProxyType({"record_schema": RECORD_SCHEMA, "source_sha256": digest.hexdigest(),
                             "libraries": MappingProxyType({name: metadata.version(name) for name in _LIBRARIES})})


def _frozen_block(frozen: FrozenTarget, assignment_no: int | None) -> dict:
    block = {**plain(frozen), "assignment_no": assignment_no}
    block["target_id"] = _sha(block)
    return block


def frozen_target_from_record(block: Mapping) -> FrozenTarget:
    """Rebuild the frozen target of a record; the target id must still match its content."""
    content = {key: _plain_mapping(item) for key, item in block.items() if key != "target_id"}
    if _sha(content) != block["target_id"]:
        raise RuntimeError(f"CORRUPT_RECORD: frozen target {block.get('target_id')}")
    evidence = block["selection_evidence"]
    return FrozenTarget(
        block["strategy_id"], block["strategy_version"], block["depot_id"], block["revision_no"],
        block["revision_sha256"], date.fromisoformat(block["assignment_valid_from"]),
        date.fromisoformat(block["signal_day"]), date.fromisoformat(block["v0"]), block["action"],
        MappingProxyType(dict(block["target_weights"])), tuple(block["keeper_input"]),
        MappingProxyType(dict(block["basis_weights"])), block["regime_reason"],
        None if evidence is None else _frozen_copy(_restore(_plain_mapping(evidence))),
        tuple(block["universe"]), MappingProxyType(dict(block["sectors"])), block["universe_provenance"],
        block["sector_provenance"], block["source"], provisional=block["provisional"],
    )


def _plain_mapping(value):
    """Read-only record parts back to plain dicts and lists."""
    if isinstance(value, Mapping):
        return {key: _plain_mapping(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain_mapping(item) for item in value]
    return value


def evaluation_record(evaluation: Evaluation, *, kind: str, settings_version: int, settings: DepotSettings,
                      assignment_no: int | None, assignment: StrategyAssignment | None,
                      revision: HoldingsRevision | None, simulation_reason: str | None = None) -> dict:
    """The complete record of one evaluation with its actual values (M-09)."""
    if kind not in KIND_LABELS:
        raise AssistantInputError("INVALID_EVALUATION_KIND", "kind", repr(kind))
    if (kind == "simulation") != bool(simulation_reason and simulation_reason.strip()):
        raise AssistantInputError("SIMULATION_REASON_REQUIRED" if kind == "simulation" else "UNEXPECTED_REASON",
                                  "simulation_reason")
    valuation = None
    if evaluation.valuation is not None:
        source = evaluation.valuation
        valuation = plain(source)
        valuation["summary"] = source.summary
        valuation["fx_dependent"] = source.fx_dependent
        for line, item in zip(source.lines, valuation["lines"]):
            item["note"] = line.note
            item["valued"] = line.valued
    costs = None
    if evaluation.costs is not None:
        costs = {**plain(evaluation.costs), "total": plain(evaluation.costs.total)}
    return {
        "schema": RECORD_SCHEMA,
        "kind": kind,
        "kind_label": KIND_LABELS[kind],
        "simulation_reason": simulation_reason.strip() if simulation_reason else None,
        "status": evaluation.status,
        "status_text": evaluation.status_text,
        "code": evaluation.code,
        "message": message(evaluation.code) if evaluation.code else "",
        "detail": evaluation.detail,
        "summary": evaluation.summary,
        "depot_id": evaluation.depot_id,
        "strategy": {"strategy_id": evaluation.strategy_id, "version": evaluation.strategy_version,
                     "qualification": evaluation.qualification},
        "settings": {"version_no": settings_version, "values": settings.as_record()},
        "assignment": None if assignment is None else {
            "assignment_no": assignment_no, "strategy_id": assignment.strategy_id,
            "strategy_version": assignment.strategy_version, "valid_from": assignment.valid_from.isoformat()},
        "holdings": None if revision is None else {
            "revision_no": revision.revision_no, "content_sha256": revision.content_sha256,
            "origin": revision.origin, "predecessor_no": revision.predecessor_no,
            "correction_reason": revision.correction_reason, "created_at": revision.created_at,
            "content": revision.content.as_record()},
        "dates": plain(evaluation.dates),
        "valuation": valuation,
        "frozen_target": None if evaluation.frozen is None else _frozen_block(evaluation.frozen, assignment_no),
        "capital": plain(evaluation.capital),
        "measures": [{**plain(m), "weight_difference": plain(m.weight_difference)} for m in evaluation.measures],
        "foreign": plain(evaluation.foreign),
        "limits": plain(evaluation.limits),
        "costs": costs,
        "cost_mode": evaluation.cost_mode,
        "tolerance_pp": evaluation.tolerance_pp,
        "conventions": plain(evaluation.conventions),
        "notes": list(evaluation.notes),
        "code_version": plain(code_version()),
    }


# --- use cases -----------------------------------------------------------------------


def effective_assignment(assignments, day: date) -> tuple[int | None, StrategyAssignment | None]:
    """The newest assignment with ``valid_from`` on or before ``day`` (MR5-01)."""
    for number, assignment in reversed(assignments):
        if assignment.valid_from <= day:
            return number, assignment
    return None, None


class _PinnedSnapshots:
    """Serves a repeated identical snapshot request from the first answer, a failure
    included, so the assignment choice and the evaluation see one observation."""

    def __init__(self, port: MarketDataPort):
        self._port, self._answers = port, {}

    def snapshot(self, symbols, **kwargs):
        key = repr((list(symbols), sorted((name, list(value) if isinstance(value, (list, tuple)) else value)
                                          for name, value in kwargs.items())))
        if key not in self._answers:
            try:
                self._answers[key] = (True, self._port.snapshot(symbols, **kwargs))
            except Exception as error:  # noqa: BLE001 - replayed unchanged to the second caller
                self._answers[key] = (False, error)
        ok, answer = self._answers[key]
        if not ok:
            raise answer
        return answer

    def strategy_inputs(self, **kwargs):
        return self._port.strategy_inputs(**kwargs)


def run_evaluation(repository: Repository, depot_id: str, port: MarketDataPort, *,
                   simulation_reason: str | None = None, valuation_date: date | None = None) -> StoredEvaluation:
    """Evaluate the current state of a depot and store the record.

    The assignment in effect at the last complete session is used; a newer,
    future-dated one waits. Without an observation the run is not computable
    and its record names the newest assignment seen. A stored, successful, non-provisional and not
    invalidated frozen target of the same revision and assignment is reused
    if it still applies. An explicit ``valuation_date`` makes the run a
    simulation (MR5-03). The holdings are never changed (M-02). A basis change
    during the run raises ``ConcurrentUpdateError``.
    """
    if valuation_date is not None and simulation_reason is None:
        simulation_reason = (f"Bewertung zum gewählten Stichtag {valuation_date.isoformat()} – "
                             "keine reguläre Auswertung")
    depot = repository.depot(depot_id)
    settings_version, settings = repository.settings(depot_id)
    assignments = repository.strategy_assignments(depot_id)
    latest_assignment_no = assignments[-1][0] if assignments else None
    assignment_no, assignment = assignments[-1] if assignments else (None, None)
    revision = repository.latest_revision(depot_id)
    pinned = _PinnedSnapshots(port)
    if revision is not None and len(assignments) > 1:
        probe = value_depot(revision.content, pinned, strategy_currency=depot.strategy_currency,
                            display_currency=depot.display_currency, valuation_date=valuation_date)
        if probe.last_complete_session is not None:
            chosen = effective_assignment(assignments, probe.last_complete_session)
            if chosen[0] is not None:
                assignment_no, assignment = chosen
    source = None
    if revision is not None and assignment_no is not None:
        source = repository.frozen_target_source(depot_id, revision.revision_no, assignment_no)
    frozen = None if source is None else frozen_target_from_record(source.record["frozen_target"])
    evaluation = evaluate_depot(depot, settings, assignment, revision, pinned,
                                valuation_date=valuation_date, frozen=frozen)
    record = evaluation_record(evaluation, kind="simulation" if simulation_reason is not None else "proposal",
                               settings_version=settings_version, settings=settings, assignment_no=assignment_no,
                               assignment=assignment, revision=revision, simulation_reason=simulation_reason)
    stored, _created = repository.append_evaluation(
        depot_id, record, latest_assignment_no=latest_assignment_no,
        reused_from=source.evaluation_no if evaluation.frozen_reused else None)
    return stored


@dataclass(frozen=True)
class Validity:
    state: str                     # current | outdated | not_valid | simulation
    reasons: tuple[str, ...] = ()
    invalidation: Invalidation | None = None

    @property
    def current(self) -> bool:
        return self.state == "current"

    @property
    def text(self) -> str:
        details = "; ".join(REASON_TEXT[code] for code in self.reasons)
        if self.invalidation is not None:
            details = f"{details} ({self.invalidation.reason})"
        return f"{VALIDITY_TEXT[self.state]}: {details}" if details else VALIDITY_TEXT[self.state]


def _observation_time(observed_at) -> datetime:
    if not isinstance(observed_at, datetime) or observed_at.utcoffset() is None:
        raise AssistantInputError("INVALID_OBSERVATION_TIME", "observed_at", repr(observed_at))
    return observed_at


def assess(repository: Repository, stored: StoredEvaluation, *, observed_at: datetime) -> Validity:
    """Validity of a stored record against the current state at ``observed_at`` (M-11, F1(b)).

    ``observed_at`` must be timezone-aware and only needs the exchange
    calendar, so this also works while the price provider is down (M-23).
    An invalidated record (F1(g)) is not valid.
    """
    latest_session = last_complete_session(_observation_time(observed_at))
    record = stored.record
    depot_id = stored.depot_id
    if stored.kind == "simulation":
        return Validity("simulation")
    invalid = repository.invalidations(depot_id)
    if stored.evaluation_no in invalid:
        return Validity("not_valid", ("INVALIDATED",), invalid[stored.evaluation_no])
    if not stored.successful:
        return Validity("not_valid")
    reasons = []
    revision = repository.latest_revision(depot_id)
    holdings = record["holdings"]
    if (revision is None or revision.revision_no != holdings["revision_no"]
            or revision.content_sha256 != holdings["content_sha256"]):
        reasons.append("HOLDINGS_CHANGED")
    effective_no, _ = effective_assignment(repository.strategy_assignments(depot_id), latest_session)
    if effective_no != record["assignment"]["assignment_no"]:
        reasons.append("STRATEGY_CHANGED")
    if repository.settings(depot_id)[0] != record["settings"]["version_no"]:
        reasons.append("SETTINGS_CHANGED")
    rules = TimingRules.from_settings(DepotSettings.from_record(_plain_mapping(record["settings"]["values"])))
    if date.fromisoformat(record["dates"]["signal_day"]) != strategy_dates(rules, latest_session).signal_day:
        reasons.append("NEW_SIGNAL")
    if date.fromisoformat(record["valuation"]["valuation_date"]) < latest_session:
        reasons.append("PRICES_STALE")
    later = repository.evaluations(depot_id, kind="proposal", after=stored.evaluation_no)
    if any(item.successful and item.evaluation_no not in invalid for item in later):
        reasons.append("SUPERSEDED")
    elif later:
        reasons.append("LATER_ATTEMPT_FAILED")
    return Validity("outdated" if reasons else "current", tuple(reasons))


def editing_status(repository: Repository, depot_id: str, evaluation_no: int) -> str | None:
    """Editing status of a proposal (default ``open``); ``None`` if the record is no proposal."""
    if not repository.is_proposal(depot_id, evaluation_no):
        return None
    events = repository.proposal_events(depot_id, evaluation_no)
    return events[-1].status if events else "open"


def record_editing(repository: Repository, depot_id: str, evaluation_no: int, status: str, *,
                   expected_event_no: int, note: str | None = None) -> int:
    """Log an editing step (M-12). Validity and the next evaluation stay unaffected (F1(c))."""
    return repository.append_proposal_event(depot_id, evaluation_no, status, expected_event_no=expected_event_no,
                                            note=note)


@dataclass(frozen=True)
class DepotOverview:
    """What the user sees for a depot: the latest attempt and the last successful result (M-23, F7)."""

    latest: StoredEvaluation | None
    last_successful: StoredEvaluation | None
    validity: Validity | None
    editing: str | None
    latest_validity: Validity | None = None

    def _latest_text(self) -> str:
        if self.latest_validity is not None and self.latest_validity.invalidation is not None:
            reason = self.latest_validity.invalidation.reason
            return f"Auswertung {self.latest.evaluation_no} für ungültig erklärt ({reason})"
        return self.latest.record["summary"].rstrip(".")

    @property
    def notice(self) -> str:
        if self.last_successful is None:
            return "" if self.latest is None else f"Kein erfolgreiches Ergebnis: {self._latest_text()}."
        if self.validity is not None and self.validity.current:
            return ""
        record = self.last_successful.record
        valuation = record["valuation"]
        text = (f"Letzte erfolgreiche Auswertung vom {valuation['valuation_date']} (Quelle {valuation['source']}, "
                f"abgerufen {valuation['observed_at']}) – {self.validity.text}")
        if self.latest is not None and self.latest.evaluation_no != self.last_successful.evaluation_no:
            text = f"Aktuelle Auswertung: {self._latest_text()}. " + text
        return text


def depot_overview(repository: Repository, depot_id: str, *, observed_at: datetime) -> DepotOverview:
    _observation_time(observed_at)
    latest = repository.latest_evaluation(depot_id)
    last = repository.last_successful_evaluation(depot_id)
    validity = None if last is None else assess(repository, last, observed_at=observed_at)
    editing = None if last is None else editing_status(repository, depot_id, last.evaluation_no)
    latest_validity = None if latest is None else assess(repository, latest, observed_at=observed_at)
    return DepotOverview(latest, last, validity, editing, latest_validity)


__all__ = [
    "EDITING_STATUSES", "EDITING_TEXT", "KIND_LABELS", "RECORD_SCHEMA", "REASON_TEXT", "STRATEGY_CHANGE_NOTICE",
    "SUCCESSFUL_STATUSES", "DepotOverview", "Validity", "assess", "code_version", "code_version_id",
    "depot_overview",
    "editing_status", "effective_assignment", "evaluation_record", "frozen_target_from_record", "plain",
    "record_editing", "run_evaluation",
]
