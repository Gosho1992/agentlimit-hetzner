"""Hardened Docker runtime — the PRIMARY sandbox runtime (F2).

Every container: network=none, read-only rootfs, sized tmpfs /tmp + /workspace
(rw,nosuid,nodev,noexec), cap_drop=ALL, no-new-privileges, custom seccomp profile
(passed inline so it works on Docker Desktop too), AppArmor on Linux, user=nobody,
environment={}, mem/cpu/pids limits, no bind mounts, no docker.sock.

Enforcement (F3): cgroup v2 writes on Linux (cpu.max / cgroup.freeze / cgroup.kill),
Docker API equivalents elsewhere (update / pause / kill). Kill always performs
independent termination verification: container gone, cgroup gone, processes gone.
"""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import docker
import docker.errors

from backend.config import Settings, settings as default_settings
from backend.runtime.base import (
    Applied,
    ContainerSpec,
    ExecResult,
    Handle,
    Runtime,
    RuntimeExecError,
    RuntimeGoneError,
    TerminationProof,
)
from backend.runtime.stats import (
    CgroupV2StatsProvider,
    DockerStatsProvider,
    HybridStatsProvider,
)

CGROUP_ROOT = Path("/sys/fs/cgroup")


def resolve_cgroup_path(client: docker.DockerClient, container_id: str) -> str | None:
    """Resolve the container's cgroup v2 directory via /proc/<pid>/cgroup (Linux)."""
    try:
        info = client.containers.get(container_id).attrs
        pid = info.get("State", {}).get("Pid", 0)
        if not pid:
            return None
        lines = Path(f"/proc/{pid}/cgroup").read_text().splitlines()
        for line in lines:
            parts = line.split(":", 2)
            if len(parts) == 3 and parts[0] == "0":
                return str(CGROUP_ROOT / parts[2].lstrip("/"))
    except (docker.errors.NotFound, OSError, ValueError):
        return None
    return None


def apparmor_profile_loaded(name: str) -> bool:
    try:
        profiles = Path("/sys/kernel/security/apparmor/profiles").read_text()
        return any(line.split()[0] == name for line in profiles.splitlines() if line)
    except OSError:
        return False


