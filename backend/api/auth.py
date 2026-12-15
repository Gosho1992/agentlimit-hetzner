"""Auth (legacy feature 8): access token -> HttpOnly cookie, login rate limiting.

Guest mode: when GUEST_MODE=true, unauthenticated callers get the `guest` role
under stricter caps. Operator routes require the cookie.
"""
from __future__ import annotations

import hmac
import time
from collections import deque

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel

from backend.config import settings

COOKIE_NAME = "agentlimit_session"

router = APIRouter(prefix="/api/auth", tags=["auth"])

_login_attempts: dict[str, deque] = {}


class LoginBody(BaseModel):
    token: str


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _is_rate_limited(ip: str) -> bool:
    now = time.monotonic()
    attempts = _login_attempts.setdefault(ip, deque())
    while attempts and now - attempts[0] > 60:
        attempts.popleft()
    return len(attempts) >= settings.login_rate_limit_per_minute


def role_for(request: Request) -> str:
    cookie = request.cookies.get(COOKIE_NAME, "")
    if cookie and settings.access_token and hmac.compare_digest(cookie, settings.access_token):
        return "operator"
    if settings.guest_mode:
        return "guest"
    raise HTTPException(status_code=401, detail="authentication required")


def require_operator(request: Request) -> str:
    role = role_for(request)
    if role != "operator":
        raise HTTPException(status_code=403, detail="operator authentication required")
    return role


@router.post("/login")
async def login(body: LoginBody, request: Request, response: Response):
    ip = _client_ip(request)
    if _is_rate_limited(ip):
        raise HTTPException(status_code=429, detail="too many login attempts; try later")
    _login_attempts[ip].append(time.monotonic())
    if not settings.access_token or not hmac.compare_digest(body.token, settings.access_token):
        raise HTTPException(status_code=401, detail="invalid access token")
    response.set_cookie(
        COOKIE_NAME,
        settings.access_token,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
        max_age=86400,
        path="/",
    )
    return {"role": "operator"}


@router.post("/logout")
async def logout(response: Response):
    response.delete_cookie(COOKIE_NAME, path="/")
    return {"role": "guest" if settings.guest_mode else "anonymous"}


@router.get("/me")
async def me(request: Request):
    role = role_for(request)
    manager = request.app.state.manager
    return {"role": role, "caps": manager.caps_for(role), "guest_mode": settings.guest_mode}
