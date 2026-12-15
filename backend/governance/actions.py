"""Action records + loop detections (P11).

Privacy invariant: only fingerprints (SHA-256 hashes) of arguments and results
are ever stored — raw args/outputs may contain secrets and never enter a record,
a detection, or the ledger.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field


def fingerprint(value) -> str:
    """SHA-256 over canonical JSON; raw payloads never leave this function."""
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ActionRecord:
    session_id: str
    agent_id: str
    step_number: int
    tool_name: str
    args_fingerprint: str
    result_fingerprint: str
    state_change: bool
    tokens_used: int
    cost_usd: float
    execution_time_seconds: float
    parent_action_id: str | None
    timestamp: float

    @property
    def signature(self) -> str:
        return f"{self.tool_name}:{self.args_fingerprint}:{self.result_fingerprint}"

    def evidence_payload(self) -> dict:
        """Ledger-safe view: hashes and counters only, never raw payloads."""
        return {
            "step_number": self.step_number,
            "tool_name": self.tool_name,
            "args_fingerprint": self.args_fingerprint,
            "result_fingerprint": self.result_fingerprint,
            "state_change": self.state_change,
            "tokens_used": self.tokens_used,
            "cost_usd": self.cost_usd,
        }


DETECTION_TYPES = frozenset({"repetition", "ping_pong", "no_progress"})
TOOL_CLASSES = frozenset({"read_only", "write", "retry", "high_impact"})


@dataclass(frozen=True)
class Detection:
    detection_type: str
    tool_class: str
    confidence: float
    repeated_signature: str
    pattern: str
    burn_tokens_per_min: float
    burn_cost_per_min: float
    message: str
    evidence: list[ActionRecord] = field(default_factory=list)

    def as_payload(self) -> dict:
        return {
            "detection_type": self.detection_type,
            "tool_class": self.tool_class,
            "confidence": round(self.confidence, 4),
            "repeated_signature": self.repeated_signature,
            "pattern": self.pattern,
            "burn_tokens_per_min": round(self.burn_tokens_per_min, 3),
            "burn_cost_per_min": round(self.burn_cost_per_min, 6),
            "message": self.message,
            "evidence": [a.evidence_payload() for a in self.evidence],
        }