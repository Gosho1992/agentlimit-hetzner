"""Deterministic runaway demo (F7): CPU-burning direct-mode session, NO LLM.

Modes:
  --fake   in-process simulated runtime; runs on any machine without Docker.
           Evidence carries runtime_class="simulated" (never mistaken for real).
  default  HTTP against a running backend using real hardened Docker.

Usage:
  python backend/scripts/demo_runaway.py --fake
  python backend/scripts/demo_runaway.py --base-url http://127.0.0.1:8000 --token <ACCESS_TOKEN>

The ladder fires ALERT -> RECOMMEND -> THROTTLE -> PAUSE -> KILL deterministically:
CPU budget is small, throttle slows the burn, and wall-clock keeps accruing while
paused so KILL is guaranteed even without operator action.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.scenarios import RUNAWAY_CODE


def ladder_from_events(events: list[dict]) -> list[str]:
    levels = []
    for event in events:
        kind = event["event_type"]
        if kind == "intervention":
            levels.append(event["payload"]["level"])
        elif kind == "pause":
            levels.append("PAUSE")
        elif kind == "session_killed":
            levels.append("KILL")
    return levels


async def run_fake_demo(ledger_dir: str | None = None, key_path: str | None = None) -> dict:
    from backend.config import Settings
    from backend.evidence.ledger import EvidenceLedger, SigningKey
    from backend.runtime.fake import FakeRuntime
    from backend.sessions import SessionManager

    cfg = Settings(
        _env_file=None,
        governor_sample_ms=5,
        pause_grace_seconds=0.1,
        ledger_dir=ledger_dir or "data/fake_demo_ledger",
        signing_key_path=key_path or "data/fake_demo.key",
    )
    key = SigningKey.load_or_create(cfg.signing_key_file)
    ledger = EvidenceLedger(cfg.ledger_path, key, "simulated")
    runtime = FakeRuntime()

    async def blocking_exec(handle, code, timeout):
        await asyncio.sleep(timeout)  # cancelled when the governor kills
        raise RuntimeError("unreachable")

    runtime.exec_code = blocking_exec
    manager = SessionManager(runtime, ledger, cfg)
    await manager.start()
    try:
        record = await manager.create(
            mode="direct", role="operator", code=RUNAWAY_CODE, scenario="runaway",
            budget_overrides={"cpu_seconds": 1.0, "wall_seconds": 3.0},
        )
        runtime.profile(record.id).burn_rate = 2.0
        deadline = time.monotonic() + 10
        while record.status not in ("KILLED", "FAILED", "COMPLETED") and time.monotonic() < deadline:
            await asyncio.sleep(0.02)
        events = ledger.read(record.id)
        return {
            "session_id": record.id,
            "status": record.status,
            "ladder": ladder_from_events(events),
            "verified": events[-1]["payload"].get("verified") if events else False,
            "runtime_class": "simulated",
            "ledger_path": str(ledger._file(record.id)),
            "pubkey": key.verify_key_hex,
        }
    finally:
        await manager.shutdown()


async def run_http_demo(base_url: str, token: str | None, cpu_budget: float, wall_budget: float) -> dict:
    import httpx

    async with httpx.AsyncClient(base_url=base_url, timeout=30) as client:
        if token:
            resp = await client.post("/api/auth/login", json={"token": token})
            resp.raise_for_status()
        resp = await client.post(
            "/api/sessions",
            json={
                "mode": "direct", "code": RUNAWAY_CODE, "scenario": "runaway",
                "budgets": {"cpu_seconds": cpu_budget, "wall_seconds": wall_budget},
            },
        )
        resp.raise_for_status()
        session = resp.json()
        sid = session["id"]
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            session = (await client.get(f"/api/sessions/{sid}")).json()
            if session["status"] in ("KILLED", "FAILED", "COMPLETED", "INFERENCE_FAILED"):
                break
            await asyncio.sleep(0.5)
        evidence = (await client.get(f"/api/sessions/{sid}/evidence")).json()
        events = evidence["records"]
        return {
            "session_id": sid,
            "status": session["status"],
            "ladder": ladder_from_events(events),
            "verified": events[-1]["payload"].get("verified") if events else False,
            "runtime_class": evidence["runtime_class"],
            "evidence_ok": evidence["verification"]["ok"],
            "pubkey": evidence["pubkey"],
        }


def main() -> int:
    parser = argparse.ArgumentParser(description="AgentLimit runaway demo (no LLM required)")
    parser.add_argument("--fake", action="store_true", help="simulated runtime, no Docker needed")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--token", default=None, help="ACCESS_TOKEN for the backend")
    parser.add_argument("--cpu-budget", type=float, default=4.0)
    parser.add_argument("--wall-budget", type=float, default=8.0)
    args = parser.parse_args()

    if args.fake:
        result = asyncio.run(run_fake_demo())
    else:
        result = asyncio.run(run_http_demo(args.base_url, args.token, args.cpu_budget, args.wall_budget))

    print(json.dumps(result, indent=2))
    ok = result["status"] == "KILLED" and result["verified"]
    expected = ["ALERT", "RECOMMEND", "THROTTLE", "PAUSE", "KILL"]
    ok = ok and result["ladder"] == expected
    print("DEMO " + ("PASS" if ok else "FAIL") + f": ladder={result['ladder']} verified={result['verified']}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
