"""Builders for the Engine external-operation governance documents.

Every document is validated by the Engine itself when it is registered. Field names and
fixed values follow the schemas packaged in pdx-artifact-engine 0.3.0a13.
"""

from __future__ import annotations

import datetime as dt
import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pdx_artifact_engine
from pdx_artifact_engine.contracts.external_operations import validation as engine_validation
from pdx_artifact_engine.external_operations import Principal

AUTHORITY_ID = "ghostfleet-local"
TENANT_ID = "tenant-local"
ENVIRONMENT = "sandbox"
COMPUTER_TOOL_SUFFIX = "apply_patch_and_test"
PAYLOAD_SCHEMA_ID = "urn:ghostfleet:computer-job:1"
PROPOSAL_SCHEMA_ID = "https://prodocux.dev/schemas/pdx/dynamic-dispatch/tool-proposal-v1.json"

COMPUTER_JOB_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "additionalProperties": False,
    "required": ["repo", "base_ref", "patch_sha256", "test_command"],
    "properties": {
        "repo": {"type": "string", "minLength": 1, "maxLength": 512},
        "base_ref": {"type": "string", "minLength": 1, "maxLength": 128},
        "patch_sha256": {"type": "string", "pattern": "^[a-f0-9]{64}$"},
        "test_command": {"type": "string", "minLength": 1, "maxLength": 512},
    },
}
COMPUTER_RESULT_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "additionalProperties": False,
    "required": ["exit_code", "output_tail"],
    "properties": {"exit_code": {"type": "integer"}, "output_tail": {"type": "string", "maxLength": 8192}},
}

RECOVERY_BUDGETS = {
    "max_evidence_bytes": 1_048_576,
    "max_manual_bytes_per_case": 1_048_576,
    "max_manual_records_per_case": 16,
    "max_observations": 64,
    "max_query_calls": 20,
    "max_query_execution_seconds": 600,
    "max_scheduling_seconds": 86_400,
}


@dataclass(frozen=True)
class Principals:
    """Deployment-owned identities. Never taken from request bodies."""

    controller: Principal = Principal("ghostfleet-controller", "ghostfleet-control-plane")
    issuer: Principal = Principal("ghostfleet-approver", "ghostfleet-operator-terminal")
    administrator: Principal = Principal("ghostfleet-admin", "ghostfleet-control-plane")
    adapter: Principal = Principal("ghostfleet-computer-adapter", "ghostfleet-control-plane")
    manual: Principal = Principal("ghostfleet-manual-reconciler", "ghostfleet-operator-terminal")
    reader: Principal = Principal("ghostfleet-reader", "ghostfleet-control-plane")
    supervisor: Principal = Principal("ghostfleet-supervisor", "ghostfleet-control-plane")

    def roles(self) -> dict[str, Principal]:
        return {"controller": self.controller, "issuer": self.issuer, "administrator": self.administrator,
                "adapter": self.adapter, "manual": self.manual, "reader": self.reader,
                "supervisor": self.supervisor}


def tool_name(provider_id: str) -> str:
    """One dispatch tool per computer, because each has its own deployment identity."""
    return f"{provider_id}.{COMPUTER_TOOL_SUFFIX}"


def digest(value: Any) -> str:
    return engine_validation.digest(value)


def iso(seconds: float) -> str:
    return dt.datetime.fromtimestamp(seconds, dt.UTC).isoformat()


def ns() -> dict[str, str]:
    return {"authority_id": AUTHORITY_ID, "tenant_id": TENANT_ID}


def authority_config(principals: Principals) -> dict[str, Any]:
    config: dict[str, Any] = {"schema_version": "pdx_er003_authority_config_draft_v2", **ns(), "revision": 1}
    for role, principal in principals.roles().items():
        config[role + "_principals"] = [principal.name]
    return config


def deployment(provider_id: str) -> dict[str, Any]:
    value = {"kind": "deployment_bundle", "bundle_name": "ghostfleet-computers", "bundle_version": "0.1.0",
             "bundle_digest": digest({"bundle": "ghostfleet-computers", "provider": provider_id}),
             "registry_revision": 1, "entrypoint_symbol": f"ghostfleet.providers.computers:{provider_id}"}
    value["identity_digest"] = digest(value)
    return value


