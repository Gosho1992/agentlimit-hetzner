"""P14 unit tests: evidence pack contents, README commands, honest summary."""
from __future__ import annotations

import io
import json
import zipfile

import httpx
import pytest
from fastapi import FastAPI

from backend.api import auth as auth_mod
from backend.api import evidence as evidence_api
from backend.config import settings
from backend.evidence.blast_radius import BlastRadiusTracker
from backend.evidence.ledger import EvidenceLedger, SigningKey
from backend.evidence.packs import PACK_FILES, generate_pack
from backend.governance.thresholds import Budgets, UsageCounters
from backend.sessions import SessionManager, SessionRecord

TOKEN = "t" * 32


@pytest.fixture
async def stack(tmp_path):
    key = SigningKey.load_or_create(tmp_path / "key")
    ledger = EvidenceLedger(tmp_path / "ledger", key, settings.runtime_class)
    await ledger.append("s1", "session_created", {"mode": "direct", "role": "operator"})
    await ledger.append(
        "s1", "intervention",
        {"level": "ALERT", "reason": "max utilization 0.72 >= ALERT threshold",
         "requested": True, "applied": True, "verified": True, "ratios": {"cpu": 0.72}},
    )
    await ledger.append("s1", "session_killed", {"clean": False, "error": "governor kill"})
    await ledger.append(
        "s1", "termination_verification",
        {"verified": True, "detail": "container_gone=True processes_gone=True", "reason": "kill"},
    )
    tracker = BlastRadiusTracker.from_session("s1", settings, "direct")
    tracker.record_actual("code_executed", {"code": "print(1)"})
    record = SessionRecord(
        id="s1", mode="direct", role="operator",
        budgets=Budgets.from_settings(settings), status="KILLED", clean=False,
        error="governor kill", code="print(1)",
        usage=UsageCounters(100, 0.01), runtime_class=settings.runtime_class,
        blast_radius=tracker,
    )
    return ledger, record, tmp_path


async def test_zip_contains_exactly_six_files(stack):
    ledger, record, tmp_path = stack
    zip_path = generate_pack("s1", tmp_path / "out", ledger=ledger, record=record)
    with zipfile.ZipFile(zip_path) as zf:
        assert sorted(zf.namelist()) == sorted(PACK_FILES)
        assert len(zf.namelist()) == 6


async def test_readme_includes_exact_verify_commands(stack):
    ledger, record, tmp_path = stack
    zip_path = generate_pack("s1", tmp_path / "out", ledger=ledger, record=record)
    with zipfile.ZipFile(zip_path) as zf:
        readme = zf.read("README.md").decode()
        pubkey = zf.read("public_key.txt").decode().strip()
    assert "python backend/scripts/verify_ledger.py pack/ledger.jsonl --pubkey" in readme
    assert pubkey in readme
    assert pubkey == ledger.signing_key.verify_key_hex
    assert "VALID" in readme and "COMPLETE" in readme


async def test_verification_result_valid_for_untampered_ledger(stack):
    ledger, record, tmp_path = stack
    zip_path = generate_pack("s1", tmp_path / "out", ledger=ledger, record=record)
    with zipfile.ZipFile(zip_path) as zf:
        result = json.loads(zf.read("verification_result.json"))
        ledger_bytes = zf.read("ledger.jsonl")
    assert result["ok"] is True
    assert result["status"] == "VALID"
    assert result["complete"] is True
    assert result["signatures_checked"] is True
    assert result["records"] == 4
    assert ledger_bytes == ledger._file("s1").read_bytes()


async def test_tampered_ledger_verification_invalid(stack):
    ledger, record, tmp_path = stack
    file = ledger._file("s1")
    lines = file.read_text().splitlines()
    tampered = json.loads(lines[1])
    tampered["payload"]["reason"] = "tampered"
    lines[1] = json.dumps(tampered, sort_keys=True)
    file.write_text("\n".join(lines) + "\n")
    zip_path = generate_pack("s1", tmp_path / "out", ledger=ledger, record=record)
    with zipfile.ZipFile(zip_path) as zf:
        result = json.loads(zf.read("verification_result.json"))
    assert result["ok"] is False
    assert result["status"] == "INVALID"


async def test_summary_plain_language_sections(stack):
    ledger, record, tmp_path = stack
    zip_path = generate_pack("s1", tmp_path / "out", ledger=ledger, record=record)
    with zipfile.ZipFile(zip_path) as zf:
        summary = zf.read("summary.md").decode()
    assert "## What the agent was allowed to do" in summary
    assert "## What it actually did" in summary
    assert "## Intervention timeline" in summary
    assert "## How it ended" in summary
    assert "## Tokens and cost" in summary
    assert "## How to verify independently" in summary
    # plain sentences, not raw hash dumps
    assert "Network access: none." in summary
    assert "ALERT: max utilization 0.72 >= ALERT threshold" in summary
    assert "End state: session_killed" in summary
    assert "Termination independently verified: True" in summary
    assert "100 tokens, $0.010000" in summary
    assert "shared-kernel" in summary and "NOT a microVM" in summary


async def test_summary_includes_usage_db_rows(stack):
    ledger, record, tmp_path = stack
    rows = [{"session_id": "s1", "input_tokens": 50, "output_tokens": 25, "cost_usd": 0.002}]
    zip_path = generate_pack("s1", tmp_path / "out", ledger=ledger, record=record, usage_rows=rows)
    with zipfile.ZipFile(zip_path) as zf:
        summary = zf.read("summary.md").decode()
    assert "Usage DB (per-call metering): 1 aggregate row(s)" in summary
    assert "50 input + 25 output tokens" in summary


@pytest.fixture
async def api(stack, monkeypatch):
    ledger, record, tmp_path = stack
    monkeypatch.setattr(settings, "access_token", TOKEN)
    monkeypatch.setattr(settings, "guest_mode", True)
    auth_mod._login_attempts.clear()
    manager = SessionManager(None, ledger, settings)
    manager.sessions[record.id] = record
    app = FastAPI()
    app.include_router(auth_mod.router)
    app.include_router(evidence_api.router)
    app.state.ledger = ledger
    app.state.manager = manager
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


async def test_api_pack_blast_summary_verify_operator_only(api):
    client = api
    # guest cannot use the pack routes
    assert (await client.get("/api/sessions/s1/evidence/pack")).status_code == 403
    assert (await client.post("/api/auth/login", json={"token": TOKEN})).status_code == 200

    pack = await client.get("/api/sessions/s1/evidence/pack")
    assert pack.status_code == 200
    assert pack.headers["content-type"] == "application/zip"
    assert "attachment" in pack.headers["content-disposition"]
    with zipfile.ZipFile(io.BytesIO(pack.content)) as zf:
        assert sorted(zf.namelist()) == sorted(PACK_FILES)

    blast = await client.get("/api/sessions/s1/evidence/blast-radius")
    assert blast.status_code == 200
    assert blast.json()["containment_verified"] is True
    assert blast.json()["runtime_class"] == "hardened_docker_shared_kernel"

    summary = await client.get("/api/sessions/s1/evidence/summary")
    assert summary.status_code == 200
    assert "## What it actually did" in summary.json()["summary_md"]

    verify = await client.post("/api/sessions/s1/evidence/verify")
    assert verify.status_code == 200
    assert verify.json()["status"] == "VALID"
    assert verify.json()["ok"] is True

    assert (await client.get("/api/sessions/nope/evidence/pack")).status_code == 404
