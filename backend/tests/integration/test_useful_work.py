"""P7 real-Docker end-to-end useful-work sessions.

Direct mode needs NO LLM (F7). The agent-mode variant uses a scripted adapter so
the orchestrator path is exercised on a real hardened container without external
API keys. Both assert containment, evidence integrity, and verified cleanup.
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

USEFUL_CODE = """
import json
def primes(n):
    sieve = [True] * (n + 1)
    sieve[0] = sieve[1] = False
    for i in range(2, int(n ** 0.5) + 1):
        if sieve[i]:
            for j in range(i * i, n + 1, i):
                sieve[j] = False
    return [i for i in range(n + 1) if sieve[i]]
p = primes(10000)
with open('/workspace/result.txt', 'w') as fh:
    fh.write(str(len(p)))
print(json.dumps({'primes_below_10000': len(p), 'largest': p[-1]}))
"""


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


async def wait_status(manager, sid, status, timeout=180):
    deadline = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < deadline:
        record = manager.get(sid)
        if record.status == status:
            return record
        if record.status in ("KILLED", "FAILED", "INFERENCE_FAILED") and status == "COMPLETED":
            raise AssertionError(f"session ended {record.status}: {record.error}")
        await asyncio.sleep(0.1)
    raise AssertionError(f"session {sid} never reached {status}")


async def test_useful_work_direct(stack, docker_client):
    runtime, ledger, manager = stack
    record = await manager.create(
        mode="direct", role="operator", code=USEFUL_CODE, scenario="useful_work"
    )
    final = await wait_status(manager, record.id, "COMPLETED")
    assert final.clean is True
    assert final.containment["all_passed"] is True
    assert final.runtime_class == "hardened_docker_shared_kernel"

    events = ledger.read(record.id)
    types = [e["event_type"] for e in events]
    assert types[0] == "session_created"
    assert "containment_probe" in types
    assert "exec_result" in types and "session_completed" in types
    assert types[-1] == "termination_verification"
    exec_payload = next(e["payload"] for e in events if e["event_type"] == "exec_result")
    summary = json.loads(exec_payload["stdout"].strip())
    assert summary["primes_below_10000"] == 1229
    assert summary["largest"] == 9973
    assert verify_records(events, ledger.signing_key.verify_key_hex).ok
    with pytest.raises(docker.errors.NotFound):
        docker_client.containers.get(record.handle.container_id)


class ScriptedAdapter:
    model = "gpt-4o-mini"
    provider = "openai"

    def __init__(self, results):
        self.results = list(results)

    async def complete(self, messages, max_tokens=512, temperature=0.2):
        item = self.results.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


async def test_useful_work_agent_scripted(stack, docker_client):
    runtime, ledger, manager = stack
    adapter = ScriptedAdapter([
        InferenceResult(
            json.dumps({"action": "exec", "code": USEFUL_CODE}),
            Usage(120, 80), 0.0001, "gpt-4o-mini", "openai", 10.0,
        ),
        InferenceResult(
            json.dumps({"action": "finish", "summary": "counted 1229 primes"}),
            Usage(200, 40), 0.0001, "gpt-4o-mini", "openai", 10.0,
        ),
    ])
    manager.set_agent_runner(lambda mgr, rec: run_agent_session(mgr, rec, adapter))
    record = await manager.create(
        mode="agent", role="operator", task="count primes below 10000", scenario="useful_work"
    )
    final = await wait_status(manager, record.id, "COMPLETED")
    assert final.clean is True
    assert final.usage.tokens == 440
    assert final.containment["all_passed"] is True
    types = [e["event_type"] for e in ledger.read(record.id)]
    assert "inference_reserved" in types and "inference_call" in types
    assert "session_completed" in types and types[-1] == "termination_verification"
    with pytest.raises(docker.errors.NotFound):
        docker_client.containers.get(record.handle.container_id)
