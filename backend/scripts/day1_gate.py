"""Day-1 deployment gate.

  python backend/scripts/day1_gate.py --dev   # dev machine: artifact/config integrity
                                            # is fatal; Docker/LLM availability is WARN
  python backend/scripts/day1_gate.py         # production: full readiness is fatal

Exit 0 = gate passed; 1 = fatal failure. Never silently skips a check.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.api.health import readiness_checks
from backend.config import settings
from backend.evidence.ledger import SigningKey
from backend.inference.adapter import LLMAdapter

FATAL_IN_DEV = {"seccomp_profile", "signing_key", "ledger_dir_writable", "access_token"}


def static_checks() -> list[tuple[str, bool, str]]:
    results: list[tuple[str, bool, str]] = []
    results.append((
        "deployment_profile == hetzner_docker",
        settings.deployment_profile == "hetzner_docker",
        settings.deployment_profile,
    ))
    try:
        profile = json.loads(settings.seccomp_file.read_text())
        denied = {
            name
            for rule in profile["syscalls"]
            if rule["action"] == "SCMP_ACT_ERRNO"
            for name in rule["names"]
        }
        required = {"mount", "ptrace", "bpf", "unshare", "setns", "io_uring_setup"}
        missing = required - denied
        results.append((
            "seccomp profile restrictive",
            not missing,
            "denies mount/ptrace/bpf/unshare/setns/io_uring" if not missing else f"missing: {missing}",
        ))
    except (OSError, ValueError, KeyError) as exc:
        results.append(("seccomp profile restrictive", False, str(exc)))
    apparmor = settings.seccomp_file.parent / "apparmor-agentlimit"
    results.append((
        "apparmor profile shipped",
        apparmor.exists() and "profile agentlimit" in apparmor.read_text(),
        str(apparmor),
    ))
    defaults = settings.public_defaults()
    ssot_ok = (
        defaults["budgets"]["cpu_seconds"] == settings.budget_cpu_seconds
        and defaults["ladder"]["ALERT"] == settings.ladder_alert
        and defaults["ladder"]["KILL"] == settings.ladder_kill
        and defaults["runtime_label"] == "Hardened Docker (shared-kernel)"
    )
    results.append(("defaults SSOT (config == API payload)", ssot_ok, f"cpu={settings.budget_cpu_seconds}s"))
    try:
        from backend.main import create_app

        create_app()
        results.append(("backend app imports", True, "create_app() ok"))
    except Exception as exc:
        results.append(("backend app imports", False, str(exc)))
    return results


async def runtime_checks(dev: bool) -> list[tuple[str, bool, str, bool]]:
    """Returns (name, ok, detail, fatal)."""
    key = SigningKey.load_or_create(settings.signing_key_file)
    adapter = LLMAdapter(settings)
    state = SimpleNamespace(signing_key=key, adapter=adapter)
    try:
        checks = await readiness_checks(state)
    finally:
        await adapter.aclose()
    rows = []
    for name, check in checks.items():
        fatal = (not dev) or name in FATAL_IN_DEV
        rows.append((name, check["ok"], check["detail"], fatal))
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description="AgentLimit day-1 gate")
    parser.add_argument("--dev", action="store_true", help="dev mode: Docker/LLM are warnings")
    args = parser.parse_args()

    rows: list[tuple[str, str, str]] = []
    failed = False
    for name, ok, detail in static_checks():
        status = "PASS" if ok else "FAIL"
        failed = failed or not ok
        rows.append((status, name, detail))

    for name, ok, detail, fatal in asyncio.run(runtime_checks(args.dev)):
        if ok:
            status = "PASS"
        elif fatal:
            status = "FAIL"
            failed = True
        else:
            status = "WARN"
        rows.append((status, name, detail))

    width = max(len(r[1]) for r in rows)
    for status, name, detail in rows:
        print(f"[{status:4}] {name:<{width}}  {detail}")
    print()
    if failed:
        print("GATE FAIL — fix the FAIL rows above before deploying.")
        return 1
    warns = sum(1 for r in rows if r[0] == "WARN")
    print(f"GATE PASS ({len(rows)} checks, {warns} warning(s))." if warns else f"GATE PASS ({len(rows)} checks).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
