# AgentLimit — Dev Notes (Windows dev machine)

Environment facts and every deviation/skip, recorded per the execution protocol.
Silent skipping is forbidden; each entry states what ran instead.

## Environment (observed 2026-12-15)

- OS: Windows (win32), shell cmd.exe.
- Python: **3.13.15** is the only installed interpreter (`py -0p` shows only 3.13).
  Spec targets Python 3.11. Decision: all backend code is written to be
  3.11-compatible (no 3.12+ syntax); local verification runs on 3.13. The Hetzner
  install script provisions Python 3.11 explicitly. No waiver needed for behavior;
  version difference recorded here.
- Node v24.22.0, npm 11.19.1 — used for the Vite/React frontend.
- git 2.54.0.windows.1; repo initialized, first commit at P1.
- **Docker Desktop: NOT installed at session start** (no docker.exe, no
  `\\.\pipe\docker_engine`, WSL not configured). User chose to install/start
  Docker Desktop themselves. Plan: build all phases; unit suites run fully on
  Windows; real-Docker integration tests execute as soon as the engine is
  reachable. Until then they run as explicitly marked skips (reason:
  `docker daemon unavailable`) and are listed in the final waiver table.
  Re-probe at every phase boundary.

## Deviations / skips log

| When | Item | What ran instead | Reason |
|---|---|---|---|
| STEP 0 | Docker probe | `docker version` / pipe probe | Docker Desktop absent; user installing it. |
| P3 | AppArmor enforcement | Profile shipped + unit-checked; runtime applies it only when loaded on a Linux host | AppArmor is a Linux kernel feature; Docker Desktop dev cannot load it. Hetzner install script loads it (P10). |
| P3 | seccomp profile design | Custom **denylist** profile (default ALLOW + explicit ERRNO denies for mount/ns/ptrace/bpf/io_uring/module/kexec/keyring/clock/handle/legacy families + clone-ns-flag and AF_NETLINK/AF_PACKET arg rules) | An allowlist reproduced from memory risks breaking the guest Python; the denylist is unit-verified and layered on cap_drop=ALL + no-new-privileges + nobody + network=none. Honest limitation recorded in README (P10). |
| P3 | pytest Windows temp cleanup | `--basetemp=.pytest_tmp` in pytest.ini | pytest's numbered-dir atexit cleanup raises a harmless WinError 5 on this user profile; pinning basetemp removes it. |
| P6 | /ready smoke | curl returned `ready:false` with docker_daemon + llm_health failing, all other checks passing | Honest fail-closed readiness: Docker Desktop not yet installed; no local LLM running. Endpoint behavior verified; full green /ready re-checked once Docker + a provider exist. |
| P7 | `pytest backend/tests/integration -q -k useful_work` | Marked-skip variant ran: 2 skipped with explicit reason "Docker daemon unavailable…" (`-rs` output captured); full unit suite 87 passed instead | Docker Desktop not yet installed (user installing). Real-Docker useful_work e2e re-runs as soon as the engine is reachable; tracked as an open waiver. |
| P8 | `pytest backend/tests/integration -q -k "runaway or pause"` | Marked-skip variant ran: 4 skipped with explicit reason; instead `demo_runaway.py --fake` PASS (ALERT→RECOMMEND→THROTTLE→PAUSE→KILL, verified=True, runtime_class=simulated) and its ledger offline-verified (12 records, signatures OK); 88 unit tests pass | Same Docker absence. Real-Docker ladder/pause/kill/memory tests re-run when the engine is reachable; tracked as an open waiver. |
| P10 | `bash -n deploy/install_hetzner.sh` | Ran via Git-for-Windows bash (`C:\Program Files\Git\bin\bash.exe -n`) → BASH_SYNTAX_OK | No system bash on Windows; Git bash provides a real bash syntax check. |
| P10 | `day1_gate.py --dev` | GATE PASS, 12 checks, 3 WARN (docker_daemon, docker_desktop, llm_health) | Dev mode treats Docker/LLM availability as warnings by design; all artifact/config/security checks fatal and passing. |
| FINAL | 400-line rule | All authored files ≤ 400 lines (72 scanned); only `frontend/package-lock.json` (1786) exceeds | npm-generated lockfile; cannot be meaningfully split. Exempt by nature (machine-generated, not authored code). |

## Notes

- `bash` is not guaranteed on Windows. P10's `bash -n deploy/install_hetzner.sh`
  will use Git-for-Windows bash (`C:\Program Files\Git\bin\bash.exe`) if present;
  otherwise the check is recorded here with the alternative used.
- AppArmor enforcement applies only on Linux hosts (F2). On Docker Desktop the
  profile is shipped and loaded by the install script on Hetzner; dev containers
  run with seccomp + no-new-privileges + cap_drop=ALL. Recorded per phase.
- seccomp profile is passed to the daemon **inline as JSON** (not as a host path)
  so it works identically on Docker Desktop (daemon inside WSL2 VM) and Linux.
