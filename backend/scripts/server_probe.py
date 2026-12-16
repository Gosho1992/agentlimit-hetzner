"""Server-side acceptance helpers (P16). Token read in-process from .env;
never in argv, never printed.

  python backend/scripts/server_probe.py session --code "import time; time.sleep(20)"
  python backend/scripts/server_probe.py pack --out /root/pack.zip
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import httpx

from backend.scripts.demo_fail_closed import read_env_file

DEFAULT_BASE_URL = "http://127.0.0.1:8020"


async def _client(base_url: str) -> httpx.AsyncClient:
    token = read_env_file().get("ACCESS_TOKEN")
    if not token:
        print("ABORT: ACCESS_TOKEN missing from .env — fill it in (never printed here).")
        raise SystemExit(2)
    client = httpx.AsyncClient(base_url=base_url, timeout=60)
    resp = await client.post("/api/auth/login", json={"token": token})
    resp.raise_for_status()
    return client


async def make_session(code: str, base_url: str) -> None:
    client = await _client(base_url)
    try:
        resp = await client.post("/api/sessions", json={"mode": "direct", "code": code})
        resp.raise_for_status()
        print(resp.json()["id"])
    finally:
        await client.aclose()


async def fetch_pack(out: str, base_url: str) -> None:
    client = await _client(base_url)
    try:
        sessions = (await client.get("/api/sessions")).json()
        if not sessions:
            print("ABORT: no sessions on the server; run a demo first.")
            raise SystemExit(2)
        sid = sessions[0]["id"]
        resp = await client.get(f"/api/sessions/{sid}/evidence/pack")
        resp.raise_for_status()
        Path(out).write_bytes(resp.content)
        print(f"pack saved: {out} ({len(resp.content)} bytes, session {sid})")
    finally:
        await client.aclose()


def main() -> int:
    parser = argparse.ArgumentParser(description="AgentLimit server acceptance helpers")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    sub = parser.add_subparsers(dest="cmd", required=True)
    session = sub.add_parser("session", help="create a direct session, print its id")
    session.add_argument("--code", required=True)
    pack = sub.add_parser("pack", help="download the newest session's evidence pack")
    pack.add_argument("--out", required=True)
    args = parser.parse_args()
    if args.cmd == "session":
        asyncio.run(make_session(args.code, args.base_url))
    else:
        asyncio.run(fetch_pack(args.out, args.base_url))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
