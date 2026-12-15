"""P3 unit tests: hardened container spec, both stats providers, enforcement paths.

Docker daemon is not required here: a fake docker client captures API calls, and
cgroup v2 enforcement is exercised against tmp directories. Real-Docker behavior
is covered by backend/tests/integration (P7/P8).
"""
from __future__ import annotations

import json
import shutil
import time
from pathlib import Path
from types import SimpleNamespace

import docker.errors
import pytest

from backend.config import Settings
from backend.runtime.base import ContainerSpec, Handle, RuntimeGoneError
from backend.runtime.fake import FakeRuntime
from backend.runtime.hetzner_docker import HardenedDockerRuntime
from backend.runtime.stats import (
    CgroupV2StatsProvider,
    DockerStatsProvider,
    HybridStatsProvider,
    parse_cgroup_kv,
)

SECCOMP_PATH = Path(__file__).resolve().parents[3] / "deploy" / "seccomp-restrictive.json"
APPARMOR_PATH = Path(__file__).resolve().parents[3] / "deploy" / "apparmor-agentlimit"


def make_settings(**kw) -> Settings:
    return Settings(_env_file=None, **kw)


class FakeContainer:
    def __init__(self, client: "FakeDockerClient"):
        self.id = "cid123"
        self.name = "agentlimit-test"
        self._client = client
        self.attrs = {
            "State": {"Running": True, "Paused": False, "Status": "running", "Pid": 4242},
            "HostConfig": {},
        }
        self.update_calls: list[dict] = []
        self.kill_calls: list = []
        self.remove_calls: list = []
        self.stats_data = {
            "cpu_stats": {"cpu_usage": {"total_usage": 2_500_000_000}},
            "memory_stats": {"usage": 100_000_000, "stats": {"inactive_file": 20_000_000}},
            "pids_stats": {"current": 3},
        }

    def stats(self, stream=False, decode=False):
        if stream:
            def gen():
                yield self.stats_data
            return gen()
        return self.stats_data

    def update(self, **kw):
        self.update_calls.append(kw)
        self.attrs["HostConfig"]["CpuQuota"] = kw.get("cpu_quota")

    def pause(self):
        self.attrs["State"]["Paused"] = True

    def unpause(self):
        self.attrs["State"]["Paused"] = False

    def reload(self):
        pass

    def kill(self, signal=None):
        self.kill_calls.append(signal)
        self.attrs["State"]["Running"] = False
        self.attrs["State"]["Status"] = "exited"

    def remove(self, force=False):
        self.remove_calls.append(force)
        self._client.containers.gone = True
        if self._client.cgroup_dir is not None:
            shutil.rmtree(self._client.cgroup_dir, ignore_errors=True)

    def top(self):
        return {"Processes": []}

    def exec_run(self, cmd, **kw):
        if self._client.exec_sleep:
            time.sleep(self._client.exec_sleep)
        return SimpleNamespace(exit_code=0, output=(b"out", b"err"))


class FakeContainers:
    def __init__(self, client: "FakeDockerClient"):
        self._client = client
        self.run_kwargs: dict | None = None
        self.run_image = None
        self.run_command = None
        self.container = FakeContainer(client)
        self.gone = False

    def run(self, image, command, **kw):
        self.run_image = image
        self.run_command = command
        self.run_kwargs = kw
        return self.container

    def get(self, cid):
        if self.gone:
            raise docker.errors.NotFound(f"container {cid} gone")
        return self.container


class FakeDockerClient:
    def __init__(self):
        self.containers = FakeContainers(self)
        self.cgroup_dir: Path | None = None
        self.exec_sleep = 0.0


def make_runtime(**cfg) -> tuple[HardenedDockerRuntime, FakeDockerClient]:
    client = FakeDockerClient()
    runtime = HardenedDockerRuntime(make_settings(**cfg), client=client)
    return runtime, client


def make_handle(session_id="s1", cgroup_path=None) -> Handle:
    return Handle(session_id, "cid123", "agentlimit-test", time.monotonic(),
                  "hardened_docker_shared_kernel", cgroup_path)


# --- seccomp + apparmor artifacts -------------------------------------------------

