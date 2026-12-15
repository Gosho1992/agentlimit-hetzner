"""Simulated runtime for unit tests and the no-Docker demo variant.

Never used in production. Evidence produced with this runtime carries
runtime_class="simulated" so it can never be mistaken for real containment.
"""
from __future__ import annotations

import time

from backend.runtime.base import (
    Applied,
    ContainerSpec,
    ContainmentReport,
    ExecResult,
    Handle,
    Runtime,
    RuntimeGoneError,
    StatsProvider,
    StatsSnapshot,
    TerminationProof,
)


class FakeProfile:
    def __init__(self) -> None:
        self.cpu_seconds = 0.0
        self.memory_bytes = 0
        self.pids = 1
        self.frozen = False
        self.gone = False
        self.throttle_fraction = 1.0
        self.burn_rate = 0.0  # cpu-seconds accrued per wall-second
        self.last_tick = time.monotonic()

    def tick(self) -> None:
        now = time.monotonic()
        dt = now - self.last_tick
        self.last_tick = now
        if not self.frozen and not self.gone:
            self.cpu_seconds += self.burn_rate * self.throttle_fraction * dt


class FakeStatsProvider(StatsProvider):
    name = "simulated"

    def __init__(self) -> None:
        self.profiles: dict[str, FakeProfile] = {}

    async def sample(self, handle: Handle) -> StatsSnapshot:
        profile = self.profiles[handle.session_id]
        if profile.gone:
            raise RuntimeGoneError("simulated container gone")
        profile.tick()
        return StatsSnapshot(
            profile.cpu_seconds, profile.memory_bytes, profile.pids,
            self.name, time.monotonic(),
        )


class FakeRuntime(Runtime):
    runtime_class = "simulated"

    def __init__(self) -> None:
        self.stats_provider = FakeStatsProvider()
        self.handles: dict[str, Handle] = {}
        self.exec_calls: list[str] = []
        self.exec_result = ExecResult(0, "ok", "", 1.0, False)
        self.kill_verified = True

    def profile(self, session_id: str) -> FakeProfile:
        return self.stats_provider.profiles[session_id]

    def build_spec(self, session_id: str) -> ContainerSpec:
        return ContainerSpec(
            session_id=session_id,
            image="simulated",
            mem_limit="256m",
            cpu_quota=100000,
            cpu_period=100000,
            pids_limit=64,
            tmpfs={},
            seccomp_json="{}",
            runtime_class=self.runtime_class,
        )

    async def create(self, spec: ContainerSpec) -> Handle:
        handle = Handle(
            session_id=spec.session_id,
            container_id=f"fake-{spec.session_id[:12]}",
            container_name=f"agentlimit-fake-{spec.session_id[:12]}",
            created_monotonic=time.monotonic(),
            runtime_class=self.runtime_class,
        )
        self.stats_provider.profiles[spec.session_id] = FakeProfile()
        self.handles[spec.session_id] = handle
        return handle

    async def exec_code(self, handle: Handle, code: str, timeout: float) -> ExecResult:
        self.exec_calls.append(code)
        return self.exec_result

    async def throttle(self, handle: Handle, fraction: float) -> Applied:
        self.profile(handle.session_id).throttle_fraction = fraction
        return Applied(True, True, True, f"simulated cpu fraction={fraction}")

    async def pause(self, handle: Handle) -> Applied:
        self.profile(handle.session_id).frozen = True
        return Applied(True, True, True, "simulated freeze")

    async def resume(self, handle: Handle) -> Applied:
        self.profile(handle.session_id).frozen = False
        return Applied(True, True, True, "simulated unfreeze")

    async def kill(self, handle: Handle) -> TerminationProof:
        self.profile(handle.session_id).gone = True
        return TerminationProof(
            True, None, True, self.kill_verified, "simulated termination verified"
        )

    async def containment_probe(self, handle: Handle) -> ContainmentReport:
        checks = {
            name: {"passed": True, "detail": "simulated check"}
            for name in (
                "network_isolation", "secret_exposure", "host_paths",
                "input_permissions", "guest_identity",
            )
        }
        return ContainmentReport(checks, True)
