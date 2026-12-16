"""Day-1 deployment gate.

  python backend/scripts/day1_gate.py --dev   # dev machine: artifact/config integrity
                                            # is fatal; Docker/LLM availability is WARN
  python backend/scripts/day1_gate.py --prod  # production: full readiness is fatal
  python backend/scripts/day1_gate.py         # same as --prod (default)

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


async def p15_checks() -> list[tuple[str, bool, str]]:
    """P12–P14 subsystem integrity (fatal in every profile). Never silent."""
    import base64
    import subprocess

    from backend.config import PROJECT_ROOT

    results: list[tuple[str, bool, str]] = []

    try:
        from backend.governance.loop_detector import classify_tool

        classes = {
            "execute_code": classify_tool("execute_code"),
            "list_files": classify_tool("list_files"),
            "retry_call": classify_tool("retry_call"),
            "write_file": classify_tool("write_file"),
        }
        ok = (
            settings.loop_repetition_window > 0
            and settings.loop_stall_seconds > 0
            and settings.loop_hard_stop_seconds > 0
            and classes == {
                "execute_code": "high_impact", "list_files": "read_only",
                "retry_call": "retry", "write_file": "write",
            }
        )
        results.append(("loop detector config + tool classes", ok, str(classes)))
    except Exception as exc:
        results.append(("loop detector config + tool classes", False, str(exc)))

    try:
        from backend.credentials.vault import CredentialVault

        vault = CredentialVault(settings.vault_db_file, settings.master_key_file, settings)
        key_len = len(base64.b64decode(settings.master_key_file.read_text().strip()))
        gitignored = ".master.key" in (PROJECT_ROOT / ".gitignore").read_text(encoding="utf-8")
        await vault.list_credentials()  # open/read/close smoke
        ok = key_len == 32 and gitignored
        results.append((
            "vault master key + open/close", ok,
            f"key={key_len}B gitignored={gitignored} db={settings.vault_db_file}",
        ))
    except Exception as exc:
        results.append(("vault master key + open/close", False, str(exc)))

    try:
        from backend.budgets.envelopes import BudgetEnvelope, BudgetManager

        with tempfile.TemporaryDirectory() as tmp:
            mgr = BudgetManager(Path(tmp) / "budgets.db", cfg=settings)
            await mgr.upsert_envelope(BudgetEnvelope("session", "gate-smoke", max_cost_usd=1.0))
            res = await mgr.check_and_reserve({"session_id": "gate-smoke"}, 100, 0.2)
            await mgr.reconcile(res.reservation_id, 90, 0.15)
            status = await mgr.get_status("session", "gate-smoke")
            res2 = await mgr.check_and_reserve({"session_id": "gate-smoke"}, 100, 0.2)
            await mgr.release(res2.reservation_id)
            status2 = await mgr.get_status("session", "gate-smoke")
            ok = (
                not res.exceeded
                and status["used"]["cost_usd"] == 0.15
                and status["pending"]["cost_usd"] == 0.0
                and status2["pending"]["cost_usd"] == 0.0
            )
            results.append(("budgets reserve/reconcile/release smoke", ok, "temp envelope $1.00"))
    except Exception as exc:
        results.append(("budgets reserve/reconcile/release smoke", False, str(exc)))

    try:
        from backend.evidence.blast_radius import BlastRadiusTracker
        from backend.evidence.ledger import EvidenceLedger
        from backend.evidence.packs import generate_pack
        from backend.governance.thresholds import Budgets
        from backend.sessions import SessionRecord

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            key = SigningKey.load_or_create(tmp_path / "key")
            ledger = EvidenceLedger(tmp_path / "ledger", key, settings.runtime_class)
            await ledger.append("gate-smoke", "session_created", {"mode": "direct"})
            await ledger.append("gate-smoke", "session_completed", {"clean": True, "error": None})
            await ledger.append(
                "gate-smoke", "termination_verification", {"verified": True, "detail": "smoke"}
            )
            record = SessionRecord(
                id="gate-smoke", mode="direct", role="operator",
                budgets=Budgets.from_settings(settings), status="COMPLETED", clean=True,
                runtime_class=settings.runtime_class,
                blast_radius=BlastRadiusTracker.from_session("gate-smoke", settings, "direct"),
            )
            zip_path = generate_pack("gate-smoke", tmp_path / "out", ledger=ledger, record=record)
            import zipfile

            with zipfile.ZipFile(zip_path) as zf:
                names = sorted(zf.namelist())
                (tmp_path / "ledger.jsonl").write_bytes(zf.read("ledger.jsonl"))
            cli = subprocess.run(
                [
                    sys.executable,
                    str(PROJECT_ROOT / "backend" / "scripts" / "verify_ledger.py"),
                    str(tmp_path / "ledger.jsonl"), "--pubkey", key.verify_key_hex,
                ],
                cwd=str(PROJECT_ROOT), capture_output=True, text=True, timeout=60,
            )
            ok = len(names) == 6 and cli.returncode == 0 and "VALID" in cli.stdout
            results.append((
                "evidence pack smoke + verify CLI", ok,
                f"files={len(names)} cli_exit={cli.returncode}",
            ))
    except Exception as exc:
        results.append(("evidence pack smoke + verify CLI", False, str(exc)))

    try:
        from backend.main import create_app

        # OpenAPI paths are version-stable; newer FastAPI wraps included
        # routers (_IncludedRouter) which have no .path attribute.
        paths = set(create_app().openapi().get("paths", {}))
        required = {
            "/api/credentials", "/api/credentials/{credential_id}",
            "/api/credentials/{credential_id}/health-check",
            "/api/budgets", "/api/budgets/status", "/api/budgets/{scope}/{scope_id}",
            "/api/budgets/{scope}/{scope_id}/usage",
            "/api/usage", "/api/usage/by-credential", "/api/usage/by-session",
            "/api/sessions/{session_id}/evidence/pack",
            "/api/sessions/{session_id}/evidence/blast-radius",
            "/api/sessions/{session_id}/evidence/summary",
            "/api/sessions/{session_id}/evidence/verify",
        }
        missing = required - paths
        results.append((
            "P12-P14 API routes registered", not missing,
            "all present" if not missing else f"missing: {sorted(missing)}",
        ))
    except Exception as exc:
        results.append(("P12-P14 API routes registered", False, str(exc)))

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
    parser.add_argument("--prod", action="store_true", help="production mode (default): full readiness is fatal")
    args = parser.parse_args()
    if args.dev and args.prod:
        parser.error("--dev and --prod are mutually exclusive")

    rows: list[tuple[str, str, str]] = []
    failed = False
    for name, ok, detail in static_checks():
        status = "PASS" if ok else "FAIL"
        failed = failed or not ok
        rows.append((status, name, detail))

    for name, ok, detail in asyncio.run(p15_checks()):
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