def tool_definition(provider_id: str) -> dict[str, Any]:
    return {
        "name": tool_name(provider_id), "version": "1.0",
        "skill_definition_digest": digest({"skill": tool_name(provider_id)}),
        "input_schema_id": "https://ghostfleet.invalid/schemas/computer-job-v1.json",
        "input_schema_digest": digest(COMPUTER_JOB_SCHEMA),
        "output_schema_id": "https://ghostfleet.invalid/schemas/computer-result-v1.json",
        "output_schema_digest": digest(COMPUTER_RESULT_SCHEMA),
        "verification_hooks_digest": digest({"hooks": ["ghostfleet.verifier.local_rerun"]}),
        "deployment": deployment(provider_id), "executor_kind": "in_process", "idempotent_read_only": False,
    }


def execution_policy_digest(provider_id: str) -> str:
    return digest({"policy": "ghostfleet.computer", "provider": provider_id, "secrets_forwarded": False})


def provider_register(provider_id: str, lookup_proof: dict[str, Any]) -> dict[str, Any]:
    dep = deployment(provider_id)
    return {
        "schema_version": "pdx_er003_provider_register_draft_v2", **ns(),
        "request_id": f"register-{provider_id}", "idempotency_key": f"provider-register-{provider_id}-r1",
        "provider_profile_id": provider_id, "revision": 1, "account_alias": provider_id, "environment": ENVIRONMENT,
        "budgets": dict(RECOVERY_BUDGETS), "dedupe_retention_seconds": 0,
        "endpoint_policy_digest": digest({"endpoint": provider_id}),
        "execution_policy_digest": execution_policy_digest(provider_id),
        "outcome_mapping_digest": digest({"outcomes": "found=confirmed_succeeded"}),
        "provider_key_format": "lowercase_hex_32", "submit_deployment": dep, "query_deployment": dep,
        "recovery_mode": "query_only", "lookup_proven": True, "lookup_proof": lookup_proof,
    }


def subject_id(work_order_id: str) -> str:
    return f"{work_order_id}.apply"


def operation_specification(provider_id: str, profile_digest: str, payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "payload_artifact": payload, "payload_schema_id": PAYLOAD_SCHEMA_ID,
        "payload_schema_digest": digest(COMPUTER_JOB_SCHEMA), "evidence_artifacts": [],
        "provider_profile_id": provider_id, "provider_profile_revision": 1, "provider_profile_digest": profile_digest,
        "account_alias": provider_id, "environment": ENVIRONMENT,
        "executor_identity_digest": deployment(provider_id)["identity_digest"],
        "execution_policy_digest": execution_policy_digest(provider_id),
    }


def subject_register(work_order_id: str, specification: dict[str, Any]) -> dict[str, Any]:
    return {"schema_version": "pdx_er003_subject_register_draft_v2", **ns(),
            "request_id": f"subject-{work_order_id}", "idempotency_key": f"subject-register-{work_order_id}",
            "operation_subject_id": subject_id(work_order_id), "specification": specification}


def issuer_freshness(principals: Principals, now: float, epoch: int = 1) -> dict[str, Any]:
    stamp = int(now)
    return {"schema_version": "pdx_er003_issuer_freshness_draft_v2", **ns(),
            "request_id": f"freshness-{stamp}", "idempotency_key": f"issuer-freshness-{stamp}",
            "issuer_id": principals.issuer.name, "issuer_epoch": epoch,
            "observed_at": iso(now - 1), "valid_until": iso(now + 25)}


def authorization_id(work_order_id: str) -> str:
    return f"approval-{work_order_id}"


def authorization_register(work_order_id: str, provider_id: str, operation_digest: str, actor_id: str,
                           principals: Principals, issued_at: str, expires_at: str) -> dict[str, Any]:
    return {"schema_version": "pdx_er003_authorization_register_draft_v2", **ns(),
            "request_id": f"authorization-{work_order_id}", "idempotency_key": f"authorization-{work_order_id}",
            "authorization_id": authorization_id(work_order_id), "issuer_id": principals.issuer.name,
            "actor_id": actor_id, "operation_subject_id": subject_id(work_order_id),
            "operation_digest": operation_digest, "controller_principal": principals.controller.name,
            "execution_policy_digest": execution_policy_digest(provider_id), "max_operations": 1,
            "issued_at": issued_at, "expires_at": expires_at, "issuer_epoch": 1}


def dispatch_policy_id(work_order_id: str) -> str:
    return f"policy-{work_order_id}"


def dispatch_policy(work_order_id: str, workflow_job_id: str, provider_id: str, run_a_plan_digest: str,
                    decision_step_id: str, principals: Principals) -> dict[str, Any]:
    return {
        "schema_version": "pdx_dynamic_dispatch_policy_register_request_v1",
        "request_id": f"policy-request-{work_order_id}", "dispatch_policy_id": dispatch_policy_id(work_order_id),
        "workflow_job_id": workflow_job_id, "workflow_step_id": "apply", "run_a_plan_digest": run_a_plan_digest,
        "decision_step_id": decision_step_id, "policy_revision_epoch": 1,
        "allowed_tool_names": [tool_name(provider_id)], "allowed_tools": [tool_definition(provider_id)],
        "proposal_limits": {"max_depth": 8, "max_properties_per_object": 64, "max_total_keys": 256,
                            "max_canonical_bytes": 65536, "max_secret_refs": 8, "max_array_length": 1024},
        "expires_at": None, "caller_authority_id": principals.controller.name,
    }


