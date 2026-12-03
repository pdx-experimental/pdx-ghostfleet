"""Human approval through pdx-local-ai's Task Harness, over its MCP stdio tools only.

GhostFleet writes the approval request as a document into its own evidence folder, re-indexes that
folder, and creates a `doc_evidence_check` task about it. The person approves in their terminal with
`pdx-local task approve <task_id>`. GhostFleet never holds approval capability on its connection
(no --can-approve-tasks / --can-review-tasks); it only waits for the task to leave awaiting_approval.

The connection is started with --can-trigger-refresh so it can re-index the evidence folder it writes.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ghostfleet.approval import ApprovalRequest

CallTool = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]
WAITING = {"draft", "awaiting_approval"}
# States that mean the human approved and the task is running or done.
# Every state NOT in WAITING and NOT in APPROVED_OR_DONE is treated as rejected.
APPROVED_OR_DONE = {"queued", "running", "waiting_input", "awaiting_verification", "succeeded"}
REJECTED = {"cancelled", "failed", "timed_out", "needs_review", "interrupted"}


class PdxLocalError(RuntimeError):
    pass


@dataclass(frozen=True)
class PdxLocalConfig:
    exe: Path
    catalog: Path
    profile_dir: Path
    workspace_id: str
    principal_id: str
    evidence_dir: Path
    evidence_root_id: str

    def service_args(self) -> list[str]:
        return ["service", "--catalog-path", str(self.catalog), "--workspace-id", self.workspace_id,
                "--principal-id", self.principal_id, "--can-trigger-refresh"]


def approval_document(item: ApprovalRequest) -> str:
    sha = hashlib.sha256(item.patch.encode("utf-8")).hexdigest()
    return "\n".join([
        f"# GhostFleet approval request {item.work_order_id}",
        "",
        f"Work Order: {item.work_order_id}",
        f"Computer: {item.computer_id}",
        f"Patch SHA-256: {sha}",
        f"Test command: {item.test_command}",
        f"Summary: {item.summary}",
        "",
        "```diff",
        item.patch.rstrip("\n"),
        "```",
        "",
    ])


class PdxLocalApprover:
    label = "pdx-local-ai"

    def __init__(self, config: PdxLocalConfig, *, call_tool: CallTool | None = None,
                 poll_seconds: float = 3.0, timeout_seconds: float = 900.0, print_fn=print) -> None:
        self.config = config
        self._call_tool = call_tool
        self.poll_seconds = poll_seconds
        self.timeout_seconds = timeout_seconds
        self._print = print_fn
        self.last_task_id: str | None = None
        self.gather_result: dict[str, Any] | None = None

    def request(self, item: ApprovalRequest) -> str | None:
        return asyncio.run(self._with_tools(lambda call: self._request(call, item)))

    def release(self, reason: str) -> None:
        """Complete the doc_evidence_check task properly instead of cancelling it.

        Flow:
          1. If the task is still in the `gather` step, run a search, pick evidence,
             and submit the gather step.
          2. If the task moves to the `report` step, write a candidate answer and
             submit the report step with `submit_task_result`.
          3. If the task has already finished or the evidence steps cannot proceed,
             cancel as a last resort so the workspace slot is freed.

        The result JSON is saved to `<evidence_dir>/../pdx-task-<id>.json` for audit.
        GhostFleet never holds --can-approve-tasks or --can-review-tasks; the task
        reaches `awaiting_verification` and waits for the host operator to review it.
        """
        if not self.last_task_id:
            return
        task_id = self.last_task_id

        async def body(call: CallTool) -> None:
            closed = False
            try:
                self.gather_result = await self._gather(call, task_id)
                closed = await self._report(call, task_id, reason)
            except PdxLocalError as exc:
                self.gather_result = {"error": str(exc)}
            if not closed:
                await call("cancel_task", {"task_id": task_id, "reason": reason})
            # Save the final task state for audit regardless of outcome.
            envelope = await call("get_task", {"task_id": task_id})
            capture = self.config.evidence_dir.parent / f"pdx-task-{task_id}.json"
            capture.write_text(json.dumps({"gather": self.gather_result, "task": envelope}, indent=2),
                               encoding="utf-8")

        asyncio.run(self._with_tools(body))

    async def _report(self, call: CallTool, task_id: str, reason: str) -> bool:
        """Submit the `report` step of the doc_evidence_check task.

        Real schema confirmed from live pdx-local-ai v0.0.1 (2026-12-02 probe):
          write_candidate: { name: str(3-69 chars), content: str(1+ chars) } — both required
          submit_step:     { artifact: object } — artifact is free JSON

        Returns True when submit_step was dispatched (task enters awaiting_verification).
        Returns False when the task is not ready for the report step.
        GhostFleet never holds --can-approve-tasks; the host operator reviews the result.
        """
        import secrets as _secrets
        task = await call("get_task", {"task_id": task_id})
        state = task.get("state", "")
        envelope = task.get("envelope") or {}
        # Only proceed when we are in the report step with both actions available.
        if state not in APPROVED_OR_DONE or envelope.get("step_id") != "report":
            return False
        available = set(envelope.get("available_actions") or [])
        if "write_candidate" not in available or "submit_step" not in available:
            return False

        # name: 3–69 chars with .json extension (confirmed schema: name required, .json accepted)
        candidate_name = f"gf-{task_id[:20]}.json"  # e.g. "gf-4942fd0e-fd85-46ce.json" = 28 chars

        gathered = self.gather_result or {}
        evidence_ids_found = gathered.get("evidence_ids", [])
        # patch_sha256 must come from the approval document read during _gather.
        # If it is missing, we cannot submit a truthful artifact — fail rather than fabricate.
        patch_sha = gathered.get("patch_sha256")
        if not patch_sha or not patch_sha.strip():
            raise PdxLocalError(
                "patch SHA not available from gather step; cannot submit a truthful artifact"
            )

        content = (
            f"GhostFleet result.\n"
            f"Reason: {reason[:200]}\n"
            f"Evidence IDs cited: {evidence_ids_found[:4]}\n"
        )

        ikey_wc = f"gf-wc-{task_id[:16]}-" + _secrets.token_hex(4)
        wc_resp = await call("dispatch_task_action", {
            "task_id": task_id, "action": "write_candidate",
            "arguments": {"name": candidate_name, "content": content},
            "idempotency_key": ikey_wc,
        })
        # write_candidate may return an empty body on success; that is normal.
        wc = wc_resp if isinstance(wc_resp, dict) else {}
        if wc.get("error"):
            return False

        # submit_step artifact: items array with field/value/evidence_ids
        # Confirmed from live probe 2026-12-02: items[{field, value, evidence_ids}] is accepted.
        items = [{
            "field": "patch_sha256",
            "value": patch_sha,
            "evidence_ids": evidence_ids_found[:1] if evidence_ids_found else [],
        }]
        ikey_ss = f"gf-ss-{task_id[:16]}-" + _secrets.token_hex(4)
        ss_resp = await call("dispatch_task_action", {
            "task_id": task_id, "action": "submit_step",
            "arguments": {"artifact": {"items": items}},
            "idempotency_key": ikey_ss,
        })
        ss = ss_resp if isinstance(ss_resp, dict) else {}
        # accepted=True means the step was submitted; task enters needs_review (host reviews it).
        return bool(ss.get("result", {}).get("accepted", False)) or ss.get("state") is not None

    async def _gather(self, call: CallTool, task_id: str) -> dict[str, Any]:
        task = await call("get_task", {"task_id": task_id})
        if task["state"] not in {"queued", "running"} or (task.get("envelope") or {}).get("step_id") != "gather":
            return {"skipped": f"task is {task['state']}"}
        question = task["params"]["questions"][0]["question"]
        work_order = question.rsplit(" ", 1)[-1].rstrip("?")
        doc = (self.config.evidence_dir / f"approval-{work_order}.md").read_text(encoding="utf-8")
        sha = next(line.split(": ", 1)[1] for line in doc.splitlines() if line.startswith("Patch SHA-256: "))
        searched = await call("dispatch_task_action", {
            "task_id": task_id, "action": "search", "arguments": {"query": f"Patch SHA-256 {sha}"},
            "idempotency_key": f"ghostfleet-search-{task_id}"})
        evidence_ids = (searched.get("envelope") or {}).get("enums", {}).get("evidence_ids") or []
        if not evidence_ids:
            return {"searched": True, "evidence_ids": [], "patch_sha256": sha,
                    "note": "no evidence returned"}
        submitted = await call("dispatch_task_action", {
            "task_id": task_id, "action": "submit_step",
            "arguments": {"artifact": {"selected_evidence_ids": evidence_ids[:4]}},
            "idempotency_key": f"ghostfleet-gather-{task_id}"})
        return {"evidence_ids": evidence_ids[:4], "patch_sha256": sha,
                "next": (submitted.get("envelope") or {}).get("next"),
                "state": submitted.get("state")}

    async def _request(self, call: CallTool, item: ApprovalRequest) -> str | None:
        self.config.evidence_dir.mkdir(parents=True, exist_ok=True)
        (self.config.evidence_dir / f"approval-{item.work_order_id}.md").write_text(
            approval_document(item), encoding="utf-8")
        await self._refresh(call)
        task = await call("create_task", {
            "template_id": "doc_evidence_check",
            "params": {"source_root_ids": [self.config.evidence_root_id],
                       "questions": [{"field": "patch_sha256",
                                      "question": f"What is the Patch SHA-256 in the GhostFleet approval request "
                                                  f"{item.work_order_id}?"}]},
            "idempotency_key": f"ghostfleet-approval-{item.work_order_id}",
        })
        task_id = task["task_id"]
        self.last_task_id = task_id
        profile = self.config.profile_dir
        self._print(f"\npdx-local-ai task {task_id} is waiting for your approval.")
        self._print(f"  Review:  pdx-local task show {task_id} --profile-dir \"{profile}\"")
        self._print(f"  Approve: pdx-local task approve {task_id} --profile-dir \"{profile}\"")
        self._print(f"  Reject:  pdx-local task cancel {task_id} --reason \"...\" --profile-dir \"{profile}\"")
        deadline = time.monotonic() + self.timeout_seconds
        while time.monotonic() < deadline:
            state = (await call("get_task", {"task_id": task_id}))["state"]
            if state not in WAITING:
                # Default-deny: only explicit APPROVED_OR_DONE states grant approval.
                # Any unknown or intermediate state is treated as rejected to be safe.
                if state in APPROVED_OR_DONE:
                    return f"pdx-local-task:{task_id}"
                return None
            await asyncio.sleep(self.poll_seconds)
        return None

    async def _refresh(self, call: CallTool) -> None:
        job = await call("refresh_source", {"source_root_id": self.config.evidence_root_id})
        for _ in range(60):
            status = await call("get_refresh_job", {"job_id": job["job_id"]})
            if status.get("stage") == "completed":
                return
            if status.get("stage") == "failed" or status.get("error_summary"):
                raise PdxLocalError(f"evidence refresh failed: {status.get('error_summary')}")
            await asyncio.sleep(0.5)
        raise PdxLocalError("evidence refresh did not finish")

    async def _with_tools(self, body: Callable[[CallTool], Awaitable[Any]]) -> Any:
        if self._call_tool is not None:
            return await body(self._call_tool)
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        params = StdioServerParameters(command=str(self.config.exe), args=self.config.service_args())
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()

            async def call(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
                result = await session.call_tool(name, arguments)
                text = result.content[0].text if result.content else "{}"
                if result.isError:
                    raise PdxLocalError(f"pdx-local-ai {name}: {text[:300]}")
                return json.loads(text)

            return await body(call)
