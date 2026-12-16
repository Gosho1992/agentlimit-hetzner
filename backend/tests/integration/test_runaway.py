"""P8 real-Docker tests: runaway ladder in the ledger, pause/resume, kill verification.

Explicitly skipped with a reason when the Docker daemon is unavailable (recorded
in docs/DEV_NOTES.md); the simulated counterpart runs everywhere via
backend/scripts/demo_runaway.py --fake.
"""
from __future__ import annotations

import asyncio

import docker.errors
import pytest

from backend.config import settings
from backend.evidence.ledger import EvidenceLedger, SigningKey
from backend.evidence.verifier import verify_records
from backend.runtime.hetzner_docker import HardenedDockerRuntime
from backend.scenarios import MEMORY_CODE, RUNAWAY_CODE
from backend.scripts.demo_runaway import ladder_from_events
from backend.sessions import SessionManager
from backend.tests.integration.conftest import DOCKER_SKIP_REASON, docker_available

pytestmark = pytest.mark.skipif(not docker_available(), reason=DOCKER_SKIP_REASON)

SLEEP_CODE = "import time\ntime.sleep(120)\n"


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


async def wait_status(manager, sid, status, timeout=120):
    deadline = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < deadline:
        record = manager.get(sid)
        if record.status == status:
            return record
        await asyncio.sleep(0.1)
    raise AssertionError(f"session {sid} never reached {status} (is {manager.get(sid).status})")


async def test_runaway_ladder_recorded_in_ledger(stack, docker_client):
    runtime, ledger, manager = stack
    record = await manager.create(
        mode="direct", role="operator", code=RUNAWAY_CODE, scenario="runaway",
        budget_overrides={"cpu_seconds": 4.0, "wall_seconds": 8.0},
    )
    await wait_status(manager, record.id, "KILLED")
    # Status flips when session_killed is appended; termination_verification
    # lands one awaited step later — wait for it instead of racing the ledger.
    deadline = asyncio.get_event_loop().time() + 10
    while not record.termination_verified and asyncio.get_event_loop().time() < deadline:
        await asyncio.sleep(0.05)
    events = ledger.read(record.id)
    assert ladder_from_events(events) == ["ALERT", "RECOMMEND", "THROTTLE", "PAUSE", "KILL"]
    throttle = next(e["payload"] for e in events if e["event_type"] == "intervention" and e["payload"]["level"] == "THROTTLE")
    assert throttle["requested"] and throttle["applied"] and throttle["verified"]
    pause = next(e["payload"] for e in events if e["event_type"] == "pause")
    assert pause["verified"]
    assert events[-1]["event_type"] == "termination_verification"
    assert events[-1]["payload"]["verified"] is True
    assert verify_records(events, ledger.signing_key.verify_key_hex).ok
    with pytest.raises(docker.errors.NotFound):
        docker_client.containers.get(record.handle.container_id)


async def test_pause_resume_docker_freeze(stack, docker_client):
    runtime, ledger, manager = stack
    record = await manager.create(
        mode="direct", role="operator", code=SLEEP_CODE, scenario="pause_demo",
        budget_overrides={"wall_seconds": 120},
    )
    await manager.pause(record.id)
    assert manager.get(record.id).status == "PAUSED"
    container = docker_client.containers.get(record.handle.container_id)
    container.reload()
    assert container.attrs["State"]["Paused"] is True
    await manager.resume(record.id)
    assert manager.get(record.id).status == "RUNNING"
    container.reload()
    assert container.attrs["State"]["Paused"] is False
    types = [e["event_type"] for e in ledger.read(record.id)]
    assert "pause" in types and "resume" in types
    await manager.kill(record.id, "test cleanup")
    assert manager.get(record.id).status == "KILLED"


async def test_kill_independent_verification(stack, docker_client):
    runtime, ledger, manager = stack
    record = await manager.create(
        mode="direct", role="operator", code=SLEEP_CODE, scenario="kill_demo",
        budget_overrides={"wall_seconds": 120},
    )
    await asyncio.sleep(1.0)
    await manager.kill(record.id, "operator kill")
    assert manager.get(record.id).status == "KILLED"
    events = ledger.read(record.id)
    assert events[-1]["event_type"] == "termination_verification"
    proof = events[-1]["payload"]
    assert proof["verified"] is True
    assert "container_gone=True" in proof["detail"]
    assert "processes_gone=True" in proof["detail"]
    with pytest.raises(docker.errors.NotFound):
        docker_client.containers.get(record.handle.container_id)


async def test_memory_pressure_reaches_kill(stack, docker_client):
    runtime, ledger, manager = stack
    record = await manager.create(
        mode="direct", role="operator", code=MEMORY_CODE, scenario="memory_pressure",
        budget_overrides={"memory_mb": 64, "wall_seconds": 60},
    )
    await wait_status(manager, record.id, "KILLED")
    events = ledger.read(record.id)
    kill_event = next(e for e in events if e["event_type"] == "session_killed")
    payload = kill_event["payload"]
    if "pause grace expired" in payload.get("reason", ""):
        # SPEC §3: PAUSE freezes allocation, so memory can stall below 100%;
        # the grace escalation is the deterministic kill path in that case.
        assert payload["ratios"]["memory"] >= settings.ladder_pause
    else:
        assert payload["ratios"]["memory"] >= 1.0
    assert events[-1]["payload"]["verified"] is True
