"""Compile a Work Order into a PDX Artifact Engine runtime-provider workflow plan (v3).

Two Engine runs per Work Order:

  run A (ArtifactRuntime, `proposal_plan`): `propose` - a model proposes a patch. Its run manifest is the
      source of the dispatch decision, and the human approves that concrete patch.
  run B (runtime-provider workflow v3, `compile_plan`):
      apply (dispatch, bound to an external operation)  a computer applies and tests the approved patch
        -> verify (check)  the ProDocuX Kernel judges independently collected evidence
        -> review (reviewer)  advisory second opinion; never decides success

The compiler is a pure function. The Engine validates the result on `create`.
"""

from __future__ import annotations

from dataclasses import dataclass

from pdx_artifact_engine.contracts.external_operations import validation as engine_validation

from ghostfleet.contracts.work_order import WorkOrder
from ghostfleet.evidence.rules import acceptance_rule_set

STEP_PROPOSE = "propose"
STEP_APPLY = "apply"
STEP_VERIFY = "verify"
STEP_REVIEW = "review"

MAX_EXTERNAL_CALLS = 20  # one submit plus at most the Engine's 20-query recovery allowance, bounded


@dataclass(frozen=True)
class OperationBinding:
    """Identities registered with the Engine's external-operation authority before the plan is created."""

    authority_id: str
    tenant_id: str
    operation_subject_id: str
    operation_digest: str
    provider_profile_digest: str
    authorization_id: str
    issuer_id: str
    dispatch_policy_id: str
    run_a_plan_digest: str

    def step_binding(self) -> dict:
        return {
            "schema_version": "pdx_er003_step_binding_draft_v2",
            "authority_id": self.authority_id,
            "tenant_id": self.tenant_id,
            "operation_subject_id": self.operation_subject_id,
            "operation_digest": self.operation_digest,
            "provider_profile_digest": self.provider_profile_digest,
            "authorization_id": self.authorization_id,
            "issuer_id": self.issuer_id,
            "budgets": {
                "max_evidence_bytes": 1_048_576,
                "max_manual_bytes_per_case": 1_048_576,
                "max_manual_records_per_case": 16,
                "max_observations": 64,
                "max_query_calls": 20,
                "max_query_execution_seconds": 600,
                "max_scheduling_seconds": 86_400,
            },
        }


def _digest(value: object) -> str:
    return engine_validation.digest(value)


def workflow_ids(order: WorkOrder) -> dict[str, str]:
    base = order.work_order_id
    return {"workflow_job_id": f"wf-{base}", "task_id": f"task-{base}", "run_id": f"run-{base}"}


PROPOSE_TOOL = "ghostfleet.model.propose_patch"


def proposal_plan(order: WorkOrder, model_provider_id: str) -> dict:
    """Run A: an ArtifactRuntime execution plan whose single tool step asks a model for a patch."""
    return {
        "schema_version": "pdx_execution_plan_v1",
        "request_id": f"{order.work_order_id}.propose",
        "producer": {"type": "ghostfleet.planner"},
        "intent": {"objective": order.objective},
        "steps": [{"id": STEP_PROPOSE, "kind": "tool", "tool": PROPOSE_TOOL,
                   "inputs": {"objective": order.objective, "repo": order.repo.path, "provider": model_provider_id},
                   "outputs": ["proposal.json"]}],
    }


def proposal_plan_digest(plan: dict) -> str:
    return _digest(plan)


def compile_plan(order: WorkOrder, binding: OperationBinding) -> dict:
    total_seconds = order.max_runtime_minutes * 60
    steps = [
        {"workflow_step_id": STEP_APPLY, "step_kind": "dispatch", "depends_on": [], "max_attempts": 1,
         "operation_digest": binding.operation_digest, "dispatch_policy_id": binding.dispatch_policy_id,
         "run_a_plan_digest": binding.run_a_plan_digest, "decision_step_id": STEP_PROPOSE,
         "external_operation_binding": binding.step_binding()},
        {"workflow_step_id": STEP_VERIFY, "step_kind": "check", "depends_on": [STEP_APPLY], "max_attempts": 1,
         "check_definition_digest": acceptance_rule_set(order)["sha256"]},
        {"workflow_step_id": STEP_REVIEW, "step_kind": "reviewer", "depends_on": [STEP_VERIFY], "max_attempts": 1,
         "operation_digest": _digest({"op": "model.second_opinion"})},
    ]
    edges = [
        {"edge_id": "e-output", "producer_step_id": STEP_APPLY, "consumer_step_id": STEP_VERIFY,
         "artifact_role": "dispatch_output"},
        {"edge_id": "e-report", "producer_step_id": STEP_VERIFY, "consumer_step_id": STEP_REVIEW,
         "artifact_role": "check_report"},
    ]
    provider_attempts = sum(s["max_attempts"] for s in steps if s["step_kind"] in {"builder", "reviewer"})
    plan = {
        "schema_version": "pdx_runtime_provider_workflow_plan_v3",
        **workflow_ids(order),
        "steps": steps,
        "budgets": {
            "max_provider_attempts": provider_attempts,
            "max_check_attempts": 1,
            "max_dispatch_attempts": 1,
            "max_concurrent_steps": 1,
            "max_repair_iterations": 0,
            "max_total_runtime_seconds": total_seconds,
            "max_dispatch_runtime_seconds": total_seconds,
            "max_total_event_bytes": 1_048_576,
            "max_total_artifact_bytes": 10_485_760,
            "max_cross_step_artifact_edges": len(edges),
            "max_external_operations": 1,
            "max_external_calls": MAX_EXTERNAL_CALLS,
        },
        "artifact_edges": edges,
    }
    plan["plan_digest"] = _digest({k: v for k, v in plan.items() if k != "plan_digest"})
    return plan
