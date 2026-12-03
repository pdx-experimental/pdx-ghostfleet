"""Run one Work Order end to end.

  1. baseline     run the tests locally on the unpatched snapshot (context for the model)
  2. propose      route to a model; Engine run A records the proposal
  3. approve      a human approves this exact patch on this exact computer
  4. apply        Engine run B submits once to the routed computer; recovery is query-only
  5. verify       independent local re-run, measured; the Kernel gives the verdict
  6. review       advisory second opinion, only after a passing verdict

The Work Order succeeds only if the Kernel verdict is `pass` and the Engine receipt is `completed`.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ghostfleet.approval import ApprovalRequest, Approver
from ghostfleet.contracts.work_order import WorkOrder
from ghostfleet.engine import EngineFlowError, EngineRuntime, Prepared
from ghostfleet.events import EventLog
from ghostfleet.evidence import kernel_verdict
from ghostfleet.evidence.verifier import baseline, patch_applies, verify
from ghostfleet.proposal import SYSTEM, ProposalError, build_prompt, extract_diff
from ghostfleet.providers.base import ComputerProvider, ProviderError, RateLimited
from ghostfleet.providers.models.cloudflare import CloudflareWorkersAI
from ghostfleet.providers.registry import ProviderKind, ProviderRegistry
from ghostfleet.routing import Ledger, RouteStatus, StepRequest, route

MODEL_STEP = StepRequest(kind=ProviderKind.MODEL, required_capabilities=frozenset({"code_analysis"}),
                         estimated_units=200)
COMPUTER_STEP = StepRequest(kind=ProviderKind.COMPUTER, required_capabilities=frozenset({"shell", "git"}),
                            estimated_units=10)
REVIEW_SYSTEM = ("You review a patch that has already passed independent tests. In two sentences, note any risk. "
                 "Your opinion is advisory and does not change the result.")


class WorkOrderFailed(Exception):
    def __init__(self, stage: str, reason: str) -> None:
        super().__init__(f"{stage}: {reason}")
        self.stage = stage
        self.reason = reason


@dataclass
class Outcome:
    work_order_id: str
    succeeded: bool
    stage: str
    reason: str
    kernel_status: str | None = None
    engine_state: str | None = None
    model_id: str | None = None
    computer_id: str | None = None
    operation_id: str | None = None
    notes: list[str] = field(default_factory=list)


@dataclass
class Fleet:
    work_dir: Path
    registry: ProviderRegistry
    models: dict[str, Any]
    computers: dict[str, ComputerProvider]
    approver: Approver
    test_command: str
    poll_seconds: float = 5.0
    max_polls: int = 18
    ledger: Ledger | None = None

    def __post_init__(self) -> None:
        self.work_dir = Path(self.work_dir)
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.ledger = self.ledger or Ledger(self.work_dir / "ledger.sqlite3")
        self.engine = EngineRuntime(self.work_dir / "engine", self.computers)

    def close(self) -> None:
        self.engine.close()
        if self.ledger is not None:
            self.ledger.close()

    def events(self, order: WorkOrder) -> EventLog:
        return EventLog(self.work_dir / "events" / f"{order.work_order_id}.jsonl")

    # ---- main flow ----------------------------------------------------------------------------------
    def run(self, order: WorkOrder) -> Outcome:
        log = self.events(order)
        log.emit("work_order", f"Work Order {order.work_order_id} received", objective=order.objective,
                 free_only=order.budget.free_only, max_usd=order.budget.max_usd,
                 data_classification=order.privacy.data_classification.value)
        outcome = Outcome(order.work_order_id, False, "start", "not started")
        try:
            repo_root = Path(order.repo.path)
            exit_code, output = baseline(repo_root, self.test_command)
            log.emit("baseline", f"Baseline tests exited {exit_code}", output_tail=output[-1500:])
            patch, outcome.model_id = self._propose(order, repo_root, output, log)
            computer_id = self._route_computer(order, log)
            outcome.computer_id = computer_id
            prepared = self.engine.prepare(order, self._proposal, computer_id, self.test_command)
            self._approve(order, prepared, patch, log)
            self._save_resume(order, prepared, patch, outcome.model_id)
            operation_id = self.engine.start(prepared)
            log.emit("apply", f"Submitted once to {prepared.computer_id}", operation_id=operation_id)
            self._finish(order, operation_id, repo_root, patch, outcome, log)
        except WorkOrderFailed as exc:
            outcome.stage, outcome.reason = exc.stage, exc.reason
            log.emit("result", f"Work Order did not succeed at {exc.stage}: {exc.reason}", stage=exc.stage)
        return outcome

    def resume(self, order: WorkOrder) -> Outcome:
        """Continue after a controller crash. The Engine returns the existing operation and never resubmits."""
        log = self.events(order)
        saved = json.loads(self._resume_path(order).read_text(encoding="utf-8"))
        outcome = Outcome(order.work_order_id, False, "resume", "resuming", model_id=saved["model_id"],
                          computer_id=saved["computer_id"])
        try:
            operation_id = self.engine.resume(order, saved["operation_digest"])
            before = self.engine.projection(operation_id)
            log.emit("recovery", f"Restarted; Engine reports the operation as {before['provider_outcome']}",
                     operation_id=operation_id, outcome=before["provider_outcome"],
                     reconciliation_required=before["reconciliation_required"])
            self.engine.submit(operation_id)
            log.emit("recovery", "Submit called again; the Engine holds no second submit permit, so nothing is sent")
            self._finish(order, operation_id, Path(order.repo.path), saved["patch"], outcome, log)
        except WorkOrderFailed as exc:
            outcome.stage, outcome.reason = exc.stage, exc.reason
            log.emit("result", f"Work Order did not succeed at {exc.stage}: {exc.reason}", stage=exc.stage)
        return outcome

    def _finish(self, order: WorkOrder, operation_id: str, repo_root: Path, patch: str, outcome: Outcome,
                log: EventLog) -> None:
        outcome.operation_id = self.wait_for_computer(order, operation_id, log)
        result = self._verify(order, repo_root, patch, log)
        outcome.kernel_status = result["status"]
        outcome.engine_state = self.engine.record_verdict(order, result)
        log.emit("engine", f"Engine workflow is {outcome.engine_state}", state=outcome.engine_state)
        if result["status"] != "pass":
            raise WorkOrderFailed("verify", f"Kernel verdict {result['status']}")
        outcome.engine_state = self._review(order, patch, outcome.model_id, log)
        receipt = self.engine.receipt(order)
        outcome.succeeded = receipt["status"] == "completed" and outcome.kernel_status == "pass"
        outcome.stage, outcome.reason = "done", f"receipt {receipt['status']}"
        log.emit("result", "Work Order succeeded" if outcome.succeeded else "Work Order did not succeed",
                 receipt_id=receipt["receipt_id"], status=receipt["status"])

    def _resume_path(self, order: WorkOrder) -> Path:
        return self.work_dir / "runs" / order.work_order_id / "resume.json"

    def _save_resume(self, order: WorkOrder, prepared: Prepared, patch: str, model_id: str | None) -> None:
        """Domain facts needed to re-attach after a crash. Job state itself stays in the Engine."""
        path = self._resume_path(order)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"operation_digest": prepared.operation_digest, "computer_id": prepared.computer_id,
                                    "model_id": model_id, "patch": patch}), encoding="utf-8")

    # ---- stages -------------------------------------------------------------------------------------
    def _propose(self, order: WorkOrder, repo_root: Path, failing_output: str, log: EventLog) -> tuple[str, str]:
        decision = route(order, MODEL_STEP, self.registry, self.ledger)
        log.emit("route", f"Model route: {decision.status.value} {decision.ranked}",
                 excluded={k: v.value for k, v in decision.excluded.items()})
        if decision.status is not RouteStatus.SELECTED:
            raise WorkOrderFailed("route", f"no permitted model ({decision.status.value})")
        prompt = build_prompt(repo_root, order.objective, failing_output)
        last_error = "no model answered"
        for model_id in decision.ranked:
            model = self.models[model_id]
            try:
                def propose_fn(inputs: dict[str, Any], model=model, model_id=model_id) -> str:
                    completion = model.chat(SYSTEM, prompt, max_tokens=1500)
                    self._charge_model(order, model_id, completion)
                    return extract_diff(completion.text)

                self._proposal = self.engine.propose(order, model_id, propose_fn)
                patch = self._proposal.patch.decode("utf-8")
                if not patch_applies(repo_root, patch):
                    raise ProposalError("the proposed patch does not apply to the repository")
                log.emit("proposal", f"{model_id} proposed a {len(patch.splitlines())}-line patch",
                         model=model_id, patch=patch, engine_run_id=self._proposal.run_id)
                return patch, model_id
            except RateLimited as exc:
                last_error = f"{model_id} rate limited (retry after {exc.retry_after_seconds}s)"
            except (ProviderError, ProposalError, EngineFlowError) as exc:  # try the next permitted model
                last_error = f"{model_id}: {exc}"
            log.emit("fallback", f"Model {model_id} could not propose; trying next", error=last_error)
        raise WorkOrderFailed("propose", last_error)

    def _route_computer(self, order: WorkOrder, log: EventLog) -> str:
        decision = route(order, COMPUTER_STEP, self.registry, self.ledger)
        log.emit("route", f"Computer route: {decision.status.value} {decision.ranked}",
                 excluded={k: v.value for k, v in decision.excluded.items()})
        if decision.status is not RouteStatus.SELECTED:
            raise WorkOrderFailed("route", f"no permitted computer ({decision.status.value})")
        return decision.ranked[0]

    def _approve(self, order: WorkOrder, prepared: Prepared, patch: str, log: EventLog) -> None:
        log.emit("approval", f"Waiting for human approval to run the patch on {prepared.computer_id}")
        approver_id = self.approver.request(ApprovalRequest(
            order.work_order_id, prepared.computer_id, patch, self.test_command,
            f"{order.objective} ({len(patch.splitlines())}-line patch)"))
        if approver_id is None:
            raise WorkOrderFailed("approve", "the human rejected the patch")
        self.engine.approve(prepared, approver_id)
        log.emit("approval", f"Approved by {approver_id}", approver=approver_id,
                 label=getattr(self.approver, "label", "human"))

    def wait_for_computer(self, order: WorkOrder, operation_id: str, log: EventLog) -> str:
        projection = self.engine.projection(operation_id)
        for attempt in range(1, self.max_polls + 1):
            if projection["provider_outcome"] == "confirmed_succeeded":
                log.emit("apply", "Computer finished; result confirmed by query", attempts=attempt - 1)
                return operation_id
            time.sleep(self.poll_seconds if attempt > 1 else 0)
            projection = self.engine.reconcile(operation_id, attempt)
            log.emit("reconcile", f"Query {attempt}: {projection['provider_outcome']}",
                     outcome=projection["provider_outcome"])
        raise WorkOrderFailed("apply", "computer did not report a result within the query budget")

    def _verify(self, order: WorkOrder, repo_root: Path, patch: str, log: EventLog) -> dict[str, Any]:
        spent = self.ledger.spent_micro(order.work_order_id)
        result = verify(order, repo_root, patch, self.test_command, spent_usd_micro=spent)
        document = self.engine.artifacts.put_json(result.document())
        log.emit("verify", f"Independent re-run: {result.measurements}", measurements=result.measurements,
                 notes=list(result.notes), measurement_sha256=document["sha256"])
        verdict = kernel_verdict(order, result.measurements, document["sha256"], f"{order.work_order_id}.verdict")
        log.emit("kernel", f"Kernel verdict: {verdict['status']}", status=verdict["status"],
                 results=[{"check": r["check_id"], "status": r["status"]} for r in verdict["results"]])
        return verdict

    def _review(self, order: WorkOrder, patch: str, proposer: str | None, log: EventLog) -> str:
        decision = route(order, MODEL_STEP, self.registry, self.ledger)
        others = [pid for pid in decision.ranked if pid != proposer]
        reviewer = (others or list(decision.ranked) or [None])[0]
        summary = "no reviewer available"
        if reviewer is not None:
            try:
                completion = self.models[reviewer].chat(REVIEW_SYSTEM, patch, max_tokens=300)
                self._charge_model(order, reviewer, completion)
                summary = completion.text.strip()
            except Exception as exc:  # noqa: BLE001 - review is advisory; its failure never blocks
                summary = f"review unavailable: {type(exc).__name__}"
        state = self.engine.record_review(order, reviewer or "none", f"[advisory] {summary}")
        log.emit("review", f"Advisory review by {reviewer}: {summary[:300]}", reviewer=reviewer, advisory=True)
        return state

    # ---- ledgers --------------------------------------------------------------------------------------
    def _charge_model(self, order: WorkOrder, model_id: str, completion: Any) -> None:
        spec = self.registry.get(model_id)
        if spec.quota_unit == "neurons" and isinstance(self.models[model_id], CloudflareWorkersAI):
            used = CloudflareWorkersAI.neurons(completion)
            key = f"{order.work_order_id}:{model_id}:{time.time_ns()}"
            self.ledger.consume(model_id, "neurons", used, key)
            self.events(order).emit("quota", f"{model_id} used {used} neurons",
                                    provider=model_id, used=used, remaining=self.ledger.remaining(model_id))
