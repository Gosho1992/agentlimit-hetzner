"""Live fail-closed inference proof (F1) on real hardened Docker.

Forces inference failure via process-scoped env overrides only — .env is never
modified and no real API key is used or printed. Each case launches its own
backend subprocess, runs a real agent-mode session, and asserts:

  * session status == INFERENCE_FAILED and clean is False (never a clean close)
  * ledger terminal event session_inference_failed with payload.clean == False
  * independent termination verification present and verified == True
  * offline verifier (verify_ledger.py) exits 0: chain + signatures intact
  * no session_completed event anywhere in the ledger

Cases:
  auth_401_no_retry      local provider stub returns 401 -> AUTH, no retry
                         (exactly 1 provider request), INFERENCE_FAILED.
  retry_exhaustion_429   local provider stub returns 429 -> RATE_LIMIT,
                         1 + LLM_MAX_RETRIES requests, then INFERENCE_FAILED.
  live_auth_invalid_key  best-effort: invalid key against the real OpenAI
                         endpoint (process-scoped override). Explicit SKIP with
                         reason if outbound HTTPS is unreachable.

Usage:
  python backend/scripts/demo_fail_closed.py
"""
from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import httpx

TERMINAL = ("KILLED", "COMPLETED", "INFERENCE_FAILED", "FAILED")
LOG_DIR = ROOT / "data" / "fail_closed_proof"


def read_env_file() -> dict[str, str]:
    values: dict[str, str] = {}
    env_path = ROOT / ".env"
    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.strip().startswith("#"):
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip()
    return values


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class ProviderStub:
    """Minimal HTTP server that answers every POST with a fixed status."""

    def __init__(self, status: int, reason: str):
        self.status = status
        self.reason = reason
        self.requests = 0
        self.port = free_port()
        self._server: asyncio.AbstractServer | None = None

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            length = 0
            for line in head.decode("latin-1").split("\r\n"):
                if line.lower().startswith("content-length:"):
                    length = int(line.split(":", 1)[1].strip())
            if length:
                await reader.readexactly(length)
            self.requests += 1
            body = json.dumps({"error": {"message": self.reason}}).encode()
            writer.write(
                f"HTTP/1.1 {self.status} {self.reason}\r\n"
                f"Content-Type: application/json\r\n"
                f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
                + body
            )
            await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()

    async def start(self):
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", self.port)

    async def stop(self):
        if self._server:
            self._server.close()
            await self._server.wait_closed()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"


def start_backend(port: int, overrides: dict[str, str], log_name: str) -> subprocess.Popen:
    env = {**os.environ, **overrides, "HOST": "127.0.0.1", "PORT": str(port)}
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_file = open(LOG_DIR / f"{log_name}.log", "w", encoding="utf-8")
    return subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(ROOT), env=env, stdout=log_file, stderr=subprocess.STDOUT,
    )


async def wait_health(base_url: str, timeout: float = 60.0) -> None:
    deadline = time.monotonic() + timeout
    async with httpx.AsyncClient(base_url=base_url, timeout=5) as client:
        while time.monotonic() < deadline:
            try:
                if (await client.get("/health")).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            await asyncio.sleep(0.5)
    raise RuntimeError(f"backend at {base_url} did not become healthy in {timeout}s")


def stop_backend(proc: subprocess.Popen) -> None:
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=10)


