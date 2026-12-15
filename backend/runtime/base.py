"""Runtime abstraction: interfaces + value types shared by all runtimes (F3)."""
from __future__ import annotations

import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field


@dataclass
class ContainerSpec:
    session_id: str
    image: str
    mem_limit: str
    cpu_quota: int
    cpu_period: int
    pids_limit: int
    tmpfs: dict[str, str]
    seccomp_json: str
    apparmor: str | None = None
    user: str = "nobody"
    runtime_class: str = "hardened_docker_shared_kernel"


@dataclass
class Handle:
    session_id: str
    container_id: str
    container_name: str
    created_monotonic: float
    runtime_class: str
    cgroup_path: str | None = None
    meta: dict = field(default_factory=dict)

    def wall_seconds(self) -> float:
        return time.monotonic() - self.created_monotonic


@dataclass(frozen=True)
class StatsSnapshot:
    cpu_seconds: float
    memory_bytes: int
    pids: int
    source: str
    sampled_monotonic: float


@dataclass(frozen=True)
class ExecResult:
    exit_code: int | None
    stdout: str
    stderr: str
    duration_ms: float
    timed_out: bool


@dataclass(frozen=True)
class Applied:
    """Requested / applied / verified are recorded separately (F8)."""

    requested: bool
    applied: bool
    verified: bool
    detail: str


@dataclass(frozen=True)
class TerminationProof:
    container_gone: bool
    cgroup_gone: bool | None  # None where cgroups are not applicable (dev)
    processes_gone: bool
    verified: bool
    detail: str


@dataclass(frozen=True)
class ContainmentReport:
    checks: dict[str, dict]
    all_passed: bool


class RuntimeGoneError(Exception):
    """Container/cgroup no longer exists."""


class RuntimeExecError(Exception):
    """Exec failed for a reason other than timeout (e.g. paused container)."""


class StatsProvider(ABC):
    name: str

    @abstractmethod
    async def sample(self, handle: Handle) -> StatsSnapshot:
        """Return cumulative resource usage for the handle."""


class Runtime(ABC):
    runtime_class: str
    stats_provider: StatsProvider

    @abstractmethod
    async def create(self, spec: ContainerSpec) -> Handle: ...

    @abstractmethod
    async def exec_code(self, handle: Handle, code: str, timeout: float) -> ExecResult: ...

    @abstractmethod
    async def throttle(self, handle: Handle, fraction: float) -> Applied: ...

    @abstractmethod
    async def pause(self, handle: Handle) -> Applied: ...

    @abstractmethod
    async def resume(self, handle: Handle) -> Applied: ...

    @abstractmethod
    async def kill(self, handle: Handle) -> TerminationProof: ...

    @abstractmethod
    async def containment_probe(self, handle: Handle) -> ContainmentReport: ...

    async def aclose(self) -> None:
        return None
