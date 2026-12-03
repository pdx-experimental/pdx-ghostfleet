"""Small provider protocols. Each provider is one adapter file plus one registry entry."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class ComputerJob:
    """What a computer is asked to do. Mirrors the dispatch tool's input schema."""

    repo: str
    base_ref: str
    patch_sha256: str
    test_command: str

    def as_arguments(self) -> dict[str, str]:
        return {"repo": self.repo, "base_ref": self.base_ref, "patch_sha256": self.patch_sha256,
                "test_command": self.test_command}


@dataclass(frozen=True)
class ComputerResult:
    """What a computer reports. Advisory only: the verifier re-runs the tests itself."""

    exit_code: int
    output_tail: str

    def as_dict(self) -> dict[str, object]:
        return {"exit_code": self.exit_code, "output_tail": self.output_tail}


@runtime_checkable
class ComputerProvider(Protocol):
    provider_id: str

    def submit(self, job: ComputerJob, patch: bytes, provider_key: str) -> None:
        """Start the job remotely, tagged with `provider_key`. Called at most once per operation by the Engine.

        Raising leaves the outcome unknown; it never proves the job did not run.
        """

    def find(self, provider_key: str) -> ComputerResult | None:
        """Read-only lookup by the key given to `submit`. None while the job is unknown or still running."""


@runtime_checkable
class ModelProvider(Protocol):
    provider_id: str

    def complete(self, system: str, prompt: str, *, max_tokens: int = 2048) -> str:
        """Return the model's text. Raise `RateLimited` on HTTP 429."""


class RateLimited(Exception):
    def __init__(self, provider_id: str, retry_after_seconds: float | None) -> None:
        super().__init__(f"{provider_id} rate limited; retry after {retry_after_seconds}s")
        self.provider_id = provider_id
        self.retry_after_seconds = retry_after_seconds


class ProviderError(Exception):
    """A provider call failed for a reason other than rate limiting. Messages must not contain secrets."""
