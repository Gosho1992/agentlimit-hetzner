"""Health / readiness (F4) + the SSOT defaults endpoint (F5).

Readiness profile is `hetzner_docker`: Docker daemon, cgroup controllers (Linux)
or Docker Desktop (dev), seccomp file, signing key, ledger dir writable, LLM
health, ACCESS_TOKEN >= 24 chars. No KVM/microsandbox checks exist here.
"""
from __future__ import annotations

import asyncio
import json
import tempfile
from pathlib import Path

from fastapi import APIRouter, Request

from backend.config import settings

router = APIRouter(tags=["health"])


@router.get("/health")
async def health():
    return {"status": "ok", "profile": settings.deployment_profile}


@router.get("/api/defaults")
async def defaults():
    return settings.public_defaults()


@router.get("/api/scenarios")
async def scenarios():
    from backend.scenarios import SCENARIOS

    return SCENARIOS


async def readiness_checks(state) -> dict:
    checks: dict[str, dict] = {}

    def _docker_probe():
        import docker

        client = docker.from_env()
        client.ping()
        return client.version()

    docker_ok = False
    try:
        version = await asyncio.to_thread(_docker_probe)
        docker_ok = True
        checks["docker_daemon"] = {
            "ok": True,
            "detail": f"server {version.get('Version', '?')} ({version.get('Os', '?')})",
        }
    except Exception as exc:
        checks["docker_daemon"] = {"ok": False, "detail": str(exc)}

    if settings.is_linux:
        try:
            controllers = Path("/sys/fs/cgroup/cgroup.controllers").read_text()
            missing = [c for c in ("cpu", "memory", "pids") if c not in controllers.split()]
            checks["cgroup_controllers"] = {
                "ok": not missing,
                "detail": controllers.strip() if not missing else f"missing: {missing}",
            }
        except OSError as exc:
            checks["cgroup_controllers"] = {"ok": False, "detail": str(exc)}
    else:
        checks["docker_desktop"] = {
            "ok": docker_ok,
            "detail": "Docker Desktop engine reachable (dev)" if docker_ok else "Docker Desktop engine not reachable",
        }

    try:
        json.loads(settings.seccomp_file.read_text())
        checks["seccomp_profile"] = {"ok": True, "detail": str(settings.seccomp_file)}
    except (OSError, ValueError) as exc:
        checks["seccomp_profile"] = {"ok": False, "detail": str(exc)}

    key = getattr(state, "signing_key", None)
    checks["signing_key"] = {
        "ok": key is not None,
        "detail": "Ed25519 key loaded" if key else "signing key not loaded",
    }

    try:
        ledger_dir = settings.ledger_path
        ledger_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=ledger_dir, delete=True) as fh:
            fh.write(b"probe")
        checks["ledger_dir_writable"] = {"ok": True, "detail": str(ledger_dir)}
    except OSError as exc:
        checks["ledger_dir_writable"] = {"ok": False, "detail": str(exc)}

    adapter = getattr(state, "adapter", None)
    if adapter is not None:
        status = await adapter.health_cached()
        checks["llm_health"] = {
            "ok": status.ok,
            "detail": f"{status.provider}/{status.model}: {status.detail}",
        }
    else:
        checks["llm_health"] = {"ok": False, "detail": "adapter not initialized"}

    checks["access_token"] = {
        "ok": len(settings.access_token) >= 24,
        "detail": f"length {len(settings.access_token)} (requires >= 24)",
    }

    return checks


@router.get("/ready")
async def ready(request: Request):
    checks = await readiness_checks(request.app.state)
    return {
        "ready": all(c["ok"] for c in checks.values()),
        "profile": settings.deployment_profile,
        "runtime_class": settings.runtime_class,
        "runtime_label": settings.runtime_label,
        "checks": checks,
    }
