"""SQLite repository for the assistant (R2).

Local file, stdlib ``sqlite3`` only. Revisions, settings versions and
strategy assignments are append-only, enforced by triggers. Writes use
``BEGIN IMMEDIATE`` and compare the expected predecessor (compare-and-swap),
so a concurrent writer is rejected instead of silently overwritten. The
schema is versioned with ``PRAGMA user_version`` and migrated forward only.
"""

from contextlib import contextmanager
from datetime import date, datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
from typing import Callable

from .holdings import (
    RESERVED_ORIGINS, Area, Depot, DepotSettings, HoldingsContent, HoldingsRevision, StrategyAssignment,
    canonical_json, display_name, identifier,
)
from .money import AssistantInputError, currency

DATA_DIR_ENV = "AKTIEN_OOP_ASSISTANT_DATA_DIR"
DB_NAME = "assistant.db"
# Real holdings never belong into the repository (M-26). Synthetic demo or
# test data inside the checkout must opt in with allow_inside_repo=True.
REPO_ROOT = Path(__file__).resolve().parents[2]


class ConcurrentUpdateError(RuntimeError):
    """The expected predecessor is no longer current; reload and retry."""

    def __init__(self, depot_id: str, expected, actual):
        self.depot_id, self.expected, self.actual = depot_id, expected, actual
        super().__init__(f"CONCURRENT_UPDATE: depot {depot_id} expected {expected}, current {actual}")


class NotFoundError(LookupError):
    pass


def default_data_dir() -> Path:
    """User data lives outside the repository by default (M-26)."""
    override = os.environ.get(DATA_DIR_ENV)
    if override:
        return Path(override)
    base = os.environ.get("LOCALAPPDATA")
    if base:
        return Path(base) / "aktien_oop_assistant"
    return Path.home() / ".local" / "share" / "aktien_oop_assistant"


def _inside_repository(path: Path) -> bool:
    """Compare directory identity, not spelling: robust against ``\\\\?\\`` prefixes,
    case, 8.3 names and links (MR1-09). The target itself may not exist yet."""
    candidate = Path(os.path.abspath(path))
    for ancestor in (candidate, *candidate.parents):
        try:
            if ancestor.exists() and os.path.samefile(ancestor, REPO_ROOT):
                return True
        except OSError:
            continue
    return False


def check_storage_location(path: Path | str, *, allow_inside_repo: bool = False) -> Path:
    resolved = Path(path).resolve()
    if not allow_inside_repo and (_inside_repository(Path(path)) or _inside_repository(resolved)):
        raise AssistantInputError("DATA_INSIDE_REPOSITORY", "data_dir", str(resolved))
    return resolved


def _sha(text: str) -> str:
    return sha256(text.encode("utf-8")).hexdigest()


_APPEND_ONLY = ("depot_settings_versions", "strategy_assignments", "holding_revisions", "holding_lines")
# All tables are WITHOUT ROWID, so their primary key is the only uniqueness
# constraint. A BEFORE INSERT trigger rejects any insert that would hit an
# existing key, so INSERT OR REPLACE cannot delete history even when
# recursive triggers are off (MR1-07).
_INSERT_KEYS = {
    "areas": ("area_id",),
    "depots": ("depot_id",),
    "depot_settings_versions": ("depot_id", "version_no"),
    "strategy_assignments": ("depot_id", "assignment_no"),
    "holding_revisions": ("depot_id", "revision_no"),
    "holding_lines": ("depot_id", "revision_no", "kind", "line_key"),
}

