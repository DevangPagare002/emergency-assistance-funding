"""Wire-level checks for MCP discovery, workflow, errors and stdio hygiene."""

import json
import os
import subprocess
import sys
from contextlib import contextmanager
from datetime import datetime
from tempfile import TemporaryFile

import pytest
from jsonschema import Draft202012Validator
from mcp.types import INVALID_PARAMS, Tool

from assistance_funding.db import open_database, write_transaction
from assistance_funding.stdio_client import SERVER_ARGS, connect_staff

READ_TOOLS = {
    "list_participants", "list_funds", "list_requests", "get_request", "get_fund_summary",
}
WRITE_TOOLS = {"create_request", "approve_request", "reject_request", "record_payment"}
FAILURE = {"error": {"code": "INVALID_INPUT", "message": "Example failure."}}


@contextmanager
def staff_session(database_path, staff_id):
    with TemporaryFile(mode="w+", encoding="utf-8") as stderr:
        with connect_staff(database_path, staff_id, stderr=stderr) as client:
            yield client
        stderr.seek(0)
        assert "Starting funding MCP server over stdio" in stderr.read()


def payload_of(result):
    (content,) = result["content"]
    assert content["type"] == "text"
    assert json.loads(content["text"]) == result["structuredContent"]
    return result["structuredContent"]


def success(session, validators, name, **arguments):
    result = session.call_tool(name, arguments)
    assert result.get("isError", False) is False
    payload = payload_of(result)
    validators[name].validate(payload)
    return payload


def failure(session, name, code, **arguments):
    result = session.call_tool(name, arguments)
    assert result["isError"] is True
    payload = payload_of(result)
    assert set(payload) == {"error"}
    assert set(payload["error"]) == {"code", "message"}
    assert payload["error"]["code"] == code
    return payload


def discover(session):
    tools = {
        item["name"]: Tool.model_validate(item)
        for item in session.request("tools/list")["result"]["tools"]
    }
    assert set(tools) == READ_TOOLS | WRITE_TOOLS
    output_validators = {}
    for name, tool in tools.items():
        assert tool.title and tool.description
        assert tool.output_schema is not None
        assert tool.annotations is not None
        assert tool.input_schema["additionalProperties"] is False
        assert tool.output_schema["additionalProperties"] is False
        Draft202012Validator.check_schema(tool.input_schema)
        Draft202012Validator.check_schema(tool.output_schema)
        output_validators[name] = Draft202012Validator(tool.output_schema)
        assert not output_validators[name].is_valid(FAILURE)
        assert tool.annotations.read_only_hint == (name in READ_TOOLS)
        assert tool.annotations.open_world_hint is False
        if name in WRITE_TOOLS:
            assert tool.annotations.idempotent_hint is True
            assert tool.annotations.destructive_hint == (name != "create_request")

    filters = Draft202012Validator(tools["list_requests"].input_schema)
    assert filters.is_valid({})
    assert filters.is_valid({
        "status": "Pending", "fund_id": "bridge-housing",
        "participant_id": "bridge-maya", "submitted_by_staff_id": "bridge-case",
    })
    assert not filters.is_valid({"status": None})
    assert not filters.is_valid({"nonprofit_id": "harbor-aid"})
    return output_validators


