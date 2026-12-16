"""BYOK credentials + usage API (P12). Operator-only.

After storage the full key is never returned, logged, or rendered: list/get
responses carry masked metadata only, and health-check messages are scrubbed
even when a provider echoes the key back in an error body.
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from backend.api.auth import require_operator
from backend.inference.adapter import KEY_REQUIRED, PROVIDER_DEFAULTS

router = APIRouter(prefix="/api", tags=["credentials"])


class CredentialBody(BaseModel):
    provider: str
    label: str
    api_key: str = ""
    models: list[str] = []


def _vault(request: Request):
    vault = getattr(request.app.state, "vault", None)
    if vault is None:
        raise HTTPException(status_code=503, detail="credential vault not initialized")
    return vault


def _usage_db(request: Request):
    usage_db = getattr(request.app.state, "usage_db", None)
    if usage_db is None:
        raise HTTPException(status_code=503, detail="usage metering not initialized")
    return usage_db


@router.post("/credentials")
async def store_credential(body: CredentialBody, request: Request):
    require_operator(request)
    if body.provider not in PROVIDER_DEFAULTS:
        raise HTTPException(status_code=400, detail=f"unsupported provider: {body.provider}")
    if not body.label.strip():
        raise HTTPException(status_code=400, detail="label is required")
    if body.provider in KEY_REQUIRED and not body.api_key.strip():
        raise HTTPException(
            status_code=400, detail=f"api_key is required for provider '{body.provider}'"
        )
    vault = _vault(request)
    credential_id = await vault.store_credential(
        body.provider, body.label.strip(), body.api_key, body.models
    )
    meta = await vault.get_metadata(credential_id)
    return {
        "id": credential_id,
        "masked": meta["masked_key"],
        "provider": meta["provider"],
        "label": meta["label"],
    }


@router.get("/credentials")
async def list_credentials(request: Request):
    require_operator(request)
    return await _vault(request).list_credentials()


@router.delete("/credentials/{credential_id}")
async def delete_credential(credential_id: str, request: Request):
    require_operator(request)
    deleted = await _vault(request).delete_credential(credential_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="credential not found")
    return {"deleted": True, "id": credential_id}


@router.post("/credentials/{credential_id}/health-check")
async def credential_health_check(credential_id: str, request: Request):
    require_operator(request)
    try:
        return await _vault(request).health_check(credential_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="credential not found")


@router.get("/usage")
async def usage_summary(request: Request, since: str | None = None):
    require_operator(request)
    return await _usage_db(request).summary(since)


@router.get("/usage/by-credential")
async def usage_by_credential(request: Request, since: str | None = None):
    require_operator(request)
    return await _usage_db(request).by_credential(since)


@router.get("/usage/by-session")
async def usage_by_session(request: Request, since: str | None = None):
    require_operator(request)
    return await _usage_db(request).by_session(since)
