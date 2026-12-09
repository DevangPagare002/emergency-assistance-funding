# Emergency assistance funding

## 1. Requirements

### Users & Roles (Within Each Nonprofit)
- **Case Worker (`case_worker`):** Reads nonprofit records/summaries; submits assistance requests for existing participants.
- **Program Manager (`program_manager`):** Reads nonprofit records/summaries; approves or rejects `Pending` requests.
- **Finance Staff (`finance_staff`):** Reads nonprofit records/summaries; records simulated full payments for `Approved` requests.
- **Participant:** Existing beneficiary record; never authenticates or calls tools directly.

### Goals & Explicit Non-Goals
- **Goals:** Replace spreadsheet tracking with a headless MCP tool server guaranteeing exact USD cent accounting, strict state transitions, atomic overspend protection, safe retry handling, role-based access control, and strict nonprofit tenant isolation.
- **Non-Goals (Out of Scope):** UI/frontend, real banking/payment APIs, live OAuth implementation (design-only in Section 8), remote HTTP/cloud deployment, LLM/agent orchestration, MCP resources/prompts, participant intake, grant/donor management, partial payments, cancellations, refunds, external payment failures.


Community Bridge needs to know what it can still promise from each grant fund while case workers, program managers, and finance staff act for existing participants.

| ID | Required outcome |
| --- | --- |
| FUND-01 | Staff can find participants and funds, list requests using optional filters, retrieve individual requests by ID, and read a fund’s allocation, committed, paid, and available amounts. |
| FUND-02 | A case worker submits an immutable request for one participant, purpose, positive USD amount, and fund. |
| FUND-03 | A program manager approves or rejects a Pending request. Approval reserves the full amount atomically and prevents overspending. |
| FUND-04 | Finance records one full simulated payment against an Approved request. |
| FUND-05 | Retries after lost replies and simultaneous calls have at most one effect per intended operation. |
| FUND-06 | Trusted identity, staff role, and nonprofit ownership govern every read and write. Invalid and unauthorized calls preserve business state. |
| FUND-07 | A pinned Python MCP SDK serves discoverable tools over local stdio with validated inputs, structured outputs, and stderr-only logs. |
| FUND-08 | Local storage survives restart. A separate repeatable reset seeds two synthetic nonprofits, each with participants, funds, and all three staff roles. |
| FUND-09 | Each request records the staff identity and UTC time of submission, decision, and payment as those transitions occur. Replays preserve the original attribution. |

## 2. Business behavior

### A request moves through one of two paths

A case worker creates a Pending request. The manager can approve it, promising the full amount, or reject it, ending the request. Only an Approved request can move to Paid, when finance records the payment. The original participant, fund, purpose and amount stay fixed. To correct a Pending submission, reject it and submit a new request with a fresh key.

| Action | First successful call | Replay on the same request |
| --- | --- | --- |
| Create | Insert Pending. Reserve zero. | Same caller, key, and inputs returns the original request with current status. Changed inputs under the same key return `KEY_CONFLICT`. |
| Approve | Pending → Approved if available covers the amount. Otherwise return `INSUFFICIENT_FUNDS` and keep Pending. | Approved or Paid returns the current request. Check status before affordability. |
| Reject | Pending → Rejected. No budget effect. | Rejected returns the current request. |
| Record payment | Approved → Paid. Read the full amount from the request. | Paid returns the current request, including when available is zero. |

### Retrying a call after a timeout

Idempotency means that repeating the same instruction produces at most one financial effect. If payment commits but the reply is lost, finance sends the same request ID again. The server finds Paid and returns the saved request with `replayed=true`. If the transaction rolled back, the server finds Approved and completes payment once with `replayed=false`. The same rule protects against two finance sessions acting together. For creation, the client generates its retry key before sending the first call because it may never receive the new request ID.

All other transitions return `INVALID_STATE`. Paid and Rejected are terminal. Replays require the same permissions and ownership checks as first calls. Each create key identifies one submission for one nonprofit and staff identity. Compare participant, fund, integer amount, and trimmed purpose. A fresh key represents a new submission even when those values match.

### Validate the submission before saving it

Accept only the declared fields. Require an existing participant and fund owned by the caller’s nonprofit, a retry key, and a purpose containing 1–500 characters after trimming. IDs and keys follow section 4. Accept an amount only as an integer count of USD cents between 1 and 9,007,199,254,740,991 inclusive. For $300.25 send 30025. Reject zero, negative, fractional, string and boolean amounts with `INVALID_INPUT`. A case worker may submit against an exhausted fund. Check available funds when the manager approves. Finance supplies only the request ID because the approved amount already determines the payment.

