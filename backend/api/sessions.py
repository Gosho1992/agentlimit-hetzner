"""Session lifecycle API + SSE event stream (legacy feature 1)."""
from __future__ import annotations

import asyncio
import json
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from backend.api.auth import require_operator, role_for
from backend.sessions import (
    TERMINAL_STATES,
    CapsExceeded,
    IllegalTransition,
    RuntimeUnavailable,
    SessionManager,
)

router = APIRouter(prefix="/api/sessions", tags=["sessions"])


class CreateBody(BaseModel):
    mode: Literal["direct", "agent"] = "direct"
    task: str = ""
    code: str = ""
    budgets: dict | None = None
    scenario: str = ""
    credential_id: str = ""


class KillBody(BaseModel):
    reason: str = "operator kill"


def _manager(request: Request) -> SessionManager:
    return request.app.state.manager


def _get_record(request: Request, session_id: str):
    role = role_for(request)
    record = _manager(request).get(session_id)
    if record is None or (role == "guest" and record.role != "guest"):
        raise HTTPException(status_code=404, detail="session not found")
    return record


@router.post("")
async def create_session(body: CreateBody, request: Request):
    role = role_for(request)
    if body.mode == "direct" and not body.code.strip():
        raise HTTPException(status_code=400, detail="direct mode requires code")
    if body.mode == "agent" and not body.task.strip():
        raise HTTPException(status_code=400, detail="agent mode requires a task")
    if body.credential_id:
        if body.mode != "agent":
            raise HTTPException(
                status_code=400, detail="credential_id applies to agent mode only"
            )
        vault = getattr(request.app.state, "vault", None)
        if vault is None:
            raise HTTPException(status_code=503, detail="credential vault not initialized")
        try:
            meta = await vault.get_metadata(body.credential_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="credential not found")
        if not meta["is_active"]:
            raise HTTPException(status_code=404, detail="credential not found")
    try:
        record = await _manager(request).create(
            mode=body.mode,
            role=role,
            task=body.task,
            code=body.code,
            budget_overrides=body.budgets,
            scenario=body.scenario,
            credential_id=body.credential_id,
        )
    except CapsExceeded as exc:
        raise HTTPException(status_code=429, detail=str(exc))
    except RuntimeUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    return record.public()


@router.get("")
async def list_sessions(request: Request):
    role = role_for(request)
    records = _manager(request).list(role if role == "guest" else None)
    return [r.public() for r in records]


@router.get("/{session_id}")
async def get_session(session_id: str, request: Request):
    return _get_record(request, session_id).public()


@router.post("/{session_id}/pause")
async def pause_session(session_id: str, request: Request):
    require_operator(request)
    _get_record(request, session_id)
    try:
        record = await _manager(request).pause(session_id)
    except IllegalTransition as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    return record.public()


@router.post("/{session_id}/resume")
async def resume_session(session_id: str, request: Request):
    require_operator(request)
    _get_record(request, session_id)
    try:
        record = await _manager(request).resume(session_id)
    except IllegalTransition as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    return record.public()


@router.post("/{session_id}/kill")
async def kill_session(session_id: str, request: Request, body: KillBody | None = None):
    require_operator(request)
    _get_record(request, session_id)
    record = await _manager(request).kill(
        session_id, body.reason if body else "operator kill"
    )
    return record.public()


@router.get("/{session_id}/events")
async def session_events(session_id: str, request: Request):
    record = _get_record(request, session_id)
    manager = _manager(request)
    queue = manager.subscribe(record)

    async def stream():
        try:
            yield f"event: state\ndata: {json.dumps(record.public())}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    message = await asyncio.wait_for(queue.get(), timeout=15)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                yield f"event: {message['event']}\ndata: {json.dumps(message['data'])}\n\n"
                if message["event"] == "terminated":
                    break
                if message["event"] == "state" and message["data"].get("status") in TERMINAL_STATES:
                    break
        finally:
            manager.unsubscribe(record, queue)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
