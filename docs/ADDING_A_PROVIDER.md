# Adding a Provider to GhostFleet

A provider is one adapter file plus one registry entry. Nothing in the scheduler,
router, orchestrator, or Engine changes when you add a new provider.

## Model adapter (3 steps)

### 1. Create `src/ghostfleet/providers/models/<name>.py`

```python
"""<Name> model adapter."""
from __future__ import annotations

import httpx

from ghostfleet.providers.base import ProviderError
from ghostfleet.providers.models.openai_compat import OpenAICompatibleModel
from ghostfleet.security import secret

# Adjust these constants for the provider.
BASE_URL = "https://api.example.com/v1"
DEFAULT_MODEL = "example-model-id"


class ExampleModel(OpenAICompatibleModel):
    provider_id = "example.provider"

    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        *,
        transport: httpx.BaseTransport | None = None,
        api_key: str | None = None,
    ) -> None:
        key = api_key or secret("EXAMPLE_API_KEY")
        if not key:
            raise ProviderError("EXAMPLE_API_KEY is not set")
        super().__init__(base_url=BASE_URL, api_key=key, model=model, transport=transport)
```

`OpenAICompatibleModel.complete(system, prompt)` already handles:
- Bearer token injection
- HTTP 429 → `RateLimited(provider_id, retry_after_seconds)` 
- Empty content (reasoning model finished its budget) → `ProviderError`
- Secret redaction via `ghostfleet.security.redact` on every error message

### 2. Register in `src/ghostfleet/providers/registry.py`

Add a `ProviderSpec` to `default_registry()`:

```python
ProviderSpec(
    provider_id="example.provider",
    kind=ProviderKind.MODEL,
    capabilities=frozenset({"reasoning", "code_analysis", "text_generation"}),
    cost_class=CostClass.FREE_RATE_LIMITED,  # or FREE_QUOTA / PAID
    # Set byok_local_only=True if the provider's terms forbid gateway/aggregator use
    byok_local_only=False,
    priority=25,  # lower = preferred; nvidia.build is 10
),
```

`byok_local_only=True` restricts the provider to Work Orders whose `data_classification`
is `public`. The router enforces this automatically; you do not need extra code.

### 3. Mount in `src/ghostfleet/setup.py`

```python
if secret("EXAMPLE_API_KEY"):
    models["example.provider"] = ExampleModel()
```

You also need to add `"EXAMPLE_API_KEY"` to the `SECRET_ENV_VARS` tuple in
`src/ghostfleet/security.py`. Without that registration, `security.secret()` will raise a
`KeyError` and `security.redact()` will not scrub the key from error messages.

---

## Computer adapter (3 steps)

### 1. Create `src/ghostfleet/providers/computers/<name>.py`

