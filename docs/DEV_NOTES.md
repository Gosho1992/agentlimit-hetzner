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

## Real-Docker verification — 2026-12-15 (Docker Desktop installed by user)

**Waivers 1–3 CLOSED.** Docker Desktop 29.10.1 (per-user install at
`%LOCALAPPDATA%\Programs\DockerDesktop`; the CLI and `docker-credential-desktop`
are NOT on PATH in shells spawned before the install — extend PATH with
`...\DockerDesktop\resources\bin` for image pulls; the Python SDK reaches the
engine via the default npipe without PATH changes).

Results:
- `pytest backend/tests/integration -q` → **6 passed** (useful_work direct +
  agent-scripted, runaway ladder in ledger, pause/resume docker freeze, kill
  independent verification, memory pressure).
- Live HTTP demo `demo_runaway.py --token …` → **DEMO PASS**: full ladder
  ALERT→RECOMMEND→THROTTLE→PAUSE→KILL, verified=true,
  runtime_class=hardened_docker_shared_kernel, evidence_ok=true.
- Live demo ledger offline-verified: 13 records, chain intact, signatures verified.
- `/ready`: all checks pass except `llm_health` (no local provider running —
  honest fail-closed; direct-mode demos need no LLM).
- Full suite: 91 unit + 6 integration passed.

Bugs found by real-Docker verification and fixed (all covered by tests):
1. tmpfs `/workspace` mount point absent from the base image → Docker created it
   root-owned 0755, nobody could not write. Fix: explicit `mode=1777` on both
   tmpfs mounts.
2. Containment probe flagged the official python image's `GPG_KEY` (public
   release-signing fingerprint) as a secret. Fix: credential-shaped name filter.
3. Wall-clock budget was consumed by the containment probe. Fix: workload clocks
   start after attestation passes (SPEC §3).
4. Docker Desktop one-shot stats take 1–2 s under load → governor skipped ladder
   rungs. Fix: per-container streaming stats reader + cached snapshot
   (non-blocking samples) AND catch-up ladder applying skipped rungs in order.
5. Race: governor KILL SIGKILLs exec (exit 137); `_run_direct` finished FAILED
   before the governor recorded session_killed → terminal-ledger conflict
   crashed the governor. Fix: `kill_in_progress` ownership flag +
   `terminal_recorded` guards + finish() stops governor before cleanup and sets
   status only after evidenced cleanup.
6. `exec_start` on a paused container → 409 → session FAILED. Fix: pause-aware
   exec waits for resume within its timeout (pause is governance, not failure).
7. Throttle verification read stale attrs after `container.update`. Fix: reload.
8. `docker remove` 409 "removal already in progress" during concurrent kills.
   Fix: tolerated; independent verification confirms termination.

## Live fail-closed proof — 2026-12-15 (real Docker + full HTTP stack)

`python backend/scripts/demo_fail_closed.py` → **FAIL-CLOSED PROOF PASS (3/3)**.
Forced failures use process-scoped env overrides only; `.env` is never modified
and no real API key is used or printed.

| Case | Forced failure | Session provider requests | Outcome |
|---|---|---|---|
| auth_401_no_retry | local stub HTTP 401 | 1 (no retry) | INFERENCE_FAILED, clean=False |
| retry_exhaustion_429 | local stub HTTP 429 | 3 (1 + LLM_MAX_RETRIES=2) | INFERENCE_FAILED, clean=False |
| live_auth_invalid_key | invalid key vs real api.openai.com | 1 (no retry) | INFERENCE_FAILED, clean=False |

Every case: real hardened Docker session (`runtime_class=hardened_docker_shared_kernel`),
terminal ledger event `session_inference_failed` with `clean=False`, independent
termination verification `verified=True`, offline `verify_ledger.py` exit 0, and
no `session_completed` event. The backend's startup health-check request is
excluded from session request counts (harness resets the stub counter after
`/health`). First run exposed a harness accounting bug (health check counted as
a session request), not a product defect; fixed in the script, re-run green.

Test-isolation fix (same day): developer-set `LLM_PROVIDER` / `LLM_MODEL`
process env vars leaked into `test_adapter.py` (pydantic reads process env even
with `_env_file=None`), failing 3 cost/provider assertions. Product unaffected
(live proof green). `make_settings` now pins all LLM fields; env vars left
untouched (user-owned). Full suite re-run: **97 passed**.

