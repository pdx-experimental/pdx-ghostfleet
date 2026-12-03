"""Fault injection for the recovery demo.

`CrashAfterSubmit` lets the real computer accept the job, then kills the controller process before
the Engine can record any response. That is the worst case for duplicate side effects.
"""

from __future__ import annotations

import os
import sys

from ghostfleet.providers.base import ComputerJob, ComputerProvider, ComputerResult

CRASH_EXIT_CODE = 75


class CrashAfterSubmit:
    def __init__(self, inner: ComputerProvider) -> None:
        self.inner = inner
        self.provider_id = inner.provider_id

    def submit(self, job: ComputerJob, patch: bytes, provider_key: str) -> None:
        self.inner.submit(job, patch, provider_key)
        print(f"\n*** injected fault: controller killed right after {self.provider_id} accepted the job ***",
              file=sys.stderr, flush=True)
        os._exit(CRASH_EXIT_CODE)

    def find(self, provider_key: str) -> ComputerResult | None:
        return self.inner.find(provider_key)
