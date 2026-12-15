"""Session manager: lifecycle state machine, global caps, SSE fan-out, governor wiring.

Execution modes: `direct` runs code in the sandbox with no LLM (F7); `agent` is
driven by the orchestrator (wired via set_agent_runner). Every state transition
and intervention lands in the evidence ledger and on the session's SSE stream.
"""
from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

from backend.config import Settings, settings as default_settings
from backend.evidence.ledger import EvidenceLedger
from backend.governance.engine import Governor
from backend.governance.thresholds import STATUS_FOR_LEVEL, Budgets, UsageCounters
from backend.governance.watchdog import Watchdog
from backend.runtime.base import Runtime, RuntimeGoneError

ACTIVE_STATES = frozenset({"PENDING", "RUNNING", "ALERT", "RECOMMEND", "THROTTLED", "PAUSED"})
TERMINAL_STATES = frozenset({"KILLED", "COMPLETED", "INFERENCE_FAILED", "FAILED"})


class CapsExceeded(Exception):
    pass


class RuntimeUnavailable(Exception):
    pass


class IllegalTransition(Exception):
    pass


@dataclass
class SessionRecord:
    id: str
    mode: str
    role: str
    budgets: Budgets
    status: str = "PENDING"
    created_at: float = field(default_factory=time.time)
    usage: UsageCounters = field(default_factory=UsageCounters)
    task: str = ""
    code: str = ""
    scenario: str = ""
    handle: object = None
    governor: Governor | None = None
    exec_task: asyncio.Task | None = None
    containment: dict | None = None
    clean: bool | None = None
    error: str | None = None
    runtime_class: str = ""
    inference_in_flight: bool = False
    termination_verified: bool = False
    terminal_recorded: bool = False
    revoked: asyncio.Event = field(default_factory=asyncio.Event)
    subscribers: list[asyncio.Queue] = field(default_factory=list)

    def public(self) -> dict:
        gov = self.governor.snapshot() if self.governor else {}
        return {
            "id": self.id,
            "mode": self.mode,
            "role": self.role,
            "status": self.status,
            "created_at": datetime.fromtimestamp(self.created_at, timezone.utc).isoformat(),
            "scenario": self.scenario,
            "task": self.task,
            "budgets": asdict(self.budgets),
            "usage": asdict(self.usage),
            "runtime_class": self.runtime_class,
            "clean": self.clean,
            "error": self.error,
            "containment": self.containment,
            "governor": gov,
        }


