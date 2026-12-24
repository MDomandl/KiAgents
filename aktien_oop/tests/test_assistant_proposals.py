"""MR5: evaluation record, validity, editing, last successful evaluation (plan v4 §8)."""

from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal
from hashlib import sha256
import json
import math
from types import MappingProxyType
import sqlite3

import pytest

from aktien_oop.assistant.demo.synthetic_package import build_synthetic_package
from aktien_oop.assistant.evaluation import evaluate_depot
from aktien_oop.assistant.holdings import (
    Area, Depot, DepotSettings, HoldingsContent, Position, StrategyAssignment, canonical_json,
)
from aktien_oop.assistant import proposals as proposals_module, repository as repository_module
from aktien_oop.assistant.market_data import MarketDataUnavailable, PackageMarketData, Unavailable
from aktien_oop.assistant.money import AssistantInputError, Money
from aktien_oop.assistant.proposals import (
    KIND_LABELS, STRATEGY_CHANGE_NOTICE, assess, code_version, depot_overview, editing_status, evaluation_record,
    frozen_target_from_record, plain, record_editing, run_evaluation,
)
from aktien_oop.assistant.repository import (
    _MIGRATIONS, ConcurrentUpdateError, NotFoundError, Repository, SCHEMA_VERSION, _split_sql, code_version_id,
)

V = date(2026, 12, 22)
D = "d1"
ASSIGNMENT = StrategyAssignment(D, "balanced_v2", "1", date(2026, 1, 1))


@pytest.fixture(scope="module")
def package(tmp_path_factory):
    return build_synthetic_package(tmp_path_factory.mktemp("mr5") / "pkg", end=V)


@pytest.fixture(scope="module")
def later(tmp_path_factory):
    """Same history, observed on 28.12.2026: a pure price update."""
    return build_synthetic_package(tmp_path_factory.mktemp("mr5l") / "pkg", end=date(2026, 12, 28))


@pytest.fixture(scope="module")
def january(tmp_path_factory):
    """Observed on 06.01.2027: a new signal interval (s = 31.12.2026)."""
    return build_synthetic_package(tmp_path_factory.mktemp("mr5j") / "pkg", end=date(2027, 1, 6))


class Port:
    """Package port with call counters, an outage switch, dropped quotes and a hook during valuation."""

    def __init__(self, package, *, down=False, during_snapshot=None, drop=(), fail_first=False):
        self.base = PackageMarketData(package.path, dataset_id=package.dataset_id,
                                      valuation_sha256=package.valuation_sha256, clock=package.clock)
        self.down, self.during_snapshot, self.drop = down, during_snapshot, set(drop)
        self.fail_first = fail_first
        self.strategy_calls = self.snapshot_calls = 0

    def snapshot(self, symbols, **kwargs):
        self.snapshot_calls += 1
        if self.down or (self.fail_first and self.snapshot_calls == 1):
            raise MarketDataUnavailable("PROVIDER_DOWN", "synthetic outage")
        if self.during_snapshot:
            hook, self.during_snapshot = self.during_snapshot, None
            hook()
        snapshot = self.base.snapshot(symbols, **kwargs)
        if self.drop & set(symbols):
            quotes = dict(snapshot.quotes)
            for symbol in self.drop & set(symbols):
                quotes[symbol] = Unavailable("MISSING_PRICE", symbol)
            snapshot = replace(snapshot, quotes=MappingProxyType(quotes))
        return snapshot

    def strategy_inputs(self, **kwargs):
        self.strategy_calls += 1
        return self.base.strategy_inputs(**kwargs)


def content(positions=(("ZZAA", "20"),), cash=(("USD", "5000"),), as_of=V):
    return HoldingsContent(as_of, "listed" if positions else "explicit_empty",
                           tuple(Position.from_input(s, Decimal(q)) for s, q in positions),
                           tuple(Money(Decimal(a), c) for c, a in cash))


def settings(mode="included", fee="10", slip="5"):
    return DepotSettings(fee_bps=Decimal(fee), slippage_bps=Decimal(slip), cost_mode=mode)


@pytest.fixture
def repo(tmp_path):
    ticks = iter(range(1, 10_000))
    repository = Repository(tmp_path / "assistant.db", allow_inside_repo=True,
                            clock=lambda: f"2026-12-24T00:00:{next(ticks):06d}Z")
    repository.create_area(Area("a1", "Bereich"))
    repository.create_depot(Depot(D, "a1", "Demo", "USD"), settings())
    repository.assign_strategy(ASSIGNMENT, expected_no=None)
    repository.append_revision(D, content(), origin="manual", expected_predecessor=None)
    yield repository
    repository.close()


