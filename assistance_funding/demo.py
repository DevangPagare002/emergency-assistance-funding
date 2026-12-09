"""Demonstrate one emergency assistance request through the real MCP server."""

import json
from pathlib import Path
from tempfile import NamedTemporaryFile

from .seed import reset_database
from .stdio_client import StdioClient, connect_staff


def call(client: StdioClient, tool: str, **arguments) -> dict:
    result = client.call_tool(tool, arguments)
    data = result["structuredContent"]
    if result.get("isError"):
        raise RuntimeError(f"{tool} failed: {data['error']}")
    return data


def demonstrate(database_path: Path) -> None:
    with connect_staff(database_path, "bridge-case") as worker:
        tools = worker.request("tools/list")["result"]["tools"]
        print(f"Discovered {len(tools)} tools: {', '.join(tool['name'] for tool in tools)}")
        participants = call(worker, "list_participants")["participants"]
        funds = call(worker, "list_funds")["funds"]
        participant = next(p for p in participants if p["name"] == "Maya James")
        fund = next(f for f in funds if f["name"] == "Housing Relief")
        submission = call(
            worker, "create_request", participant_id=participant["id"], fund_id=fund["id"],
            purpose="Rent", amount_cents=30_000, retry_key="demo-rent",
        )
        print(f"bridge-case submitted $300 rent assistance: {submission['request']['status']}")

    with connect_staff(database_path, "bridge-manager") as manager:
        (pending,) = call(manager, "list_requests", status="Pending")["requests"]
        approval = call(manager, "approve_request", request_id=pending["id"])
        print(f"bridge-manager discovered and approved the pending request: {approval['request']['status']}")

    with connect_staff(database_path, "bridge-finance") as finance:
        (approved,) = call(finance, "list_requests", status="Approved")["requests"]
        call(finance, "record_payment", request_id=approved["id"])
        request = call(finance, "get_request", request_id=approved["id"])
        summary = call(finance, "get_fund_summary", fund_id=request["fund_id"])
        print(f"bridge-finance discovered and recorded payment: {request['status']}")
        print(f"Final fund summary (USD cents): {json.dumps(summary, sort_keys=True)}")


def main() -> None:
    with NamedTemporaryFile(prefix="funding-demo-", suffix=".sqlite3", delete=False) as database:
        path = Path(database.name)
    try:
        reset_database(path)
        demonstrate(path)
    finally:
        path.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
