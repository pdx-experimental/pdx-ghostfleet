"""Offline model for tests and the keyless demo. It returns a fixed answer and says so."""

from __future__ import annotations

from ghostfleet.providers.models.openai_compat import Completion


class MockModel:
    provider_id = "mock.model"

    def __init__(self, answer: str, review_answer: str = "[mock] No risk noted. This opinion is advisory.") -> None:
        self.answer = answer
        self.review_answer = review_answer
        self.calls: list[tuple[str, str]] = []

    def chat(self, system: str, prompt: str, *, max_tokens: int = 2048) -> Completion:
        self.calls.append((system, prompt))
        text = self.review_answer if "review" in system.lower() else self.answer
        return Completion(text=text, model="mock", usage={}, elapsed_seconds=0.0)

    def complete(self, system: str, prompt: str, *, max_tokens: int = 2048) -> str:
        return self.chat(system, prompt, max_tokens=max_tokens).text
