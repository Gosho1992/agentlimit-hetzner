"""P5 unit tests: hash chain, signatures, terminal protection, tamper detection."""
from __future__ import annotations

import base64
import json

import pytest
from nacl.signing import VerifyKey

from backend.evidence.ledger import (
    GENESIS_PREV_HASH,
    EvidenceLedger,
    LedgerError,
    SigningKey,
    canonical_json,
    compute_hash,
)
from backend.evidence.verifier import verify_file, verify_records


@pytest.fixture
def ledger(tmp_path) -> EvidenceLedger:
    key = SigningKey.load_or_create(tmp_path / "keys" / "ed25519.key")
    return EvidenceLedger(tmp_path / "ledger", key, "hardened_docker_shared_kernel")


async def test_genesis_and_chain(ledger):
    r1 = await ledger.append("s1", "session_created", {"mode": "direct"})
    r2 = await ledger.append("s1", "intervention", {"level": "ALERT"})
    assert r1["seq"] == 1 and r1["prev_hash"] == GENESIS_PREV_HASH
    assert r2["seq"] == 2 and r2["prev_hash"] == r1["hash"]
    assert r1["runtime_class"] == "hardened_docker_shared_kernel"
    result = verify_records(ledger.read("s1"), ledger.signing_key.verify_key_hex)
    assert result.ok and result.records == 2 and result.signatures_checked


async def test_signature_verifies_with_pubkey(ledger):
    record = await ledger.append("s1", "session_created", {})
    VerifyKey(bytes.fromhex(ledger.signing_key.verify_key_hex)).verify(
        bytes.fromhex(record["hash"]), base64.b64decode(record["signature"])
    )


async def test_terminal_protection(ledger):
    await ledger.append("s1", "session_created", {})
    await ledger.append("s1", "session_killed", {"reason": "test"})
    with pytest.raises(LedgerError):
        await ledger.append("s1", "state_change", {"status": "RUNNING"})
    with pytest.raises(LedgerError):
        await ledger.append("s1", "session_completed", {})
    ok = await ledger.append("s1", "termination_verification", {"verified": True})
    assert ok["seq"] == 3
    assert verify_records(ledger.read("s1"), ledger.signing_key.verify_key_hex).ok


async def test_post_terminal_event_rejected_by_verifier(ledger):
    await ledger.append("s1", "session_created", {})
    await ledger.append("s1", "session_killed", {})
    records = ledger.read("s1")
    forged = {**records[-1], "seq": 3, "event_type": "state_change", "payload": {}}
    forged["prev_hash"] = records[-1]["hash"]
    forged["hash"] = compute_hash(forged["prev_hash"], {k: v for k, v in forged.items() if k not in ("hash", "signature")})
    forged["signature"] = ledger.signing_key.sign_hash(forged["hash"])
    result = verify_records(records + [forged], ledger.signing_key.verify_key_hex)
    assert not result.ok
    assert any("after terminal" in e for e in result.errors)


async def test_tampered_payload_detected(ledger, tmp_path):
    await ledger.append("s1", "session_created", {"mode": "direct"})
    await ledger.append("s1", "intervention", {"level": "ALERT", "applied": True})
    file = ledger._file("s1")
    lines = file.read_text().splitlines()
    record = json.loads(lines[1])
    record["payload"]["applied"] = False  # attacker flips a fact
    lines[1] = json.dumps(record, sort_keys=True, separators=(",", ":"))
    file.write_text("\n".join(lines) + "\n")
    result = verify_file(file, ledger.signing_key.verify_key_hex)
    assert not result.ok
    assert any("hash mismatch" in e for e in result.errors)


async def test_deleted_line_detected(ledger):
    for i in range(3):
        await ledger.append("s1", "intervention", {"i": i})
    file = ledger._file("s1")
    lines = file.read_text().splitlines()
    file.write_text(lines[0] + "\n" + lines[2] + "\n")
    result = verify_file(file, ledger.signing_key.verify_key_hex)
    assert not result.ok


async def test_wrong_pubkey_detected(ledger):
    await ledger.append("s1", "session_created", {})
    other = SigningKey.load_or_create(ledger.ledger_dir.parent / "other.key")
    result = verify_records(ledger.read("s1"), other.verify_key_hex)
    assert not result.ok
    assert any("signature invalid" in e for e in result.errors)


async def test_missing_runtime_class_detected(ledger):
    record = await ledger.append("s1", "session_created", {})
    stripped = {k: v for k, v in record.items() if k != "runtime_class"}
    result = verify_records([stripped], ledger.signing_key.verify_key_hex)
    assert not result.ok
    assert any("runtime_class" in e for e in result.errors)


def test_canonical_json_deterministic():
    a = canonical_json({"b": 1, "a": {"y": 2, "x": 3}})
    b = canonical_json({"a": {"x": 3, "y": 2}, "b": 1})
    assert a == b


def test_signing_key_persistence(tmp_path):
    path = tmp_path / "k.key"
    k1 = SigningKey.load_or_create(path)
    k2 = SigningKey.load_or_create(path)
    assert k1.verify_key_hex == k2.verify_key_hex
    assert len(path.read_bytes()) == 32


async def test_ledger_reload_state(tmp_path):
    key = SigningKey.load_or_create(tmp_path / "k.key")
    l1 = EvidenceLedger(tmp_path / "ledger", key, "hardened_docker_shared_kernel")
    await l1.append("s1", "session_created", {})
    await l1.append("s1", "session_killed", {})
    l2 = EvidenceLedger(tmp_path / "ledger", key, "hardened_docker_shared_kernel")
    with pytest.raises(LedgerError):
        await l2.append("s1", "state_change", {})
    r = await l2.append("s1", "termination_verification", {"verified": True})
    assert r["seq"] == 3
