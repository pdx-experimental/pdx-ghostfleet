from __future__ import annotations

import json
import threading
import urllib.request
from http.server import ThreadingHTTPServer

from ghostfleet.approval import PreApproved
from ghostfleet.dashboard.server import DashboardData, make_handler
from ghostfleet.demo import DEMO_TEST_COMMAND, demo_order, mock_fix_answer
from ghostfleet.orchestrator import Fleet
from ghostfleet.providers import mock_registry
from ghostfleet.providers.computers import MockComputer
from ghostfleet.providers.models import MockModel


def test_dashboard_shows_engine_state_and_kernel_verdict(tmp_path):
    work = tmp_path / "gf"
    fleet = Fleet(work_dir=work, registry=mock_registry(), models={"mock.model": MockModel(mock_fix_answer())},
                  computers={"mock.computer": MockComputer(tmp_path / "remote.sqlite3")}, approver=PreApproved(),
                  test_command=DEMO_TEST_COMMAND, poll_seconds=0)
    assert fleet.run(demo_order("wo-dash-0001")).succeeded
    fleet.close()

    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(DashboardData(work)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        orders = json.load(urllib.request.urlopen(f"{base}/api/work-orders"))
        assert orders[0]["id"] == "wo-dash-0001" and orders[0]["succeeded"]
        detail = json.load(urllib.request.urlopen(f"{base}/api/work-orders/wo-dash-0001"))
        assert detail["engine"]["state"] == "completed"
        assert detail["engine"]["receipt"]["status"] == "completed"
        assert any(e["kind"] == "kernel" and e["detail"]["status"] == "pass" for e in detail["events"])
        page = urllib.request.urlopen(base + "/").read().decode()
        assert "textContent" in page and "innerHTML" not in page
    finally:
        server.shutdown()


def test_dashboard_rejects_path_tricks(tmp_path):
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(DashboardData(tmp_path)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/api/work-orders/..%2F..%2Fsecret"
        try:
            urllib.request.urlopen(url)
            raise AssertionError("expected 400")
        except urllib.error.HTTPError as exc:
            assert exc.code == 400
    finally:
        server.shutdown()
