"""Translate a Work Order's acceptance policy into ProDocuX Kernel evidence checks.

GhostFleet only states the rules. The published Kernel (`verify_evidence_bundle`) evaluates them,
and its verdict is the only thing that can permit a Work Order to succeed.
"""

from __future__ import annotations

from typing import Any

import rfc8785

from ghostfleet.contracts.work_order import WorkOrder

RULE_SET_ID = "ghostfleet.acceptance"
RULE_SET_VERSION = "1"

# Evidence fields the verifier collects from its own independent re-run. Integers only.
EVIDENCE_FIELDS = (
    "tests_failed",
    "tests_total",
    "test_files_changed",
    "protected_files_changed",
    "diff_lines",
    "spent_usd_micro",
)


def kernel_checks(order: WorkOrder) -> list[dict[str, Any]]:
    """Kernel `EvidenceCheck` documents, in a fixed order."""
    acceptance = order.acceptance
    return [
        {"check_id": "no_failing_tests", "kind": "numeric_range", "evidence_ids": ["tests_failed"],
         "minimum": 0, "maximum": 0},
        {"check_id": "tests_not_removed", "kind": "numeric_range", "evidence_ids": ["tests_total"],
         "minimum": acceptance.min_total_tests},
        {"check_id": "tests_untouched", "kind": "equality", "evidence_ids": ["test_files_changed"], "expected": 0},
        {"check_id": "protected_paths_untouched", "kind": "equality", "evidence_ids": ["protected_files_changed"],
         "expected": 0},
        {"check_id": "diff_within_limit", "kind": "numeric_range", "evidence_ids": ["diff_lines"],
         "minimum": 0, "maximum": acceptance.max_diff_lines},
        {"check_id": "spend_within_budget", "kind": "numeric_range", "evidence_ids": ["spent_usd_micro"],
         "minimum": 0, "maximum": order.budget.max_usd_micro},
    ]


def acceptance_rule_set(order: WorkOrder) -> dict[str, str]:
    """Kernel `rule_set` identity. Its SHA-256 is also the Engine check step's definition digest."""
    import hashlib

    checks = kernel_checks(order)
    return {
        "id": RULE_SET_ID,
        "version": RULE_SET_VERSION,
        "sha256": hashlib.sha256(rfc8785.dumps(checks)).hexdigest(),
    }
