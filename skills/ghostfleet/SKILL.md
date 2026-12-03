---
name: ghostfleet
description: Hand a failing-test fix to GhostFleet, which routes it to free models and a cloud computer, waits for human approval, and reports a deterministic verdict.
---

# Using GhostFleet from an agent

MCP clients use the same four tools described below. Setup instructions cover Kiro, Cursor and
Codex; Kiro CLI is demonstrated live. Antigravity participated in review, which does not establish
native MCP execution. Claude Code was not used or tested. For Cursor configuration, see the
README's agent setup section. Client tool permission does not authorize
the patch; human approval remains in the pdx-local-ai Task Harness.

GhostFleet is an MCP server. Use it when a repository on this machine has failing tests and the user
wants the fix produced and checked using their configured provider quotas. Availability and cost
depend on the provider and account; no perpetual free quota is promised.

The test command is set by the server operator at startup, not by the agent. Submit only the
repository path, objective, and Work Order id. Only submit repositories that the operator has
trusted and placed on this machine; GhostFleet is designed for the synthetic demo repository
(`examples/broken_repo`) and operator-prepared projects, not for arbitrary third-party code.

## Tools

- `list_providers`: which models and computers are configured. Call this first.
- `submit_work_order(objective, repo_path, work_order_id, ...)`: starts the work and returns at once.
  `test_command` is **not** a parameter — the operator sets it at server startup.
- `get_status(work_order_id)`: progress, the pdx-local-ai approval task id, the Kernel verdict and
  the Engine state.
- `get_quota`: free-quota balances (Cloudflare neurons, Simular Box credits).

## Rules

1. Never claim the work succeeded from your own reading of the patch or the logs. Report `succeeded`,
   `kernel_verdict` and `engine_state` from `get_status`. Only those decide success.
2. When `approval_task_id` appears, tell the user to review the approval document and approve it in
   their terminal:
   ```
   pdx-local task show <id> --profile-dir <profile>
   pdx-local task approve <id> --profile-dir <profile>
   ```
   First open `approval-<work_order_id>.md` in the configured `evidence_dir` to read the full diff;
   `task show` displays task metadata. You cannot approve it, and you must not try.
3. Set `data_classification` honestly. `internal` or `sensitive` keeps all content on this machine,
   which may mean no model can be used.
4. Do not edit test files to make a Work Order pass. GhostFleet rejects patches that touch tests or
   protected paths.
5. One Work Order at a time. Use a new `work_order_id` for each submission.
6. After GhostFleet submits its report, inspect the parent task's actual state. The host may verify
   it as `succeeded` or require operator review (`needs_review`). Submission alone is not success.
