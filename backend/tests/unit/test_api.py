"""P6 unit tests: auth + rate limit, lifecycle API, caps, SSE, evidence endpoints.

Runs entirely on Windows with the simulated runtime (no Docker daemon needed).
"""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from backend.api import auth as auth_mod
from backend.config import settings
from backend.evidence.ledger import EvidenceLedger, SigningKey
from backend.inference.adapter import LLMAdapter
from backend.main import create_app
from backend.runtime.base import ExecResult
from backend.runtime.fake import FakeRuntime
from backend.sessions import SessionManager

TOKEN = "t" * 32


@pytest.fixture
async def env(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "access_token", TOKEN)
    monkeypatch.setattr(settings, "guest_mode", True)
    monkeypatch.setattr(settings, "guest_max_concurrent_sessions", 1)
    monkeypatch.setattr(settings, "guest_max_sessions_per_hour", 5)
    monkeypatch.setattr(settings, "max_concurrent_sessions", 4)
    monkeypatch.setattr(settings, "ledger_dir", str(tmp_path / "ledger"))
    monkeypatch.setattr(settings, "signing_key_path", str(tmp_path / "key"))
    auth_mod._login_attempts.clear()

    key = SigningKey.load_or_create(settings.signing_key_file)
    ledger = EvidenceLedger(settings.ledger_path, key, settings.runtime_class)
    runtime = FakeRuntime()
    manager = SessionManager(runtime, ledger, settings)
    await manager.start()

    app = create_app()
    app.state.signing_key = key
    app.state.ledger = ledger
    app.state.adapter = LLMAdapter(settings)
    app.state.runtime = runtime
    app.state.manager = manager

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client, runtime, manager, ledger
    await manager.shutdown()


async def login(client):
    resp = await client.post("/api/auth/login", json={"token": TOKEN})
    assert resp.status_code == 200
    return resp


def block_exec(runtime, seconds=0.5):
    async def slow(handle, code, timeout):
        await asyncio.sleep(seconds)
        return ExecResult(0, "", "", seconds * 1000, False)

    runtime.exec_code = slow


async def wait_status(client, sid, status, timeout=3.0):
    deadline = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < deadline:
        resp = await client.get(f"/api/sessions/{sid}")
        if resp.json()["status"] == status:
            return resp.json()
        await asyncio.sleep(0.02)
    raise AssertionError(f"session {sid} never reached {status}")


async def test_health_and_defaults_ssot(env):
    client, *_ = env
    health = (await client.get("/health")).json()
    assert health["status"] == "ok" and health["profile"] == "hetzner_docker"
    defaults = (await client.get("/api/defaults")).json()
    assert defaults["budgets"]["cpu_seconds"] == settings.budget_cpu_seconds == 30
    assert defaults["ladder"]["KILL"] == 1.0
    assert defaults["runtime_label"] == "Hardened Docker (shared-kernel)"


async def test_login_sets_httponly_cookie_and_me(env):
    client, *_ = env
    resp = await login(client)
    assert "httponly" in resp.headers["set-cookie"].lower()
    me = (await client.get("/api/auth/me")).json()
    assert me["role"] == "operator"


async def test_login_wrong_token_401(env):
    client, *_ = env
    resp = await client.post("/api/auth/login", json={"token": "wrong"})
    assert resp.status_code == 401


async def test_login_rate_limited(env):
    client, *_ = env
    for _ in range(settings.login_rate_limit_per_minute):
        await client.post("/api/auth/login", json={"token": "wrong"})
    resp = await client.post("/api/auth/login", json={"token": TOKEN})
    assert resp.status_code == 429


async def test_guest_role_without_cookie(env):
    client, *_ = env
    me = (await client.get("/api/auth/me")).json()
    assert me["role"] == "guest"
    assert me["caps"]["max_concurrent_sessions"] == 1


async def test_direct_session_completes_clean_with_evidence(env):
    client, runtime, manager, ledger = env
    resp = await client.post("/api/sessions", json={"mode": "direct", "code": "print(1)"})
    assert resp.status_code == 200
    sid = resp.json()["id"]
    final = await wait_status(client, sid, "COMPLETED")
    assert final["clean"] is True
    assert final["runtime_class"] == "simulated"
    events = [r["event_type"] for r in ledger.read(sid)]
    assert events[0] == "session_created"
    assert "exec_result" in events and "session_completed" in events
    assert events[-1] == "termination_verification"
    evidence = (await client.get(f"/api/sessions/{sid}/evidence")).json()
    assert evidence["verification"]["ok"] is True
    assert evidence["runtime_class"] == settings.runtime_class


