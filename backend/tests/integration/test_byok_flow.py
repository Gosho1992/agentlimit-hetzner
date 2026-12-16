"""P12 real-Docker BYOK end-to-end: store key via API -> governed agent session.

A local fake provider returns a usage block (incl. cached/reasoning details).
Proves: the sandbox container env contains NO key material; usage rows carry
tokens + cost; credential responses are masked-only; the ledger contains no
key material after kill; termination is independently verified.
"""
from __future__ import annotations

import asyncio
import json

import docker.errors
import httpx
import pytest
from fastapi import FastAPI

from backend.api import auth as auth_mod
from backend.api import credentials as credentials_api
from backend.api import evidence as evidence_api
from backend.api import sessions as sessions_api
from backend.config import settings
from backend.credentials.vault import CredentialVault
from backend.evidence.ledger import EvidenceLedger, SigningKey
from backend.evidence.verifier import verify_records
from backend.inference.adapter import LLMAdapter
from backend.inference.gateway import InferenceGateway
from backend.inference.usage import UsageDB
from backend.orchestrator import run_agent_session
from backend.runtime.hetzner_docker import HardenedDockerRuntime
from backend.sessions import SessionManager
from backend.tests.integration.conftest import DOCKER_SKIP_REASON, docker_available

pytestmark = pytest.mark.skipif(not docker_available(), reason=DOCKER_SKIP_REASON)

TOKEN = "t" * 32
KEY = "sk-byok-integration-" + "b" * 32 + "9z7y"
EXEC_CODE = "import time; time.sleep(1.5); print(42)"


class UsageStub:
    """Fake OpenAI-compatible provider: exec first, then finish; full usage."""

    def __init__(self):
        self.calls = 0
        self.auth_headers: list[str] = []
        self._server: asyncio.AbstractServer | None = None
        self.port = 0

    async def _handle(self, reader, writer):
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            length = 0
            auth = ""
            for line in head.decode("latin-1").split("\r\n"):
                if line.lower().startswith("content-length:"):
                    length = int(line.split(":", 1)[1].strip())
                if line.lower().startswith("authorization:"):
                    auth = line.split(":", 1)[1].strip()
            if length:
                await reader.readexactly(length)
            self.calls += 1
            self.auth_headers.append(auth)
            if self.calls == 1:
                content = json.dumps({"action": "exec", "code": EXEC_CODE})
            else:
                content = json.dumps({"action": "finish", "summary": "printed 42"})
            body = json.dumps(
                {
                    "choices": [{"message": {"content": content}}],
                    "usage": {
                        "prompt_tokens": 120,
                        "completion_tokens": 40,
                        "prompt_tokens_details": {"cached_tokens": 30},
                        "completion_tokens_details": {"reasoning_tokens": 10},
                    },
                }
            ).encode()
            writer.write(
                f"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
                + body
            )
            await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()

    async def start(self):
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self):
        if self._server:
            self._server.close()
            await self._server.wait_closed()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"


@pytest.fixture
async def stack(tmp_path, monkeypatch, docker_client):
    monkeypatch.setattr(settings, "access_token", TOKEN)
    monkeypatch.setattr(settings, "guest_mode", False)
    monkeypatch.setattr(settings, "ledger_dir", str(tmp_path / "ledger"))
    monkeypatch.setattr(settings, "signing_key_path", str(tmp_path / "key"))
    monkeypatch.setattr(settings, "master_key_path", str(tmp_path / "master.key"))
    monkeypatch.setattr(settings, "vault_db_path", str(tmp_path / "vault.db"))
    monkeypatch.setattr(settings, "usage_db_path", str(tmp_path / "usage.db"))
    auth_mod._login_attempts.clear()

    stub = UsageStub()
    await stub.start()
    monkeypatch.setattr(settings, "llm_base_url", stub.base_url)

    key = SigningKey.load_or_create(settings.signing_key_file)
    ledger = EvidenceLedger(settings.ledger_path, key, settings.runtime_class)
    runtime = HardenedDockerRuntime(settings, client=docker_client)
    vault = CredentialVault(settings.vault_db_file, settings.master_key_file, settings)
    usage_db = UsageDB(settings.usage_db_file)
    gateway = InferenceGateway(vault, usage_db, settings)
    manager = SessionManager(runtime, ledger, settings)
    adapter = LLMAdapter(settings)
    manager.set_agent_runner(lambda mgr, rec: run_agent_session(mgr, rec, adapter, gateway))
    await manager.start()

    app = FastAPI()
    app.include_router(auth_mod.router)
    app.include_router(sessions_api.router)
    app.include_router(credentials_api.router)
    app.include_router(evidence_api.router)
    app.state.ledger = ledger
    app.state.manager = manager
    app.state.vault = vault
    app.state.usage_db = usage_db
    app.state.gateway = gateway

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client, stub, ledger, manager, vault, usage_db
    await manager.shutdown()
    await gateway.aclose()
    await stub.stop()