def test_a1_a10_stdio_workflow_and_success_schemas(database_path):
    with staff_session(database_path, "bridge-case") as worker:
        schemas = discover(worker)
        participants = success(worker, schemas, "list_participants")
        funds = success(worker, schemas, "list_funds")
        participant = next(p["id"] for p in participants["participants"] if p["name"] == "Maya James")
        fund = next(f["id"] for f in funds["funds"] if f["name"] == "Housing Relief")
        submission = {
            "participant_id": participant, "fund_id": fund,
            "purpose": "Rent", "amount_cents": 30_000, "retry_key": "rent",
        }
        created = success(worker, schemas, "create_request", **submission)
        assert created["request"]["status"] == "Pending"
        assert not created["replayed"]
        success(worker, schemas, "create_request", **{
            **submission, "purpose": "Separate request", "retry_key": "other"
        })
        before = success(worker, schemas, "get_fund_summary", fund_id=fund)
        assert_fund(before, committed=0, paid=0, available=1_000_000)
        failure(worker, "approve_request", "FORBIDDEN", request_id=created["request"]["id"])

    with staff_session(database_path, "bridge-manager") as manager:
        schemas = discover(manager)
        pending = success(manager, schemas, "list_requests", status="Pending", fund_id=fund)
        request_ids = {request["purpose"]: request["id"] for request in pending["requests"]}
        assert len(pending["requests"]) == 2
        approved = success(manager, schemas, "approve_request", request_id=request_ids["Rent"])
        assert approved["request"]["decided_by"] == "bridge-manager"
        rejected = success(
            manager, schemas, "reject_request", request_id=request_ids["Separate request"]
        )
        assert rejected["request"]["status"] == "Rejected"
        reserved = success(manager, schemas, "get_fund_summary", fund_id=fund)
        assert_fund(reserved, committed=30_000, paid=0, available=970_000)

    with staff_session(database_path, "bridge-finance") as finance:
        schemas = discover(finance)
        approved_queue = success(finance, schemas, "list_requests", status="Approved")
        (ready,) = approved_queue["requests"]
        paid = success(finance, schemas, "record_payment", request_id=ready["id"])
        assert paid["request"]["paid_by"] == "bridge-finance"
        after = success(finance, schemas, "get_request", request_id=ready["id"])
        assert after == paid["request"]
        assert after["status"] == "Paid"
        summary = success(finance, schemas, "get_fund_summary", fund_id=fund)
        assert_fund(summary, committed=0, paid=30_000, available=970_000)
        failure(finance, "record_payment", "INVALID_INPUT", request_id=ready["id"], amount_cents=1)


def assert_fund(summary, *, committed, paid, available):
    assert summary["currency"] == "USD"
    assert summary["allocation_cents"] == 1_000_000
    assert (summary["committed_cents"], summary["paid_cents"], summary["available_cents"]) == (
        committed, paid, available
    )


def test_a10_structured_validation_and_protocol_errors(database_path):
    with staff_session(database_path, "bridge-case") as worker:
        schemas = discover(worker)
        failure(worker, "list_funds", "INVALID_INPUT", nonprofit_id="harbor-aid")
        failure(worker, "list_requests", "INVALID_INPUT", status=None)
        failure(worker, "get_request", "INVALID_INPUT")
        failure(worker, "get_request", "NOT_FOUND", request_id="unknown")
        submission = {
            "participant_id": "bridge-maya", "fund_id": "bridge-housing",
            "purpose": "Rent", "amount_cents": 30_000, "retry_key": "rent",
        }
        for amount in (True, "30000", 0, 30_000.1, 30_000.0):
            failure(worker, "create_request", "INVALID_INPUT", **{
                **submission, "amount_cents": amount,
            })
        failure(worker, "create_request", "INVALID_INPUT", **{
            **submission, "purpose": " " + "x" * 501,
        })
        failure(worker, "create_request", "NOT_FOUND", **{
            **submission, "participant_id": "harbor-lee",
        })
        assert success(worker, schemas, "list_requests") == {"requests": []}
        unknown = worker.request("tools/call", {"name": "unknown_tool", "arguments": {}})
        assert unknown["error"]["code"] == INVALID_PARAMS


def add_staff(database_path, identities):
    with open_database(database_path) as connection, write_transaction(connection):
        connection.executemany(
            "INSERT INTO staff (id, nonprofit_id, name, role) VALUES (?, ?, ?, ?)",
            [(staff_id, "community-bridge", staff_id, role) for staff_id, role in identities],
        )


