# Requirements: GhostFleet MVP

## Introduction
GhostFleet accepts a Work Order with acceptance criteria and a budget, dispatches it across a Model Pool, an Agent entry point, and a Computer Pool, recovers from interruption, and decides success with deterministic verification.

Demo scenario: fix a small Python repository with failing tests within a $1 budget using free-tier models.

## Requirements

### R1. Work Order contract
**User story:** As a developer, I want to state a task with acceptance criteria, budget, and data policy, so that routing and verification follow my rules.

1. WHEN a Work Order is submitted THEN the system SHALL validate it against the WorkOrder schema and reject invalid orders with a field-level error.
2. The Work Order SHALL contain: objective, repository reference, protected paths, `max_usd`, `free_only`, `data_classification`, `allowed_destinations`, `max_runtime_minutes`, and acceptance checks.
3. WHEN `paid_fallback_requires_approval` is true AND a paid provider would be needed THEN the system SHALL pause in `awaiting_approval` instead of spending.

### R2. Provider registry and routing
**User story:** As a developer, I want resources chosen by capability, quota, and policy, so that free resources are used first and policy is never bypassed.

1. The Registry SHALL describe each provider with kind, capabilities, limits, policy, and health.
2. WHEN routing THEN the Router SHALL exclude any provider that violates data classification, `allowed_destinations`, remaining budget, or health state.
3. The Router SHALL produce the same route for the same inputs and registry state (deterministic).
4. WHEN a provider returns HTTP 429 THEN the system SHALL honor Retry-After, record the event in the quota ledger, and MAY fall back to another permitted provider. It SHALL NOT rotate accounts.
5. The system SHALL run end-to-end with only Mock providers and no network.

### R3. Job scheduling and state
1. A Work Order SHALL be compiled into a PDX Artifact Engine runtime-provider workflow plan. Each Child Job SHALL be one step of that plan.
2. Job state, leases, attempt fencing, cancellation, and receipts SHALL be owned by the published `pdx-artifact-engine` package. GhostFleet SHALL NOT keep a second copy of job state.
3. A Child Job SHALL NOT be able to set the Work Order to `succeeded`.
4. IF the pinned Engine version cannot express a required behavior THEN the affected flow SHALL fail with an error naming the missing capability, the package and version, and the upstream request id. It SHALL NOT fall back to a private implementation.

### R4. Recovery
1. Remote side effects SHALL be registered and submitted through the Engine external-operation lifecycle (pending, unknown, reconcile) with a stable idempotency key.
2. WHEN the controller restarts and finds an operation in an unknown state THEN it SHALL reconcile by querying the remote side through the provider adapter's `query`.
3. WHEN reconciliation shows the effect already happened THEN the system SHALL NOT repeat it.
4. The Dashboard and CLI SHALL show the recovery steps taken, taken from Engine receipts.

### R5. Deterministic verification
1. The Verifier SHALL independently re-run the acceptance tests on a clean local checkout with the produced patch.
2. The Verifier SHALL fail the Work Order if: previously failing tests still fail, total test count decreased, protected or test files were modified, diff exceeds limits, or spend exceeds `max_usd`.
3. Verification results SHALL be converted to typed evidence and judged by the published ProDocuX Kernel evidence verifier. IF the Kernel call fails THEN the Work Order SHALL NOT become `succeeded`. The outcome SHALL be recorded in a PDX Artifact Engine run manifest.
4. A second-opinion LLM review SHALL be stored as advisory evidence and SHALL NOT affect the verdict.

### R6. Human approval and parent task
1. WHEN a Work Order starts THEN the system SHALL create a Parent Task in `pdx-local-ai` and wait for human approval done through the operator CLI.
2. IF `pdx-local-ai` is not installed THEN the system SHALL use a Mock Parent Task port and label the run `mock-approval`.

### R7. Agent integration
1. The system SHALL expose an MCP stdio server with four tools: `submit_work_order`, `get_status`,
   `list_providers`, `get_quota`. These four are the current public MCP interface.
2. `resume` is a **CLI command** (`ghostfleet resume --id <id>`), not an MCP tool. It is used by an
   operator after a crash, not by an agent session.
3. The same Core SHALL be callable from Kiro, Cursor, Codex and Claude Code without code changes. SDK contract tests
   (same argv/env as Codex config.toml) pass in the test suite. Native client tool-call mounting is
   outside the current verified GhostFleet scope. Earlier Cursor tests of pdx-local-ai do not
   establish a native Cursor-to-GhostFleet test.
4. A `SKILL.md` SHALL describe usage for agents.

### R8. Dashboard
1. A local read-only Web Dashboard SHALL show the Job timeline, provider selection reasons, quota ledger, evidence, verification verdict, and recovery events.
2. The Dashboard SHALL work from the same SQLite store with no extra service.

### R9. Security
1. Provider keys SHALL come from environment variables only and SHALL NOT be written to any store, log, or evidence.
2. Provider keys SHALL NOT be passed to computer workers.
3. Secrets SHALL be redacted from events and errors.

### R10. Public dependency provenance
1. `prodocux` and `pdx-artifact-engine` SHALL be installed from PyPI at pinned versions, with a lock file recording each file URL and SHA-256.
2. A verification command SHALL confirm distribution metadata and the import path of both packages come from site-packages, not a local checkout.
3. A negative test SHALL show that removing or breaking a required Kernel or Engine call prevents success.

### R11 (design notes). Accepted limitations

**Verifier safety boundary**: The local verifier re-runs tests on the same machine as GhostFleet.
Clearing the environment prevents secret inheritance, but does not prevent the test process from
reading local files or making network calls. This is documented. For stronger isolation, run the
entire GhostFleet process, including baseline and verifier, in an externally managed sandbox.
Selecting a cloud `ComputerProvider` alone does not isolate those local processes.

**Snapshot binding**: `pack_repo` is called twice with identical parameters: once to build the
snapshot sent to the computer (`submit`), once for the verifier's independent re-run (`verify`).
The model prompt uses the same `_SKIP_FILE` / `_SKIP_DIRS` exclusion rules. Any change to the
repository between these two calls could produce different results. This is accepted for the
current scope: a single-machine, single-operator demo where the Work Order window is a short
uncontrolled interval. No repository lock or TOCTOU guarantee is provided.