async def run_case(name: str, overrides: dict[str, str], env_values: dict[str, str],
                   stub: ProviderStub | None, expected_kind: str,
                   expected_requests: int | None) -> dict:
    port = free_port()
    base_url = f"http://127.0.0.1:{port}"
    proc = start_backend(port, overrides, name)
    failures: list[str] = []
    result: dict = {"case": name}
    try:
        await wait_health(base_url)
        if stub:
            stub.requests = 0  # startup health check already hit the stub once; count session calls only
        async with httpx.AsyncClient(base_url=base_url, timeout=30) as client:
            login = await client.post("/api/auth/login", json={"token": env_values["ACCESS_TOKEN"]})
            login.raise_for_status()
            created = await client.post("/api/sessions", json={
                "mode": "agent",
                "task": "Compute 2+2 in the sandbox and finish.",
                "budgets": {"wall_seconds": 60},
            })
            created.raise_for_status()
            sid = created.json()["id"]
            result["session_id"] = sid
            deadline = time.monotonic() + 120
            session = created.json()
            while time.monotonic() < deadline:
                session = (await client.get(f"/api/sessions/{sid}")).json()
                if session["status"] in TERMINAL:
                    break
                await asyncio.sleep(0.5)
            evidence = (await client.get(f"/api/sessions/{sid}/evidence")).json()

        records = evidence["records"]
        types = [r["event_type"] for r in records]
        terminal_events = [r for r in records if r["event_type"] == "session_inference_failed"]
        verifications = [r for r in records if r["event_type"] == "termination_verification"]
        failed_calls = [r for r in records if r["event_type"] == "inference_call" and not r["payload"].get("ok")]
        result.update({
            "status": session["status"],
            "clean": session.get("clean"),
            "error_kind": failed_calls[0]["payload"].get("error_kind") if failed_calls else None,
            "provider_requests": stub.requests if stub else None,
            "runtime_class": evidence["runtime_class"],
            "evidence_ok": evidence["verification"]["ok"],
            "ledger_records": len(records),
        })

        if session["status"] != "INFERENCE_FAILED":
            failures.append(f"status={session['status']} (expected INFERENCE_FAILED)")
        if session.get("clean") is not False:
            failures.append(f"clean={session.get('clean')} (expected False)")
        if len(terminal_events) != 1 or terminal_events[0]["payload"].get("clean") is not False:
            failures.append("ledger must record exactly one session_inference_failed with clean=False")
        if "session_completed" in types:
            failures.append("session_completed present — fail-closed violated")
        if not verifications or not verifications[-1]["payload"].get("verified"):
            failures.append("termination not independently verified")
        if len(failed_calls) != 1:
            failures.append(f"expected 1 failed inference_call event, got {len(failed_calls)}")
        elif expected_kind and failed_calls[0]["payload"].get("error_kind") != expected_kind:
            failures.append(f"error_kind={failed_calls[0]['payload'].get('error_kind')} (expected {expected_kind})")
        if expected_requests is not None and stub and stub.requests != expected_requests:
            failures.append(f"provider requests={stub.requests} (expected {expected_requests})")
        if evidence["runtime_class"] != "hardened_docker_shared_kernel":
            failures.append(f"runtime_class={evidence['runtime_class']}")
        if not evidence["verification"]["ok"]:
            failures.append("API evidence verification failed")

        ledger_file = ROOT / "data" / "ledger" / f"{sid}.jsonl"
        offline = subprocess.run(
            [sys.executable, str(ROOT / "backend" / "scripts" / "verify_ledger.py"),
             str(ledger_file), "--pubkey", evidence["pubkey"]],
            cwd=str(ROOT), capture_output=True, text=True, timeout=60,
        )
        result["offline_verifier_exit"] = offline.returncode
        if offline.returncode != 0:
            failures.append(f"offline verifier exit={offline.returncode}: {offline.stdout.strip()}")
    except Exception as exc:
        failures.append(f"case error: {exc}")
    finally:
        stop_backend(proc)
    result["failures"] = failures
    result["pass"] = not failures
    return result


def egress_ok(host: str, port: int = 443, timeout: float = 5.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


async def main() -> int:
    env_values = read_env_file()
    if not env_values.get("ACCESS_TOKEN"):
        print("PROOF ABORT: ACCESS_TOKEN missing from .env — fill it in (never printed here).")
        return 2
    max_retries = int(env_values.get("LLM_MAX_RETRIES") or 2)
    results: list[dict] = []

    stub_auth = ProviderStub(401, "Unauthorized")
    await stub_auth.start()
    try:
        results.append(await run_case(
            "auth_401_no_retry",
            {"LLM_PROVIDER": "ollama", "LLM_BASE_URL": stub_auth.base_url, "LLM_API_KEY": ""},
            env_values, stub_auth, "auth", 1,
        ))
    finally:
        await stub_auth.stop()

    stub_retry = ProviderStub(429, "Too Many Requests")
    await stub_retry.start()
    try:
        results.append(await run_case(
            "retry_exhaustion_429",
            {"LLM_PROVIDER": "ollama", "LLM_BASE_URL": stub_retry.base_url, "LLM_API_KEY": ""},
            env_values, stub_retry, "rate_limit", 1 + max_retries,
        ))
    finally:
        await stub_retry.stop()

    if egress_ok("api.openai.com"):
        results.append(await run_case(
            "live_auth_invalid_key",
            {"LLM_PROVIDER": "openai", "LLM_BASE_URL": "",
             "LLM_API_KEY": "invalid-key-fail-closed-proof"},
            env_values, None, "auth", None,
        ))
    else:
        results.append({
            "case": "live_auth_invalid_key", "pass": True, "skipped": True,
            "skip_reason": "no outbound HTTPS to api.openai.com; local 401 stub case covers the auth path",
            "failures": [],
        })

    print(json.dumps(results, indent=2))
    ok = all(r["pass"] for r in results)
    print("FAIL-CLOSED PROOF " + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))