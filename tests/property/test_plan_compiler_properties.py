"""Property tests for the Work Order -> Engine plan compiler and the Kernel acceptance rules.

The Engine and the Kernel are the judges here: plans are checked with the Engine's own validators,
and verdicts come from the published Kernel. Our code only has to produce inputs they accept.
"""

from __future__ import annotations

import hashlib

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pdx_artifact_engine.contracts.external_operations import validation as engine_validation
from pdx_artifact_engine.runtime_workflows.semantics import validate_plan
from prodocux_kernel.verification.evidence import verify_evidence_bundle

from ghostfleet.contracts import AcceptancePolicy, BudgetPolicy, RepoRef, WorkOrder
from ghostfleet.evidence import EVIDENCE_FIELDS, acceptance_rule_set, kernel_checks
from ghostfleet.planning import STEP_VERIFY, OperationBinding, compile_plan

SETTINGS = settings(max_examples=150, deadline=None)
hex64 = st.text(alphabet="0123456789abcdef", min_size=64, max_size=64)
ident = st.from_regex(r"[a-z][a-z0-9-]{4,30}", fullmatch=True)


@st.composite
def work_orders(draw) -> WorkOrder:
    free_only = draw(st.booleans())
    return WorkOrder(
        work_order_id="wo-" + draw(ident),
        objective=draw(st.text(min_size=1, max_size=200)),
        repo=RepoRef(path="repo"),
        budget=BudgetPolicy(max_usd=0.0 if free_only else draw(st.floats(0, 5, allow_nan=False)),
                            free_only=free_only),
        acceptance=AcceptancePolicy(min_total_tests=draw(st.integers(1, 500)),
                                    max_diff_lines=draw(st.integers(1, 5000))),
        max_runtime_minutes=draw(st.integers(1, 240)),
    )


@st.composite
def bindings(draw) -> OperationBinding:
    return OperationBinding(
        authority_id=draw(ident), tenant_id=draw(ident), operation_subject_id=draw(ident),
        operation_digest=draw(hex64), provider_profile_digest=draw(hex64), authorization_id=draw(ident),
        issuer_id=draw(ident), dispatch_policy_id=draw(ident), run_a_plan_digest=draw(hex64),
    )


@SETTINGS
@given(work_orders(), bindings())
def test_compiled_plan_passes_engine_validation(order, binding):
    plan = compile_plan(order, binding)
    engine_validation.parent_plan(plan)  # raises Invalid on any shape or v3 binding violation
    computed = engine_validation.digest({k: v for k, v in plan.items() if k != "plan_digest"})
    assert validate_plan(plan, computed) == []


@SETTINGS
@given(work_orders(), bindings())
def test_compiler_is_deterministic_and_binds_the_kernel_rule_set(order, binding):
    first, second = compile_plan(order, binding), compile_plan(order, binding)
    assert first == second
    verify = next(s for s in first["steps"] if s["workflow_step_id"] == STEP_VERIFY)
    assert verify["check_definition_digest"] == acceptance_rule_set(order)["sha256"]
    assert first["budgets"]["max_total_runtime_seconds"] == order.max_runtime_minutes * 60


@SETTINGS
@given(work_orders(), work_orders(), bindings())
def test_different_acceptance_rules_never_share_a_check_digest(a, b, binding):
    if kernel_checks(a) != kernel_checks(b):
        assert acceptance_rule_set(a)["sha256"] != acceptance_rule_set(b)["sha256"]


def _bundle(order: WorkOrder, evidence: dict[str, int]) -> dict:
    source = hashlib.sha256(repr(sorted(evidence.items())).encode()).hexdigest()
    items = [
        {"evidence_id": name, "document_id": "rerun", "field_name": name, "value_type": "integer",
         "value": evidence[name], "confidence": 1.0,
         "source_reference": {"schema_version": "prodocux_source_reference_v1", "source_sha256": source,
                              "media_type": "application/json",
                              "locator": {"kind": "worksheet", "sheet": "rerun", "cell_range": f"B{i + 1}"},
                              "snippet": "", "truncated": False,
                              "extraction": {"method": "host_supplied", "extractor_id": "ghostfleet.verifier",
                                             "extractor_version": "1"}}}
        for i, name in enumerate(EVIDENCE_FIELDS)
    ]
    return {"schema_version": "prodocux_evidence_bundle_request_v1", "request_id": "pbt",
            "rule_set": acceptance_rule_set(order),
            "documents": [{"document_id": "rerun", "source_sha256": source, "media_type": "application/json"}],
            "evidence": items, "checks": kernel_checks(order)}


def _expected_pass(order: WorkOrder, e: dict[str, int]) -> bool:
    """The acceptance policy written plainly. The Kernel must agree with it."""
    return (
        e["tests_failed"] == 0
        and e["tests_total"] >= order.acceptance.min_total_tests
        and e["test_files_changed"] == 0
        and e["protected_files_changed"] == 0
        and 0 <= e["diff_lines"] <= order.acceptance.max_diff_lines
        and 0 <= e["spent_usd_micro"] <= order.budget.max_usd_micro
    )


@st.composite
def order_and_evidence(draw) -> tuple[WorkOrder, dict[str, int]]:
    """Each rule is independently satisfied or violated, with values at or just past its threshold."""
    order = draw(work_orders())
    min_total = order.acceptance.min_total_tests
    max_diff = order.acceptance.max_diff_lines
    cap = order.budget.max_usd_micro

    def pick(ok_values, bad_values):
        return draw(st.sampled_from(ok_values)) if draw(st.booleans()) else draw(st.sampled_from(bad_values))

    evidence = {
        "tests_failed": pick([0], [1, 2]),
        "tests_total": pick([min_total, min_total + 1], [min_total - 1, 0]),
        "test_files_changed": pick([0], [1]),
        "protected_files_changed": pick([0], [1]),
        "diff_lines": pick([0, max_diff], [max_diff + 1]),
        "spent_usd_micro": pick([0, cap], [cap + 1]),
    }
    return order, evidence


@settings(max_examples=400, deadline=None)
@given(order_and_evidence())
def test_kernel_verdict_matches_the_acceptance_policy(case):
    order, evidence = case
    result = verify_evidence_bundle(_bundle(order, evidence))
    assert result["status"] in {"pass", "fail"}
    assert (result["status"] == "pass") == _expected_pass(order, evidence)


@pytest.mark.parametrize("field", ["test_files_changed", "protected_files_changed"])
def test_touching_tests_or_protected_paths_fails_even_when_tests_pass(field):
    order = WorkOrder(work_order_id="wo-cheat-0001", objective="x", repo=RepoRef(path="repo"))
    evidence = {name: 0 for name in EVIDENCE_FIELDS} | {"tests_total": 10, field: 1}
    result = verify_evidence_bundle(_bundle(order, evidence))
    assert result["status"] == "fail"
