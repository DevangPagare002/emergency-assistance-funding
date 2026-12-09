"""Synchronous MCP client for the local funding server's stdio transport."""

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import TextIO

SERVER_ARGS = ["-m", "assistance_funding.server", "--db"]
PROTOCOL_VERSION = "2025-11-25"


class StdioClient:
    """Exchange one newline-delimited JSON-RPC request at a time."""

    def __init__(self, process: subprocess.Popen[str], reader: ThreadPoolExecutor):
        assert process.stdin is not None
        assert process.stdout is not None
        self.stdin = process.stdin
        self.stdout = process.stdout
        self.reader = reader
        self.request_id = 0

    def send(self, message: dict) -> None:
        self.stdin.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
        self.stdin.flush()

    def request(self, method: str, params: dict | None = None) -> dict:
        self.request_id += 1
        self.send({"id": self.request_id, "method": method, "params": params or {}})
        line = self.reader.submit(self.stdout.readline).result(timeout=10)
        if not line:
            raise RuntimeError(f"Server closed stdout while handling {method}")
        envelope = json.loads(line)
        if envelope.get("jsonrpc") != "2.0" or envelope.get("id") != self.request_id:
            raise RuntimeError(f"Unexpected MCP response while handling {method}")
        return envelope

    def call_tool(self, name: str, arguments: dict) -> dict:
        response = self.request("tools/call", {"name": name, "arguments": arguments})
        if "error" in response:
            raise RuntimeError(f"MCP protocol error for {name}: {response['error']}")
        return response["result"]


@contextmanager
def connect_staff(database_path: Path, staff_id: str, *, stderr: TextIO | None = None):
    """Launch a fresh process with one trusted fixture identity."""
    environment = {**os.environ, "FUNDING_STAFF_ID": staff_id}
    with ThreadPoolExecutor(1) as reader, subprocess.Popen(
        [sys.executable, *SERVER_ARGS, str(database_path.resolve())],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr,
        env=environment, encoding="utf-8",
    ) as process:
        client = StdioClient(process, reader)
        try:
            response = client.request("initialize", {
                "protocolVersion": PROTOCOL_VERSION, "capabilities": {},
                "clientInfo": {"name": "funding-client", "version": "1"},
            })
            if response.get("result", {}).get("protocolVersion") != PROTOCOL_VERSION:
                raise RuntimeError(f"MCP initialization failed for {staff_id}: {response}")
            client.send({"method": "notifications/initialized"})
            yield client
        finally:
            client.stdin.close()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        if process.returncode != 0 or client.stdout.read():
            raise RuntimeError("The MCP server exited unsuccessfully or emitted unexpected stdout.")