def observed(package):
    return package.observed_at


# --- schema --------------------------------------------------------------------------


def test_migration_v2_from_empty_and_from_a_v1_database(tmp_path):
    fresh = Repository(tmp_path / "fresh.db", allow_inside_repo=True)
    assert fresh.schema_version() == SCHEMA_VERSION == 2
    fresh.close()
    path = tmp_path / "v1.db"
    raw = sqlite3.connect(path, isolation_level=None)
    for statement in _split_sql(_MIGRATIONS[0]):
        raw.execute(statement)
    raw.execute("PRAGMA user_version = 1")
    raw.execute("INSERT INTO areas(area_id, name) VALUES ('a1', 'Alt')")
    raw.close()
    with Repository(path, allow_inside_repo=True) as migrated:
        assert migrated.schema_version() == 2 and [a.name for a in migrated.areas()] == ["Alt"]
        tables = {r[0] for r in migrated._db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        assert {"evaluations", "proposals", "proposal_events", "invalidations"} <= tables


def test_v1_database_with_holdings_migrates_and_evaluates(tmp_path, package, monkeypatch):
    path = tmp_path / "v1-data.db"
    monkeypatch.setattr(repository_module, "SCHEMA_VERSION", 1)
    with Repository(path, allow_inside_repo=True) as old:
        assert old.schema_version() == 1
        old.create_area(Area("a1", "Bereich"))
        old.create_depot(Depot(D, "a1", "Demo", "USD"), settings())
        old.assign_strategy(ASSIGNMENT, expected_no=None)
        old.append_revision(D, content(), origin="manual", expected_predecessor=None)
    monkeypatch.undo()
    with Repository(path, allow_inside_repo=True) as migrated:
        assert migrated.schema_version() == 2 and migrated.latest_revision(D).revision_no == 1
        stored = run_evaluation(migrated, D, Port(package))
        assert stored.status == "action_required" and stored.record["holdings"]["revision_no"] == 1
        assert migrated.is_proposal(D, stored.evaluation_no)


def test_records_proposals_events_and_invalidations_are_append_only(repo, package):
    stored = run_evaluation(repo, D, Port(package))
    record_editing(repo, D, stored.evaluation_no, "partial", expected_event_no=0)
    repo.invalidate_evaluation(D, stored.evaluation_no, "Test")
    row = repo._db.execute("SELECT * FROM evaluations").fetchone()
    raw = sqlite3.connect(repo.path)
    replace_evaluation = (f"INSERT OR REPLACE INTO evaluations VALUES ({', '.join('?' for _ in row.keys())})",
                          tuple(row))
    for statement in ("UPDATE evaluations SET status = 'x'", "DELETE FROM evaluations",
                      "UPDATE proposals SET created_at = 'x'", "DELETE FROM proposals",
                      "INSERT OR REPLACE INTO proposals VALUES ('d1', 1, 'x')",
                      "UPDATE proposal_events SET status = 'open'", "DELETE FROM proposal_events",
                      "INSERT OR REPLACE INTO proposal_events VALUES ('d1', 1, 1, 'open', NULL, 'x')",
                      "UPDATE invalidations SET reason = 'x'", "DELETE FROM invalidations",
                      "INSERT OR REPLACE INTO invalidations VALUES (1, 'd1', 1, NULL, 'x', 'x')",
                      replace_evaluation):
        sql, args = statement if isinstance(statement, tuple) else (statement, ())
        with pytest.raises(sqlite3.DatabaseError, match="APPEND_ONLY"):
            raw.execute(sql, args)
    raw.close()


def test_proposal_rows_exist_only_for_proposals_with_measures(repo, package):
    simulation = run_evaluation(repo, D, Port(package), simulation_reason="Prüfung")
    raw = sqlite3.connect(repo.path)
    with pytest.raises(sqlite3.DatabaseError, match="NOT_A_PROPOSAL"):
        raw.execute("INSERT INTO proposals VALUES ('d1', ?, 'x')", (simulation.evaluation_no,))
    raw.close()


def test_tampered_stored_record_is_rejected_on_load(repo, package):
    run_evaluation(repo, D, Port(package))
    raw = sqlite3.connect(repo.path, isolation_level=None)
    raw.execute("DROP TRIGGER evaluations_no_update")
    text, digest = raw.execute("SELECT record, record_sha256 FROM evaluations").fetchone()
    raw.execute("UPDATE evaluations SET status = 'no_change'")
    with pytest.raises(RuntimeError, match="CORRUPT_RECORD.*columns differ"):
        repo.evaluation(D, 1)
    record = json.loads(text)
    record["kind"] = "simulation"
    forged = canonical_json(record)
    raw.execute("UPDATE evaluations SET status = 'action_required', record = ?, record_sha256 = ?",
                (forged, sha256(forged.encode()).hexdigest()))
    with pytest.raises(RuntimeError, match="CORRUPT_RECORD.*columns differ"):
        repo.evaluation(D, 1)
    raw.execute("UPDATE evaluations SET record = ?, record_sha256 = ?", (text.replace("ZZAA", "ZZAB"), digest))
    with pytest.raises(RuntimeError, match="CORRUPT_RECORD"):
        repo.latest_evaluation(D)
    raw.close()


def test_tampered_target_origin_is_rejected_on_load(repo, package):
    run_evaluation(repo, D, Port(package))
    repo.append_revision(D, content(positions=(("ZZAA", "10"),)), origin="manual", expected_predecessor=1)
    assert run_evaluation(repo, D, Port(package)).target_origin == 2  # its own, different target
    raw = sqlite3.connect(repo.path, isolation_level=None)
    raw.execute("DROP TRIGGER evaluations_no_update")
    raw.execute("UPDATE evaluations SET target_origin = 1 WHERE evaluation_no = 2")
    with pytest.raises(RuntimeError, match="CORRUPT_RECORD.*target origin"):
        repo.evaluation(D, 2)
    raw.close()


# --- record contents (M-09) ----------------------------------------------------------


def test_record_keeps_the_actual_values_and_its_hash(repo, package):
    stored = run_evaluation(repo, D, Port(package))
    record = stored.record
    assert stored.kind == "proposal" and stored.status == "action_required" and repo.is_proposal(D, 1)
    assert record["kind_label"] == KIND_LABELS["proposal"]
    assert record["settings"] == {"version_no": 1, "values": settings().as_record()}
    assert record["assignment"]["assignment_no"] == 1 and record["assignment"]["valid_from"] == "2026-01-01"
    assert record["holdings"]["revision_no"] == 1
    assert record["holdings"]["content"]["positions"][0]["symbol"] == "ZZAA"
    line = next(item for item in record["valuation"]["lines"] if item["key"] == "ZZAA")
    assert line["price"] > 0 and line["price_session"] == V.isoformat() and line["currency"] == "USD"
    assert record["valuation"]["source"] and record["valuation"]["observed_at"]
    assert "display_rate" not in record["valuation"]
    assert record["dates"]["signal_day"] == "2026-11-30" and record["frozen_target"]["v0"] == V.isoformat()
    target = record["frozen_target"]["target_weights"]
    assert target and math.isclose(math.fsum(target.values()), 1.0, abs_tol=1e-9)
    assert record["frozen_target"]["universe_provenance"] and record["frozen_target"]["sector_provenance"]
    assert all(m["reasons"] for m in record["measures"])
    assert {c["scope"] for c in record["limits"]} == {"target", "actual"}
    assert record["costs"]["mode"] == "included" and record["costs"]["total"] > 0
    assert {c["code"] for c in record["conventions"]} >= {"ENTRY_ACTUAL_HOLDINGS", "COST_MODE", "TOLERANCE"}
    assert record["code_version"] == dict(code_version())
    text = repo._db.execute("SELECT record FROM evaluations").fetchone()[0]
    assert text == canonical_json(json.loads(text)) and sha256(text.encode()).hexdigest() == stored.record_sha256
    with pytest.raises(TypeError):
        record["status"] = "no_change"


def test_identical_rerun_and_display_currency_change_add_no_record(repo, package):
    first = run_evaluation(repo, D, Port(package))
    repo.set_display_currency(D, "USD")
    again = run_evaluation(repo, D, Port(package))
    assert again.evaluation_no == first.evaluation_no and again.record_sha256 == first.record_sha256
    assert len(repo.evaluations(D)) == 1


def test_evaluation_never_changes_the_holdings(repo, package):
    before = [(r.revision_no, r.content_sha256) for r in repo.revision_history(D)]
    stored = run_evaluation(repo, D, Port(package))
    record_editing(repo, D, stored.evaluation_no, "complete", expected_event_no=0)
    assert [(r.revision_no, r.content_sha256) for r in repo.revision_history(D)] == before


def test_record_encoding_keeps_nonfinite_numbers_and_refuses_unknown_types():
    assert plain({"x": float("nan"), "y": (1, Decimal("1.5"))}) == {"x": {"$nonfinite": "nan"}, "y": [1, "1.5"]}
    with pytest.raises(TypeError):
        plain(object())
    with pytest.raises(TypeError, match="keys must be strings"):
        plain({1: "x"})


def test_code_version_names_sources_and_libraries():
    version = code_version()
    assert len(version["source_sha256"]) == 64
    assert set(version["libraries"]) == {"exchange_calendars", "numpy", "pandas"}


# --- frozen target persistence -------------------------------------------------------


def test_frozen_target_round_trips_and_is_reused_from_the_store(repo, package, later):
    first_port = Port(package)
    first = run_evaluation(repo, D, first_port)
    direct = evaluate_depot(repo.depot(D), settings(), ASSIGNMENT, repo.latest_revision(D), Port(package))
    rebuilt = frozen_target_from_record(first.record["frozen_target"])
    assert rebuilt == direct.frozen
    with pytest.raises(TypeError):
        rebuilt.selection_evidence["candidates"]["ZZAA"]["status"] = "x"
    update_port = Port(later)
    update = run_evaluation(repo, D, update_port)
    assert update_port.strategy_calls == 0 and update.evaluation_no == 2
    assert update.record["frozen_target"]["target_id"] == first.record["frozen_target"]["target_id"]
    assert update.record["valuation"]["valuation_date"] == "2026-12-28"
    reasons = [r["text"] for m in update.record["measures"] for r in m["reasons"]]
    assert any(text.startswith("Drift seit v₀ 2026-12-22") for text in reasons)
    # Same target, different evaluation: both stay readable with their own values.
    assert repo.evaluation(D, 1).record["valuation"]["valuation_date"] == V.isoformat()


def test_tampered_frozen_target_is_rejected(repo, package):
    block = dict(run_evaluation(repo, D, Port(package)).record["frozen_target"])
    block["v0"] = "2026-12-01"
    with pytest.raises(RuntimeError, match="CORRUPT_RECORD"):
        frozen_target_from_record(block)


def test_explicit_valuation_date_is_a_simulation_and_never_a_frozen_basis(repo, package):
    stale = run_evaluation(repo, D, Port(package), valuation_date=date(2026, 12, 18))
    assert stale.kind == "simulation" and "2026-12-18" in stale.record["simulation_reason"]
    assert stale.status == "stale" and stale.record["frozen_target"]["provisional"]
    same_day = run_evaluation(repo, D, Port(package), valuation_date=V)
    assert same_day.kind == "simulation" and same_day.status == "action_required"
    assert not repo.is_proposal(D, same_day.evaluation_no)
    assert repo.frozen_target_source(D, 1, 1) is None and repo.latest_evaluation(D) is None
    port = Port(package)
    current = run_evaluation(repo, D, port)
    assert port.strategy_calls == 1 and current.kind == "proposal"
    assert current.record["frozen_target"]["v0"] == V.isoformat()


def test_failed_run_never_provides_a_frozen_target(repo, package, later):
    direct = evaluate_depot(repo.depot(D), settings(), ASSIGNMENT, repo.latest_revision(D), Port(package))
    entry = sorted(set(direct.frozen.target_weights) - {"ZZAA", "CASH"})[0]
    failed = run_evaluation(repo, D, Port(package, drop=(entry,)))
    assert failed.status == "not_computable" and failed.record["code"] == "TARGET_PRICE_MISSING"
    assert failed.record["frozen_target"] and not failed.record["frozen_target"]["provisional"]
    assert repo.frozen_target_source(D, 1, 1) is None
    port = Port(later)
    retried = run_evaluation(repo, D, port)
    assert port.strategy_calls == 1 and retried.status == "action_required"
    assert retried.record["frozen_target"]["v0"] == "2026-12-28"


def test_new_signal_interval_freezes_a_new_target(repo, package, january):
    first = run_evaluation(repo, D, Port(package))
    port = Port(january)
    renewed = run_evaluation(repo, D, port)
    assert port.strategy_calls == 1 and renewed.status == "action_required"
    assert renewed.record["dates"]["signal_day"] == "2026-12-31"
    assert renewed.record["frozen_target"]["v0"] == "2027-01-06"
    assert renewed.record["frozen_target"]["target_id"] != first.record["frozen_target"]["target_id"]
    assert assess(repo, first, observed_at=observed(january)).reasons == ("NEW_SIGNAL", "PRICES_STALE",
                                                                          "SUPERSEDED")
    assert assess(repo, renewed, observed_at=observed(january)).current


# --- simulation (F1(e)) --------------------------------------------------------------


def test_simulation_is_stored_but_never_a_proposal(repo, package):
    simulation = run_evaluation(repo, D, Port(package), simulation_reason="Außerplanmäßige Prüfung")
    assert simulation.kind == "simulation" and simulation.status == "action_required"
    assert simulation.record["kind_label"] == KIND_LABELS["simulation"]
    assert not repo.is_proposal(D, simulation.evaluation_no) and editing_status(repo, D, 1) is None
    assert repo.latest_evaluation(D) is None and repo.last_successful_evaluation(D) is None
    assert assess(repo, simulation, observed_at=observed(package)).state == "simulation"
    with pytest.raises(AssistantInputError, match="NOT_A_PROPOSAL"):
        record_editing(repo, D, simulation.evaluation_no, "complete", expected_event_no=0)
    port = Port(package)
    proposal = run_evaluation(repo, D, port)
    assert port.strategy_calls == 1 and proposal.kind == "proposal" and repo.is_proposal(D, 2)
    assert simulation.record["measures"] == proposal.record["measures"]
    with pytest.raises(AssistantInputError, match="SIMULATION_REASON_REQUIRED"):
        run_evaluation(repo, D, Port(package), simulation_reason="  ")


# --- editing (M-12, F1(c)) -----------------------------------------------------------


def test_editing_log_is_separate_from_validity_and_the_next_evaluation(repo, package):
    stored = run_evaluation(repo, D, Port(package))
    no = stored.evaluation_no
    assert editing_status(repo, D, no) == "open"
    before = assess(repo, stored, observed_at=observed(package))
    assert record_editing(repo, D, no, "partial", expected_event_no=0, note=" erste Tranche ") == 1
    with pytest.raises(ConcurrentUpdateError):
        record_editing(repo, D, no, "complete", expected_event_no=0)
    with pytest.raises(AssistantInputError, match="INVALID_EDITING_STATUS"):
        record_editing(repo, D, no, "done", expected_event_no=1)
    record_editing(repo, D, no, "complete", expected_event_no=1)
    assert [(e.status, e.note) for e in repo.proposal_events(D, no)] == [("partial", "erste Tranche"),
                                                                        ("complete", None)]
    assert editing_status(repo, D, no) == "complete"
    assert repo.evaluation(D, no) == stored
    assert assess(repo, stored, observed_at=observed(package)) == before
    # Bearbeitungsstatus ohne Einfluss: the next run on the same holdings is the same proposal.
    again = run_evaluation(repo, D, Port(package))
    assert again.evaluation_no == no and again.record_sha256 == stored.record_sha256
    record_editing(repo, D, no, "discarded", expected_event_no=2)
    assert run_evaluation(repo, D, Port(package)).record_sha256 == stored.record_sha256


# --- validity state transitions (M-11, M-14, M-19, F1(b)) ----------------------------


def test_fresh_proposal_is_current(repo, package):
    stored = run_evaluation(repo, D, Port(package))
    validity = assess(repo, stored, observed_at=observed(package))
    assert validity.current and validity.text == "aktuell"


def test_correction_outdates_the_proposal_and_freezes_a_new_target(repo, package):
    first = run_evaluation(repo, D, Port(package))
    repo.append_revision(D, content(positions=(("ZZAA", "10"),)), origin="manual", expected_predecessor=1,
                         correction_reason="Menge korrigiert")
    validity = assess(repo, first, observed_at=observed(package))
    assert validity.state == "outdated" and validity.reasons == ("HOLDINGS_CHANGED",)
    port = Port(package)
    corrected = run_evaluation(repo, D, port)
    assert port.strategy_calls == 1 and corrected.record["holdings"]["revision_no"] == 2
    assert corrected.record["frozen_target"]["target_id"] != first.record["frozen_target"]["target_id"]
    assert assess(repo, first, observed_at=observed(package)).reasons == ("HOLDINGS_CHANGED", "SUPERSEDED")
    assert repo.evaluation(D, 1).record == first.record  # history not overwritten (M-14)


def test_reopening_after_a_settings_change_shows_the_original_values(repo, package):
    first = run_evaluation(repo, D, Port(package))
    repo.update_settings(D, settings(mode="display_only"), expected_version=1)
    reopened = repo.evaluation(D, first.evaluation_no)
    assert reopened.record["settings"]["values"]["cost_mode"] == "included"
    assert reopened.record["costs"]["mode"] == "included"
    assert assess(repo, reopened, observed_at=observed(package)).reasons == ("SETTINGS_CHANGED",)
    port = Port(package)
    shown = run_evaluation(repo, D, port)
    assert port.strategy_calls == 0
    assert shown.record["frozen_target"]["target_id"] == first.record["frozen_target"]["target_id"]
    assert shown.record["costs"]["mode"] == "display_only" and shown.record["settings"]["version_no"] == 2


def test_deliberate_strategy_change_is_dated_and_needs_a_new_evaluation(repo, package):
    first = run_evaluation(repo, D, Port(package))
    repo.assign_strategy(replace(ASSIGNMENT, valid_from=date(2026, 12, 1)), expected_no=1)
    assert [no for no, _ in repo.strategy_assignments(D)] == [1, 2]
    assert assess(repo, first, observed_at=observed(package)).reasons == ("STRATEGY_CHANGED",)
    port = Port(package)
    switched = run_evaluation(repo, D, port)
    assert port.strategy_calls == 1 and switched.record["assignment"]["assignment_no"] == 2
    assert switched.record["frozen_target"]["target_id"] != first.record["frozen_target"]["target_id"]
    assert repo.evaluation(D, 1).record["assignment"]["assignment_no"] == 1
    assert "keine automatische Wechselentscheidung" in STRATEGY_CHANGE_NOTICE


def test_future_assignment_waits_until_it_takes_effect(repo, package, january):
    first = run_evaluation(repo, D, Port(package))
    repo.assign_strategy(replace(ASSIGNMENT, valid_from=date(2027, 1, 4)), expected_no=1)
    assert assess(repo, first, observed_at=observed(package)).current
    again = run_evaluation(repo, D, Port(package))
    assert again.evaluation_no == first.evaluation_no and again.record["assignment"]["assignment_no"] == 1
    assert "STRATEGY_CHANGED" in assess(repo, first, observed_at=observed(january)).reasons
    switched = run_evaluation(repo, D, Port(january))
    assert switched.status == "action_required" and switched.record["assignment"]["assignment_no"] == 2
    assert assess(repo, switched, observed_at=observed(january)).current


def test_failed_observation_is_replayed_to_the_evaluation(repo, package):
    good = run_evaluation(repo, D, Port(package))
    repo.assign_strategy(replace(ASSIGNMENT, valid_from=date(2027, 1, 4)), expected_no=1)
    port = Port(package, fail_first=True)
    failed = run_evaluation(repo, D, port)
    assert port.snapshot_calls == 1 and failed.status == "not_computable" and failed.record["code"] != \
        "STRATEGY_NOT_YET_ASSIGNED"
    assert repo.last_successful_evaluation(D) == good


def test_only_a_future_assignment_is_not_yet_in_effect(repo, package):
    repo.create_depot(Depot("d2", "a1", "Neu", "USD"), settings())
    repo.assign_strategy(StrategyAssignment("d2", "balanced_v2", "1", date(2027, 1, 4)), expected_no=None)
    repo.append_revision("d2", content(), origin="manual", expected_predecessor=None)
    stored = run_evaluation(repo, "d2", Port(package))
    assert stored.status == "invalid_input" and stored.record["code"] == "STRATEGY_NOT_YET_ASSIGNED"


def test_price_age_and_new_signal_outdate_without_a_new_run(repo, package, later):
    stored = run_evaluation(repo, D, Port(package))
    aged = assess(repo, stored, observed_at=observed(later))
    assert aged.reasons == ("PRICES_STALE",) and "Kurse veraltet" in aged.text
    january = assess(repo, stored, observed_at=datetime(2027, 1, 6, 12, tzinfo=timezone.utc))
    assert january.reasons == ("NEW_SIGNAL", "PRICES_STALE")


def test_provider_outage_keeps_the_last_result_visible_and_marked_outdated(repo, package):
    good = run_evaluation(repo, D, Port(package))
    failed = run_evaluation(repo, D, Port(package, down=True))
    assert failed.status == "not_computable" and failed.evaluation_no == 2 and not failed.successful
    assert assess(repo, failed, observed_at=observed(package)).state == "not_valid"
    overview = depot_overview(repo, D, observed_at=observed(package))
    assert overview.latest == failed and overview.last_successful == good and overview.editing == "open"
    assert overview.validity.reasons == ("LATER_ATTEMPT_FAILED",)
    assert "nicht mehr aktuell" in overview.notice and good.record["valuation"]["source"] in overview.notice
    assert "Nicht berechenbar" in overview.notice and ".." not in overview.notice
    assert "veraltet: nicht" not in overview.notice
    # The old record keeps its original data state.
    assert repo.evaluation(D, 1).record["valuation"]["observed_at"] == package.observed_at.isoformat()


def test_overview_without_any_successful_result(repo, package):
    assert depot_overview(repo, D, observed_at=observed(package)).notice == ""
    run_evaluation(repo, D, Port(package, down=True))
    overview = depot_overview(repo, D, observed_at=observed(package))
    assert overview.last_successful is None and overview.notice.startswith("Kein erfolgreiches Ergebnis")


def test_naive_observation_time_is_rejected(repo, package):
    stored = run_evaluation(repo, D, Port(package))
    naive = datetime(2026, 12, 23, 5)
    with pytest.raises(AssistantInputError, match="INVALID_OBSERVATION_TIME"):
        assess(repo, stored, observed_at=naive)
    with pytest.raises(AssistantInputError, match="INVALID_OBSERVATION_TIME"):
        depot_overview(repo, D, observed_at=naive)


# --- invalidation (F1(g)) ------------------------------------------------------------


def test_invalidated_record_is_not_valid_and_its_target_is_not_reused(repo, package):
    first = run_evaluation(repo, D, Port(package))
    with pytest.raises(AssistantInputError, match="INVALIDATION_REASON_REQUIRED"):
        repo.invalidate_evaluation(D, 1, "  ")
    with pytest.raises(NotFoundError):
        repo.invalidate_evaluation(D, 9, "Fehler")
    number = repo.invalidate_evaluation(D, 1, "Kostenfehler korrigiert")
    assert repo.invalidate_evaluation(D, 1, "nochmals") == number
    validity = assess(repo, first, observed_at=observed(package))
    assert validity.state == "not_valid" and validity.reasons == ("INVALIDATED",)
    assert "Kostenfehler korrigiert" in validity.text
    assert repo.last_successful_evaluation(D) is None and repo.frozen_target_source(D, 1, 1) is None
    overview = depot_overview(repo, D, observed_at=observed(package))
    assert overview.notice.startswith("Kein erfolgreiches Ergebnis: Auswertung 1 für ungültig erklärt")
    port = Port(package)
    fresh = run_evaluation(repo, D, port)
    assert port.strategy_calls == 1 and fresh.evaluation_no == 2 and fresh.record_sha256 == first.record_sha256
    assert fresh.target_origin == 2 and assess(repo, fresh, observed_at=observed(package)).current
    assert repo.evaluation(D, 1).record == first.record  # the declaration never changes the record


def test_invalidity_spreads_only_forward_from_the_freezing_record(repo, package, later):
    first = run_evaluation(repo, D, Port(package))
    reused = run_evaluation(repo, D, Port(later))
    assert reused.target_origin == first.target_origin == 1
    repo.invalidate_evaluation(D, reused.evaluation_no, "Kostenprojektion fehlerhaft")
    assert set(repo.invalidations(D)) == {2}
    assert repo.frozen_target_source(D, 1, 1).evaluation_no == 1
    port = Port(later)
    again = run_evaluation(repo, D, port)
    assert port.strategy_calls == 0 and again.evaluation_no == 3 and again.target_origin == 1
    repo.invalidate_evaluation(D, 1, "Zielberechnung fehlerhaft")
    assert set(repo.invalidations(D)) == {1, 2, 3} and repo.frozen_target_source(D, 1, 1) is None
    port = Port(later)
    recomputed = run_evaluation(repo, D, port)
    assert port.strategy_calls == 1 and recomputed.target_origin == recomputed.evaluation_no == 4
    assert recomputed.record["frozen_target"]["v0"] == "2026-12-28"
    assert assess(repo, recomputed, observed_at=observed(later)).current


def test_code_version_invalidation_spreads_only_from_its_own_targets(repo, package, later, monkeypatch):
    first = run_evaluation(repo, D, Port(package))
    fixed = {**code_version(), "source_sha256": "f" * 64}
    monkeypatch.setattr(proposals_module, "code_version", lambda: fixed)
    reused = run_evaluation(repo, D, Port(later))
    assert reused.target_origin == 1 and reused.record["code_version"]["source_sha256"] == "f" * 64
    repo.invalidate_code_version(code_version_id(fixed), "Kostenprojektion in F fehlerhaft")
    assert set(repo.invalidations(D)) == {2}
    assert repo.last_successful_evaluation(D) == first
    monkeypatch.undo()
    repo.invalidate_code_version(code_version_id(code_version()), "Zielberechnung fehlerhaft")
    assert set(repo.invalidations(D)) == {1, 2}


def test_library_version_is_part_of_the_code_version_id(repo, package):
    stored = run_evaluation(repo, D, Port(package))
    version = dict(stored.record["code_version"])
    changed = {**version, "libraries": {**version["libraries"], "pandas": "0.0.0"}}
    assert code_version_id(version) == code_version_id(code_version()) != code_version_id(changed)


def test_code_version_invalidation_covers_all_its_records(repo, package):
    first = run_evaluation(repo, D, Port(package))
    code = code_version_id(code_version())
    with pytest.raises(NotFoundError):
        repo.invalidate_code_version("0" * 64, "Fehler")
    repo.invalidate_code_version(code, "Rundungsfehler behoben")
    assert assess(repo, first, observed_at=observed(package)).reasons == ("INVALIDATED",)
    with pytest.raises(AssistantInputError, match="CODE_VERSION_INVALIDATED"):
        run_evaluation(repo, D, Port(package))


# --- concurrency ---------------------------------------------------------------------


def test_basis_change_during_the_run_is_rejected(repo, package):
    def correct():
        repo.append_revision(D, content(positions=(("ZZAA", "11"),)), origin="manual", expected_predecessor=1)

    with pytest.raises(ConcurrentUpdateError):
        run_evaluation(repo, D, Port(package, during_snapshot=correct))
    assert repo.evaluations(D) == []


@pytest.mark.parametrize("change", ["settings", "assignment", "third_assignment"])
def test_settings_or_assignment_change_during_the_run_is_rejected(repo, package, change):
    if change == "third_assignment":
        repo.assign_strategy(replace(ASSIGNMENT, valid_from=date(2027, 1, 4)), expected_no=1)

    def update():
        if change == "settings":
            repo.update_settings(D, settings(fee="20"), expected_version=1)
        elif change == "assignment":
            repo.assign_strategy(replace(ASSIGNMENT, valid_from=date(2027, 1, 4)), expected_no=1)
        else:
            repo.assign_strategy(replace(ASSIGNMENT, valid_from=date(2027, 2, 1)), expected_no=2)

    with pytest.raises(ConcurrentUpdateError):
        run_evaluation(repo, D, Port(package, during_snapshot=update))
    assert repo.evaluations(D) == []


def test_record_of_a_foreign_depot_or_kind_is_rejected(repo, package):
    evaluation = evaluate_depot(repo.depot(D), settings(), ASSIGNMENT, repo.latest_revision(D), Port(package))
    record = evaluation_record(evaluation, kind="proposal", settings_version=1, settings=settings(),
                               assignment_no=1, assignment=ASSIGNMENT, revision=repo.latest_revision(D))
    with pytest.raises(AssistantInputError, match="FOREIGN_DEPOT"):
        repo.append_evaluation("other", record)
    with pytest.raises(AssistantInputError, match="INVALID_EVALUATION_KIND"):
        repo.append_evaluation(D, {**record, "kind": "draft"})
    with pytest.raises(AssistantInputError, match="UNEXPECTED_REASON"):
        evaluation_record(evaluation, kind="proposal", settings_version=1, settings=settings(), assignment_no=1,
                          assignment=ASSIGNMENT, revision=repo.latest_revision(D), simulation_reason="x")
