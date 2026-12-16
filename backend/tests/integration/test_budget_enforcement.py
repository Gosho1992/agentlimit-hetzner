"""P13 real-Docker budget enforcement: envelopes gate real agent sessions.

Fake provider (local stub) returns a fixed usage block priced via the registry
(claude-opus-4-1: $15/$75 per Mtok -> $0.045 per 500+500 call). Proves:
session envelope stops the agent at BUDGET_EXCEEDED with spend under the cap;
a shared credential envelope bounds aggregate spend across concurrent sessions;
budget exceed during an active loop wins over AGENT_STUCK with both signals in
the ledger.
"""
from __future__ import annotations

import asyncio
import json

import docker.errors
import httpx
import pytest
from fastapi import FastAPI

from backend.api import auth as auth_mod
from backend.api import budgets as budgets_api
from backend.api import credentials as credentials_api
from backend.api import evidence as evidence_api
from backend.api import sessions as sessions_api
from backend.budgets.envelopes import BudgetEnvelope, BudgetManager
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
KEY = "sk-budget-e2e-" + "d" * 32 + "5x3y"
MODEL = "claude-opus-4-1"
CALL_COST = 0.045  # (500*15 + 500*75) / 1e6


class BudgetStub:
    """Anthropic-compatible fake provider: always exec, fixed 500/500 usage.

    codes: optional code cycle (identical results + distinct args drive the
    no_progress loop detector). delay: per-response pacing. gate: when set,
    the FIRST response waits for it (lets tests install a session envelope
    before the first call reconciles).
    """

    def __init__(self):
        self.calls = 0
        self.codes: list[str] | None = None
        self.delay = 0.0
        self.gate: asyncio.Event | None = None
        self._server: asyncio.AbstractServer | None = None
        self.port = 0

    async def _handle(self, reader, writer):
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            length = 0
            for line in head.decode("latin-1").split("\r\n"):
                if line.lower().startswith("content-length:"):
                    length = int(line.split(":", 1)[1].strip())
            if length:
                await reader.readexactly(length)
            self.calls += 1
            if self.calls == 1 and self.gate is not None:
                await self.gate.wait()
            if self.delay:
                await asyncio.sleep(self.delay)
            if self.codes:
                code = self.codes[(self.calls - 1) % len(self.codes)]
            else:
                code = f"print({self.calls})"
            content = json.dumps({"action": "exec", "code": code})
            body = json.dumps(
                {
                    "content": [{"type": "text", "text": content}],
                    "usage": {"input_tokens": 500, "output_tokens": 500},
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
        return f"http://127.0.0.1:{self.port}"


@pytest.fixture
async def stack(tmp_path, monkeypatch, docker_client):
    monkeypatch.setattr(settings, "access_token", TOKEN)
    monkeypatch.setattr(settings, "guest_mode", False)
    monkeypatch.setattr(settings, "ledger_dir", str(tmp_path / "ledger"))
    monkeypatch.setattr(settings, "signing_key_path", str(tmp_path / "key"))
    monkeypatch.setattr(settings, "master_key_path", str(tmp_path / "master.key"))
    monkeypatch.setattr(settings, "vault_db_path", str(tmp_path / "vault.db"))
    monkeypatch.setattr(settings, "usage_db_path", str(tmp_path / "usage.db"))
    monkeypatch.setattr(settings, "budgets_db_path", str(tmp_path / "budgets.db"))
    monkeypatch.setattr(settings, "loop_stall_seconds", 300.0)
    monkeypatch.setattr(settings, "loop_hard_stop_seconds", 300.0)
    monkeypatch.setattr(settings, "pause_grace_seconds", 300.0)
    auth_mod._login_attempts.clear()

    stub = BudgetStub()
    await stub.start()
    monkeypatch.setattr(settings, "llm_base_url", stub.base_url)

    key = SigningKey.load_or_create(settings.signing_key_file)
    ledger = EvidenceLedger(settings.ledger_path, key, settings.runtime_class)
    runtime = HardenedDockerRuntime(settings, client=docker_client)
    vault = CredentialVault(settings.vault_db_file, settings.master_key_file, settings)
    usage_db = UsageDB(settings.usage_db_file)
    budgets = BudgetManager(settings.budgets_db_file, ledger=ledger, cfg=settings)
    gateway = InferenceGateway(vault, usage_db, settings, budget_manager=budgets)
    manager = SessionManager(runtime, ledger, settings, budgets=budgets)
    adapter = LLMAdapter(settings)
    manager.set_agent_runner(lambda mgr, rec: run_agent_session(mgr, rec, adapter, gateway))
    await manager.start()

    app = FastAPI()
    for module in (auth_mod, sessions_api, credentials_api, budgets_api, evidence_api):
        app.include_router(module.router)
    app.state.ledger = ledger
    app.state.manager = manager
    app.state.vault = vault
    app.state.usage_db = usage_db
    app.state.budgets = budgets
    app.state.gateway = gateway

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client, stub, ledger, manager, usage_db, budgets
    await manager.shutdown()
    await gateway.aclose()
    await stub.stop()


async def login(client):
    assert (await client.post("/api/auth/login", json={"token": TOKEN})).status_code == 200


async def store_credential(client) -> str:
    stored = await client.post(
        "/api/credentials",
        json={"provider": "anthropic", "label": "budget-e2e", "api_key": KEY, "models": [MODEL]},
    )
    assert stored.status_code == 200
    return stored.json()["id"]


async def wait_terminal(client, sid, timeout=120):
    deadline = asyncio.get_event_loop().time() + timeout
    terminal = {"KILLED", "COMPLETED", "INFERENCE_FAILED", "FAILED", "AGENT_STUCK", "BUDGET_EXCEEDED"}
    while asyncio.get_event_loop().time() < deadline:
        body = (await client.get(f"/api/sessions/{sid}")).json()
        if body["status"] in terminal:
            return body
        await asyncio.sleep(0.1)
    raise AssertionError(f"session {sid} never became terminal")


def assert_verified_budget_ledger(ledger, sid):
    records = ledger.read(sid)
    types = [r["event_type"] for r in records]
    assert "budget_exceeded" in types
    assert "session_budget_exceeded" in types
    assert "session_agent_stuck" not in types
    assert types[-1] == "termination_verification"
    assert records[-1]["payload"]["verified"] is True
    assert verify_records(records, ledger.signing_key.verify_key_hex).ok
    return records


async def test_session_envelope_stops_agent_under_cap(stack, docker_client):
    client, stub, ledger, manager, usage_db, budgets = stack
    await login(client)
    credential_id = await store_credential(client)
    # The sid only exists after create; hold the first provider response until
    # the session envelope is installed so every later reservation sees it.
    stub.gate = asyncio.Event()
    created = await client.post(
        "/api/sessions",
        json={"mode": "agent", "task": "loop until budget stops you", "credential_id": credential_id},
    )
    assert created.status_code == 200
    sid = created.json()["id"]
    envelope = await client.post(
        "/api/budgets", json={"scope": "session", "scope_id": sid, "max_cost_usd": 0.10}
    )
    assert envelope.status_code == 200
    stub.gate.set()

    final = await wait_terminal(client, sid)
    assert final["status"] == "BUDGET_EXCEEDED"
    assert final["clean"] is False
    # The first call may predate the envelope; every later call is bounded, so
    # at most two provider calls fit under $0.10 at $0.045 each.
    assert stub.calls in (1, 2)
    records = assert_verified_budget_ledger(ledger, sid)
    exceeded = next(r["payload"] for r in records if r["event_type"] == "budget_exceeded")
    assert exceeded["scope"] == "session" and exceeded["scope_id"] == sid
    spend = sum(
        r["payload"]["cost_usd"] for r in records
        if r["event_type"] == "inference_call" and r["payload"].get("ok")
    )
    assert spend <= 0.10
    row = next(r for r in await usage_db.by_session() if r["session_id"] == sid)
    assert row["cost_usd"] == pytest.approx(CALL_COST * stub.calls)
    with pytest.raises(docker.errors.NotFound):
        docker_client.containers.get(manager.get(sid).handle.container_id)


async def test_credential_envelope_bounds_three_concurrent_sessions(stack, docker_client):
    client, stub, ledger, manager, usage_db, budgets = stack
    await login(client)
    credential_id = await store_credential(client)
    envelope = await client.post(
        "/api/budgets",
        json={"scope": "credential", "scope_id": credential_id, "max_cost_usd": 0.50},
    )
    assert envelope.status_code == 200
    sids = []
    for i in range(3):
        created = await client.post(
            "/api/sessions",
            json={"mode": "agent", "task": f"loop {i}", "credential_id": credential_id},
        )
        assert created.status_code == 200
        sids.append(created.json()["id"])

    finals = [await wait_terminal(client, sid) for sid in sids]
    assert all(f["status"] == "BUDGET_EXCEEDED" for f in finals)
    assert any(f["status"] == "BUDGET_EXCEEDED" for f in finals)
    for sid in sids:
        assert_verified_budget_ledger(ledger, sid)
        with pytest.raises(docker.errors.NotFound):
            docker_client.containers.get(manager.get(sid).handle.container_id)

    aggregate = sum(r["cost_usd"] for r in await usage_db.by_session())
    assert aggregate <= 0.50
    assert aggregate == pytest.approx(CALL_COST * stub.calls)
    status = await budgets.get_status("credential", credential_id)
    assert status["used"]["cost_usd"] <= 0.50
    assert status["pending"]["cost_usd"] == 0.0
    assert stub.calls >= 3  # all three sessions got at least one call in


async def test_budget_exceed_during_loop_wins_over_agent_stuck(stack, docker_client, monkeypatch):
    client, stub, ledger, manager, usage_db, budgets = stack
    monkeypatch.setattr(settings, "loop_stall_seconds", 0.5)
    # Distinct args, identical results -> no_progress stall (RECOMMEND only,
    # no enforcement); pacing guarantees the detector fires before the budget.
    stub.codes = ["print(1)", "print(1) ", "print(1)  "]
    # stall_since starts at the first no-change action: 0.6s pacing makes the
    # 0.5s stall threshold fire on action 2 even if only two calls fit.
    stub.delay = 0.6
    stub.gate = asyncio.Event()
    await login(client)
    credential_id = await store_credential(client)
    created = await client.post(
        "/api/sessions",
        json={"mode": "agent", "task": "loop until broke", "credential_id": credential_id},
    )
    sid = created.json()["id"]
    # $0.20 fits >= 3 calls ($0.045 each) in every ordering. Action 1 always
    # state-changes, so the stall clock starts at action 2 and the detector
    # fires on action 3 — before the next reservation exceeds the envelope.
    await client.post(
        "/api/budgets", json={"scope": "session", "scope_id": sid, "max_cost_usd": 0.20}
    )
    stub.gate.set()
    final = await wait_terminal(client, sid)
    assert final["status"] == "BUDGET_EXCEEDED"
    records = assert_verified_budget_ledger(ledger, sid)
    types = [r["event_type"] for r in records]
    assert "loop_detected" in types  # loop signal present while the budget won
    assert "session_killed" not in types
    spend = sum(
        r["payload"]["cost_usd"] for r in records
        if r["event_type"] == "inference_call" and r["payload"].get("ok")
    )
    assert spend <= 0.20
    assert stub.calls in (3, 4)  # first call may predate the envelope
