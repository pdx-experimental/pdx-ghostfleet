"""Integration tests against the published Engine and Kernel. No mocks of either.

Only the computer is a countable mock, so tests can prove how many times a job was accepted.
"""

from __future__ import annotations

import pytest
from pdx_artifact_engine.contracts.external_operations import validation as engine_validation

from ghostfleet.contracts import PrivacyPolicy, RepoRef, WorkOrder
from ghostfleet.engine import EngineRuntime
from ghostfleet.evidence import EVIDENCE_FIELDS, kernel_verdict
from ghostfleet.providers.computers import MockComputer

PATCH = "--- a/calc.py\n+++ b/calc.py\n@@ -1,2 +1,2 @@\n def add(a, b):\n-    return a - b\n+    return a + b\n"


def make_order(name: str = "wo-int-0001") -> WorkOrder:
    return WorkOrder(work_order_id=name, objective="Fix add()", repo=RepoRef(path="examples/broken_repo"),
                     privacy=PrivacyPolicy(allowed_destinations=("nvidia.build",)))


def measurements(**overrides: int) -> dict[str, int]:
    base = {name: 0 for name in EVIDENCE_FIELDS} | {"tests_total": 4, "diff_lines": 2}
    return base | overrides


def run_until_confirmed(engine: EngineRuntime, operation_id: str) -> dict:
    projection = engine.projection(operation_id)
    attempt = 0
    while projection["provider_outcome"] != "confirmed_succeeded" and attempt < 3:
        attempt += 1
        projection = engine.reconcile(operation_id, attempt)
    return projection


def prepare_and_start(tmp_path, order, computer, *, approve=True):
    engine = EngineRuntime(tmp_path / "gf", {"mock.computer": computer})
    proposal = engine.propose(order, "mock.model", lambda inputs: PATCH)
    prepared = engine.prepare(order, proposal, "mock.computer", "python -m pytest -q")
    if approve:
        engine.approve(prepared, actor_id="operator.local")
    return engine, prepared


def test_passing_verdict_completes_the_workflow(tmp_path):
    order = make_order()
    computer = MockComputer(tmp_path / "remote.sqlite3")
    engine, prepared = prepare_and_start(tmp_path, order, computer)
    operation_id = engine.start(prepared)
    assert run_until_confirmed(engine, operation_id)["provider_outcome"] == "confirmed_succeeded"
    assert computer.accepted_count() == 1

    verdict = kernel_verdict(order, measurements(), "c" * 64, "kernel-1")
    assert verdict["status"] == "pass"
    assert engine.record_verdict(order, verdict) == "running"
    assert engine.record_review(order, "mock.model", "looks fine (advisory)") == "completed"
    assert engine.receipt(order)["status"] == "completed"
    engine.close()


def test_failing_verdict_cancels_and_blocks_review(tmp_path):
    order = make_order("wo-int-0002")
    computer = MockComputer(tmp_path / "remote.sqlite3")
    engine, prepared = prepare_and_start(tmp_path, order, computer)
    run_until_confirmed(engine, engine.start(prepared))

    verdict = kernel_verdict(order, measurements(test_files_changed=1), "c" * 64, "kernel-2")
    assert verdict["status"] == "fail"
    assert engine.record_verdict(order, verdict) == "cancelled"
    with pytest.raises(Exception):  # noqa: B017 - any Engine refusal is acceptable; success is not
        engine.record_review(order, "mock.model", "LGTM")
    assert engine.receipt(order)["status"] == "cancelled"
    engine.close()


def test_crash_after_remote_accept_recovers_by_query_without_resubmitting(tmp_path):
    order = make_order("wo-int-0003")
    remote = tmp_path / "remote.sqlite3"
    engine, prepared = prepare_and_start(tmp_path, order, MockComputer(remote, crash_after_accept=True))
    operation_id = engine.start(prepared)  # remote accepts, then the controller "crashes"
    assert engine.projection(operation_id)["provider_outcome"] == "unknown"
    engine.close()

    computer = MockComputer(remote)
    restarted = EngineRuntime(tmp_path / "gf", {"mock.computer": computer})
    resumed = restarted.resume(order, prepared.operation_digest)
    assert resumed == operation_id
    restarted.submit(resumed)  # the Engine has no second submit permit: nothing is sent
    assert computer.accepted_count() == 1
    assert run_until_confirmed(restarted, resumed)["provider_outcome"] == "confirmed_succeeded"
    assert computer.accepted_count() == 1
    restarted.close()


def test_computer_cannot_start_without_human_approval(tmp_path):
    order = make_order("wo-int-0004")
    computer = MockComputer(tmp_path / "remote.sqlite3")
    engine, prepared = prepare_and_start(tmp_path, order, computer, approve=False)
    with pytest.raises(engine_validation.Invalid, match="RECORD_NOT_FOUND"):  # no authorization to bind
        engine.start(prepared)
    assert computer.accepted_count() == 0
    engine.close()
