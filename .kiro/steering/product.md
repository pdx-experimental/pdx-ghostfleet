---
inclusion: always
---

# GhostFleet product rules

GhostFleet routes one verifiable Work Order across three resource pools: Model Pool (NVIDIA, Cloudflare, AMD), Agent entry points (Kiro, Cursor, Codex, Claude Code via MCP), and Computer Pool (Simular Box, local worker, mock worker).

## Non-negotiable invariants
- A model, an agent, or a worker never decides that a Work Order succeeded. Only the deterministic verifier can move a Work Order to `succeeded`. An LLM opinion is advisory evidence only.
- Routing is deterministic policy first. An LLM may suggest a route but cannot override budget, privacy, or approval rules.
- Every remote side effect goes through the Engine external-operation lifecycle with an idempotency key. After a crash the state is `unknown` and must be reconciled by querying the remote side. Never resend blindly.
- A patch must not modify test files or protected paths listed in the Work Order.
- Free-tier quotas are tracked in a separate ledger from USD spend. `max_usd` does not convert free quota into dollars.
- Never rotate accounts or keys to get around a provider's rate limit or terms.

## Kernel and Engine rules (mandatory)
- Use only the published PyPI `prodocux` and `pdx-artifact-engine`, at pinned versions. No editable installs, local checkouts, or copied source.
- Do not reimplement what they already provide (job state, leases, reconcile, receipts, evidence verification). Check the published API first.
- If the pinned version lacks a needed capability, fail loudly with the missing capability, package, and version. Never fake success or silently degrade.

## Pre-existing components (disclose in README and Devpost)
`prodocux==0.3.0rc13`, `pdx-artifact-engine==0.3.0a13`, and the `pdx-local-ai` v0.0.1 Windows release are public dependencies. Everything under `src/ghostfleet` was written during the Kiroween 2026 submission period.
