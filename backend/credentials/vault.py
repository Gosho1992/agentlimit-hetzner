"""BYOK credential vault (P12): envelope-encrypted provider keys.

Each credential gets a random DEK; the API key is encrypted with AES-256-GCM
under the DEK, and the DEK is wrapped with the master key (32 random bytes,
base64 at MASTER_KEY_PATH). Only ciphertext + wrapped DEK + masked metadata
touch SQLite. The full key is returned exclusively by get_decrypted() for
in-memory gateway use — never by list/get/health responses, never logged.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import sqlite3
import time
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

import httpx
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from backend.config import Settings, settings as default_settings
from backend.inference.adapter import KEY_REQUIRED, PROVIDER_DEFAULTS, LLMAdapter

_SCHEMA = """
CREATE TABLE IF NOT EXISTS credentials (
    id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    label TEXT NOT NULL,
    masked_key TEXT NOT NULL,
    wrapped_dek TEXT NOT NULL,
    ciphertext TEXT NOT NULL,
    model_config TEXT NOT NULL,
    created_at TEXT NOT NULL,
    last_used_at TEXT,
    is_active INTEGER NOT NULL DEFAULT 1
)
"""

_PUBLIC_COLUMNS = (
    "id, provider, label, masked_key, model_config, created_at, last_used_at, is_active"
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _encrypt(key: bytes, plaintext: bytes) -> str:
    nonce = os.urandom(12)
    sealed = AESGCM(key).encrypt(nonce, plaintext, None)
    return base64.b64encode(nonce + sealed).decode("ascii")


def _decrypt(key: bytes, blob_b64: str) -> bytes:
    raw = base64.b64decode(blob_b64)
    return AESGCM(key).decrypt(raw[:12], raw[12:], None)


def mask_key(api_key: str) -> str:
    if len(api_key) <= 4:
        return "*" * len(api_key)
    return "****" + api_key[-4:]


def mask_secrets(text: str, *secrets: str) -> str:
    for secret in secrets:
        if secret:
            text = text.replace(secret, "****")
    return text


class CredentialVault:
    def __init__(
        self,
        db_path: Path,
        master_key_path: Path,
        settings: Settings | None = None,
        client: httpx.AsyncClient | None = None,
    ):
        self._db_path = Path(db_path)
        self._master_key_path = Path(master_key_path)
        self._cfg = settings or default_settings
        self._client = client
        self._master_key = self._load_or_create_master_key()
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn, conn:
            conn.execute(_SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _load_or_create_master_key(self) -> bytes:
        if self._master_key_path.exists():
            key = base64.b64decode(self._master_key_path.read_text().strip())
        else:
            key = os.urandom(32)
            self._master_key_path.parent.mkdir(parents=True, exist_ok=True)
            self._master_key_path.write_text(base64.b64encode(key).decode("ascii"))
            if os.name == "posix":
                self._master_key_path.chmod(0o600)
            # Windows: best-effort only (user-profile ACLs); see docs/DEV_NOTES.md.
        if len(key) != 32:
            raise ValueError("master key must be 32 bytes")
        return key

    async def store_credential(
        self, provider: str, label: str, api_key: str, models: list[str] | None = None
    ) -> str:
        if provider not in PROVIDER_DEFAULTS:
            raise ValueError(f"unsupported provider: {provider}")
        if provider in KEY_REQUIRED and not api_key:
            raise ValueError(f"api_key is required for provider '{provider}'")
        models = [m for m in (models or []) if m]
        dek = os.urandom(32)
        row = {
            "id": uuid.uuid4().hex[:16],
            "provider": provider,
            "label": label,
            "masked_key": mask_key(api_key),
            "wrapped_dek": _encrypt(self._master_key, dek),
            "ciphertext": _encrypt(dek, api_key.encode("utf-8")),
            "model_config": json.dumps(
                {
                    "models": models,
                    "default_model": models[0] if models else PROVIDER_DEFAULTS[provider][1],
                },
                sort_keys=True,
            ),
            "created_at": _now_iso(),
        }

        def _insert():
            with closing(self._connect()) as conn, conn:
                conn.execute(
                    "INSERT INTO credentials (id, provider, label, masked_key, wrapped_dek,"
                    " ciphertext, model_config, created_at, last_used_at, is_active)"
                    " VALUES (:id, :provider, :label, :masked_key, :wrapped_dek,"
                    " :ciphertext, :model_config, :created_at, NULL, 1)",
                    row,
                )

        await asyncio.to_thread(_insert)
        return row["id"]

    def _row_to_public(self, row: sqlite3.Row) -> dict:
        return {
            "id": row["id"],
            "provider": row["provider"],
            "label": row["label"],
            "masked_key": row["masked_key"],
            "model_config": json.loads(row["model_config"]),
            "created_at": row["created_at"],
            "last_used_at": row["last_used_at"],
            "is_active": bool(row["is_active"]),
        }

    async def get_metadata(self, credential_id: str) -> dict:
        def _select():
            with closing(self._connect()) as conn, conn:
                return conn.execute(
                    f"SELECT {_PUBLIC_COLUMNS} FROM credentials WHERE id = ?",
                    (credential_id,),
                ).fetchone()

        row = await asyncio.to_thread(_select)
        if row is None:
            raise KeyError(credential_id)
        return self._row_to_public(row)

    async def get_decrypted(self, credential_id: str) -> str:
        """Full key, in memory only — for the inference gateway, never for APIs."""
        def _select():
            with closing(self._connect()) as conn, conn:
                return conn.execute(
                    "SELECT wrapped_dek, ciphertext, is_active FROM credentials WHERE id = ?",
                    (credential_id,),
                ).fetchone()

        row = await asyncio.to_thread(_select)
        if row is None or not row["is_active"]:
            raise KeyError(credential_id)
        dek = _decrypt(self._master_key, row["wrapped_dek"])
        return _decrypt(dek, row["ciphertext"]).decode("utf-8")

    async def list_credentials(self) -> list[dict]:
        def _select():
            with closing(self._connect()) as conn, conn:
                return conn.execute(
                    f"SELECT {_PUBLIC_COLUMNS} FROM credentials ORDER BY created_at"
                ).fetchall()

        rows = await asyncio.to_thread(_select)
        return [self._row_to_public(r) for r in rows]

    async def delete_credential(self, credential_id: str) -> bool:
        def _delete():
            with closing(self._connect()) as conn, conn:
                cur = conn.execute("DELETE FROM credentials WHERE id = ?", (credential_id,))
                return cur.rowcount > 0

        return await asyncio.to_thread(_delete)

    async def touch_last_used(self, credential_id: str) -> None:
        def _update():
            with closing(self._connect()) as conn, conn:
                conn.execute(
                    "UPDATE credentials SET last_used_at = ? WHERE id = ?",
                    (_now_iso(), credential_id),
                )

        await asyncio.to_thread(_update)

    async def health_check(self, credential_id: str) -> dict:
        meta = await self.get_metadata(credential_id)
        key = await self.get_decrypted(credential_id)
        cfg = self._cfg.model_copy(
            update={
                "llm_provider": meta["provider"],
                "llm_api_key": key,
                "llm_model": meta["model_config"]["default_model"],
            }
        )
        adapter = LLMAdapter(cfg, client=self._client)
        started = time.monotonic()
        try:
            status = await adapter.health()
            message = mask_secrets(status.detail, key)
            ok = status.ok
        except Exception as exc:
            message = mask_secrets(f"{type(exc).__name__}: {exc}", key)
            ok = False
        finally:
            if self._client is None:
                await adapter.aclose()
        return {
            "status": "ok" if ok else "error",
            "message": message,
            "response_time_ms": round((time.monotonic() - started) * 1000, 1),
        }
