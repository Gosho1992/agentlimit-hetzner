"""Stats providers (F3): cgroup v2 for Linux prod, Docker Stats API for dev.

Both expose the same StatsProvider interface so the governor is identical on
every platform. HybridStatsProvider selects per handle: cgroup v2 when a cgroup
path was resolved at container creation (Linux), Docker Stats API otherwise
(Windows/macOS Docker Desktop).
"""
from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path

import docker
import docker.errors

from backend.runtime.base import Handle, RuntimeGoneError, StatsProvider, StatsSnapshot


def parse_cgroup_kv(text: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2:
            try:
                out[parts[0]] = int(parts[1])
            except ValueError:
                continue
    return out


class DockerStatsProvider(StatsProvider):
    """Docker Stats API provider for Windows/macOS dev (F3).

    A per-container background reader consumes the streaming stats endpoint and
    caches the latest snapshot, so governor samples never block on the daemon
    (one-shot stats on Docker Desktop can take 1-2 s under load).
    """

    name = "docker_stats_api"
    CACHE_MAX_AGE = 5.0

    def __init__(self, client: docker.DockerClient):
        self._client = client
        self._cache: dict[str, tuple[dict, float]] = {}
        self._readers: dict[str, threading.Thread] = {}

    def _ensure_reader(self, handle: Handle) -> None:
        cid = handle.container_id
        if cid in self._readers:
            return

        def _pump() -> None:
            try:
                container = self._client.containers.get(cid)
                for chunk in container.stats(stream=True, decode=True):
                    self._cache[cid] = (chunk, time.monotonic())
            except Exception:
                pass
            finally:
                self._readers.pop(cid, None)

        thread = threading.Thread(target=_pump, daemon=True)
        self._readers[cid] = thread
        thread.start()

    async def sample(self, handle: Handle) -> StatsSnapshot:
        self._ensure_reader(handle)
        cached = self._cache.get(handle.container_id)
        if cached is not None and time.monotonic() - cached[1] < self.CACHE_MAX_AGE:
            data = cached[0]
        else:
            def _read() -> dict:
                container = self._client.containers.get(handle.container_id)
                return container.stats(stream=False)

            try:
                data = await asyncio.to_thread(_read)
            except docker.errors.NotFound as exc:
                raise RuntimeGoneError(f"container {handle.container_id} gone") from exc
            except ValueError as exc:
                raise RuntimeError(f"stats response not JSON: {exc}") from exc
        cpu_ns = data.get("cpu_stats", {}).get("cpu_usage", {}).get("total_usage", 0)
        mem_stats = data.get("memory_stats", {})
        mem_stats_inner = mem_stats.get("stats", {}) or {}
        inactive = mem_stats_inner.get(
            "inactive_file", mem_stats_inner.get("total_inactive_file", 0)
        )
        memory = max(0, mem_stats.get("usage", 0) - inactive)
        pids = (data.get("pids_stats", {}) or {}).get("current", 0)
        return StatsSnapshot(
            cpu_seconds=cpu_ns / 1e9,
            memory_bytes=memory,
            pids=pids,
            source=self.name,
            sampled_monotonic=time.monotonic(),
        )


class CgroupV2StatsProvider(StatsProvider):
    name = "cgroup_v2"

    async def sample(self, handle: Handle) -> StatsSnapshot:
        if not handle.cgroup_path:
            raise RuntimeGoneError("no cgroup path resolved for handle")
        path = Path(handle.cgroup_path)

        def _read() -> tuple[int, int, int]:
            if not path.exists():
                raise RuntimeGoneError(f"cgroup {path} gone")
            cpu = parse_cgroup_kv((path / "cpu.stat").read_text())
            memory = int((path / "memory.current").read_text().strip())
            pids = int((path / "pids.current").read_text().strip())
            return cpu.get("usage_usec", 0), memory, pids

        usage_usec, memory, pids = await asyncio.to_thread(_read)
        return StatsSnapshot(
            cpu_seconds=usage_usec / 1e6,
            memory_bytes=memory,
            pids=pids,
            source=self.name,
            sampled_monotonic=time.monotonic(),
        )


class HybridStatsProvider(StatsProvider):
    """Per-handle selection: cgroup v2 on Linux prod, Docker Stats API in dev."""

    name = "hybrid"

    def __init__(self, cgroup: CgroupV2StatsProvider, docker_stats: DockerStatsProvider):
        self._cgroup = cgroup
        self._docker = docker_stats

    def provider_for(self, handle: Handle) -> StatsProvider:
        if handle.cgroup_path:
            return self._cgroup
        return self._docker

    async def sample(self, handle: Handle) -> StatsSnapshot:
        return await self.provider_for(handle).sample(handle)
