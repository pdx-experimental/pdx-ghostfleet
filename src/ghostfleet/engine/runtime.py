"""Composition of the published PDX Artifact Engine services for GhostFleet.

GhostFleet does not keep job state. This module only wires product adapters into:
  * ArtifactRuntime            run A: the model proposal, producing a real run manifest
  * RuntimeWorkflowService     run B: step state, leases, check binding, receipts
  * DynamicDispatchService     the approved proposal as an immutable dispatch decision
  * ExternalOperationService   one submit per approved operation; recovery by query only

All identifiers derive from the Work Order id, so a restarted process re-attaches to the
same Engine records through exact idempotent retries.
"""

from __future__ import annotations

import datetime as dt
import logging
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pdx_artifact_engine.dynamic_dispatch import DispatchTool, DispatchToolRegistry, DynamicDispatchService
from pdx_artifact_engine.external_operations import ExternalOperationService, ProviderAdapter
from pdx_artifact_engine.registry import SkillRegistry
from pdx_artifact_engine.runtime import ArtifactRuntime, skill_definition
from pdx_artifact_engine.runtime_workflows import RuntimeWorkflowService, RuntimeWorkflowStore

from ghostfleet.contracts.work_order import WorkOrder
from ghostfleet.engine import governance as gov
from ghostfleet.engine.artifacts import ArtifactStore
from ghostfleet.planning import (
    PROPOSE_TOOL,
    STEP_PROPOSE,
    STEP_REVIEW,
    STEP_VERIFY,
    OperationBinding,
    compile_plan,
    proposal_plan,
    proposal_plan_digest,
)
from ghostfleet.planning.compiler import workflow_ids
from ghostfleet.providers.base import ComputerJob, ComputerProvider

_log = logging.getLogger(__name__)
_ID = __import__("re").compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{2,127}")
ProposeFn = Callable[[dict[str, Any]], str]  # run A inputs -> unified diff text

KERNEL_REQUEST_SCHEMA = "https://prodocux.dev/schemas/prodocux_evidence_bundle_request_v1.json"
KERNEL_RESULT_SCHEMA = "https://prodocux.dev/schemas/prodocux_evidence_bundle_result_v1.json"
CONSTRAINTS = {"network": "provider_api_only", "secrets_forwarded_to_workers": False}


class EngineFlowError(Exception):
    """A required Engine step could not proceed. The Work Order must not be reported as succeeded."""


@dataclass(frozen=True)
class Proposal:
    patch: bytes
    patch_artifact: dict[str, Any]
    manifest_artifact: dict[str, Any]
    run_id: str
    plan_digest: str
    model_provider_id: str


@dataclass(frozen=True)
class Prepared:
    order: WorkOrder
    computer_id: str
    job: ComputerJob
    proposal: Proposal
    operation_digest: str
    profile_digest: str


