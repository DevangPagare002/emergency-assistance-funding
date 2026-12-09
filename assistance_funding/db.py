"""SQLite storage setup and transaction boundaries."""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

DEFAULT_DB_PATH = Path("data") / "funding.sqlite3"

# Matches the storage contract in SPEC.md, section 3.
SCHEMA = """
CREATE TABLE IF NOT EXISTS nonprofit (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL CHECK (length(trim(name)) > 0)
) STRICT;

CREATE TABLE IF NOT EXISTS staff (
    id TEXT PRIMARY KEY,
    nonprofit_id TEXT NOT NULL REFERENCES nonprofit(id),
    name TEXT NOT NULL CHECK (length(trim(name)) > 0),
    role TEXT NOT NULL CHECK (role IN ('case_worker', 'program_manager', 'finance_staff')),
    UNIQUE (nonprofit_id, id)
) STRICT;

CREATE TABLE IF NOT EXISTS participant (
    id TEXT PRIMARY KEY,
    nonprofit_id TEXT NOT NULL REFERENCES nonprofit(id),
    name TEXT NOT NULL CHECK (length(trim(name)) > 0),
    UNIQUE (nonprofit_id, id)
) STRICT;

CREATE TABLE IF NOT EXISTS fund (
    id TEXT PRIMARY KEY,
    nonprofit_id TEXT NOT NULL REFERENCES nonprofit(id),
    name TEXT NOT NULL CHECK (length(trim(name)) > 0),
    description TEXT,
    allocation_cents INTEGER NOT NULL CHECK (allocation_cents BETWEEN 0 AND 9007199254740991),
    UNIQUE (nonprofit_id, id)
) STRICT;

CREATE TABLE IF NOT EXISTS request (
    id TEXT PRIMARY KEY,
    nonprofit_id TEXT NOT NULL REFERENCES nonprofit(id),
    participant_id TEXT NOT NULL,
    fund_id TEXT NOT NULL,
    purpose TEXT NOT NULL CHECK (purpose = trim(purpose) AND length(purpose) BETWEEN 1 AND 500),
    amount_cents INTEGER NOT NULL CHECK (amount_cents BETWEEN 1 AND 9007199254740991),
    status TEXT NOT NULL DEFAULT 'Pending' CHECK (status IN ('Pending','Approved','Rejected','Paid')),
    retry_key TEXT NOT NULL CHECK (length(retry_key) BETWEEN 1 AND 128 AND retry_key = trim(retry_key)),
    submitted_by_staff_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    decided_by TEXT,
    decided_at TEXT,
    paid_by TEXT,
    paid_at TEXT,
    UNIQUE (nonprofit_id, submitted_by_staff_id, retry_key),
    FOREIGN KEY (nonprofit_id, participant_id) REFERENCES participant(nonprofit_id, id),
    FOREIGN KEY (nonprofit_id, fund_id) REFERENCES fund(nonprofit_id, id),
    FOREIGN KEY (nonprofit_id, submitted_by_staff_id) REFERENCES staff(nonprofit_id, id),
    FOREIGN KEY (nonprofit_id, decided_by) REFERENCES staff(nonprofit_id, id),
    FOREIGN KEY (nonprofit_id, paid_by) REFERENCES staff(nonprofit_id, id),
    CHECK ((decided_by IS NOT NULL) = (status <> 'Pending')),
    CHECK ((decided_at IS NOT NULL) = (status <> 'Pending')),
    CHECK ((paid_by IS NOT NULL) = (status = 'Paid')),
    CHECK ((paid_at IS NOT NULL) = (status = 'Paid'))
) STRICT;

CREATE INDEX IF NOT EXISTS request_by_status ON request(nonprofit_id, status, id);
CREATE INDEX IF NOT EXISTS request_by_fund ON request(nonprofit_id, fund_id, status);
CREATE INDEX IF NOT EXISTS request_by_participant ON request(nonprofit_id, participant_id, id);
"""


@contextmanager
def open_database(path: Path | str = DEFAULT_DB_PATH) -> Iterator[sqlite3.Connection]:
    """Open a configured connection and close it when the caller is done."""
    connection = sqlite3.connect(path, timeout=5.0, isolation_level=None)
    try:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA journal_mode = WAL")
        yield connection
    finally:
        connection.close()


@contextmanager
def write_transaction(connection: sqlite3.Connection) -> Iterator[None]:
    """Reserve the write lock before reading any state used by the write."""
    connection.execute("BEGIN IMMEDIATE")
    try:
        yield
        connection.commit()
    except BaseException:
        connection.rollback()
        raise


def initialize_schema(connection: sqlite3.Connection) -> None:
    """Create missing tables and indexes without replacing existing records."""
    with write_transaction(connection):
        for statement in SCHEMA.strip().rstrip(";").split(";"):
            connection.execute(statement)
