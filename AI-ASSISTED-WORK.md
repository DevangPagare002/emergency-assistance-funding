# AI-Assisted Approach and Work Report

I used AI to translate the assignment brief into a testable specification, implement the project in gated stages, and diagnose environment-specific MCP test failures. I reviewed every design decision against the brief and verified behavior independently with SQLite constraints, unit/concurrency tests, and stdio MCP wire checks.

## AI-assisted workflow examples

1. **Requirements analysis and specification**
   - **Context:** While reviewing the initial specification draft, I noticed that a program manager or finance employee starting a fresh session had no tool to discover pending or approved requests without already knowing a request ID out of band.
   - **Change & correction:** We added `list_requests` with optional exact-match filters (`status`, `participant_id`, `fund_id`, `submitted_by_staff_id`) and documented role-scoped permissions. I also asked for explicit fund-balance invariants, concrete `STRICT` SQLite schema constraints, and immutable staff/timestamp audit attribution (`FUND-09`).
   - **Independent verification:** Stdio workflow and filter tests in [tests/test_mcp_server.py](tests/test_mcp_server.py) verify fresh manager and finance sessions discover Pending and Approved queues; [tests/test_storage.py](tests/test_storage.py) and [tests/test_workflow.py](tests/test_workflow.py) verify schema constraints and replay-safe audit fields.

2. **Implementation planning and coding**
   - **Context:** I broke delivery into three reviewable stages: SQLite storage and seeding, business service and transactions, and the MCP stdio server. During dependency setup and MCP contract design, the initial pin referenced an outdated MCP SDK and mixed success/error response shapes.
   - **Change & correction:** I caught the outdated MCP SDK version and had AI verify and pin `mcp==2.3.0`. I also corrected the default database path to `data/funding.sqlite3` and required success-only `outputSchema` definitions paired with structured `isError: true` failure payloads.
   - **Independent verification:** Confirmed the installed SDK version in [pyproject.toml](pyproject.toml) and [uv.lock](uv.lock), validated all nine published Draft 2020-12 schemas via `tools/list`, and verified both successful and failed structured tool responses over stdio (`test_a1_a10_stdio_workflow_and_success_schemas` and `test_a10_structured_validation_and_protocol_errors`).

3. **Debugging and verification**
   - **Context:** The first end-to-end MCP stdio integration tests failed before the server even started when the Windows sandbox denied the MCP SDK's async subprocess launcher access to a named pipe.
   - **Change & correction:** A minimal subprocess check isolated the failure to the async pipe launcher rather than the server itself. Ordinary synchronous subprocess pipes worked reliably, so we built [assistance_funding/stdio_client.py](assistance_funding/stdio_client.py) on standard pipes for both the wire tests and the standalone demo.
   - **Independent verification:** Running `uv run --locked python -m pytest -q` passed all **52 tests**, and `uv run --locked funding-demo` completed the three-session flow with **$300 paid (`30000` cents), $0 committed, and $9,700 available (`970000` cents)**.

## Competing approvals

Approval runs inside an explicit SQLite write transaction (`isolation_level=None` with `BEGIN IMMEDIATE` in [assistance_funding/db.py](assistance_funding/db.py)) before reading the target request or calculating the fund's available balance. Acquiring the write lock up front prevents SQLite's default deferred transactions from reading a stale balance before attempting to upgrade to a write lock. Both the affordability check and the `Pending → Approved` update commit in that same transaction; any competing writer waits on the write lock and then reads the updated balance after the first approval commits. If lock contention exceeds the bounded 5-second timeout, the transaction rolls back and returns `BUSY`, leaving business state unchanged for safe retry.