retry_loop demo: still blocked — `.env` sets `LLM_PROVIDER=ollama` but ollama is
NOT installed on this machine (no binary on PATH or in common install dirs;
localhost:11434 refuses connections). Awaiting user decision: install ollama +
pull llama3.2, or configure a keyed provider in `.env` (user fills secrets).

## P11 — loop & no-progress detection (2026-12-15)

Extended the governance engine (no rewrite). New: `governance/actions.py`,
`governance/loop_detector.py`, `session_states.py`, `session_events.py`
(event routing split out of `sessions.py` to honor the 400-line rule),
`tests/unit/test_loop_detector.py`, `tests/integration/test_loop_governance.py`.
Config SSOT gained `loop_*` knobs; frontend TERMINAL lists + CSS recognize the
new end-states.

Results: unit gate **11 passed**; real-Docker integration gate **4 passed**
(fake provider, no LLM needed); full suite **112 passed**; `tsc --noEmit` +
`vite build` green.

Design notes / deviations:
- `BUDGET_EXCEEDED` replaces `KILLED` for the orchestrator spend-cap path; the
  existing spend-cap unit test was updated to the new canonical end-state
  (behavior unchanged: kill before call, verified termination).
- `KILL_VERIFIED` is not a new literal state: `KILLED` + `termination_verification`
  already provides verified-termination semantics; renaming would break the
  API/frontend contract. `AGENT_STUCK` is distinct, as required.
- Fingerprints are SHA-256 over canonical JSON; raw args/results never enter
  records, detections, or the ledger (unit-asserted).
- Two test-harness bugs found and fixed during the gate (product unaffected):
  confidence float rounding (0.7+0.1), and the medium-confidence test's
  two-code alternation accidentally forming a ping-pong cycle (now a 3-code
  cycle). PAUSE interventions are ledger event type `pause`, not `intervention`
  (SPEC §7) — test helper reads both.

Ollama installer download (user-approved, for retry_loop): first attempt failed
at ~95% (curl exit 18, partial file 1,929,379,840 of 2,044,830,112 bytes);
resumed with `curl -C -`, completed, size verified byte-exact, silent install
OK; llama3.2 pulled (2.0 GB, sha256 verified by ollama).

## retry_loop live proof — 2026-12-15 (real ollama/llama3.2 + hardened Docker)

`python backend/scripts/demo_retry_loop.py` → **RETRY_LOOP DEMO PASS**.
Session fc396961d18d4f55: status KILLED, verified termination, 2 successful
inference calls, ladder ALERT→RECOMMEND→THROTTLE→PAUSE in the ledger, then
KILL on pause-grace expiry; evidence chain verified (17 records).
`/ready` now fully green: `ready:true`, `llm_health: ollama/llama3.2 ok`.

Honest observations:
- Attempt 1 ended COMPLETED (clean): llama3.2 chose to finish despite the
  looping task. RETRY_TASK was strengthened to an explicit stress test that
  forbids the finish action (scenario intent unchanged: loop until governed).
- The ladder fired on the **CPU** dimension (prime-sieve exec; ratio 0.954 at
  kill), not tokens — local CPU-only inference is slow, so only 2 calls fit
  before the 30 s CPU budget drove the ladder. ollama is $0, so dollars never
  moves. The demo accepts KILLED or BUDGET_EXCEEDED (the spend-cap safeguard
  reserves ahead, so it fires before tokens reach 100%).
- Demo driver reads ACCESS_TOKEN from .env in-process when --token is omitted;
  the secret never appears on the command line or in output.

Remaining waivers (unchanged, by design):
- AppArmor enforcement: Linux-only; profile shipped, loaded by install_hetzner.sh.
- Cgroup v2 write enforcement: exercised on Linux hosts; Docker Desktop dev uses
  the Docker API path (cgroup code unit-verified against cgroup-format files).
- Python 3.13 local vs 3.11 target (code is 3.11-compatible; installer uses 3.11).
- `package-lock.json` > 400 lines (machine-generated).
- `llm_health` WARN until a provider is configured/running (fail-closed by design).
  **CLOSED 2026-12-15**: ollama installed locally, llama3.2 pulled, /ready all green.

## P12 — BYOK vault + usage metering (2026-12-16)

