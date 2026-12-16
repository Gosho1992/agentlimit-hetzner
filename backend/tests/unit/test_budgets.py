"""P13 unit tests: atomic reservations, envelopes, engine-tick enforcement.

No Docker needed. Gateway paths use an httpx MockTransport fake provider; the
wall-clock/step path drives Governor._tick directly with a fake clock.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone

import httpx
import pytest
from fastapi import FastAPI

from backend.api import auth as auth_mod
from backend.api import budgets as budgets_api
from backend.budgets.envelopes import (
    BudgetEnvelope,
    BudgetExceededError,
    BudgetManager,
)
from backend.config import settings
from backend.credentials.vault import CredentialVault
from backend.evidence.ledger import EvidenceLedger, SigningKey
from backend.governance.engine import Governor
from backend.governance.thresholds import Budgets, UsageCounters
from backend.inference.adapter import InferenceError
from backend.inference.gateway import InferenceGateway
from backend.inference.usage import UsageDB
from backend.runtime.fake import FakeRuntime

TOKEN = "t" * 32
KEY = "sk-test-p13-" + "c" * 32 + "qwer"


def pinned_cfg():
    return settings.model_copy(
        update={
            "llm_provider": "openai", "llm_base_url": "", "llm_api_key": "",
            "llm_model": "", "llm_max_retries": 0,
        }
    )


@pytest.fixture
def manager(tmp_path):
    return BudgetManager(tmp_path / "budgets.db", cfg=pinned_cfg())


def ctx(session_id="s1", credential_id="c1", user_id="u1"):
    return {"session_id": session_id, "credential_id": credential_id, "user_id": user_id}


async def test_reserve_success_pending_then_usage(manager):
    await manager.upsert_envelope(
        BudgetEnvelope("session", "s1", max_tokens=10_000, max_cost_usd=1.0)
    )
    result = await manager.check_and_reserve(ctx(), 1000, 0.2)
    assert result.exceeded is False and result.reservation_id
    status = await manager.get_status("session", "s1")
    assert status["pending"]["cost_usd"] == pytest.approx(0.2)
    assert status["pending"]["tokens"] == 1000
    assert status["used"]["cost_usd"] == 0.0
    await manager.reconcile(result.reservation_id, 800, 0.15)
    status = await manager.get_status("session", "s1")
    assert status["pending"]["cost_usd"] == 0.0
    assert status["used"]["tokens"] == 800
    assert status["used"]["cost_usd"] == pytest.approx(0.15)
    assert status["used"]["requests"] == 1
    assert status["available"]["cost_usd"] == pytest.approx(0.85)


async def test_exceed_names_tightest_envelope_no_provider_call(manager, tmp_path):
    await manager.upsert_envelope(BudgetEnvelope("session", "s1", max_cost_usd=0.0001))
    await manager.upsert_envelope(BudgetEnvelope("global", "global", max_cost_usd=100.0))
    vault = CredentialVault(tmp_path / "vault.db", tmp_path / "master.key", pinned_cfg())
    credential_id = await vault.store_credential("openai", "k", KEY)
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"choices": [{"message": {"content": "x"}}], "usage": {}})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    usage_db = UsageDB(tmp_path / "usage.db")
    gateway = InferenceGateway(vault, usage_db, pinned_cfg(), client=client, budget_manager=manager)
    with pytest.raises(BudgetExceededError) as excinfo:
        await gateway.call("s1", credential_id, [{"role": "user", "content": "hi"}])
    assert excinfo.value.envelope.scope == "session"
    assert excinfo.value.envelope.scope_id == "s1"
    assert calls == []  # fail closed BEFORE any provider call
    assert (await usage_db.summary())["records"] == 0
    status = await manager.get_status("session", "s1")
    assert status["pending"]["requests"] == 0
    await client.aclose()


async def test_concurrency_ten_reservations_exactly_six_succeed(manager):
    await manager.upsert_envelope(BudgetEnvelope("global", "global", max_cost_usd=1.00))
    results = await asyncio.gather(
        *[
            manager.check_and_reserve(ctx(session_id=f"s{i}"), 100, 0.15)
            for i in range(10)
        ]
    )
    succeeded = [r for r in results if not r.exceeded]
    exceeded = [r for r in results if r.exceeded]
    assert len(succeeded) == 6
    assert len(exceeded) == 4
    assert all(r.envelope.scope == "global" for r in exceeded)
    status = await manager.get_status("global", "global")
    total = status["used"]["cost_usd"] + status["pending"]["cost_usd"]
    assert total <= 1.00
    assert status["pending"]["cost_usd"] == pytest.approx(0.90)


async def test_release_on_failure_leaves_usage_untouched(manager, tmp_path):
    await manager.upsert_envelope(BudgetEnvelope("session", "s1", max_cost_usd=1.0))
    vault = CredentialVault(tmp_path / "vault.db", tmp_path / "master.key", pinned_cfg())
    credential_id = await vault.store_credential("openai", "k", KEY)

    def handler(request):
        return httpx.Response(401, json={"error": {"message": "no"}})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    usage_db = UsageDB(tmp_path / "usage.db")
    gateway = InferenceGateway(vault, usage_db, pinned_cfg(), client=client, budget_manager=manager)
    with pytest.raises(InferenceError):
        await gateway.call("s1", credential_id, [{"role": "user", "content": "hi"}])
    status = await manager.get_status("session", "s1")
    assert status["pending"]["cost_usd"] == 0.0
    assert status["used"]["cost_usd"] == 0.0
    assert status["used"]["requests"] == 0
    assert (await usage_db.summary())["records"] == 1  # failed attempt still metered
    await client.aclose()


async def test_multi_envelope_reconcile_decrements_all(manager):
    await manager.upsert_envelope(BudgetEnvelope("session", "s1", max_cost_usd=1.0))
    await manager.upsert_envelope(BudgetEnvelope("credential", "c1", max_cost_usd=2.0))
    await manager.upsert_envelope(BudgetEnvelope("global", "global", max_cost_usd=5.0))
    result = await manager.check_and_reserve(ctx(), 500, 0.3)
    assert not result.exceeded
    for scope, scope_id in (("session", "s1"), ("credential", "c1"), ("global", "global")):
        status = await manager.get_status(scope, scope_id)
        assert status["pending"]["cost_usd"] == pytest.approx(0.3)
    await manager.reconcile(result.reservation_id, 400, 0.25)
    for scope, scope_id, limit in (
        ("session", "s1", 1.0), ("credential", "c1", 2.0), ("global", "global", 5.0)
    ):
        status = await manager.get_status(scope, scope_id)
        assert status["used"]["tokens"] == 400
        assert status["used"]["cost_usd"] == pytest.approx(0.25)
        assert status["used"]["requests"] == 1
        assert status["pending"]["cost_usd"] == 0.0
        assert status["available"]["cost_usd"] == pytest.approx(limit - 0.25)


async def _tick_governor(manager, envelope, clock, steps):
    runtime = FakeRuntime()
    handle = await runtime.create(runtime.build_spec("s1"))
    handle.wall_seconds = lambda: clock["wall"]
    events: list[tuple[str, dict]] = []

    async def record_event(event_type, payload):
        events.append((event_type, payload))

    governor = Governor(
        session_id="s1", runtime=runtime, handle=handle,
        budgets=Budgets.from_settings(settings), usage_source=lambda: UsageCounters(),
        record_event=record_event, cfg=settings,
        budget_manager=manager, session_ctx=ctx(), steps_source=lambda: steps["n"],
    )
    await manager.upsert_envelope(envelope)
    return governor, events


async def test_wall_clock_limit_enforced_by_engine_tick(manager):
    clock, steps = {"wall": 0.5}, {"n": 1}
    governor, events = await _tick_governor(
        manager, BudgetEnvelope("session", "s1", max_wall_clock_seconds=1.0), clock, steps
    )
    await governor._tick()
    assert not governor.finished
    clock["wall"] = 1.5
    await governor._tick()
    assert governor.finished and governor.status == "BUDGET_EXCEEDED"
    types = [t for t, _ in events]
    assert "budget_exceeded" in types
    kill = next(p for t, p in events if t == "intervention" and p["level"] == "KILL")
    assert kill["terminal_state"] == "BUDGET_EXCEEDED"
    exceeded = next(p for t, p in events if t == "budget_exceeded")
    assert exceeded["scope"] == "session" and exceeded["wall_seconds"] == 1.5


async def test_agent_steps_limit_enforced_by_engine_tick(manager):
    clock, steps = {"wall": 0.5}, {"n": 3}
    governor, events = await _tick_governor(
        manager, BudgetEnvelope("session", "s1", max_agent_steps=3), clock, steps
    )
    await governor._tick()
    assert not governor.finished
    steps["n"] = 4
    await governor._tick()
    assert governor.finished and governor.status == "BUDGET_EXCEEDED"
    exceeded = next(p for t, p in events if t == "budget_exceeded")
    assert exceeded["steps"] == 4 and exceeded["max_agent_steps"] == 3


async def test_forecast_exhaustion_math(manager):
    await manager.upsert_envelope(BudgetEnvelope("session", "s1", max_cost_usd=1.0))
    result = await manager.check_and_reserve(ctx(), 100, 0.4)
    await manager.reconcile(result.reservation_id, 100, 0.4)
    forecast = await manager.forecast_exhaustion("session", "s1", burn_rate=0.1)
    assert forecast is not None
    seconds = (forecast - datetime.now(timezone.utc)).total_seconds()
    assert 5.5 <= seconds <= 6.5  # (1.0 - 0.4) / 0.1 = 6s
    assert await manager.forecast_exhaustion("session", "s1", burn_rate=0.0) is None
    await manager.upsert_envelope(BudgetEnvelope("session", "s2", max_tokens=100))
    assert await manager.forecast_exhaustion("session", "s2", burn_rate=0.1) is None


async def test_overage_recorded_as_ledger_event(manager, tmp_path):
    key = SigningKey.load_or_create(tmp_path / "key")
    ledger = EvidenceLedger(tmp_path / "ledger", key, "simulated")
    manager._ledger = ledger
    await manager.upsert_envelope(BudgetEnvelope("session", "s1", max_cost_usd=1.0))
    result = await manager.check_and_reserve(ctx(), 100, 0.01)
    await manager.reconcile(result.reservation_id, 200, 0.02)
    events = ledger.read("s1")
    overage = next(e for e in events if e["event_type"] == "budget_overage")
    assert overage["payload"]["severity"] == "warn"
    assert overage["payload"]["actual_tokens"] == 200
    assert overage["payload"]["reserved_tokens"] == 100


async def test_expired_reservation_frees_capacity(manager):
    await manager.upsert_envelope(BudgetEnvelope("session", "s1", max_cost_usd=1.0))
    first = await manager.check_and_reserve(ctx(), 100, 0.9, ttl_seconds=0.0)
    assert not first.exceeded
    second = await manager.check_and_reserve(ctx(), 100, 0.9)
    assert not second.exceeded  # first reservation expired and was purged


@pytest.fixture
async def api(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "access_token", TOKEN)
    monkeypatch.setattr(settings, "guest_mode", False)
    auth_mod._login_attempts.clear()
    manager = BudgetManager(tmp_path / "budgets.db", cfg=pinned_cfg())
    app = FastAPI()
    app.include_router(auth_mod.router)
    app.include_router(budgets_api.router)
    app.state.budgets = manager
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client, manager


async def test_api_envelope_crud_status_usage(api):
    client, manager = api
    assert (await client.get("/api/budgets")).status_code == 401
    login = await client.post("/api/auth/login", json={"token": TOKEN})
    assert login.status_code == 200
    created = await client.post(
        "/api/budgets",
        json={"scope": "credential", "scope_id": "c1", "max_cost_usd": 0.5, "max_requests": 10},
    )
    assert created.status_code == 200
    assert created.json()["max_cost_usd"] == 0.5
    listed = await client.get("/api/budgets")
    assert len(listed.json()) == 1
    result = await manager.check_and_reserve(ctx(), 100, 0.2)
    status = (await client.get("/api/budgets/status")).json()
    assert status[0]["pending"]["cost_usd"] == pytest.approx(0.2)
    assert status[0]["available"]["cost_usd"] == pytest.approx(0.3)
    await manager.reconcile(result.reservation_id, 90, 0.15)
    usage = (await client.get("/api/budgets/credential/c1/usage")).json()
    assert usage["used"]["requests"] == 1
    assert len(usage["history"]) == 1
    assert usage["reservations"] == []
    deleted = await client.delete("/api/budgets/credential/c1")
    assert deleted.status_code == 200
    assert (await client.delete("/api/budgets/credential/c1")).status_code == 404
    assert (await client.get("/api/budgets/credential/c1/usage")).status_code == 404
