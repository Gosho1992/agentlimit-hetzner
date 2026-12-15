"""Intervention application (F8): requested / applied / verified recorded separately.

Advisory levels (ALERT, RECOMMEND) are recorded as applied+verified advisories.
THROTTLE/PAUSE/KILL delegate to the runtime, which returns independent
verification (read-back of cpu.max / cgroup.freeze, docker state, termination
proof). Verification is never an echo of the request.
"""
from __future__ import annotations

import time
from dataclasses import asdict, dataclass

from backend.config import Settings, settings as default_settings
from backend.runtime.base import Applied, Handle, Runtime


@dataclass(frozen=True)
class InterventionRecord:
    level: str
    reason: str
    ratios: dict[str, float]
    requested: bool
    applied: bool
    verified: bool
    detail: str
    ts: float

    def as_payload(self) -> dict:
        return asdict(self)


async def apply_intervention(
    runtime: Runtime,
    handle: Handle,
    level: str,
    reason: str,
    ratios: dict[str, float],
    cfg: Settings | None = None,
) -> InterventionRecord:
    cfg = cfg or default_settings
    if level in ("ALERT", "RECOMMEND"):
        applied = Applied(True, True, True, "advisory recorded; no enforcement required")
    elif level == "THROTTLE":
        applied = await runtime.throttle(handle, cfg.throttle_cpu_fraction)
    elif level == "PAUSE":
        applied = await runtime.pause(handle)
    elif level == "KILL":
        proof = await runtime.kill(handle)
        applied = Applied(True, True, proof.verified, proof.detail)
    else:
        raise ValueError(f"unknown intervention level: {level}")
    return InterventionRecord(
        level=level,
        reason=reason,
        ratios=ratios,
        requested=applied.requested,
        applied=applied.applied,
        verified=applied.verified,
        detail=applied.detail,
        ts=time.time(),
    )