def proposal_schema_digest() -> str:
    path = next(Path(pdx_artifact_engine.__file__).parent.rglob("pdx_dynamic_dispatch_tool_proposal_v1.schema.json"))
    return hashlib.sha256(path.read_bytes()).hexdigest()


def decision_import(work_order_id: str, workflow_job_id: str, provider_id: str, policy: dict[str, Any],
                    arguments: dict[str, Any],
                    run_a: dict[str, Any], manifest_artifact: dict[str, Any], recorded_at: str,
                    principals: Principals) -> dict[str, Any]:
    receipt: dict[str, Any] = {
        "schema_version": "pdx_dynamic_dispatch_decision_receipt_v1",
        "decision_receipt_id": f"decision-{work_order_id}", "workflow_job_id": workflow_job_id,
        "workflow_step_id": "apply", "source_run_id": run_a["run_id"], "source_plan_digest": run_a["plan_digest"],
        "decision_step_id": run_a["decision_step_id"], "decision_attempt_number": 1,
        "dispatch_policy_id": policy["dispatch_policy_id"], "policy_revision_epoch": policy["policy_revision_epoch"],
        "policy_digest": policy["policy_digest"], "proposal_schema_id": PROPOSAL_SCHEMA_ID,
        "proposal_schema_digest": proposal_schema_digest(), "tool_name": tool_name(provider_id),
        "arguments": arguments, "arguments_digest": digest(arguments),
        "source_manifest_artifact": manifest_artifact, "terminal_status": "completed",
        "credential_free_guarantee": True, "recorded_at": recorded_at,
    }
    receipt["canonical_proposal_digest"] = digest({k: receipt[k] for k in (
        "proposal_schema_id", "proposal_schema_digest", "tool_name", "arguments")})
    receipt["decision_receipt_digest"] = digest({k: v for k, v in receipt.items() if k != "decision_receipt_digest"})
    return {"schema_version": "pdx_dynamic_dispatch_decision_import_request_v1",
            "request_id": f"decision-import-{work_order_id}", "workflow_job_id": workflow_job_id,
            "workflow_step_id": "apply", "source_manifest_artifact": manifest_artifact,
            "decision_receipt": receipt, "caller_authority_id": principals.controller.name}


def activation_request(work_order_id: str, operation_digest: str, workflow_job_id: str, plan_digest: str,
                       principals: Principals) -> dict[str, Any]:
    return {"schema_version": "pdx_external_operation_activation_request_draft_v1", **ns(),
            "request_id": f"activate-{work_order_id}", "idempotency_key": f"activation-{work_order_id}",
            "operation_subject_id": subject_id(work_order_id), "operation_digest": operation_digest,
            "authorization_id": authorization_id(work_order_id), "issuer_id": principals.issuer.name,
            "workflow_job_id": workflow_job_id, "workflow_step_id": "apply", "plan_digest": plan_digest}


def observation_request(projection: dict[str, Any], evidence: dict[str, Any], observed_at: str) -> dict[str, Any]:
    suffix = projection["operation_id"][-12:]
    body = {k: projection[k] for k in ("authority_id", "tenant_id", "operation_subject_id", "operation_id",
                                       "operation_digest", "provider_profile_digest", "account_alias",
                                       "environment", "provider_key_digest")}
    body.update(schema_version="pdx_external_operation_observation_request_draft_v1",
                request_id=f"observe-{suffix}", observation_id=f"observation-{suffix}", channel="query_adapter",
                outcome="confirmed_succeeded", observed_at=observed_at, provider_operation_id=f"remote-{suffix}",
                evidence_artifact=evidence)
    return body


def reconcile_request(projection: dict[str, Any], attempt: int) -> dict[str, Any]:
    body = {k: projection[k] for k in ("authority_id", "tenant_id", "operation_id", "operation_digest",
                                       "provider_profile_digest")}
    body.update(schema_version="pdx_er003_reconcile_request_draft_v2",
                request_id=f"reconcile-{projection['operation_id'][-12:]}-{attempt}",
                idempotency_key=f"reconcile-{projection['operation_id']}-{attempt}",
                expected_sequence=projection["sequence"])
    return body
