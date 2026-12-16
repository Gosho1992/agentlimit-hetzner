"""Evidence packs (P14): standalone, honestly-scoped session exports.

A pack is a zip with exactly six files: ledger.jsonl, public_key.txt,
blast_radius.json, summary.md, verification_result.json, README.md. The summary
is plain language; the README carries exact offline verification commands.
Honesty rule: nothing in the pack claims more than the evidence proves —
telemetry limits and monitoring gaps are stated, and shared-kernel runtime
class is never dressed up as microVM isolation.
"""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

from backend.evidence.blast_radius import BlastRadiusReport, fallback_report
from backend.evidence.ledger import EvidenceLedger
from backend.evidence.verifier import verify_records

PACK_FILES = (
    "ledger.jsonl",
    "public_key.txt",
    "blast_radius.json",
    "summary.md",
    "verification_result.json",
    "README.md",
)

TIMELINE_EVENTS = ("intervention", "pause", "resume")


def _report_for(record) -> BlastRadiusReport:
    if record.blast_radius is not None:
        return record.blast_radius.generate_report()
    return fallback_report(
        record.id, record.runtime_class or "hardened_docker_shared_kernel",
        "blast-radius tracker was not initialized for this session",
    )


def _bullet_list(items: list[str]) -> str:
    return "\n".join(f"- {item}" for item in items) if items else "- (none)"


def build_summary(record, ledger_records: list[dict], report: BlastRadiusReport, usage_rows: list[dict] | None = None) -> str:
    allowed = report.allowed
    actual = report.actual
    limits = allowed.get("resource_limits", {})
    lines = [
        f"# Session {record.id} — evidence summary",
        "",
        f"Runtime: {report.runtime_class} (a shared-kernel hardened container — "
        "NOT a microVM; a kernel compromise could escape).",
        "",
        "## What the agent was allowed to do",
        f"- Network access: {allowed.get('network', 'unknown')}.",
        f"- Writable filesystem paths: {', '.join(allowed.get('filesystem', [])) or '(unknown)'}.",
        f"- Tools: {', '.join(allowed.get('tools', [])) or '(unknown)'}.",
        f"- Credentials: {', '.join(allowed.get('credentials', [])) or 'none'}.",
        f"- Resource limits: memory {limits.get('memory', '?')}, pids {limits.get('pids', '?')}, "
        f"cpu quota {limits.get('cpu_quota', '?')}/{limits.get('cpu_period', '?')}, "
        f"tmpfs {limits.get('tmpfs', {})}.",
        "",
        "## What it actually did",
        f"- Tools invoked: {', '.join(actual.get('tools', [])) or 'none observed'}.",
        f"- File paths observed (exec workdir + path literals in executed code; "
        f"this is static telemetry, not a full filesystem audit): "
        f"{', '.join(actual.get('file_paths', [])) or 'none observed'}.",
        f"- Network attempts observed: {len(actual.get('network_attempts', []))}.",
        f"- Credentials used: {', '.join(actual.get('credentials', [])) or 'none'}.",
    ]
    if report.violations:
        lines.append("- Violations (actual outside allowed):")
        lines.extend(f"  - {v.get('kind')}: {v.get('actual', v.get('check', ''))}" for v in report.violations)
    else:
        lines.append("- Violations: none — every observed action stayed inside the allowed permissions.")
    if report.evidence_gaps:
        lines.append("- Evidence gaps (monitoring failed or was incomplete; the pack still generates):")
        lines.extend(f"  - {g.get('source')}: {g.get('reason')}" for g in report.evidence_gaps)
    else:
        lines.append("- Evidence gaps: none recorded.")
    unused = report.unused_permissions
    unused_bits = (
        unused.get("filesystem", []) + unused.get("tools", [])
        + unused.get("credentials", []) + unused.get("network", [])
    )
    lines.append(f"- Allowed but never used: {', '.join(unused_bits) or 'nothing'}.")
    lines += ["", "## Intervention timeline"]
    timeline = [r for r in ledger_records if r["event_type"] in TIMELINE_EVENTS]
    if timeline:
        for event in timeline:
            payload = event["payload"]
            lines.append(
                f"- {event['ts']} — {payload.get('level', '?')}: "
                f"{payload.get('reason', '(no reason recorded)')}"
            )
    else:
        lines.append("- No interventions were required.")
    lines += ["", "## How it ended"]
    terminal = next(
        (r for r in ledger_records if r["event_type"].startswith("session_")
         and r["event_type"] != "session_created"),
        None,
    )
    end_state = terminal["event_type"] if terminal else f"status {record.status}"
    lines.append(f"- End state: {end_state} (session status {record.status}, clean={record.clean}).")
    if record.error:
        lines.append(f"- Recorded error: {record.error}.")
    verification = next(
        (r for r in ledger_records if r["event_type"] == "termination_verification"), None
    )
    if verification:
        payload = verification["payload"]
        lines.append(
            f"- Termination independently verified: {payload.get('verified')} "
            f"({payload.get('detail', 'no detail')})."
        )
    else:
        lines.append("- Termination verification: not recorded.")
    lines += ["", "## Tokens and cost"]
    lines.append(
        f"- Session counters: {record.usage.tokens} tokens, ${record.usage.dollars:.6f}."
    )
    if usage_rows:
        total_in = sum(r["input_tokens"] for r in usage_rows)
        total_out = sum(r["output_tokens"] for r in usage_rows)
        total_cost = sum(r["cost_usd"] for r in usage_rows)
        lines.append(
            f"- Usage DB (per-call metering): {len(usage_rows)} aggregate row(s), "
            f"{total_in} input + {total_out} output tokens, ${total_cost:.6f}."
        )
    else:
        lines.append("- Usage DB: no per-call rows (this session did not use BYOK inference).")
    lines += [
        "",
        "## How to verify independently",
        "See README.md for the exact offline commands. The bundled "
        "verification_result.json was produced by the same verifier that ships "
        "in the repository; re-run it yourself — do not trust this summary alone.",
        "",
    ]
    return "\n".join(lines)


