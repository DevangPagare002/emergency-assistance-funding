# Project instructions

Read [SPEC.md](SPEC.md) before making changes. Obtain review and approval of the initial specification before implementing. Trace changes to requirement IDs and acceptance checks.

## Setup and tests

Run from the project root in PowerShell with Python 3.13.7 installed through pyenv.

```powershell
pyenv local 3.13.7
$env:UV_LINK_MODE = "copy"
uv sync --locked --python (pyenv which python)
uv run --locked python -m pytest
```

Run `uv run --locked seed-db` to replace the records in `data/funding.sqlite3` with two synthetic nonprofits. The command creates the data directory as needed. Use `--db <path>` to reset a different database. The same command is available as `uv run --locked python -m assistance_funding.seed`. Reset deletes existing requests in the selected database.

Configure an MCP client to launch `uv run --locked funding-server` from the project root. Set `FUNDING_STAFF_ID` in the launch environment to `bridge-case`, `bridge-manager`, or `bridge-finance`. Pass `--db <path>` to use a different seeded database. The server reserves stdout for MCP messages and logs to stderr.

Run `uv run --locked funding-demo` to discover the tools and submit, approve, and record payment for a $300 rent request through three staff sessions. The demo seeds its own temporary database and removes it afterward.

Use uv and the project virtual environment for dependencies. Store money as integer USD cents. Use parameterized SQL and explicit atomic writes with SQLite WAL, `isolation_level=None`, and `BEGIN IMMEDIATE`. Reserve stdout for MCP and route logs to stderr. Verify SDK behavior against official documentation or direct tests. Run the applicable checks after each change and report observed results, including failures or unrun checks.
