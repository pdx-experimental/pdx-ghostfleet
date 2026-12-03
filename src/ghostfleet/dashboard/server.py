"""Read-only local dashboard. Binds to 127.0.0.1 only and never writes anything.

  python -m ghostfleet.cli.main dashboard --work-dir .ghostfleet --port 8765
"""

from __future__ import annotations

import json
import re
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from pdx_artifact_engine.runtime_workflows import RuntimeWorkflowError, RuntimeWorkflowService, RuntimeWorkflowStore

from ghostfleet.dashboard.page import PAGE
from ghostfleet.events import EventLog
from ghostfleet.routing import Ledger

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{2,127}$")
POOLS = {
    "route": "policy", "work_order": "policy", "baseline": "verifier", "proposal": "model", "fallback": "model",
    "quota": "model", "review": "model", "approval": "human", "apply": "computer", "reconcile": "computer",
    "recovery": "computer", "verify": "verifier", "kernel": "verifier", "engine": "engine", "result": "engine",
}
QUOTA_PROVIDERS = {"cloudflare.workers-ai": "neurons", "simular.box": "credits"}


class DashboardData:
    def __init__(self, work_dir: Path) -> None:
        self.work_dir = Path(work_dir)

    def work_orders(self) -> list[dict[str, Any]]:
        folder = self.work_dir / "events"
        items = []
        for path in sorted(folder.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True):
            events = EventLog(path).read()
            result = next((e for e in reversed(events) if e["kind"] == "result"), None)
            items.append({"id": path.stem, "started": events[0]["at"] if events else None,
                          "result": result["message"] if result else "running",
                          "succeeded": bool(result and result["message"] == "Work Order succeeded")})
        return items

    def work_order(self, work_order_id: str) -> dict[str, Any]:
        events = EventLog(self.work_dir / "events" / f"{work_order_id}.jsonl").read()
        for event in events:
            event["pool"] = POOLS.get(event["kind"], "policy")
        return {"id": work_order_id, "events": events, "engine": self._engine(work_order_id)}

    def quota(self) -> dict[str, Any]:
        path = self.work_dir / "ledger.sqlite3"
        if not path.exists():
            return {}
        ledger = Ledger(path)
        try:
            return {pid: {"unit": unit, "remaining": ledger.remaining(pid)} for pid, unit in QUOTA_PROVIDERS.items()
                    if ledger.remaining(pid) is not None}
        finally:
            ledger.close()

    def _engine(self, work_order_id: str) -> dict[str, Any]:
        """Authoritative state, read straight from the PDX Engine's own records."""
        engine_dir = self.work_dir / "engine"
        key = engine_dir / "workflow-hmac.key"
        if not key.exists():
            return {"available": False}
        store = RuntimeWorkflowStore(engine_dir / "engine.sqlite3")
        try:
            service = RuntimeWorkflowService(store, key.read_bytes())
            wf = f"wf-{work_order_id}"
            try:
                state = service.get_state(wf)
            except RuntimeWorkflowError:
                return {"available": False}
            receipt = None
            try:
                full = service.get_receipt(wf)
                receipt = {"receipt_id": full["receipt_id"], "status": full["status"],
                           "steps": [{"step": s.get("workflow_step_id"), "kind": s.get("step_kind"),
                                      "status": s.get("status")} for s in full.get("step_receipts", [])]}
            except RuntimeWorkflowError:
                pass
            return {"available": True, "state": state["state"], "plan_digest": state["plan_digest"],
                    "counters": state["counters"], "receipt": receipt}
        finally:
            store.close()


def make_handler(data: DashboardData) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - http.server API
            path = self.path.split("?", 1)[0]
            if path == "/":
                return self._send(HTTPStatus.OK, PAGE.encode("utf-8"), "text/html; charset=utf-8")
            if path == "/api/work-orders":
                return self._json(data.work_orders())
            if path == "/api/quota":
                return self._json(data.quota())
            if path.startswith("/api/work-orders/"):
                work_order_id = path.rsplit("/", 1)[-1]
                if not _ID.fullmatch(work_order_id):
                    return self._send(HTTPStatus.BAD_REQUEST, b"bad id", "text/plain")
                return self._json(data.work_order(work_order_id))
            return self._send(HTTPStatus.NOT_FOUND, b"not found", "text/plain")

        def _json(self, value: Any) -> None:
            self._send(HTTPStatus.OK, json.dumps(value, ensure_ascii=False).encode("utf-8"), "application/json")

        def _send(self, status: HTTPStatus, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                                                        "script-src 'self' 'unsafe-inline'")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: Any) -> None:
            return

    return Handler


def serve(work_dir: Path, port: int = 8765) -> None:
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(DashboardData(work_dir)))
    print(f"GhostFleet dashboard (read-only): http://127.0.0.1:{port}")
    server.serve_forever()
