"""Session state vocabulary (P11 extended).

Shared by the session manager, governor-event routing, and the API so state
sets and terminal-event names have one definition and no import cycles.
"""
from __future__ import annotations

ACTIVE_STATES = frozenset({"PENDING", "RUNNING", "ALERT", "RECOMMEND", "THROTTLED", "PAUSED"})
TERMINAL_STATES = frozenset(
    {"KILLED", "COMPLETED", "INFERENCE_FAILED", "FAILED", "AGENT_STUCK", "BUDGET_EXCEEDED"}
)

TERMINAL_EVENT_FOR_STATUS = {
    "COMPLETED": "session_completed",
    "FAILED": "session_failed",
    "INFERENCE_FAILED": "session_inference_failed",
    "AGENT_STUCK": "session_agent_stuck",
    "BUDGET_EXCEEDED": "session_budget_exceeded",
}