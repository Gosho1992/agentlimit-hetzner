"""Budget envelope API (P13). Operator-only, same auth as /api/credentials.

Envelopes cap tokens/cost/requests (gateway reservation path) and
wall_clock/agent_steps (governor tick). Status exposes limit/used/pending/
available plus an exhaustion forecast from the observed burn rate.
"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from backend.api.auth import require_operator
from backend.budgets.envelopes import GLOBAL_SCOPE_ID, SCOPES, BudgetEnvelope

router = APIRouter(prefix="/api/budgets", tags=["budgets"])


class EnvelopeBody(BaseModel):
    scope: Literal["global", "user", "credential", "session"]
    scope_id: str = ""
    max_tokens: int | None = None
    max_cost_usd: float | None = None
    max_requests: int | None = None
    max_wall_clock_seconds: float | None = None
    max_agent_steps: int | None = None
    alert_thresholds: dict = {"warn": 0.70, "throttle": 0.85, "kill": 1.00}


def _manager(request: Request):
    manager = getattr(request.app.state, "budgets", None)
    if manager is None:
        raise HTTPException(status_code=503, detail="budget manager not initialized")
    return manager


def _envelope_payload(env: BudgetEnvelope) -> dict:
    return {
        "scope": env.scope,
        "scope_id": env.scope_id,
        **env.limits(),
        "alert_thresholds": env.alert_thresholds,
    }


@router.post("")
async def upsert_envelope(body: EnvelopeBody, request: Request):
    require_operator(request)
    scope_id = body.scope_id.strip()
    if body.scope == "global" and not scope_id:
        scope_id = GLOBAL_SCOPE_ID
    if not scope_id:
        raise HTTPException(status_code=400, detail="scope_id is required")
    env = BudgetEnvelope(
        scope=body.scope, scope_id=scope_id,
        max_tokens=body.max_tokens, max_cost_usd=body.max_cost_usd,
        max_requests=body.max_requests,
        max_wall_clock_seconds=body.max_wall_clock_seconds,
        max_agent_steps=body.max_agent_steps,
        alert_thresholds=body.alert_thresholds,
    )
    await _manager(request).upsert_envelope(env)
    return _envelope_payload(env)


@router.get("")
async def list_envelopes(request: Request):
    require_operator(request)
    return [_envelope_payload(e) for e in await _manager(request).list_envelopes()]


@router.get("/status")
async def budgets_status(request: Request, burn_rate: float | None = None):
    require_operator(request)
    manager = _manager(request)
    out = []
    for env in await manager.list_envelopes():
        status = await manager.get_status(env.scope, env.scope_id)
        rate = burn_rate
        if rate is None:
            wall = status["used"]["wall_seconds"]
            rate = status["used"]["cost_usd"] / wall if wall > 0 else 0.0
        forecast = await manager.forecast_exhaustion(env.scope, env.scope_id, rate)
        status["forecast_exhaustion"] = forecast.isoformat() if forecast else None
        out.append(status)
    return out


@router.delete("/{scope}/{scope_id}")
async def delete_envelope(scope: str, scope_id: str, request: Request):
    require_operator(request)
    if scope not in SCOPES:
        raise HTTPException(status_code=400, detail=f"invalid scope: {scope}")
    deleted = await _manager(request).delete_envelope(scope, scope_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="envelope not found")
    return {"deleted": True, "scope": scope, "scope_id": scope_id}


@router.get("/{scope}/{scope_id}/usage")
async def envelope_usage(scope: str, scope_id: str, request: Request):
    require_operator(request)
    if scope not in SCOPES:
        raise HTTPException(status_code=400, detail=f"invalid scope: {scope}")
    detail = await _manager(request).envelope_usage_detail(scope, scope_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="envelope not found")
    return detail
