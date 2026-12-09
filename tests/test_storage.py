import sqlite3
from pathlib import Path
from tempfile import NamedTemporaryFile

import pytest

from assistance_funding.db import initialize_schema, open_database, write_transaction
from assistance_funding.seed import reset_database

CREATED_AT = "2026-12-09T12:00:00Z"
INSERT_REQUEST = """
    INSERT INTO request (
        id, nonprofit_id, participant_id, fund_id, purpose, amount_cents,
        retry_key, submitted_by_staff_id, created_at, status,
        decided_by, decided_at, paid_by, paid_at
    ) VALUES (
        :id, :nonprofit_id, :participant_id, :fund_id, :purpose, :amount_cents,
        :retry_key, :submitted_by_staff_id, :created_at, :status,
        :decided_by, :decided_at, :paid_by, :paid_at
    )
"""


@pytest.fixture
def database_path():
    with NamedTemporaryFile(suffix=".sqlite3", delete=False) as file:
        path = Path(file.name)
    try:
        reset_database(path)
        yield path
    finally:
        path.unlink()


def insert_request(connection, **overrides):
    connection.execute(
        INSERT_REQUEST,
        {
            "id": "request-1",
            "nonprofit_id": "community-bridge",
            "participant_id": "bridge-maya",
            "fund_id": "bridge-housing",
            "purpose": "Rent",
            "amount_cents": 30_000,
            "retry_key": "request-key",
            "submitted_by_staff_id": "bridge-case",
            "created_at": CREATED_AT,
            "status": "Pending",
            "decided_by": None,
            "decided_at": None,
            "paid_by": None,
            "paid_at": None,
            **overrides,
        },
    )


def snapshot(path):
    with open_database(path) as connection:
        return tuple(
            [tuple(row) for row in connection.execute(query)]
            for query in (
                "SELECT * FROM nonprofit ORDER BY id",
                "SELECT * FROM staff ORDER BY id",
                "SELECT * FROM participant ORDER BY id",
                "SELECT * FROM fund ORDER BY id",
                "SELECT * FROM request ORDER BY id",
            )
        )


def test_reset_restores_identical_fixtures(database_path):
    baseline = snapshot(database_path)
    nonprofits, staff, participants, funds, requests = baseline
    assert len(nonprofits) == 2
    assert requests == []
    for nonprofit_id, _ in nonprofits:
        assert {row[3] for row in staff if row[1] == nonprofit_id} == {
            "case_worker", "program_manager", "finance_staff"
        }
        assert any(row[1] == nonprofit_id for row in participants)
        assert any(row[1] == nonprofit_id for row in funds)

    with open_database(database_path) as connection, write_transaction(connection):
        insert_request(connection)
        connection.execute("UPDATE fund SET allocation_cents = ?", (0,))

    reset_database(database_path)
    assert snapshot(database_path) == baseline
    reset_database(database_path)
    assert snapshot(database_path) == baseline


def test_committed_request_survives_reopen_and_schema_setup(database_path):
    with open_database(database_path) as connection, write_transaction(connection):
        insert_request(connection)

    with open_database(database_path) as connection:
        assert connection.isolation_level is None
        assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert connection.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
        initialize_schema(connection)
        row = connection.execute(
            "SELECT status, amount_cents FROM request WHERE id = ?", ("request-1",)
        ).fetchone()
        assert tuple(row) == ("Pending", 30_000)


@pytest.mark.parametrize(
    "overrides",
    [
        {"amount_cents": 0},
        {"amount_cents": -1},
        {"amount_cents": 1.5},
        {"amount_cents": 9_007_199_254_740_992},
        {"purpose": " "},
        {"status": "Cancelled"},
        {"status": "Approved", "decided_by": "bridge-manager"},
        {"status": "Paid", "decided_by": "bridge-manager", "decided_at": CREATED_AT},
        {"participant_id": "harbor-lee"},
        {"fund_id": "harbor-utilities"},
        {"submitted_by_staff_id": "harbor-case"},
        {"status": "Rejected", "decided_by": "harbor-manager", "decided_at": CREATED_AT},
        {
            "status": "Paid", "decided_by": "bridge-manager", "decided_at": CREATED_AT,
            "paid_by": "harbor-finance", "paid_at": CREATED_AT,
        },
    ],
)
def test_database_rejects_invalid_request_rows(database_path, overrides):
    with open_database(database_path) as connection:
        with pytest.raises(sqlite3.IntegrityError), write_transaction(connection):
            insert_request(connection, **overrides)
        assert connection.execute("SELECT count(*) FROM request").fetchone()[0] == 0


def test_invalid_second_write_rolls_back_first_write(database_path):
    with open_database(database_path) as connection:
        with pytest.raises(sqlite3.IntegrityError), write_transaction(connection):
            insert_request(connection)
            insert_request(connection, id="request-2")

    with open_database(database_path) as connection:
        assert connection.execute("SELECT count(*) FROM request").fetchone()[0] == 0


def test_database_rejects_invalid_staff_role_and_fund_allocation(database_path):
    with open_database(database_path) as connection:
        with pytest.raises(sqlite3.IntegrityError), write_transaction(connection):
            connection.execute("UPDATE staff SET role = ?", ("admin",))
        with pytest.raises(sqlite3.IntegrityError), write_transaction(connection):
            connection.execute("UPDATE fund SET allocation_cents = ?", (-1,))