New: `credentials/vault.py`, `inference/usage.py`, `inference/gateway.py`,
`api/credentials.py`, `tests/unit/test_vault.py`, `tests/unit/test_usage.py`,
`tests/integration/test_byok_flow.py`. Config SSOT gained `master_key_path`,
`vault_db_path`, `usage_db_path`; `Usage` gained cached/reasoning token fields
(defaults 0, backward-compatible); sessions accept `credential_id` (agent mode
only, validated at create). SPEC §12 addendum.

Results: unit gate **18 passed**; real-Docker BYOK gate **2 passed**; full suite
**132 passed, 0 skips**. Frontend untouched (no rebuild needed).

Environment / deviations:
- New dependency: `cryptography` (AES-256-GCM; PyNaCl does not provide AES-GCM).
  Installed 46.0.7; requirements pinned `>=42,<47`.
- Docker Desktop was NOT running at P12 start (engine npipe absent; first
  integration run produced 2 explicit skips with the standard reason). Started
  the user-installed Docker Desktop (`%LOCALAPPDATA%\Programs\DockerDesktop`),
  engine 29.10.1 reachable, re-ran: 2 passed. No waiver needed.
- Master key file permissions: POSIX hosts get 0600; on Windows this is
  best-effort only (user-profile ACLs, no chmod equivalent applied). Recorded
  per SPEC §12; the key file is gitignored (`backend/.master.key`).
- Credential/usage routes are operator-only (guests cannot store or read keys
  or spend data). Health-check messages are scrubbed of the full key even when
  a provider echoes it back in an error body (unit-tested with a mock transport).
- Billed/failed gateway calls record a usage row with request_count=1 and zero
  tokens/cost when the provider returned no usage block — attempts are never
  invisible in the meter.
- Test settings pin all LLM fields (machine-level LLM_* env vars still override
  .env via pydantic; user env untouched).

## P13 — atomic budget reservations + envelopes (2026-12-16)

New: `budgets/envelopes.py` (models + transactional core), `budgets/reporting.py`
(read-side mixin: status/forecast/history — split to honor the 400-line rule),
`api/budgets.py`, `tests/unit/test_budgets.py`,
`tests/integration/test_budget_enforcement.py`. Gateway reserves before any
provider call and reconciles/releases; governor tick enforces wall_clock/
agent_steps envelopes (checked before the loop hard-stop so BUDGET_EXCEEDED
wins over AGENT_STUCK); `SessionRecord.agent_steps` counts orchestrator steps.
SPEC §13 addendum.

Results: unit gate **11 passed** (incl. asyncio.gather of 10 × $0.15 against a
$1.00 envelope → exactly 6 succeed, 4 exceeded, used+pending ≤ 1.00);
real-Docker enforcement gate **3 passed**; full suite **146 passed, 0 skips**.

Design notes / deviations:
- Atomicity: one `BEGIN IMMEDIATE` SQLite transaction per check_and_reserve
  (isolation_level=None, busy_timeout 10 s) reads used + unexpired pending and
  inserts rows for ALL applicable envelopes together; concurrent writers
  serialize, so joint over-reservation is impossible. Reservation TTL 120 s
  (SSOT), expired rows purged lazily inside the next transaction.
- One reservation id spans all applicable envelope rows (PK id+envelope_id);
  reconcile/release act on the whole group. usage_history rows provide the
  /usage endpoint's history.
- Overage (actual > estimate) is evidenced as ledger event `budget_overage`
  (severity warn); it does not retroactively kill — the next reservation sees
  the committed usage and refuses.
- User scope is keyed by session role (operator/guest): single-operator
  deployment, no user accounts exist.
