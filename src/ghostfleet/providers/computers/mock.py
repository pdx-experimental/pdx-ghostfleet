"""Offline computer for tests and the keyless demo.

It counts accepted jobs in SQLite so tests can prove a job ran exactly once across crashes.
It does not run anything: the verifier's own local re-run is what decides success.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from ghostfleet.providers.base import ComputerJob, ComputerResult


class MockComputer:
    provider_id = "mock.computer"

    def __init__(self, path: str | Path, *, crash_after_accept: bool = False, exit_code: int = 0) -> None:
        self.path = Path(path)
        self.crash_after_accept = crash_after_accept
        self.exit_code = exit_code
        with sqlite3.connect(self.path) as c:
            c.execute("CREATE TABLE IF NOT EXISTS jobs (provider_key TEXT PRIMARY KEY, job TEXT, result TEXT)")

    def submit(self, job: ComputerJob, patch: bytes, provider_key: str) -> None:
        result = ComputerResult(exit_code=self.exit_code, output_tail=f"mock run of {len(patch)} patch bytes")
        with sqlite3.connect(self.path) as c:
            c.execute("INSERT INTO jobs VALUES (?, ?, ?)",
                      (provider_key, json.dumps(job.as_arguments()), json.dumps(result.as_dict())))
        if self.crash_after_accept:
            raise ConnectionError("simulated controller crash after the remote accepted the job")

    def find(self, provider_key: str) -> ComputerResult | None:
        with sqlite3.connect(self.path) as c:
            row = c.execute("SELECT result FROM jobs WHERE provider_key = ?", (provider_key,)).fetchone()
        if row is None:
            return None
        data = json.loads(row[0])
        return ComputerResult(exit_code=int(data["exit_code"]), output_tail=str(data["output_tail"]))

    def accepted_count(self) -> int:
        with sqlite3.connect(self.path) as c:
            return int(c.execute("SELECT count(*) FROM jobs").fetchone()[0])