@dataclass
class EngineRuntime:
    work_dir: Path
    computers: dict[str, ComputerProvider]
    principals: gov.Principals = field(default_factory=gov.Principals)
    clock: Callable[[], float] = time.time

    def __post_init__(self) -> None:
        self.work_dir = Path(self.work_dir)
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.artifacts = ArtifactStore(self.work_dir / "artifacts")
        self.store = RuntimeWorkflowStore(self.work_dir / "engine.sqlite3")
        self.workflow = RuntimeWorkflowService(self.store, self._hmac_secret())
        tools = [DispatchTool(frozen_definition=gov.tool_definition(pid), input_schema=gov.COMPUTER_JOB_SCHEMA,
                              output_schema=gov.COMPUTER_RESULT_SCHEMA, executor=self._never_in_process)
                 for pid in sorted(self.computers)]
        self.dispatch = DynamicDispatchService(self.store, DispatchToolRegistry(tools))
        self._adapter_evidence: dict[str, str] = {}  # evidence sha256 -> provider key digest
        self._known_operations: set[str] = set()
        self._lookup_proof = {
            "verified_artifact": self.artifacts.put_json({"lookup": "computer jobs are named by provider key"}),
            "verifier_id": "ghostfleet.lookup-by-provider-key",
            "verifier_contract_digest": gov.digest({"contract": "lookup-by-provider-key-v1"}),
        }
        self.external = ExternalOperationService(
            self.store, [gov.authority_config(self.principals)], self.artifacts.resolve,
            {gov.PAYLOAD_SCHEMA_ID: gov.COMPUTER_JOB_SCHEMA},
            {pid: self._adapter(pid, computer) for pid, computer in self.computers.items()},
            clock=self.clock, dispatch=self.dispatch, observation_verifier=self._verify_observation,
        )

    def close(self) -> None:
        self.store.close()

    # ---- run A: proposal --------------------------------------------------------------------------
    def propose(self, order: WorkOrder, model_provider_id: str, propose_fn: ProposeFn) -> Proposal:
        plan = proposal_plan(order, model_provider_id)

        def executor(inputs: dict[str, Any], output_dir: Path) -> dict[str, Any]:
            output_dir.mkdir(parents=True, exist_ok=True)
            path = output_dir / "proposal.json"
            path.write_text(gov_json({"patch": propose_fn(inputs)}), encoding="utf-8")
            return {"files": [str(path)], "outputs": {"proposal.json": path.as_posix()}}

        registry = SkillRegistry([skill_definition(name=PROPOSE_TOOL, domain="code",
                                                   description="a model proposes a patch",
                                                   outputs=["proposal.json"])])
        out = self.work_dir / "runs" / order.work_order_id / "proposal"
        result = ArtifactRuntime(registry, {PROPOSE_TOOL: executor}).execute_plan(plan, out)
        manifest = result["run_manifest"]
        if manifest["status"] != "completed":
            raise EngineFlowError(f"proposal run ended {manifest['status']}: {manifest.get('errors')}")
        import json

        patch_text = json.loads((out / STEP_PROPOSE / "proposal.json").read_text(encoding="utf-8"))["patch"]
        patch = patch_text.encode("utf-8")
        return Proposal(patch=patch, patch_artifact=self.artifacts.put_bytes(patch, "text/x-diff"),
                        manifest_artifact=self.artifacts.put_json(manifest), run_id=manifest["run_id"],
                        plan_digest=proposal_plan_digest(plan), model_provider_id=model_provider_id)

    # ---- registration before approval -----------------------------------------------------------
    def prepare(self, order: WorkOrder, proposal: Proposal, computer_id: str, test_command: str) -> Prepared:
        if computer_id not in self.computers:
            raise EngineFlowError(f"computer {computer_id!r} is not configured")
        profile = self.external.register("provider_register",
                                         gov.provider_register(computer_id, self._lookup_proof),
                                         self.principals.administrator)
        job = ComputerJob(repo=order.repo.path, base_ref=order.repo.ref,
                          patch_sha256=proposal.patch_artifact["sha256"], test_command=test_command)
        payload = self.artifacts.put_json(job.as_arguments())
        spec = gov.operation_specification(computer_id, profile["record_digest"], payload)
        self.external.register("subject_register", gov.subject_register(order.work_order_id, spec),
                               self.principals.controller)
        return Prepared(order=order, computer_id=computer_id, job=job, proposal=proposal,
                        operation_digest=gov.digest(spec), profile_digest=profile["record_digest"])

    def approve(self, prepared: Prepared, actor_id: str) -> None:
        """Record the human approval of this exact operation. One approval allows one operation."""
        if not _ID.fullmatch(actor_id):
            raise EngineFlowError(f"approver id {actor_id!r} must match {_ID.pattern}")
        now = self.clock()
        freshness = gov.issuer_freshness(self.principals, now)
        self.external.register("issuer_freshness", freshness, self.principals.issuer)
        expires = gov.iso(now + prepared.order.max_runtime_minutes * 60)
        self.external.register("authorization_register", gov.authorization_register(
            prepared.order.work_order_id, prepared.computer_id, prepared.operation_digest, actor_id,
            self.principals, freshness["observed_at"], expires), self.principals.issuer)

    # ---- run B: workflow, decision, single submit ----------------------------------------------------
    def start(self, prepared: Prepared) -> str:
        order, wo = prepared.order, prepared.order.work_order_id
        binding = OperationBinding(
            authority_id=gov.AUTHORITY_ID, tenant_id=gov.TENANT_ID, operation_subject_id=gov.subject_id(wo),
            operation_digest=prepared.operation_digest, provider_profile_digest=prepared.profile_digest,
            authorization_id=gov.authorization_id(wo), issuer_id=self.principals.issuer.name,
            dispatch_policy_id=gov.dispatch_policy_id(wo), run_a_plan_digest=prepared.proposal.plan_digest)
        plan = compile_plan(order, binding)
        wf = plan["workflow_job_id"]
        self.workflow.create({"schema_version": "pdx_internal_runtime_provider_workflow_create_request_v3",
                              "request_id": f"create-{wo}", "correlation_id": f"corr-{wo}",
                              "idempotency_key": f"workflow-create-{wo}",
                              "operation_digest": gov.digest(order.model_dump(mode="json")), "plan": plan})
        policy = self.dispatch.register_policy(wf, "apply", gov.dispatch_policy(
            wo, wf, prepared.computer_id, prepared.proposal.plan_digest, STEP_PROPOSE, self.principals),
            authenticated_principal=self.principals.controller.name)
        run_a = {"run_id": prepared.proposal.run_id, "plan_digest": prepared.proposal.plan_digest,
                 "decision_step_id": STEP_PROPOSE}
        self.dispatch.import_decision(wf, "apply", gov.decision_import(
            wo, wf, prepared.computer_id, policy, prepared.job.as_arguments(), run_a,
            prepared.proposal.manifest_artifact, gov.iso(self.clock()), self.principals),
            authenticated_principal=self.principals.controller.name)
        operation = self.external.activate(self._activation(order, prepared.operation_digest, plan["plan_digest"]),
                                           self.principals.controller)
        self._known_operations.add(operation["operation_id"])
        self.submit(operation["operation_id"])
        return operation["operation_id"]

    def resume(self, order: WorkOrder, operation_digest: str) -> str:
        """After a restart: exact re-activation returns the existing operation; it never creates another."""
        plan_digest = self.workflow.get_state(workflow_ids(order)["workflow_job_id"])["plan_digest"]
        operation = self.external.activate(self._activation(order, operation_digest, plan_digest),
                                           self.principals.controller)
        if operation["created"]:
            raise EngineFlowError("resume created a new operation; expected the existing one")
        self._known_operations.add(operation["operation_id"])
        return operation["operation_id"]

    def submit(self, operation_id: str) -> None:
        """Ask the Engine to submit. It persists the provider key first and grants one submit permit."""
        try:
            self.external.submit(operation_id, self.principals.controller)
        except OSError as exc:  # includes connection errors and timeouts
            # The Engine already recorded the outcome as unknown. Only reconcile may resolve it.
            _log.warning("submit for %s ended without a response (%s); reconcile required",
                         operation_id, type(exc).__name__)

    def reconcile(self, operation_id: str, attempt: int) -> dict[str, Any]:
        projection = self.external.projection(operation_id, self.principals.reader)
        result = self.external.reconcile(gov.reconcile_request(projection, attempt), self.principals.supervisor)
        return result["projection"]

    def projection(self, operation_id: str) -> dict[str, Any]:
        return self.external.projection(operation_id, self.principals.reader)

    # ---- verify and review ------------------------------------------------------------------------
    def record_verdict(self, order: WorkOrder, kernel_result: dict[str, Any]) -> str:
        """Bind the Kernel verdict to the check step. Returns the workflow state afterwards.

        Conformance contract: the check executed, so the step succeeds with the verified report.
        A verdict other than `pass` blocks the next step: the workflow is cancelled, never completed.
        """
        wf = workflow_ids(order)["workflow_job_id"]
        key = f"verify-{order.work_order_id}"
        claim = self.workflow.activate_check(wf, {
            "schema_version": "pdx_internal_runtime_check_claim_request_v2", "request_id": f"act-{key}",
            "correlation_id": f"corr-{order.work_order_id}", "control_plane_instance_id": self._cp,
            "workflow_step_id": STEP_VERIFY, "execution_constraints_digest": gov.digest(CONSTRAINTS),
            "idempotency_key": key, "workspace_ref": self._workspace(order), "lease_seconds": 120},
            authenticated_instance_id=self._cp)
        artifact = self.artifacts.put_json(kernel_result)
        payload = {"terminal_outcome": "succeeded", "summary": f"kernel verdict {kernel_result['status']}",
                   "report_artifact": artifact["uri"]}
        binding = {"schema_version": "pdx_conformance_check_binding_v1", "check_schema_id": KERNEL_REQUEST_SCHEMA,
                   "payload_digest": claim["check_definition_digest"], "report_schema_id": KERNEL_RESULT_SCHEMA,
                   "report_digest": artifact["sha256"], "report_artifact": artifact,
                   "execution_result": "succeeded"}
        self.workflow.update(wf, {
            "schema_version": "pdx_internal_runtime_check_update_v2", "workflow_job_id": wf,
            "workflow_step_id": STEP_VERIFY, "step_kind": "check", "claim_id": claim["claim_id"],
            "lease_token": claim["lease_token"], "attempt_number": claim["attempt_number"],
            "check_definition_digest": claim["check_definition_digest"],
            "execution_constraints_digest": gov.digest(CONSTRAINTS), "idempotency_key": key,
            "record": _record("pdx_runtime_check_record_v1", f"rec-{key}", payload),
            "verified_report_artifact": artifact, "conformance_binding": binding}, "check")
        if kernel_result["status"] != "pass":
            self.workflow.cancel(wf, {"schema_version": "pdx_internal_runtime_workflow_cancel_v1",
                                      "request_id": f"cancel-{order.work_order_id}",
                                      "correlation_id": f"corr-{order.work_order_id}", "workflow_job_id": wf,
                                      "reason": f"kernel verdict {kernel_result['status']}"})
        return self.workflow.get_state(wf)["state"]

    def record_review(self, order: WorkOrder, reviewer_id: str, summary: str) -> str:
        """Advisory second opinion. It can only run after a passing verdict and cannot change it."""
        wf = workflow_ids(order)["workflow_job_id"]
        key = f"review-{order.work_order_id}"
        claim = self.workflow.activate_provider(wf, {
            "schema_version": "pdx_internal_runtime_provider_claim_request_v2", "request_id": f"act-{key}",
            "correlation_id": f"corr-{order.work_order_id}", "control_plane_instance_id": self._cp,
            "workflow_step_id": STEP_REVIEW, "invocation_id": f"inv-{key}", "provider_id": "ghostfleet.model",
            "provider_instance_id": reviewer_id, "execution_constraints_digest": gov.digest(CONSTRAINTS),
            "idempotency_key": key, "workspace_ref": self._workspace(order), "lease_seconds": 120},
            authenticated_instance_id=self._cp)
        payload = {"terminal_outcome": "succeeded", "summary": summary[:16000], "artifact_refs": []}
        self.workflow.update(wf, {
            "schema_version": "pdx_internal_runtime_provider_update_v1", "workflow_job_id": wf,
            "workflow_step_id": STEP_REVIEW, "step_kind": "reviewer", "claim_id": claim["claim_id"],
            "lease_token": claim["lease_token"], "invocation_id": claim["invocation_id"],
            "attempt_number": claim["attempt_number"], "operation_digest": claim["operation_digest"],
            "execution_constraints_digest": gov.digest(CONSTRAINTS), "idempotency_key": key,
            "record": _record("pdx_runtime_provider_record_v1", f"rec-{key}", payload)}, "provider")
        return self.workflow.get_state(wf)["state"]

    def state(self, order: WorkOrder) -> dict[str, Any]:
        return self.workflow.get_state(workflow_ids(order)["workflow_job_id"])

    def receipt(self, order: WorkOrder) -> dict[str, Any]:
        return self.workflow.get_receipt(workflow_ids(order)["workflow_job_id"])

    # ---- adapters and verifiers -------------------------------------------------------------------
    _cp = "ghostfleet-control-plane"

    def _adapter(self, provider_id: str, computer: ComputerProvider) -> ProviderAdapter:
        dep = gov.deployment(provider_id)

        def submit(payload: dict[str, Any], key: str) -> None:
            job = ComputerJob(**payload)
            computer.submit(job, self.artifacts.get(job.patch_sha256), key)

        def query(profile: dict[str, Any], key: str) -> dict[str, Any] | None:
            found = computer.find(key)
            if found is None:
                return None
            key_digest = _sha(key)
            operation = self._operation_by_key_digest(key_digest)
            evidence = self.artifacts.put_json({"provider_key_digest": key_digest, "result": found.as_dict()})
            self._adapter_evidence[evidence["sha256"]] = key_digest
            return gov.observation_request(operation, evidence, dt.datetime.now(dt.UTC).isoformat())

        return ProviderAdapter(dep, dep, submit, query=query, lookup_proof=self._lookup_proof,
                               principal=self.principals.adapter)

    def _verify_observation(self, body: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
        """Deployment-owned provenance check: only evidence this process's query adapter wrote counts."""
        evidence_sha = body["evidence_artifact"]["sha256"]
        ours = self._adapter_evidence.get(evidence_sha) == body["provider_key_digest"]
        return {"provenance_verified": ours and body["channel"] == "query_adapter",
                "manual_authority_fresh": False, "submitter_terminated": False, "definitive_nonexecution": False}

    def _operation_by_key_digest(self, key_digest: str) -> dict[str, Any]:
        for operation_id in sorted(self._known_operations):
            projection = self.external.projection(operation_id, self.principals.reader)
            if projection["provider_key_digest"] == key_digest:
                return projection
        raise EngineFlowError("no operation matches the provider key")

    def _activation(self, order: WorkOrder, operation_digest: str, plan_digest: str) -> dict[str, Any]:
        return gov.activation_request(order.work_order_id, operation_digest,
                                      workflow_ids(order)["workflow_job_id"], plan_digest, self.principals)

    def _workspace(self, order: WorkOrder) -> str:
        return f"workspace://ghostfleet/{order.work_order_id}"

    @staticmethod
    def _never_in_process(arguments: dict[str, Any]) -> dict[str, Any]:
        raise EngineFlowError("computer jobs run only through the external-operation adapter")

    def _hmac_secret(self) -> bytes:
        """Local workflow lease-signing key. Generated once per work dir; never a provider credential."""
        path = self.work_dir / "workflow-hmac.key"
        if not path.exists():
            path.write_bytes(secrets.token_bytes(32))
        return path.read_bytes()


def _sha(text: str) -> str:
    import hashlib

    return hashlib.sha256(text.encode()).hexdigest()


def _record(schema_version: str, record_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    import hashlib
    import json

    canonical = json.dumps(payload, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))
    return {"schema_version": schema_version, "record_id": record_id, "record_kind": "outcome", "sequence": 0,
            "payload": payload, "payload_digest": hashlib.sha256(canonical.encode()).hexdigest()}


def gov_json(value: Any) -> str:
    import json

    return json.dumps(value, ensure_ascii=False)
