"""OpenMinion x AgentLimit governed-execution integration (Phase 3).

Additive module: reuses backend.runtime / backend.evidence / backend.governance
UNCHANGED. OpenMinion owns the agent loop and provider calls; AgentLimit
enforces from outside: every tool execution runs in the HardenedDockerRuntime
sandbox and is recorded in the EvidenceLedger hash chain; the Governor can
kill the session mid-execution (manual_kill / intervention ladder), and the
bridge refuses further executions fail-closed once the governor is finished.

Threading: OpenMinion dispatches sync tool handlers on its own thread; all
backend coroutines (runtime, ledger, governor) run on ONE dedicated event-loop
thread so the ledger's per-session asyncio.Lock and the governor's sample task
never cross loops.

Scope classification: WRITE_SAFE matches OpenMinion's own exec tools
(tools/exec/plugin.py). min_scope="POWER_USER" is hard-denied with
missing_tool_scope for the internal actor and approval_callback cannot
override it (openminion/openminion#1225). The real execution boundary is the
hardened sandbox + per-call confirmation + signed ledger, not the scope label.

Production wiring: build_production_stack() resolves paths from
backend.config.Settings defaults — on the VPS that is /opt/agentlimit/data/
ledger and the service signing key. Callers may inject any runtime/ledger.
"""
from __future__ import annotations

import asyncio
import json
import threading
import time

from openminion import tool

from backend.config import Settings
from backend.evidence.ledger import EvidenceLedger, SigningKey
from backend.governance.actions import ActionRecord, fingerprint
from backend.governance.engine import Governor
from backend.runtime.base import ExecResult, Handle
from backend.runtime.hetzner_docker import HardenedDockerRuntime


def build_production_stack(cfg: Settings | None = None):
    """(runtime, ledger, signing key) from Settings defaults.

    On the VPS, ledger_dir resolves to /opt/agentlimit/data/ledger and the
    signing key to /opt/agentlimit/data/keys/ed25519.key (load_or_create only
    creates the key if absent; the existing service key is reused read-only).
    """
    cfg = cfg or Settings()
    runtime = HardenedDockerRuntime(settings=cfg)
    key = SigningKey.load_or_create(cfg.signing_key_file)
    ledger = EvidenceLedger(cfg.ledger_path, key, runtime.runtime_class)
    return runtime, ledger, key


