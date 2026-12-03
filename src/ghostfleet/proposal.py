"""Ask a model for a patch, and extract a unified diff from its answer.

Model output is data. It is parsed, never executed, and the result must still pass approval,
the independent verifier and the Kernel.
"""

from __future__ import annotations

import re
from pathlib import Path

from ghostfleet.providers.computers.packing import _SKIP_DIRS, _SKIP_FILE

MAX_FILE_CHARS = 12_000
MAX_CONTEXT_CHARS = 40_000
SYSTEM = (
    "You fix bugs in source code. Reply with one unified diff only, with a/ and b/ path prefixes, "
    "relative to the repository root. Never modify test files. No explanation."
)
_FENCE = re.compile(r"```(?:diff|patch)?\s*\n(.*?)```", re.DOTALL)


class ProposalError(ValueError):
    pass


def build_prompt(repo_root: Path, objective: str, failing_output: str) -> str:
    parts = [f"Objective: {objective}", "", "Failing test output:", failing_output[-6000:], "", "Repository files:"]
    used = sum(len(p) for p in parts)
    for path in sorted(repo_root.rglob("*.py")):
        rel = path.relative_to(repo_root).as_posix()
        if any(part in _SKIP_DIRS or part.startswith(".") or part == "__pycache__"
               for part in path.relative_to(repo_root).parts):
            continue
        if _SKIP_FILE.search(path.name):
            continue  # same filter as pack_repo: never read credential files into the prompt
        text = path.read_text(encoding="utf-8", errors="replace")[:MAX_FILE_CHARS]
        block = f"\n--- FILE {rel} ---\n{text}"
        if used + len(block) > MAX_CONTEXT_CHARS:
            break
        parts.append(block)
        used += len(block)
    return "\n".join(parts)


def extract_diff(answer: str) -> str:
    fenced = _FENCE.findall(answer)
    candidate = fenced[0] if fenced else answer
    lines = candidate.strip("\n").splitlines()
    start = next((i for i, line in enumerate(lines) if line.startswith(("--- ", "diff --git "))), None)
    if start is None:
        raise ProposalError("the model answer contains no unified diff")
    diff = "\n".join(lines[start:]) + "\n"
    if "+++ " not in diff or "@@" not in diff:
        raise ProposalError("the model answer is not a complete unified diff")
    return diff
