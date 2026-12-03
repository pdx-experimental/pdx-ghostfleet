"""ghostfleet command line.

  ghostfleet run --offline                 keyless demo: mock model and computer, real Engine and Kernel
  ghostfleet run --approver terminal       live providers from environment keys; you approve in the terminal
  ghostfleet events wo-demo-0001           show the event log of a Work Order
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

from ghostfleet.approval import Approver, PreApproved, TerminalApprover
from ghostfleet.bridges.pdx_local import PdxLocalApprover, PdxLocalConfig
from ghostfleet.commands import validate_test_command
from ghostfleet.demo import DEMO_TEST_COMMAND, demo_order
from ghostfleet.events import EventLog
from ghostfleet.orchestrator import Fleet, Outcome
from ghostfleet.providers.computers.faults import CrashAfterSubmit
from ghostfleet.providers.models.cloudflare import DAILY_FREE_NEURONS
from ghostfleet.routing import Ledger
from ghostfleet.setup import Providers, live_providers, offline_providers

DEFAULT_WORK_DIR = Path(".ghostfleet")


def sync_quotas(providers: Providers, ledger: Ledger) -> list[str]:
    lines = []
    today = dt.datetime.now(dt.UTC).date().isoformat()
    if "cloudflare.workers-ai" in providers.models:
        marker = f"cloudflare-daily-{today}"
        if not ledger.has_event(marker):  # the free allowance resets daily (UTC)
            ledger.sync_balance("cloudflare.workers-ai", "neurons", DAILY_FREE_NEURONS, marker)
        left = ledger.remaining("cloudflare.workers-ai")
        lines.append(f"cloudflare.workers-ai: {left} neurons tracked for {today} (UTC)")
    box = providers.computers.get("simular.box")
    if box is not None:
        credits = box.credits()
        ledger.sync_balance("simular.box", "credits", credits, f"simular-sync-{dt.datetime.now(dt.UTC).isoformat()}")
        lines.append(f"simular.box: {credits} credits left (from billing)")
    return lines


def make_approver(kind: str, work_dir: Path, timeout_seconds: float = 900) -> Approver:
    if kind == "pre-approved":
        return PreApproved()
    if kind == "terminal":
        return TerminalApprover()
    path = work_dir / "pdx-local.json"
    if not path.exists():
        raise SystemExit(f"{path} not found. Run scripts/setup_pdx_local.ps1 first, or use --approver terminal.")
    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    return PdxLocalApprover(PdxLocalConfig(**{k: Path(v) if k in {"exe", "catalog", "profile_dir", "evidence_dir"}
                                              else v for k, v in raw.items()}),
                            timeout_seconds=timeout_seconds)


def _fleet(args: argparse.Namespace, *, crash: bool = False) -> tuple[Fleet, Providers, Approver]:
    work_dir = Path(args.work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    providers = offline_providers(work_dir) if args.offline else live_providers()
    if crash:
        providers.computers = {pid: CrashAfterSubmit(c) for pid, c in providers.computers.items()}
    approver = make_approver(args.approver or ("pre-approved" if args.offline else "pdx-local"), work_dir,
                             timeout_seconds=args.approval_timeout)
    print(f"Providers: {', '.join(providers.describe()) or 'none'}")
    ledger = Ledger(work_dir / "ledger.sqlite3")
    for line in sync_quotas(providers, ledger):
        print("Quota:", line)
    fleet = Fleet(work_dir=work_dir, registry=providers.registry, models=providers.models,
                  computers=providers.computers, approver=approver,
                  test_command=validate_test_command(DEMO_TEST_COMMAND),
                  poll_seconds=0 if providers.offline else 5, ledger=ledger)
    return fleet, providers, approver


def _report(args: argparse.Namespace, order_id: str, outcome: Outcome) -> int:
    for event in EventLog(Path(args.work_dir) / "events" / f"{order_id}.jsonl").read():
        print(f"  [{event['kind']:>10}] {event['message'][:160]}")
    print(f"\nRESULT: {'SUCCEEDED' if outcome.succeeded else 'NOT SUCCEEDED'} "
          f"(stage={outcome.stage}, kernel={outcome.kernel_status}, engine={outcome.engine_state}, "
          f"model={outcome.model_id}, computer={outcome.computer_id})")
    return 0 if outcome.succeeded else 1


def _order(fleet_providers: Providers, order_id: str):
    destinations = tuple(spec.provider_id for spec in fleet_providers.registry if spec.leaves_machine)
    return demo_order(order_id, destinations=destinations)


def cmd_run(args: argparse.Namespace) -> int:
    fleet, providers, approver = _fleet(args, crash=args.crash_after_submit)
    order = _order(providers, args.id)
    try:
        outcome = fleet.run(order)
    finally:
        fleet.close()
        if isinstance(approver, PdxLocalApprover):
            approver.release("GhostFleet run finished; verdict recorded in the PDX Engine receipt")
    return _report(args, order.work_order_id, outcome)


def cmd_resume(args: argparse.Namespace) -> int:
    args.approver, args.approval_timeout = "pre-approved", 0  # approval was already recorded in the Engine
    fleet, providers, _ = _fleet(args)
    order = _order(providers, args.id)
    try:
        outcome = fleet.resume(order)
    finally:
        fleet.close()
    return _report(args, order.work_order_id, outcome)

def cmd_dashboard(args: argparse.Namespace) -> int:
    from ghostfleet.dashboard.server import serve

    serve(Path(args.work_dir), args.port)
    return 0


def cmd_events(args: argparse.Namespace) -> int:
    for event in EventLog(Path(args.work_dir) / "events" / f"{args.id}.jsonl").read():
        print(f"{event['at']:.0f} [{event['kind']}] {event['message']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ghostfleet")
    parser.add_argument("--work-dir", default=str(DEFAULT_WORK_DIR))
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="run the demo Work Order")
    run.add_argument("--id", default="wo-demo-0001")
    run.add_argument("--offline", action="store_true", help="mock model and computer; no keys needed")
    run.add_argument("--approver", choices=["pdx-local", "terminal", "pre-approved"], default=None,
                     help="default: pre-approved with --offline, otherwise pdx-local")
    run.add_argument("--approval-timeout", type=float, default=900, help="seconds to wait for a human")
    run.add_argument("--crash-after-submit", action="store_true",
                     help="recovery demo: kill this process right after the computer accepts the job")
    run.set_defaults(func=cmd_run)
    resume = sub.add_parser("resume", help="continue a Work Order after a crash; never resubmits")
    resume.add_argument("--id", default="wo-demo-0001")
    resume.add_argument("--offline", action="store_true")
    resume.set_defaults(func=cmd_resume)
    dashboard = sub.add_parser("dashboard", help="read-only local dashboard on 127.0.0.1")
    dashboard.add_argument("--port", type=int, default=8765)
    dashboard.set_defaults(func=cmd_dashboard)
    events = sub.add_parser("events", help="print a Work Order's event log")
    events.add_argument("id")
    events.set_defaults(func=cmd_events)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
