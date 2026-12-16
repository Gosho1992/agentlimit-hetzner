"""Shared helpers for the P15 demo drivers (fake providers, no Ollama needed).

Reuses the backend-subprocess plumbing from demo_fail_closed (env overrides are
process-scoped; .env is never modified; secrets never printed or put on argv).
"""
from __future__ import annotations

import asyncio
import json

from backend.scripts.demo_fail_closed import free_port

TERMINAL = (
    "KILLED", "COMPLETED", "INFERENCE_FAILED", "FAILED", "AGENT_STUCK", "BUDGET_EXCEEDED",
)


class ScriptedProvider:
    """Local HTTP stub: responder(call_index, path, request_body) -> (status, dict).

    gate: when set, the first SESSION response waits for it (startup health
    probes use max_tokens=1 and are never gated). delay: per-response pacing.
    Captures Authorization headers for assertions (never printed).
    """

    def __init__(self, responder, delay: float = 0.0):
        self.responder = responder
        self.delay = delay
        self.gate: asyncio.Event | None = None
        self.calls = 0
        self.session_calls = 0
        self.auth_headers: list[str] = []
        self.port = free_port()
        self._server: asyncio.AbstractServer | None = None
        self._gate_done = False

    async def _handle(self, reader, writer):
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            lines = head.decode("latin-1").split("\r\n")
            path = lines[0].split()[1] if lines and lines[0] else "/"
            length = 0
            for line in lines:
                if line.lower().startswith("content-length:"):
                    length = int(line.split(":", 1)[1].strip())
                if line.lower().startswith("authorization:"):
                    self.auth_headers.append(line.split(":", 1)[1].strip())
            raw = await reader.readexactly(length) if length else b""
            try:
                request_body = json.loads(raw) if raw else {}
            except ValueError:
                request_body = {}
            self.calls += 1
            is_health_probe = request_body.get("max_tokens") == 1
            if not is_health_probe:
                self.session_calls += 1
                if self.gate is not None and not self._gate_done:
                    self._gate_done = True
                    await self.gate.wait()
            if self.delay and not is_health_probe:
                await asyncio.sleep(self.delay)
            status, body = self.responder(self.session_calls if not is_health_probe else 0, path, request_body)
            payload = json.dumps(body).encode()
            writer.write(
                f"HTTP/1.1 {status} OK\r\nContent-Type: application/json\r\n"
                f"Content-Length: {len(payload)}\r\nConnection: close\r\n\r\n".encode()
                + payload
            )
            await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()

    async def start(self):
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", self.port)

    async def stop(self):
        if self._server:
            self._server.close()
            await self._server.wait_closed()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"


def openai_response(content: str, prompt: int = 120, completion: int = 40,
                    cached: int = 30, reasoning: int = 10) -> dict:
    return {
        "choices": [{"message": {"content": content}}],
        "usage": {
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "prompt_tokens_details": {"cached_tokens": cached},
            "completion_tokens_details": {"reasoning_tokens": reasoning},
        },
    }


def anthropic_response(content: str, input_tokens: int = 500, output_tokens: int = 500) -> dict:
    return {
        "content": [{"type": "text", "text": content}],
        "usage": {"input_tokens": input_tokens, "output_tokens": output_tokens},
    }


def exec_action(code: str) -> str:
    return json.dumps({"action": "exec", "code": code})


def finish_action(summary: str) -> str:
    return json.dumps({"action": "finish", "summary": summary})


async def login(client, token: str) -> None:
    resp = await client.post("/api/auth/login", json={"token": token})
    resp.raise_for_status()


async def wait_terminal(client, sid: str, timeout: float = 180.0) -> dict:
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        session = (await client.get(f"/api/sessions/{sid}")).json()
        if session["status"] in TERMINAL:
            return session
        await asyncio.sleep(0.3)
    raise RuntimeError(f"session {sid} never became terminal")


def sandbox_env_for_session(session_id: str) -> list[str]:
    """Inspect the live sandbox container env via the Docker API (control plane)."""
    import docker

    client = docker.from_env()
    containers = client.containers.list(
        filters={"label": f"agentlimit.session={session_id}"}
    )
    if not containers:
        raise RuntimeError(f"no live container for session {session_id}")
    return containers[0].attrs.get("Config", {}).get("Env") or []