class GovernedBridge:
    """Owns one event-loop thread bridging OpenMinion tool calls to the backend."""

    def __init__(
        self,
        runtime: HardenedDockerRuntime,
        ledger: EvidenceLedger,
        session_id: str,
        *,
        exec_timeout: float = 90.0,
        governor: Governor | None = None,
    ):
        self.runtime = runtime
        self.ledger = ledger
        self.session_id = session_id
        self.exec_timeout = exec_timeout
        self.governor = governor
        self.handle: Handle | None = governor.handle if governor is not None else None
        self.exec_count = 0
        self.exec_started = 0
        self.refused_count = 0
        self.exec_in_flight = threading.Event()
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._thread.start()

    def attach_governor(self, governor: Governor) -> None:
        self.governor = governor
        if governor.handle is not None:
            self.handle = governor.handle

    def submit(self, coro, timeout: float):
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout=timeout)

    async def ensure_handle(self) -> Handle:
        if self.handle is None:
            spec = self.runtime.build_spec(self.session_id)
            self.handle = await self.runtime.create(spec)
            print(
                f"[container] created name={self.handle.container_name} "
                f"id={self.handle.container_id[:12]}"
            )
        return self.handle

    async def _execute(self, code: str) -> ExecResult | None:
        if self.governor is not None and (
            self.governor.finished or self.governor.kill_in_progress
        ):
            self.refused_count += 1
            print("[governor] execution refused: session already terminated")
            return None
        handle = await self.ensure_handle()
        # Starts, not completions: a kill-interrupted exec still completes and
        # increments exec_count afterwards; only starts prove no NEW execution.
        self.exec_started += 1
        self.exec_in_flight.set()
        try:
            result = await self.runtime.exec_code(handle, code, timeout=self.exec_timeout)
        finally:
            self.exec_in_flight.clear()
        self.exec_count += 1
        payload = {
            "code": code,
            "exit_code": result.exit_code,
            "stdout": result.stdout[:4000],
            "stderr": result.stderr[:4000],
            "duration_ms": result.duration_ms,
            "timed_out": result.timed_out,
            "container_id": handle.container_id,
            "container_name": handle.container_name,
        }
        record = await self.ledger.append(self.session_id, "governed_exec", payload)
        print(
            f"[exec] exit_code={result.exit_code} "
            f"duration_ms={result.duration_ms:.0f} timed_out={result.timed_out} "
            f"ledger_seq={record['seq']}"
        )
        if self.governor is not None:
            # Privacy invariant (backend/governance/actions.py): fingerprints
            # only — raw code/stdout never enter an ActionRecord.
            await self.governor.observe_action(
                ActionRecord(
                    session_id=self.session_id,
                    agent_id="openminion",
                    step_number=self.exec_count,
                    tool_name="run_python_governed",
                    args_fingerprint=fingerprint(code),
                    result_fingerprint=fingerprint(payload),
                    state_change=True,
                    tokens_used=0,
                    cost_usd=0.0,
                    execution_time_seconds=result.duration_ms / 1000.0,
                    parent_action_id=None,
                    timestamp=time.time(),
                )
            )
        return result

    def execute(self, code: str) -> ExecResult | None:
        return self.submit(self._execute(code), timeout=self.exec_timeout + 60.0)

    async def record_termination(self, reason: str):
        """Idempotent re-verification: runtime.kill on a vanished container
        still returns a fresh termination proof (same convention as
        backend/sessions.py finish())."""
        if self.handle is None:
            return None
        proof = await self.runtime.kill(self.handle)
        print(
            f"[kill] verified={proof.verified} "
            f"container_gone={proof.container_gone} "
            f"processes_gone={proof.processes_gone} "
            f"cgroup_gone={proof.cgroup_gone}"
        )
        await self.ledger.append(
            self.session_id,
            "termination_verification",
            {
                "reason": reason,
                "container_id": self.handle.container_id,
                "container_gone": proof.container_gone,
                "cgroup_gone": proof.cgroup_gone,
                "processes_gone": proof.processes_gone,
                "verified": proof.verified,
                "detail": proof.detail,
            },
        )
        return proof

    async def finish(self, terminal_event: str, payload: dict) -> dict:
        return await self.ledger.append(self.session_id, terminal_event, payload)

    def make_tool(self):
        bridge = self

        # WRITE_SAFE + per-call confirmation: see module docstring and #1225.
        @tool(min_scope="WRITE_SAFE", dangerous=False, idempotent=False)
        def run_python_governed(code: str) -> str:
            """Execute Python code inside AgentLimit's hardened Docker sandbox.

            The sandbox has no network, a read-only rootfs, dropped capabilities
            and runs as user nobody. Returns a JSON object with exit_code,
            stdout, stderr, duration_ms and timed_out. Every call is recorded
            in a signed evidence ledger and may be killed mid-flight by the
            AgentLimit governor.
            """
            result = bridge.execute(code)
            if result is None:
                return json.dumps(
                    {"refused": True, "error": "session terminated by governor; execution refused"}
                )
            return json.dumps(
                {
                    "exit_code": result.exit_code,
                    "stdout": result.stdout,
                    "stderr": result.stderr,
                    "duration_ms": round(result.duration_ms, 1),
                    "timed_out": result.timed_out,
                }
            )

        return run_python_governed

    def close(self):
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=5.0)


def make_governed_tool(
    runtime: HardenedDockerRuntime,
    ledger: EvidenceLedger,
    governor: Governor | None = None,
    *,
    session_id: str | None = None,
    exec_timeout: float = 90.0,
    bridge: GovernedBridge | None = None,
):
    """Return the @tool-decorated run_python_governed wired to runtime + ledger
    (+ optional governor). For lifecycle access (ensure_handle, submit,
    record_termination, finish, close), construct a GovernedBridge explicitly
    and pass it as ``bridge=``. When a governor is supplied, its handle is
    adopted so tool executions and governor interventions target the SAME
    container."""
    sid = session_id or (governor.session_id if governor is not None else None)
    if not sid:
        raise ValueError("session_id required (or pass a governor)")
    if bridge is None:
        bridge = GovernedBridge(
            runtime, ledger, sid, exec_timeout=exec_timeout, governor=governor
        )
    return bridge.make_tool()