from __future__ import annotations

import base64
import io
import tarfile

import httpx
import pytest

from ghostfleet.providers.base import ComputerJob
from ghostfleet.providers.computers.instabox import InstaBoxComputer
from ghostfleet.providers.computers.packing import PackingError, pack_repo, require_provider_key
from ghostfleet.providers.computers.simular_box import PENDING, SimularBoxComputer

KEY = "0123456789abcdef0123456789abcdef"


def make_repo(tmp_path):
    repo = tmp_path / "repo"
    (repo / "pkg").mkdir(parents=True)
    (repo / "pkg" / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    (repo / ".env").write_text("NVIDIA_API_KEY=should-never-leave")
    (repo / "secret.pem").write_text("-----BEGIN PRIVATE KEY-----")
    (repo / ".git").mkdir()
    (repo / ".git" / "config").write_text("[core]")
    return repo


def names_in(snapshot: bytes) -> set[str]:
    with tarfile.open(fileobj=io.BytesIO(snapshot), mode="r:gz") as tar:
        return set(tar.getnames())


def test_pack_excludes_secrets_and_vcs(tmp_path):
    assert names_in(pack_repo(make_repo(tmp_path))) == {"pkg/calc.py"}


def test_pack_is_deterministic(tmp_path):
    repo = make_repo(tmp_path)
    assert pack_repo(repo) == pack_repo(repo)


@pytest.mark.parametrize("bad", ["../etc", "ABCDEF0123456789abcdef0123456789", "x" * 32, "0" * 31, "0; rm -rf /"])
def test_provider_key_format_is_enforced(bad):
    with pytest.raises(PackingError):
        require_provider_key(bad)


class FakeBox:
    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.files: dict[str, str] = {}
        self.finished: dict[str, str] = {}

    async def __call__(self, name, arguments):
        self.calls.append((name, arguments))
        if name == "write_file":
            self.files[arguments["path"]] = arguments["content"]
            return "ok"
        if name == "shell" and "exit_code ]" in arguments["command"]:
            key = arguments["command"].split("/ghostfleet/")[1][:32]
            return self.finished.get(key, PENDING + "\n[exit status 0]")
        return "started"


def test_simular_submit_writes_job_files_and_no_secret(tmp_path):
    box = FakeBox()
    computer = SimularBoxComputer(tmp_path, call_tool=box)
    make_repo(tmp_path)
    computer.submit(ComputerJob("repo", "HEAD", "a" * 64, "python -m pytest -q"), b"--- a\n+++ b\n", KEY)
    job_dir = f"/workspace/ghostfleet/{KEY}"
    assert set(box.files) == {f"{job_dir}/repo.tgz.b64", f"{job_dir}/patch.diff", f"{job_dir}/run.sh"}
    launch = next(args["command"] for name, args in box.calls if name == "shell")
    assert "setsid -f nohup bash run.sh" in launch
    assert "< /dev/null && echo started" in launch  # acknowledge only after detaching
    assert "python3 -m pytest -q" in box.files[f"{job_dir}/run.sh"]
    snapshot = base64.b64decode(box.files[f"{job_dir}/repo.tgz.b64"])
    assert names_in(snapshot) == {"pkg/calc.py"}
    assert all("should-never-leave" not in content for content in box.files.values())
    assert [name for name, _ in box.calls] == ["box_ensure", "write_file", "write_file", "write_file", "shell"]


def test_simular_find_is_read_only_and_parses_results(tmp_path):
    box = FakeBox()
    computer = SimularBoxComputer(tmp_path, call_tool=box)
    assert computer.find(KEY) is None
    box.finished[KEY] = "0\n---\n4 passed in 0.01s\n[exit status 0]"
    result = computer.find(KEY)
    assert result is not None and result.exit_code == 0 and "4 passed" in result.output_tail
    assert all(name == "shell" for name, _ in box.calls)
    assert not any(cmd in args["command"] for _, args in box.calls for cmd in ("bash run.sh", "nohup"))


# ── InstaBox adapter tests ────────────────────────────────────────────────────────────────

class FakeInstaBox:
    """Minimal HTTPX mock transport for InstaBox REST API calls."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.files: dict[str, bytes] = {}
        self.exit_codes: dict[str, int] = {}  # provider_key -> exit_code
        self._machine_id = "m_fake12345678"
        self._machine_state = "running"
        self._op_id = "op_fake12345678"

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        method = request.method
        self.calls.append((method, path))

        # List machines
        if method == "GET" and path == "/v1/machines":
            return httpx.Response(200, json={"machines": [
                {"id": self._machine_id, "name": "ghostfleet-main", "state": self._machine_state}
            ], "nextCursor": None})

        # Get single machine
        if method == "GET" and path == f"/v1/machines/{self._machine_id}":
            return httpx.Response(200, json={"id": self._machine_id, "state": self._machine_state})

        # Exec
        if method == "POST" and path == f"/v1/machines/{self._machine_id}/exec":
            return httpx.Response(200, json={"stdout": "started", "stderr": "", "exitCode": 0,
                                             "timedOut": False, "truncated": False, "oomKilled": False})

        # PUT file (path in query string, raw bytes in body)
        if method == "PUT" and path == f"/v1/machines/{self._machine_id}/files":
            file_path = request.url.params.get("path", "")
            self.files[file_path] = request.content
            return httpx.Response(200, json={"path": file_path, "size": len(request.content),
                                             "sha256": "a" * 64, "mode": "0644", "created": True})

        # GET file
        if method == "GET" and path == f"/v1/machines/{self._machine_id}/files":
            file_path = request.url.params.get("path", "")
            if file_path.endswith("exit_code"):
                # extract provider key from path
                key = file_path.split("/ghostfleet-jobs/")[1][:32] if "/ghostfleet-jobs/" in file_path else ""
                if key in self.exit_codes:
                    return httpx.Response(200, json={"content": str(self.exit_codes[key]) + "\n", "truncated": False})
                return httpx.Response(404, json={"error": {"code": "not_found", "message": "not found"}})
            if file_path in self.files:
                return httpx.Response(200, json={"content": self.files[file_path].decode("utf-8", errors="replace"),
                                                 "truncated": False})
            return httpx.Response(404, json={"error": {"code": "not_found", "message": "not found"}})

        # Fallback
        return httpx.Response(404, json={"error": {"code": "not_found", "message": f"unhandled: {method} {path}"}})


def make_instabox_computer(tmp_path, fake: FakeInstaBox) -> InstaBoxComputer:
    computer = InstaBoxComputer(tmp_path, key_env="FAKE_IB_KEY")
    # Monkey-patch _client to use the mock transport
    import os
    os.environ["FAKE_IB_KEY"] = "ibk_test0000000000000000000000000000000000000000000000000000"
    transport = httpx.MockTransport(fake.handle)

    def _mock_client():
        key = os.environ["FAKE_IB_KEY"]
        return httpx.Client(base_url="https://api.instabox.sh",
                            headers={"X-API-Key": key},
                            transport=transport, timeout=30)

    computer._client = _mock_client
    return computer


def test_instabox_submit_writes_files_with_query_string_path(tmp_path):
    make_repo(tmp_path)
    fake = FakeInstaBox()
    computer = make_instabox_computer(tmp_path, fake)
    computer.submit(ComputerJob("repo", "HEAD", "a" * 64, "python -m pytest -q"), b"--- a\n+++ b\n", KEY)

    job_dir = f"/data/ghostfleet-jobs/{KEY}"
    written = set(fake.files.keys())
    assert f"{job_dir}/repo.tgz.b64" in written
    assert f"{job_dir}/patch.diff" in written
    assert f"{job_dir}/run.sh" in written

    # patch stored as raw bytes
    assert fake.files[f"{job_dir}/patch.diff"] == b"--- a\n+++ b\n"
    # script contains test command (python is normalized to python3 for remote compatibility)
    assert b"python3 -m pytest -q" in fake.files[f"{job_dir}/run.sh"]
    # snapshot excludes secrets
    snapshot = base64.b64decode(fake.files[f"{job_dir}/repo.tgz.b64"])
    assert names_in(snapshot) == {"pkg/calc.py"}

    # PUT calls must have used method GET for file reads and PUT for writes (read-only find calls = GET)
    put_calls = [(m, p) for m, p in fake.calls if m == "PUT"]
    assert len(put_calls) == 3  # repo.tgz.b64, patch.diff, run.sh


def test_instabox_find_returns_none_while_job_runs(tmp_path):
    fake = FakeInstaBox()
    computer = make_instabox_computer(tmp_path, fake)
    assert computer.find(KEY) is None


def test_instabox_find_returns_result_when_exit_code_present(tmp_path):
    fake = FakeInstaBox()
    fake.exit_codes[KEY] = 0
    computer = make_instabox_computer(tmp_path, fake)
    result = computer.find(KEY)
    assert result is not None and result.exit_code == 0

    fake.exit_codes[KEY] = 1
    result = computer.find(KEY)
    assert result is not None and result.exit_code == 1


def test_instabox_find_uses_only_read_operations(tmp_path):
    fake = FakeInstaBox()
    fake.exit_codes[KEY] = 0
    computer = make_instabox_computer(tmp_path, fake)
    computer.find(KEY)
    # Only GET requests on find — no POST (exec) or PUT (write)
    mutating = [(m, p) for m, p in fake.calls if m in {"POST", "PUT", "DELETE", "PATCH"}]
    assert not mutating, f"find() must not send mutating requests, found: {mutating}"


def test_instabox_no_secret_in_uploaded_snapshot(tmp_path):
    # Put a credential file in the repo
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text("x = 1")
    (repo / "credentials.json").write_text('{"NVIDIA_API_KEY": "nvapi-' + "x" * 20 + '"}')
    fake = FakeInstaBox()
    computer = make_instabox_computer(tmp_path, fake)
    # Minimal job — just check packing
    job = ComputerJob("repo", "HEAD", "a" * 64, "python -m pytest -q")
    computer.submit(job, b"--- a\n+++ b\n", KEY)
    job_dir = f"/data/ghostfleet-jobs/{KEY}"
    snapshot = base64.b64decode(fake.files[f"{job_dir}/repo.tgz.b64"])
    packed = names_in(snapshot)
    assert "app.py" in packed
    assert "credentials.json" not in packed
