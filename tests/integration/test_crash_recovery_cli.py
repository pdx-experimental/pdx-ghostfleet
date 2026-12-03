"""Kill the controller right after the computer accepts the job, restart it, and finish exactly once."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from ghostfleet.providers.computers import MockComputer
from ghostfleet.providers.computers.faults import CRASH_EXIT_CODE

ROOT = Path(__file__).resolve().parents[2]


def cli(work_dir: Path, *args: str) -> subprocess.CompletedProcess:
    env = {"PYTHONPATH": str(ROOT / "src"), "PATH": os.environ.get("PATH", "")}
    env |= {k: os.environ[k] for k in ("SYSTEMROOT", "TEMP", "TMP", "USERPROFILE") if k in os.environ}
    return subprocess.run([sys.executable, "-m", "ghostfleet.cli.main", "--work-dir", str(work_dir), *args],
                          cwd=ROOT, env=env, capture_output=True, text=True, timeout=120, check=False)


def test_crash_after_submit_then_resume_runs_the_job_once(tmp_path):
    work = tmp_path / "gf"
    crashed = cli(work, "run", "--offline", "--id", "wo-crash-0001", "--crash-after-submit")
    assert crashed.returncode == CRASH_EXIT_CODE, crashed.stdout + crashed.stderr
    assert MockComputer(work / "mock-computer.sqlite3").accepted_count() == 1

    resumed = cli(work, "resume", "--offline", "--id", "wo-crash-0001")
    assert resumed.returncode == 0, resumed.stdout + resumed.stderr
    assert "RESULT: SUCCEEDED" in resumed.stdout
    assert "operation as unknown" in resumed.stdout
    assert MockComputer(work / "mock-computer.sqlite3").accepted_count() == 1
