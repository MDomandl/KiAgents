from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path
import itertools
import os
import shutil
import sqlite3
import tempfile

import pytest

from aktien_oop.assistant.exchange_csv import parse_holdings
from aktien_oop.assistant.holdings import (
    Area, Depot, DepotSettings, HoldingsContent, Position, StrategyAssignment,
)
from aktien_oop.assistant.money import AssistantInputError, Money
from aktien_oop.assistant.repository import (
    DATA_DIR_ENV, REPO_ROOT as STORE_REPO_ROOT, SCHEMA_VERSION, ConcurrentUpdateError, NotFoundError, Repository,
    check_storage_location, default_data_dir,
)

DAY = date(2026, 12, 22)
REPO_ROOT = Path(__file__).resolve().parents[2]


def clock():
    counter = itertools.count()
    return lambda: f"2026-12-23T10:00:{next(counter):02d}+00:00"


@pytest.fixture
def repo(tmp_path):
    with Repository(tmp_path / "assistant.db", clock=clock(), allow_inside_repo=True) as repository:
        repository.create_area(Area("privat", "Privat"))
        repository.create_depot(Depot("depot-a", "privat", "Depot A", "USD"))
        yield repository


def listed(*positions, cash=("1000", "USD"), as_of=DAY):
    return HoldingsContent(as_of, "listed", positions=tuple(Position.from_input(s, Decimal(q)) for s, q in positions),
                           cash=(Money(Decimal(cash[0]), cash[1]),) if cash else ())


