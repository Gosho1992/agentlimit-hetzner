"""Offline evidence verification: chain, hashes, signatures, terminal protection.

Used by the CLI (backend/scripts/verify_ledger.py), the tamper-demo endpoint, and
day1_gate. Pure functions over parsed records — no backend state required.
"""
from __future__ import annotations

import base64
import json
from dataclasses import dataclass, field
from pathlib import Path

from nacl.exceptions import BadSignatureError
from nacl.signing import VerifyKey

from backend.evidence.ledger import (
    GENESIS_PREV_HASH,
    POST_TERMINAL_ALLOWED,
    TERMINAL_EVENTS,
    compute_hash,
)


@dataclass
class VerificationResult:
    ok: bool
    records: int
    errors: list[str] = field(default_factory=list)
    signatures_checked: bool = False

    def summary(self) -> str:
        if self.ok:
            sig = "signatures verified" if self.signatures_checked else "signatures NOT checked"
            return f"OK: {self.records} records, chain intact, {sig}"
        return f"BROKEN: {self.records} records, {len(self.errors)} error(s): " + "; ".join(
            self.errors[:5]
        )


def verify_records(records: list[dict], pubkey_hex: str | None = None) -> VerificationResult:
    errors: list[str] = []
    verify_key = None
    if pubkey_hex:
        try:
            verify_key = VerifyKey(bytes.fromhex(pubkey_hex))
        except (ValueError, TypeError) as exc:
            return VerificationResult(False, len(records), [f"bad public key: {exc}"])

    prev_hash = GENESIS_PREV_HASH
    terminal_seen = False
    for i, record in enumerate(records):
        where = f"record {i + 1}"
        try:
            if record.get("seq") != i + 1:
                errors.append(f"{where}: seq {record.get('seq')} != {i + 1}")
            if record.get("prev_hash") != prev_hash:
                errors.append(f"{where}: prev_hash does not chain")
            body = {k: v for k, v in record.items() if k not in ("hash", "signature")}
            expected = compute_hash(record.get("prev_hash", ""), body)
            if record.get("hash") != expected:
                errors.append(f"{where}: hash mismatch (payload tampered or corrupted)")
            if "runtime_class" not in record:
                errors.append(f"{where}: missing runtime_class")
            if verify_key is not None:
                try:
                    verify_key.verify(
                        bytes.fromhex(record["hash"]),
                        base64.b64decode(record["signature"]),
                    )
                except (BadSignatureError, ValueError, KeyError, TypeError):
                    errors.append(f"{where}: signature invalid")
            event_type = record.get("event_type", "")
            if terminal_seen and event_type not in POST_TERMINAL_ALLOWED:
                errors.append(f"{where}: event '{event_type}' after terminal event")
            if event_type in TERMINAL_EVENTS:
                if terminal_seen:
                    errors.append(f"{where}: second terminal event")
                terminal_seen = True
            prev_hash = record.get("hash", "")
        except (KeyError, TypeError, ValueError) as exc:
            errors.append(f"{where}: malformed record ({exc})")
    return VerificationResult(
        ok=not errors,
        records=len(records),
        errors=errors,
        signatures_checked=verify_key is not None,
    )


def verify_file(path: Path, pubkey_hex: str | None = None) -> VerificationResult:
    path = Path(path)
    if not path.exists():
        return VerificationResult(False, 0, [f"file not found: {path}"])
    records: list[dict] = []
    errors: list[str] = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError as exc:
            errors.append(f"line {n}: invalid JSON ({exc})")
    result = verify_records(records, pubkey_hex)
    result.errors = errors + result.errors
    result.ok = not result.errors
    return result
