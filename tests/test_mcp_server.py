"""Wire-level checks for MCP discovery, workflow, errors and stdio hygiene."""

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from tempfile import TemporaryFile

import pytest
from jsonschema import Draft202012Validator
from mcp.types import INVALID_PARAMS, Tool

SERVER_ARGS = ["-m", "assistance_funding.server", "--db"]
READ_TOOLS = {
    "list_participants", "list_funds", "list_requests", "get_request", "get_fund_summary",
}
WRITE_TOOLS = {"create_request", "approve_request", "reject_request", "record_payment"}
FAILURE = {"error": {"code": "INVALID_INPUT", "message": "Example failure."}}


class StdioPeer:
    """Small JSON-RPC peer with independent checks of the raw stdio stream."""

    def __init__(self, process: subprocess.Popen[str], reader: ThreadPoolExecutor):
        assert process.stdin is not None
        assert process.stdout is not None
        self.stdin = process.stdin
        self.stdout = process.stdout
        self.reader = reader
        self.request_id = 0

    def send(self, message):
        self.stdin.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
        self.stdin.flush()

    def request(self, method, params=None):
        self.request_id += 1
        self.send({"id": self.request_id, "method": method, "params": params or {}})
        line = self.reader.submit(self.stdout.readline).result(timeout=10)
        assert line, f"Server closed stdout while handling {method}"
        envelope = json.loads(line)
        assert envelope["jsonrpc"] == "2.0"
        assert envelope["id"] == self.request_id
        return envelope

    def call_tool(self, name, arguments):
        return self.request("tools/call", {"name": name, "arguments": arguments})["result"]


@contextmanager
def staff_session(database_path, staff_id):
    environment = {**os.environ, "FUNDING_STAFF_ID": staff_id}
    with TemporaryFile(mode="w+", encoding="utf-8") as stderr, ThreadPoolExecutor(1) as reader:
        with subprocess.Popen(
            [sys.executable, *SERVER_ARGS, str(database_path)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr,
            env=environment, encoding="utf-8",
        ) as process:
            peer = StdioPeer(process, reader)
            try:
                info = peer.request("initialize", {
                    "protocolVersion": "2025-11-25", "capabilities": {},
                    "clientInfo": {"name": "funding-wire-test", "version": "1"},
                })["result"]
                assert info["protocolVersion"] == "2025-11-25"
                peer.send({"method": "notifications/initialized"})
                yield peer
            finally:
                peer.stdin.close()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
            assert process.returncode == 0
            assert peer.stdout.read() == ""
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
