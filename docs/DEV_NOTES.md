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

## Notes

- `bash` is not guaranteed on Windows. P10's `bash -n deploy/install_hetzner.sh`
  will use Git-for-Windows bash (`C:\Program Files\Git\bin\bash.exe`) if present;
  otherwise the check is recorded here with the alternative used.
- AppArmor enforcement applies only on Linux hosts (F2). On Docker Desktop the
  profile is shipped and loaded by the install script on Hetzner; dev containers
  run with seccomp + no-new-privileges + cap_drop=ALL. Recorded per phase.
- seccomp profile is passed to the daemon **inline as JSON** (not as a host path)
  so it works identically on Docker Desktop (daemon inside WSL2 VM) and Linux.
