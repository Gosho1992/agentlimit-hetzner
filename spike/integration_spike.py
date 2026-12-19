"""Phase 2 integration spike — OpenMinion tool calls governed by AgentLimit.

Additive-only: imports backend.runtime / backend.evidence READ-ONLY and writes
spike-local state under spike/p2_data/ (never the live service's data/ dir).
No secrets in this file: OPENAI_API_KEY is loaded by the operator shell from
/root/.secrets/agentlimit.env before running.

Architecture: OpenMinion owns the agent loop and provider calls. The
``run_python_governed`` tool executes code ONLY inside HardenedDockerRuntime
(network=none, read-only rootfs, cap_drop=ALL, seccomp, user=nobody) and every
execution is appended to the EvidenceLedger SHA-256 hash chain with Ed25519
signatures. All backend coroutines run on ONE dedicated event-loop thread so
the ledger's per-session asyncio.Lock never crosses loops.

Usage: python integration_spike.py [session_id] [model]

ACCEPTANCE: run_state completed; stats.tool_calls >= 1; the sandbox-computed
value appears in the answer; ledger chain + signatures verify; the container
is killed with a verified termination proof.
"""
from __future__ import annotations

import asyncio
import base64
import json
import sys
import threading
from pathlib import Path

SPIKE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SPIKE_DIR.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from nacl.signing import VerifyKey  # noqa: E402

from backend.config import Settings  # noqa: E402
from backend.evidence.ledger import (  # noqa: E402
    GENESIS_PREV_HASH,
    EvidenceLedger,
    SigningKey,
    compute_hash,
)
from backend.runtime.hetzner_docker import HardenedDockerRuntime  # noqa: E402
from openminion import Agent, ProviderError, TurnTimeoutError, tool  # noqa: E402

EXEC_TIMEOUT_SECONDS = 30.0
EXPECTED_VALUE = "2870"  # sum(i*i for i in range(1, 21))
RECORD_BODY_KEYS = (
    "seq", "session_id", "ts", "event_type", "payload", "runtime_class", "prev_hash",
)


class GovernedExecutor:
    """Owns the hardened container, the evidence ledger, and one event loop."""

    def __init__(self, session_id: str):
        self.session_id = session_id
        self._cfg = Settings(
            ledger_dir=str(SPIKE_DIR / "p2_data" / "ledger"),
            signing_key_path=str(SPIKE_DIR / "p2_data" / "keys" / "ed25519.key"),
        )
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._thread.start()
        self._runtime = HardenedDockerRuntime(settings=self._cfg)
        self._key = SigningKey.load_or_create(self._cfg.signing_key_file)
        self._ledger = EvidenceLedger(
            self._cfg.ledger_path, self._key, self._runtime.runtime_class
        )
        self._handle = None
        self.exec_count = 0
        print(
            f"[runtime] class={self._runtime.runtime_class} "
            f"image={self._cfg.container_image}"
        )
        print(f"[ledger] dir={self._cfg.ledger_path}")

    def _submit(self, coro, timeout: float):
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout=timeout)

    async def _execute(self, code: str):
        if self._handle is None:
            spec = self._runtime.build_spec(self.session_id)
            self._handle = await self._runtime.create(spec)
            print(
                f"[container] created name={self._handle.container_name} "
                f"id={self._handle.container_id[:12]}"
            )
        result = await self._runtime.exec_code(
            self._handle, code, timeout=EXEC_TIMEOUT_SECONDS
        )
        self.exec_count += 1
        record = await self._ledger.append(
            self.session_id,
            "governed_exec",
            {
                "code": code,
                "exit_code": result.exit_code,
                "stdout": result.stdout,
                "stderr": result.stderr,
                "duration_ms": result.duration_ms,
                "timed_out": result.timed_out,
                "container_id": self._handle.container_id,
                "container_name": self._handle.container_name,
            },
        )
        print(
            f"[exec] exit_code={result.exit_code} "
            f"duration_ms={result.duration_ms:.0f} timed_out={result.timed_out} "
            f"ledger_seq={record['seq']}"
        )
        return result

    def execute(self, code: str):
        return self._submit(self._execute(code), timeout=120.0)

    async def _finalize(self, success: bool):
        proof = None
        if self._handle is not None:
            proof = await self._runtime.kill(self._handle)
            print(
                f"[kill] verified={proof.verified} "
                f"container_gone={proof.container_gone} "
                f"processes_gone={proof.processes_gone} "
                f"cgroup_gone={proof.cgroup_gone}"
            )
            await self._ledger.append(
                self.session_id,
                "termination_verification",
                {
                    "container_id": self._handle.container_id,
                    "container_gone": proof.container_gone,
                    "cgroup_gone": proof.cgroup_gone,
                    "processes_gone": proof.processes_gone,
                    "verified": proof.verified,
                    "detail": proof.detail,
                },
            )
        await self._ledger.append(
            self.session_id,
            "session_completed" if success else "session_failed",
            {"exec_count": self.exec_count, "success": success},
        )
        return proof

    def finalize(self, success: bool):
        return self._submit(self._finalize(success), timeout=60.0)

    def exec_records(self) -> list[dict]:
        return [
            r
            for r in self._ledger.read(self.session_id)
            if r["event_type"] == "governed_exec"
        ]

    def verify_chain(self) -> bool:
        """Independently re-hash every record and verify its Ed25519 signature."""
        records = self._ledger.read(self.session_id)
        if not records:
            print("[ledger] no records found")
            return False
        verify_key = VerifyKey(bytes.fromhex(self._key.verify_key_hex))
        prev = GENESIS_PREV_HASH
        for record in records:
            body = {k: record[k] for k in RECORD_BODY_KEYS}
            if record["prev_hash"] != prev:
                print(f"[ledger] BROKEN prev_hash link at seq={record['seq']}")
                return False
            hash_hex = compute_hash(prev, body)
            if hash_hex != record["hash"]:
                print(f"[ledger] BAD hash at seq={record['seq']}")
                return False
            verify_key.verify(
                bytes.fromhex(hash_hex), base64.b64decode(record["signature"])
            )
            print(
                f"[ledger] seq={record['seq']} event={record['event_type']} "
                f"hash={hash_hex[:12]}... signature=OK"
            )
            prev = hash_hex
        return True

    def close(self):
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=5.0)