def test_a6_a8_stdio_permissions_and_filtered_discovery(database_path):
    add_staff(database_path, [("bridge-case-alt", "case_worker")])
    submission = {
        "participant_id": "bridge-maya", "fund_id": "bridge-housing",
        "purpose": "Rent", "amount_cents": 30_000, "retry_key": "rent",
    }
    with staff_session(database_path, "harbor-case") as outsider:
        schemas = discover(outsider)
        foreign = success(outsider, schemas, "create_request", **{
            **submission, "participant_id": "harbor-lee", "fund_id": "harbor-utilities",
        })["request"]
        foreign_fund = success(outsider, schemas, "get_fund_summary", fund_id=foreign["fund_id"])

    with staff_session(database_path, "bridge-case-alt") as alt:
        schemas = discover(alt)
        transport = success(alt, schemas, "create_request", **{
            **submission, "participant_id": "bridge-noah", "fund_id": "bridge-transport",
        })["request"]

    with staff_session(database_path, "bridge-case") as worker, \
         staff_session(database_path, "bridge-manager") as manager, \
         staff_session(database_path, "bridge-finance") as finance:
        schemas = discover(worker)
        local = success(worker, schemas, "create_request", **submission)["request"]
        request_id = local["id"]
        fund_before = success(worker, schemas, "get_fund_summary", fund_id=local["fund_id"])

        for client, denied in (
            (worker, ("approve_request", "reject_request", "record_payment")),
            (manager, ("create_request", "record_payment")),
            (finance, ("create_request", "approve_request", "reject_request")),
        ):
            for tool in denied:
                arguments = submission if tool == "create_request" else {"request_id": request_id}
                failure(client, tool, "FORBIDDEN", **arguments)
            rows = success(client, schemas, "list_requests")["requests"]
            assert rows == sorted([local, transport], key=lambda row: row["id"])

        for client, tool in (
            (worker, "get_request"), (manager, "approve_request"),
            (manager, "reject_request"), (finance, "record_payment"),
        ):
            assert failure(client, tool, "NOT_FOUND", request_id=foreign["id"]) == failure(
                client, tool, "NOT_FOUND", request_id="unknown"
            )
        assert failure(worker, "get_fund_summary", "NOT_FOUND", fund_id=foreign["fund_id"]) == failure(
            worker, "get_fund_summary", "NOT_FOUND", fund_id="unknown"
        )
        for field in ("fund_id", "participant_id"):
            assert failure(worker, "create_request", "NOT_FOUND", **{
                **submission, field: foreign[field],
            }) == failure(worker, "create_request", "NOT_FOUND", **{
                **submission, field: "unknown",
            })
        for invalid in ({"purpose": " \t "}, {"amount_cents": -1}, {"role": "program_manager"}):
            failure(worker, "create_request", "INVALID_INPUT", **{**submission, **invalid})
        assert success(worker, schemas, "get_fund_summary", fund_id=local["fund_id"]) == fund_before
        assert success(worker, schemas, "get_request", request_id=request_id) == local

        approved = success(manager, schemas, "approve_request", request_id=request_id)["request"]
        assert success(manager, schemas, "list_requests", status="Pending")["requests"] == [transport]
        filters = {
            "status": "Approved", "participant_id": local["participant_id"],
            "fund_id": local["fund_id"], "submitted_by_staff_id": local["submitted_by_staff_id"],
        }
        for key, value in filters.items():
            assert success(finance, schemas, "list_requests", **{key: value})["requests"] == [approved]
        assert success(finance, schemas, "list_requests", **filters)["requests"] == [approved]
        assert success(finance, schemas, "list_requests", **{
            **filters, "status": "Rejected",
        })["requests"] == []
        for key, value in (
            ("participant_id", "harbor-lee"), ("fund_id", "harbor-utilities"),
            ("submitted_by_staff_id", "harbor-case"),
        ):
            assert failure(finance, "list_requests", "NOT_FOUND", **{key: value}) == failure(
                finance, "list_requests", "NOT_FOUND", **{key: "unknown"}
            )
        for invalid in ({"status": "approved"}, {"participant_id": None}, {"nonprofit_id": "harbor-aid"}):
            failure(finance, "list_requests", "INVALID_INPUT", **invalid)

    with staff_session(database_path, "harbor-case") as outsider:
        assert success(outsider, schemas, "list_requests")["requests"] == [foreign]
        assert success(outsider, schemas, "get_fund_summary", fund_id=foreign["fund_id"]) == foreign_fund


