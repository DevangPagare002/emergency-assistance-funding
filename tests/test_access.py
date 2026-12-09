import pytest

from assistance_funding.db import open_database, write_transaction
from assistance_funding.errors import FundingError
from assistance_funding.service import FundingService

LOCAL_REQUEST = {
    "participant_id": "bridge-maya",
    "fund_id": "bridge-housing",
    "purpose": "Rent",
    "amount_cents": 30_000,
    "retry_key": "rent",
}
FOREIGN_REQUEST = {
    **LOCAL_REQUEST,
    "participant_id": "harbor-lee",
    "fund_id": "harbor-utilities",
}


def assert_error(code, action, **arguments):
    with pytest.raises(FundingError) as failure:
        action(**arguments)
    assert failure.value.code == code
    return failure.value.as_failure()


@pytest.mark.parametrize("identity", [None, "", "missing", " bridge-case "])
def test_a6_missing_or_unknown_launcher_identity(database_path, monkeypatch, identity):
    if identity is None:
        monkeypatch.delenv("FUNDING_STAFF_ID", raising=False)
    else:
        monkeypatch.setenv("FUNDING_STAFF_ID", identity)
    assert_error("UNKNOWN_IDENTITY", FundingService.from_environment, database_path=database_path)


def test_a6_resolves_identity_once_and_scopes_reads(database_path, monkeypatch):
    monkeypatch.setenv("FUNDING_STAFF_ID", "bridge-case")
    worker = FundingService.from_environment(database_path)
    monkeypatch.setenv("FUNDING_STAFF_ID", "harbor-manager")
    foreign = FundingService.from_environment(database_path)

    assert [p["id"] for p in worker.list_participants()["participants"]] == [
        "bridge-maya", "bridge-noah"
    ]
    assert [f["id"] for f in worker.list_funds()["funds"]] == ["bridge-housing", "bridge-transport"]
    assert [f["id"] for f in foreign.list_funds()["funds"]] == ["harbor-utilities"]
    assert_error("FORBIDDEN", worker.approve_request, request_id="unknown")


def test_a6_denied_cross_nonprofit_and_forged_calls_leave_state_intact(database_path):
    worker = FundingService(database_path, "bridge-case")
    manager = FundingService(database_path, "bridge-manager")
    finance = FundingService(database_path, "bridge-finance")
    foreign_worker = FundingService(database_path, "harbor-case")
    local = worker.create_request(**LOCAL_REQUEST)["request"]
    foreign = foreign_worker.create_request(**FOREIGN_REQUEST)["request"]

    for user in manager, finance:
        assert_error("FORBIDDEN", user.create_request, **LOCAL_REQUEST)
    for user in worker, finance:
        assert_error("FORBIDDEN", user.approve_request, request_id="unknown")
        assert_error("FORBIDDEN", user.reject_request, request_id=foreign["id"])
    for user in worker, manager:
        assert_error("FORBIDDEN", user.record_payment, request_id=local["id"])

    for action in (worker.get_request, manager.approve_request, manager.reject_request,
                   finance.record_payment):
        assert assert_error("NOT_FOUND", action, request_id=foreign["id"]) == assert_error(
            "NOT_FOUND", action, request_id="unknown"
        )
    assert assert_error("NOT_FOUND", worker.get_fund_summary, fund_id="harbor-utilities") == (
        assert_error("NOT_FOUND", worker.get_fund_summary, fund_id="unknown")
    )
    for field in "participant_id", "fund_id":
        assert assert_error(
            "NOT_FOUND", worker.create_request, **{**LOCAL_REQUEST, field: FOREIGN_REQUEST[field]}
        ) == assert_error(
            "NOT_FOUND", worker.create_request, **{**LOCAL_REQUEST, field: "unknown"}
        )

    assert_error("INVALID_INPUT", manager.approve_request, request_id=local["id"], role="program_manager")
    assert_error("INVALID_INPUT", finance.record_payment, request_id=local["id"], amount_cents=1)
    assert_error("INVALID_INPUT", worker.list_participants, nonprofit_id="harbor-aid")
    assert_error("INVALID_INPUT", worker.approve_request, request_id=None)
    assert worker.list_requests() == {"requests": [local]}
    assert foreign_worker.list_requests() == {"requests": [foreign]}
    assert worker.get_fund_summary(fund_id="bridge-housing")["available_cents"] == 1_000_000
    assert foreign_worker.get_fund_summary(fund_id="harbor-utilities")["available_cents"] == 500_000


