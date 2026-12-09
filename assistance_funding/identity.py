"""Resolve trusted launcher identities and enforce staff roles."""

from dataclasses import dataclass
from sqlite3 import Connection

from .errors import FundingError


@dataclass(frozen=True)
class StaffIdentity:
    id: str
    nonprofit_id: str
    role: str

    def require(self, role: str) -> None:
        if self.role != role:
            raise FundingError("FORBIDDEN", "This staff role cannot perform the requested action.")


def resolve_identity(connection: Connection, staff_id: str) -> StaffIdentity:
    row = connection.execute(
        "SELECT id, nonprofit_id, role FROM staff WHERE id = ?", (staff_id,)
    ).fetchone()
    if row is None:
        raise FundingError("UNKNOWN_IDENTITY", "Missing or unknown staff identity.")
    return StaffIdentity(**dict(row))
