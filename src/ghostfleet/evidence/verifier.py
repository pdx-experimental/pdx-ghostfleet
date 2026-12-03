"""Independent local verifier.

It never trusts what a computer or a model reported. It unpacks the same secret-free snapshot the
computer received, applies the approved patch, re-runs the tests in a clean environment, and
measures the patch itself. The measurements go to the Kernel, which gives the verdict.
"""

from __future__ import annotations

import fnmatch
import io
import os
import re
import subprocess
import sys
import tarfile
import tempfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from ghostfleet.contracts.work_order import WorkOrder
from ghostfleet.providers.computers.packing import pack_repo

_DIFF_PATH = re.compile(r"^(?:\+\+\+|---) (?:[ab]/)?(\S+)", re.MULTILINE)
_UNITTEST_RAN = re.compile(r"^Ran (\d+) tests? in", re.MULTILINE)
_UNITTEST_FAILED = re.compile(r"^FAILED \((.+)\)$", re.MULTILINE)
_PYTEST_COUNTS = re.compile(r"(\d+) (passed|failed|error|errors)\b")
_TEST_FILE = ("test_*.py", "*_test.py", "tests/*", "*/tests/*", "test/*", "*/test/*", "conftest.py", "*/conftest.py")
_SAFE_ENV = ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "HOME", "USERPROFILE", "LANG")


@dataclass(frozen=True)
class Verification:
    measurements: dict[str, int]
    patch_applied: bool
    changed_paths: tuple[str, ...]
    output_tail: str
    notes: tuple[str, ...] = field(default=())

    def document(self) -> dict[str, object]:
        """The stored measurement document whose SHA-256 the Kernel evidence cites."""
        return {"schema_version": "ghostfleet_measurements_v1", "measurements": self.measurements,
                "patch_applied": self.patch_applied, "changed_paths": list(self.changed_paths),
                "output_tail": self.output_tail, "notes": list(self.notes)}


def _actual_changed_paths(repo_dir: Path) -> tuple[str, ...]:
    """All files that git reports as changed, added, deleted or renamed after `apply_patch` ran.

    Uses `git status --porcelain -uall` which covers:
      * tracked files modified or deleted (like `git diff --name-only HEAD`)
      * NEW untracked files added by the patch (which `git diff HEAD` misses entirely)
      * renames
    The `-c core.quotepath=false` flag disables C-quoting so paths with special characters
    are returned verbatim and are never wrapped in double quotes.
    """
    done = subprocess.run(
        ["git", "-c", "core.quotepath=false", "status", "--porcelain", "-uall"],
        cwd=repo_dir, env=clean_env(), capture_output=True, text=True, check=False,
    )
    paths: list[str] = []
    for line in done.stdout.splitlines():
        if len(line) < 4:
            continue
        path = line[3:].strip()
        # Rename lines look like:  R  old -> new  or  R  old -> new  (two-col status)
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        # Remove any remaining C-quoting the shell may have left (belt-and-suspenders)
        path = path.strip('"')
        if path:
            paths.append(path)
    return tuple(sorted(paths))


def changed_paths(patch: str) -> tuple[str, ...]:
    """Extract changed file paths from diff headers. Used ONLY for diff_lines counting."""
    paths = {m.group(1) for m in _DIFF_PATH.finditer(patch) if m.group(1) != "/dev/null"}
    return tuple(sorted(paths))


def diff_lines(patch: str) -> int:
    return sum(1 for line in patch.splitlines()
               if (line.startswith("+") and not line.startswith("+++"))
               or (line.startswith("-") and not line.startswith("---")))


def is_test_file(path: str) -> bool:
    posix = PurePosixPath(path).as_posix()
    return any(fnmatch.fnmatch(posix, pattern) or fnmatch.fnmatch(PurePosixPath(posix).name, pattern)
               for pattern in _TEST_FILE)


def is_protected(path: str, protected: tuple[str, ...]) -> bool:
    posix = PurePosixPath(path).as_posix()
    for rule in protected:
        rule = rule.replace("\\", "/").rstrip("/")
        if posix == rule or posix.startswith(rule + "/") or fnmatch.fnmatch(posix, rule):
            return True
    return False


def parse_test_counts(output: str) -> tuple[int, int] | None:
    """(total, failed) from unittest or pytest output, or None if unrecognised."""
    ran = _UNITTEST_RAN.findall(output)
    if ran:
        total = int(ran[-1])
        failed = 0
        summary = _UNITTEST_FAILED.findall(output)
        if summary:
            for part in summary[-1].split(","):
                name, _, number = part.strip().partition("=")
                if name in {"failures", "errors"} and number.isdigit():
                    failed += int(number)
        return total, failed
    counts: dict[str, int] = {}
    for number, kind in _PYTEST_COUNTS.findall(output):
        counts[kind] = counts.get(kind, 0) + int(number)
    if counts:
        failed = counts.get("failed", 0) + counts.get("error", 0) + counts.get("errors", 0)
        return counts.get("passed", 0) + failed, failed
    return None