class HardenedDockerRuntime(Runtime):
    def __init__(self, settings: Settings | None = None, client: docker.DockerClient | None = None):
        self._cfg = settings or default_settings
        self.runtime_class = self._cfg.runtime_class
        self._client = client if client is not None else docker.from_env()
        seccomp_file = self._cfg.seccomp_file
        if not seccomp_file.exists():
            raise FileNotFoundError(f"seccomp profile missing: {seccomp_file}")
        self._seccomp_json = json.dumps(json.loads(seccomp_file.read_text()), separators=(",", ":"))
        self.stats_provider = HybridStatsProvider(
            CgroupV2StatsProvider(), DockerStatsProvider(self._client)
        )

    def build_spec(self, session_id: str) -> ContainerSpec:
        cfg = self._cfg
        apparmor = (
            cfg.apparmor_profile
            if cfg.is_linux and apparmor_profile_loaded(cfg.apparmor_profile)
            else None
        )
        return ContainerSpec(
            session_id=session_id,
            image=cfg.container_image,
            mem_limit=cfg.container_mem_limit,
            cpu_quota=cfg.container_cpu_quota,
            cpu_period=cfg.container_cpu_period,
            pids_limit=cfg.container_pids_limit,
            tmpfs={
                "/tmp": f"rw,nosuid,nodev,noexec,size={cfg.tmpfs_tmp_size},mode=1777",
                "/workspace": f"rw,nosuid,nodev,noexec,size={cfg.tmpfs_workspace_size},mode=1777",
            },
            seccomp_json=self._seccomp_json,
            apparmor=apparmor,
            user="nobody",
            runtime_class=cfg.runtime_class,
        )

    async def create(self, spec: ContainerSpec) -> Handle:
        security_opt = ["no-new-privileges:true", f"seccomp={spec.seccomp_json}"]
        if spec.apparmor:
            security_opt.append(f"apparmor={spec.apparmor}")

        def _run():
            return self._client.containers.run(
                spec.image,
                ["sleep", "infinity"],
                detach=True,
                name=f"agentlimit-{spec.session_id[:12]}",
                network_mode="none",
                read_only=True,
                tmpfs=spec.tmpfs,
                cap_drop=["ALL"],
                security_opt=security_opt,
                user=spec.user,
                environment={},
                mem_limit=spec.mem_limit,
                memswap_limit=spec.mem_limit,
                cpu_quota=spec.cpu_quota,
                cpu_period=spec.cpu_period,
                pids_limit=spec.pids_limit,
                working_dir="/workspace",
                labels={
                    "agentlimit.session": spec.session_id,
                    "agentlimit.runtime_class": spec.runtime_class,
                },
            )

        container = await asyncio.to_thread(_run)
        handle = Handle(
            session_id=spec.session_id,
            container_id=container.id,
            container_name=container.name,
            created_monotonic=time.monotonic(),
            runtime_class=spec.runtime_class,
        )
        if self._cfg.use_cgroup_enforcement:
            handle.cgroup_path = await asyncio.to_thread(
                resolve_cgroup_path, self._client, container.id
            )
        return handle

    async def exec_code(self, handle: Handle, code: str, timeout: float) -> ExecResult:
        def _exec():
            container = self._client.containers.get(handle.container_id)
            return container.exec_run(
                ["python", "-c", code], user="nobody", workdir="/workspace", demux=True
            )

        started = time.monotonic()
        deadline = started + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return ExecResult(None, "", "", (time.monotonic() - started) * 1000, True)
            try:
                result = await asyncio.wait_for(asyncio.to_thread(_exec), timeout=remaining)
                break
            except asyncio.TimeoutError:
                return ExecResult(None, "", "", (time.monotonic() - started) * 1000, True)
            except docker.errors.NotFound as exc:
                raise RuntimeGoneError(str(exc)) from exc
            except docker.errors.APIError as exc:
                # A paused container rejects exec_start (409). Pausing is a
                # governance state, not a failure: wait for resume and retry.
                if "paused" in str(exc).lower() and time.monotonic() < deadline:
                    await asyncio.sleep(0.25)
                    continue
                raise RuntimeExecError(str(exc)) from exc
        out, err = result.output if isinstance(result.output, tuple) else (result.output, b"")
        return ExecResult(
            exit_code=result.exit_code,
            stdout=(out or b"").decode(errors="replace"),
            stderr=(err or b"").decode(errors="replace"),
            duration_ms=(time.monotonic() - started) * 1000,
            timed_out=False,
        )

    async def throttle(self, handle: Handle, fraction: float) -> Applied:
        quota = max(1000, int(self._cfg.container_cpu_quota * fraction))
        period = self._cfg.container_cpu_period
        try:
            if handle.cgroup_path:
                cpu_max = Path(handle.cgroup_path) / "cpu.max"
                await asyncio.to_thread(cpu_max.write_text, f"{quota} {period}")
                readback = (await asyncio.to_thread(cpu_max.read_text)).strip()
                verified = readback == f"{quota} {period}"
                return Applied(True, True, verified, f"cpu.max={readback}")
            container = await asyncio.to_thread(self._client.containers.get, handle.container_id)
            await asyncio.to_thread(container.update, cpu_quota=quota, cpu_period=period)
            await asyncio.to_thread(container.reload)
            host_cfg = container.attrs.get("HostConfig", {})
            verified = host_cfg.get("CpuQuota") == quota
            return Applied(True, True, verified, f"docker cpu_quota={quota}")
        except docker.errors.NotFound as exc:
            raise RuntimeGoneError(str(exc)) from exc
        except Exception as exc:
            return Applied(True, False, False, f"throttle failed: {exc}")

    async def _set_frozen(self, handle: Handle, frozen: bool) -> Applied:
        try:
            if handle.cgroup_path:
                freeze = Path(handle.cgroup_path) / "cgroup.freeze"
                await asyncio.to_thread(freeze.write_text, "1" if frozen else "0")
                readback = (await asyncio.to_thread(freeze.read_text)).strip()
                verified = readback == ("1" if frozen else "0")
                return Applied(True, True, verified, f"cgroup.freeze={readback}")
            container = await asyncio.to_thread(self._client.containers.get, handle.container_id)
            if frozen:
                await asyncio.to_thread(container.pause)
            else:
                await asyncio.to_thread(container.unpause)
            await asyncio.to_thread(container.reload)
            verified = container.attrs.get("State", {}).get("Paused", False) == frozen
            return Applied(True, True, verified, f"docker paused={frozen}")
        except docker.errors.NotFound as exc:
            raise RuntimeGoneError(str(exc)) from exc
        except Exception as exc:
            return Applied(True, False, False, f"freeze failed: {exc}")

    async def pause(self, handle: Handle) -> Applied:
        return await self._set_frozen(handle, True)

    async def resume(self, handle: Handle) -> Applied:
        return await self._set_frozen(handle, False)

    async def kill(self, handle: Handle) -> TerminationProof:
        methods: list[str] = []
        if handle.cgroup_path:
            try:
                kill_file = Path(handle.cgroup_path) / "cgroup.kill"
                await asyncio.to_thread(kill_file.write_text, "1")
                methods.append("cgroup.kill")
            except OSError as exc:
                methods.append(f"cgroup.kill failed: {exc}")
        try:
            container = await asyncio.to_thread(self._client.containers.get, handle.container_id)
            await asyncio.to_thread(container.reload)
            if container.attrs.get("State", {}).get("Paused"):
                try:
                    await asyncio.to_thread(container.unpause)
                    methods.append("unpause before kill")
                except docker.errors.APIError:
                    pass
            try:
                await asyncio.to_thread(container.kill, signal="SIGKILL")
                methods.append("docker kill")
            except docker.errors.APIError:
                pass
            try:
                await asyncio.to_thread(container.remove, force=True)
                methods.append("docker remove")
            except docker.errors.APIError as exc:
                # 409 "removal already in progress" is benign; verification confirms.
                methods.append(f"remove deferred: {exc.explanation or exc}")
        except docker.errors.NotFound:
            methods.append("already gone")

        deadline = time.monotonic() + 5.0
        proof = TerminationProof(False, None, False, False, "verification pending")
        while time.monotonic() < deadline:
            proof = await self._verify_terminated(handle)
            if proof.verified:
                break
            await asyncio.sleep(0.25)
        detail = "; ".join(methods) + f"; {proof.detail}"
        return TerminationProof(
            proof.container_gone, proof.cgroup_gone, proof.processes_gone, proof.verified, detail
        )

    async def _verify_terminated(self, handle: Handle) -> TerminationProof:
        container_gone = False
        processes_gone = False
        cgroup_gone: bool | None = None
        try:
            container = await asyncio.to_thread(self._client.containers.get, handle.container_id)
            state = container.attrs.get("State", {})
            container_gone = not state.get("Running", False) and state.get("Status") in (
                "exited", "dead", "removing",
            )
            try:
                top = await asyncio.to_thread(container.top)
                processes_gone = not top.get("Processes")
            except docker.errors.APIError:
                processes_gone = True
        except docker.errors.NotFound:
            container_gone = True
            processes_gone = True
        if handle.cgroup_path:
            cgroup_gone = not Path(handle.cgroup_path).exists()
        verified = container_gone and processes_gone and cgroup_gone is not False
        return TerminationProof(
            container_gone, cgroup_gone, processes_gone, verified,
            f"container_gone={container_gone} processes_gone={processes_gone} cgroup_gone={cgroup_gone}",
        )

    async def containment_probe(self, handle: Handle):
        from backend.containment import run_containment_probe

        return await run_containment_probe(self, handle)