def build_readme(session_id: str, pubkey_hex: str, runtime_class: str) -> str:
    return f"""# AgentLimit evidence pack — session {session_id}

Self-contained export of one governed session. Runtime class:
`{runtime_class}` — a hardened shared-kernel container, NOT a microVM.

## Contents

- `ledger.jsonl` — append-only evidence ledger (SHA-256 hash chain, Ed25519 signatures)
- `public_key.txt` — Ed25519 verify key (hex)
- `blast_radius.json` — allowed vs actual permissions, violations, evidence gaps
- `summary.md` — plain-language session summary
- `verification_result.json` — verifier output produced at pack time
- `README.md` — this file

## Verify the ledger (exact commands)

From the repository root, with this pack extracted into a folder (e.g. `pack/`):

    python backend/scripts/verify_ledger.py pack/ledger.jsonl --pubkey {pubkey_hex}

The same key is in `public_key.txt`. On bash you can substitute it:

    python backend/scripts/verify_ledger.py pack/ledger.jsonl --pubkey "$(cat pack/public_key.txt)"

Exit code 0 with `VALID` and `COMPLETE` in the output means the chain, hashes,
signatures, sequence numbers, and terminal-event protection are all intact.
Exit code 1 means tampered or broken. No backend, Docker, or network needed.

## What verification proves — and does not

Proves: the ledger was not altered after signing; exactly one terminal event;
no post-terminal writes except termination verification.
Does NOT prove: microVM-grade isolation (shared kernel), or that telemetry
observed every action — see `blast_radius.json` evidence_gaps for known limits.
"""


def generate_pack(
    session_id: str,
    output_dir: Path,
    *,
    ledger: EvidenceLedger,
    record,
    usage_rows: list[dict] | None = None,
) -> Path:
    records = ledger.read(session_id)
    pubkey = ledger.signing_key.verify_key_hex
    verification = verify_records(records, pubkey)
    report = _report_for(record)
    summary = build_summary(record, records, report, usage_rows)
    readme = build_readme(session_id, pubkey, report.runtime_class)
    verification_json = {
        "ok": verification.ok,
        "status": "VALID" if verification.ok else "INVALID",
        "complete": verification.ok,
        "records": verification.records,
        "signatures_checked": verification.signatures_checked,
        "errors": verification.errors,
        "summary": verification.summary(),
    }
    ledger_file = ledger._file(session_id)
    ledger_bytes = ledger_file.read_bytes() if ledger_file.exists() else b""

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    zip_path = output_dir / f"agentlimit-evidence-{session_id}.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("ledger.jsonl", ledger_bytes)
        zf.writestr("public_key.txt", pubkey + "\n")
        zf.writestr("blast_radius.json", json.dumps(report.as_dict(), indent=2, sort_keys=True))
        zf.writestr("summary.md", summary)
        zf.writestr("verification_result.json", json.dumps(verification_json, indent=2))
        zf.writestr("README.md", readme)
    return zip_path
