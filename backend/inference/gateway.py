"""BYOK inference gateway (P12/P13): reserve, decrypt in memory, call, meter.

The credential key is decrypted only for the duration of a call and never
logged, returned, or written to the ledger. Requests reuse the adapter's
fail-closed retry taxonomy; every call (including billed/failed attempts)
produces a usage_records row. The sandbox env stays empty — inference runs in
the backend control plane only.

P13: tokens/cost/requests are reserved atomically against budget envelopes
BEFORE any provider call; the reservation is reconciled with provider-reported
usage on success and released on every failure path.
"""
from __future__ import annotations

import httpx

from backend.budgets.envelopes import BudgetExceededError, BudgetManager
from backend.config import Settings, settings as default_settings
from backend.credentials.vault import CredentialVault
from backend.inference.adapter import (
    InferenceError,
    InferenceResult,
    LLMAdapter,
    estimate_prompt_tokens,
)
from backend.inference.pricing import estimate_cost
from backend.inference.usage import UsageDB


class InferenceGateway:
    def __init__(
        self,
        vault: CredentialVault,
        usage_db: UsageDB,
        settings: Settings | None = None,
        client: httpx.AsyncClient | None = None,
        budget_manager: BudgetManager | None = None,
    ):
        self._vault = vault
        self._usage = usage_db
        self._cfg = settings or default_settings
        self._client = client
        self._owns_client = client is None
        self._budgets = budget_manager

    async def aclose(self) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient()
        return self._client

    async def credential_model(self, credential_id: str) -> tuple[str, str]:
        meta = await self._vault.get_metadata(credential_id)
        return meta["provider"], meta["model_config"]["default_model"]

    async def call(
        self,
        session_id: str,
        credential_id: str,
        messages: list[dict],
        model: str | None = None,
        max_tokens: int = 512,
        temperature: float = 0.2,
        user_id: str | None = None,
    ) -> InferenceResult:
        meta = await self._vault.get_metadata(credential_id)
        provider = meta["provider"]
        model = model or meta["model_config"]["default_model"]
        reservation_id: str | None = None
        if self._budgets is not None:
            prompt_est = estimate_prompt_tokens(messages)
            est_cost = estimate_cost(model, provider, prompt_est, max_tokens, self._cfg)
            reservation = await self._budgets.check_and_reserve(
                {"session_id": session_id, "credential_id": credential_id, "user_id": user_id},
                prompt_est + max_tokens,
                est_cost,
            )
            if reservation.exceeded:
                # Fail closed BEFORE any provider call or key decryption.
                raise BudgetExceededError(
                    reservation.envelope, reservation.detail, reservation.numbers
                )
            reservation_id = reservation.reservation_id
        key = await self._vault.get_decrypted(credential_id)
        cfg = self._cfg.model_copy(
            update={"llm_provider": provider, "llm_api_key": key, "llm_model": model}
        )
        adapter = LLMAdapter(cfg, client=await self._get_client())
        try:
            result = await adapter.complete(
                messages, max_tokens=max_tokens, temperature=temperature
            )
        except InferenceError:
            if reservation_id is not None:
                await self._budgets.release(reservation_id)
            # Billed/failed attempts stay metered; token counts are unknown
            # when the provider returned no usage block.
            await self._usage.record_usage(
                session_id=session_id, credential_id=credential_id,
                provider=provider, model=model,
                input_tokens=0, output_tokens=0, cost_usd=0.0, request_count=1,
            )
            raise
        except Exception:
            if reservation_id is not None:
                await self._budgets.release(reservation_id)
            raise
        finally:
            await self._vault.touch_last_used(credential_id)
        if reservation_id is not None:
            await self._budgets.reconcile(
                reservation_id, result.usage.total_tokens, result.cost_usd
            )
        await self._usage.record_usage(
            session_id=session_id, credential_id=credential_id,
            provider=provider, model=model,
            input_tokens=result.usage.prompt_tokens,
            output_tokens=result.usage.completion_tokens,
            cached_tokens=result.usage.cached_tokens,
            reasoning_tokens=result.usage.reasoning_tokens,
            cost_usd=result.cost_usd, request_count=1,
        )
        return result
