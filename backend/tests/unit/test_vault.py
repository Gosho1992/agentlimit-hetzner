"""P12 unit tests: BYOK vault envelope encryption + masked credential API.

Runs entirely on Windows (no Docker). Provider health checks use an injected
httpx MockTransport, including a fake provider that echoes the key back in an
error body — responses must stay masked.
"""
from __future__ import annotations

import base64
import json

import httpx
import pytest
from fastapi import FastAPI

from backend.api import auth as auth_mod
from backend.api import credentials as credentials_api
from backend.config import PROJECT_ROOT, settings
from backend.credentials.vault import CredentialVault, mask_key
from backend.inference.usage import UsageDB

TOKEN = "t" * 32
KEY = "sk-test-p12-" + "a" * 32 + "wxyz"


def pinned_cfg():
    # Machine-level LLM_* env vars override .env (see docs/DEV_NOTES.md);
    # pin every LLM field so tests never depend on the user's environment.
    return settings.model_copy(
        update={
            "llm_provider": "openai",
            "llm_base_url": "",
            "llm_api_key": "",
            "llm_model": "",
            "llm_max_retries": 0,
            "llm_health_timeout_seconds": 5.0,
        }
    )


@pytest.fixture
def vault(tmp_path):
    return CredentialVault(tmp_path / "vault.db", tmp_path / "master.key", pinned_cfg())


async def test_roundtrip_decrypt_equals_original(vault):
    credential_id = await vault.store_credential("openai", "test key", KEY, ["gpt-4o-mini"])
    assert await vault.get_decrypted(credential_id) == KEY


async def test_db_at_rest_contains_no_plaintext_key(vault, tmp_path):
    await vault.store_credential("openai", "test key", KEY)
    raw = (tmp_path / "vault.db").read_bytes()
    assert KEY.encode("utf-8") not in raw
    assert KEY[-4:].encode("utf-8") in raw  # masked last-4 metadata is expected


async def test_master_key_created_and_gitignored(vault, tmp_path):
    master = tmp_path / "master.key"
    assert master.exists()
    assert len(base64.b64decode(master.read_text().strip())) == 32
    gitignore = (PROJECT_ROOT / ".gitignore").read_text(encoding="utf-8")
    assert ".master.key" in gitignore


async def test_list_returns_masked_metadata_only(vault):
    credential_id = await vault.store_credential("openai", "test key", KEY, ["gpt-4o-mini"])
    listed = await vault.list_credentials()
    assert len(listed) == 1
    entry = listed[0]
    assert entry["id"] == credential_id
    assert entry["masked_key"] == mask_key(KEY) == "****wxyz"
    assert "wrapped_dek" not in entry and "ciphertext" not in entry
    assert KEY not in json.dumps(listed)
    meta = await vault.get_metadata(credential_id)
    assert "wrapped_dek" not in meta and "ciphertext" not in meta
    assert meta["model_config"]["default_model"] == "gpt-4o-mini"


async def test_delete_removes_row(vault):
    credential_id = await vault.store_credential("openai", "test key", KEY)
    assert await vault.delete_credential(credential_id) is True
    assert await vault.list_credentials() == []
    with pytest.raises(KeyError):
        await vault.get_decrypted(credential_id)
    assert await vault.delete_credential(credential_id) is False


async def test_short_key_fully_masked(vault):
    credential_id = await vault.store_credential("openai", "short", "abcd")
    entry = (await vault.list_credentials())[0]
    assert entry["masked_key"] == "****"
    assert await vault.get_decrypted(credential_id) == "abcd"


async def test_health_check_ok(vault):
    def handler(request):
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "pong"}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
            },
        )

    vault._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    credential_id = await vault.store_credential("openai", "test key", KEY)
    result = await vault.health_check(credential_id)
    assert result["status"] == "ok"
    assert result["response_time_ms"] >= 0
    assert KEY not in json.dumps(result)
    await vault._client.aclose()


async def test_health_check_masks_echoed_key(vault):
    def handler(request):
        # Malicious/broken provider echoes the submitted key in its error body.
        return httpx.Response(400, json={"error": {"message": f"rejected key {KEY}"}})

    vault._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    credential_id = await vault.store_credential("openai", "test key", KEY)
    result = await vault.health_check(credential_id)
    assert result["status"] == "error"
    assert KEY not in result["message"]
    assert KEY not in json.dumps(result)
    assert "****" in result["message"]
    await vault._client.aclose()


@pytest.fixture
async def api(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "access_token", TOKEN)
    monkeypatch.setattr(settings, "guest_mode", False)
    auth_mod._login_attempts.clear()
    vault = CredentialVault(tmp_path / "vault.db", tmp_path / "master.key", pinned_cfg())
    usage_db = UsageDB(tmp_path / "usage.db")
    app = FastAPI()
    app.include_router(auth_mod.router)
    app.include_router(credentials_api.router)
    app.state.vault = vault
    app.state.usage_db = usage_db
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client, vault, usage_db, app


async def login(client):
    resp = await client.post("/api/auth/login", json={"token": TOKEN})
    assert resp.status_code == 200


async def test_api_store_list_delete_masked(api):
    client, *_ = api
    await login(client)
    stored = await client.post(
        "/api/credentials",
        json={"provider": "openai", "label": "byok", "api_key": KEY, "models": ["gpt-4o-mini"]},
    )
    assert stored.status_code == 200
    body = stored.json()
    assert body["masked"] == "****wxyz"
    assert KEY not in stored.text
    credential_id = body["id"]

    listed = await client.get("/api/credentials")
    assert listed.status_code == 200
    assert KEY not in listed.text
    assert "wrapped_dek" not in listed.text and "ciphertext" not in listed.text
    assert listed.json()[0]["masked_key"] == "****wxyz"

    deleted = await client.delete(f"/api/credentials/{credential_id}")
    assert deleted.status_code == 200
    assert (await client.get("/api/credentials")).json() == []
    assert (await client.delete(f"/api/credentials/{credential_id}")).status_code == 404


async def test_api_requires_operator(api, monkeypatch):
    client, *_ = api
    assert (await client.get("/api/credentials")).status_code == 401
    assert (
        await client.post(
            "/api/credentials",
            json={"provider": "openai", "label": "x", "api_key": KEY},
        )
    ).status_code == 401
    monkeypatch.setattr(settings, "guest_mode", True)
    assert (await client.get("/api/credentials")).status_code == 403


async def test_api_validation(api):
    client, *_ = api
    await login(client)
    bad_provider = await client.post(
        "/api/credentials", json={"provider": "nope", "label": "x", "api_key": KEY}
    )
    assert bad_provider.status_code == 400
    missing_key = await client.post(
        "/api/credentials", json={"provider": "openai", "label": "x", "api_key": ""}
    )
    assert missing_key.status_code == 400


async def test_api_health_check_masks_echoed_key(api):
    client, vault, _, app = api
    await login(client)

    def handler(request):
        return httpx.Response(400, json={"error": {"message": f"rejected key {KEY}"}})

    vault._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    stored = await client.post(
        "/api/credentials", json={"provider": "openai", "label": "x", "api_key": KEY}
    )
    credential_id = stored.json()["id"]
    result = await client.post(f"/api/credentials/{credential_id}/health-check")
    assert result.status_code == 200
    assert result.json()["status"] == "error"
    assert KEY not in result.text
    assert (
        await client.post("/api/credentials/does-not-exist/health-check")
    ).status_code == 404
    await vault._client.aclose()
