"""GhostFleet MCP server (stdio). The same tools serve Kiro, Codex and Claude Code.

Agents can submit Work Orders and watch them, but cannot approve them, change routing policy, or
mark anything succeeded. In live mode every Work Order waits for a human approval in pdx-local-ai.
`pre-approved` exists only when the server itself was started with --offline.

  python -m ghostfleet.mcp_server.server [--offline] [--work-dir .ghostfleet]
"""

# No rom __future__ import annotations: FastMCP 1.12 inspects tool annotations as real classes.

import argparse
import sys
import threading
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP

from ghostfleet.approval import PreApproved
from ghostfleet.cli.main import make_approver, sync_quotas
from ghostfleet.commands import InvalidTestCommand, validate_test_command
from ghostfleet.contracts import AcceptancePolicy, BudgetPolicy, PrivacyPolicy, RepoRef, WorkOrder
from ghostfleet.events import EventLog
from ghostfleet.orchestrator import Fleet, Outcome
from ghostfleet.routing import Ledger
from ghostfleet.setup import Providers, live_providers, offline_providers


class GhostFleetService:
    def __init__(self, work_dir: Path, offline: bool, test_command: str) -> None:
        self.work_dir = Path(work_dir)
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.offline = offline
        self.test_command = test_command
        self.providers: Providers = offline_providers(self.work_dir) if offline else live_providers()
        self._lock = threading.Lock()
        self._running: dict[str, threading.Thread] = {}
        self._outcomes: dict[str, Outcome] = {}
        self._approvers: dict[str, Any] = {}

    def submit(self, order: WorkOrder, test_command: str) -> dict[str, Any]:
        with self._lock:
            if any(t.is_alive() for t in self._running.values()):
                return {"accepted": False, "reason": "another Work Order is running; one at a time"}
            if order.work_order_id in self._outcomes or order.work_order_id in self._running:
                return {"accepted": False, "reason": "work_order_id already used"}
            thread = threading.Thread(target=self._run, args=(order, test_command), daemon=True)
            self._running[order.work_order_id] = thread
            thread.start()
        return {"accepted": True, "work_order_id": order.work_order_id,
                "approval": "pre-approved (offline mode)" if self.offline else
                "waiting for a human: watch get_status for the pdx-local-ai task id"}

    def _run(self, order: WorkOrder, test_command: str) -> None:
        approver = PreApproved() if self.offline else make_approver("pdx-local", self.work_dir)
        if hasattr(approver, "_print"):
            approver._print = lambda *parts: print(*parts, file=sys.stderr)  # stdout is the MCP channel
        self._approvers[order.work_order_id] = approver
        ledger = Ledger(self.work_dir / "ledger.sqlite3")
        sync_quotas(self.providers, ledger)
        fleet = Fleet(work_dir=self.work_dir, registry=self.providers.registry, models=self.providers.models,
                      computers=self.providers.computers, approver=approver, test_command=test_command,
                      poll_seconds=0 if self.offline else 5, ledger=ledger)
        try:
            self._outcomes[order.work_order_id] = fleet.run(order)
        finally:
            fleet.close()
            release = getattr(approver, "release", None)
            if release is not None:
                release("GhostFleet run finished; verdict recorded in the PDX Engine receipt")

    def status(self, work_order_id: str) -> dict[str, Any]:
        events = EventLog(self.work_dir / "events" / f"{work_order_id}.jsonl").read()
        thread = self._running.get(work_order_id)
        outcome = self._outcomes.get(work_order_id)
        return {
            "work_order_id": work_order_id,
            "running": bool(thread and thread.is_alive()),
            "succeeded": None if outcome is None else outcome.succeeded,
            "stage": None if outcome is None else outcome.stage,
            "kernel_verdict": None if outcome is None else outcome.kernel_status,
            "engine_state": None if outcome is None else outcome.engine_state,
            "approval_task_id": getattr(self._approvers.get(work_order_id), "last_task_id", None),
            "events": [{"kind": e["kind"], "message": e["message"][:400]} for e in events[-30:]],
            "note": "Only the Kernel verdict and the Engine receipt decide success.",
        }


def build_server(service: GhostFleetService) -> FastMCP:
    mcp = FastMCP("ghostfleet")
    configured = tuple(spec.provider_id for spec in service.providers.registry if spec.leaves_machine)

    @mcp.tool()
    def submit_work_order(objective: str, repo_path: str, work_order_id: str,
                          data_classification: str = "non_sensitive", min_total_tests: int = 1,
                          max_diff_lines: int = 200, protected_paths: list[str] | None = None,
                          max_runtime_minutes: int = 20) -> dict[str, Any]:
        """Submit a Work Order: fix a repository so its tests pass, without editing tests or protected paths.

        The test command is set by the server operator (not by the agent) to prevent injection.
        Runs asynchronously. A human must approve the concrete patch before any computer runs it.
        Use get_status to follow progress. Only free resources are used.
        """
        try:
            order = WorkOrder(
                work_order_id=work_order_id, objective=objective, repo=RepoRef(path=repo_path),
                budget=BudgetPolicy(max_usd=0.0, free_only=True),
                privacy=PrivacyPolicy(data_classification=data_classification, allowed_destinations=configured),
                acceptance=AcceptancePolicy(min_total_tests=min_total_tests, max_diff_lines=max_diff_lines,
                                            protected_paths=tuple(protected_paths or ("tests",))),
                max_runtime_minutes=max_runtime_minutes)
        except ValueError as exc:
            return {"accepted": False, "reason": f"invalid Work Order: {exc}"}
        if not Path(repo_path).is_dir():
            return {"accepted": False, "reason": "repo_path is not a folder on this machine"}
        return service.submit(order, service.test_command)

    @mcp.tool()
    def get_status(work_order_id: str) -> dict[str, Any]:
        """Progress, approval task, Kernel verdict and Engine state of a Work Order."""
        return service.status(work_order_id)

    @mcp.tool()
    def list_providers() -> dict[str, Any]:
        """Configured providers (only those with keys present), with cost class and capabilities."""
        return {"mode": "offline" if service.offline else "live",
                "providers": [{"id": s.provider_id, "kind": s.kind.value, "cost_class": s.cost_class.name.lower(),
                               "capabilities": sorted(s.capabilities), "leaves_machine": s.leaves_machine,
                               "sandboxed": s.sandboxed} for s in service.providers.registry]}

    @mcp.tool()
    def get_quota() -> dict[str, Any]:
        """Free-quota balances tracked in the ledger. These are never converted into dollars."""
        ledger = Ledger(service.work_dir / "ledger.sqlite3")
        try:
            return {spec.provider_id: {"unit": spec.quota_unit, "remaining": ledger.remaining(spec.provider_id)}
                    for spec in service.providers.registry if spec.quota_unit}
        finally:
            ledger.close()

    return mcp


def main() -> None:
    from ghostfleet.demo import DEMO_TEST_COMMAND

    parser = argparse.ArgumentParser(prog="ghostfleet-mcp")
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--work-dir", default=".ghostfleet")
    parser.add_argument("--test-command", default=DEMO_TEST_COMMAND,
                        help="test command (operator-set; must pass the safe-command check)")
    args = parser.parse_args()
    try:
        cmd = validate_test_command(args.test_command)
    except InvalidTestCommand as exc:
        sys.exit(f"invalid --test-command: {exc}")
    build_server(GhostFleetService(Path(args.work_dir), args.offline, cmd)).run()


if __name__ == "__main__":
    main()