async def test_guest_concurrent_cap_429(env):
    client, runtime, *_ = env
    block_exec(runtime)
    r1 = await client.post("/api/sessions", json={"mode": "direct", "code": "x"})
    assert r1.status_code == 200
    r2 = await client.post("/api/sessions", json={"mode": "direct", "code": "y"})
    assert r2.status_code == 429


async def test_pause_resume_kill_lifecycle(env):
    client, runtime, manager, ledger = env
    await login(client)
    block_exec(runtime, seconds=5)
    sid = (await client.post("/api/sessions", json={"mode": "direct", "code": "x"})).json()["id"]
    paused = (await client.post(f"/api/sessions/{sid}/pause")).json()
    assert paused["status"] == "PAUSED"
    resumed = (await client.post(f"/api/sessions/{sid}/resume")).json()
    assert resumed["status"] == "RUNNING"
    killed = (await client.post(f"/api/sessions/{sid}/kill", json={"reason": "test"})).json()
    assert killed["status"] == "KILLED"
    events = [r["event_type"] for r in ledger.read(sid)]
    assert "pause" in events and "resume" in events
    assert "session_killed" in events and events[-1] == "termination_verification"
    proof = ledger.read(sid)[-1]["payload"]
    assert proof["verified"] is True


async def test_guest_cannot_kill(env):
    client, runtime, *_ = env
    block_exec(runtime)
    sid = (await client.post("/api/sessions", json={"mode": "direct", "code": "x"})).json()["id"]
    resp = await client.post(f"/api/sessions/{sid}/kill")
    assert resp.status_code == 403


async def test_resume_nonpaused_409(env):
    client, runtime, *_ = env
    await login(client)
    block_exec(runtime)
    sid = (await client.post("/api/sessions", json={"mode": "direct", "code": "x"})).json()["id"]
    resp = await client.post(f"/api/sessions/{sid}/resume")
    assert resp.status_code == 409


async def test_unknown_session_404(env):
    client, *_ = env
    assert (await client.get("/api/sessions/nope")).status_code == 404


async def test_sse_stream_emits_state(env):
    client, runtime, *_ = env
    block_exec(runtime)
    sid = (await client.post("/api/sessions", json={"mode": "direct", "code": "x"})).json()["id"]
    async with client.stream("GET", f"/api/sessions/{sid}/events") as resp:
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")
        first_data = None
        async for line in resp.aiter_lines():
            if line.startswith("data: "):
                first_data = json.loads(line[len("data: "):])
                break
        assert first_data["id"] == sid


async def test_tamper_demo_detects_and_spares_original(env):
    client, runtime, manager, ledger = env
    await login(client)
    sid = (await client.post("/api/sessions", json={"mode": "direct", "code": "print(1)"})).json()["id"]
    await wait_status(client, sid, "COMPLETED")
    resp = await client.post("/api/evidence/tamper-demo")
    assert resp.status_code == 200
    body = resp.json()
    assert body["tampered"] is True
    assert body["detected"] is True
    assert body["original_intact"] is True


async def test_agent_mode_requires_orchestrator_503(env):
    client, *_ = env
    resp = await client.post("/api/sessions", json={"mode": "agent", "task": "do work"})
    assert resp.status_code == 503


async def test_direct_requires_code_400(env):
    client, *_ = env
    resp = await client.post("/api/sessions", json={"mode": "direct", "code": "  "})
    assert resp.status_code == 400


async def test_finish_defers_to_governor_mid_kill(env):
    client, runtime, manager, ledger = env
    block_exec(runtime)
    sid = (await client.post("/api/sessions", json={"mode": "direct", "code": "x"})).json()["id"]
    record = manager.get(sid)
    record.governor.kill_in_progress = True
    await manager.finish(record, "FAILED", clean=False, error="race")
    assert record.status == "RUNNING"
    assert "session_failed" not in [e["event_type"] for e in ledger.read(sid)]
    record.governor.kill_in_progress = False
    await manager.kill(sid, "test cleanup")
    assert manager.get(sid).status == "KILLED"
