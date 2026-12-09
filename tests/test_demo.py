import json
import subprocess
import sys


def test_a7_demo_runs_through_three_staff_sessions():
    result = subprocess.run(
        [sys.executable, "-m", "assistance_funding.demo"],
        capture_output=True, encoding="utf-8", timeout=45, check=True,
    )
    lines = result.stdout.splitlines()
    assert lines[0].startswith("Discovered 9 tools:")
    assert lines[1:4] == [
        "bridge-case submitted $300 rent assistance: Pending",
        "bridge-manager discovered and approved the pending request: Approved",
        "bridge-finance discovered and recorded payment: Paid",
    ]
    assert json.loads(lines[4].removeprefix("Final fund summary (USD cents): ")) == {
        "fund_id": "bridge-housing", "currency": "USD", "allocation_cents": 1_000_000,
        "committed_cents": 0, "paid_cents": 30_000, "available_cents": 970_000,
    }
    assert result.stderr.count("Starting funding MCP server over stdio") == 3
