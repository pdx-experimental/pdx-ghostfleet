"""NVIDIA Build (integrate.api.nvidia.com). Free developer access, limited by per-model rate limits.

Default model chosen on 2026-11-24 by measurement: poolside/laguna-xs-2.1 answered a small coding
prompt correctly in about 2 seconds; several larger models timed out or returned empty content.
"""

from __future__ import annotations

import httpx

from ghostfleet.providers.base import ProviderError
from ghostfleet.providers.models.openai_compat import OpenAICompatibleModel
from ghostfleet.security import secret

BASE_URL = "https://integrate.api.nvidia.com/v1"
DEFAULT_MODEL = "poolside/laguna-xs-2.1"


class NvidiaBuild(OpenAICompatibleModel):
    provider_id = "nvidia.build"

    def __init__(self, model: str = DEFAULT_MODEL, *, transport: httpx.BaseTransport | None = None,
                 api_key: str | None = None) -> None:
        key = api_key or secret("NVIDIA_API_KEY")
        if not key:
            raise ProviderError("NVIDIA_API_KEY is not set")
        super().__init__(base_url=BASE_URL, api_key=key, model=model, transport=transport)