```python
"""<Name> computer adapter."""
from __future__ import annotations

from pathlib import Path

from ghostfleet.providers.base import ComputerJob, ComputerProvider, ComputerResult, ProviderError
from ghostfleet.providers.computers.packing import job_script, pack_repo, require_provider_key

JOBS_ROOT = "/workspace/ghostfleet-jobs"
PENDING = "__GHOSTFLEET_PENDING__"


class ExampleComputer:
    provider_id = "example.computer"

    def __init__(self, repo_root: str | Path) -> None:
        self.repo_root = Path(repo_root)

    # ---- ComputerProvider -------------------------------------------------------

    def submit(self, job: ComputerJob, patch: bytes, provider_key: str) -> None:
        """Start the job on the remote machine. Called at most once per operation.

        RULES:
        - `require_provider_key(provider_key)` must be the first line (validates format).
        - Use `pack_repo(self.repo_root / job.repo)` to get the snapshot — it already
          strips secrets, dotfiles and cached artefacts.
        - Use `job_script(job_dir, job.test_command)` for the shell script — it already
          normalises `python` → `python3` and uses atomic exit_code write.
        - Write the exit_code LAST in the script (the script already does this).
        - If the machine crashes after accepting the job, the Engine calls `find()`
          to reconcile — it must NOT submit again.
        """
        key = require_provider_key(provider_key)
        job_dir = f"{JOBS_ROOT}/{key}"
        import base64
        snapshot = base64.b64encode(pack_repo(self.repo_root / job.repo)).decode("ascii")
        script = job_script(job_dir, job.test_command)

        # Upload files and start the script. Example uses a fictitious API:
        # api.upload(job_dir + "/repo.tgz.b64", snapshot.encode())
        # api.upload(job_dir + "/patch.diff", patch)
        # api.upload(job_dir + "/run.sh", script.encode())
        # api.exec(f"cd {job_dir} && base64 -d repo.tgz.b64 > repo.tgz && nohup bash run.sh &")
        raise NotImplementedError

    def find(self, provider_key: str) -> ComputerResult | None:
        """Read-only: check whether the job finished. Returns None while still running.

        RULES:
        - This method MUST be purely read-only. The Engine calls it during crash recovery;
          if it has side effects it can start a second run.
        - Return None when the exit_code file is absent (job still running or truly unknown).
        - Return ComputerResult(exit_code, output_tail) when the job is done.
        - The exit_code and output are advisory. The local verifier re-runs the tests
          independently and gives the actual verdict.
        """
        key = require_provider_key(provider_key)
        job_dir = f"{JOBS_ROOT}/{key}"

        # Example read:
        # content = api.read_file(job_dir + "/exit_code")
        # if content is None:
        #     return None
        # exit_code = int(content.strip().splitlines()[-1])
        # output = api.read_file(job_dir + "/output.txt") or ""
        # return ComputerResult(exit_code=exit_code, output_tail=output[-4000:])
        raise NotImplementedError
```

### 2. Register in `src/ghostfleet/providers/registry.py`

```python
ProviderSpec(
    provider_id="example.computer",
    kind=ProviderKind.COMPUTER,
    capabilities=frozenset({"linux", "shell", "git", "python", "isolated_execution"}),
    cost_class=CostClass.FREE_CREDIT,  # or FREE_RATE_LIMITED / PAID
    quota_unit="credits",             # or None for untracked
    sandboxed=True,
    priority=15,
),
```

### 3. Mount in `src/ghostfleet/setup.py`

```python
if secret("EXAMPLE_COMPUTER_KEY"):
    computers["example.computer"] = ExampleComputer(repo_parent)
```

Also add `"EXAMPLE_COMPUTER_KEY"` to `SECRET_ENV_VARS` in `security.py` (required for both
`security.secret()` lookup and `security.redact()` scrubbing).

---

## Minimum compliance tests for any new adapter

Add a test file `tests/unit/test_<name>.py` that covers:

| Test | Why |
|---|---|
| `submit` writes expected files and no secrets | Prevents credential leakage to the remote |
| `find` only issues read requests | Proves recovery cannot double-submit |
| `validate_test_command` accepts the test command | Ensures it passes the whitelist |
| HTTP 429 raises `RateLimited` (models) | Required by the router's fallback logic |
| `content_violation` on the new file returns `[]` | Confirms no personal paths were committed |

See `tests/unit/test_computers.py` and `tests/unit/test_models.py` for worked examples.

---

## Security invariants (always, for every adapter)

1. **Secrets come from `security.secret(ENV_VAR_NAME)` only.** Never hardcode or log them.
2. **`find()` is read-only.** No side effects. No network writes.
3. **`pack_repo()` is the only snapshot function.** Do not replace it.
4. **`job_script()` produces the run script.** Do not write your own.
5. **`require_provider_key()` validates the provider key.** Call it first in both methods.
6. **Error messages pass through `security.redact()`.** Never echo key material.
7. **`byok_local_only=True`** if the provider's terms prohibit aggregator/gateway use.
