"""Append-only, redacted event log per Work Order (JSON lines). Read by the CLI and the dashboard.

This is a narrative for people. Authoritative state is in the Engine; the dashboard shows both.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from ghostfleet.security import redact


class EventLog:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def emit(self, kind: str, message: str, **detail: Any) -> dict[str, Any]:
        event = {"at": round(time.time(), 3), "kind": kind, "message": redact(message),
                 "detail": json.loads(redact(json.dumps(detail, default=str)))}
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(event, ensure_ascii=False) + "\n")
        return event

    def read(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        return [json.loads(line) for line in self.path.read_text(encoding="utf-8").splitlines() if line.strip()]