In [tests/test_workflow.py](tests/test_workflow.py#L80) (`test_a3_competing_approvals_cannot_overspend`), two threads on independent SQLite connections race via a barrier to approve separate $300 requests against a $500 fund. Exactly one succeeds, the other returns `INSUFFICIENT_FUNDS` while remaining `Pending`, and `$200` (`20000` cents) remains available.

## Time and scope

**Actual active time:** 1 hour and 55 minutes.

**Completed:** Specification with significant revisions and requirement-to-test mapping ([SPEC.md](SPEC.md)), persistent SQLite storage with separate repeatable reset, local MCP stdio server with 9 validated tools, reproducible 3-session client demo, and 52 passing automated tests.

## Known limitations

- **Local fixture identity only:** Caller identity comes from a trusted `FUNDING_STAFF_ID` environment variable (one role and one nonprofit per fixture); there is no OAuth/JWT verification, token expiry/revocation, or multi-nonprofit/multi-role membership.
- **Simulated payments and simplified financial lifecycle:** `record_payment` only flips `Approved → Paid` in SQLite—there is no payment rail integration, external settlement state, payment reference/receipt metadata, partial payment, cancellation, reversal, or refund flow.
- **Single-node SQLite global write lock and derived balance scans:** `BEGIN IMMEDIATE` guarantees local non-overspending, but serializes writes across all nonprofits and funds on one host; it does not support horizontal multi-instance scaling, automated backups, or encryption at rest. Additionally, `get_fund_summary` (also called on every approval) derives balances by summing all `Approved` and `Paid` requests for the fund, so scan work grows with historical request volume.
- **Org-wide read scope within a nonprofit:** Per the exercise requirements, all three staff roles can read every participant, request, and fund summary in their nonprofit; there is no caseload-level PII restriction for case workers.
- **Unbounded list queries:** `list_participants`, `list_funds`, and `list_requests` return all matching rows without pagination, limits, or date-range filters.
- **Row-level audit fields rather than an append-only audit log:** The `request` table records who submitted, decided, and paid and when, but does not record authorization denials, rejection reasons, or administrative changes in an immutable event table; stderr logs are plain text without structured JSON or correlation IDs.
- **Simplified business rules:** No rejection reason field, grant-specific eligibility rules, dual-approval dollar thresholds, or participant/fund management tools.
- **Stdio-only transport:** Designed for local stdio only (no Streamable HTTP transport). In this Windows sandbox, the demo and wire tests use standard subprocess pipes rather than the SDK's async pipe launcher.

## Next priorities for production

1. **Hosted Streamable HTTP MCP + OAuth 2.1 Resource Server** *(per [SPEC.md](SPEC.md) Section 8)*: Serve over TLS with protected-resource metadata, validate JWTs or introspect opaque tokens, map verified `iss`/`sub` to active nonprofit staff records, enforce both OAuth scopes and business RBAC, and exclude bearer tokens from logs.
2. **Multi-tenant PostgreSQL + per-fund concurrency control:** Migrate from SQLite to managed Postgres with migrations and backups. Replace the global write lock with per-fund row locking (`SELECT ... FOR UPDATE` on the target fund) so nonprofits and funds do not block each other, maintain `committed_cents` and `paid_cents` on `fund` in the same transaction (backed by `CHECK (committed_cents + paid_cents <= allocation_cents)` and periodic reconciliation) to avoid growing `SUM` scans, and add Postgres Row-Level Security (RLS) as tenant-isolation defense-in-depth.
3. **Least-privilege caseload privacy:** Scope case worker reads to their assigned participant caseload for PII protection and optionally restrict org-wide grant summaries to program managers and finance staff.
4. **Append-only audit log and observability:** Add an immutable audit/event table covering transitions, rejection reasons, and denied calls alongside structured JSON logging, correlation IDs, metrics, and health checks.
5. **Real disbursement integration and financial lifecycle:** Integrate a payment provider using idempotency keys, split payment into initiation and settlement (`PaymentPending → Paid / PaymentFailed`), and add controlled cancellation, void, refund, and reconciliation workflows.
6. **Scale and workflow ergonomics:** Add cursor pagination and limits to all `list_*` tools, optional rejection reasons, and configurable approval thresholds and grant eligibility checks.
