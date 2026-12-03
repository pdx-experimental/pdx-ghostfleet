# PDX GhostFleet

**Local agents. Remote models and computers. One verifiable workflow.**

GhostFleet connects AI agents running on your machine with remote model APIs and cloud computers.
Its local coordination layer routes Work Orders, tracks budgets and quotas, requests human approval,
and brings execution results back for independent verification and traceable evidence.

- **Local agent entry points**: one MCP server lets clients submit and watch Work Orders.
  Kiro CLI is demonstrated in the live workflow; setup instructions cover Kiro, Cursor and Codex.
  SDK tests cover Kiro, Codex and Antigravity configuration patterns; native client use is not
  established by those tests. A local agent client does not imply its model runs locally.
- **Development and review**: Kiro, Cursor, Codex and Antigravity participated in development or
  review. Antigravity's review participation is distinct from native MCP execution validation.
  Claude Code was not used or tested in this project.
- **Remote model pool**: NVIDIA Build and Cloudflare Workers AI adapters provide patch proposals
  and advisory reviews, using your own accounts and available quotas.
- **Remote computer pool**: Simular Box and InstaBox adapters apply the approved patch and run tests
  on cloud Linux computers.
- **Local control and verification**: pdx-local-ai handles human approval; GhostFleet independently
  re-runs tests, the ProDocuX Kernel judges measured evidence, and the PDX Artifact Engine records
  execution state, recovery and receipts.

The hackathon demo makes that collaboration concrete: **fix failing tests in a trusted synthetic
repository without changing the tests**. This is the implemented workflow, not a claim of arbitrary
task automation. In live mode, a person approves the patch before remote execution. If GhostFleet
crashes after the computer accepts the job, it recovers by querying that job rather than submitting
it again. A model's recommendation or a cloud worker's report alone cannot establish success.

```text
Local agent → GhostFleet MCP → remote model proposal → human approval
                         → cloud computer execution → local verification
                         → Kernel verdict + Engine receipt → result to agent
```

## How success is decided

| Who | What they may do |
| --- | --- |
| Model | Propose a patch; give an advisory review after the verdict |
| MCP agent client | Submit a Work Order; read its status |
| Human | Approve or reject the exact patch, in the pdx-local-ai Task Harness |
| Computer | Apply and run the patch once; its report is advisory |
| GhostFleet verifier | Re-run the tests in a key-free subprocess and measure the patch |
| ProDocuX Kernel | Return the verdict on the measurements |
| PDX Artifact Engine | Hold job state, leases, the single submit, recovery and the receipt |

A Work Order succeeds only when the Kernel verdict is `pass` **and** the Engine receipt is `completed`.
A patch that edits test files or protected paths, or doesn't apply, fails even if every test passes.

## Quick start (offline, no keys)

