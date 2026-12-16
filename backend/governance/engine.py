"""Governor engine: per-session 500 ms sample loop driving the intervention ladder.

Fail-closed (F8): 5 consecutive governor errors -> KILL; a vanished container is
terminated-and-verified; a governor PAUSE not resumed within the grace window
escalates to KILL. Every intervention records requested/applied/verified.

The engine is decoupled from persistence: `record_event(event_type, payload)` is
an async callback wired by the session manager to the evidence ledger + SSE.
"""
from __future__ import annotations

import asyncio
import time

from backend.config import Settings, settings as default_settings
from backend.governance.actions import ActionRecord, Detection
from backend.governance.interventions import InterventionRecord, apply_intervention
from backend.governance.loop_detector import LoopDetector
from backend.governance.thresholds import (
    LEVEL_ORDER,
    STATUS_FOR_LEVEL,
    Budgets,
    UsageCounters,
    level_for,
    max_ratio,
    utilization,
)
from backend.runtime.base import Handle, Runtime, RuntimeGoneError


class Governor:
    def __init__(
        self,
        *,
        session_id: str,
        runtime: Runtime,
        handle: Handle,
        budgets: Budgets,
        usage_source,
        record_event,
        cfg: Settings | None = None,
        sample_ms: int | None = None,
        budget_manager=None,
        session_ctx: dict | None = None,
        steps_source=None,
    ):
        self.session_id = session_id
        self.runtime = runtime
        self.handle = handle
        self.budgets = budgets
        self.usage_source = usage_source
        self.record_event = record_event
        self.cfg = cfg or default_settings
        self.budget_manager = budget_manager
        self.session_ctx = session_ctx
        self.steps_source = steps_source
        self.sample_ms = sample_ms if sample_ms is not None else self.cfg.governor_sample_ms
        self.status = "RUNNING"
        self.level_index = 0
        self.last_ratios: dict[str, float] = {}
        self.last_heartbeat = time.monotonic()
        self.error_streak = 0
        self.finished = False
        self.kill_in_progress = False
        self.paused_at: float | None = None
        self._pause_active = False
        self.interventions: list[InterventionRecord] = []
        self.loop_detector = LoopDetector(self.cfg)
        self._loop_escalated = False
        self._task: asyncio.Task | None = None

    async def start(self) -> None:
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None

    async def _loop(self) -> None:
        while not self.finished:
            await self._tick()
            if self.finished:
                break
            await asyncio.sleep(self.sample_ms / 1000)

    async def _tick(self) -> None:
        self.last_heartbeat = time.monotonic()
        try:
            if self._pause_grace_expired():
                await self._apply("KILL", "pause grace expired without operator resume", self.last_ratios)
                return
            try:
                stats = await self.runtime.stats_provider.sample(self.handle)
            except RuntimeGoneError:
                raise
            except Exception:
                if not self._pause_active:
                    raise
                # A frozen container may not serve stats (Docker Desktop returns
                # an empty body while paused). Wall/tokens/dollars still advance.
                stats = None
            usage: UsageCounters = self.usage_source()
            ratios = utilization(stats, self.handle.wall_seconds(), usage, self.budgets)
            self.last_ratios = ratios
            ratio = max_ratio(ratios)
            await self.record_event("usage", {"ratios": ratios, "max_ratio": ratio})
            if self.budget_manager is not None and self.session_ctx:
                # P13: wall_clock / agent_steps envelopes are enforced here on
                # the tick (deterministic; no reservations). Checked before the
                # loop hard-stop so BUDGET_EXCEEDED wins over AGENT_STUCK.
                wall = self.handle.wall_seconds()
                steps = self.steps_source() if self.steps_source else 0
                await self.budget_manager.record_time_usage(self.session_ctx, wall, steps)
                exceeded = await self.budget_manager.check_envelope_limits(
                    self.session_ctx, wall, steps
                )
                if exceeded is not None:
                    await self.record_event(
                        "budget_exceeded",
                        {
                            "scope": exceeded.scope,
                            "scope_id": exceeded.scope_id,
                            "wall_seconds": round(wall, 3),
                            "steps": steps,
                            "max_wall_clock_seconds": exceeded.max_wall_clock_seconds,
                            "max_agent_steps": exceeded.max_agent_steps,
                        },
                    )
                    await self._apply(
                        "KILL",
                        f"BUDGET_EXCEEDED: {exceeded.id} wall_clock/agent_steps limit",
                        ratios,
                        terminal_state="BUDGET_EXCEEDED",
                    )
                    return
            stall = self.loop_detector.stall_seconds()
            if stall >= self.cfg.loop_hard_stop_seconds and self.loop_detector.stall_tokens > 0:
                await self._apply(
                    "KILL",
                    f"AGENT_STUCK: no state change for {stall:.0f}s with continued burn "
                    f"({self.loop_detector.stall_tokens} tokens)",
                    ratios,
                    terminal_state="AGENT_STUCK",
                )
                return
            level = level_for(ratio, self.cfg)
            idx = LEVEL_ORDER.index(level)
            record = None
            if idx > self.level_index:
                # Catch-up: sampling jitter (e.g. slow dev stats) must not skip
                # rungs — apply every intermediate level in order, then the top.
                for step in range(self.level_index + 1, idx + 1):
                    step_level = LEVEL_ORDER[step]
                    reason = f"max utilization {ratio:.3f} >= {step_level} threshold"
                    if step < idx:
                        reason += " (catch-up)"
                    record = await self._apply(step_level, reason, ratios)
                    if self.finished:
                        break
            elif level == "PAUSE" and not self._pause_active and self.status != "PAUSED":
                record = await self._apply("PAUSE", "re-pause after operator resume at high utilization", ratios)
            if record is None or record.applied:
                self.error_streak = 0
        except RuntimeGoneError:
            await self._handle_gone()
        except Exception as exc:
            self.error_streak += 1
            await self.record_event(
                "governor_error", {"error": str(exc), "streak": self.error_streak}
            )
            if self.error_streak >= self.cfg.governor_error_kill_streak:
                await self._apply(
                    "KILL",
                    f"fail-closed: {self.error_streak} consecutive governor errors",
                    self.last_ratios,
                )

    def _pause_grace_expired(self) -> bool:
        return (
            self.paused_at is not None
            and self._pause_active
            and time.monotonic() - self.paused_at > self.cfg.pause_grace_seconds
        )

    async def observe_action(self, action: ActionRecord) -> None:
        """P11: feed the loop detector; route detections to ledger/interventions."""
        if self.finished:
            return
        detection = self.loop_detector.record_action(action)
        if detection:
            await self._on_detection(detection)

    async def _on_detection(self, detection: Detection) -> None:
        await self.record_event("loop_detected", detection.as_payload())
        if detection.confidence > 0.8:
            # Repetition alone never kills: THROTTLE first, PAUSE on recurrence.
            if not self._loop_escalated:
                self._loop_escalated = True
                await self._apply("THROTTLE", detection.message, self.last_ratios)
            elif not self._pause_active:
                await self._apply("PAUSE", detection.message, self.last_ratios)
        elif detection.confidence >= 0.5 and self.level_index <= LEVEL_ORDER.index("RECOMMEND"):
            await self._apply("RECOMMEND", detection.message, self.last_ratios)

    async def _apply(
        self, level: str, reason: str, ratios: dict[str, float], terminal_state: str = "KILLED"
    ) -> InterventionRecord:
        if level == "KILL":
            # Ownership flag: exec/orchestrator must not race a terminal FAILED
            # finish while the governor is mid-kill.
            self.kill_in_progress = True
        record = await apply_intervention(
            self.runtime, self.handle, level, reason, ratios, self.cfg
        )
        self.interventions.append(record)
        payload = record.as_payload()
        if level == "KILL":
            payload["terminal_state"] = terminal_state
        await self.record_event("intervention", payload)
        self.level_index = max(self.level_index, LEVEL_ORDER.index(level))
        if level == "PAUSE":
            self.paused_at = time.monotonic()
            self._pause_active = True
        if level == "KILL":
            self.finished = True
            self._pause_active = False
            self.status = terminal_state
            await self.record_event(
                "terminated",
                {
                    "reason": reason, "verified": record.verified, "detail": record.detail,
                    "terminal_state": terminal_state,
                },
            )
            return record
        if not record.applied:
            self.error_streak += 1
        self.status = STATUS_FOR_LEVEL[level]
        await self.record_event("state", {"status": self.status, "level": level})
        return record

    async def _handle_gone(self) -> None:
        if self.finished:
            return
        await self._apply(
            "KILL", "container vanished; fail-closed termination verified", self.last_ratios
        )

    async def manual_pause(self) -> InterventionRecord:
        record = await apply_intervention(
            self.runtime, self.handle, "PAUSE", "operator pause", self.last_ratios, self.cfg
        )
        self.interventions.append(record)
        await self.record_event("intervention", record.as_payload())
        self.level_index = max(self.level_index, LEVEL_ORDER.index("PAUSE"))
        self.paused_at = None  # operator pause has no auto-escalation grace
        self._pause_active = True
        self.status = "PAUSED"
        await self.record_event("state", {"status": self.status, "level": "PAUSE"})
        return record

    async def manual_resume(self) -> InterventionRecord:
        applied = await self.runtime.resume(self.handle)
        record = InterventionRecord(
            level="RESUME", reason="operator resume", ratios=self.last_ratios,
            requested=True, applied=applied.applied, verified=applied.verified,
            detail=applied.detail, ts=time.time(),
        )
        self.interventions.append(record)
        await self.record_event("intervention", record.as_payload())
        self.paused_at = None
        self._pause_active = False
        self.status = "RUNNING"
        await self.record_event("state", {"status": self.status, "level": "RESUME"})
        return record

    async def manual_kill(self, reason: str) -> InterventionRecord:
        if self.finished:
            return self.interventions[-1] if self.interventions else InterventionRecord(
                "KILL", reason, self.last_ratios, True, True, True, "already finished", time.time()
            )
        await self._apply("KILL", reason, self.last_ratios)
        return self.interventions[-1]

    def snapshot(self) -> dict:
        return {
            "status": self.status,
            "level": LEVEL_ORDER[self.level_index],
            "ratios": self.last_ratios,
            "max_ratio": max_ratio(self.last_ratios) if self.last_ratios else 0.0,
            "error_streak": self.error_streak,
            "finished": self.finished,
            "interventions": [r.as_payload() for r in self.interventions],
        }
