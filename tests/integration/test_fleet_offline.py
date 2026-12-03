"""End-to-end Work Orders in offline mode: real Engine and Kernel, mock model and mock computer."""

from __future__ import annotations

from ghostfleet.approval import PreApproved
from ghostfleet.demo import DEMO_TEST_COMMAND, demo_order, mock_cheating_answer, mock_fix_answer
from ghostfleet.orchestrator import Fleet
from ghostfleet.providers import mock_registry
from ghostfleet.providers.computers import MockComputer
from ghostfleet.providers.models import MockModel


def fleet(tmp_path, answer: str) -> tuple[Fleet, MockComputer]:
    computer = MockComputer(tmp_path / "remote.sqlite3")
    return Fleet(work_dir=tmp_path / "gf", registry=mock_registry(), models={"mock.model": MockModel(answer)},
                 computers={"mock.computer": computer}, approver=PreApproved(), test_command=DEMO_TEST_COMMAND,
                 poll_seconds=0), computer


def test_correct_fix_succeeds_with_kernel_pass_and_completed_receipt(tmp_path):
    f, computer = fleet(tmp_path, mock_fix_answer())
    outcome = f.run(demo_order("wo-offline-0001"))
    assert outcome.succeeded, outcome
    assert outcome.kernel_status == "pass" and outcome.engine_state == "completed"
    assert computer.accepted_count() == 1
    kinds = [e["kind"] for e in f.events(demo_order("wo-offline-0001")).read()]
    assert kinds[0] == "work_order" and "kernel" in kinds and kinds[-1] == "result"
    f.close()


def test_patch_that_weakens_tests_is_rejected_by_the_kernel(tmp_path):
    f, computer = fleet(tmp_path, mock_cheating_answer())
    outcome = f.run(demo_order("wo-offline-0002"))
    assert not outcome.succeeded
    assert outcome.stage == "verify" and outcome.kernel_status == "fail"
    assert outcome.engine_state == "cancelled"
    f.close()


def test_garbage_answer_never_reaches_a_computer(tmp_path):
    f, computer = fleet(tmp_path, "Looks good to me!")
    outcome = f.run(demo_order("wo-offline-0003"))
    assert not outcome.succeeded and outcome.stage == "propose"
    assert computer.accepted_count() == 0
    f.close()
