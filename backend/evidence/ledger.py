"""Evidence ledger: SHA-256 hash chain + Ed25519 signatures (legacy feature 6).

One append-only JSONL file per session. Each record hashes the previous record's
hash plus its own canonical JSON; the hash is signed with the backend's Ed25519
key. Terminal events lock the session: only `termination_verification` may follow.
Every record carries `runtime_class` so exports can never misrepresent isolation.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

from nacl.signing import SigningKey as NaclSigningKey
from nacl.utils import random as nacl_random

GENESIS_PREV_HASH = "0" * 64

TERMINAL_EVENTS = frozenset(
    {
        "session_completed", "session_killed", "session_inference_failed", "session_failed",
        "session_agent_stuck", "session_budget_exceeded",
    }
)
POST_TERMINAL_ALLOWED = frozenset({"termination_verification"})


class LedgerError(Exception):
    pass


def canonical_json(obj: dict) -> bytes:
    return json.dumps(
        obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def compute_hash(prev_hash: str, record_body: dict) -> str:
    return hashlib.sha256(
        bytes.fromhex(prev_hash) + canonical_json(record_body)
    ).hexdigest()


class SigningKey:
    def __init__(self, seed: bytes):
        if len(seed) != 32:
            raise LedgerError("Ed25519 seed must be 32 bytes")
        self._key = NaclSigningKey(seed)
        self.verify_key_hex = self._key.verify_key.encode().hex()

    @classmethod
    def load_or_create(cls, path: Path) -> "SigningKey":
        if path.exists():
            seed = path.read_bytes()
        else:
            seed = nacl_random(32)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(seed)
            if os.name == "posix":
                path.chmod(0o600)
        return cls(seed)

    def sign_hash(self, hash_hex: str) -> str:
        signature = self._key.sign(bytes.fromhex(hash_hex)).signature
        return base64.b64encode(signature).decode("ascii")


class EvidenceLedger:
    def __init__(self, ledger_dir: Path, signing_key: SigningKey, runtime_class: str):
        self.ledger_dir = Path(ledger_dir)
        self.ledger_dir.mkdir(parents=True, exist_ok=True)
        self.signing_key = signing_key
        self.runtime_class = runtime_class
        self._locks: dict[str, asyncio.Lock] = {}
        self._state: dict[str, dict] = {}

    def _file(self, session_id: str) -> Path:
        return self.ledger_dir / f"{session_id}.jsonl"

    def _load_state(self, session_id: str) -> dict:
        if session_id in self._state:
            return self._state[session_id]
        state = {"seq": 0, "hash": GENESIS_PREV_HASH, "terminal": False}
        file = self._file(session_id)
        if file.exists():
            for line in file.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                record = json.loads(line)
                state = {
                    "seq": record["seq"],
                    "hash": record["hash"],
                    "terminal": state["terminal"] or record["event_type"] in TERMINAL_EVENTS,
                }
        self._state[session_id] = state
        return state

    async def append(self, session_id: str, event_type: str, payload: dict) -> dict:
        lock = self._locks.setdefault(session_id, asyncio.Lock())
        async with lock:
            state = self._load_state(session_id)
            if state["terminal"] and event_type not in POST_TERMINAL_ALLOWED:
                raise LedgerError(
                    f"session {session_id} is terminal; cannot append '{event_type}'"
                )
            if state["terminal"] and event_type in TERMINAL_EVENTS:
                raise LedgerError(f"session {session_id} already has a terminal event")
            record_body = {
                "seq": state["seq"] + 1,
                "session_id": session_id,
                "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                "event_type": event_type,
                "payload": payload,
                "runtime_class": self.runtime_class,
                "prev_hash": state["hash"],
            }
            hash_hex = compute_hash(state["hash"], record_body)
            record = {
                **record_body,
                "hash": hash_hex,
                "signature": self.signing_key.sign_hash(hash_hex),
            }
            line = json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
            await asyncio.to_thread(self._write_line, session_id, line)
            self._state[session_id] = {
                "seq": record["seq"],
                "hash": hash_hex,
                "terminal": state["terminal"] or event_type in TERMINAL_EVENTS,
            }
            return record

    def _write_line(self, session_id: str, line: str) -> None:
        with self._file(session_id).open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
            fh.flush()
            os.fsync(fh.fileno())

    def read(self, session_id: str) -> list[dict]:
        file = self._file(session_id)
        if not file.exists():
            return []
        return [
            json.loads(line)
            for line in file.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def last(self, session_id: str) -> dict | None:
        records = self.read(session_id)
        return records[-1] if records else None
