"""P4 unit tests: ladder math, monotonic transitions, fail-closed policy, watchdog.

All run on Windows without Docker using the simulated runtime; real-Docker ladder
verification lives in backend/tests/integration (P8).
"""
from __future__ import annotations

import asyncio
import time

import pytest

from backend.config import Settings
from backend.governance.engine import Governor
from backend.governance.thresholds import (
    Budgets,
    UsageCounters,
    level_for,
    max_ratio,
    utilization,
)
from backend.governance.watchdog import Watchdog
from backend.runtime.base import Applied, ContainerSpec
from backend.runtime.fake import FakeRuntime


def make_cfg(**kw) -> Settings:
    base = dict(
        governor_sample_ms=5,
        pause_grace_seconds=0.05,
        governor_error_kill_streak=5,
        watchdog_stall_seconds=15,
    )
    base.update(kw)
    return Settings(_env_file=None, **base)


class Collector:
    def __init__(self):
        self.events: list[tuple[str, dict]] = []

    async def __call__(self, event_type: str, payload: dict):
        self.events.append((event_type, payload))

    def of(self, event_type: str) -> list[dict]:
        return [p for t, p in self.events if t == event_type]


async def build(cfg=None, budgets=None, usage=None):
    cfg = cfg or make_cfg()
    runtime = FakeRuntime()
    handle = await runtime.create(ContainerSpec("s1", "img", "256m", 100000, 100000, 64, {}, "{}"))
    collector = Collector()
    gov = Governor(
        session_id="s1",
        runtime=runtime,
        handle=handle,
        budgets=budgets or Budgets.from_settings(cfg),
        usage_source=lambda: usage or UsageCounters(),
        record_event=collector,
        cfg=cfg,
    )
    return gov, runtime, collector


def set_cpu(runtime: FakeRuntime, seconds: float):
    runtime.profile("s1").cpu_seconds = seconds


# --- threshold math ----------------------------------------------------------------

def test_level_boundaries():
    cfg = make_cfg()
    assert level_for(0.699, cfg) == "NONE"
    assert level_for(0.70, cfg) == "ALERT"
    assert level_for(0.799, cfg) == "ALERT"
    assert level_for(0.80, cfg) == "RECOMMEND"
    assert level_for(0.849, cfg) == "RECOMMEND"
    assert level_for(0.85, cfg) == "THROTTLE"
    assert level_for(0.949, cfg) == "THROTTLE"
    assert level_for(0.95, cfg) == "PAUSE"
    assert level_for(0.999, cfg) == "PAUSE"
    assert level_for(1.00, cfg) == "KILL"
    assert level_for(2.5, cfg) == "KILL"


def test_max_across_dimensions():
    budgets = Budgets.from_settings(make_cfg())
    ratios = utilization(None, 0.0, UsageCounters(tokens=budgets.tokens), budgets)
    assert max_ratio(ratios) == pytest.approx(1.0)
    assert level_for(max_ratio(ratios)) == "KILL"


def test_budgets_only_tighten():
    budgets = Budgets.from_settings(make_cfg())
    assert budgets.tightened({"cpu_seconds": 999}).cpu_seconds == budgets.cpu_seconds
    assert budgets.tightened({"cpu_seconds": 5}).cpu_seconds == 5
    assert budgets.tightened({"dollars": 0.01}).dollars == 0.01
    assert budgets.tightened(None) == budgets


# --- ladder transitions --------------------------------------------------------------

async def test_full_ladder_alert_to_kill():
    gov, runtime, collector = await build()
    for cpu, expected in [(21, "ALERT"), (24, "RECOMMEND"), (25.5, "THROTTLE"),
                          (28.5, "PAUSE"), (30, "KILL")]:
        set_cpu(runtime, cpu)
        await gov._tick()
        assert gov.interventions[-1].level == expected
    levels = [r.level for r in gov.interventions]
    assert levels == ["ALERT", "RECOMMEND", "THROTTLE", "PAUSE", "KILL"]
    throttle = gov.interventions[2]
    assert throttle.requested and throttle.applied and throttle.verified
    assert runtime.profile("s1").throttle_fraction == 0.25
    assert gov.finished and gov.status == "KILLED"
    terminated = collector.of("terminated")
    assert terminated and terminated[-1]["verified"] is True


async def test_ladder_is_monotonic():
    gov, runtime, _ = await build()
    set_cpu(runtime, 25.5)
    await gov._tick()
    assert [r.level for r in gov.interventions] == ["ALERT", "RECOMMEND", "THROTTLE"]
    set_cpu(runtime, 22)  # ratio drops; no downgrade allowed
    await gov._tick()
    assert [r.level for r in gov.interventions] == ["ALERT", "RECOMMEND", "THROTTLE"]


async def test_catch_up_ladder_applies_skipped_rungs():
    gov, runtime, _ = await build()
    set_cpu(runtime, 30.0)  # ratio 1.0 in a single jump (slow-stats scenario)
    await gov._tick()
    assert [r.level for r in gov.interventions] == [
        "ALERT", "RECOMMEND", "THROTTLE", "PAUSE", "KILL"
    ]
    assert gov.finished


