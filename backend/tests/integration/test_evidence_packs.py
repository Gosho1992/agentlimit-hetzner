"""P14 real-Docker evidence pack proof: runaway -> governed kill -> pack.

Extracts the pack, runs the offline verifier CLI on the extracted ledger +
pubkey (exit 0, VALID + COMPLETE), checks blast-radius containment_verified,
and scans the pack bytes for secret material (must be absent).
"""
from __future__ import annotations

import asyncio
import io
import subprocess
import sys
import zipfile
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from backend.api import auth as auth_mod
from backend.api import evidence as evidence_api
from backend.config import PROJECT_ROOT, settings
from backend.evidence.ledger import EvidenceLedger, SigningKey
from backend.evidence.packs import PACK_FILES
from backend.evidence.verifier import verify_records
from backend.inference.usage import UsageDB
from backend.runtime.hetzner_docker import HardenedDockerRuntime
from backend.scenarios import RUNAWAY_CODE
from backend.sessions import SessionManager
from backend.tests.integration.conftest import DOCKER_SKIP_REASON, docker_available

pytestmark = pytest.mark.skipif(not docker_available(), reason=DOCKER_SKIP_REASON)

TOKEN = "t" * 32


@pytest.fixture
async def stack(tmp_path, monkeypatch, docker_client):
    monkeypatch.setattr(settings, "access_token", TOKEN)
    monkeypatch.setattr(settings, "guest_mode", False)
    monkeypatch.setattr(settings, "ledger_dir", str(tmp_path / "ledger"))
    monkeypatch.setattr(settings, "signing_key_path", str(tmp_path / "key"))
    monkeypatch.setattr(settings, "usage_db_path", str(tmp_path / "usage.db"))
    auth_mod._login_attempts.clear()
    key = SigningKey.load_or_create(settings.signing_key_file)
    ledger = EvidenceLedger(settings.ledger_path, key, settings.runtime_class)
    runtime = HardenedDockerRuntime(settings, client=docker_client)
    manager = SessionManager(runtime, ledger, settings)
    await manager.start()

    app = FastAPI()
    app.include_router(auth_mod.router)
    app.include_router(evidence_api.router)
    app.state.ledger = ledger
    app.state.manager = manager
    app.state.usage_db = UsageDB(settings.usage_db_file)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client, ledger, manager, key, tmp_path
    await manager.shutdown()


async def test_runaway_pack_verifies_offline_and_leaks_no_secrets(stack, docker_client):
    client, ledger, manager, key, tmp_path = stack
    record = await manager.create(
        mode="direct", role="operator", code=RUNAWAY_CODE, scenario="runaway",
        budget_overrides={"cpu_seconds": 4.0, "wall_seconds": 8.0},
    )
    deadline = asyncio.get_event_loop().time() + 120
    while manager.get(record.id).status != "KILLED" and asyncio.get_event_loop().time() < deadline:
        await asyncio.sleep(0.1)
    assert manager.get(record.id).status == "KILLED"
    while not record.termination_verified and asyncio.get_event_loop().time() < deadline:
        await asyncio.sleep(0.05)
    assert record.termination_verified is True

    assert (await client.post("/api/auth/login", json={"token": TOKEN})).status_code == 200
    pack = await client.get(f"/api/sessions/{record.id}/evidence/pack")
    assert pack.status_code == 200
    assert pack.headers["content-type"] == "application/zip"

    # Secret scan: access token and signing seed material must be absent.
    seed_hex = Path(settings.signing_key_file).read_bytes().hex()
    secrets = [TOKEN, seed_hex]
    if settings.llm_api_key:
        secrets.append(settings.llm_api_key)
    for secret in secrets:
        assert secret.encode() not in pack.content

    extract_dir = tmp_path / "extracted"
    with zipfile.ZipFile(io.BytesIO(pack.content)) as zf:
        assert sorted(zf.namelist()) == sorted(PACK_FILES)
        zf.extractall(extract_dir)

    pubkey = (extract_dir / "public_key.txt").read_text().strip()
    assert pubkey == ledger.signing_key.verify_key_hex
    cli = subprocess.run(
        [
            sys.executable,
            str(PROJECT_ROOT / "backend" / "scripts" / "verify_ledger.py"),
            str(extract_dir / "ledger.jsonl"),
            "--pubkey", pubkey,
        ],
        cwd=str(PROJECT_ROOT), capture_output=True, text=True, timeout=60,
    )
    assert cli.returncode == 0, cli.stdout + cli.stderr
    assert "VALID" in cli.stdout and "COMPLETE" in cli.stdout

    blast = (await client.get(f"/api/sessions/{record.id}/evidence/blast-radius")).json()
    assert blast["containment_verified"] is True
    assert blast["violations"] == []
    assert blast["runtime_class"] == "hardened_docker_shared_kernel"
    assert blast["allowed"]["network"] == "none"

    verify = (await client.post(f"/api/sessions/{record.id}/evidence/verify")).json()
    assert verify["status"] == "VALID" and verify["ok"] is True

    records = ledger.read(record.id)
    assert verify_records(records, pubkey).ok
    assert (extract_dir / "ledger.jsonl").read_bytes() == ledger._file(record.id).read_bytes()
