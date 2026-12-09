from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from threading import Barrier

import pytest

from assistance_funding import service
from assistance_funding.db import open_database, write_transaction
from assistance_funding.errors import FundingError
from assistance_funding.service import FundingService

SUBMISSION = {
    "participant_id": "bridge-maya",
    "fund_id": "bridge-housing",
    "purpose": "Rent",
    "amount_cents": 30_000,
    "retry_key": "rent",
}


def set_allocation(database_path, cents):
    with open_database(database_path) as connection, write_transaction(connection):
        connection.execute(
            "UPDATE fund SET allocation_cents = ? WHERE id = ?", (cents, "bridge-housing")
        )


@contextmanager
def fail_before_commit(monkeypatch):
    original = service.write_transaction

    @contextmanager
    def failing_transaction(connection):
        with original(connection):
            yield
            connection.execute("SELECT * FROM nonexistent_test_table")

    with monkeypatch.context() as patch:
        patch.setattr(service, "write_transaction", failing_transaction)
        yield


def assert_balance(staff, committed, paid, available):
    assert staff.get_fund_summary(fund_id="bridge-housing") == {
        "fund_id": "bridge-housing",
        "currency": "USD",
        "allocation_cents": committed + paid + available,
        "committed_cents": committed,
        "paid_cents": paid,
        "available_cents": available,
    }


def test_a2_rejection_and_conflicting_transitions(database_path):
    worker = FundingService(database_path, "bridge-case")
    manager = FundingService(database_path, "bridge-manager")
    finance = FundingService(database_path, "bridge-finance")
    target = {"request_id": worker.create_request(**SUBMISSION)["request"]["id"]}

    with pytest.raises(FundingError) as failure:
        finance.record_payment(**target)
    assert failure.value.code == "INVALID_STATE"
    assert_balance(worker, 0, 0, 1_000_000)

    rejected = manager.reject_request(**target)
    assert rejected["request"]["status"] == "Rejected"
    assert rejected["replayed"] is False
    assert manager.reject_request(**target) == {**rejected, "replayed": True}
    assert_balance(worker, 0, 0, 1_000_000)

    for action in manager.approve_request, finance.record_payment:
        with pytest.raises(FundingError) as failure:
            action(**target)
        assert failure.value.code == "INVALID_STATE"
        assert worker.get_request(**target) == rejected["request"]
        assert_balance(worker, 0, 0, 1_000_000)


def test_a3_competing_approvals_cannot_overspend(database_path):
    set_allocation(database_path, 50_000)
    worker = FundingService(database_path, "bridge-case")
    first = worker.create_request(**SUBMISSION)["request"]["id"]
    second = worker.create_request(**{**SUBMISSION, "retry_key": "second"})["request"]["id"]
    managers = [FundingService(database_path, "bridge-manager") for _ in range(2)]
    start = Barrier(2, timeout=10)

    def approve(manager, request_id):
        start.wait()
        try:
            return manager.approve_request(request_id=request_id)["request"]["status"]
        except FundingError as failure:
            return failure.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = [pool.submit(approve, manager, request_id)
                    for manager, request_id in zip(managers, (first, second), strict=True)]
        assert sorted(attempt.result(timeout=15) for attempt in attempts) == [
            "Approved", "INSUFFICIENT_FUNDS"
        ]
    assert sorted(worker.get_request(request_id=r)["status"] for r in (first, second)) == [
        "Approved", "Pending"
    ]
    assert_balance(worker, 30_000, 0, 20_000)


def test_a4_exhausted_fund_and_lost_payment_reply(database_path):
    set_allocation(database_path, 30_000)
    worker = FundingService(database_path, "bridge-case")
    manager = FundingService(database_path, "bridge-manager")
    target = {"request_id": worker.create_request(**SUBMISSION)["request"]["id"]}
    approved = manager.approve_request(**target)
    assert_balance(worker, 30_000, 0, 0)
    extra = worker.create_request(**{**SUBMISSION, "amount_cents": 5_000, "retry_key": "extra"})
    assert extra["request"]["status"] == "Pending"
    with pytest.raises(FundingError) as failure:
        manager.approve_request(request_id=extra["request"]["id"])
    assert failure.value.code == "INSUFFICIENT_FUNDS"
    assert worker.get_request(request_id=extra["request"]["id"]) == extra["request"]
    assert manager.approve_request(**target) == {
        **approved, "replayed": True
    }

    FundingService(database_path, "bridge-finance").record_payment(**target)
    replay = FundingService(database_path, "bridge-finance").record_payment(**target)
    assert replay["replayed"] is True
    assert replay["request"]["status"] == "Paid"
    assert manager.approve_request(**target) == replay
    with pytest.raises(FundingError) as rejection:
        manager.reject_request(**target)
    assert rejection.value.code == "INVALID_STATE"
    assert_balance(worker, 0, 30_000, 0)