Verified on Windows 11 with Python 3.12 and git. Other operating systems have not been verified.

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install --require-hashes -r requirements.lock
.venv\Scripts\python.exe -m pip install --no-deps .
.venv\Scripts\python.exe -m ghostfleet.cli.main --work-dir .ghostfleet-offline run --offline
.venv\Scripts\python.exe -m ghostfleet.cli.main --work-dir .ghostfleet-offline dashboard
```

The first `pip install` fetches packages from the internet. After that, `run --offline` needs no
network access. It uses a mock model, a mock computer and a pre-approved stand-in for the human
(labelled `pre-approved` everywhere), while the real PDX Artifact Engine and ProDocuX Kernel run
the full workflow and verification logic locally.

Recovery demo (offline):

```powershell
.venv\Scripts\python.exe -m ghostfleet.cli.main --work-dir .ghostfleet-offline run --offline --id wo-crash-0001 --crash-after-submit
.venv\Scripts\python.exe -m ghostfleet.cli.main --work-dir .ghostfleet-offline resume --offline --id wo-crash-0001
```

The first command kills itself right after the computer accepts the job. The second finds the operation
`unknown`, confirms the result by query, and finishes without sending the job again.

## Live mode (Windows)

**Requires Windows** for pdx-local-ai (human approval). Provider keys are bring-your-own; free-tier
quotas and rate limits are managed by each provider and may change without notice.

1. Set keys as environment variables — never write them to files:
   `NVIDIA_API_KEY`, `CLOUDFLARE_ACCOUNT_ID`, `CLOUDFLARE_API_TOKEN`, `SIMULAR_BOX_KEY`, `INSTA_BOX_KEY`.
   Providers without keys are silently left out of routing.
2. Set up pdx-local-ai once, after reading its runtime terms:
   `powershell -File scripts\setup_pdx_local.ps1 -AcceptWindowsRuntimeTerms`
3. Run: `.venv\Scripts\python.exe -m ghostfleet.cli.main run`
4. GhostFleet prints a pdx-local-ai task id. Open `approval-<work_order_id>.md` in the
   configured `evidence_dir` to read the full diff (`task show` displays task metadata), then approve:
   ```
   .tools\runtime\app\pdx-local.exe task show <id> --profile-dir .tools\runtime\profile
   .tools\runtime\app\pdx-local.exe task approve <id> --profile-dir .tools\runtime\profile
   ```
   After GhostFleet submits its report, inspect the parent task's actual state. The host may
   verify it as `succeeded` or require operator review (`needs_review`); submission alone is not success.

## Use it from Kiro, Cursor or Codex

The MCP server exposes `submit_work_order`, `get_status`, `list_providers` and `get_quota`.
It has no approval tool. In live mode every Work Order waits for a human.

- Kiro: copy `examples/kiro-mcp.json` to `.kiro/settings/mcp.json`.
- Cursor: merge the following entry into the project's `.cursor/mcp.json` or your user's
  `~/.cursor/mcp.json`, preserving existing servers. Replace `<repo>` with the absolute checkout
  path (use forward slashes in JSON). Start with the offline demo:
  ```json
  {
    "mcpServers": {
      "ghostfleet-offline": {
        "type": "stdio",
        "command": "<repo>/.venv/Scripts/python.exe",
        "args": ["-m", "ghostfleet.mcp_server.server", "--offline", "--work-dir", "<repo>/.ghostfleet-offline"],
        "env": {"PYTHONPATH": "<repo>/src"}
      }
    }
  }
  ```
  For live operation, follow the Windows setup above, remove `--offline`, and use a separate
  work directory. Tool permission in Cursor does not replace human patch approval.
  Cursor configuration locations follow the [MCP documentation](https://cursor.com/docs/context/mcp).
  Earlier native Cursor testing covered the pdx-local-ai dependency; it is not evidence of a
  native Cursor-to-GhostFleet run. That full client path remains to be verified.
- Codex (`~/.codex/config.toml`):
  ```toml
  [mcp_servers.ghostfleet]
  command = "<repo>/.venv/Scripts/python.exe"
  args = ["-m", "ghostfleet.mcp_server.server", "--work-dir", "<repo>/.ghostfleet"]
  env = { PYTHONPATH = "<repo>/src" }
  ```
- Agent instructions: `skills/ghostfleet/SKILL.md`.

## Testing

```powershell
.venv\Scripts\python.exe -m pytest -q
.venv\Scripts\ruff.exe check src tests scripts examples
```

137 tests pass as of 2026-12-02 on Python 3.12 / Windows 11 (commit `9372cdf`).
Tests cover the full offline end-to-end flow including Engine, Kernel, MCP server contract (Codex
argv/env), crash-and-resume, security regression, verifier adversarial cases, router property tests
(Hypothesis), and the pdx-local-ai approval bridge.

## Security

The following are implemented and tested:

- API keys come from environment variables only. `security.redact()` replaces registered,
  currently configured secret values of at least eight characters in text passed to it.
  This is not a general detector for arbitrary secrets embedded in repository content.
- Repository snapshots sent to computers exclude dotfiles, `*.env` files, key files, VCS folders and
  common credential filenames (see `packing._SKIP_FILE`). The same filter applies to model prompts.
- No key or environment variable is forwarded to a computer worker.
- Content is sent to a remote model only when the Work Order's `data_classification` is `public` or
  `non_sensitive` and the provider is in `allowed_destinations`.
- The local verifier runs the test subprocess with an allowlisted environment (provider keys are
  omitted; `USERPROFILE` and `HOME` may remain). It is **not** an OS sandbox: the subprocess can still access the
  local filesystem and make network calls. The verifier is designed for independence of verdict, not
  for untrusted code containment. Use only operator-trusted repositories. Selecting a cloud
  `ComputerProvider` does not isolate the local baseline or verifier.
- Free quotas (Cloudflare neurons, Simular credits) are tracked separately from USD and never converted.
- The dashboard binds to `127.0.0.1` and is read-only.
- The export script (`scripts/export_public.py`) scans allowlisted files for real credential patterns
  and local machine paths before copying. It fails closed on read errors.

## Pre-existing components (public dependencies)

| Component | Version | Role |
| --- | --- | --- |
| [prodocux](https://github.com/prodocux/prodocux) (Kernel) | 0.3.0rc13 (PyPI) | Deterministic evidence verdict |
| [pdx-artifact-engine](https://github.com/prodocux/pdx-artifact-engine) | 0.3.0a13 (PyPI) | Workflow state, external operations, receipts |
| [pdx-local-ai](https://github.com/prodocux/pdx-local-ai) | v0.0.1 Windows release | Human approval through its Task Harness (MCP) |

`scripts/verify_pypi_provenance.py` checks that the installed Kernel and Engine are the exact public
PyPI files listed in `docs/lock/pypi-wheels.json`. All code under `src/ghostfleet` was written during
the Kiroween 2026 submission period (first commit 2026-11-24).

## Known limits

- One Work Order at a time; both Simular Box and InstaBox free accounts provide one machine each.
- The demo repository is synthetic (`examples/broken_repo`).
- `local.worker` and `amd.token-lab` are declared in the registry but have no adapter. Use
  `docs/ADDING_A_PROVIDER.md` to add one.
- The local verifier and baseline run on the same machine as GhostFleet (not sandboxed; see Security).
- Repository snapshot: `pack_repo` is called once for the computer and once for the verifier, in a
  single-operator demo window. Changes to the repository between those two calls could affect results.
- pdx-local-ai human approval uses the Windows distribution in this setup. Offline mode has been
  verified on Windows; other platforms remain unverified.
- The host determines the pdx-local-ai parent task's final state. Check for `succeeded` or
  `needs_review` rather than inferring success from report submission.

## License

Apache-2.0. See [LICENSE](LICENSE).
