"""Simular Box computer: a cloud Linux desktop reached through its remote MCP server.

Uses only the `box_ensure`, `write_file` and `shell` tools. Computer-use and browser tools are
never called, because they spend credits on Simular's own model calls.

Each job lives in /workspace/ghostfleet/<provider_key>. `submit` writes the files and starts the
script in the background; `find` only reads files, so recovery can never start a second run.
"""

from __future__ import annotations

import asyncio
import base64
import os
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from ghostfleet.providers.base import ComputerJob, ComputerResult, ProviderError
from ghostfleet.providers.computers.packing import job_script, pack_repo, require_provider_key

MCP_URL = "https://mcp.box.simular.ai/mcp"
JOBS_ROOT = "/workspace/ghostfleet"
PENDING = "__GHOSTFLEET_PENDING__"

CallTool = Callable[[str, dict[str, Any]], Awaitable[str]]


class SimularBoxComputer:
    provider_id = "simular.box"

    def __init__(self, repo_root: str | Path, *, call_tool: CallTool | None = None,
                 key_env: str = "SIMULAR_BOX_KEY") -> None:
        self.repo_root = Path(repo_root)
        self._call_tool = call_tool
        self._key_env = key_env

    # ---- ComputerProvider ----------------------------------------------------------------------
    def submit(self, job: ComputerJob, patch: bytes, provider_key: str) -> None:
        key = require_provider_key(provider_key)
        job_dir = f"{JOBS_ROOT}/{key}"
        snapshot = base64.b64encode(pack_repo(self.repo_root / job.repo)).decode("ascii")
        script = job_script(job_dir, job.test_command)

        async def run(call: CallTool) -> None:
            await call("box_ensure", {"wait": True})
            await call("write_file", {"path": f"{job_dir}/repo.tgz.b64", "content": snapshot})
            await call("write_file", {"path": f"{job_dir}/patch.diff", "content": patch.decode("utf-8")})
            await call("write_file", {"path": f"{job_dir}/run.sh", "content": script})
            # Finish the launcher in the foreground after it has detached the runner.
            # A plain nohup/background chain can be killed with the MCP shell session.
            await call("shell", {"command": f"cd {job_dir} && base64 -d repo.tgz.b64 > repo.tgz && "
                                            "setsid -f nohup bash run.sh > runner.log 2>&1 < /dev/null && echo started",
                                 "timeout_s": 60})

        self._run(run)

    def find(self, provider_key: str) -> ComputerResult | None:
        key = require_provider_key(provider_key)
        job_dir = f"{JOBS_ROOT}/{key}"
        command = (f"if [ -f {job_dir}/exit_code ]; then cat {job_dir}/exit_code; echo '---'; "
                   f"tail -c 4000 {job_dir}/output.txt; else echo {PENDING}; fi")

        async def run(call: CallTool) -> str:
            return await call("shell", {"command": command, "timeout_s": 30})

        text = self._run(run)
        if PENDING in text or "---" not in text:
            return None
        head, _, tail = text.partition("---")
        try:
            exit_code = int(head.strip().splitlines()[-1])
        except (ValueError, IndexError) as exc:
            raise ProviderError("simular.box returned an unreadable exit code") from exc
        return ComputerResult(exit_code=exit_code, output_tail=_strip_status(tail)[-4000:])

    def credits(self) -> int:
        """Credits left in the box wallet, from the `billing` tool. Read-only."""
        import json

        async def run(call: CallTool) -> str:
            return await call("billing", {})

        try:
            return int(json.loads(self._run(run))["balance_credits"])
        except (ValueError, KeyError, TypeError) as exc:
            raise ProviderError("simular.box billing returned an unexpected shape") from exc

    # ---- transport --------------------------------------------------------------------------------
    def _run(self, body: Callable[[CallTool], Awaitable[Any]]) -> Any:
        if self._call_tool is not None:
            return asyncio.run(body(self._call_tool))
        return asyncio.run(self._with_session(body))

    async def _with_session(self, body: Callable[[CallTool], Awaitable[Any]]) -> Any:
        from mcp import ClientSession
        from mcp.client.streamable_http import streamablehttp_client

        key = os.environ.get(self._key_env)
        if not key:
            raise ProviderError(f"{self._key_env} is not set")
        async with (
            streamablehttp_client(MCP_URL, headers={"Authorization": f"Bearer {key}"}) as (read, write, _),
            ClientSession(read, write) as session,
        ):
            await session.initialize()

            async def call(name: str, arguments: dict[str, Any]) -> str:
                result = await session.call_tool(name, arguments)
                text = "\n".join(getattr(part, "text", "") for part in result.content)
                if result.isError:
                    raise ProviderError(f"simular.box tool {name} failed: {text[:300]}")
                return text

            return await body(call)


def _strip_status(text: str) -> str:
    lines = [line for line in text.strip().splitlines() if not line.startswith("[exit status")]
    return "\n".join(lines)