async def wait_status(client, sid, status, timeout=120):
    deadline = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < deadline:
        body = (await client.get(f"/api/sessions/{sid}")).json()
        if body["status"] == status:
            return body
        if body["status"] in ("KILLED", "FAILED", "INFERENCE_FAILED", "BUDGET_EXCEEDED", "AGENT_STUCK"):
            raise AssertionError(f"session ended {body['status']}: {body.get('error')}")
        await asyncio.sleep(0.1)
    raise AssertionError(f"session {sid} never reached {status}")


async def test_byok_flow(stack, docker_client):
    client, stub, ledger, manager, vault, usage_db = stack
    login = await client.post("/api/auth/login", json={"token": TOKEN})
    assert login.status_code == 200

    stored = await client.post(
        "/api/credentials",
        json={"provider": "openai", "label": "byok-e2e", "api_key": KEY, "models": ["gpt-4o-mini"]},
    )
    assert stored.status_code == 200
    assert KEY not in stored.text
    credential_id = stored.json()["id"]
    assert stored.json()["masked"] == "****9z7y"

    created = await client.post(
        "/api/sessions",
        json={"mode": "agent", "task": "print 42 then finish", "credential_id": credential_id},
    )
    assert created.status_code == 200
    assert KEY not in created.text
    sid = created.json()["id"]
    assert created.json()["credential_id"] == credential_id

    # While the workload runs, attest the sandbox env carries no key material.
    container_id = manager.get(sid).handle.container_id
    env = docker_client.containers.get(container_id).attrs["Config"]["Env"] or []
    assert all(KEY not in entry for entry in env)
    assert all(not entry.startswith(("LLM_API_KEY=", "ACCESS_TOKEN=")) for entry in env)

    final = await wait_status(client, sid, "COMPLETED")
    assert final["clean"] is True
    assert final["runtime_class"] == "hardened_docker_shared_kernel"

    # The gateway decrypted in memory and authenticated to the provider.
    assert stub.calls == 2
    assert stub.auth_headers == [f"Bearer {KEY}", f"Bearer {KEY}"]

    # Usage metering: tokens (incl. cached/reasoning) + cost from the registry.
    by_session = await client.get("/api/usage/by-session")
    assert by_session.status_code == 200
    row = next(r for r in by_session.json() if r["session_id"] == sid)
    assert row["input_tokens"] == 240 and row["output_tokens"] == 80
    assert row["cached_tokens"] == 60 and row["reasoning_tokens"] == 20
    assert row["cost_usd"] == pytest.approx(0.000084)
    assert row["request_count"] == 2 and row["records"] == 2
    summary = (await client.get("/api/usage")).json()
    assert summary["records"] == 2 and summary["input_tokens"] == 240
    by_credential = (await client.get("/api/usage/by-credential")).json()
    assert by_credential[0]["credential_id"] == credential_id
    assert by_credential[0]["provider"] == "openai"
    assert (await vault.get_metadata(credential_id))["last_used_at"] is not None

    # Credential API stays masked-only.
    listed = await client.get("/api/credentials")
    assert KEY not in listed.text
    assert "wrapped_dek" not in listed.text and "ciphertext" not in listed.text

    # Ledger: no key material anywhere, chain intact, verified termination.
    evidence = (await client.get(f"/api/sessions/{sid}/evidence")).json()
    assert KEY not in json.dumps(evidence["records"])
    assert evidence["verification"]["ok"] is True
    records = ledger.read(sid)
    types = [r["event_type"] for r in records]
    assert "session_completed" in types and types[-1] == "termination_verification"
    assert records[-1]["payload"]["verified"] is True
    assert verify_records(records, ledger.signing_key.verify_key_hex).ok
    with pytest.raises(docker.errors.NotFound):
        docker_client.containers.get(container_id)


async def test_unknown_credential_rejected(stack):
    client, *_ = stack
    await client.post("/api/auth/login", json={"token": TOKEN})
    resp = await client.post(
        "/api/sessions",
        json={"mode": "agent", "task": "x", "credential_id": "does-not-exist"},
    )
    assert resp.status_code == 404
    direct = await client.post(
        "/api/sessions",
        json={"mode": "direct", "code": "print(1)", "credential_id": "does-not-exist"},
    )
    assert direct.status_code == 400
