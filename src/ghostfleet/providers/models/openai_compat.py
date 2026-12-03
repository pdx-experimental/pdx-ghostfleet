"""Shared client for OpenAI-compatible chat completion endpoints (NVIDIA Build, Cloudflare Workers AI)."""

from __future__ import annotations

import email.utils
import time
from dataclasses import dataclass
from typing import Any

import httpx

from ghostfleet.providers.base import ProviderError, RateLimited
from ghostfleet.security import redact


@dataclass(frozen=True)
class Completion:
    text: str
    model: str
    usage: dict[str, Any]
    elapsed_seconds: float


def parse_retry_after(value: str | None, now: float | None = None) -> float | None:
    """Retry-After is either delta-seconds or an HTTP date."""
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        when = email.utils.parsedate_to_datetime(value).timestamp()
    except (TypeError, ValueError):
        return None
    return max(0.0, when - (time.time() if now is None else now))


class OpenAICompatibleModel:
    provider_id = "openai-compatible"

    def __init__(self, *, base_url: str, api_key: str, model: str, timeout_seconds: float = 90,
                 transport: httpx.BaseTransport | None = None) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self._client = httpx.Client(timeout=timeout_seconds, transport=transport,
                                    headers={"Authorization": f"Bearer {api_key}"})

    def close(self) -> None:
        self._client.close()

    def chat(self, system: str, prompt: str, *, max_tokens: int = 2048) -> Completion:
        started = time.time()
        body = {"model": self.model, "temperature": 0, "max_tokens": max_tokens,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]}
        try:
            response = self._client.post(f"{self.base_url}/chat/completions", json=body)
        except httpx.HTTPError as exc:
            raise ProviderError(redact(f"{self.provider_id}: {type(exc).__name__}")) from None
        if response.status_code == 429:
            raise RateLimited(self.provider_id, parse_retry_after(response.headers.get("retry-after")))
        if response.status_code != 200:
            raise ProviderError(redact(f"{self.provider_id}: HTTP {response.status_code}: {response.text[:200]}"))
        try:
            data = response.json()
            text = data["choices"][0]["message"].get("content")
        except (ValueError, KeyError, IndexError, TypeError):
            raise ProviderError(f"{self.provider_id}: unexpected response shape") from None
        if not text or not text.strip():
            # Reasoning models can spend the whole budget thinking and return no content.
            raise ProviderError(f"{self.provider_id}: empty completion from {self.model}")
        return Completion(text=text, model=data.get("model", self.model), usage=data.get("usage") or {},
                          elapsed_seconds=time.time() - started)

    def complete(self, system: str, prompt: str, *, max_tokens: int = 2048) -> str:
        return self.chat(system, prompt, max_tokens=max_tokens).text
