from __future__ import annotations

from pathlib import Path

import pytest

from ghostfleet.approval import ApprovalRequest
from ghostfleet.bridges.pdx_local import PdxLocalApprover, PdxLocalConfig, approval_document

ITEM = ApprovalRequest("wo-bridge-0001", "simular.box", "--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n",
                       "python -m unittest", "fix x")


def config(tmp_path: Path) -> PdxLocalConfig:
    return PdxLocalConfig(exe=Path("pdx-local.exe"), catalog=tmp_path / "catalog.sqlite", profile_dir=tmp_path,
                          workspace_id="00000000-0000-4000-8000-0000000000a1", principal_id="ghostfleet-local",
                          evidence_dir=tmp_path / "evidence", evidence_root_id="root-1")


class FakePdx:
    """Fake MCP call_tool that sequences through a list of task states on `get_task`."""

    def __init__(self, states):
        self.states = list(states)
        self.calls = []
        self.report_actions: list[str] = []

    async def __call__(self, name, arguments):
        self.calls.append((name, arguments))
        if name == "refresh_source":
            return {"job_id": "job-1", "stage": "scanning"}
        if name == "get_refresh_job":
            return {"job_id": "job-1", "stage": "completed", "error_summary": None}
        if name == "create_task":
            return {"task_id": "task-1", "state": "awaiting_approval"}
        if name == "get_task":
            state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
            return {"task_id": "task-1", "state": state,
                    "envelope": {"step_id": "report", "available_actions": ["write_candidate", "submit_step"]},
                    "params": {"questions": [{"question": "What is the Patch SHA-256 in the GhostFleet approval "
                                                          "request wo-bridge-0001?"}]}}
        if name == "cancel_task":
            return {"task_id": "task-1", "state": "cancelled"}
        if name == "dispatch_task_action":
            action = arguments.get("action", "")
            if action == "search":
                return {"state": "running", "envelope": {"enums": {"evidence_ids": ["ev-1", "ev-2"]}}}
            if action == "submit_step":
                return {"result": {"accepted": True, "artifact_sha256": "a" * 64, "state": "running"},
                        "envelope": {"step_id": "report", "next": "write_candidate"}}
            if action == "write_candidate":
                self.report_actions.append("write_candidate")
                return {}
            self.report_actions.append(action)
            return {}
        raise AssertionError(f"unexpected call: {name}({arguments})")


class FakeWithGather(FakePdx):
    """Simulates the full gather→report sequence.

    First get_task returns gather step; after gather's submit_step, subsequent
    get_task returns report step with available_actions.
    """

    def __init__(self):
        super().__init__(["queued"])
        self._gather_submitted = False

    async def __call__(self, name, arguments):
        self.calls.append((name, arguments))
        if name == "get_task":
            state = self.states[-1]
            if not self._gather_submitted:
                return {"task_id": "task-1", "state": state,
                        "envelope": {"step_id": "gather"},
                        "params": {"questions": [{"question":
                            "What is the Patch SHA-256 in the GhostFleet approval request wo-bridge-0001?"}]}}
            else:
                return {"task_id": "task-1", "state": state,
                        "envelope": {"step_id": "report",
                                     "available_actions": ["write_candidate", "submit_step"]}}
        if name == "dispatch_task_action":
            action = arguments.get("action", "")
            if action == "search":
                return {"state": "running", "envelope": {"enums": {"evidence_ids": ["ev-1"]}}}
            if action == "submit_step":
                if not self._gather_submitted:
                    self._gather_submitted = True
                    return {"state": "running", "envelope": {"step_id": "report"}}
                # report step submission
                return {"result": {"accepted": True, "artifact_sha256": "b" * 64, "state": "running"},
                        "envelope": {}}
            if action == "write_candidate":
                return {}
            return {}
        # Delegate everything else to FakePdx
        self.calls.pop()  # undo double-append
        return await FakePdx.__call__(self, name, arguments)