_MIGRATIONS = (
    # v1: areas, depots, settings, strategy assignment, holdings revisions.
    """
    CREATE TABLE areas (
        area_id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        owner_id TEXT
    ) WITHOUT ROWID;
    CREATE TABLE depots (
        depot_id TEXT PRIMARY KEY,
        area_id TEXT NOT NULL REFERENCES areas(area_id),
        name TEXT NOT NULL,
        strategy_currency TEXT NOT NULL,
        display_currency TEXT NOT NULL,
        owner_id TEXT
    ) WITHOUT ROWID;
    CREATE TABLE depot_settings_versions (
        depot_id TEXT NOT NULL REFERENCES depots(depot_id),
        version_no INTEGER NOT NULL CHECK (version_no >= 1),
        record TEXT NOT NULL,
        record_sha256 TEXT NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY (depot_id, version_no)
    ) WITHOUT ROWID;
    CREATE TABLE strategy_assignments (
        depot_id TEXT NOT NULL REFERENCES depots(depot_id),
        assignment_no INTEGER NOT NULL CHECK (assignment_no >= 1),
        strategy_id TEXT NOT NULL,
        strategy_version TEXT NOT NULL,
        valid_from TEXT NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY (depot_id, assignment_no)
    ) WITHOUT ROWID;
    CREATE TABLE holding_revisions (
        depot_id TEXT NOT NULL REFERENCES depots(depot_id),
        revision_no INTEGER NOT NULL CHECK (revision_no >= 1),
        predecessor_no INTEGER,
        as_of TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('explicit_empty', 'listed')),
        origin TEXT NOT NULL,
        correction_reason TEXT,
        record TEXT NOT NULL,
        record_sha256 TEXT NOT NULL,
        content_sha256 TEXT NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY (depot_id, revision_no),
        CHECK ((revision_no = 1 AND predecessor_no IS NULL) OR predecessor_no = revision_no - 1)
    ) WITHOUT ROWID;
    CREATE TABLE holding_lines (
        depot_id TEXT NOT NULL,
        revision_no INTEGER NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('position', 'cash')),
        line_key TEXT NOT NULL,
        symbol TEXT,
        quantity TEXT,
        amount TEXT,
        currency TEXT,
        settlement_currency TEXT,
        PRIMARY KEY (depot_id, revision_no, kind, line_key),
        CHECK ((kind = 'position' AND line_key = symbol) OR (kind = 'cash' AND line_key = currency)),
        FOREIGN KEY (depot_id, revision_no) REFERENCES holding_revisions(depot_id, revision_no)
    ) WITHOUT ROWID;
    CREATE TRIGGER areas_no_delete BEFORE DELETE ON areas
        BEGIN SELECT RAISE(ABORT, 'APPEND_ONLY: areas'); END;
    CREATE TRIGGER areas_fixed_id BEFORE UPDATE OF area_id ON areas
        BEGIN SELECT RAISE(ABORT, 'IMMUTABLE: area_id'); END;
    CREATE TRIGGER depots_no_delete BEFORE DELETE ON depots
        BEGIN SELECT RAISE(ABORT, 'APPEND_ONLY: depots'); END;
    CREATE TRIGGER depots_fixed BEFORE UPDATE OF depot_id, area_id, strategy_currency ON depots
        BEGIN SELECT RAISE(ABORT, 'IMMUTABLE: depot identity'); END;
    """
    + "".join(
        f"""
    CREATE TRIGGER {table}_no_update BEFORE UPDATE ON {table}
        BEGIN SELECT RAISE(ABORT, 'APPEND_ONLY: {table}'); END;
    CREATE TRIGGER {table}_no_delete BEFORE DELETE ON {table}
        BEGIN SELECT RAISE(ABORT, 'APPEND_ONLY: {table}'); END;
    """ for table in _APPEND_ONLY)
    + "".join(
        f"""
    CREATE TRIGGER {table}_no_replace BEFORE INSERT ON {table}
        WHEN EXISTS (SELECT 1 FROM {table} WHERE {' AND '.join(f'{k} = NEW.{k}' for k in keys)})
        BEGIN SELECT RAISE(ABORT, 'APPEND_ONLY: {table} key exists'); END;
    """ for table, keys in _INSERT_KEYS.items())
    ,
)
SCHEMA_VERSION = len(_MIGRATIONS)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


