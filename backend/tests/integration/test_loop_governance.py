"""P11 real-Docker loop governance: detector -> ledger -> enforcement.

Uses a scripted (fake) provider so no external LLM or API key is needed.
Proves: medium-confidence RECOMMEND, high-confidence THROTTLE->PAUSE order,
hard-stop KILL with state AGENT_STUCK + verified termination, and BUDGET_EXCEEDED
winning when the spend cap hits during a loop (both events in the ledger).
"""
from __future__ import annotations

import asyncio
import json

import docker.errors
import pytest

from backend.config import settings
from backend.evidence.ledger import EvidenceLedger, SigningKey
from backend.evidence.verifier import verify_records
from backend.inference.adapter import InferenceResult, Usage
from backend.orchestrator import run_agent_session
from backend.runtime.hetzner_docker import HardenedDockerRuntime
from backend.sessions import SessionManager
from backend.tests.integration.conftest import DOCKER_SKIP_REASON, docker_available

pytestmark = pytest.mark.skipif(not docker_available(), reason=DOCKER_SKIP_REASON)


@pytest.fixture
async def stack(tmp_path, monkeypatch, docker_client):
    monkeypatch.setattr(settings, "ledger_dir", str(tmp_path / "ledger"))
    monkeypatch.setattr(settings, "signing_key_path", str(tmp_path / "key"))
    key = SigningKey.load_or_create(settings.signing_key_file)
    ledger = EvidenceLedger(settings.ledger_path, key, settings.runtime_class)
    runtime = HardenedDockerRuntime(settings, client=docker_client)
    manager = SessionManager(runtime, ledger, settings)
    await manager.start()
    yield runtime, ledger, manager
    await manager.shutdown()


class LoopAdapter:
    """Fake provider: keeps returning exec actions so the agent loops."""

    model = "gpt-4o-mini"
    provider = "openai"

    def __init__(self, codes=None, cost=0.0001):
        self.codes = codes or ["print(1)"]
        self.cost = cost
        self.calls = 0

    async def complete(self, messages, max_tokens=512, temperature=0.2):
        code = self.codes[self.calls % len(self.codes)]
        self.calls += 1
        return InferenceResult(
            json.dumps({"action": "exec", "code": code}),
            Usage(100, 50), self.cost, self.model, self.provider, 10.0,
        )


async def wait_for(manager, sid, predicate, timeout=120):
    deadline = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < deadline:
        record = manager.get(sid)
        if predicate(record):
            return record
        await asyncio.sleep(0.1)
    raise AssertionError(f"session {sid} condition not met (status={manager.get(sid).status})")


def interventions(ledger, sid):
    # PAUSE/RESUME land as their own ledger event types (SPEC §7); both carry
    # the full InterventionRecord payload with requested/applied/verified.
    return [
        e["payload"] for e in ledger.read(sid)
        if e["event_type"] in ("intervention", "pause", "resume")
    ]


async def test_medium_confidence_loop_recommends(stack, docker_client, monkeypatch):
    runtime, ledger, manager = stack
    monkeypatch.setattr(settings, "loop_stall_seconds", 0.5)
    monkeypatch.setattr(settings, "loop_hard_stop_seconds", 300.0)
    monkeypatch.setattr(settings, "pause_grace_seconds", 300.0)
    # Three distinct args cycling (no repetition, no two-signature ping-pong) but
    # identical results and no state change -> no_progress alone, capped at 0.7
    # -> RECOMMEND.
    adapter = LoopAdapter(codes=["print(1)", "print(1) ", "print(1)  "])
    manager.set_agent_runner(lambda mgr, rec: run_agent_session(mgr, rec, adapter))
    record = await manager.create(mode="agent", role="operator", task="loop gently")
    await wait_for(
        manager, record.id,
        lambda r: any(
            i["level"] == "RECOMMEND" and "Loop detected" in i["reason"]
            for i in interventions(ledger, r.id)
        ),
    )
    events = ledger.read(record.id)
    assert any(e["event_type"] == "loop_detected" for e in events)
    recommend = next(
        i for i in interventions(ledger, record.id)
        if i["level"] == "RECOMMEND" and "Loop detected" in i["reason"]
    )
    assert recommend["requested"] and recommend["applied"] and recommend["verified"]
    assert "no_progress" in recommend["reason"]
    assert verify_records(events, ledger.signing_key.verify_key_hex).ok


