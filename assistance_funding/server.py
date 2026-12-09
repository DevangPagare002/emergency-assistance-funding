"""MCP v2 stdio adapter for the funding service."""

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

from jsonschema import Draft202012Validator
from mcp import MCPError
from mcp.server import MCPServer
from mcp.types import INVALID_PARAMS, CallToolResult, TextContent, Tool

from .db import DEFAULT_DB_PATH
from .errors import FundingError
from .mcp_contracts import TOOLS
from .service import FundingService

logger = logging.getLogger(__name__)


class FundingMCPServer(MCPServer[None]):
    """Supply explicit contracts and preserve the service's structured errors."""

    def __init__(self, service: FundingService):
        super().__init__("emergency-assistance-funding", subscriptions=False)
        self._operations = {tool.name: getattr(service, tool.name) for tool in TOOLS}
        self._input_validators = {}
        self._output_validators = {}
        for tool in TOOLS:
            assert tool.output_schema is not None
            self._input_validators[tool.name] = Draft202012Validator(tool.input_schema)
            self._output_validators[tool.name] = Draft202012Validator(
                tool.output_schema, format_checker=Draft202012Validator.FORMAT_CHECKER
            )

    async def list_tools(self) -> list[Tool]:
        return list(TOOLS)

    async def call_tool(
        self, name: str, arguments: dict, context=None
    ) -> CallToolResult:
        operation = self._operations.get(name)
        if operation is None:
            raise MCPError(code=INVALID_PARAMS, message="Unknown tool.")

        # The default MCPServer validation path returns text-only errors.
        # Use the published schema and the service's strict validation here.
        if not self._input_validators[name].is_valid(arguments):
            return failure_result(FundingError("INVALID_INPUT", "Arguments do not match the tool schema."))

        try:
            payload = await asyncio.to_thread(operation, **arguments)
        except FundingError as error:
            return failure_result(error)
        except Exception:
            logger.exception("Tool %s failed", name)
        else:
            if self._output_validators[name].is_valid(payload):
                return tool_result(payload)
            logger.error("Tool %s produced a result outside its success schema", name)

        return failure_result(FundingError("INTERNAL_ERROR", "An unexpected error occurred."))


def tool_result(payload: dict, *, is_error: bool = False) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(payload, ensure_ascii=True))],
        structured_content=payload,
        is_error=is_error,
    )


def failure_result(error: FundingError) -> CallToolResult:
    return tool_result(error.as_failure(), is_error=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the emergency assistance MCP server over stdio.")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH, help="Path to the seeded SQLite file")
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO, stream=sys.stderr, format="%(levelname)s %(name)s: %(message)s", force=True
    )
    try:
        service = FundingService.from_environment(args.db)
    except FundingError as error:
        logger.error("%s: %s", error.code, error)
        return 1

    logger.info("Starting funding MCP server over stdio")
    FundingMCPServer(service).run(transport="stdio")
    return 0


if __name__ == "__main__":
    sys.exit(main())