class GatherOnlyFakePdx(FakePdx):
    """Simulates the task staying in the gather step (never advancing to report).
    Used to test the cancel-fallback path."""

    async def __call__(self, name, arguments):
        self.calls.append((name, arguments))
        if name == "get_task":
            state = self.states[-1]
            return {"task_id": "task-1", "state": state,
                    "envelope": {"step_id": "gather"},
                    "params": {"questions": [{"question":
                        "What is the Patch SHA-256 in the GhostFleet approval request wo-bridge-0001?"}]}}
        self.calls.pop()  # undo double-append
        return await FakePdx.__call__(self, name, arguments)


# ── approval flow ────────────────────────────────────────────────────────────────────────

def test_waits_for_human_approval_then_returns_task_identity(tmp_path):
    fake = FakePdx(["awaiting_approval", "awaiting_approval", "queued"])
    approver = PdxLocalApprover(config(tmp_path), call_tool=fake, poll_seconds=0, print_fn=lambda *_: None)
    assert approver.request(ITEM) == "pdx-local-task:task-1"
    names = [name for name, _ in fake.calls]
    assert names[:3] == ["refresh_source", "get_refresh_job", "create_task"]
    assert names.count("get_task") == 3
    assert (tmp_path / "evidence" / "approval-wo-bridge-0001.md").exists()


def test_rejection_returns_none(tmp_path):
    approver = PdxLocalApprover(config(tmp_path), call_tool=FakePdx(["cancelled"]), poll_seconds=0,
                                print_fn=lambda *_: None)
    assert approver.request(ITEM) is None


@pytest.mark.parametrize("bad_state", [
    "interrupted",
    "needs_review",
    "unknown_future_state",
    "",
])
def test_intermediate_and_unknown_states_are_default_denied(tmp_path, bad_state):
    """Codex P1-1: any state not in APPROVED_OR_DONE or WAITING must return None."""
    approver = PdxLocalApprover(config(tmp_path), call_tool=FakePdx([bad_state]), poll_seconds=0,
                                print_fn=lambda *_: None)
    result = approver.request(ITEM)
    assert result is None, f"state {bad_state!r} must be rejected (default-deny), got {result!r}"


def test_awaiting_verification_is_treated_as_approved(tmp_path):
    approver = PdxLocalApprover(config(tmp_path), call_tool=FakePdx(["awaiting_verification"]),
                                poll_seconds=0, print_fn=lambda *_: None)
    assert approver.request(ITEM) is not None


def test_timeout_returns_none(tmp_path):
    approver = PdxLocalApprover(config(tmp_path), call_tool=FakePdx(["awaiting_approval"]), poll_seconds=0,
                                timeout_seconds=0.01, print_fn=lambda *_: None)
    assert approver.request(ITEM) is None


# ── release / close flow ──────────────────────────────────────────────────────────────────

def test_release_completes_report_step_instead_of_cancelling(tmp_path):
    """Codex P1-5 final: release() completes gather, then submits report with the REAL patch SHA.

    - write_candidate: name ends with .json, 3-69 chars, non-empty content
    - submit_step artifact: items[0].value == the actual patch SHA from the approval doc
    - no cancel_task when report step succeeds
    """
    expected_sha = "c" * 64
    fake = FakeWithGather()
    approver = PdxLocalApprover(config(tmp_path), call_tool=fake, poll_seconds=0, print_fn=lambda *_: None)
    approver.last_task_id = "task-1"
    (tmp_path / "evidence").mkdir()
    (tmp_path / "evidence" / "approval-wo-bridge-0001.md").write_text(
        f"Patch SHA-256: {expected_sha}\n", encoding="utf-8")

    approver.release("GhostFleet run finished")

    dispatch_calls = [(name, args) for name, args in fake.calls if name == "dispatch_task_action"]
    actions = [a["action"] for _, a in dispatch_calls]

    assert "write_candidate" in actions, f"expected write_candidate in actions={actions}"
    assert "submit_step" in actions, f"expected submit_step in actions={actions}"

    # write_candidate schema check
    wc_calls = [a for _, a in dispatch_calls if a.get("action") == "write_candidate"]
    assert wc_calls, "write_candidate must have been dispatched"
    wc_args = wc_calls[0]["arguments"]
    assert "name" in wc_args, f"write_candidate missing 'name': {wc_args}"
    assert 3 <= len(wc_args["name"]) <= 69, f"name length out of bounds: {wc_args['name']!r}"
    assert wc_args["name"].endswith(".json"), f"name must end with .json: {wc_args['name']!r}"
    assert "content" in wc_args and wc_args["content"], "write_candidate missing 'content'"

    # submit_step items schema check with real SHA
    report_ss = [a for _, a in dispatch_calls
                 if a.get("action") == "submit_step"
                 and "items" in a.get("arguments", {}).get("artifact", {})]
    assert report_ss, (
        f"submit_step with items artifact not found in: {[a['arguments'] for _, a in dispatch_calls]}"
    )
    items = report_ss[0]["arguments"]["artifact"]["items"]
    assert isinstance(items, list) and items, f"items must be non-empty list: {items}"
    assert items[0]["field"] == "patch_sha256", f"field must be 'patch_sha256': {items[0]}"
    assert items[0]["value"] == expected_sha, (
        f"submitted patch SHA {items[0]['value']!r} != expected {expected_sha!r}; "
        "must be the actual SHA from the approval document, not reason or 'unknown'"
    )

    # Must NOT have cancelled
    assert not any(n == "cancel_task" for n, _ in fake.calls), "must not cancel if report step submitted"
    assert (tmp_path / "pdx-task-task-1.json").exists()


