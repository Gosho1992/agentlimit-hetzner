"""Loop & no-progress detection (P11).

Three detectors over a rolling action buffer (<=100 records):
  repetition   identical tool+args+result signatures; thresholds per tool class
  ping_pong    two-signature alternating cycle repeated >=3 times in the window
  no_progress  tokens burning with state_change=False for >= stall seconds

Loop detection adds a signal; the resource budget ladder remains an independent
safeguard. Repetition alone never kills — the engine caps its response at
PAUSE + recommend; KILL requires a persistent hard-stop stall or the budget
ladder triggering on its own.
"""
from __future__ import annotations

import time
from collections import deque

from backend.config import Settings, settings as default_settings
from backend.governance.actions import ActionRecord, Detection

TOOL_KEYWORDS: list[tuple[str, tuple[str, ...]]] = [
    ("high_impact", ("delete", "deploy", "publish", "send", "execute", "drop")),
    ("retry", ("retry", "attempt", "poll", "wait")),
    ("write", ("write", "create", "modify", "update")),
    ("read_only", ("list", "read", "get", "describe", "check", "status")),
]

CONFIDENCE_MODIFIER = {"high_impact": 0.2, "write": 0.1, "read_only": -0.2, "retry": 0.0}
REPETITION_BASE = 0.7
PING_PONG_BASE = 0.75
NO_PROGRESS_BASE = 0.65
NO_PROGRESS_ALONE_CAP = 0.7
COMBINED_BASE = 0.9


def classify_tool(tool_name: str) -> str:
    name = tool_name.lower()
    for tool_class, keywords in TOOL_KEYWORDS:
        if any(keyword in name for keyword in keywords):
            return tool_class
    return "write"


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, value))


class LoopDetector:
    def __init__(self, cfg: Settings | None = None):
        self.cfg = cfg or default_settings
        self.buffer: deque[ActionRecord] = deque(maxlen=100)
        self.stall_since: float | None = None
        self.stall_tokens: int = 0
        self.stall_cost: float = 0.0

    def stall_seconds(self, now: float | None = None) -> float:
        if self.stall_since is None:
            return 0.0
        return max(0.0, (now if now is not None else time.time()) - self.stall_since)

    def record_action(self, action: ActionRecord) -> Detection | None:
        self.buffer.append(action)
        if action.state_change:
            self.stall_since = None
            self.stall_tokens = 0
            self.stall_cost = 0.0
        else:
            if self.stall_since is None:
                self.stall_since = action.timestamp
            self.stall_tokens += action.tokens_used
            self.stall_cost += action.cost_usd

        repetition = self._repetition()
        ping_pong = self._ping_pong()
        stalled = (
            self.stall_since is not None
            and self.stall_tokens > 0
            and self.stall_seconds(action.timestamp) >= self.cfg.loop_stall_seconds
        )
        if stalled and (repetition or ping_pong):
            other = repetition or ping_pong
            return self._detection(
                "no_progress", action, COMBINED_BASE,
                f"no state change for {self.stall_seconds(action.timestamp):.0f}s while burning "
                f"{self.stall_tokens} tokens, combined with {other.detection_type} ({other.pattern})",
                list(self.buffer),
            )
        if repetition:
            return repetition
        if ping_pong:
            return ping_pong
        if stalled:
            detection = self._detection(
                "no_progress", action, NO_PROGRESS_BASE,
                f"no state change for {self.stall_seconds(action.timestamp):.0f}s while burning "
                f"{self.stall_tokens} tokens",
                [a for a in self.buffer if not a.state_change],
            )
            capped = min(detection.confidence, NO_PROGRESS_ALONE_CAP)
            return Detection(
                detection.detection_type, detection.tool_class, capped,
                detection.repeated_signature, detection.pattern,
                detection.burn_tokens_per_min, detection.burn_cost_per_min,
                detection.message, detection.evidence,
            )
        return None

    def _trailing_identical(self) -> list[ActionRecord]:
        if not self.buffer:
            return []
        signature = self.buffer[-1].signature
        run: list[ActionRecord] = []
        for action in reversed(self.buffer):
            if action.signature != signature:
                break
            run.append(action)
        run.reverse()
        return run

    def _repetition(self) -> Detection | None:
        last = self.buffer[-1]
        tool_class = classify_tool(last.tool_name)
        run = self._trailing_identical()
        if tool_class == "retry":
            matches = [
                a for a in self.buffer
                if a.tool_name == last.tool_name and a.args_fingerprint == last.args_fingerprint
            ]
            if len(matches) > self.cfg.loop_max_retries_per_tool:
                return self._detection(
                    "repetition", last, REPETITION_BASE,
                    f"tool '{last.tool_name}' retried {len(matches)} times with identical args "
                    f"(limit {self.cfg.loop_max_retries_per_tool})",
                    matches,
                )
            return None
        threshold = {"read_only": self.cfg.loop_repetition_window, "write": 3, "high_impact": 2}[tool_class]
        if len(run) >= threshold:
            return self._detection(
                "repetition", last, REPETITION_BASE,
                f"identical call signature repeated x{len(run)}",
                run,
            )
        return None

    def _ping_pong(self) -> Detection | None:
        window = list(self.buffer)[-self.cfg.loop_ping_pong_window:]
        if len(window) < 6:
            return None
        sigs = [a.signature for a in window]
        a, b = sigs[-1], sigs[-2]
        if a == b:
            return None
        length = 0
        for i in range(len(sigs) - 1, -1, -1):
            expected = a if (len(sigs) - 1 - i) % 2 == 0 else b
            if sigs[i] != expected:
                break
            length += 1
        cycles = length // 2
        if cycles >= 3:
            return self._detection(
                "ping_pong", window[-1], PING_PONG_BASE,
                f"two-signature alternating cycle repeated x{cycles} within the last {length} actions",
                window[-length:],
            )
        return None

    def _detection(
        self, detection_type: str, last: ActionRecord, base: float,
        pattern: str, evidence: list[ActionRecord],
    ) -> Detection:
        tool_class = classify_tool(last.tool_name)
        confidence = round(_clamp(base + CONFIDENCE_MODIFIER[tool_class]), 4)
        span = max(evidence[-1].timestamp - evidence[0].timestamp, 1.0) if evidence else 1.0
        tokens = sum(a.tokens_used for a in evidence)
        cost = sum(a.cost_usd for a in evidence)
        message = (
            f"Loop detected ({detection_type}, {tool_class}): {pattern}. "
            f"Confidence {confidence:.2f}. Consider finishing, compacting context, or changing approach."
        )
        return Detection(
            detection_type=detection_type,
            tool_class=tool_class,
            confidence=confidence,
            repeated_signature=last.signature,
            pattern=pattern,
            burn_tokens_per_min=tokens / span * 60.0,
            burn_cost_per_min=cost / span * 60.0,
            message=message,
            evidence=evidence,
        )