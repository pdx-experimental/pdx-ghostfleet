from __future__ import annotations

import httpx
import pytest

from ghostfleet.providers.base import ProviderError, RateLimited
from ghostfleet.providers.models import CloudflareWorkersAI, NvidiaBuild
from ghostfleet.providers.models.openai_compat import parse_retry_after

FAKE_KEY = "test-key-0123456789"


def transport(status=200, body=None, headers=None):
    def handler(request: httpx.Request) -> httpx.Response:
        transport.seen.append(request)
        return httpx.Response(status, json=body, headers=headers or {})

    transport.seen = []
    return httpx.MockTransport(handler)


def ok(text="ready", usage=None):
    return {"model": "m", "choices": [{"message": {"content": text}}], "usage": usage or {}}


def test_nvidia_sends_bearer_and_returns_text():
    t = transport(body=ok("hello"))
    model = NvidiaBuild(api_key=FAKE_KEY, transport=t)
    assert model.complete("sys", "hi") == "hello"
    request = transport.seen[0]
    assert request.headers["authorization"] == f"Bearer {FAKE_KEY}"
    assert request.url.path.endswith("/chat/completions")


def test_rate_limit_raises_with_retry_after():
    model = NvidiaBuild(api_key=FAKE_KEY, transport=transport(429, {"error": "slow down"}, {"retry-after": "7"}))
    with pytest.raises(RateLimited) as info:
        model.complete("sys", "hi")
    assert info.value.retry_after_seconds == 7.0


def test_empty_reasoning_output_is_an_error():
    model = NvidiaBuild(api_key=FAKE_KEY, transport=transport(body=ok(None)))
    with pytest.raises(ProviderError, match="empty completion"):
        model.complete("sys", "hi")


def test_errors_never_echo_the_key(monkeypatch):
    monkeypatch.setenv("NVIDIA_API_KEY", FAKE_KEY)
    model = NvidiaBuild(transport=transport(401, {"error": f"bad key {FAKE_KEY}"}))
    with pytest.raises(ProviderError) as info:
        model.complete("sys", "hi")
    assert FAKE_KEY not in str(info.value)


def test_missing_key_fails_loudly(monkeypatch):
    monkeypatch.delenv("NVIDIA_API_KEY", raising=False)
    with pytest.raises(ProviderError, match="NVIDIA_API_KEY"):
        NvidiaBuild()


def test_cloudflare_reports_neurons_rounded_up():
    model = CloudflareWorkersAI(account_id="acct", api_token=FAKE_KEY,
                                transport=transport(body=ok("x", {"neurons": 2.34})))
    completion = model.chat("sys", "hi")
    assert CloudflareWorkersAI.neurons(completion) == 3
    assert "/accounts/acct/ai/v1/chat/completions" in str(transport.seen[0].url)


def test_cloudflare_without_neuron_usage_is_an_error():
    model = CloudflareWorkersAI(account_id="acct", api_token=FAKE_KEY, transport=transport(body=ok("x")))
    with pytest.raises(ProviderError, match="neuron"):
        CloudflareWorkersAI.neurons(model.chat("sys", "hi"))


def test_retry_after_http_date():
    assert parse_retry_after("Wed, 21 Oct 2015 07:28:00 GMT", now=1445412470.0) == 10.0
    assert parse_retry_after("garbage") is None