### Calculate the balance for one fund

| Figure in cents | Calculation within the caller’s nonprofit and selected fund |
| --- | --- |
| Allocation | Fixed amount stored on the fund |
| Committed | Sum of Approved request amounts |
| Paid | Sum of Paid request amounts |
| Available | Allocation − committed − paid |

Every fund must satisfy `committed >= 0`, `paid >= 0`, `available >= 0`, and `committed + paid <= allocation`.

For a $10,000 fund with no previous activity, submitting $300 leaves $10,000 available. Approval yields $300 committed, $0 paid and $9,700 available. Payment yields $0 committed, $300 paid and $9,700 available. Rejection from Pending leaves the full $10,000 available. Pending and Rejected requests contribute zero to both sums.

Treat empty sums as zero. Calculate all summary figures in one query. Every mutation uses an explicit transaction. Begin the write transaction before checking current status, key, or balance. If two $300 approvals compete for $500, the second writer reads the balance after the first commits and finds $200. Its request stays Pending. Commit before replying and roll back on failure. If a reply is lost, repeat the same action with its original key or request ID. Durable state determines the response.

## 3. Data model

| Entity | Stored fields and constraints |
| --- | --- |
| Nonprofit | ID (primary key), name. |
| Staff | ID (primary key and trusted fixture identity), name, nonprofit ID, role from case worker, program manager, finance. |
| Participant | ID (primary key), nonprofit ID, display name. |
| Fund | ID (primary key), nonprofit ID, name, optional description, nonnegative fixed allocation in USD cents. |
| Request | Generated primary ID, nonprofit ID, participant ID, fund ID, purpose, positive amount in cents, status, `submitted_by_staff_id`, `created_at`, `decided_by`, `decided_at`, `paid_by`, `paid_at`, creation retry key. Unique (nonprofit ID, submitting staff ID, retry key). |

Set `submitted_by_staff_id` and `created_at` on insertion. On approval or rejection, set `decided_by` and `decided_at`. On payment, set `paid_by` and `paid_at`, retaining the original approval. Take each actor from the trusted session and each timestamp from the server clock as an RFC 3339 UTC string ending in `Z`. Write these fields once in the same transaction as their transition. Failed calls and replays never write audit fields, even if another authorized employee retries.

Enforce paired presence by status in the database. Pending has both decision and payment pairs null. Approved and Rejected have only the decision pair populated. Paid has both pairs populated. Creation fields are always populated.

Use SQLite INTEGER cents throughout. Each owned row references its nonprofit. Enforce same-nonprofit references from request to participant, fund, and each recorded staff actor with composite foreign keys and matching unique parent keys. Enable foreign keys per connection. Use parameterized SQL, WAL mode, `isolation_level=None`, and `BEGIN IMMEDIATE` for writes. Use a bounded five-second lock wait. On timeout return `BUSY`. The Paid state itself records the simulated payment.

### SQLite schema

The checks enforce valid stored rows. The application enforces the allowed change from the previous status, the acting role, input types before SQLite conversion, and the available balance inside the transaction.