async def test_paused_stats_failure_does_not_escalate():
    budgets = Budgets(cpu_seconds=30, memory_bytes=256 * 1048576, tokens=20000,
                      wall_seconds=1.0, dollars=0.5)
    gov, runtime, _ = await build(budgets=budgets)
    await gov.manual_pause()

    async def broken_sample(handle):
        raise RuntimeError("empty stats body while paused")

    runtime.stats_provider.sample = broken_sample
    gov.handle.created_monotonic -= 2.0  # wall-clock exceeds budget while frozen
    await gov._tick()
    assert gov.error_streak == 0  # paused stats failures are not governor errors
    assert gov.finished
    assert gov.interventions[-1].level == "KILL"
    assert gov.last_ratios["wall_clock"] >= 1.0


async def test_pause_grace_escalates_to_kill():
    gov, runtime, _ = await build()
    set_cpu(runtime, 28.5)
    await gov._tick()
    assert gov.status == "PAUSED"
    await asyncio.sleep(0.08)
    await gov._tick()
    assert gov.finished
    assert "grace" in gov.interventions[-1].reason


async def test_operator_resume_clears_grace_then_repauses():
    gov, runtime, _ = await build()
    set_cpu(runtime, 28.5)
    await gov._tick()
    await gov.manual_resume()
    assert gov.paused_at is None
    assert runtime.profile("s1").frozen is False
    assert gov.status == "RUNNING"
    await gov._tick()  # ratio still >= PAUSE threshold -> re-pause
    assert gov.status == "PAUSED"
    assert gov.interventions[-1].level == "PAUSE"


async def test_tokens_and_dollars_drive_kill_without_cpu():
    gov, _, _ = await build(usage=UsageCounters(tokens=20000))
    await gov._tick()
    assert gov.finished and gov.interventions[-1].level == "KILL"
    gov2, _, _ = await build(usage=UsageCounters(dollars=0.50))
    await gov2._tick()
    assert gov2.finished


# --- fail-closed policy ---------------------------------------------------------------

async def test_five_consecutive_errors_force_kill():
    gov, runtime, collector = await build()

    async def broken_sample(handle):
        raise RuntimeError("stats unavailable")

    runtime.stats_provider.sample = broken_sample
    for _ in range(4):
        await gov._tick()
        assert not gov.finished
    await gov._tick()
    assert gov.finished
    assert len(collector.of("governor_error")) == 5
    assert "consecutive governor errors" in gov.interventions[-1].reason


async def test_apply_failure_recorded_separately_and_counts():
    gov, runtime, _ = await build()

    async def denied_throttle(handle, fraction):
        return Applied(True, False, False, "enforcement denied")

    runtime.throttle = denied_throttle
    set_cpu(runtime, 25.5)
    await gov._tick()
    record = gov.interventions[-1]
    assert record.requested is True
    assert record.applied is False
    assert record.verified is False
    assert gov.error_streak == 1


async def test_vanished_container_fail_closed():
    gov, runtime, collector = await build()
    runtime.profile("s1").gone = True
    await gov._tick()
    assert gov.finished and gov.status == "KILLED"
    assert collector.of("terminated")[-1]["verified"] is True


async def test_manual_kill_idempotent():
    gov, _, _ = await build()
    await gov.manual_kill("operator kill")
    count = len(gov.interventions)
    await gov.manual_kill("again")
    assert len(gov.interventions) == count


# --- watchdog --------------------------------------------------------------------------

async def test_watchdog_kills_stalled_governor():
    gov, _, _ = await build()
    gov.last_heartbeat = time.monotonic() - 20
    killed = []

    async def kill_callback(session_id, reason):
        killed.append((session_id, reason))

    watchdog = Watchdog(kill_callback, cfg=make_cfg())
    watchdog.register(gov)
    await watchdog._tick()
    assert killed and killed[0][0] == "s1"
    assert "heartbeat" in killed[0][1]


async def test_watchdog_ignores_finished_and_fresh():
    gov, _, _ = await build()
    killed = []

    async def kill_callback(session_id, reason):
        killed.append(session_id)

    watchdog = Watchdog(kill_callback, cfg=make_cfg())
    watchdog.register(gov)
    await watchdog._tick()  # fresh heartbeat
    assert not killed
    gov.finished = True
    await watchdog._tick()
    assert not killed


# --- free-running loop on this machine (no Docker) --------------------------------------

async def test_runaway_loop_reaches_kill_via_fake_burn():
    cfg = make_cfg(pause_grace_seconds=0.1)
    budgets = Budgets(cpu_seconds=1.0, memory_bytes=256 * 1048576, tokens=20000,
                      wall_seconds=300, dollars=0.5)
    gov, runtime, collector = await build(cfg=cfg, budgets=budgets)
    runtime.profile("s1").burn_rate = 2.0  # cpu-seconds per wall-second
    await gov.start()
    try:
        deadline = time.monotonic() + 5
        while not gov.finished and time.monotonic() < deadline:
            await asyncio.sleep(0.02)
    finally:
        await gov.stop()
    assert gov.finished
    levels = [r.level for r in gov.interventions]
    assert levels[0] == "ALERT"
    assert levels[-1] == "KILL"
    for expected in ("RECOMMEND", "THROTTLE", "PAUSE"):
        assert expected in levels
    assert collector.of("terminated")[-1]["verified"] is True
