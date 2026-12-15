"""Evidence API: export with runtime_class + tamper-demo on a scratch copy.

The tamper demo NEVER modifies the live ledger: it copies a session's ledger to
a scratch file, flips one recorded fact, and shows the offline verifier catching
it (legacy feature 6).
"""
from __future__ import annotations

import json
import shutil

from fastapi import APIRouter, HTTPException, Request

from backend.api.auth import require_operator, role_for
from backend.config import settings
from backend.evidence.verifier import verify_file, verify_records

router = APIRouter(prefix="/api", tags=["evidence"])


@router.get("/sessions/{session_id}/evidence")
async def session_evidence(session_id: str, request: Request):
    role = role_for(request)
    ledger = request.app.state.ledger
    manager = request.app.state.manager
    record = manager.get(session_id)
    if record is None or (role == "guest" and record.role != "guest"):
        raise HTTPException(status_code=404, detail="session not found")
    records = ledger.read(session_id)
    pubkey = ledger.signing_key.verify_key_hex
    verification = verify_records(records, pubkey)
    return {
        "session_id": session_id,
        "runtime_class": settings.runtime_class,
        "runtime_label": settings.runtime_label,
        "pubkey": pubkey,
        "records": records,
        "verification": {
            "ok": verification.ok,
            "summary": verification.summary(),
            "errors": verification.errors,
        },
    }


@router.post("/evidence/tamper-demo")
async def tamper_demo(request: Request):
    require_operator(request)
    ledger = request.app.state.ledger
    manager = request.app.state.manager
    candidates = [r for r in manager.list() if len(ledger.read(r.id)) >= 2]
    if not candidates:
        raise HTTPException(
            status_code=409, detail="no session with >= 2 ledger records; create one first"
        )
    record = candidates[0]
    original = ledger._file(record.id)
    scratch_dir = settings.ledger_path / "tamper_scratch"
    scratch_dir.mkdir(parents=True, exist_ok=True)
    scratch = scratch_dir / original.name
    shutil.copyfile(original, scratch)
    try:
        lines = scratch.read_text(encoding="utf-8").splitlines()
        target = json.loads(lines[1])
        target["payload"]["tampered_by_demo"] = True
        lines[1] = json.dumps(target, sort_keys=True, separators=(",", ":"))
        scratch.write_text("\n".join(lines) + "\n", encoding="utf-8")
        pubkey = ledger.signing_key.verify_key_hex
        tampered_result = verify_file(scratch, pubkey)
        intact_result = verify_file(original, pubkey)
        return {
            "session_id": record.id,
            "tampered": True,
            "detected": not tampered_result.ok,
            "detection": tampered_result.summary(),
            "original_intact": intact_result.ok,
            "note": "tamper applied to a scratch copy only; live ledger untouched",
        }
    finally:
        scratch.unlink(missing_ok=True)