EXECUTOR: GovernedExecutor | None = None


# WRITE_SAFE matches OpenMinion's own exec tools (tools/exec/plugin.py): local
# side effects, confirmation required. POWER_USER hard-denies with
# missing_tool_scope (tool.execute.elevated) for the internal actor, and that
# denial cannot be overridden by approval_callback. The real execution
# boundary is the hardened sandbox below, not the scope label.
@tool(min_scope="WRITE_SAFE", dangerous=False, idempotent=False)
def run_python_governed(code: str) -> str:
    """Execute Python code inside AgentLimit's hardened Docker sandbox.

    The sandbox has no network, a read-only rootfs, dropped capabilities and
    runs as user nobody. Returns a JSON object with exit_code, stdout, stderr,
    duration_ms and timed_out. Every call is recorded in a signed evidence
    ledger.
    """
    if EXECUTOR is None:
        raise RuntimeError("GovernedExecutor not initialized")
    result = EXECUTOR.execute(code)
    return json.dumps(
        {
            "exit_code": result.exit_code,
            "stdout": result.stdout,
            "stderr": result.stderr,
            "duration_ms": round(result.duration_ms, 1),
            "timed_out": result.timed_out,
        }
    )


def approve_governed(tool_name: str, args: dict, approval_id: str) -> bool:
    approved = tool_name == "run_python_governed"
    print(f"[approval] tool={tool_name} approval_id={approval_id} -> {approved}")
    return approved


def main() -> int:
    global EXECUTOR
    session_id = sys.argv[1] if len(sys.argv) > 1 else "p2-spike-1"
    model = sys.argv[2] if len(sys.argv) > 2 else "gpt-4o-mini"
    EXECUTOR = GovernedExecutor(session_id)
    agent = Agent(
        instructions=(
            "You are a terse assistant. To compute anything, call the "
            "run_python_governed tool with Python code that prints the result, "
            "then report the exact value from the tool's stdout."
        ),
        tools=[run_python_governed],
        forced_tools=["run_python_governed"],
        session_id=session_id,
        model=model,
    )
    prompt = (
        "Use the run_python_governed tool to compute "
        "sum(i*i for i in range(1, 21)). The code must print the number. "
        "Report the exact number printed by the tool."
    )
    result = None
    try:
        result = agent.run(
            prompt, timeout_seconds=180, approval_callback=approve_governed
        )
    except ProviderError as exc:
        print(f"ProviderError: {exc}")
    except TurnTimeoutError as exc:
        print(f"TurnTimeoutError: {exc}")
    except Exception as exc:
        print(f"AgentRunError: {type(exc).__name__}: {exc}")

    checks = {
        "run_state_completed": False,
        "tool_calls_ge_1": False,
        "expected_value_in_answer": False,
        "sandbox_exec_recorded": False,
        "sandbox_stdout_has_value": False,
    }
    if result is not None:
        print("result.text:", getattr(result, "text", None))
        print("result.id:", result.id)
        print("result.session_id:", result.session_id)
        print("result.run_state:", result.run_state)
        print("result.stats:", getattr(result, "stats", None))
        stats = getattr(result, "stats", None) or {}
        tool_calls = (
            stats.get("tool_calls", 0)
            if isinstance(stats, dict)
            else getattr(stats, "tool_calls", 0)
        )
        checks["run_state_completed"] = result.run_state == "completed"
        checks["tool_calls_ge_1"] = tool_calls >= 1
        checks["expected_value_in_answer"] = EXPECTED_VALUE in (
            getattr(result, "text", "") or ""
        )

    exec_records = EXECUTOR.exec_records()
    checks["sandbox_exec_recorded"] = len(exec_records) >= 1
    checks["sandbox_stdout_has_value"] = any(
        r["payload"].get("exit_code") == 0
        and EXPECTED_VALUE in (r["payload"].get("stdout") or "")
        for r in exec_records
    )
    success = all(checks.values())
    proof = EXECUTOR.finalize(success)
    checks["ledger_chain_and_signatures_valid"] = EXECUTOR.verify_chain()
    checks["termination_verified"] = bool(proof is not None and proof.verified)
    EXECUTOR.close()

    for name, ok in checks.items():
        print(f"[{'PASS' if ok else 'FAIL'}] {name}")
    passed = all(checks.values())
    print("ACCEPTANCE:", "PASS" if passed else "FAIL")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())