def test_release_falls_back_to_cancel_when_report_step_unavailable(tmp_path):
    """When gather cannot advance to report (e.g. no approval doc), release() cancels."""
    fake = GatherOnlyFakePdx(["awaiting_approval"])
    approver = PdxLocalApprover(config(tmp_path), call_tool=fake, poll_seconds=0, print_fn=lambda *_: None)
    approver.last_task_id = "task-1"
    (tmp_path / "evidence").mkdir()
    (tmp_path / "evidence" / "approval-wo-bridge-0001.md").write_text(
        "Patch SHA-256: " + "a" * 64 + "\n", encoding="utf-8")
    approver.release("done: could not complete report step")
    assert any(n == "cancel_task" for n, _ in fake.calls), "must cancel when report not available"


def test_release_saves_capture_file(tmp_path):
    """Regardless of outcome, the capture file is written for audit."""
    fake = FakeWithGather()
    approver = PdxLocalApprover(config(tmp_path), call_tool=fake, poll_seconds=0, print_fn=lambda *_: None)
    approver.last_task_id = "task-1"
    (tmp_path / "evidence").mkdir()
    (tmp_path / "evidence" / "approval-wo-bridge-0001.md").write_text(
        "Patch SHA-256: " + "d" * 64 + "\n", encoding="utf-8")
    approver.release("done")
    assert (tmp_path / "pdx-task-task-1.json").exists()


def test_release_records_gather_evidence(tmp_path):
    """Gather step search is performed and evidence IDs are recorded."""
    fake = GatherOnlyFakePdx(["queued"])
    approver = PdxLocalApprover(config(tmp_path), call_tool=fake, poll_seconds=0, print_fn=lambda *_: None)
    approver.last_task_id = "task-1"
    (tmp_path / "evidence").mkdir()
    (tmp_path / "evidence" / "approval-wo-bridge-0001.md").write_text(
        "Patch SHA-256: " + "a" * 64 + "\n", encoding="utf-8")
    approver.release("done")
    search_calls = [(n, a) for n, a in fake.calls if n == "dispatch_task_action" and a.get("action") == "search"]
    assert len(search_calls) >= 1


# ── hygiene ───────────────────────────────────────────────────────────────────────────────

def test_never_requests_approval_capability(tmp_path):
    args = config(tmp_path).service_args()
    assert "--can-approve-tasks" not in args and "--can-review-tasks" not in args
    assert "--can-trigger-refresh" in args


@pytest.mark.parametrize("field", ["Work Order: wo-bridge-0001", "Computer: simular.box", "Patch SHA-256: "])
def test_document_contains_the_reviewable_facts(field):
    assert field in approval_document(ITEM)
