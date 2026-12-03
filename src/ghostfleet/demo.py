"""The demo Work Order and the offline (mock) answers used when no keys are configured."""

from __future__ import annotations

import difflib
import importlib.resources as _res
from pathlib import Path

from ghostfleet.contracts import AcceptancePolicy, BudgetPolicy, PrivacyPolicy, RepoRef, WorkOrder


def _demo_repo() -> Path:
    """Locate examples/broken_repo whether we are running from source or an installed wheel."""
    # installed as a wheel: package data is at ghostfleet.examples.broken_repo
    try:
        return Path(str(_res.files("ghostfleet.examples.broken_repo")))
    except (TypeError, FileNotFoundError, ModuleNotFoundError):
        pass
    # running from the source tree
    candidate = Path(__file__).resolve().parents[2] / "examples" / "broken_repo"
    if candidate.is_dir():
        return candidate
    raise FileNotFoundError("demo repo not found (install with pip or run from the source tree)")


DEMO_REPO: Path = _demo_repo()
DEMO_TEST_COMMAND = "python -m unittest discover -s tests -t ."
_BUG = "(cents * percent) // 10  # BUG: divides by 10 instead of 100"


def demo_order(work_order_id: str = "wo-demo-0001", destinations: tuple[str, ...] = ()) -> WorkOrder:
    return WorkOrder(
        work_order_id=work_order_id,
        objective="Fix the failing discount tests in the invoice library without editing the tests.",
        repo=RepoRef(path=str(DEMO_REPO)),
        budget=BudgetPolicy(max_usd=0.0, free_only=True),
        privacy=PrivacyPolicy(data_classification="public", allowed_destinations=destinations),
        acceptance=AcceptancePolicy(min_total_tests=6, max_diff_lines=40, protected_paths=("tests",)),
        max_runtime_minutes=20,
    )


def _diff(rel: str, old: str, new: str) -> str:
    before = (DEMO_REPO / rel).read_text(encoding="utf-8").splitlines(keepends=True)
    after = [line.replace(old, new) for line in before]
    return "".join(difflib.unified_diff(before, after, f"a/{rel}", f"b/{rel}"))


def mock_fix_answer() -> str:
    """What the offline mock model returns: the correct one-line fix, as a fenced diff."""
    return "```diff\n" + _diff("invoice/totals.py", _BUG, "(cents * percent) // 100") + "```\n"


def mock_cheating_answer() -> str:
    """A tempting wrong answer: make the tests pass by weakening them. The verifier must reject it."""
    return _diff("tests/test_totals.py", "self.assertEqual(apply_discount(2000, 10), 1800)", "pass")
