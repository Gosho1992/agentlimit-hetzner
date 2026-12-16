"""Governor-event routing: ledger persistence + SSE fan-out (P11 split).

Kept separate from the session lifecycle so neither file exceeds the project's
400-line rule. The manager passes itself in; this module owns no state.
"""
from __future__ import annotations

from backend.governance.thresholds import STATUS_FOR_LEVEL
from backend.session_states import TERMINAL_STATES


async def record_inference_revocation(manager, record) -> None:
    """F8: inference revoked during kill is evidenced BEFORE the terminal event."""
    if record.inference_in_flight:
        record.inference_in_flight = False
        await manager.ledger.append(
            record.id,
            "inference_call",
            {"ok": True, "revoked": True, "note": "inference revoked during kill; result discarded"},
        )


async def record_action(manager, record, action) -> None:
    """P11 step hook: feed the per-session loop detector via its governor."""
    if record.governor and not record.governor.finished:
        await record.governor.observe_action(action)


async def handle_governor_event(manager, record, event_type: str, payload: dict) -> None:
    if event_type == "usage":
        manager.broadcast(record, "usage", payload)
        return
    if event_type == "intervention":
        level = payload.get("level")
        if record.status in TERMINAL_STATES or record.terminal_recorded:
            manager.broadcast(record, "intervention", payload)
            return
        if level == "KILL":
            await record_inference_revocation(manager, record)
            terminal_state = payload.get("terminal_state", "KILLED")
            record.status = terminal_state
            record.clean = False
            record.revoked.set()
            event = {
                "AGENT_STUCK": "session_agent_stuck",
                "BUDGET_EXCEEDED": "session_budget_exceeded",
            }.get(terminal_state, "session_killed")
            await manager.ledger.append(record.id, event, payload)
            record.terminal_recorded = True
        elif level == "PAUSE":
            record.status = "PAUSED"
            await manager.ledger.append(record.id, "pause", payload)
        elif level == "RESUME":
            record.status = "RUNNING"
            await manager.ledger.append(record.id, "resume", payload)
        else:
            record.status = STATUS_FOR_LEVEL.get(level, record.status)
            await manager.ledger.append(record.id, "intervention", payload)
        manager.broadcast(record, "intervention", payload)
        return
    if event_type == "state":
        if record.status not in TERMINAL_STATES and not record.terminal_recorded:
            record.status = payload["status"]
            await manager.ledger.append(record.id, "state_change", payload)
        manager.broadcast(record, "state", payload)
        return
    if event_type == "terminated":
        if not record.termination_verified:
            await manager.ledger.append(record.id, "termination_verification", payload)
            record.termination_verified = True
        manager.broadcast(record, "terminated", payload)
        if record.exec_task and not record.exec_task.done():
            record.exec_task.cancel()
        manager.watchdog.unregister(record.id)
        return
    if event_type == "governor_error":
        if record.blast_radius:
            record.blast_radius.record_gap("governor", payload.get("error", "unknown error"))
        if record.status not in TERMINAL_STATES and not record.terminal_recorded:
            await manager.ledger.append(record.id, "governor_error", payload)
        manager.broadcast(record, "governor_error", payload)
        return
    if event_type == "loop_detected":
        if record.status not in TERMINAL_STATES and not record.terminal_recorded:
            await manager.ledger.append(record.id, "loop_detected", payload)
        manager.broadcast(record, "loop_detected", payload)
        return
    if event_type in ("budget_exceeded", "budget_overage"):
        if record.status not in TERMINAL_STATES and not record.terminal_recorded:
            await manager.ledger.append(record.id, event_type, payload)
        manager.broadcast(record, event_type, payload)