def test_migration_from_empty_database_and_reopen_is_idempotent(tmp_path):
    path = tmp_path / "fresh.db"
    with Repository(path, allow_inside_repo=True) as repository:
        assert repository.schema_version() == SCHEMA_VERSION == 2
    with Repository(path, allow_inside_repo=True) as repository:
        assert repository.schema_version() == SCHEMA_VERSION
    raw = sqlite3.connect(path)
    tables = {row[0] for row in raw.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {"areas", "depots", "depot_settings_versions", "strategy_assignments", "holding_revisions",
            "holding_lines"} <= tables
    assert raw.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    raw.close()


def test_newer_schema_is_rejected(tmp_path):
    path = tmp_path / "future.db"
    raw = sqlite3.connect(path)
    raw.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    raw.close()
    with pytest.raises(RuntimeError, match="UNSUPPORTED_SCHEMA_VERSION"):
        Repository(path, allow_inside_repo=True)


def test_default_data_dir_is_outside_the_repository(monkeypatch, tmp_path):
    monkeypatch.delenv(DATA_DIR_ENV, raising=False)
    default = default_data_dir().resolve()
    assert REPO_ROOT not in (default, *default.parents)
    monkeypatch.setenv(DATA_DIR_ENV, str(tmp_path / "custom"))
    assert default_data_dir() == tmp_path / "custom"
    with Repository.open_default(tmp_path / "explicit", allow_inside_repo=True) as repository:
        assert repository.path == tmp_path / "explicit" / "assistant.db"


def test_unknown_holdings_differ_from_explicit_empty(repo):
    assert repo.latest_revision("depot-a") is None
    revision, created = repo.append_revision("depot-a", HoldingsContent(DAY, "explicit_empty"),
                                             origin="manual", expected_predecessor=None)
    assert created and revision.revision_no == 1 and revision.predecessor_no is None
    assert repo.latest_revision("depot-a").content.status == "explicit_empty"
    with pytest.raises(NotFoundError):
        repo.latest_revision("missing")


def test_identical_repeat_is_noop_and_correction_is_new_revision(repo):
    first, created = repo.append_revision("depot-a", listed(("BRK.B", "10")), origin="import",
                                          expected_predecessor=None)
    assert created
    repeat, created = repo.append_revision("depot-a", listed(("BRK-B", "10.0")), origin="import",
                                           expected_predecessor=1)
    assert not created and repeat == first
    corrected, created = repo.append_revision("depot-a", listed(("BRK-B", "12")), origin="manual",
                                              expected_predecessor=1, correction_reason="Tippfehler")
    assert created and corrected.revision_no == 2 and corrected.predecessor_no == 1
    history = repo.revision_history("depot-a")
    assert [r.revision_no for r in history] == [1, 2]
    assert history[0].content.positions[0].quantity == Decimal(10)
    assert history[1].correction_reason == "Tippfehler"


def test_concurrent_revision_is_rejected_between_two_connections(repo):
    repo.append_revision("depot-a", listed(("AAPL", "1")), origin="manual", expected_predecessor=None)
    with Repository(repo.path, allow_inside_repo=True) as other:
        other.append_revision("depot-a", listed(("AAPL", "2")), origin="manual", expected_predecessor=1)
    with pytest.raises(ConcurrentUpdateError) as excinfo:
        repo.append_revision("depot-a", listed(("AAPL", "3")), origin="manual", expected_predecessor=1)
    assert (excinfo.value.expected, excinfo.value.actual) == (1, 2)
    assert repo.latest_revision("depot-a").content.positions[0].quantity == Decimal(2)
    with pytest.raises(ConcurrentUpdateError):
        repo.append_revision("depot-a", listed(("AAPL", "4")), origin="manual", expected_predecessor=None)


def test_interrupted_write_leaves_no_partial_revision(repo):
    def interrupt():
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        repo.append_revision("depot-a", listed(("AAPL", "1"), ("MSFT", "2")), origin="manual",
                             expected_predecessor=None, _after_header=interrupt)
    assert repo.latest_revision("depot-a") is None
    raw = sqlite3.connect(repo.path)
    assert raw.execute("SELECT COUNT(*) FROM holding_lines").fetchone()[0] == 0
    raw.close()
    revision, created = repo.append_revision("depot-a", listed(("AAPL", "1")), origin="manual",
                                             expected_predecessor=None)
    assert created and revision.revision_no == 1


@pytest.mark.parametrize("statement", [
    "UPDATE holding_revisions SET as_of = '2020-01-01'",
    "DELETE FROM holding_revisions",
    "UPDATE holding_lines SET quantity = '99'",
    "DELETE FROM holding_lines",
    "UPDATE depot_settings_versions SET record = '{}'",
    "DELETE FROM strategy_assignments",
    "DELETE FROM depots",
    "DELETE FROM areas",
    "UPDATE depots SET strategy_currency = 'EUR'",
    "UPDATE depots SET area_id = 'other'",
])
def test_append_only_tables_reject_update_and_delete(repo, statement):
    repo.append_revision("depot-a", listed(("AAPL", "1")), origin="manual", expected_predecessor=None)
    repo.assign_strategy(StrategyAssignment("depot-a", "balanced_v2", "2.20.3", DAY), expected_no=None)
    raw = sqlite3.connect(repo.path)
    with pytest.raises(sqlite3.DatabaseError, match="APPEND_ONLY|IMMUTABLE"):
        raw.execute(statement)
    raw.close()


def test_insert_or_replace_cannot_overwrite_history(repo):
    repo.append_revision("depot-a", listed(("AAPL", "1")), origin="manual", expected_predecessor=None)
    raw = sqlite3.connect(repo.path)
    assert raw.execute("PRAGMA recursive_triggers").fetchone()[0] == 0
    for statement in (
        "INSERT OR REPLACE INTO holding_revisions SELECT * FROM holding_revisions",
        "INSERT OR REPLACE INTO holding_lines SELECT * FROM holding_lines",
        "INSERT OR REPLACE INTO depot_settings_versions SELECT * FROM depot_settings_versions",
        "INSERT OR REPLACE INTO depots SELECT * FROM depots",
        "INSERT OR REPLACE INTO areas SELECT * FROM areas",
    ):
        with pytest.raises(sqlite3.DatabaseError, match="APPEND_ONLY"):
            raw.execute(statement)
    raw.close()
    assert repo.latest_revision("depot-a").content.positions[0].quantity == Decimal(1)


def test_rowid_based_replace_is_impossible(repo):
    repo.append_revision("depot-a", listed(("AAPL", "1")), origin="manual", expected_predecessor=None)
    raw = sqlite3.connect(repo.path)
    tables = [row[0] for row in raw.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
    for table in tables:
        with pytest.raises(sqlite3.OperationalError, match="rowid"):
            raw.execute(f"SELECT rowid FROM {table}")
    with pytest.raises(sqlite3.DatabaseError):
        raw.execute("INSERT OR REPLACE INTO holding_lines(rowid, depot_id, revision_no, kind, line_key, symbol, "
                    "quantity) VALUES (1, 'depot-a', 1, 'position', 'MSFT', 'MSFT', '5')")
    raw.close()
    assert [p.symbol for p in repo.latest_revision("depot-a").content.positions] == ["AAPL"]


@pytest.mark.parametrize("origin", ["adoption", "inflow"])
def test_reserved_origins_are_rejected_until_their_contracts_exist(repo, origin):
    with pytest.raises(AssistantInputError) as excinfo:
        repo.append_revision("depot-a", listed(("AAPL", "1")), origin=origin, expected_predecessor=None)
    assert excinfo.value.code == "UNSUPPORTED_REVISION_ORIGIN"


def test_storage_and_backup_inside_repository_are_rejected():
    inside = STORE_REPO_ROOT / "aktien_oop" / "assistant.db"
    with pytest.raises(AssistantInputError) as excinfo:
        Repository(inside)
    assert excinfo.value.code == "DATA_INSIDE_REPOSITORY" and not inside.exists()
    outside = Path(tempfile.mkdtemp(prefix="m330-mr1-"))  # system temp, outside the checkout
    assert STORE_REPO_ROOT not in outside.resolve().parents
    try:
        with Repository(outside / "assistant.db") as real:
            with pytest.raises(AssistantInputError) as excinfo:
                real.backup_to(STORE_REPO_ROOT / "m330-mr1-backup-probe.db")
            assert excinfo.value.code == "DATA_INSIDE_REPOSITORY"
            assert not (STORE_REPO_ROOT / "m330-mr1-backup-probe.db").exists()
            real.backup_to(outside / "backup.db")
    finally:
        shutil.rmtree(outside, ignore_errors=True)
    assert check_storage_location(inside, allow_inside_repo=True) == inside.resolve()
    with pytest.raises(AssistantInputError):  # no implicit exception for any folder in the checkout
        check_storage_location(STORE_REPO_ROOT / ".venv311" / "scratch.db")


@pytest.mark.skipif(os.name != "nt", reason="Windows path spellings")
@pytest.mark.parametrize("spelling", [
    lambda p: "\\\\?\\" + str(p),
    lambda p: str(p).upper(),
    lambda p: str(p).replace("\\", "/"),
    lambda p: str(STORE_REPO_ROOT / "aktien_oop" / ".." / ".venv311" / "scratch.db"),
])
def test_repository_guard_ignores_path_spelling(spelling):
    target = spelling(STORE_REPO_ROOT / ".venv311" / "scratch.db")
    with pytest.raises(AssistantInputError) as excinfo:
        check_storage_location(target)
    assert excinfo.value.code == "DATA_INSIDE_REPOSITORY"
    assert not Path(target).exists()


@pytest.mark.parametrize("table, old, new", [
    ("depot_settings_versions", '"cost_mode":"included"', '"cost_mode":"display_only"'),
    ("holding_revisions", '"raw_symbol":"AAPL"', '"raw_symbol":"MSFT"'),
])
def test_tampered_settings_and_raw_input_are_detected(repo, table, old, new):
    repo.append_revision("depot-a", listed(("AAPL", "1")), origin="manual", expected_predecessor=None)
    raw = sqlite3.connect(repo.path)
    raw.execute(f"DROP TRIGGER {table}_no_update")
    raw.execute(f"UPDATE {table} SET record = replace(record, ?, ?)", (old, new))
    assert raw.total_changes == 1
    raw.commit()
    raw.close()
    with pytest.raises(RuntimeError, match="CORRUPT"):
        repo.settings("depot-a") if table == "depot_settings_versions" else repo.latest_revision("depot-a")


def test_tampered_record_is_detected(repo):
    repo.append_revision("depot-a", listed(("AAPL", "1")), origin="manual", expected_predecessor=None)
    raw = sqlite3.connect(repo.path)
    raw.execute("DROP TRIGGER holding_revisions_no_update")
    raw.execute("UPDATE holding_revisions SET record = replace(record, '\"1\"', '\"9\"')")
    raw.commit()
    raw.close()
    with pytest.raises(RuntimeError, match="CORRUPT_REVISION"):
        repo.latest_revision("depot-a")


def test_same_symbol_in_two_depots_and_areas_stays_separate(repo):
    repo.create_area(Area("kinder", "Kinder"))
    repo.create_depot(Depot("depot-b", "kinder", "Depot A", "USD"))  # same display name, other area
    repo.append_revision("depot-a", listed(("AAPL", "1")), origin="manual", expected_predecessor=None)
    repo.append_revision("depot-b", listed(("AAPL", "7"), cash=("5", "EUR")), origin="manual",
                         expected_predecessor=None)
    assert repo.latest_revision("depot-a").content.positions[0].quantity == Decimal(1)
    b = repo.latest_revision("depot-b").content
    assert b.positions[0].quantity == Decimal(7) and b.cash == (Money(Decimal(5), "EUR"),)
    assert [d.depot_id for d in repo.depots("kinder")] == ["depot-b"]
    assert {d.depot_id for d in repo.depots()} == {"depot-a", "depot-b"}


def test_area_and_depot_identity_rules(repo):
    with pytest.raises(AssistantInputError) as excinfo:
        repo.create_area(Area("privat", "Doppelt"))
    assert excinfo.value.code == "DUPLICATE_ID"
    with pytest.raises(AssistantInputError):
        repo.create_depot(Depot("depot-a", "privat", "Doppelt", "USD"))
    with pytest.raises(NotFoundError):
        repo.create_depot(Depot("depot-x", "unbekannt", "X", "USD"))
    repo.rename_depot("depot-a", "Hauptdepot")
    repo.rename_area("privat", "Privatvermögen")
    repo.set_display_currency("depot-a", "USD")
    depot = repo.depot("depot-a")
    assert (depot.name, depot.display_currency, depot.strategy_currency) == ("Hauptdepot", "USD", "USD")
    assert repo.areas()[0].name == "Privatvermögen"
    with pytest.raises(AssistantInputError):
        repo.set_display_currency("depot-a", "euro")


def test_settings_are_versioned_with_compare_and_swap(repo):
    assert repo.settings("depot-a") == (1, DepotSettings())
    changed = DepotSettings(fee_bps=Decimal(10), slippage_bps=Decimal(5), cost_mode="display_only")
    assert repo.update_settings("depot-a", changed, expected_version=1) == 2
    assert repo.update_settings("depot-a", changed, expected_version=2) == 2  # identical: no new version
    with pytest.raises(ConcurrentUpdateError):
        repo.update_settings("depot-a", DepotSettings(), expected_version=1)
    assert repo.settings("depot-a") == (2, changed)


def test_strategy_assignment_is_dated_and_deliberate(repo):
    first = StrategyAssignment("depot-a", "balanced_v2", "2.20.3", date(2026, 12, 1))
    assert repo.assign_strategy(first, expected_no=None) == 1
    with pytest.raises(ConcurrentUpdateError):
        repo.assign_strategy(first, expected_no=None)
    with pytest.raises(AssistantInputError) as excinfo:
        repo.assign_strategy(StrategyAssignment("depot-a", "balanced_v2", "2.20.3", date(2026, 11, 1)),
                             expected_no=1)
    assert excinfo.value.code == "ASSIGNMENT_BEFORE_PREVIOUS"
    assert [n for n, _ in repo.strategy_assignments("depot-a")] == [1]


def test_csv_import_then_identical_reimport_is_noop(repo):
    text = ("format=aktien_oop.holdings.v1\nholdings_status=listed\nas_of=2026-12-22\ncurrency=USD\n"
            "type,symbol,quantity,amount,currency,settlement_currency\n"
            "position,BRK.B,10,,,EUR\nposition,SXR8.DE,3,,,EUR\ncash,,,250.75,USD,\n")
    content = parse_holdings(text, strategy_currency=repo.depot("depot-a").strategy_currency)
    _, created = repo.append_revision("depot-a", content, origin="import", expected_predecessor=None)
    assert created
    _, created = repo.append_revision("depot-a", parse_holdings(text, strategy_currency="USD"), origin="import",
                                      expected_predecessor=1)
    assert not created
    stored = repo.latest_revision("depot-a").content
    assert [p.symbol for p in stored.positions] == ["BRK-B", "SXR8.DE"]
    assert stored.positions[0].settlement_currency == "EUR"


def test_backup_copies_complete_state(repo, tmp_path):
    repo.append_revision("depot-a", listed(("AAPL", "1")), origin="manual", expected_predecessor=None)
    repo.backup_to(tmp_path / "backup.db")
    with Repository(tmp_path / "backup.db", allow_inside_repo=True) as copy:
        assert copy.latest_revision("depot-a").content == repo.latest_revision("depot-a").content
