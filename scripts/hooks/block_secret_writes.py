"""PreToolUse hook: block agent writes that target secret files or contain key-like strings.

Reads the hook JSON from stdin. Exit 2 blocks the tool call and forwards stderr.
"""
from __future__ import annotations

import json
import re
import sys

SECRET_PATH = re.compile(r"(^|[\\/])(\.env(\..*)?|.*\.pem|.*\.key|id_rsa.*)$", re.IGNORECASE)
SECRET_VALUE = re.compile(r"(nvapi-[A-Za-z0-9_\-]{20,}|sk-[A-Za-z0-9]{20,}|hf_[A-Za-z0-9]{20,})")


def _walk(value):
    if isinstance(value, dict):
        for k, v in value.items():
            yield k, v
            yield from _walk(v)
    elif isinstance(value, list):
        for v in value:
            yield from _walk(v)


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return 0  # Never block on malformed hook input.
    tool_input = payload.get("tool_input") or payload.get("toolInput") or {}
    for key, value in _walk(tool_input):
        if not isinstance(value, str):
            continue
        if key in {"path", "file_path", "targetFile"} and SECRET_PATH.search(value):
            print(f"Blocked: writing to a secret file path ({value}).", file=sys.stderr)
            return 2
        if SECRET_VALUE.search(value):
            print("Blocked: content looks like an API key. Use environment variables.", file=sys.stderr)
            return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
