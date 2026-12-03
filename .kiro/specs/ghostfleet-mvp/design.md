# Design: GhostFleet MVP


## Architecture
```
Kiro / Cursor / Codex / Claude Code
        | MCP stdio
        v
 ghostfleet MCP server --> Planner (WorkOrder -> Engine workflow plan)
        |                    |- Execution Router (deterministic policy)
        |                    |- Model Router (capability + quota + data policy)
        |                    `- BudgetLedger (USD + free quota)
        |-> ParentTaskPort --> pdx-local-ai (MCP stdio client) | Mock
        |-> Model Pool -----> NVIDIA | Cloudflare | AMD | Mock
        |-> Computer Pool --> Simular Box | LocalWorker | MockWorker
        `-> Evidence + Verifier --> prodocux Kernel + pdx-artifact-engine
```

## Key components
- `contracts/`: pydantic models for `WorkOrder`, `RouteDecision`, `Evidence`. No job state machine: that belongs to the Engine.
- `routing/ledger.py`: SQLite tables `quota_ledger, spend_ledger, route_decisions`. Domain data only.
- `planning/`: compile a Work Order into an Engine `runtime_provider_workflow` plan.
- `routing/router.py`: pure functions `route(order, registry, ledger) -> RouteDecision` including exclusion reasons.
- `providers/base.py`: `ModelProvider.complete(...)`, `ComputerProvider`; computer and model calls are exposed to the Engine as `ProviderAdapter` (`submit`, `query`) so the Engine owns pending, unknown, and reconcile.
- `bridges/pdx_local.py`: `ParentTaskPort` backed by MCP stdio to `pdx-local-ai`. Evidence-document mode: write evidence files into a registered source root, create a `doc_evidence_check` task, human runs `pdx-local task approve`.
- `evidence/verify.py`: the six checks in R5, then Kernel evidence bundle, then Engine run manifest.
- `dashboard/`: stdlib HTTP server rendering from the SQLite store.

## Recovery protocol
Owned by the published Engine (`RuntimeWorkflowService`, `ExternalOperationService`). GhostFleet supplies:
1. A stable idempotency key per Child Job.
2. A provider adapter `submit` that tags the remote resource with that key.
3. A provider adapter `query` that finds the remote resource by that key, so the Engine can reconcile an unknown operation without resending.
## Verified facts from the Day-0 spike
- `pdx-local-ai` MCP exposes 14 tools. `create_task(doc_evidence_check)` requires `params.source_root_ids` and `params.questions=[{field,question}]`, then waits in `awaiting_approval`.
- `search_documents` returns citations with `source_sha256` and a `receipt_id`.
- Engine exposes `ArtifactRuntime`, `RuntimeWorkflowService`, and `ExternalOperationService`. Their exact authority and payload requirements are to be confirmed by the first Engine spike.

## Engine and Kernel mapping (verified against the pinned PyPI releases)
| Need | Published capability used |
| --- | --- |
| Job state, attempts, budgets | `RuntimeWorkflowService.create` with a `pdx_runtime_provider_workflow_plan_v2` plan. Replaying the same idempotency key returns the existing workflow. |
| Lease and fencing | `activate_provider` / `activate_check` issue a lease token; an update with a stale token is rejected with `CLAIM_STALE`. |
| Crash recovery | `reconcile` marks expired leases stale and returns the step to `pending`; the next activation is attempt 2. |
| Deterministic verdict | The `check` step calls `prodocux_kernel.verification.evidence.verify_evidence_bundle`. The check update carries a `pdx_conformance_check_binding_v1` whose `payload_digest` equals the plan's `check_definition_digest` (the rule set SHA-256) and whose report artifact is the Kernel result. |
| A failing check | The workflow becomes `failed`, later steps cannot be activated (`WORKFLOW_NOT_ACTIVE`), and a receipt is frozen. |
| Receipt | `get_receipt` returns step receipts, final counters, and artifact edges after a terminal state. |

| Remote side effects | The computer step is a v3 `dispatch` step bound to an `ExternalOperationService` operation. The Engine persists a provider key before submit, allows one submit permit, and recovers only by `reconcile` calling the adapter's read-only `query`. GhostFleet never resubmits. |
| Human approval | An `authorization_register` from the issuer principal (the human operator) is required before the computer step can be activated. One approval allows one operation. |
| Model proposal | The model's patch proposal is imported as an immutable dynamic-dispatch decision receipt. The dispatch step can only execute the tool and arguments in that receipt. |
| Kernel verdict semantics | Per the Engine conformance-check contract, a Kernel `fail` is `does_not_conform`: the check step succeeds with the verified report, and GhostFleet blocks the next step and cancels the workflow. A failed check step means the evaluation could not run. |
| Trusted artifacts | Every artifact in a v3 receipt is re-read from the host artifact resolver when the receipt is frozen, so all reports go through one content-addressed store. |

Verified on 0.3.0a13 by `scripts/spikes/probe_external_operation.py` (worker killed after the remote accepted; restart re-activates the same operation, a second submit sends nothing, reconcile queries once and confirms success; parent receipt `completed`) and `scripts/spikes/probe_external_operation_full.py` (propose -> apply -> verify -> review; pass ends `completed`, fail ends `cancelled`).

Open: the v3 error vocabulary has no code for "the Kernel evaluation could not run". To be decided when that path is implemented; it is not needed for pass or fail verdicts.

## Testing strategy
- Property-based (Hypothesis): router never selects an excluded provider; ledger never goes negative and conserves totals; the plan compiler always produces a plan that validates against the Engine schema; verdict is never `succeeded` when any required check fails.
- Example-based: verifier rejects patches that edit tests; recovery demo scenario.
