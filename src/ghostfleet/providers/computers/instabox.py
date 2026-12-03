"""InstaBox (instabox.sh) computer adapter.

Uses the REST API directly (no SDK dependency; `httpx` is already a project dependency).
Key discoveries from live testing on 2026-11-26:
  - PUT /v1/machines/{id}/files requires the path in the QUERY STRING, not the JSON body.
    Content goes as raw bytes; a 400 "path must be absolute" is the misleading error when
    the path is mistakenly placed in the request body.
  - GET /v1/machines/{id}/files?path=<abs> returns {"content": ..., "truncated": bool}.
  - POST /v1/machines/{id}/exec takes {"cmd": "...", "timeoutSeconds": N}; returns
    {"stdout": ..., "stderr": ..., "exitCode": N, "timedOut": bool}.
  - Machine creation requires Idempotency-Key header.
  - Free plan: max 1 machine, only agent-browser or ci templates.
  - autoSuspendAfterSeconds controls idle pause (free plan enforces 30 min anyway).

The adapter is exec-only for submit and query:
  - submit: create or resume the machine, upload the repo tarball and patch via PUT files,
            write a run script, start it in the background.
  - find:   GET the exit_code file; None while absent (job still running / unknown).

The provider key is the job directory suffix, so the Engine can query by that key after a crash.
"""

from __future__ import annotations

import base64
import os
import secrets
import time
from pathlib import Path

import httpx

from ghostfleet.providers.base import ComputerJob, ComputerResult, ProviderError
from ghostfleet.providers.computers.packing import job_script, pack_repo, require_provider_key

BASE_URL = "https://api.instabox.sh"
JOBS_ROOT = "/data/ghostfleet-jobs"
PENDING = "__GHOSTFLEET_PENDING__"
# Template allowed on the free plan that has git and Python.
FREE_TEMPLATE = "agent-browser"
# Maximum seconds for a create/resume operation poll.
CREATE_TIMEOUT_S = 180