def clean_env() -> dict[str, str]:
    """Child environment with no provider keys or other secrets."""
    env = {name: os.environ[name] for name in _SAFE_ENV if name in os.environ}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def run_tests(repo_dir: Path, command: str, timeout_seconds: int) -> tuple[int, str]:
    argv = command.split()
    if argv and argv[0] in {"python", "python3"}:
        argv[0] = sys.executable
    try:
        done = subprocess.run(argv, cwd=repo_dir, env=clean_env(), capture_output=True, text=True,
                              timeout=timeout_seconds, check=False)
    except subprocess.TimeoutExpired:
        return 124, "test run timed out"
    return done.returncode, (done.stdout + done.stderr)


def apply_patch(repo_dir: Path, patch: str) -> tuple[bool, str]:
    path = repo_dir.parent / "approved.diff"
    path.write_text(patch, encoding="utf-8", newline="\n")
    done = subprocess.run(["git", "apply", "--whitespace=nowarn", str(path)], cwd=repo_dir, env=clean_env(),
                          capture_output=True, text=True, check=False)
    return done.returncode == 0, done.stdout + done.stderr


def baseline(repo_root: Path, test_command: str, timeout_seconds: int = 300) -> tuple[int, str]:
    """Run the tests on the unpatched snapshot. The output is context for the model, nothing more."""
    with tempfile.TemporaryDirectory(prefix="ghostfleet-baseline-") as tmp:
        repo_dir = Path(tmp) / "repo"
        repo_dir.mkdir()
        with tarfile.open(fileobj=io.BytesIO(pack_repo(repo_root)), mode="r:gz") as tar:
            tar.extractall(repo_dir, filter="data")
        return run_tests(repo_dir, test_command, timeout_seconds)


def patch_applies(repo_root: Path, patch: str) -> bool:
    with tempfile.TemporaryDirectory(prefix="ghostfleet-check-") as tmp:
        repo_dir = Path(tmp) / "repo"
        repo_dir.mkdir()
        with tarfile.open(fileobj=io.BytesIO(pack_repo(repo_root)), mode="r:gz") as tar:
            tar.extractall(repo_dir, filter="data")
        return apply_patch(repo_dir, patch)[0]


def _init_git(repo_dir: Path) -> None:
    """Create a minimal git repository so `git diff HEAD` works on a fresh unpack.

    pack_repo excludes .git intentionally; for the verifier's own measurement we only need
    an initial commit so git can track changes.
    """
    env = clean_env()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_dir, env=env, capture_output=True, check=False)
    subprocess.run(["git", "config", "user.email", "verifier@ghostfleet"], cwd=repo_dir, env=env,
                   capture_output=True, check=False)
    subprocess.run(["git", "config", "user.name", "GhostFleet Verifier"], cwd=repo_dir, env=env,
                   capture_output=True, check=False)
    subprocess.run(["git", "add", "-A"], cwd=repo_dir, env=env, capture_output=True, check=False)
    subprocess.run(["git", "commit", "-q", "-m", "snapshot"], cwd=repo_dir, env=env,
                   capture_output=True, check=False)


def verify(order: WorkOrder, repo_root: Path, patch: str, test_command: str, spent_usd_micro: int,
           timeout_seconds: int = 300) -> Verification:
    # diff_lines uses the diff-header parser (read-only, no security impact).
    base = {
        "diff_lines": diff_lines(patch),
        "spent_usd_micro": spent_usd_micro,
    }
    with tempfile.TemporaryDirectory(prefix="ghostfleet-verify-") as tmp:
        repo_dir = Path(tmp) / "repo"
        repo_dir.mkdir()
        with tarfile.open(fileobj=io.BytesIO(pack_repo(repo_root)), mode="r:gz") as tar:
            tar.extractall(repo_dir, filter="data")
        # Give git something to diff against so `git diff HEAD` works on a fresh unpack.
        _init_git(repo_dir)
        applied, apply_output = apply_patch(repo_dir, patch)
        if not applied:
            return Verification(
                measurements=base | {"tests_failed": 0, "tests_total": 0,
                                     "test_files_changed": 0, "protected_files_changed": 0},
                patch_applied=False, changed_paths=(), output_tail=apply_output[-4000:],
                notes=("patch did not apply; no tests were run",),
            )
        # Authoritative: what git actually modified, immune to C-quoted diff headers.
        actual = _actual_changed_paths(repo_dir)
        base["test_files_changed"] = sum(1 for p in actual if is_test_file(p))
        base["protected_files_changed"] = sum(
            1 for p in actual if is_protected(p, order.acceptance.protected_paths)
        )
        exit_code, output = run_tests(repo_dir, test_command, timeout_seconds)
    counts = parse_test_counts(output)
    notes: tuple[str, ...] = ()
    if counts is None:
        counts = (0, 0)
        notes = (f"test output not recognised (exit {exit_code}); counted as zero tests",)
    total, failed = counts
    if exit_code != 0 and failed == 0:
        failed = 1
        notes += (f"test command exited {exit_code} with no reported failures; counted as one failure",)
    return Verification(measurements=base | {"tests_failed": failed, "tests_total": total}, patch_applied=True,
                        changed_paths=actual, output_tail=output[-4000:], notes=notes)