class Repository:
    """Single-file store. One instance per connection; not shared across threads."""

    def __init__(self, path: Path | str, *, clock: Callable[[], str] = _utc_now, allow_inside_repo: bool = False):
        self.path = check_storage_location(path, allow_inside_repo=allow_inside_repo)
        self._allow_inside_repo = allow_inside_repo
        self._clock = clock
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path, isolation_level=None, timeout=5.0)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys = ON")
        self._db.execute("PRAGMA journal_mode = WAL")
        self._db.execute("PRAGMA synchronous = FULL")
        self._migrate()

    @classmethod
    def open_default(cls, data_dir: Path | str | None = None, **kwargs) -> "Repository":
        return cls((Path(data_dir) if data_dir else default_data_dir()) / DB_NAME, **kwargs)

    def close(self):
        self._db.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # -- infrastructure -------------------------------------------------
    @contextmanager
    def _write(self):
        self._db.execute("BEGIN IMMEDIATE")
        try:
            yield self._db
            self._db.execute("COMMIT")
        except BaseException:
            if self._db.in_transaction:
                self._db.execute("ROLLBACK")
            raise

    def _migrate(self):
        for version in range(SCHEMA_VERSION):
            with self._write() as db:
                # Re-read under the write lock: a concurrent first open may have migrated already.
                current = db.execute("PRAGMA user_version").fetchone()[0]
                if current > SCHEMA_VERSION:
                    raise RuntimeError(f"UNSUPPORTED_SCHEMA_VERSION: {current} > {SCHEMA_VERSION}")
                if current > version:
                    continue
                for statement in _split_sql(_MIGRATIONS[version]):
                    db.execute(statement)
                db.execute(f"PRAGMA user_version = {version + 1}")
        current = self._db.execute("PRAGMA user_version").fetchone()[0]
        if current != SCHEMA_VERSION:
            raise RuntimeError(f"UNSUPPORTED_SCHEMA_VERSION: {current} > {SCHEMA_VERSION}")

    def schema_version(self) -> int:
        return self._db.execute("PRAGMA user_version").fetchone()[0]

    def backup_to(self, target: Path | str):
        destination = sqlite3.connect(check_storage_location(target, allow_inside_repo=self._allow_inside_repo))
        try:
            self._db.backup(destination)
        finally:
            destination.close()

    # -- areas and depots (S-01) ----------------------------------------
    def create_area(self, area: Area) -> Area:
        with self._write() as db:
            try:
                db.execute("INSERT INTO areas(area_id, name) VALUES (?, ?)", (area.area_id, area.name))
            except sqlite3.IntegrityError:
                raise AssistantInputError("DUPLICATE_ID", "area_id", area.area_id) from None
        return area

    def rename_area(self, area_id: str, name: str):
        with self._write() as db:
            if db.execute("UPDATE areas SET name = ? WHERE area_id = ?",
                          (display_name(name), identifier(area_id, "area_id"))).rowcount != 1:
                raise NotFoundError(area_id)

    def areas(self) -> list[Area]:
        return [Area(r["area_id"], r["name"]) for r in
                self._db.execute("SELECT area_id, name FROM areas ORDER BY name, area_id")]

    def create_depot(self, depot: Depot, settings: DepotSettings | None = None) -> Depot:
        with self._write() as db:
            if db.execute("SELECT 1 FROM areas WHERE area_id = ?", (depot.area_id,)).fetchone() is None:
                raise NotFoundError(depot.area_id)
            try:
                db.execute("INSERT INTO depots(depot_id, area_id, name, strategy_currency, display_currency) "
                           "VALUES (?, ?, ?, ?, ?)", (depot.depot_id, depot.area_id, depot.name,
                                                      depot.strategy_currency, depot.display_currency))
            except sqlite3.IntegrityError:
                raise AssistantInputError("DUPLICATE_ID", "depot_id", depot.depot_id) from None
            self._insert_settings(db, depot.depot_id, 1, settings or DepotSettings())
        return depot

    def rename_depot(self, depot_id: str, name: str):
        with self._write() as db:
            if db.execute("UPDATE depots SET name = ? WHERE depot_id = ?",
                          (display_name(name), identifier(depot_id, "depot_id"))).rowcount != 1:
                raise NotFoundError(depot_id)

    def set_display_currency(self, depot_id: str, display_currency: str):
        currency(display_currency, "display_currency")
        with self._write() as db:
            if db.execute("UPDATE depots SET display_currency = ? WHERE depot_id = ?",
                          (display_currency, depot_id)).rowcount != 1:
                raise NotFoundError(depot_id)

    def depot(self, depot_id: str) -> Depot:
        row = self._db.execute("SELECT * FROM depots WHERE depot_id = ?", (depot_id,)).fetchone()
        if row is None:
            raise NotFoundError(depot_id)
        return Depot(row["depot_id"], row["area_id"], row["name"], row["strategy_currency"], row["display_currency"])

    def depots(self, area_id: str | None = None) -> list[Depot]:
        query, args = "SELECT * FROM depots", ()
        if area_id is not None:
            query, args = query + " WHERE area_id = ?", (area_id,)
        return [Depot(r["depot_id"], r["area_id"], r["name"], r["strategy_currency"], r["display_currency"])
                for r in self._db.execute(query + " ORDER BY name, depot_id", args)]

    # -- settings ---------------------------------------------------------
    def _insert_settings(self, db, depot_id, version_no, settings: DepotSettings):
        record = canonical_json(settings.as_record())
        db.execute("INSERT INTO depot_settings_versions(depot_id, version_no, record, record_sha256, created_at) "
                   "VALUES (?, ?, ?, ?, ?)", (depot_id, version_no, record, _sha(record), self._clock()))

    @staticmethod
    def _checked_record(row, label) -> dict:
        if _sha(row["record"]) != row["record_sha256"]:
            raise RuntimeError(f"CORRUPT_RECORD: {label}")
        return json.loads(row["record"])

    def settings(self, depot_id: str) -> tuple[int, DepotSettings]:
        row = self._db.execute("SELECT version_no, record, record_sha256 FROM depot_settings_versions "
                               "WHERE depot_id = ? ORDER BY version_no DESC LIMIT 1", (depot_id,)).fetchone()
        if row is None:
            raise NotFoundError(depot_id)
        record = self._checked_record(row, f"settings {depot_id}#{row['version_no']}")
        return row["version_no"], DepotSettings.from_record(record)

    def update_settings(self, depot_id: str, settings: DepotSettings, *, expected_version: int) -> int:
        with self._write() as db:
            row = db.execute("SELECT MAX(version_no) FROM depot_settings_versions WHERE depot_id = ?",
                             (depot_id,)).fetchone()
            if row[0] is None:
                raise NotFoundError(depot_id)
            if row[0] != expected_version:
                raise ConcurrentUpdateError(depot_id, expected_version, row[0])
            current = self._checked_record(
                db.execute("SELECT record, record_sha256 FROM depot_settings_versions WHERE depot_id = ? "
                           "AND version_no = ?", (depot_id, row[0])).fetchone(), f"settings {depot_id}#{row[0]}")
            if current == settings.as_record():
                return row[0]
            self._insert_settings(db, depot_id, row[0] + 1, settings)
            return row[0] + 1

    # -- strategy assignment (dated, deliberate change only) ---------------
    def assign_strategy(self, assignment: StrategyAssignment, *, expected_no: int | None) -> int:
        with self._write() as db:
            self._require_depot(db, assignment.depot_id)
            latest = db.execute("SELECT MAX(assignment_no) FROM strategy_assignments WHERE depot_id = ?",
                                (assignment.depot_id,)).fetchone()[0]
            if latest != expected_no:
                raise ConcurrentUpdateError(assignment.depot_id, expected_no, latest)
            if latest is not None:
                previous = db.execute("SELECT valid_from FROM strategy_assignments WHERE depot_id = ? "
                                      "AND assignment_no = ?", (assignment.depot_id, latest)).fetchone()[0]
                if assignment.valid_from < date.fromisoformat(previous):
                    raise AssistantInputError("ASSIGNMENT_BEFORE_PREVIOUS", "valid_from", previous)
            number = (latest or 0) + 1
            db.execute("INSERT INTO strategy_assignments VALUES (?, ?, ?, ?, ?, ?)",
                       (assignment.depot_id, number, assignment.strategy_id, assignment.strategy_version,
                        assignment.valid_from.isoformat(), self._clock()))
            return number

    def strategy_assignments(self, depot_id: str) -> list[tuple[int, StrategyAssignment]]:
        return [(r["assignment_no"], StrategyAssignment(r["depot_id"], r["strategy_id"], r["strategy_version"],
                                                        date.fromisoformat(r["valid_from"])))
                for r in self._db.execute("SELECT * FROM strategy_assignments WHERE depot_id = ? "
                                          "ORDER BY assignment_no", (depot_id,))]

    # -- holdings revisions ---------------------------------------------
    @staticmethod
    def _require_depot(db, depot_id):
        if db.execute("SELECT 1 FROM depots WHERE depot_id = ?", (depot_id,)).fetchone() is None:
            raise NotFoundError(depot_id)

    def append_revision(self, depot_id: str, content: HoldingsContent, *, origin: str,
                        expected_predecessor: int | None, correction_reason: str | None = None,
                        _after_header: Callable[[], None] | None = None) -> tuple[HoldingsRevision, bool]:
        """Append a new revision. Returns ``(revision, created)``.

        An identical repeat of the current state is a no-op and returns the
        current revision with ``created=False``. A changed predecessor raises
        ``ConcurrentUpdateError``. ``_after_header`` is a test hook that runs
        inside the transaction to simulate an interruption.
        """
        if not isinstance(content, HoldingsContent):
            raise AssistantInputError("INVALID_HOLDINGS", "content")
        if origin in RESERVED_ORIGINS:
            # Adoption and inflow revisions need their own contracts (MR8).
            raise AssistantInputError("UNSUPPORTED_REVISION_ORIGIN", "origin", origin)
        with self._write() as db:
            self._require_depot(db, depot_id)
            latest = db.execute("SELECT MAX(revision_no) FROM holding_revisions WHERE depot_id = ?",
                                (depot_id,)).fetchone()[0]
            if latest != expected_predecessor:
                raise ConcurrentUpdateError(depot_id, expected_predecessor, latest)
            if latest is not None:
                current = self._load_revision(db, depot_id, latest)
                if current.content_sha256 == content.content_hash():
                    return current, False
            revision = HoldingsRevision(depot_id, (latest or 0) + 1, content, origin, latest, self._clock(),
                                        correction_reason)
            record = canonical_json(content.as_record())
            db.execute("INSERT INTO holding_revisions(depot_id, revision_no, predecessor_no, as_of, status, origin, "
                       "correction_reason, record, record_sha256, content_sha256, created_at) "
                       "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (depot_id, revision.revision_no, latest, content.as_of.isoformat(), content.status,
                        origin, correction_reason, record, _sha(record), revision.content_sha256,
                        revision.created_at))
            if _after_header is not None:
                _after_header()
            for position in content.positions:
                db.execute("INSERT INTO holding_lines(depot_id, revision_no, kind, line_key, symbol, quantity, "
                           "settlement_currency) VALUES (?, ?, 'position', ?, ?, ?, ?)",
                           (depot_id, revision.revision_no, position.symbol, position.symbol, str(position.quantity),
                            position.settlement_currency))
            for money in content.cash:
                db.execute("INSERT INTO holding_lines(depot_id, revision_no, kind, line_key, amount, currency) "
                           "VALUES (?, ?, 'cash', ?, ?, ?)", (depot_id, revision.revision_no, money.currency,
                                                             str(money.amount), money.currency))
            return revision, True

    def _load_revision(self, db, depot_id, revision_no) -> HoldingsRevision:
        row = db.execute("SELECT * FROM holding_revisions WHERE depot_id = ? AND revision_no = ?",
                         (depot_id, revision_no)).fetchone()
        if row is None:
            raise NotFoundError(f"{depot_id}#{revision_no}")
        if _sha(row["record"]) != row["record_sha256"]:
            raise RuntimeError(f"CORRUPT_REVISION: {depot_id}#{revision_no}")
        content = HoldingsContent.from_record(json.loads(row["record"]))
        if content.content_hash() != row["content_sha256"] or content.record_hash() != row["record_sha256"]:
            raise RuntimeError(f"CORRUPT_REVISION: {depot_id}#{revision_no}")
        return HoldingsRevision(row["depot_id"], row["revision_no"], content, row["origin"], row["predecessor_no"],
                                row["created_at"], row["correction_reason"], row["content_sha256"])

    def latest_revision(self, depot_id: str) -> HoldingsRevision | None:
        """``None`` means the holdings are unknown, which differs from an explicit empty depot."""
        self._require_depot(self._db, depot_id)
        latest = self._db.execute("SELECT MAX(revision_no) FROM holding_revisions WHERE depot_id = ?",
                                  (depot_id,)).fetchone()[0]
        return None if latest is None else self._load_revision(self._db, depot_id, latest)

    def revision(self, depot_id: str, revision_no: int) -> HoldingsRevision:
        return self._load_revision(self._db, depot_id, revision_no)

    def revision_history(self, depot_id: str) -> list[HoldingsRevision]:
        numbers = [r[0] for r in self._db.execute("SELECT revision_no FROM holding_revisions WHERE depot_id = ? "
                                                   "ORDER BY revision_no", (depot_id,))]
        return [self._load_revision(self._db, depot_id, n) for n in numbers]


def _split_sql(script: str) -> list[str]:
    """Split a migration into statements; trigger bodies contain inner semicolons."""
    statements, buffer = [], []
    for line in script.strip().splitlines():
        buffer.append(line)
        text = "\n".join(buffer).strip()
        if text.endswith(";") and sqlite3.complete_statement(text):
            statements.append(text)
            buffer = []
    if "\n".join(buffer).strip():
        raise RuntimeError("INCOMPLETE_MIGRATION")
    return statements