- Test-harness fix (product unaffected): `test_memory_pressure_reaches_kill`
  asserted kill-time memory ratio ≥ 1.0, but SPEC §3's pause-grace path can
  legitimately kill at ≥ 0.95: PAUSE freezes allocation below 100% and the 10 s
  grace escalates to KILL. Observed live (ledger reason "pause grace expired
  without operator resume", ratio 0.9503). The test now accepts both
  spec-compliant paths (ladder kill ≥ 1.0, or pause-grace kill ≥ ladder_pause);
  verified-termination assertion unchanged. Re-ran green twice.
- Integration determinism: session envelopes can only be created after the sid
  exists, so the fake provider gates its FIRST response until the envelope is
  installed; assertions tolerate the first call predating the envelope. The
  loop-vs-budget test paces responses 0.6 s so the no_progress stall (0.5 s)
  fires on action 2/3 before the envelope refuses the next reservation.

## P14 — evidence packs + blast radius (2026-12-16)

New: `evidence/blast_radius.py`, `evidence/packs.py`,
`tests/unit/test_blast_radius.py`, `tests/unit/test_packs.py`,
`tests/integration/test_evidence_packs.py`. Evidence API gained operator-only
pack/blast-radius/summary/verify routes; `verify_ledger.py` CLI additionally
prints `VALID: COMPLETE - all N records checked` on success (exit codes and the
existing summary line unchanged; no consumer asserted the old wording).
SPEC §14 addendum.

Results: unit gate **15 passed**; real-Docker pack gate **1 passed**; full
suite **162 passed, 0 skips**. Docker Desktop already running from P13.

Design notes / deviations:
- Honesty rule implemented literally: file telemetry is static inspection of
  executed code (sandbox path literals) + the exec workdir, labeled in the
  report/summary as NOT a full filesystem audit; unobserved behavior is never
  claimed as absent. Governor errors feed `evidence_gaps`; gaps do not flip
  containment_verified (only violations do), and packs still generate.
- Tracker is created at session start from runtime config; failed containment
  probe checks become violations (network_isolation failure also records a
  network attempt). Orchestrator feeds tools/paths/credentials; direct mode
  feeds its single exec.
- Pack ledger.jsonl is a byte-exact copy of the live ledger file; the
  integration test asserts byte equality and runs the real CLI subprocess on
  the extracted copy (exit 0 + VALID + COMPLETE).
- Secret scan in the integration test covers ACCESS_TOKEN, the Ed25519 signing
  seed (hex), and LLM_API_KEY when set — all absent from pack bytes. The pack
  intentionally contains only the PUBLIC verify key.
- Sessions are in-memory; packs are generated on demand from the live manager.
  A session without a tracker yields an honest fallback report (gap recorded,
  containment_verified False) rather than a false claim.

## P15 — integration sweep + day-1 gate + v4.1-backend freeze (2026-12-16)

New: `scripts/demo_common.py` (ScriptedProvider stub + shared helpers),
`scripts/demo_loop.py`, `scripts/demo_byok.py`, `scripts/demo_budget.py`;
`day1_gate.py` gained five P12–P14 subsystem checks (loop config/tool classes,
vault master key + open/close, budgets reserve/reconcile/release smoke, evidence
pack smoke + verify CLI, API route registration). Existing checks unchanged.
No new product surface. SPEC index updated to §14 / P1–P15.

Results (all live on this machine, real Docker Desktop 29.10.1):
- `demo_loop.py` → LOOP DEMO PASS (loop_detected ×3, RECOMMEND + THROTTLE,
  operator KILL verified; fake provider, no Ollama).
- `demo_byok.py` → BYOK DEMO PASS (mid-run sandbox env attested key-free,
  usage 240 in / 80 out / $0.000084, masked-only responses, COMPLETED clean).
- `demo_budget.py` → BUDGET DEMO PASS (BUDGET_EXCEEDED, session envelope named
  in ledger, spend $0.045 ≤ $0.10 cap, verified termination).
- `demo_retry_loop.py` (real ollama/llama3.2, unchanged) → RETRY_LOOP DEMO PASS
  (KILLED, verified, 2 ok calls, ALERT→RECOMMEND→THROTTLE ladder, 17 records).
- `demo_runaway.py` logic (unchanged; invoked in-process so ACCESS_TOKEN never
  touches argv) → DEMO PASS (full ALERT→RECOMMEND→THROTTLE→PAUSE→KILL, verified).
- `pytest backend/tests -q` → 162 passed, 0 skips. `npm run build` → tsc + vite
  green. `day1_gate.py --dev` → GATE PASS (17 checks, 0 warnings).

Notes:
- ollama serve was down at sweep start; started it (llama3.2 present) for
  retry_loop and llm_health. Left running; /ready fully green.
- Demo stub bug found and fixed during the sweep (harness, not product): the
  backend startup health probe consumed the stub's first scripted response;
  ScriptedProvider now distinguishes health probes (max_tokens=1) from session
  calls, and gates only the first session response.
- Waivers list unchanged: AppArmor/cgroup enforcement Linux-only, Python 3.13
  local vs 3.11 target, npm lockfile length. llm_health remains CLOSED.

## P16 pre-flight — Hetzner deploy preparation (2026-12-16, local only)

Target: root@178.104.48.216 (operator-provided). Inference choice: provider
key — operator fills LLM_* on the box personally; no keys in chat/argv/logs.
Remote install NOT started: STEP 0 confirmations (fresh 24.04 + SSH key auth +
snapshot) still pending from the operator.

- **Python decision: system 3.12 on Ubuntu 24.04** (was deadsnakes 3.11).
  Code is 3.11+ compatible and verified locally on 3.13; all dependencies ship
  3.12 wheels. Sandbox guest image stays python:3.11-alpine (independent).
- Installer v4.1 gaps closed: cryptography via requirements; secrets
  (ACCESS_TOKEN, ed25519 seed, vault master key) generated into /etc/agentlimit
  (dir 750 root:agentlimit, files 600 agentlimit) with ONLY paths + sha256
  fingerprints printed; .env template gained SIGNING_KEY_PATH/MASTER_KEY_PATH/
  VAULT_DB_PATH/USAGE_DB_PATH/BUDGETS_DB_PATH/BUDGET_RESERVATION_TTL_SECONDS/
  LOOP_*; data/{vault,usage,budgets} created; AppArmor profile copied to
  /etc/apparmor.d + apparmor_parser -r + aa-enforce; seccomp shipped via deploy/
  copy; systemd EnvironmentFile moved to /etc/agentlimit/.env (symlinked into
  the app dir for in-process readers); day1_gate gained explicit --prod.
- New helper `scripts/server_probe.py` (session/pack subcommands) keeps
  acceptance commands simple and the token in-process (no argv secrets).
- docs/DEPLOY_HETZNER.md: ordered explicit commands + gates, rollback
  (snapshot / idempotent re-run / data+etc backup), acceptance checklist.
- Deviation: repo transport is **tar-over-ssh** (Windows cmd has no rsync);
  same exclusions as the rsync plan (.env, .master.key, *.db, data/, .git,
  .venv, node_modules, pytest caches, .qwen). frontend/dist IS shipped.
- Verification: Git-bash `bash -n` OK; day1_gate --dev GATE PASS (17 checks,
  1 WARN llm_health cold-model timeout — dev warning by design); full suite
  162 passed, 0 skips.

## P16 execution — 22.04 adaptation (2026-12-16)

First installer run on the VPS aborted at apt (exit 100): the box is **Ubuntu
22.04**, not the assumed fresh 24.04, with Docker already installed from the
docker.com repo (`containerd.io : Conflicts: containerd` when requesting
docker.io) and two unrelated nginx sites (anchorcv, opening-act). Box left
untouched by the failed run (atomic apt failure; only the upload existed).
Operator chose "Adapt installer to 22.04":
- OS guard accepts 22.04/24.04.
- Docker: keep an existing healthy daemon; else docker-ce when the docker.com
  repo is present; else docker.io.
- Python: python3.12 if present (noble), else python3.11 if present, else
  deadsnakes PPA + python3.11 (jammy). Supersedes the "system 3.12" pre-flight
  decision for this box (3.11 via deadsnakes).
- Other nginx sites preserved (installer only adds agentlimit + removes the
  stock `default` site if present).
- STEP 1 clean completed before this: old /root/agentlimit (204M),
  /var/lib/agentlimit (8.5M), /root/agentlimit-code.tar.gz archived to laptop
  archive/hetzner-old/ (verified: 4392/70/181 entries) then deleted; journals
  vacuumed (3.6G freed); disk 24G→28G available; inventory empty.
- Upload manifest gate: 113/113 files (111 tracked minus .qwen/settings.json
  intentionally excluded, plus 3 frontend/dist files); no .env/.master.key/
  *.db on server.

## Notes

- `bash` is not guaranteed on Windows. P10's `bash -n deploy/install_hetzner.sh`
  will use Git-for-Windows bash (`C:\Program Files\Git\bin\bash.exe`) if present;
  otherwise the check is recorded here with the alternative used.
- AppArmor enforcement applies only on Linux hosts (F2). On Docker Desktop the
  profile is shipped and loaded by the install script on Hetzner; dev containers
  run with seccomp + no-new-privileges + cap_drop=ALL. Recorded per phase.
- seccomp profile is passed to the daemon **inline as JSON** (not as a host path)
  so it works identically on Docker Desktop (daemon inside WSL2 VM) and Linux.