def test_a9_stdio_audit_fields_survive_restart_failure_and_replay(database_path):
    add_staff(database_path, [
        ("bridge-manager-alt", "program_manager"), ("bridge-finance-alt", "finance_staff"),
    ])
    submission = {
        "participant_id": "bridge-maya", "fund_id": "bridge-housing",
        "purpose": "Rent", "amount_cents": 30_000, "retry_key": "audit-rent",
    }
    with staff_session(database_path, "bridge-case") as worker:
        schemas = discover(worker)
        pending = success(worker, schemas, "create_request", **submission)["request"]
        other = success(worker, schemas, "create_request", **{
            **submission, "retry_key": "audit-reject",
        })["request"]
        assert pending["submitted_by_staff_id"] == "bridge-case"
        assert all(pending[field] is None for field in ("decided_by", "decided_at", "paid_by", "paid_at"))

    request_id = pending["id"]
    with staff_session(database_path, "bridge-manager") as manager:
        assert success(manager, schemas, "get_request", request_id=request_id) == pending
        approved = success(manager, schemas, "approve_request", request_id=request_id)["request"]
        rejected = success(manager, schemas, "reject_request", request_id=other["id"])["request"]
        assert approved == {
            **pending, "status": "Approved", "decided_by": "bridge-manager",
            "decided_at": approved["decided_at"],
        }
        assert rejected == {
            **other, "status": "Rejected", "decided_by": "bridge-manager",
            "decided_at": rejected["decided_at"],
        }

    with open_database(database_path) as connection, write_transaction(connection):
        connection.execute("""
            CREATE TRIGGER reject_test_payment AFTER UPDATE OF status ON request
            WHEN NEW.status = 'Paid'
            BEGIN SELECT RAISE(ABORT, 'Simulated pre-commit payment failure'); END
        """)
    with staff_session(database_path, "bridge-finance") as finance:
        failure(finance, "record_payment", "INVALID_INPUT", request_id=request_id, paid_by="bridge-finance")
        failure(finance, "record_payment", "INTERNAL_ERROR", request_id=request_id)
        assert success(finance, schemas, "get_request", request_id=request_id) == approved
        assert_fund(
            success(finance, schemas, "get_fund_summary", fund_id=pending["fund_id"]),
            committed=30_000, paid=0, available=970_000,
        )
        with open_database(database_path) as connection, write_transaction(connection):
            connection.execute("DROP TRIGGER reject_test_payment")
        paid = success(finance, schemas, "record_payment", request_id=request_id)["request"]
        assert paid == {
            **approved, "status": "Paid", "paid_by": "bridge-finance", "paid_at": paid["paid_at"],
        }

    times = [pending["created_at"], approved["decided_at"], paid["paid_at"]]
    assert all(timestamp.endswith("Z") for timestamp in (*times, rejected["decided_at"]))
    instants = [datetime.fromisoformat(timestamp) for timestamp in times]
    assert instants == sorted(instants)
    with staff_session(database_path, "bridge-manager-alt") as manager:
        assert success(manager, schemas, "approve_request", request_id=request_id) == {
            "request": paid, "replayed": True,
        }
        assert success(manager, schemas, "reject_request", request_id=other["id"]) == {
            "request": rejected, "replayed": True,
        }
    with staff_session(database_path, "bridge-finance-alt") as finance:
        assert success(finance, schemas, "record_payment", request_id=request_id) == {
            "request": paid, "replayed": True,
        }
        assert success(finance, schemas, "list_requests", status="Paid")["requests"] == [paid]
        assert success(finance, schemas, "list_requests", status="Rejected")["requests"] == [rejected]
        assert_fund(
            success(finance, schemas, "get_fund_summary", fund_id=pending["fund_id"]),
            committed=0, paid=30_000, available=970_000,
        )


@pytest.mark.parametrize("staff_id", [None, "unknown"])
def test_a6_unrecognized_launcher_identity_logs_to_stderr(database_path, staff_id):
    environment = os.environ.copy()
    if staff_id is None:
        environment.pop("FUNDING_STAFF_ID", None)
    else:
        environment["FUNDING_STAFF_ID"] = staff_id

    process = subprocess.run(
        [sys.executable, *SERVER_ARGS, str(database_path)],
        env=environment, input="", capture_output=True, text=True, timeout=10,
    )
    assert process.returncode != 0
    assert process.stdout == ""
    assert "UNKNOWN_IDENTITY" in process.stderr