```sql
CREATE TABLE nonprofit (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL CHECK (length(trim(name)) > 0)
) STRICT;

CREATE TABLE staff (
    id TEXT PRIMARY KEY,
    nonprofit_id TEXT NOT NULL REFERENCES nonprofit(id),
    name TEXT NOT NULL CHECK (length(trim(name)) > 0),
    role TEXT NOT NULL CHECK (role IN ('case_worker', 'program_manager', 'finance_staff')),
    UNIQUE (nonprofit_id, id)
) STRICT;

CREATE TABLE participant (
    id TEXT PRIMARY KEY,
    nonprofit_id TEXT NOT NULL REFERENCES nonprofit(id),
    name TEXT NOT NULL CHECK (length(trim(name)) > 0),
    UNIQUE (nonprofit_id, id)
) STRICT;

CREATE TABLE fund (
    id TEXT PRIMARY KEY,
    nonprofit_id TEXT NOT NULL REFERENCES nonprofit(id),
    name TEXT NOT NULL CHECK (length(trim(name)) > 0),
    description TEXT,
    allocation_cents INTEGER NOT NULL CHECK (allocation_cents BETWEEN 0 AND 9007199254740991),
    UNIQUE (nonprofit_id, id)
) STRICT;

CREATE TABLE request (
    id TEXT PRIMARY KEY,
    nonprofit_id TEXT NOT NULL REFERENCES nonprofit(id),
    participant_id TEXT NOT NULL,
    fund_id TEXT NOT NULL,
    purpose TEXT NOT NULL CHECK (purpose = trim(purpose) AND length(purpose) BETWEEN 1 AND 500),
    amount_cents INTEGER NOT NULL CHECK (amount_cents BETWEEN 1 AND 9007199254740991),
    status TEXT NOT NULL DEFAULT 'Pending' CHECK (status IN ('Pending','Approved','Rejected','Paid')),
    retry_key TEXT NOT NULL CHECK (length(retry_key) BETWEEN 1 AND 128 AND retry_key = trim(retry_key)),
    submitted_by_staff_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    decided_by TEXT,
    decided_at TEXT,
    paid_by TEXT,
    paid_at TEXT,
    UNIQUE (nonprofit_id, submitted_by_staff_id, retry_key),
    FOREIGN KEY (nonprofit_id, participant_id) REFERENCES participant(nonprofit_id, id),
    FOREIGN KEY (nonprofit_id, fund_id) REFERENCES fund(nonprofit_id, id),
    FOREIGN KEY (nonprofit_id, submitted_by_staff_id) REFERENCES staff(nonprofit_id, id),
    FOREIGN KEY (nonprofit_id, decided_by) REFERENCES staff(nonprofit_id, id),
    FOREIGN KEY (nonprofit_id, paid_by) REFERENCES staff(nonprofit_id, id),
    CHECK ((decided_by IS NOT NULL) = (status <> 'Pending')),
    CHECK ((decided_at IS NOT NULL) = (status <> 'Pending')),
    CHECK ((paid_by IS NOT NULL) = (status = 'Paid')),
    CHECK ((paid_at IS NOT NULL) = (status = 'Paid'))
) STRICT;

CREATE INDEX request_by_status ON request(nonprofit_id, status, id);
CREATE INDEX request_by_fund ON request(nonprofit_id, fund_id, status);
CREATE INDEX request_by_participant ON request(nonprofit_id, participant_id, id);
```

## 4. MCP interface

Publish each row as a discoverable tool with its description, JSON input schema and output schema. In the schema shorthand below, fields marked `?` are optional and all others are required, objects reject additional properties, and arrays may be empty. Enforce these rules at runtime. IDs and retry keys are case-sensitive strings of 1–128 characters without surrounding whitespace. Purpose is a string trimmed to 1–500 characters. Cents are integers from zero through 9,007,199,254,740,991 inclusive, positive for request amounts. Reject booleans, strings, and fractional cents as amounts. Lists use ascending ID order.

Text arguments must encode as UTF-8 and contain no null characters. SQLite’s length checks stop at the first null character.

```text
Participant = {id: ID, name: string}
Fund        = {id: ID, name: string, description: string|null, allocation_cents: cents}
Request     = {id: ID, participant_id: ID, fund_id: ID, purpose: string,
               amount_cents: positive_cents, status: Pending|Approved|Rejected|Paid,
               submitted_by_staff_id: ID, created_at: UTC_timestamp,
               decided_by: ID|null, decided_at: UTC_timestamp|null,
               paid_by: ID|null, paid_at: UTC_timestamp|null}
Mutation    = {request: Request, replayed: boolean}
Summary     = {fund_id: ID, currency: "USD", allocation_cents: cents,
               committed_cents: cents, paid_cents: cents, available_cents: cents}
Failure     = {error: {code: error_code, message: string}}
```

| Tool | Arguments | Success data | Description and effect |
| --- | --- | --- | --- |
| `list_participants` | `{}` | `{participants: Participant[]}` | Find existing participants in the caller’s nonprofit. Read only. |
| `list_funds` | `{}` | `{funds: Fund[]}` | Find selectable funds and allocations. Read only. |
| `create_request` | `{participant_id: ID, fund_id: ID, purpose: string, amount_cents: positive_cents, retry_key: key}` | Mutation | Submit assistance or recover a previous submission. |
| `approve_request` | `{request_id: ID}` | Mutation | Reserve the requested amount on approval. |
| `reject_request` | `{request_id: ID}` | Mutation | Close a Pending request as Rejected. |
| `record_payment` | `{request_id: ID}` | Mutation | Record the full simulated payment. |
| `list_requests` | `{status?: Status, participant_id?: ID, fund_id?: ID, submitted_by_staff_id?: ID}` | `{requests: Request[]}` | Discover requests in the caller’s nonprofit. Each result includes the ID for review or payment. Read only. |
| `get_request` | `{request_id: ID}` | Request | Read the current request and status. |
| `get_fund_summary` | `{fund_id: ID}` | Summary | Read the selected fund’s current balances. |

