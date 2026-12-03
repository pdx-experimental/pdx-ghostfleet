from __future__ import annotations

import difflib
from pathlib import Path

from ghostfleet.contracts import AcceptancePolicy, RepoRef, WorkOrder
from ghostfleet.evidence import kernel_verdict
from ghostfleet.evidence.verifier import (
    changed_paths,
    clean_env,
    diff_lines,
    is_protected,
    is_test_file,
    parse_test_counts,
    verify,
)

REPO = Path(__file__).resolve().parents[2] / "examples" / "broken_repo"
COMMAND = "python -m unittest discover -s tests -t ."


def diff(rel: str, old: str, new: str) -> str:
    before = (REPO / rel).read_text(encoding="utf-8").splitlines(keepends=True)
    after = [line.replace(old, new) for line in before]
    return "".join(difflib.unified_diff(before, after, f"a/{rel}", f"b/{rel}"))


BUG = "(cents * percent) // 10  # BUG: divides by 10 instead of 100"
FIX = diff("invoice/totals.py", BUG, "(cents * percent) // 100")
CHEAT = diff("tests/test_totals.py", "self.assertEqual(apply_discount(2000, 10), 1800)", "pass")


def order(**acceptance) -> WorkOrder:
    return WorkOrder(work_order_id="wo-verify-0001", objective="fix", repo=RepoRef(path=str(REPO)),
                     acceptance=AcceptancePolicy(min_total_tests=6, **acceptance))


def test_parses_unittest_and_pytest_output():
    assert parse_test_counts("Ran 6 tests in 0.001s\n\nFAILED (failures=2, errors=1)\n") == (6, 3)
    assert parse_test_counts("Ran 6 tests in 0.001s\n\nOK\n") == (6, 0)
    assert parse_test_counts("==== 4 passed, 1 failed in 0.2s ====") == (5, 1)
    assert parse_test_counts("nothing here") is None


def test_patch_measurements():
    assert changed_paths(FIX) == ("invoice/totals.py",)
    assert diff_lines(FIX) == 2
    assert is_test_file("tests/test_totals.py") and is_test_file("pkg/conftest.py")
    assert not is_test_file("invoice/totals.py")
    assert is_protected("invoice/totals.py", ("invoice",)) and not is_protected("invoices.txt", ("invoice",))


def test_clean_env_has_no_secrets(monkeypatch):
    monkeypatch.setenv("NVIDIA_API_KEY", "should-not-pass")
    monkeypatch.setenv("SIMULAR_BOX_KEY", "should-not-pass")
    assert "should-not-pass" not in clean_env().values()


def test_real_fix_passes_the_kernel():
    result = verify(order(), REPO, FIX, COMMAND, spent_usd_micro=0)
    assert result.patch_applied and result.measurements["tests_failed"] == 0
    assert result.measurements["tests_total"] == 6
    assert kernel_verdict(order(), result.measurements, "d" * 64, "k1")["status"] == "pass"


def test_editing_tests_fails_the_kernel_even_if_tests_pass():
    result = verify(order(), REPO, CHEAT, COMMAND, spent_usd_micro=0)
    assert result.measurements["test_files_changed"] == 1
    assert kernel_verdict(order(), result.measurements, "d" * 64, "k2")["status"] == "fail"


def test_unapplied_patch_fails_the_kernel():
    result = verify(order(), REPO, FIX.replace("// 10", "// 7"), COMMAND, spent_usd_micro=0)
    assert not result.patch_applied
    assert kernel_verdict(order(), result.measurements, "d" * 64, "k3")["status"] == "fail"


def test_protected_path_fails_the_kernel():
    result = verify(order(protected_paths=("invoice",)), REPO, FIX, COMMAND, spent_usd_micro=0)
    assert result.measurements["protected_files_changed"] == 1
    assert kernel_verdict(order(protected_paths=("invoice",)), result.measurements, "d" * 64, "k4")["status"] == "fail"


def test_unpatched_repo_still_fails():
    result = verify(order(), REPO, "", COMMAND, spent_usd_micro=0)
    assert result.measurements["tests_failed"] >= 1 or not result.patch_applied