class InstaBoxComputer:
    provider_id = "instabox"

    def __init__(self, repo_root: str | Path, *, key_env: str = "INSTA_BOX_KEY",
                 machine_name: str = "ghostfleet-main") -> None:
        self.repo_root = Path(repo_root)
        self._key_env = key_env
        self._machine_name = machine_name

    # ── ComputerProvider ───────────────────────────────────────────────────────────────────

    def submit(self, job: ComputerJob, patch: bytes, provider_key: str) -> None:
        key = require_provider_key(provider_key)
        job_dir = f"{JOBS_ROOT}/{key}"
        snapshot = base64.b64encode(pack_repo(self.repo_root / job.repo)).decode("ascii")
        script = job_script(job_dir, job.test_command)

        with self._client() as c:
            machine_id = self._ensure_machine(c)
            # Upload snapshot
            self._put_file(c, machine_id, f"{job_dir}/repo.tgz.b64", snapshot.encode("ascii"))
            # Upload patch
            self._put_file(c, machine_id, f"{job_dir}/patch.diff", patch)
            # Upload run script
            self._put_file(c, machine_id, f"{job_dir}/run.sh", script.encode("utf-8"))
            # Start in background
            cmd = (f"cd {job_dir} && "
                   "base64 -d repo.tgz.b64 > repo.tgz && "
                   "nohup bash run.sh > runner.log 2>&1 < /dev/null & echo started")
            r = c.post(f"/v1/machines/{machine_id}/exec",
                       json={"cmd": cmd, "timeoutSeconds": 60})
            self._check(r, "start job script")

    def find(self, provider_key: str) -> ComputerResult | None:
        key = require_provider_key(provider_key)
        job_dir = f"{JOBS_ROOT}/{key}"

        with self._client() as c:
            try:
                machine_id = self._machine_id(c)
            except ProviderError:
                return None  # machine doesn't exist yet or was deleted
            if machine_id is None:
                return None

            # Read exit_code file (written last in the script)
            r = c.get(f"/v1/machines/{machine_id}/files",
                      params={"path": f"{job_dir}/exit_code"})
            if r.status_code == 404:
                return None  # job not finished yet
            if r.status_code != 200:
                return None
            data = r.json()
            if data.get("truncated") or not data.get("content", "").strip():
                return None
            try:
                exit_code = int(data["content"].strip().splitlines()[-1])
            except (ValueError, IndexError):
                return None

            # Read the last 4 KB of output
            r2 = c.get(f"/v1/machines/{machine_id}/files",
                       params={"path": f"{job_dir}/output.txt", "maxBytes": "4096"})
            output_tail = r2.json().get("content", "") if r2.status_code == 200 else ""
            return ComputerResult(exit_code=exit_code, output_tail=output_tail[-4000:])

    # ── machine lifecycle ─────────────────────────────────────────────────────────────────

    def _ensure_machine(self, c: httpx.Client) -> str:
        """Return a running machine id; create or resume as needed."""
        mid = self._machine_id(c)
        if mid is not None:
            m = c.get(f"/v1/machines/{mid}").json()
            state = m.get("state", "")
            if state == "running":
                return mid
            if state in ("suspended", "stopped", "paused"):
                return self._resume(c, mid)
        return self._create(c)

    def _machine_id(self, c: httpx.Client) -> str | None:
        """Find an existing machine by name, or None."""
        r = c.get("/v1/machines")
        r.raise_for_status()
        for m in r.json().get("machines", []):
            if m.get("name") == self._machine_name:
                return m["id"]
        return None

    def _create(self, c: httpx.Client) -> str:
        ikey = f"gf-create-{self._machine_name}-{secrets.token_hex(8)}"
        r = c.post("/v1/machines",
                   json={"name": self._machine_name, "templateId": FREE_TEMPLATE,
                         "autoSuspendAfterSeconds": 1800},
                   headers={"Idempotency-Key": ikey})
        self._check(r, "create machine")
        op = r.json()
        machine_id = op.get("machineId") or op.get("id")
        op_id = op.get("id") or op.get("operationId")
        return self._wait_op(c, op_id, machine_id, "create")

    def _resume(self, c: httpx.Client, machine_id: str) -> str:
        ikey = f"gf-resume-{machine_id}-{secrets.token_hex(4)}"
        r = c.post(f"/v1/machines/{machine_id}/resume",
                   content=b"{}",
                   headers={"Idempotency-Key": ikey, "Content-Type": "application/json"})
        self._check(r, "resume machine")
        op_id = r.json().get("id") or r.json().get("operationId")
        return self._wait_op(c, op_id, machine_id, "resume")

    def _wait_op(self, c: httpx.Client, op_id: str, machine_id: str, label: str) -> str:
        deadline = time.monotonic() + CREATE_TIMEOUT_S
        while time.monotonic() < deadline:
            if op_id:
                r = c.get(f"/v1/operations/{op_id}", params={"wait": "15s"})
                if r.status_code == 200:
                    op = r.json()
                    if op.get("state") == "succeeded":
                        m_id = op.get("machineId") or machine_id
                        return m_id
                    if op.get("state") == "failed":
                        raise ProviderError(f"instabox {label} failed: {op.get('error')}")
            time.sleep(2)
        raise ProviderError(f"instabox {label} timed out after {CREATE_TIMEOUT_S}s")

    # ── file helpers ──────────────────────────────────────────────────────────────────────

    def _put_file(self, c: httpx.Client, machine_id: str, path: str, data: bytes) -> None:
        """Upload `data` to `path` using the query-string path form (the correct API shape)."""
        r = c.put(f"/v1/machines/{machine_id}/files",
                  params={"path": path, "parents": "true"},
                  content=data,
                  headers={"Content-Type": "application/octet-stream"})
        self._check(r, f"write file {path}")

    # ── utilities ─────────────────────────────────────────────────────────────────────────

    def _client(self) -> httpx.Client:
        api_key = os.environ.get(self._key_env)
        if not api_key:
            raise ProviderError(f"{self._key_env} is not set")
        return httpx.Client(base_url=BASE_URL, headers={"X-API-Key": api_key},
                            timeout=90, follow_redirects=True)

    @staticmethod
    def _check(r: httpx.Response, action: str) -> None:
        if r.status_code not in (200, 201, 202):
            try:
                msg = r.json().get("error", {}).get("message", r.text[:200])
            except Exception:  # noqa: BLE001
                msg = r.text[:200]
            raise ProviderError(f"instabox {action} failed ({r.status_code}): {msg}")
