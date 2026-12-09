# Emergency Assistance Funding

A local MCP server for nonprofit emergency assistance. Case workers submit requests for existing participants, program managers approve or reject them, and finance staff record simulated payments. Approval reserves funds. Recording payment moves that amount from committed to paid without reducing available funds a second time. Staff can access only their own nonprofit’s records.

## Setup

Run from the project root in PowerShell with uv and Python 3.13.7 installed through pyenv.

```powershell
pyenv local 3.13.7
$env:UV_LINK_MODE = "copy"
uv sync --locked --python (pyenv which python)
```

## Run the demo

```powershell
uv run --locked funding-demo
```

The demo seeds a temporary SQLite database, discovers all nine MCP tools, and starts separate case worker, manager, and finance sessions. A $300 rent request against a $10,000 fund ends as **Paid**, with **$0 committed, $300 paid, and $9,700 available**.

## Connect an MCP client

Seed or reset the local SQLite database separately from normal server startup (which preserves existing data across restarts):

```powershell
uv run --locked seed-db
$env:FUNDING_STAFF_ID = "bridge-case"
uv run --locked funding-server
```

`seed-db` seeds two synthetic nonprofits into `data/funding.sqlite3` (override with `--db <path>` on either command):
- **Community Bridge (`community-bridge`):** `bridge-case`, `bridge-manager`, `bridge-finance`
- **Harbor Aid (`harbor-aid`):** `harbor-case`, `harbor-manager`, `harbor-finance`

The server speaks MCP over stdio (stdout is reserved for protocol messages; application logs go to stderr). Example MCP client launcher entry:

```json
{
  "mcpServers": {
    "emergency-assistance-funding": {
      "command": "uv",
      "args": ["run", "--locked", "funding-server"],
      "env": {
        "FUNDING_STAFF_ID": "bridge-case"
      }
    }
  }
}
```

## Test

```powershell
uv run --locked python -m pytest -q
```

The suite covers storage and deterministic reset, fund balances, competing approvals, idempotent retries, role and nonprofit isolation, audit attribution, MCP schemas/errors, and the standalone demo.

## Documentation

- [SPEC.md](SPEC.md) — Requirements (`FUND-01`–`FUND-09`), business rules, SQLite schema, MCP tool contracts, permissions, acceptance criteria, implementation plan, significant revisions, and requirement-to-test traceability.
- [AI-ASSISTED-WORK.md](AI-ASSISTED-WORK.md) — AI-assisted workflow examples, competing-approvals analysis, active time, known limitations, and next priorities for production.
- [AGENTS.md](AGENTS.md) — Project coding standards and local workflow commands.