def test_a5_concurrent_create_replays_and_key_conflicts(database_path):
    start = Barrier(2, timeout=10)

    def submit(purpose):
        worker = FundingService(database_path, "bridge-case")
        start.wait()
        return worker.create_request(**{**SUBMISSION, "purpose": purpose})

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(submit, "Rent")
        second = pool.submit(submit, " \tRent\n ")
        results = [first.result(timeout=15), second.result(timeout=15)]

    assert results[0]["request"] == results[1]["request"]
    assert sorted(result["replayed"] for result in results) == [False, True]
    worker = FundingService(database_path, "bridge-case")
    with pytest.raises(FundingError) as failure:
        worker.create_request(**{**SUBMISSION, "amount_cents": 30_001})
    assert failure.value.code == "KEY_CONFLICT"
    assert worker.list_requests()["requests"] == [results[0]["request"]]
    new_request = worker.create_request(**{**SUBMISSION, "retry_key": "new"})["request"]
    assert new_request["id"] != results[0]["request"]["id"]


def test_a5_failed_create_rolls_back_and_can_retry(database_path, monkeypatch):
    worker = FundingService(database_path, "bridge-case")
    with fail_before_commit(monkeypatch):
        with pytest.raises(FundingError) as failure:
            worker.create_request(**SUBMISSION)
    assert failure.value.as_failure() == {
        "error": {"code": "INTERNAL_ERROR", "message": "An unexpected error occurred."}
    }
    with open_database(database_path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM request").fetchone()[0] == 0
    assert worker.create_request(**SUBMISSION)["replayed"] is False


def test_a9_audit_trail_survives_rollback_retries_and_reopen(database_path, monkeypatch):
    with open_database(database_path) as connection, write_transaction(connection):
        connection.executemany(
            "INSERT INTO staff (id, nonprofit_id, name, role) VALUES (?, ?, ?, ?)",
            [
                ("other-manager", "community-bridge", "Second Manager", "program_manager"),
                ("other-finance", "community-bridge", "Second Finance", "finance_staff"),
            ],
        )

    times = [f"2026-12-09T12:00:0{n}Z" for n in range(6)]

    def session(staff_id, second):
        return FundingService(
            database_path, staff_id, clock=lambda: datetime(2026, 12, 9, 12, 0, second, tzinfo=UTC)
        )

    worker = session("bridge-case", 0)
    manager = session("bridge-manager", 1)
    finance = session("bridge-finance", 2)
    pending = worker.create_request(**SUBMISSION)["request"]
    target = {"request_id": pending["id"]}
    assert pending == {
        "id": pending["id"], "participant_id": "bridge-maya", "fund_id": "bridge-housing",
        "purpose": "Rent", "amount_cents": 30_000, "status": "Pending",
        "submitted_by_staff_id": "bridge-case", "created_at": times[0],
        "decided_by": None, "decided_at": None, "paid_by": None, "paid_at": None,
    }
    approved = manager.approve_request(**target)["request"]
    assert approved == {**pending, "status": "Approved", "decided_by": "bridge-manager",
                        "decided_at": times[1]}

    with fail_before_commit(monkeypatch):
        with pytest.raises(FundingError) as failure:
            finance.record_payment(**target)
        assert failure.value.code == "INTERNAL_ERROR"
    assert session("bridge-finance", 5).get_request(**target) == approved
    assert_balance(worker, 30_000, 0, 970_000)

    paid = finance.record_payment(**target)["request"]
    assert paid == {**approved, "status": "Paid", "paid_by": "bridge-finance", "paid_at": times[2]}
    assert session("other-finance", 5).record_payment(**target) == {"request": paid, "replayed": True}
    assert session("other-manager", 5).approve_request(**target) == {"request": paid, "replayed": True}
    assert session("bridge-case", 5).create_request(**SUBMISSION) == {"request": paid, "replayed": True}

    new = worker.create_request(**{**SUBMISSION, "retry_key": "reject"})["request"]
    rejected = session("bridge-manager", 3).reject_request(request_id=new["id"])["request"]
    assert rejected == {**new, "status": "Rejected", "decided_by": "bridge-manager",
                        "decided_at": times[3]}
    assert session("other-manager", 5).reject_request(request_id=new["id"]) == {
        "request": rejected, "replayed": True
    }
    with pytest.raises(FundingError) as forged:
        finance.record_payment(**target, paid_at=times[5])
    assert forged.value.code == "INVALID_INPUT"
    reopened = session("bridge-case", 5)
    assert reopened.get_request(**target) == paid
    assert reopened.list_requests(status="Paid") == {"requests": [paid]}
    assert reopened.list_requests(status="Rejected") == {"requests": [rejected]}
    assert_balance(reopened, 0, 30_000, 970_000)
