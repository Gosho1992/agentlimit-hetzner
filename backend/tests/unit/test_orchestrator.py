"""P7 unit tests: orchestrator reservations, spend caps, fail-closed inference.

Uses the simulated runtime + a scripted adapter so F1/F8 semantics are proven on
Windows without Docker or a real LLM provider.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from backend.config import settings
from backend.evidence.ledger import EvidenceLedger, SigningKey
from backend.governance.thresholds import UsageCounters
from backend.inference.adapter import ErrorKind, InferenceError, InferenceResult, Usage
from backend.inference.pricing import estimate_cost
from backend.orchestrator import run_agent_session
from backend.runtime.fake import FakeRuntime
from backend.sessions import SessionManager


def make_result(text, prompt=100, completion=50, cost=None):
    return InferenceResult(
        text,
        Usage(prompt, completion),
        cost if cost is not None else estimate_cost("gpt-4o-mini", "openai", prompt, completion),
        "gpt-4o-mini",
        "openai",
        12.0,
    )


class ScriptedAdapter:
    model = "gpt-4o-mini"
    provider = "openai"

    def __init__(self, results):
        self.results = list(results)
        self.calls = 0

    async def complete(self, messages, max_tokens=512, temperature=0.2):
        self.calls += 1
        item = self.results.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


@pytest.fixture
async def stack(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "ledger_dir", str(tmp_path / "ledger"))
    monkeypatch.setattr(settings, "signing_key_path", str(tmp_path / "key"))
    key = SigningKey.load_or_create(settings.signing_key_file)
    ledger = EvidenceLedger(settings.ledger_path, key, settings.runtime_class)
    runtime = FakeRuntime()
    manager = SessionManager(runtime, ledger, settings)
    await manager.start()
    yield manager, runtime, ledger
    await manager.shutdown()


def wire(manager, adapter):
    manager.set_agent_runner(lambda mgr, rec: run_agent_session(mgr, rec, adapter))


async def wait_status(manager, sid, status, timeout=5.0):
    deadline = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < deadline:
        record = manager.get(sid)
        if record.status == status:
            return record
        await asyncio.sleep(0.02)
    raise AssertionError(f"session {sid} never reached {status} (is {manager.get(sid).status})")


async def test_agent_exec_then_finish_completes_clean(stack):
    manager, runtime, ledger = stack
    adapter = ScriptedAdapter([
        make_result(json.dumps({"action": "exec", "code": "print(2+2)"})),
        make_result(json.dumps({"action": "finish", "summary": "computed 4"})),
    ])
    wire(manager, adapter)
    record = await manager.create(mode="agent", role="operator", task="compute 2+2")
    final = await wait_status(manager, record.id, "COMPLETED")
    assert final.clean is True
    assert final.usage.tokens == 300
    assert runtime.exec_calls == ["print(2+2)"]
    events = [r["event_type"] for r in ledger.read(record.id)]
    assert events.count("inference_reserved") == 2
    assert events.count("inference_call") == 2
    assert "exec_result" in events and "session_completed" in events


async def test_401_is_inference_failed_never_clean(stack):
    manager, _, ledger = stack
    adapter = ScriptedAdapter([InferenceError(ErrorKind.AUTH, "bad key", 401)])
    wire(manager, adapter)
    record = await manager.create(mode="agent", role="operator", task="work")
    final = await wait_status(manager, record.id, "INFERENCE_FAILED")
    assert final.clean is False
    events = [r["event_type"] for r in ledger.read(record.id)]
    assert "session_inference_failed" in events
    assert "session_completed" not in events


async def test_429_exhausted_is_inference_failed(stack):
    manager, _, _ = stack
    adapter = ScriptedAdapter([InferenceError(ErrorKind.RATE_LIMIT, "429", 429)])
    wire(manager, adapter)
    record = await manager.create(mode="agent", role="operator", task="work")
    await wait_status(manager, record.id, "INFERENCE_FAILED")


async def test_timeout_is_inference_failed(stack):
    manager, _, _ = stack
    adapter = ScriptedAdapter([InferenceError(ErrorKind.TIMEOUT, "timed out")])
    wire(manager, adapter)
    record = await manager.create(mode="agent", role="operator", task="work")
    await wait_status(manager, record.id, "INFERENCE_FAILED")


async def test_spend_cap_reservation_kills_before_call(stack):
    manager, _, ledger = stack
    adapter = ScriptedAdapter([make_result(json.dumps({"action": "finish", "summary": "x"}))])
    wire(manager, adapter)
    record = await manager.create(
        mode="agent", role="operator", task="work", budget_overrides={"dollars": 1e-9}
    )
    await wait_status(manager, record.id, "BUDGET_EXCEEDED")
    assert adapter.calls == 0
    reservations = [r["payload"] for r in ledger.read(record.id) if r["event_type"] == "inference_reserved"]
    assert reservations and reservations[0]["rejected"] is True
    assert "session_budget_exceeded" in [r["event_type"] for r in ledger.read(record.id)]


async def test_revoked_during_call_discards_result(stack):
    manager, _, ledger = stack

    class SlowAdapter(ScriptedAdapter):
        async def complete(self, messages, max_tokens=512, temperature=0.2):
            await asyncio.sleep(0.2)
            return await super().complete(messages, max_tokens, temperature)

    adapter = SlowAdapter([make_result(json.dumps({"action": "finish", "summary": "late"}))])
    wire(manager, adapter)
    record = await manager.create(mode="agent", role="operator", task="work")
    await asyncio.sleep(0.05)
    await manager.kill(record.id, "operator kill during inference")
    final = await wait_status(manager, record.id, "KILLED")
    assert final.status != "COMPLETED"
    calls = [r["payload"] for r in ledger.read(record.id) if r["event_type"] == "inference_call"]
    assert calls and calls[-1].get("revoked") is True


async def test_malformed_action_gets_correction(stack):
    manager, _, _ = stack
    adapter = ScriptedAdapter([
        make_result("sure! here is some prose without json"),
        make_result(json.dumps({"action": "finish", "summary": "done"})),
    ])
    wire(manager, adapter)
    record = await manager.create(mode="agent", role="operator", task="work")
    await wait_status(manager, record.id, "COMPLETED")
    assert adapter.calls == 2


async def test_step_cap_fails_closed(stack):
    manager, _, _ = stack
    adapter = ScriptedAdapter(
        [make_result(json.dumps({"action": "exec", "code": "pass"})) for _ in range(20)]
    )
    wire(manager, adapter)
    record = await manager.create(mode="agent", role="operator", task="loop forever")
    final = await wait_status(manager, record.id, "FAILED", timeout=10)
    assert "step cap" in final.error
