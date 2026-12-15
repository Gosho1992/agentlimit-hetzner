"""P2 unit tests: provider-agnostic adapter, fail-closed errors, pricing."""
from __future__ import annotations

import httpx
import pytest

from backend.config import Settings
from backend.inference import pricing
from backend.inference.adapter import (
    ErrorKind,
    InferenceError,
    LLMAdapter,
)


def make_settings(**kw) -> Settings:
    # Pin every LLM field: _env_file=None disables .env but pydantic still reads
    # process env, so developer-set LLM_* vars must not leak into assertions.
    base = dict(
        llm_provider="openai",
        llm_base_url="",
        llm_model="",
        llm_api_key="test-key",
        llm_input_price_per_mtok=None,
        llm_output_price_per_mtok=None,
        llm_max_retries=2,
        llm_timeout_seconds=5,
        llm_health_timeout_seconds=2,
    )
    base.update(kw)
    return Settings(_env_file=None, **base)


def make_adapter(handler, **cfg) -> LLMAdapter:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return LLMAdapter(make_settings(**cfg), client=client, backoff_base=0.0)


def openai_body(content="hello", prompt=1000, completion=500, extra_usage=None):
    usage = {"prompt_tokens": prompt, "completion_tokens": completion}
    if extra_usage:
        usage.update(extra_usage)
    return {
        "choices": [{"message": {"role": "assistant", "content": content}}],
        "usage": usage,
    }


async def test_openai_success_url_auth_and_cost():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("Authorization")
        return httpx.Response(200, json=openai_body())

    adapter = make_adapter(handler, llm_provider="openai")
    result = await adapter.complete([{"role": "user", "content": "hi"}])
    assert seen["url"] == "https://api.openai.com/v1/chat/completions"
    assert seen["auth"] == "Bearer test-key"
    assert result.text == "hello"
    assert result.usage.total_tokens == 1500
    assert result.cost_usd == pytest.approx(0.00045)  # 1000*0.15 + 500*0.60 per Mtok


async def test_anthropic_success_system_extraction_and_cost():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["key"] = request.headers.get("x-api-key")
        seen["version"] = request.headers.get("anthropic-version")
        import json

        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "content": [{"type": "text", "text": "hi"}],
                "usage": {"input_tokens": 100, "output_tokens": 20},
            },
        )

    adapter = make_adapter(handler, llm_provider="anthropic")
    result = await adapter.complete(
        [
            {"role": "system", "content": "be brief"},
            {"role": "user", "content": "hello"},
        ]
    )
    assert seen["url"] == "https://api.anthropic.com/v1/messages"
    assert seen["key"] == "test-key"
    assert seen["version"] == "2023-06-01"
    assert seen["body"]["system"] == "be brief"
    assert all(m["role"] != "system" for m in seen["body"]["messages"])
    assert result.text == "hi"
    assert result.cost_usd == pytest.approx((100 * 3 + 20 * 15) / 1e6)


async def test_ollama_no_key_zero_cost():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers.get("Authorization")
        seen["url"] = str(request.url)
        return httpx.Response(200, json=openai_body(prompt=10, completion=10))

    adapter = make_adapter(handler, llm_provider="ollama", llm_api_key="")
    result = await adapter.complete([{"role": "user", "content": "hi"}])
    assert seen["auth"] is None
    assert seen["url"] == "http://localhost:11434/v1/chat/completions"
    assert result.cost_usd == 0.0


async def test_openrouter_prefers_reported_cost():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json=openai_body(prompt=10, completion=10, extra_usage={"cost": 0.0123})
        )

    adapter = make_adapter(handler, llm_provider="openrouter")
    result = await adapter.complete([{"role": "user", "content": "hi"}])
    assert result.cost_usd == pytest.approx(0.0123)


async def test_qwen_default_base_url():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["host"] = request.url.host
        return httpx.Response(200, json=openai_body())

    adapter = make_adapter(handler, llm_provider="qwen")
    await adapter.complete([{"role": "user", "content": "hi"}])
    assert seen["host"] == "dashscope.aliyuncs.com"


async def test_401_fail_closed_no_retry():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(401, json={"error": "bad key"})

    adapter = make_adapter(handler)
    with pytest.raises(InferenceError) as ei:
        await adapter.complete([{"role": "user", "content": "hi"}])
    assert ei.value.kind == ErrorKind.AUTH
    assert not ei.value.retryable
    assert len(calls) == 1  # auth errors never retry


