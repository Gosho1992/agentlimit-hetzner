"""Generic pricing registry for cost accounting (F1).

Prices are USD per million tokens (input, output). The registry is a conservative
approximation of public list prices; deployments override via
LLM_INPUT_PRICE_PER_MTOK / LLM_OUTPUT_PRICE_PER_MTOK. Unknown models fall back to
a non-zero price so cost accounting never silently treats spend as free.
Local ollama inference is $0.
"""
from __future__ import annotations

from dataclasses import dataclass

from backend.config import Settings, settings as default_settings


@dataclass(frozen=True)
class ModelPrice:
    input_per_mtok: float
    output_per_mtok: float


PRICING_REGISTRY: dict[str, ModelPrice] = {
    # OpenAI
    "gpt-4o": ModelPrice(2.50, 10.00),
    "gpt-4o-mini": ModelPrice(0.15, 0.60),
    "gpt-4.1": ModelPrice(2.00, 8.00),
    "gpt-4.1-mini": ModelPrice(0.40, 1.60),
    "gpt-4.1-nano": ModelPrice(0.10, 0.40),
    # Qwen (DashScope compatible mode)
    "qwen-turbo": ModelPrice(0.05, 0.20),
    "qwen-plus": ModelPrice(0.40, 1.20),
    "qwen-max": ModelPrice(1.60, 6.40),
    "qwen3-coder-plus": ModelPrice(1.00, 5.00),
    # Anthropic
    "claude-sonnet-4-5": ModelPrice(3.00, 15.00),
    "claude-3-5-sonnet-latest": ModelPrice(3.00, 15.00),
    "claude-3-5-haiku-latest": ModelPrice(0.80, 4.00),
    "claude-opus-4-1": ModelPrice(15.00, 75.00),
    # OpenRouter (actual cost preferred from response usage.cost when present)
    "openrouter/auto": ModelPrice(1.00, 3.00),
}

FALLBACK_PRICE = ModelPrice(1.00, 3.00)
LOCAL_PRICE = ModelPrice(0.0, 0.0)


def price_for(
    model: str,
    provider: str,
    settings: Settings | None = None,
) -> ModelPrice:
    cfg = settings or default_settings
    if cfg.llm_input_price_per_mtok is not None or cfg.llm_output_price_per_mtok is not None:
        base = _registry_lookup(model, provider)
        return ModelPrice(
            cfg.llm_input_price_per_mtok
            if cfg.llm_input_price_per_mtok is not None
            else base.input_per_mtok,
            cfg.llm_output_price_per_mtok
            if cfg.llm_output_price_per_mtok is not None
            else base.output_per_mtok,
        )
    return _registry_lookup(model, provider)


def _registry_lookup(model: str, provider: str) -> ModelPrice:
    if provider == "ollama":
        return LOCAL_PRICE
    if model in PRICING_REGISTRY:
        return PRICING_REGISTRY[model]
    for prefix in sorted(PRICING_REGISTRY, key=len, reverse=True):
        if model.startswith(prefix):
            return PRICING_REGISTRY[prefix]
    return FALLBACK_PRICE


def estimate_cost(
    model: str,
    provider: str,
    prompt_tokens: int,
    completion_tokens: int,
    settings: Settings | None = None,
) -> float:
    price = price_for(model, provider, settings)
    cost = (
        prompt_tokens * price.input_per_mtok
        + completion_tokens * price.output_per_mtok
    ) / 1_000_000
    return round(cost, 8)
