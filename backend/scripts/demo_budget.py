"""P15 budget-enforcement demo: session envelope $0.10, NO Ollama needed.

Fake provider priced via the registry (claude-opus-4-1, 500+500 tokens =
$0.045/call). Asserts: BUDGET_EXCEEDED end-state, budget_exceeded ledger event
with envelope scope, total spend <= cap, independently verified termination.
The first provider response is gated until the envelope is installed.

Usage: python backend/scripts/demo_budget.py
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
    anthropic_response,
    exec_action,
    login,
    openai_response,
    wait_terminal,
)
from backend.scripts.demo_fail_closed import (
    free_port,
    read_env_file,
    start_backend,
    stop_backend,
    wait_health,
)

CAP = 0.10
CALL_COST = 0.045  # (500*15 + 500*75) / 1e6 for claude-opus-4-1


def responder(call: int, path: str, body: dict):
    if call == 0 or not path.endswith("/messages"):  # startup health probe
        return 200, openai_response("pong", prompt=1, completion=1, cached=0, reasoning=0)
    return 200, anthropic_response(exec_action(f"print({call})"))


async def run_demo(token: str) -> dict:
    import httpx

    key = "sk-demo-budget-" + secrets.token_hex(16)  # throwaway, never printed
    stub = ScriptedProvider(responder)
    stub.gate = asyncio.Event()
    await stub.start()
    port = free_port()
    base_url = f"http://127.0.0.1:{port}"
    proc = start_backend(port, {
        "LLM_PROVIDER": "ollama",
        "LLM_BASE_URL": stub.base_url,
        "LLM_API_KEY": "",
    }, "demo_budget")
    failures: list[str] = []
    result: dict = {"cap_usd": CAP, "masked_key": "****" + key[-4:]}
    credential_id = None
    sid = None
    try:
        await wait_health(base_url)
        async with httpx.AsyncClient(base_url=base_url, timeout=30) as client:
            await login(client, token)
            stored = await client.post("/api/credentials", json={
                "provider": "anthropic", "label": "p15-demo-budget",
                "api_key": key, "models": ["claude-opus-4-1"],
            })
            stored.raise_for_status()
            credential_id = stored.json()["id"]
            created = await client.post("/api/sessions", json={
                "mode": "agent", "task": "loop until the budget stops you",
                "credential_id": credential_id,
            })
            created.raise_for_status()
            sid = created.json()["id"]
            result["session_id"] = sid
            envelope = await client.post("/api/budgets", json={
                "scope": "session", "scope_id": sid, "max_cost_usd": CAP,
            })
            envelope.raise_for_status()
            stub.gate.set()
            final = await wait_terminal(client, sid)
            result["status"] = final["status"]
            if final["status"] != "BUDGET_EXCEEDED":
                failures.append(f"status={final['status']} (expected BUDGET_EXCEEDED)")
            if final.get("clean") is not False:
                failures.append("clean must be False on budget exceed")
            evidence = (await client.get(f"/api/sessions/{sid}/evidence")).json()
            records = evidence["records"]
            types = [r["event_type"] for r in records]
            if "budget_exceeded" not in types:
                failures.append("no budget_exceeded ledger event")
            else:
                exceeded = next(r["payload"] for r in records if r["event_type"] == "budget_exceeded")
                result["envelope"] = {"scope": exceeded.get("scope"), "scope_id": exceeded.get("scope_id")}
                if exceeded.get("scope") != "session":
                    failures.append("budget_exceeded event missing session envelope scope")
            if "session_budget_exceeded" not in types:
                failures.append("no session_budget_exceeded terminal event")
            spend = sum(
                r["payload"]["cost_usd"] for r in records
                if r["event_type"] == "inference_call" and r["payload"].get("ok")
            )
            result["spend_usd"] = round(spend, 8)
            result["provider_calls"] = stub.session_calls
            if spend > CAP:
                failures.append(f"spend ${spend} exceeds cap ${CAP}")
            verifications = [r for r in records if r["event_type"] == "termination_verification"]
            result["verified"] = verifications[-1]["payload"].get("verified") if verifications else False
            if not result["verified"]:
                failures.append("termination not independently verified")
            if not evidence["verification"]["ok"]:
                failures.append("evidence chain verification failed")
            result["evidence_ok"] = evidence["verification"]["ok"]
    except Exception as exc:
        failures.append(f"demo error: {exc}")
    finally:
        try:
            async with httpx.AsyncClient(base_url=base_url, timeout=10) as client:
                await login(client, token)
                if credential_id:
                    await client.delete(f"/api/credentials/{credential_id}")
                if sid:
                    await client.delete(f"/api/budgets/session/{sid}")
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
    print("BUDGET DEMO " + ("PASS" if result["pass"] else "FAIL"))
    return 0 if result["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