async def test_429_retries_then_fails_closed():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(429, text="slow down")

    adapter = make_adapter(handler)
    with pytest.raises(InferenceError) as ei:
        await adapter.complete([{"role": "user", "content": "hi"}])
    assert ei.value.kind == ErrorKind.RATE_LIMIT
    assert len(calls) == 3  # 1 + LLM_MAX_RETRIES(2)


async def test_timeout_retries_then_fails_closed():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        raise httpx.ConnectTimeout("timed out", request=request)

    adapter = make_adapter(handler)
    with pytest.raises(InferenceError) as ei:
        await adapter.complete([{"role": "user", "content": "hi"}])
    assert ei.value.kind == ErrorKind.TIMEOUT
    assert len(calls) == 3


async def test_server_error_retries_then_fails():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(500, text="boom")

    adapter = make_adapter(handler)
    with pytest.raises(InferenceError) as ei:
        await adapter.complete([{"role": "user", "content": "hi"}])
    assert ei.value.kind == ErrorKind.SERVER
    assert len(calls) == 3


async def test_network_error_retries():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        raise httpx.ConnectError("refused", request=request)

    adapter = make_adapter(handler)
    with pytest.raises(InferenceError) as ei:
        await adapter.complete([{"role": "user", "content": "hi"}])
    assert ei.value.kind == ErrorKind.NETWORK
    assert len(calls) == 3


async def test_retry_then_success_no_double_commit():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(500, text="transient")
        return httpx.Response(200, json=openai_body(prompt=100, completion=50))

    adapter = make_adapter(handler)
    result = await adapter.complete([{"role": "user", "content": "hi"}])
    assert len(calls) == 2
    assert result.usage.total_tokens == 150  # only the successful call is committed


async def test_missing_key_is_config_error_without_http():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(200, json=openai_body())

    adapter = make_adapter(handler, llm_provider="openai", llm_api_key="")
    with pytest.raises(InferenceError) as ei:
        await adapter.complete([{"role": "user", "content": "hi"}])
    assert ei.value.kind == ErrorKind.CONFIG
    assert calls == []


async def test_health_ok_and_failure():
    def ok_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=openai_body("pong", 1, 1))

    status = await make_adapter(ok_handler).health()
    assert status.ok and status.provider == "openai"

    def bad_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text="nope")

    status = await make_adapter(bad_handler).health()
    assert not status.ok
    assert "auth" in status.detail


async def test_health_cached_single_probe():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(200, json=openai_body("pong", 1, 1))

    adapter = make_adapter(handler)
    s1 = await adapter.health_cached(ttl_seconds=60)
    s2 = await adapter.health_cached(ttl_seconds=60)
    assert s1.ok and s2.ok
    assert len(calls) == 1


async def test_malformed_response_is_bad_response():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"nonsense": True})

    adapter = make_adapter(handler)
    with pytest.raises(InferenceError) as ei:
        await adapter.complete([{"role": "user", "content": "hi"}])
    assert ei.value.kind == ErrorKind.BAD_RESPONSE
    assert not ei.value.retryable


def test_pricing_env_override_wins():
    cfg = make_settings(llm_input_price_per_mtok=99.0, llm_output_price_per_mtok=7.0)
    price = pricing.price_for("gpt-4o-mini", "openai", cfg)
    assert price.input_per_mtok == 99.0
    assert price.output_per_mtok == 7.0


def test_pricing_unknown_model_fallback_nonzero():
    price = pricing.price_for("totally-unknown-model", "openai", make_settings())
    assert price.input_per_mtok > 0 and price.output_per_mtok > 0


def test_pricing_prefix_match_and_ollama_zero():
    cfg = make_settings()
    dated = pricing.price_for("gpt-4o-mini-2024-07-18", "openai", cfg)
    assert dated == pricing.PRICING_REGISTRY["gpt-4o-mini"]
    assert pricing.price_for("llama3.2", "ollama", cfg) == pricing.LOCAL_PRICE


def test_estimate_cost_math():
    cost = pricing.estimate_cost("gpt-4o", "openai", 1_000_000, 1_000_000, make_settings())
    assert cost == pytest.approx(12.5)  # 2.50 input + 10.00 output per Mtok