async def test_high_confidence_loop_throttles_then_pauses(stack, docker_client, monkeypatch):
    runtime, ledger, manager = stack
    monkeypatch.setattr(settings, "loop_stall_seconds", 300.0)
    monkeypatch.setattr(settings, "loop_hard_stop_seconds", 300.0)
    monkeypatch.setattr(settings, "pause_grace_seconds", 300.0)
    adapter = LoopAdapter()  # identical execute_code steps -> high_impact repetition
    manager.set_agent_runner(lambda mgr, rec: run_agent_session(mgr, rec, adapter))
    record = await manager.create(mode="agent", role="operator", task="loop hard")

    def paused(r):
        levels = [i["level"] for i in interventions(ledger, r.id)]
        return "THROTTLE" in levels and "PAUSE" in levels

    await wait_for(manager, record.id, paused)
    levels = [i["level"] for i in interventions(ledger, record.id)]
    assert levels.index("THROTTLE") < levels.index("PAUSE")
    assert any(e["event_type"] == "loop_detected" for e in ledger.read(record.id))
    assert verify_records(ledger.read(record.id), ledger.signing_key.verify_key_hex).ok


async def test_hard_stop_stall_kills_agent_stuck(stack, docker_client, monkeypatch):
    runtime, ledger, manager = stack
    monkeypatch.setattr(settings, "loop_stall_seconds", 0.5)
    monkeypatch.setattr(settings, "loop_hard_stop_seconds", 2.0)
    monkeypatch.setattr(settings, "pause_grace_seconds", 300.0)
    adapter = LoopAdapter()
    manager.set_agent_runner(lambda mgr, rec: run_agent_session(mgr, rec, adapter))
    record = await manager.create(mode="agent", role="operator", task="never progress")
    final = await wait_for(manager, record.id, lambda r: r.status == "AGENT_STUCK")
    # record.status flips before the governor finishes _apply (terminated event
    # lands one awaited step later) — wait for full termination before asserting.
    deadline = asyncio.get_event_loop().time() + 10
    while not final.termination_verified and asyncio.get_event_loop().time() < deadline:
        await asyncio.sleep(0.05)
    assert final.clean is False
    events = ledger.read(record.id)
    types = [e["event_type"] for e in events]
    assert "session_agent_stuck" in types
    stuck = next(e["payload"] for e in events if e["event_type"] == "session_agent_stuck")
    assert "AGENT_STUCK" in stuck["reason"]
    assert "session_completed" not in types
    assert types[-1] == "termination_verification"
    assert events[-1]["payload"]["verified"] is True
    assert verify_records(events, ledger.signing_key.verify_key_hex).ok
    with pytest.raises(docker.errors.NotFound):
        docker_client.containers.get(record.handle.container_id)


async def test_budget_hit_during_loop_budget_exceeded_wins(stack, docker_client, monkeypatch):
    runtime, ledger, manager = stack
    monkeypatch.setattr(settings, "loop_stall_seconds", 300.0)
    monkeypatch.setattr(settings, "loop_hard_stop_seconds", 300.0)
    monkeypatch.setattr(settings, "pause_grace_seconds", 300.0)
    # Two calls commit $0.02; the third reservation exceeds the $0.0205 cap.
    adapter = LoopAdapter(cost=0.01)
    manager.set_agent_runner(lambda mgr, rec: run_agent_session(mgr, rec, adapter))
    record = await manager.create(
        mode="agent", role="operator", task="loop until broke",
        budget_overrides={"dollars": 0.0205},
    )
    final = await wait_for(manager, record.id, lambda r: r.status == "BUDGET_EXCEEDED")
    assert final.clean is False
    assert adapter.calls == 2
    events = ledger.read(record.id)
    types = [e["event_type"] for e in events]
    assert "loop_detected" in types          # loop signal present
    assert "session_budget_exceeded" in types  # budget end-state wins
    assert "session_agent_stuck" not in types
    assert types[-1] == "termination_verification"
    assert events[-1]["payload"]["verified"] is True
    assert verify_records(events, ledger.signing_key.verify_key_hex).ok
    with pytest.raises(docker.errors.NotFound):
        docker_client.containers.get(record.handle.container_id)