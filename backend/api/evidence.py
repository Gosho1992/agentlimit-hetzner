"""Evidence API: export with runtime_class + tamper-demo on a scratch copy.

The tamper demo NEVER modifies the live ledger: it copies a session's ledger to
a scratch file, flips one recorded fact, and shows the offline verifier catching
it (legacy feature 6). P14 adds operator-only evidence packs (standalone zip),
blast-radius reports, plain-language summaries, and on-demand verification.
"""
from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from backend.api.auth import require_operator, role_for
from backend.config import settings
from backend.evidence.packs import build_summary, generate_pack, _report_for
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


def _operator_record(request: Request, session_id: str):
    require_operator(request)
    record = request.app.state.manager.get(session_id)
    if record is None:
        raise HTTPException(status_code=404, detail="session not found")
    return record


async def _usage_rows(request: Request, session_id: str) -> list[dict]:
    usage_db = getattr(request.app.state, "usage_db", None)
    if usage_db is None:
        return []
    return [r for r in await usage_db.by_session() if r["session_id"] == session_id]


@router.get("/sessions/{session_id}/evidence/pack")
async def evidence_pack(session_id: str, request: Request):
    record = _operator_record(request, session_id)
    rows = await _usage_rows(request, session_id)
    with tempfile.TemporaryDirectory() as tmp:
        zip_path = generate_pack(
            session_id, Path(tmp), ledger=request.app.state.ledger,
            record=record, usage_rows=rows,
        )
        data = zip_path.read_bytes()
    return Response(
        content=data,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="agentlimit-evidence-{session_id}.zip"'
        },
    )


@router.get("/sessions/{session_id}/evidence/blast-radius")
async def evidence_blast_radius(session_id: str, request: Request):
    record = _operator_record(request, session_id)
    return _report_for(record).as_dict()


@router.get("/sessions/{session_id}/evidence/summary")
async def evidence_summary(session_id: str, request: Request):
    record = _operator_record(request, session_id)
    records = request.app.state.ledger.read(session_id)
    rows = await _usage_rows(request, session_id)
    return {
        "session_id": session_id,
        "summary_md": build_summary(record, records, _report_for(record), rows),
    }


@router.post("/sessions/{session_id}/evidence/verify")
async def evidence_verify(session_id: str, request: Request):
    _operator_record(request, session_id)
    ledger = request.app.state.ledger
    records = ledger.read(session_id)
    result = verify_records(records, ledger.signing_key.verify_key_hex)
    return {
        "session_id": session_id,
        "ok": result.ok,
        "status": "VALID" if result.ok else "INVALID",
        "complete": result.ok,
        "records": result.records,
        "signatures_checked": result.signatures_checked,
        "errors": result.errors,
        "summary": result.summary(),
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
