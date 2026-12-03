"""Cloudflare Workers AI through its OpenAI-compatible endpoint.

The free allowance is measured in neurons. The endpoint reports exact neurons per call in
`usage.neurons`, so the quota ledger records real consumption rather than an estimate.
"""

from __future__ import annotations

import math

import httpx

from ghostfleet.providers.base import ProviderError
from ghostfleet.providers.models.openai_compat import Completion, OpenAICompatibleModel
from ghostfleet.security import secret

DEFAULT_MODEL = "@cf/qwen/qwen2.5-coder-32b-instruct"
DAILY_FREE_NEURONS = 10_000


class CloudflareWorkersAI(OpenAICompatibleModel):
    provider_id = "cloudflare.workers-ai"

    def __init__(self, model: str = DEFAULT_MODEL, *, transport: httpx.BaseTransport | None = None,
                 account_id: str | None = None, api_token: str | None = None) -> None:
        account = account_id or secret("CLOUDFLARE_ACCOUNT_ID")
        token = api_token or secret("CLOUDFLARE_API_TOKEN")
        if not account or not token:
            raise ProviderError("CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN must be set")
        super().__init__(base_url=f"https://api.cloudflare.com/client/v4/accounts/{account}/ai/v1",
                         api_key=token, model=model, transport=transport)

    @staticmethod
    def neurons(completion: Completion) -> int:
        """Whole neurons to charge, rounded up so the ledger never under-counts."""
        value = completion.usage.get("neurons")
        if value is None:
            raise ProviderError("cloudflare.workers-ai did not report neuron usage")
        return max(1, math.ceil(float(value)))
