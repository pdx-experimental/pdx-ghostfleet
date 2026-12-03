"""Human approval of one concrete operation (this patch, on this computer).

The Engine requires an authorization record before the computer step can run. These classes
decide who supplies the approving human's identity. None of them can approve on a model's behalf.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class ApprovalRequest:
    work_order_id: str
    computer_id: str
    patch: str
    test_command: str
    summary: str


class Approver(Protocol):
    def request(self, item: ApprovalRequest) -> str | None:
        """Return the approver's id, or None if the request was rejected."""


class TerminalApprover:
    """Asks the person at the terminal. Used when pdx-local-ai is not installed."""

    def __init__(self, approver_id: str = "terminal.operator", input_fn=input, print_fn=print) -> None:
        self.approver_id = approver_id
        self._input = input_fn
        self._print = print_fn

    def request(self, item: ApprovalRequest) -> str | None:
        self._print(f"\nApproval needed for {item.work_order_id}: run this patch on {item.computer_id}")
        self._print(f"Test command: {item.test_command}\n{item.patch}")
        answer = self._input("Approve? Type 'approve' to continue: ").strip().lower()
        return self.approver_id if answer == "approve" else None


class PreApproved:
    """Offline demo and tests only. The run is labelled `pre-approved` everywhere it is shown."""

    label = "pre-approved"

    def __init__(self, approver_id: str = "pre-approved.demo") -> None:
        self.approver_id = approver_id

    def request(self, item: ApprovalRequest) -> str | None:
        return self.approver_id
