"""Intervention ladder thresholds + utilization math (SSOT-driven).

ratio(d) = used(d) / budget(d) for cpu, memory, tokens, wall_clock, dollars.
The ladder acts on max(ratio). Thresholds come from config (F5); budgets may be
tightened per session but never exceed the configured defaults.
"""
from __future__ import annotations

from dataclasses import dataclass

from backend.config import Settings, settings as default_settings
from backend.runtime.base import StatsSnapshot

LEVEL_ORDER = ["NONE", "ALERT", "RECOMMEND", "THROTTLE", "PAUSE", "KILL"]

STATUS_FOR_LEVEL = {
    "NONE": "RUNNING",
    "ALERT": "ALERT",
    "RECOMMEND": "RECOMMEND",
    "THROTTLE": "THROTTLED",
    "PAUSE": "PAUSED",
    "KILL": "KILLED",
}


@dataclass(frozen=True)
class Budgets:
    cpu_seconds: float
    memory_bytes: int
    tokens: int
    wall_seconds: float
    dollars: float

    @classmethod
    def from_settings(cls, cfg: Settings | None = None) -> "Budgets":
        cfg = cfg or default_settings
        return cls(
            cpu_seconds=cfg.budget_cpu_seconds,
            memory_bytes=cfg.budget_memory_mb * 1024 * 1024,
            tokens=cfg.budget_tokens,
            wall_seconds=cfg.budget_wall_seconds,
            dollars=cfg.budget_dollars,
        )

    def tightened(self, overrides: dict | None) -> "Budgets":
        """Per-session overrides may only tighten below the defaults."""
        if not overrides:
            return self
        return Budgets(
            cpu_seconds=min(self.cpu_seconds, float(overrides.get("cpu_seconds", self.cpu_seconds))),
            memory_bytes=min(self.memory_bytes, int(overrides.get("memory_mb", self.memory_bytes / 1048576)) * 1048576),
            tokens=min(self.tokens, int(overrides.get("tokens", self.tokens))),
            wall_seconds=min(self.wall_seconds, float(overrides.get("wall_seconds", self.wall_seconds))),
            dollars=min(self.dollars, float(overrides.get("dollars", self.dollars))),
        )


@dataclass(frozen=True)
class UsageCounters:
    tokens: int = 0
    dollars: float = 0.0


def utilization(
    stats: StatsSnapshot | None,
    wall_seconds: float,
    usage: UsageCounters,
    budgets: Budgets,
) -> dict[str, float]:
    return {
        "cpu": (stats.cpu_seconds if stats else 0.0) / budgets.cpu_seconds,
        "memory": (stats.memory_bytes if stats else 0) / budgets.memory_bytes,
        "tokens": usage.tokens / budgets.tokens,
        "wall_clock": wall_seconds / budgets.wall_seconds,
        "dollars": usage.dollars / budgets.dollars,
    }


def max_ratio(ratios: dict[str, float]) -> float:
    return max(ratios.values())


def ladder_thresholds(cfg: Settings | None = None) -> list[tuple[float, str]]:
    cfg = cfg or default_settings
    return sorted(
        [
            (cfg.ladder_alert, "ALERT"),
            (cfg.ladder_recommend, "RECOMMEND"),
            (cfg.ladder_throttle, "THROTTLE"),
            (cfg.ladder_pause, "PAUSE"),
            (cfg.ladder_kill, "KILL"),
        ]
    )


def level_for(ratio: float, cfg: Settings | None = None) -> str:
    level = "NONE"
    for threshold, name in ladder_thresholds(cfg):
        if ratio >= threshold:
            level = name
    return level
