"""Conservative synchronous client for the existing AgentLimit HTTP API.

The client intentionally exposes only the bounded useful-work workflow. It
never accepts arbitrary code from an OpenMinion tool or sends credentials in a
tool argument. An operator token, when needed, remains private to this client.
"""
from __future__ import annotations

import time
from typing import Any

import httpx

from backend.scenarios import USEFUL_CODE


class AgentLimitClientError(RuntimeError):
    """A safe, user-facing failure from the AgentLimit API."""


class AgentLimitClient:
    allowed_scenarios = frozenset({"useful_work"})

    def __init__(
        self,
        base_url: str,
        *,
        access_token: str = "",
        http_client: httpx.Client | None = None,
        poll_interval: float = 0.5,
        request_timeout: float = 15.0,
    ):
        self.base_url = base_url.rstrip("/")
        self.access_token = access_token
        self.poll_interval = max(0.05, poll_interval)
        self.request_timeout = request_timeout
        self._client = http_client or httpx.Client(timeout=request_timeout)
        self._owns_client = http_client is None
        self._authenticated = False

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        headers = dict(kwargs.pop("headers", {}))
        try:
            if self.access_token and not self._authenticated and path != "/api/auth/login":
                login = self._client.post(
                    f"{self.base_url}/api/auth/login",
                    json={"token": self.access_token},
                    timeout=self.request_timeout,
                )
                login.raise_for_status()
                self._authenticated = True
            response = self._client.request(method, f"{self.base_url}{path}", headers=headers, **kwargs)
            response.raise_for_status()
            return response.json()
        except httpx.HTTPStatusError as exc:
            detail = exc.response.text[:300]
            raise AgentLimitClientError(
                f"AgentLimit API {exc.response.status_code} for {path}: {detail}"
            ) from exc
        except (httpx.HTTPError, ValueError) as exc:
            raise AgentLimitClientError(f"AgentLimit API unavailable for {path}: {exc}") from exc

    def inspect(self) -> dict[str, Any]:
        """Return readiness, default budgets and the scenario catalogue."""
        return {
            "health": self._request("GET", "/health"),
            "readiness": self._request("GET", "/ready"),
            "defaults": self._request("GET", "/api/defaults"),
            "scenarios": self._request("GET", "/api/scenarios"),
        }

    def start_useful_work(self) -> dict[str, Any]:
        """Start only the server-defined bounded prime-counting workload."""
        payload = {
            "mode": "direct",
            "scenario": "useful_work",
            "code": USEFUL_CODE,
        }
        return self._request("POST", "/api/sessions", json=payload)

    def wait_for_terminal(self, session_id: str, *, timeout_seconds: float = 30.0) -> dict[str, Any]:
        if not session_id or len(session_id) > 64 or not session_id.isalnum():
            raise AgentLimitClientError("invalid session_id")
        deadline = time.monotonic() + min(max(timeout_seconds, 0.1), 60.0)
        terminal = {"COMPLETED", "FAILED", "KILLED", "CANCELLED"}
        latest: dict[str, Any] = {}
        while time.monotonic() < deadline:
            latest = self._request("GET", f"/api/sessions/{session_id}")
            if latest.get("status") in terminal:
                return latest
            time.sleep(self.poll_interval)
        raise AgentLimitClientError(f"timed out waiting for terminal session {session_id}")

    def evidence(self, session_id: str) -> dict[str, Any]:
        if not session_id or len(session_id) > 64 or not session_id.isalnum():
            raise AgentLimitClientError("invalid session_id")
        return self._request("GET", f"/api/sessions/{session_id}/evidence")
