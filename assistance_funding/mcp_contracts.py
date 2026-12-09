"""Published MCP schemas and tool annotations for SPEC.md section 4."""

from mcp.types import Tool, ToolAnnotations

from .validation import MAX_CENTS, REQUEST_FILTERS, STATUSES


def object_schema(properties: dict, *, optional: bool = False) -> dict:
    return {
        "type": "object",
        "properties": properties,
        "required": [] if optional else list(properties),
        "additionalProperties": False,
    }


def array_of(item: dict) -> dict:
    return {"type": "array", "items": item}


def nullable(schema: dict) -> dict:
    return {"anyOf": [schema, {"type": "null"}]}


ID = {
    "type": "string", "minLength": 1, "maxLength": 128,
    "not": {"pattern": r"^\s|\s$|\u0000"},
}
STATUS = {"type": "string", "enum": list(STATUSES)}
CENTS = {"type": "integer", "minimum": 0, "maximum": MAX_CENTS}
POSITIVE_CENTS = {**CENTS, "minimum": 1}
TEXT = {"type": "string"}
TIMESTAMP = {"type": "string", "format": "date-time", "pattern": "Z$"}
PURPOSE = {
    "type": "string",
    "pattern": r"^\s*\S(?:[\s\S]{0,498}\S)?\s*$",
    "not": {"pattern": r"\u0000"},
    "description": "Purpose containing 1–500 characters after trimming.",
}

PARTICIPANT = object_schema({"id": ID, "name": TEXT})
FUND = object_schema({
    "id": ID, "name": TEXT, "description": nullable(TEXT), "allocation_cents": CENTS,
})
REQUEST = object_schema({
    "id": ID, "participant_id": ID, "fund_id": ID, "purpose": PURPOSE,
    "amount_cents": POSITIVE_CENTS, "status": STATUS, "submitted_by_staff_id": ID,
    "created_at": TIMESTAMP, "decided_by": nullable(ID), "decided_at": nullable(TIMESTAMP),
    "paid_by": nullable(ID), "paid_at": nullable(TIMESTAMP),
})
MUTATION = object_schema({"request": REQUEST, "replayed": {"type": "boolean"}})
SUMMARY = object_schema({
    "fund_id": ID, "currency": {"type": "string", "const": "USD"},
    "allocation_cents": CENTS, "committed_cents": CENTS,
    "paid_cents": CENTS, "available_cents": CENTS,
})

NO_ARGUMENTS = object_schema({})
REQUEST_ID = object_schema({"request_id": ID})
FUND_ID = object_schema({"fund_id": ID})
SUBMISSION = object_schema({
    "participant_id": ID, "fund_id": ID, "purpose": PURPOSE,
    "amount_cents": POSITIVE_CENTS,
    "retry_key": {**ID, "description": "Reuse this key when retrying the same submission."},
})
FILTERS = object_schema(
    {name: STATUS if name == "status" else ID for name in REQUEST_FILTERS}, optional=True
)


def funding_tool(
    name: str, title: str, description: str, inputs: dict, output: dict,
    *, read_only: bool = True, destructive: bool = False,
) -> Tool:
    return Tool(
        name=name,
        title=title,
        description=description,
        input_schema=inputs,
        output_schema=output,
        annotations=ToolAnnotations(
            read_only_hint=read_only,
            destructive_hint=destructive if not read_only else None,
            idempotent_hint=True if not read_only else None,
            open_world_hint=False,
        ),
    )


TOOLS = (
    funding_tool(
        "list_participants", "List participants", "Find existing participants in your nonprofit.",
        NO_ARGUMENTS, object_schema({"participants": array_of(PARTICIPANT)}),
    ),
    funding_tool(
        "list_funds", "List funds", "Find your nonprofit’s selectable funds and their allocations.",
        NO_ARGUMENTS, object_schema({"funds": array_of(FUND)}),
    ),
    funding_tool(
        "create_request", "Create assistance request",
        "Submit a Pending request as a case worker. Reuse the retry key to recover a submission.",
        SUBMISSION, MUTATION, read_only=False,
    ),
    funding_tool(
        "approve_request", "Approve assistance request",
        "As a program manager, approve a Pending request and reserve the full amount.",
        REQUEST_ID, MUTATION, read_only=False, destructive=True,
    ),
    funding_tool(
        "reject_request", "Reject assistance request",
        "As a program manager, close a Pending request as Rejected.",
        REQUEST_ID, MUTATION, read_only=False, destructive=True,
    ),
    funding_tool(
        "record_payment", "Record simulated payment",
        "As finance staff, record the full simulated payment against an Approved request.",
        REQUEST_ID, MUTATION, read_only=False, destructive=True,
    ),
    funding_tool(
        "list_requests", "List assistance requests",
        "Find requests in your nonprofit. Supplied filters are exact matches and combine with AND.",
        FILTERS, object_schema({"requests": array_of(REQUEST)}),
    ),
    funding_tool(
        "get_request", "Get assistance request", "Read a request and its current status by ID.",
        REQUEST_ID, REQUEST,
    ),
    funding_tool(
        "get_fund_summary", "Get fund summary",
        "Read the allocation and current committed, paid, and available USD cents for a fund.",
        FUND_ID, SUMMARY,
    ),
)