def test_seccomp_profile_valid_and_restrictive():
    profile = json.loads(SECCOMP_PATH.read_text())
    assert profile["defaultAction"] in ("SCMP_ACT_ALLOW", "SCMP_ACT_ERRNO")
    denied = set()
    for rule in profile["syscalls"]:
        if rule["action"] == "SCMP_ACT_ERRNO":
            denied.update(rule["names"])
    for required in ("mount", "umount2", "pivot_root", "ptrace", "bpf", "unshare",
                     "setns", "kexec_load", "init_module", "reboot", "io_uring_setup",
                     "open_by_handle_at", "perf_event_open", "userfaultfd", "keyctl"):
        assert required in denied, f"{required} must be denied"
    clone_rules = [r for r in profile["syscalls"] if "clone" in r["names"] and r.get("args")]
    assert clone_rules, "clone namespace flags must be filtered"


def test_apparmor_profile_present_and_restrictive():
    text = APPARMOR_PATH.read_text()
    assert "profile agentlimit" in text
    assert "deny mount" in text
    assert "deny ptrace" in text
    assert "deny /sys/kernel/security/** rw" in text


# --- hardened spec + create -------------------------------------------------------

def test_build_spec_hardening_fields():
    runtime, _ = make_runtime()
    spec = runtime.build_spec("s1")
    assert spec.user == "nobody"
    assert spec.mem_limit == "256m"
    assert spec.cpu_quota == 100_000
    assert spec.pids_limit == 64
    for mount, opts in spec.tmpfs.items():
        assert mount in ("/tmp", "/workspace")
        assert "noexec" in opts and "nosuid" in opts and "nodev" in opts and "size=" in opts
        assert "mode=1777" in opts  # nobody must be able to write the mount points
    json.loads(spec.seccomp_json)  # inline JSON must parse


async def test_create_passes_all_hardening_to_docker():
    runtime, client = make_runtime()
    spec = runtime.build_spec("s1")
    handle = await runtime.create(spec)
    kw = client.containers.run_kwargs
    assert kw["network_mode"] == "none"
    assert kw["read_only"] is True
    assert kw["cap_drop"] == ["ALL"]
    assert kw["environment"] == {}
    assert kw["user"] == "nobody"
    assert kw["mem_limit"] == kw["memswap_limit"] == "256m"
    assert kw["pids_limit"] == 64
    assert "binds" not in kw and "volumes" not in kw
    assert "no-new-privileges:true" in kw["security_opt"]
    seccomp_opts = [o for o in kw["security_opt"] if o.startswith("seccomp=")]
    assert seccomp_opts and json.loads(seccomp_opts[0][len("seccomp="):])
    assert kw["labels"]["agentlimit.runtime_class"] == "hardened_docker_shared_kernel"
    assert handle.container_id == "cid123"
    assert handle.cgroup_path is None  # Windows dev: no cgroup enforcement


# --- stats providers ---------------------------------------------------------------

async def test_docker_stats_provider_working_set_and_cpu():
    _, client = make_runtime()
    provider = DockerStatsProvider(client)
    snap = await provider.sample(make_handle())
    assert snap.cpu_seconds == pytest.approx(2.5)
    assert snap.memory_bytes == 80_000_000  # usage - inactive_file
    assert snap.pids == 3
    assert snap.source == "docker_stats_api"


async def test_docker_stats_provider_gone():
    _, client = make_runtime()
    client.containers.gone = True
    with pytest.raises(RuntimeGoneError):
        await DockerStatsProvider(client).sample(make_handle())


def test_parse_cgroup_kv():
    parsed = parse_cgroup_kv("usage_usec 12345\nuser_usec 100\nsystem_usec 20\nbad line here\n")
    assert parsed["usage_usec"] == 12345
    assert "bad" not in parsed


async def test_cgroup_stats_provider_reads_files(tmp_path):
    (tmp_path / "cpu.stat").write_text("usage_usec 2500000\nuser_usec 2000000\n")
    (tmp_path / "memory.current").write_text("104857600\n")
    (tmp_path / "pids.current").write_text("5\n")
    snap = await CgroupV2StatsProvider().sample(make_handle(cgroup_path=str(tmp_path)))
    assert snap.cpu_seconds == pytest.approx(2.5)
    assert snap.memory_bytes == 104857600
    assert snap.pids == 5
    assert snap.source == "cgroup_v2"


async def test_cgroup_stats_provider_gone(tmp_path):
    missing = tmp_path / "nope"
    with pytest.raises(RuntimeGoneError):
        await CgroupV2StatsProvider().sample(make_handle(cgroup_path=str(missing)))


