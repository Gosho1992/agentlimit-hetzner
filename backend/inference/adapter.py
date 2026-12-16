"""Provider-agnostic inference adapter (F1).

LLM_PROVIDER in {openai, qwen, anthropic, ollama, openrouter}; base URL, key and
model come from env/config. Fail-closed error taxonomy: auth errors never retry;
rate-limit/timeout/network/server errors retry up to LLM_MAX_RETRIES then raise.
The orchestrator maps any raised InferenceError to session state INFERENCE_FAILED
— never a clean close.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from enum import Enum

import httpx

from backend.config import Settings, settings as default_settings
from backend.inference.pricing import estimate_cost


class ErrorKind(str, Enum):
    AUTH = "auth"
    RATE_LIMIT = "rate_limit"
    TIMEOUT = "timeout"
    NETWORK = "network"
    SERVER = "server"
    CONFIG = "config"
    BAD_RESPONSE = "bad_response"


RETRYABLE_KINDS = frozenset(
    {ErrorKind.RATE_LIMIT, ErrorKind.TIMEOUT, ErrorKind.NETWORK, ErrorKind.SERVER}
)


class InferenceError(Exception):
    def __init__(self, kind: ErrorKind, message: str, status_code: int | None = None):
        super().__init__(message)
        self.kind = kind
        self.status_code = status_code

    @property
    def retryable(self) -> bool:
        return self.kind in RETRYABLE_KINDS


@dataclass(frozen=True)
class Usage:
    prompt_tokens: int
    completion_tokens: int
    cached_tokens: int = 0
    reasoning_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


@dataclass(frozen=True)
class InferenceResult:
    text: str
    usage: Usage
    cost_usd: float
    model: str
    provider: str
    latency_ms: float


@dataclass(frozen=True)
class HealthStatus:
    ok: bool
    provider: str
    model: str
    detail: str
    latency_ms: float
    checked_at: float


PROVIDER_DEFAULTS: dict[str, tuple[str, str]] = {
    "openai": ("https://api.openai.com/v1", "gpt-4o-mini"),
    "qwen": ("https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen-plus"),
    "anthropic": ("https://api.anthropic.com/v1", "claude-sonnet-4-5"),
    "ollama": ("http://localhost:11434/v1", "llama3.2"),
    "openrouter": ("https://openrouter.ai/api/v1", "openrouter/auto"),
}

KEY_REQUIRED = frozenset({"openai", "qwen", "anthropic", "openrouter"})


def estimate_prompt_tokens(messages: list[dict]) -> int:
    """Conservative pre-call estimate (~4 chars/token, floor 64) for reservations."""
    return max(64, sum(len(m.get("content", "")) for m in messages) // 4)


class LLMAdapter:
    def __init__(
        self,
        settings: Settings | None = None,
        client: httpx.AsyncClient | None = None,
        backoff_base: float = 0.5,
    ):
        self._cfg = settings or default_settings
        self.provider = self._cfg.llm_provider
        default_base, default_model = PROVIDER_DEFAULTS[self.provider]
        self.base_url = (self._cfg.llm_base_url or default_base).rstrip("/")
        self.model = self._cfg.llm_model or default_model
        self._client = client
        self._owns_client = client is None
        self._backoff_base = backoff_base
        self._health_cache: tuple[HealthStatus, float] | None = None

    async def aclose(self) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient()
        return self._client

    def _check_config(self) -> None:
        if self.provider in KEY_REQUIRED and not self._cfg.llm_api_key:
            raise InferenceError(
                ErrorKind.CONFIG,
                f"LLM_API_KEY is required for provider '{self.provider}'",
            )

    async def complete(
        self,
        messages: list[dict],
        max_tokens: int = 512,
        temperature: float = 0.2,
    ) -> InferenceResult:
        self._check_config()
        attempts = 1 + max(0, self._cfg.llm_max_retries)
        for attempt in range(attempts):
            try:
                return await self._complete_once(messages, max_tokens, temperature)
            except InferenceError as exc:
                if not exc.retryable or attempt == attempts - 1:
                    raise
                await asyncio.sleep(min(self._backoff_base * (2**attempt), 4.0))
        raise InferenceError(ErrorKind.SERVER, "retry loop exhausted")

    async def _complete_once(
        self,
        messages: list[dict],
        max_tokens: int,
        temperature: float,
        timeout: float | None = None,
    ) -> InferenceResult:
        client = await self._get_client()
        key = self._cfg.llm_api_key
        started = time.monotonic()
        if self.provider == "anthropic":
            url = f"{self.base_url}/messages"
            headers = {
                "x-api-key": key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            }
            system = "\n".join(m["content"] for m in messages if m["role"] == "system")
            body: dict = {
                "model": self.model,
                "max_tokens": max_tokens,
                "temperature": temperature,
                "messages": [m for m in messages if m["role"] != "system"],
            }
            if system:
                body["system"] = system
        else:
            url = f"{self.base_url}/chat/completions"
            headers = {"content-type": "application/json"}
            if key:
                headers["Authorization"] = f"Bearer {key}"
            body = {
                "model": self.model,
                "messages": messages,
                "max_tokens": max_tokens,
                "temperature": temperature,
            }
        try:
            resp = await client.post(
                url,
                json=body,
                headers=headers,
                timeout=timeout or self._cfg.llm_timeout_seconds,
            )
        except httpx.TimeoutException as exc:
            raise InferenceError(ErrorKind.TIMEOUT, f"inference timed out: {exc}") from exc
        except httpx.HTTPError as exc:
            raise InferenceError(ErrorKind.NETWORK, f"inference network error: {exc}") from exc

        if resp.status_code in (401, 403):
            raise InferenceError(
                ErrorKind.AUTH,
                f"provider rejected credentials (HTTP {resp.status_code})",
                resp.status_code,
            )
        if resp.status_code == 429:
            raise InferenceError(ErrorKind.RATE_LIMIT, "provider rate limit (HTTP 429)", 429)
        if resp.status_code >= 500:
            raise InferenceError(
                ErrorKind.SERVER, f"provider server error (HTTP {resp.status_code})", resp.status_code
            )
        if resp.status_code >= 400:
            raise InferenceError(
                ErrorKind.BAD_RESPONSE,
                f"provider error (HTTP {resp.status_code}): {resp.text[:200]}",
                resp.status_code,
            )
        try:
            data = resp.json()
        except ValueError as exc:
            raise InferenceError(ErrorKind.BAD_RESPONSE, "provider returned non-JSON body") from exc

        latency_ms = (time.monotonic() - started) * 1000
        text, usage, reported_cost = self._parse_response(data)
        cost = (
            reported_cost
            if reported_cost is not None
            else estimate_cost(self.model, self.provider, usage.prompt_tokens, usage.completion_tokens, self._cfg)
        )
        return InferenceResult(text, usage, cost, self.model, self.provider, latency_ms)

    def _parse_response(self, data: dict) -> tuple[str, Usage, float | None]:
        try:
            if self.provider == "anthropic":
                blocks = data["content"]
                text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
                u = data["usage"]
                cached = int(u.get("cache_read_input_tokens", 0)) + int(
                    u.get("cache_creation_input_tokens", 0)
                )
                usage = Usage(int(u["input_tokens"]), int(u["output_tokens"]), cached, 0)
                return text, usage, None
            choice = data["choices"][0]
            text = choice["message"]["content"] or ""
            u = data.get("usage") or {}
            prompt_details = u.get("prompt_tokens_details") or {}
            completion_details = u.get("completion_tokens_details") or {}
            usage = Usage(
                int(u.get("prompt_tokens", 0)),
                int(u.get("completion_tokens", 0)),
                int(prompt_details.get("cached_tokens", 0)),
                int(completion_details.get("reasoning_tokens", 0)),
            )
            reported = u.get("cost") if self.provider == "openrouter" else None
            return text, usage, float(reported) if reported is not None else None
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise InferenceError(
                ErrorKind.BAD_RESPONSE, f"malformed provider response: {exc}"
            ) from exc

    async def health(self) -> HealthStatus:
        started = time.monotonic()
        try:
            self._check_config()
            await self._complete_once(
                [{"role": "user", "content": "ping"}],
                max_tokens=1,
                temperature=0.0,
                timeout=self._cfg.llm_health_timeout_seconds,
            )
            return HealthStatus(
                True, self.provider, self.model, "ok",
                (time.monotonic() - started) * 1000, time.time(),
            )
        except InferenceError as exc:
            return HealthStatus(
                False, self.provider, self.model, f"{exc.kind.value}: {exc}",
                (time.monotonic() - started) * 1000, time.time(),
            )

    async def health_cached(self, ttl_seconds: float = 30.0) -> HealthStatus:
        now = time.monotonic()
        if self._health_cache is not None:
            status, at = self._health_cache
            if now - at < ttl_seconds:
                return status
        status = await self.health()
        self._health_cache = (status, now)
        return status