@pytest.mark.parametrize(
    "overrides",
    [
        {"amount_cents": 0},
        {"amount_cents": -1},
        {"amount_cents": True},
        {"amount_cents": 100.5},
        {"amount_cents": 100.0},
        {"amount_cents": "100"},
        {"amount_cents": 9_007_199_254_740_992},
        {"purpose": " \t "},
        {"purpose": "x" * 501},
        {"purpose": "\x00Rent"},
        {"fund_id": " bridge-housing "},
        {"retry_key": ""},
        {"retry_key": "x" * 129},
        {"submitted_by_staff_id": "harbor-case"},
        {"created_at": "2026-01-01T00:00:00Z"},
    ],
)
def test_a6_submission_validation_prevents_writes(database_path, overrides):
    worker = FundingService(database_path, "bridge-case")
    assert_error("INVALID_INPUT", worker.create_request, **{**LOCAL_REQUEST, **overrides})
    assert worker.list_requests() == {"requests": []}


def test_a8_list_filters_and_fresh_sessions(database_path):
    with open_database(database_path) as connection, write_transaction(connection):
        connection.execute(
            "INSERT INTO staff (id, nonprofit_id, name, role) VALUES (?, ?, ?, ?)",
            ("bridge-case-2", "community-bridge", "Another Case Worker", "case_worker"),
        )
    worker = FundingService(database_path, "bridge-case")
    another = FundingService(database_path, "bridge-case-2")
    foreign_worker = FundingService(database_path, "harbor-case")
    first = worker.create_request(**LOCAL_REQUEST)["request"]
    assert another.create_request(**LOCAL_REQUEST)["replayed"] is False
    second = another.list_requests(submitted_by_staff_id="bridge-case-2")["requests"][0]
    third = another.create_request(**{
        **LOCAL_REQUEST, "participant_id": "bridge-noah", "fund_id": "bridge-transport",
        "retry_key": "transport",
    })["request"]
    assert foreign_worker.create_request(**FOREIGN_REQUEST)["replayed"] is False
    manager = FundingService(database_path, "bridge-manager")
    approved = manager.approve_request(request_id=first["id"])["request"]
    finance = FundingService(database_path, "bridge-finance")

    for role in worker, manager, finance:
        assert role.list_requests() == {
            "requests": sorted([approved, second, third], key=lambda request: request["id"])
        }
    assert finance.list_requests(status="Approved") == {"requests": [approved]}
    assert {r["id"] for r in manager.list_requests(status="Pending")["requests"]} == {
        second["id"], third["id"]
    }
    assert {r["id"] for r in worker.list_requests(participant_id="bridge-maya")["requests"]} == {
        first["id"], second["id"]
    }
    assert worker.list_requests(fund_id="bridge-transport") == {"requests": [third]}
    assert worker.list_requests(submitted_by_staff_id="bridge-case") == {"requests": [approved]}

    filters = {
        "status": "Approved", "participant_id": "bridge-maya",
        "fund_id": "bridge-housing", "submitted_by_staff_id": "bridge-case",
    }
    assert finance.list_requests(**filters) == {"requests": [approved]}
    assert finance.list_requests(**{**filters, "status": "Pending"}) == {"requests": []}

    for field, foreign_id in (
        ("participant_id", "harbor-lee"), ("fund_id", "harbor-utilities"),
        ("submitted_by_staff_id", "harbor-case"),
    ):
        assert assert_error("NOT_FOUND", worker.list_requests, **{field: foreign_id}) == assert_error(
            "NOT_FOUND", worker.list_requests, **{field: "unknown"}
        )
    for invalid in ({"status": "pending"}, {"status": None}, {"participant_id": None},
                    {"nonprofit_id": "harbor-aid"}):
        assert_error("INVALID_INPUT", finance.list_requests, **invalid)
