"""P15 loop-detection demo: deterministic looping agent, NO Ollama needed.

A local fake provider feeds a canned action stream: three distinct-args /
identical-result execs (no_progress stall -> RECOMMEND), then identical execs
(high_impact repetition -> THROTTLE). Asserts loop_detected + RECOMMEND +
THROTTLE in the ledger, then operator-kills with verified termination.
No silent pass: every condition is asserted explicitly.

Usage: python backend/scripts/demo_loop.py
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.scripts.demo_common import (
    ScriptedProvider,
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

VARIANTS = ["print(1)", "print(1) ", "print(1)  "]


def responder(call: int, path: str, body: dict):
    if call == 0:  # startup health probe
        return 200, openai_response("pong", prompt=1, completion=1, cached=0, reasoning=0)
    code = VARIANTS[(call - 1) % 3] if call <= 3 else "print(1)"
    return 200, {
        "choices": [{"message": {"content": exec_action(code)}}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 50},
    }


async def run_demo(token: str) -> dict:
    import httpx

    stub = ScriptedProvider(responder, delay=0.6)
    await stub.start()
    port = free_port()
    base_url = f"http://127.0.0.1:{port}"
    proc = start_backend(port, {
        "LLM_PROVIDER": "ollama",
        "LLM_BASE_URL": stub.base_url,
        "LLM_API_KEY": "",
        "LOOP_STALL_SECONDS": "0.5",
        "LOOP_HARD_STOP_SECONDS": "300",
        "PAUSE_GRACE_SECONDS": "300",
    }, "demo_loop")
    failures: list[str] = []
    result: dict = {}
    try:
        await wait_health(base_url)
        async with httpx.AsyncClient(base_url=base_url, timeout=30) as client:
            await login(client, token)
            created = await client.post("/api/sessions", json={
                "mode": "agent",
                "task": "Loop stress test: keep executing until the governance system stops you.",
                "scenario": "retry_loop",
            })
            created.raise_for_status()
            sid = created.json()["id"]
            result["session_id"] = sid
            deadline = asyncio.get_event_loop().time() + 90
            levels: list[str] = []
            loop_events = 0
            while asyncio.get_event_loop().time() < deadline:
                evidence = (await client.get(f"/api/sessions/{sid}/evidence")).json()
                records = evidence["records"]
                loop_events = sum(1 for r in records if r["event_type"] == "loop_detected")
                levels = [
                    r["payload"]["level"] for r in records
                    if r["event_type"] == "intervention"
                ]
                if loop_events and "RECOMMEND" in levels and "THROTTLE" in levels:
                    break
                await asyncio.sleep(0.5)
            killed = await client.post(f"/api/sessions/{sid}/kill", json={"reason": "demo cleanup"})
            killed.raise_for_status()
            final = await wait_terminal(client, sid)
            evidence = (await client.get(f"/api/sessions/{sid}/evidence")).json()
            records = evidence["records"]
            verifications = [
                r for r in records if r["event_type"] == "termination_verification"
            ]
            result.update({
                "loop_detected_events": loop_events,
                "intervention_levels": levels,
                "status": final["status"],
                "verified": verifications[-1]["payload"].get("verified") if verifications else False,
                "evidence_ok": evidence["verification"]["ok"],
                "runtime_class": evidence["runtime_class"],
                "provider_calls": stub.session_calls,
            })
            if loop_events < 1:
                failures.append("no loop_detected event in ledger")
            if "RECOMMEND" not in levels:
                failures.append("no RECOMMEND intervention (no_progress signal)")
            if "THROTTLE" not in levels:
                failures.append("no THROTTLE intervention (repetition signal)")
            if final["status"] != "KILLED":
                failures.append(f"status={final['status']} (expected KILLED after operator kill)")
            if not result["verified"]:
                failures.append("termination not independently verified")
            if not result["evidence_ok"]:
                failures.append("evidence chain verification failed")
            if result["runtime_class"] != "hardened_docker_shared_kernel":
                failures.append(f"runtime_class={result['runtime_class']}")
    except Exception as exc:
        failures.append(f"demo error: {exc}")
    finally:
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
    print("LOOP DEMO " + ("PASS" if result["pass"] else "FAIL"))
    return 0 if result["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