**Request filters.** All three roles may call `list_requests({})` to retrieve every request in their nonprofit in ascending request ID order. Supplied filters require exact matches and combine with AND. Omit unused filters. Explicit null, extra fields (including `nonprofit_id`), and status values outside the case-sensitive enum `Pending`, `Approved`, `Rejected`, `Paid` return `INVALID_INPUT`. Resolve participant, fund, and submitting staff IDs within the caller’s nonprofit. Foreign and unknown filter IDs return the same `NOT_FOUND` response. Valid filters with no matching requests return `{"requests":[]}`. Each call reads current committed state.

Publish only the success object from the tool table as its `outputSchema`. On success set `isError: false` and return the validated object in `structuredContent`. On a recognized tool’s validation or execution failure set `isError: true` and return the shared Failure object in `structuredContent`. In both cases include the same object serialized as JSON in a text block in `content`. Clients read `isError` first and validate each successful response against the advertised schema. On mutation success, `replayed` is true only for an already completed action. Malformed protocol messages and unknown tool names use standard MCP protocol errors. [MCP tool contracts](https://modelcontextprotocol.io/specification/2025-11-25/server/tools)

| Error code | Meaning |
| --- | --- |
| `INVALID_INPUT` | Missing, extra, mistyped, or out-of-range tool argument. |
| `FORBIDDEN` | The fixture role cannot call this tool. |
| `NOT_FOUND` | An input participant, fund, submitting staff member, or request is absent from the caller’s nonprofit. Use the same generic message for foreign and unknown IDs. |
| `KEY_CONFLICT` | The caller reused a creation key with different valid inputs. |
| `INVALID_STATE` | The requested decision or payment conflicts with the stored state. |
| `INSUFFICIENT_FUNDS` | The Pending request exceeds this fund’s available balance. |
| `BUSY` / `INTERNAL_ERROR` | Lock wait expired / unexpected server failure. Return a generic message and keep diagnostics on stderr. A retry uses the original operation identity. |

## 5. Permissions and trust boundaries

| Tools within the caller’s nonprofit | Case worker | Program manager | Finance staff |
| --- | --- | --- | --- |
| List participants, funds and requests, get a request or fund summary | Allow | Allow | Allow |
| Create request | Allow | Deny | Deny |
| Approve or reject Pending request | Deny | Allow | Deny |
| Record payment on Approved request | Deny | Deny | Allow |

- **Session identity.** At startup resolve the trusted launcher’s `FUNDING_STAFF_ID` to a staff row. Take the role and nonprofit from that row for the lifetime of the session. Missing or unknown identity ends startup with a nonzero exit and `UNKNOWN_IDENTITY` on stderr.
- **Authorization order.** Validate the tool arguments, check the session role, then look up the referenced records. A disallowed role receives `FORBIDDEN` before the server looks up the target. Apply these checks to retries too.
- **Nonprofit scope.** Bind the session nonprofit in every business query, including lists, aggregates, retry-key lookups and writes. Foreign and unknown IDs receive the same `NOT_FOUND` response. Composite foreign keys also prevent an inconsistent cross-nonprofit relationship from being saved.
- **Untrusted content.** Tool arguments express the requested action. Reject extra authority fields such as `role` and `nonprofit_id` with `INVALID_INPUT`. Prompts, stored purposes and fund descriptions are free text. They have no path to the session identity or permission checks. Bind values using parameterized SQL and take audit actors only from the authenticated session.

## 6. Acceptance criteria

| Check | Requirement IDs | Inputs and expected evidence |
| --- | --- | --- |
| A1 | FUND-01–04, FUND-07 | Via stdio, discover the nine tools and validate their schemas. Look up fixtures, submit $300 against $10,000, then open a fresh manager session, list Pending requests, and approve the returned ID. Open a fresh finance session, list Approved requests, and pay the returned ID. In dollars, (committed, paid, available) goes (0,0,10000) → (300,0,9700) → (0,300,9700). Retrieve the Paid request. |
| A2 | FUND-02–04 | Reject a Pending request twice. The second reply has replayed=true. Approval or payment afterward returns INVALID_STATE. Paying a Pending request also fails. Verify balances after each failure. |
| A3 | FUND-03 | Race two $300 Pending approvals on independent connections against $500. Exactly one succeeds, the other returns INSUFFICIENT_FUNDS. One stays Pending and $200 remains available. |
| A4 | FUND-02–05 | Approve $300 against $300. Submit another $50 successfully, then fail its approval. Retry the first approval, pay the first request at $0 available, discard its reply, reconnect, and retry payment and approval. Final totals are (0,300,0). |
| A5 | FUND-02, FUND-05 | Concurrent identical creates with the same key yield one request ID. Changing amount with that key yields KEY_CONFLICT. A fresh key creates a distinct request. Force a pre-commit failure, verify rollback independently, then retry successfully. |
| A6 | FUND-06–07 | Exercise each write tool with an unauthorized role. Foreign and unknown IDs yield identical NOT_FOUND results for authorized callers. Check foreign participant and fund separately on create. Missing/unknown identity fails startup. Extra role or amount fields, blank purpose, zero, negative, boolean and fractional amounts yield INVALID_INPUT. Check both nonprofits’ stored state after denials. |
| A7 | FUND-07–08 | Reset twice and compare fixtures. Create a request, restart without reset, then retrieve it. Parse stdout as MCP and capture logs separately. Run the demo and an automated end-to-end MCP test against isolated seed data. |
| A8 | FUND-01, FUND-06–07 | Seed requests across two nonprofits with different statuses, participants, funds, and creators. For each role, list with no filters and verify only local IDs in ascending order. Test each filter alone and all four together, including a valid combination with zero matches. Compare foreign and unknown filter errors. Check invalid status, explicit null and extra arguments. After approval verify the ID leaves the Pending results and appears in Approved. |
| A9 | FUND-02–06, FUND-09 | With distinct staff identities and controlled UTC times, assert the exact actors, times, and nulls after creation, approval, payment, and a separate rejection. Verify them via mutation, get and list results after restart. Retry with a different authorized manager or finance employee, force rollback before commit, and try supplying audit fields as input. Verify original attribution, no partial writes, and INVALID_INPUT for client-supplied fields. |
| A10 | FUND-07 | Via MCP discovery verify each of the nine output schemas accepts its success fixture and rejects a Failure fixture. Call each tool successfully and validate the result. Trigger invalid input and a business failure through MCP. Assert isError=true, the expected Failure code in structuredContent, and identical JSON data in text content. |

## 7. Implementation methodology

| Order and dependency | Work and review gate |
| --- | --- |
| 1 · Before coding | Review the saved specification against the assignment and approve the assumptions and tool contracts. |
| 2 · After approval | Build SQLite schema, fixtures and separate reset entry point. Inspect foreign keys and uniqueness. Verify deterministic reset and restart persistence (A7). |
| 3 · After storage | Implement the role-scoped operations and transactions. Review all SQL predicates, rollback paths and retry checks. Run A2–A6 and the storage checks in A9 against temporary databases, including the two-connection race. |
| 4 · After operations | Expose tools through stdio and add the demo and MCP tests. Inspect actual discovery schemas and wire replies for valid and invalid calls. Run A1 and A6–A10 through the public interface. |
| 5 · Before submission | Run the locked environment, full pytest suite and demo from reset. Map every requirement to actual source and test names. Report observed results, failures, unrun checks, actual active time, limitations and next priorities. |

For AI-assisted work, give each task its requirement IDs, allowed files, contracts, and acceptance checks. Review the diff and run independent checks before accepting it. Preserve three brief examples covering specification, planning or coding, and debugging or verification. Record the prompt excerpt, suggestion, observed evidence, and any genuine correction. Stop at three hours of total active work including AI interactions and specification.

### Significant revisions

- Added `list_requests` with optional exact-match filters (`FUND-01`, `A8`) so fresh manager and finance sessions can find pending and approved queues without out-of-band request IDs.
- Added staff and UTC timestamp attribution (`FUND-09`, `A9`) so submissions, decisions, and payments record who acted and when and remain unchanged on replay.
- Separated success-only tool `outputSchema` definitions from structured `isError: true` failure responses (`FUND-07`, `A10`) so MCP clients validate successful replies consistently.

### Requirement, implementation responsibility, and result

| Requirement | Responsible implementation | Verified result |
| --- | --- | --- |
| FUND-01 | `queries.py` scopes lookup, filters, and summaries. `server.py` publishes the operations. | A1 and A8 in `test_mcp_server.py` verify discovery, scoped lookups, and filtered queues. |
| FUND-02 | `validation.py` checks submissions. `service.py` saves Pending requests. | A1 verifies submission over stdio. A2, A4, and A5 in `test_workflow.py` verify state and financial effects. |
| FUND-03 | `service.py` checks available cents inside the write transaction from `db.py`. | `test_a3_competing_approvals_cannot_overspend` races two $300 approvals on separate connections against $500. One succeeds, one returns `INSUFFICIENT_FUNDS`, and $200 remains. |
| FUND-04 | `service.py` and `queries.py` move the reserved amount to paid. | A1 verifies payment through MCP. A4 verifies payment at zero available and a safe retry. |
| FUND-05 | `service.py` resolves creation keys and transition replays. `db.py` rolls back failed writes. | A4 and A5 verify replay, key conflicts, concurrent creation, and rollback. A9 verifies retries preserve audit attribution over stdio. |
| FUND-06 | `identity.py`, `service.py`, and `queries.py` enforce role and nonprofit scope. | A6 in `test_access.py` and `test_mcp_server.py` verifies denied actions, isolated records, invalid inputs, and startup rejection. |
| FUND-07 | `server.py` and `mcp_contracts.py` own stdio, schemas, annotations, and structured results. | A1 and A10 verify all nine success shapes and structured errors. The wire tests verify stdout framing and stderr diagnostics. |
| FUND-08 | `db.py` persists local data. `seed.py` resets fixtures. `demo.py` runs against isolated data. | A7 in `test_storage.py`, `test_mcp_server.py`, and `test_demo.py` verifies reset, reopen, fresh sessions, and the standalone demo. |
| FUND-09 | `service.py` and `queries.py` write audit fields with each transition. | A9 in `test_workflow.py` checks exact times with an injected clock. The stdio A9 test checks persisted audit fields, injected database failure, and replay under different staff identities. |

All **52 tests passed** with `uv run --locked python -m pytest -q`. The standalone `uv run --locked funding-demo` completed with **30,000 paid, zero committed, and 970,000 available USD cents**. The SDK's async subprocess launcher hit a Windows named-pipe permission error in this workspace. The demo and wire tests use ordinary subprocess pipes and verified the MCP server over stdio with protocol version `2025-11-25`. Setup, reset, launch, demo, and test commands are in [README.md](README.md) and [AGENTS.md](AGENTS.md).

## 8. Production security note

An HTTP deployment would act as an OAuth protected resource over TLS. Publish protected-resource metadata pointing to the existing authorization provider. Clients obtain an access token for this server and send it as a bearer token. For JWTs, verify signature using the trusted issuer’s keys and allowed algorithms, issuer, audience, expiry and applicable validity window. For opaque tokens, use authenticated introspection and verify active status and intended audience. Map the verified issuer and subject to an active local staff membership. Require both the token’s appropriate scope and the business role and ownership checks in section 5. Reject invalid tokens with HTTP 401 and insufficient permissions with 403. Keep bearer tokens out of logs. [MCP authorization specification](https://modelcontextprotocol.io/specification/2025-11-25/basic/authorization)

## 9. Open questions and working assumptions

| Clarify with Community Bridge | Assumption for this version |
| --- | --- |
| Who determines whether the purpose qualifies for a particular grant? | Staff select one fund from their nonprofit. The manager reviews suitability before approval. Track fixed allocations per fund. Donor identities, grant receipts, and automated purpose restrictions are outside this workflow. |
| Can case workers submit against an exhausted fund? | Keep it visible and allow submission. Insufficient funds prevent approval and leave the request Pending. |
| Can two identical rent requests be legitimate? | Yes. Only reuse of the caller’s creation key denotes a retry. Keep keys for the lifetime of the request. |
| What must finance provide, and can a mistake be corrected? | Finance supplies the request ID. The stored amount is authoritative. For a wrong fund discovered while Pending, the manager may reject and the case worker may submit a corrected request with a fresh key. |
| How will reviewers find requests and staff identities? | List requests by status, participant, fund, or submitting staff member. Retrieve an individual request using its returned ID. Fixture staff have one role and one nonprofit per identity. Lists cover the small synthetic dataset. |
