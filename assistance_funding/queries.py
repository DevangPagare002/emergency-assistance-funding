"""Parameterized SQL scoped to the current nonprofit."""

from sqlite3 import Connection

from .errors import not_found

REQUEST_COLUMNS = """
    id, participant_id, fund_id, purpose, amount_cents, status,
    submitted_by_staff_id, created_at, decided_by, decided_at, paid_by, paid_at
"""
# Each fragment is fixed. A caller's filter values are always bound parameters.
REFERENCE_QUERIES = {
    "participant_id": "SELECT 1 FROM participant WHERE nonprofit_id = ? AND id = ?",
    "fund_id": "SELECT 1 FROM fund WHERE nonprofit_id = ? AND id = ?",
    "submitted_by_staff_id": "SELECT 1 FROM staff WHERE nonprofit_id = ? AND id = ?",
}
FILTER_CLAUSES = {
    "status": "status = ?",
    "participant_id": "participant_id = ?",
    "fund_id": "fund_id = ?",
    "submitted_by_staff_id": "submitted_by_staff_id = ?",
}


class FundingQueries:
    def __init__(self, connection: Connection, nonprofit_id: str):
        self.connection = connection
        self.nonprofit_id = nonprofit_id

    def list_participants(self) -> list[dict]:
        rows = self.connection.execute(
            "SELECT id, name FROM participant WHERE nonprofit_id = ? ORDER BY id",
            (self.nonprofit_id,),
        )
        return [dict(row) for row in rows]

    def list_funds(self) -> list[dict]:
        rows = self.connection.execute(
            "SELECT id, name, description, allocation_cents FROM fund WHERE nonprofit_id = ? ORDER BY id",
            (self.nonprofit_id,),
        )
        return [dict(row) for row in rows]

    def require_references(self, references: dict) -> None:
        for field, sql in REFERENCE_QUERIES.items():
            if field in references:
                row = self.connection.execute(sql, (self.nonprofit_id, references[field])).fetchone()
                if row is None:
                    raise not_found()

    def list_requests(self, filters: dict) -> list[dict]:
        clauses = ["nonprofit_id = ?"]
        values = [self.nonprofit_id]
        for field, value in filters.items():
            clauses.append(FILTER_CLAUSES[field])
            values.append(value)
        where = " AND ".join(clauses)
        rows = self.connection.execute(
            f"SELECT {REQUEST_COLUMNS} FROM request WHERE {where} ORDER BY id", values
        )
        return [dict(row) for row in rows]

    def get_request(self, request_id: str) -> dict:
        row = self.connection.execute(
            f"SELECT {REQUEST_COLUMNS} FROM request WHERE nonprofit_id = ? AND id = ?",
            (self.nonprofit_id, request_id),
        ).fetchone()
        if row is None:
            raise not_found()
        return dict(row)

    def find_submission(self, staff_id: str, retry_key: str) -> dict | None:
        row = self.connection.execute(
            f"""SELECT {REQUEST_COLUMNS} FROM request
                WHERE nonprofit_id = ? AND submitted_by_staff_id = ? AND retry_key = ?""",
            (self.nonprofit_id, staff_id, retry_key),
        ).fetchone()
        return dict(row) if row is not None else None

    def insert_request(self, request_id: str, staff_id: str, created_at: str, submission: dict) -> None:
        self.connection.execute(
            """INSERT INTO request (
                   id, nonprofit_id, submitted_by_staff_id, created_at, participant_id,
                   fund_id, purpose, amount_cents, retry_key
               ) VALUES (
                   :id, :nonprofit_id, :submitted_by_staff_id, :created_at, :participant_id,
                   :fund_id, :purpose, :amount_cents, :retry_key
               )""",
            {
                **submission, "id": request_id, "nonprofit_id": self.nonprofit_id,
                "submitted_by_staff_id": staff_id, "created_at": created_at,
            },
        )

    def record_decision(self, request_id: str, status: str, staff_id: str, decided_at: str) -> None:
        self.connection.execute(
            """UPDATE request SET status = ?, decided_by = ?, decided_at = ?
               WHERE nonprofit_id = ? AND id = ?""",
            (status, staff_id, decided_at, self.nonprofit_id, request_id),
        )

    def record_payment(self, request_id: str, staff_id: str, paid_at: str) -> None:
        self.connection.execute(
            """UPDATE request SET status = 'Paid', paid_by = ?, paid_at = ?
               WHERE nonprofit_id = ? AND id = ?""",
            (staff_id, paid_at, self.nonprofit_id, request_id),
        )

    def get_fund_summary(self, fund_id: str) -> dict:
        row = self.connection.execute(
            """WITH balances AS (
                   SELECT f.id AS fund_id, f.allocation_cents,
                       COALESCE(SUM(CASE WHEN r.status = 'Approved' THEN r.amount_cents END), 0)
                           AS committed_cents,
                       COALESCE(SUM(CASE WHEN r.status = 'Paid' THEN r.amount_cents END), 0)
                           AS paid_cents
                   FROM fund AS f
                   LEFT JOIN request AS r ON r.fund_id = f.id AND r.nonprofit_id = f.nonprofit_id
                       AND r.status IN ('Approved', 'Paid')
                   WHERE f.nonprofit_id = ? AND f.id = ?
                   GROUP BY f.id, f.allocation_cents
               )
               SELECT *, 'USD' AS currency,
                   allocation_cents - committed_cents - paid_cents AS available_cents
               FROM balances""",
            (self.nonprofit_id, fund_id),
        ).fetchone()
        if row is None:
            raise not_found()
        return dict(row)