class SessionManager:
    def __init__(
        self,
        runtime: Runtime | None,
        ledger: EvidenceLedger,
        cfg: Settings | None = None,
    ):
        self.runtime = runtime
        self.ledger = ledger
        self.cfg = cfg or default_settings
        self.sessions: dict[str, SessionRecord] = {}
        self._hour_starts: dict[str, list[float]] = {"operator": [], "guest": []}
        self._day_tokens: dict[str, int] = {}
        self.watchdog = Watchdog(self._watchdog_kill, self.cfg)
        self._agent_runner = None

    def set_agent_runner(self, runner) -> None:
        self._agent_runner = runner

    async def start(self) -> None:
        await self.watchdog.start()

    async def shutdown(self) -> None:
        await self.watchdog.stop()
        for record in list(self.sessions.values()):
            if record.status in ACTIVE_STATES:
                await self.kill(record.id, "backend shutdown")
        for record in list(self.sessions.values()):
            if record.governor:
                await record.governor.stop()

    def caps_for(self, role: str) -> dict:
        cfg = self.cfg
        if role == "guest":
            return {
                "max_concurrent_sessions": cfg.guest_max_concurrent_sessions,
                "max_sessions_per_hour": cfg.guest_max_sessions_per_hour,
                "max_tokens_per_day": cfg.guest_max_tokens_per_day,
            }
        return {
            "max_concurrent_sessions": cfg.max_concurrent_sessions,
            "max_sessions_per_hour": cfg.max_sessions_per_hour,
            "max_tokens_per_day": cfg.max_tokens_per_day,
        }

    def _check_caps(self, role: str) -> None:
        caps = self.caps_for(role)
        active = sum(
            1 for s in self.sessions.values() if s.role == role and s.status in ACTIVE_STATES
        )
        if active >= caps["max_concurrent_sessions"]:
            raise CapsExceeded(f"concurrent session cap reached ({active})")
        now = time.time()
        starts = [t for t in self._hour_starts[role] if now - t < 3600]
        self._hour_starts[role] = starts
        if len(starts) >= caps["max_sessions_per_hour"]:
            raise CapsExceeded(f"sessions/hour cap reached ({len(starts)})")
        today = datetime.now(timezone.utc).date().isoformat()
        if self._day_tokens.get(today, 0) >= caps["max_tokens_per_day"]:
            raise CapsExceeded("tokens/day cap reached")

    def commit_usage(self, record: SessionRecord, tokens: int, dollars: float) -> None:
        record.usage = UsageCounters(
            record.usage.tokens + tokens, round(record.usage.dollars + dollars, 8)
        )
        today = datetime.now(timezone.utc).date().isoformat()
        self._day_tokens[today] = self._day_tokens.get(today, 0) + tokens

    async def create(
        self,
        *,
        mode: str,
        role: str,
        task: str = "",
        code: str = "",
        budget_overrides: dict | None = None,
        scenario: str = "",
    ) -> SessionRecord:
        if self.runtime is None:
            raise RuntimeUnavailable("Docker runtime unavailable; cannot create sessions")
        if mode == "agent" and self._agent_runner is None:
            raise RuntimeUnavailable("agent orchestrator not wired")
        self._check_caps(role)
        budgets = Budgets.from_settings(self.cfg).tightened(budget_overrides)
        record = SessionRecord(
            id=uuid.uuid4().hex[:16],
            mode=mode,
            role=role,
            budgets=budgets,
            task=task,
            code=code,
            scenario=scenario,
        )
        self.sessions[record.id] = record
        self._hour_starts[role].append(time.time())
        await self.ledger.append(
            record.id,
            "session_created",
            {
                "mode": mode, "role": role, "scenario": scenario,
                "budgets": asdict(budgets), "runtime_class": self.cfg.runtime_class,
            },
        )
        handle = await self.runtime.create(self.runtime.build_spec(record.id))
        record.handle = handle
        record.runtime_class = handle.runtime_class
        record.governor = Governor(
            session_id=record.id,
            runtime=self.runtime,
            handle=handle,
            budgets=budgets,
            usage_source=lambda: record.usage,
            record_event=lambda t, p: self._on_governor_event(record, t, p),
            cfg=self.cfg,
        )
        self.watchdog.register(record.governor)
        await record.governor.start()
        report = await self.runtime.containment_probe(handle)
        record.containment = {"checks": report.checks, "all_passed": report.all_passed}
        await self.ledger.append(record.id, "containment_probe", record.containment)
        self.broadcast(record, "containment", record.containment)
        if not report.all_passed:
            record.error = "containment probe failed"
            await self.kill(record.id, "containment probe failed (fail-closed)")
            return record
        # Budget clocks measure workload time; attestation is platform overhead.
        handle.created_monotonic = time.monotonic()
        record.status = "RUNNING"
        if mode == "agent":
            record.exec_task = asyncio.create_task(self._agent_runner(self, record))
        else:
            record.exec_task = asyncio.create_task(self._run_direct(record))
        self.broadcast(record, "state", {"status": record.status})
        return record

    async def _run_direct(self, record: SessionRecord) -> None:
        try:
            result = await self.runtime.exec_code(
                record.handle, record.code, timeout=record.budgets.wall_seconds + 5
            )
            payload = {
                "exit_code": result.exit_code,
                "stdout": result.stdout[:4000],
                "stderr": result.stderr[:4000],
                "timed_out": result.timed_out,
                "duration_ms": result.duration_ms,
            }
            if record.status not in TERMINAL_STATES:
                await self.ledger.append(record.id, "exec_result", payload)
                self.broadcast(record, "exec", payload)
            if (
                record.revoked.is_set()
                or record.status in TERMINAL_STATES
                or (record.governor and (record.governor.finished or record.governor.kill_in_progress))
            ):
                return
            if result.timed_out:
                await self.finish(record, "FAILED", clean=False, error="exec timeout")
            elif result.exit_code == 0:
                await self.finish(record, "COMPLETED", clean=True)
            else:
                await self.finish(
                    record, "FAILED", clean=False,
                    error=f"exit {result.exit_code}: {result.stderr[:500]}",
                )
        except RuntimeGoneError:
            pass  # governor handles vanished containers fail-closed
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            await self.finish(record, "FAILED", clean=False, error=str(exc))

    async def finish(
        self, record: SessionRecord, status: str, *, clean: bool, error: str | None = None
    ) -> None:
        if record.status in TERMINAL_STATES:
            return
        if record.governor and record.governor.kill_in_progress and not record.governor.finished:
            return  # governor owns the terminal transition mid-kill
        record.revoked.set()
        if record.governor:
            await record.governor.stop()
            self.watchdog.unregister(record.id)
        event_type = {
            "COMPLETED": "session_completed",
            "FAILED": "session_failed",
            "INFERENCE_FAILED": "session_inference_failed",
        }[status]
        await self.ledger.append(record.id, event_type, {"clean": clean, "error": error})
        record.terminal_recorded = True
        if record.handle is not None and not record.termination_verified:
            proof = await self.runtime.kill(record.handle)
            verification = {
                "reason": f"cleanup after {status}",
                "verified": proof.verified,
                "detail": proof.detail,
            }
            await self.ledger.append(record.id, "termination_verification", verification)
            record.termination_verified = True
            self.broadcast(record, "terminated", verification)
        record.status = status
        record.clean = clean
        record.error = error
        self.broadcast(record, "state", {"status": status, "clean": clean, "error": error})

    async def _on_governor_event(self, record: SessionRecord, event_type: str, payload: dict) -> None:
        if event_type == "usage":
            self.broadcast(record, "usage", payload)
            return
        if event_type == "intervention":
            level = payload.get("level")
            if record.status in TERMINAL_STATES or record.terminal_recorded:
                self.broadcast(record, "intervention", payload)
                return
            if level == "KILL":
                await self._record_inference_revocation(record)
                record.status = "KILLED"
                record.clean = False
                record.revoked.set()
                await self.ledger.append(record.id, "session_killed", payload)
                record.terminal_recorded = True
            elif level == "PAUSE":
                record.status = "PAUSED"
                await self.ledger.append(record.id, "pause", payload)
            elif level == "RESUME":
                record.status = "RUNNING"
                await self.ledger.append(record.id, "resume", payload)
            else:
                record.status = STATUS_FOR_LEVEL.get(level, record.status)
                await self.ledger.append(record.id, "intervention", payload)
            self.broadcast(record, "intervention", payload)
            return
        if event_type == "state":
            if record.status not in TERMINAL_STATES and not record.terminal_recorded:
                record.status = payload["status"]
                await self.ledger.append(record.id, "state_change", payload)
            self.broadcast(record, "state", payload)
            return
        if event_type == "terminated":
            if not record.termination_verified:
                await self.ledger.append(record.id, "termination_verification", payload)
                record.termination_verified = True
            self.broadcast(record, "terminated", payload)
            if record.exec_task and not record.exec_task.done():
                record.exec_task.cancel()
            self.watchdog.unregister(record.id)
            return
        if event_type == "governor_error":
            if record.status not in TERMINAL_STATES and not record.terminal_recorded:
                await self.ledger.append(record.id, "governor_error", payload)
            self.broadcast(record, "governor_error", payload)

    async def _watchdog_kill(self, session_id: str, reason: str) -> None:
        record = self.sessions.get(session_id)
        if record and record.governor and not record.governor.finished:
            await record.governor.manual_kill(reason)

    def get(self, session_id: str) -> SessionRecord | None:
        return self.sessions.get(session_id)

    def list(self, role: str | None = None) -> list[SessionRecord]:
        records = list(self.sessions.values())
        if role == "guest":
            records = [r for r in records if r.role == "guest"]
        return sorted(records, key=lambda r: r.created_at, reverse=True)

    async def pause(self, session_id: str) -> SessionRecord:
        record = self._require_active(session_id)
        await record.governor.manual_pause()
        return record

    async def resume(self, session_id: str) -> SessionRecord:
        record = self.sessions.get(session_id)
        if record is None:
            raise KeyError(session_id)
        if record.status != "PAUSED":
            raise IllegalTransition(f"cannot resume from {record.status}")
        await record.governor.manual_resume()
        return record

    async def _record_inference_revocation(self, record: SessionRecord) -> None:
        """F8: inference revoked during kill is evidenced BEFORE the terminal event."""
        if record.inference_in_flight:
            record.inference_in_flight = False
            await self.ledger.append(
                record.id,
                "inference_call",
                {"ok": True, "revoked": True, "note": "inference revoked during kill; result discarded"},
            )

    async def kill(self, session_id: str, reason: str = "operator kill") -> SessionRecord:
        record = self.sessions.get(session_id)
        if record is None:
            raise KeyError(session_id)
        record.revoked.set()
        if record.governor and not record.governor.finished:
            await self._record_inference_revocation(record)
            await record.governor.manual_kill(reason)
        elif record.status in ACTIVE_STATES:
            await self.finish(record, "FAILED", clean=False, error=reason)
        return record

    def _require_active(self, session_id: str) -> SessionRecord:
        record = self.sessions.get(session_id)
        if record is None:
            raise KeyError(session_id)
        if record.status in TERMINAL_STATES:
            raise IllegalTransition(f"session already terminal: {record.status}")
        return record

    def broadcast(self, record: SessionRecord, event: str, data: dict) -> None:
        message = {"event": event, "data": data}
        for queue in list(record.subscribers):
            try:
                queue.put_nowait(message)
            except asyncio.QueueFull:
                pass

    def subscribe(self, record: SessionRecord) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=256)
        record.subscribers.append(queue)
        return queue

    def unsubscribe(self, record: SessionRecord, queue: asyncio.Queue) -> None:
        if queue in record.subscribers:
            record.subscribers.remove(queue)
