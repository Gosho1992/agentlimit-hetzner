"""P15 BYOK demo: throwaway credential + fake provider, NO Ollama needed.

Stores a locally generated throwaway key via the API, runs a real agent session
on hardened Docker, and asserts mid-run that the sandbox env contains NO key
material, that a usage row was recorded with tokens+cost, and that credential
responses stay masked. The key is never printed (masked last-4 only).

Usage: python backend/scripts/demo_byok.py
"""
from __future__ import annotations

import asyncio
import json
import secrets
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.scripts.demo_common import (
    ScriptedProvider,
    exec_action,
    finish_action,
    login,
    openai_response,
    sandbox_env_for_session,
    wait_terminal,
)
from backend.scripts.demo_fail_closed import (
    free_port,
    read_env_file,
    start_backend,
    stop_backend,
    wait_health,
)


def responder(call: int, path: str, body: dict):
    if call == 0:  # startup health probe
        return 200, openai_response("pong", prompt=1, completion=1, cached=0, reasoning=0)
    if call == 1:
        return 200, openai_response(exec_action("import time; time.sleep(1.5); print(42)"))
    return 200, openai_response(finish_action("printed 42"))


async def run_demo(token: str) -> dict:
    import httpx

    key = "sk-demo-byok-" + secrets.token_hex(16)  # throwaway, never printed
    stub = ScriptedProvider(responder)
    await stub.start()
    port = free_port()
    base_url = f"http://127.0.0.1:{port}"
    proc = start_backend(port, {
        "LLM_PROVIDER": "ollama",
        "LLM_BASE_URL": stub.base_url,
        "LLM_API_KEY": "",
    }, "demo_byok")
    failures: list[str] = []
    result: dict = {"masked_key": "****" + key[-4:]}
    credential_id = None
    try:
        await wait_health(base_url)
        async with httpx.AsyncClient(base_url=base_url, timeout=30) as client:
            await login(client, token)
            stored = await client.post("/api/credentials", json={
                "provider": "openai", "label": "p15-demo-byok",
                "api_key": key, "models": ["gpt-4o-mini"],
            })
            stored.raise_for_status()
            credential_id = stored.json()["id"]
            if key in stored.text:
                failures.append("store response leaked the full key")
            created = await client.post("/api/sessions", json={
                "mode": "agent", "task": "print 42 then finish",
                "credential_id": credential_id,
            })
            created.raise_for_status()
            sid = created.json()["id"]
            result["session_id"] = sid
            await asyncio.sleep(0.4)  # let the first exec start (sleeps 1.5s)
            try:
                env = sandbox_env_for_session(sid)
                result["sandbox_env_entries"] = len(env)
                if any(key in entry for entry in env):
                    failures.append("SANDBOX ENV CONTAINS THE KEY")
                if any(entry.startswith(("LLM_API_KEY=", "ACCESS_TOKEN=")) for entry in env):
                    failures.append("sandbox env carries backend secret names")
            except RuntimeError as exc:
                failures.append(f"mid-run env attestation failed: {exc}")
            final = await wait_terminal(client, sid)
            result["status"] = final["status"]
            if final["status"] != "COMPLETED" or final.get("clean") is not True:
                failures.append(f"session ended {final['status']} clean={final.get('clean')}")
            rows = [
                r for r in (await client.get("/api/usage/by-session")).json()
                if r["session_id"] == sid
            ]
            if not rows:
                failures.append("no usage row recorded")
            else:
                row = rows[0]
                result["usage"] = {
                    "input_tokens": row["input_tokens"],
                    "output_tokens": row["output_tokens"],
                    "cost_usd": row["cost_usd"],
                }
                if row["input_tokens"] <= 0 or row["output_tokens"] <= 0 or row["cost_usd"] <= 0:
                    failures.append("usage row missing tokens/cost")
            listed = await client.get("/api/credentials")
            if key in listed.text:
                failures.append("credential list leaked the full key")
            if "wrapped_dek" in listed.text or "ciphertext" in listed.text:
                failures.append("credential list exposed encryption material")
            if f"Bearer {key}" not in stub.auth_headers:
                failures.append("gateway never authenticated with the decrypted key")
            evidence = (await client.get(f"/api/sessions/{sid}/evidence")).json()
            if key in json.dumps(evidence["records"]):
                failures.append("ledger contains key material")
            if not evidence["verification"]["ok"]:
                failures.append("evidence chain verification failed")
            result["evidence_ok"] = evidence["verification"]["ok"]
    except Exception as exc:
        failures.append(f"demo error: {exc}")
    finally:
        if credential_id:
            try:
                async with httpx.AsyncClient(base_url=base_url, timeout=10) as client:
                    await login(client, token)
                    await client.delete(f"/api/credentials/{credential_id}")
            except Exception:
                pass
        stop_backend(proc)
        await stub.stop()
    result["failures"] = failures
    result["pass"] = not failures
    return result


def main() -> int:
    env_values = read_env_file()
    if not env_values.get("ACCESS_TOKEN"):
        print("DEMO ABORT: ACCESS_TOKEN missing from .env — fill it in (never printed here).")
        return 2
    result = asyncio.run(run_demo(env_values["ACCESS_TOKEN"]))
    print(json.dumps(result, indent=2))
    print("BYOK DEMO " + ("PASS" if result["pass"] else "FAIL"))
    return 0 if result["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