async def test_hybrid_provider_selection():
    _, client = make_runtime()
    hybrid = HybridStatsProvider(CgroupV2StatsProvider(), DockerStatsProvider(client))
    assert hybrid.provider_for(make_handle()).name == "docker_stats_api"
    assert hybrid.provider_for(make_handle(cgroup_path="/sys/fs/cgroup/x")).name == "cgroup_v2"


# --- enforcement: throttle / pause / resume ----------------------------------------

async def test_throttle_cgroup_rewrites_cpu_max(tmp_path):
    runtime, _ = make_runtime()
    (tmp_path / "cpu.max").write_text("100000 100000")
    applied = await runtime.throttle(make_handle(cgroup_path=str(tmp_path)), 0.25)
    assert applied.requested and applied.applied and applied.verified
    assert (tmp_path / "cpu.max").read_text() == "25000 100000"


async def test_throttle_docker_update():
    runtime, client = make_runtime()
    applied = await runtime.throttle(make_handle(), 0.25)
    assert applied.applied and applied.verified
    assert client.containers.container.update_calls == [{"cpu_quota": 25000, "cpu_period": 100000}]


async def test_pause_resume_cgroup_freeze(tmp_path):
    runtime, _ = make_runtime()
    (tmp_path / "cgroup.freeze").write_text("0")
    handle = make_handle(cgroup_path=str(tmp_path))
    paused = await runtime.pause(handle)
    assert paused.verified and (tmp_path / "cgroup.freeze").read_text() == "1"
    resumed = await runtime.resume(handle)
    assert resumed.verified and (tmp_path / "cgroup.freeze").read_text() == "0"


async def test_pause_resume_docker():
    runtime, client = make_runtime()
    handle = make_handle()
    assert (await runtime.pause(handle)).verified
    assert client.containers.container.attrs["State"]["Paused"] is True
    assert (await runtime.resume(handle)).verified
    assert client.containers.container.attrs["State"]["Paused"] is False


# --- kill + independent verification ------------------------------------------------

async def test_kill_docker_verified():
    runtime, client = make_runtime()
    proof = await runtime.kill(make_handle())
    assert client.containers.container.kill_calls == ["SIGKILL"]
    assert client.containers.container.remove_calls == [True]
    assert proof.container_gone and proof.processes_gone
    assert proof.cgroup_gone is None  # not applicable on dev
    assert proof.verified


async def test_kill_cgroup_writes_cgroup_kill_and_verifies_gone(tmp_path):
    runtime, client = make_runtime()
    (tmp_path / "cgroup.kill").write_text("0")
    client.cgroup_dir = tmp_path
    handle = make_handle(cgroup_path=str(tmp_path))
    proof = await runtime.kill(handle)
    assert proof.container_gone and proof.processes_gone
    assert proof.cgroup_gone is True
    assert proof.verified
    assert "cgroup.kill" in proof.detail


async def test_exec_timeout_returns_timed_out():
    runtime, client = make_runtime()
    client.exec_sleep = 0.3
    result = await runtime.exec_code(make_handle(), "print(1)", timeout=0.05)
    assert result.timed_out and result.exit_code is None


async def test_exec_success_demux():
    runtime, _ = make_runtime()
    result = await runtime.exec_code(make_handle(), "print(1)", timeout=5)
    assert result.exit_code == 0 and result.stdout == "out" and result.stderr == "err"


# --- simulated runtime ---------------------------------------------------------------

async def test_fake_runtime_lifecycle_and_burn():
    runtime = FakeRuntime()
    spec = ContainerSpec("s1", "img", "256m", 100000, 100000, 64, {}, "{}")
    handle = await runtime.create(spec)
    profile = runtime.profile("s1")
    profile.burn_rate = 100.0
    profile.cpu_seconds = 10.0
    snap = await runtime.stats_provider.sample(handle)
    assert snap.cpu_seconds >= 10.0
    assert (await runtime.pause(handle)).verified
    frozen_cpu = profile.cpu_seconds
    time.sleep(0.05)
    await runtime.stats_provider.sample(handle)
    assert profile.cpu_seconds == frozen_cpu  # frozen stops accrual
    proof = await runtime.kill(handle)
    assert proof.verified
    with pytest.raises(RuntimeGoneError):
        await runtime.stats_provider.sample(handle)
