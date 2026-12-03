"""Drive the GhostFleet MCP server over real stdio, as Kiro and Codex would.

Kiro uses `mcpServers` JSON (the Streamable HTTP or stdio server registered in .kiro/settings/mcp.json).
Codex uses the same stdio server via its config.toml.

Both share the exact same 4 tools and the same offline server entry point; this test
verifies the common contract they both rely on.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from ghostfleet.demo import DEMO_REPO

ROOT = Path(__file__).resolve().parents[2]


async def session_flow(work_dir: Path) -> dict:
    # The server gets no provider keys: only what Python and git need to run.
    env = {"PYTHONPATH": str(ROOT / "src"), "PATH": os.environ.get("PATH", "")}
    env |= {k: os.environ[k] for k in ("SYSTEMROOT", "TEMP", "TMP", "USERPROFILE") if k in os.environ}
    args = ["-m", "ghostfleet.mcp_server.server", "--offline", "--work-dir", str(work_dir)]
    params = StdioServerParameters(command=sys.executable, args=args, env=env)
    async with stdio_client(params) as (read, write), ClientSession(read, write) as s:
        await s.initialize()
        tools = {t.name for t in (await s.list_tools()).tools}
        assert {"submit_work_order", "get_status", "list_providers", "get_quota"} <= tools
        assert not any("approve" in name for name in tools)
        submitted = json.loads((await s.call_tool("submit_work_order", {
            "objective": "Fix the discount bug", "repo_path": str(DEMO_REPO),
            "work_order_id": "wo-mcp-0001", "min_total_tests": 6})).content[0].text)
        assert submitted["accepted"], submitted
        for _ in range(60):
            status = json.loads((await s.call_tool("get_status", {"work_order_id": "wo-mcp-0001"})).content[0].text)
            if status["succeeded"] is not None:
                return status
            await asyncio.sleep(0.5)
        raise AssertionError("work order did not finish")


def test_agent_can_submit_and_watch_but_success_comes_from_the_kernel(tmp_path):
    """8.3 — The same MCP server is used by Kiro (via .kiro/settings/mcp.json) and
    Codex (via config.toml).  Both call the same 4 tools over the same stdio transport.
    This test drives the server exactly as Kiro or Codex would: no test-specific stubs."""
    status = asyncio.run(session_flow(tmp_path / "gf"))
    assert status["succeeded"] is True
    assert status["kernel_verdict"] == "pass" and status["engine_state"] == "completed"


def test_codex_config_format_produces_same_tools(tmp_path):
    """Verify that the server entry point referenced in examples/kiro-mcp.json (and the
    equivalent Codex config.toml entry) exposes the expected tool set.

    Codex config.toml equivalent:
        [mcp_servers.ghostfleet]
        command = "<python>"
        args = ["-m", "ghostfleet.mcp_server.server", "--offline", ...]
        env = { PYTHONPATH = "<repo>/src" }

    This test drives that exact argv/env combination and asserts that:
    - exactly 4 tools are listed (submit, status, providers, quota)
    - no approval or admin tool is exposed (agents must not be able to approve)
    - list_providers returns both mock providers in offline mode
    """
    env = {"PYTHONPATH": str(ROOT / "src"), "PATH": os.environ.get("PATH", "")}
    env |= {k: os.environ[k] for k in ("SYSTEMROOT", "TEMP", "TMP", "USERPROFILE") if k in os.environ}

    async def codex_flow() -> dict:
        # Exact argv a Codex config.toml entry would produce:
        args = ["-m", "ghostfleet.mcp_server.server", "--offline",
                "--work-dir", str(tmp_path / "codex-gf")]
        params = StdioServerParameters(command=sys.executable, args=args, env=env)
        async with stdio_client(params) as (read, write), ClientSession(read, write) as s:
            await s.initialize()
            tools_response = await s.list_tools()
            tool_names = {t.name for t in tools_response.tools}
            assert tool_names == {"submit_work_order", "get_status", "list_providers", "get_quota"}, (
                f"unexpected tools: {tool_names}"
            )
            assert not any("approve" in n or "admin" in n for n in tool_names)
            providers = json.loads(
                (await s.call_tool("list_providers", {})).content[0].text
            )
            assert providers["mode"] == "offline"
            provider_ids = {p["id"] for p in providers["providers"]}
            assert "mock.model" in provider_ids
            assert "mock.computer" in provider_ids
            return {"tools": sorted(tool_names), "providers": sorted(provider_ids)}

    result = asyncio.run(codex_flow())
    assert len(result["tools"]) == 4
    assert len(result["providers"]) == 2
