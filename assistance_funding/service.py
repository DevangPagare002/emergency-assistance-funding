"""The nine funding operations for a trusted staff session."""

import logging
import os
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from . import validation
from .db import DEFAULT_DB_PATH, open_database, write_transaction
from .errors import FundingError
from .identity import resolve_identity
from .queries import FundingQueries

logger = logging.getLogger(__name__)


class FundingService:
    def __init__(
        self,
        database_path: Path | str,
        staff_id: str | None,
        *,
        clock: Callable[[], datetime] | None = None,
    ):
        try:
            staff_id = validation.validate_id(staff_id, "FUNDING_STAFF_ID")
        except FundingError:
            raise FundingError("UNKNOWN_IDENTITY", "Missing or unknown staff identity.") from None
        self._database_path = database_path
        self._clock = clock if clock is not None else lambda: datetime.now(UTC)
        with self._connection() as connection:
            self._identity = resolve_identity(connection, staff_id)

    @classmethod
    def from_environment(cls, database_path: Path | str = DEFAULT_DB_PATH) -> "FundingService":
        return cls(database_path, os.environ.get("FUNDING_STAFF_ID"))

    def list_participants(self, **arguments) -> dict:
        validation.validate_fields(arguments)
        with self._queries() as queries:
            return {"participants": queries.list_participants()}

    def list_funds(self, **arguments) -> dict:
        validation.validate_fields(arguments)
        with self._queries() as queries:
            return {"funds": queries.list_funds()}

    def list_requests(self, **arguments) -> dict:
        filters = validation.request_filters(arguments)
        with self._queries() as queries:
            queries.require_references(filters)
            return {"requests": queries.list_requests(filters)}

    def get_request(self, **arguments) -> dict:
        request_id = validation.record_id(arguments, "request_id")
        with self._queries() as queries:
            return queries.get_request(request_id)

    def get_fund_summary(self, **arguments) -> dict:
        fund_id = validation.record_id(arguments, "fund_id")
        with self._queries() as queries:
            return queries.get_fund_summary(fund_id)

    def create_request(self, **arguments) -> dict:
        submission = validation.request_submission(arguments)
        self._identity.require("case_worker")
        staff_id = self._identity.id
        with self._queries(write=True) as queries:
            queries.require_references(submission)
            existing = queries.find_submission(staff_id, submission["retry_key"])
            if existing is not None:
                compared_fields = ("participant_id", "fund_id", "purpose", "amount_cents")
                if any(existing[field] != submission[field] for field in compared_fields):
                    raise FundingError("KEY_CONFLICT", "Retry key was used for a different submission.")
                return {"request": existing, "replayed": True}

            request_id = str(uuid4())
            queries.insert_request(request_id, staff_id, self._timestamp(), submission)
            return {"request": queries.get_request(request_id), "replayed": False}

    def approve_request(self, **arguments) -> dict:
        return self._decide("Approved", arguments)

    def reject_request(self, **arguments) -> dict:
        return self._decide("Rejected", arguments)

    def record_payment(self, **arguments) -> dict:
        request_id = validation.record_id(arguments, "request_id")
        self._identity.require("finance_staff")
        with self._queries(write=True) as queries:
            request = queries.get_request(request_id)
            if request["status"] == "Paid":
                return {"request": request, "replayed": True}
            if request["status"] != "Approved":
                raise FundingError("INVALID_STATE", "Only an approved request can be paid.")

            queries.record_payment(request_id, self._identity.id, self._timestamp())
            return {"request": queries.get_request(request_id), "replayed": False}

    def _decide(self, decision: str, arguments: dict) -> dict:
        request_id = validation.record_id(arguments, "request_id")
        self._identity.require("program_manager")
        with self._queries(write=True) as queries:
            request = queries.get_request(request_id)
            status = request["status"]
            if status == decision or (decision == "Approved" and status == "Paid"):
                return {"request": request, "replayed": True}
            if status != "Pending":
                raise FundingError("INVALID_STATE", "Only a pending request can receive a new decision.")

            if decision == "Approved":
                summary = queries.get_fund_summary(request["fund_id"])
                if summary["available_cents"] < request["amount_cents"]:
                    raise FundingError("INSUFFICIENT_FUNDS", "This fund cannot cover the requested amount.")

            queries.record_decision(request_id, decision, self._identity.id, self._timestamp())
            return {"request": queries.get_request(request_id), "replayed": False}

    def _timestamp(self) -> str:
        return self._clock().astimezone(UTC).isoformat().replace("+00:00", "Z")

    @contextmanager
    def _queries(self, *, write: bool = False) -> Iterator[FundingQueries]:
        with self._connection() as connection:
            queries = FundingQueries(connection, self._identity.nonprofit_id)
            if write:
                with write_transaction(connection):
                    yield queries
            else:
                # Keep reference checks and list results in one read snapshot.
                connection.execute("BEGIN")
                yield queries

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        try:
            with open_database(self._database_path) as connection:
                yield connection
        except FundingError:
            raise
        except Exception as error:
            sqlite_code = getattr(error, "sqlite_errorcode", 0)
            if isinstance(error, sqlite3.Error) and (sqlite_code & 0xFF) in (
                sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED
            ):
                raise FundingError("BUSY", "Database is busy. Retry the original operation.") from None
            logger.exception("Funding operation failed")
            raise FundingError("INTERNAL_ERROR", "An unexpected error occurred.") from None
