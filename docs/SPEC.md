# AgentLimit — SPEC (Constitution)

Rebuilt from scratch. Target deployment: **Hetzner Cloud Ubuntu 24.04, Docker as the
PRIMARY sandbox runtime** (no KVM, no microsandbox). Local dev: **Windows + Docker
Desktop** — everything must run and be testable there too.

This document is the single authority for architecture, contracts, and acceptance.
All phases (P1–P15) conform to it. `docs/PARITY.md` tracks the legacy feature checklist.

Index: §1–§10 core architecture/contracts/DoD (P1–P10) · §11 loop & no-progress
detection (P11) · §12 BYOK vault + usage metering (P12) · §13 atomic budget
reservations + envelopes (P13) · §14 evidence packs + blast radius (P14).
P15 added no new product surface (integration sweep + day-1 gate + release tag).

---

## 1. Architecture diagram

```
                        ┌────────────────────────────────────────────────────────┐
                        │                 FastAPI backend (uvicorn)              │
                        │                                                        │
  Browser ──HTTPS──►    │  api/auth.py      access token → HttpOnly cookie       │
  (React 18 + Vite      │  api/sessions.py  create/list/get/pause/resume/kill    │
   dashboard, SSE)      │  api/health.py    /health /ready /api/defaults         │
                        │  api/evidence.py  export + tamper-demo                 │
                        │        │                                               │
                        │        ▼                                               │
                        │  SessionManager + GlobalCaps (concurrent/hour/day)     │
                        │        │                                               │
                        │        ▼                                               │
                        │  Orchestrator ──── pre-call reservation ────┐          │
                        │   (agent loop | direct code-exec mode)      │          │
                        │        │                 │                  ▼          │
                        │        │                 │        inference/adapter.py │
                        │        │                 │        openai|qwen|anthropic│
                        │        │                 │        ollama|openrouter    │
                        │        │                 │        + pricing registry   │
                        │        ▼                 ▼                             │
                        │  runtime/hetzner_docker.py  ◄── StatsProvider          │
                        │   HardenedDockerRuntime        ├ CgroupV2 (Linux prod) │
                        │        │                       └ DockerStats (dev)     │
                        │        ▼                                               │
                        │  governance/engine.py (500 ms sample loop)             │
                        │   ladder: ALERT→RECOMMEND→THROTTLE→PAUSE→KILL          │
                        │   watchdog: 15 s heartbeat stall → KILL                │
                        │   5 consecutive governor errors → KILL                 │
                        │        │                                               │
                        │        ▼                                               │
                        │  evidence/ledger.py  SHA-256 hash chain + Ed25519      │
                        │   terminal-event protection, runtime_class field       │
                        └────────┼───────────────────────────────────────────────┘
                                 ▼  Docker API (never docker.sock inside a sandbox)
                        ┌────────────────────────────────────────┐
                        │ Hardened container per session         │
                        │ network=none, read-only rootfs,        │
                        │ tmpfs /tmp + /workspace (sized,        │
                        │ noexec,nosuid,nodev), cap_drop=ALL,    │
                        │ no-new-privileges, seccomp, AppArmor   │
                        │ (Linux), user=nobody, env={},          │
                        │ mem/cpu/pids limits, no bind mounts    │
                        └────────────────────────────────────────┘
```

## 2. Component list

| Component | Path | Responsibility |
|---|---|---|
| Config (SSOT) | `backend/config.py` | All defaults: budgets, ladder, caps, image, limits. API + frontend read from here (F5). |
| Inference adapter | `backend/inference/adapter.py` | Provider-agnostic LLM calls, health check, fail-closed errors (F1). |
| Pricing registry | `backend/inference/pricing.py` | Generic $/Mtok registry + env overrides; cost accounting. |
| Runtime | `backend/runtime/hetzner_docker.py` | Hardened Docker container lifecycle (F2). |
| Stats providers | `backend/runtime/stats.py` | `StatsProvider` interface; `CgroupV2StatsProvider` (Linux), `DockerStatsProvider` (Windows/macOS dev) (F3). |
| Simulated runtime | `backend/runtime/fake.py` | Unit-test/no-Docker simulation. Never used in prod; labeled `simulated` in evidence. |
| Governance | `backend/governance/{thresholds,interventions,engine}.py` | Ladder, enforcement, requested/applied/verified records (F8). |
| Watchdog | `backend/governance/watchdog.py` | Heartbeat stall → kill (F8). |
| Evidence | `backend/evidence/{ledger,verifier}.py` | Hash chain + Ed25519, terminal protection, offline verify. |
| Containment | `backend/containment.py` | In-container probe: network, secrets, host paths, permissions, identity. |
| Orchestrator | `backend/orchestrator.py` | Agent loop + direct mode, reservations, retries, spend caps. |
| Session manager | `backend/sessions.py` | Lifecycle state machine, SSE fan-out, global caps, guest mode. |
| API | `backend/api/{auth,sessions,health,evidence}.py`, `backend/main.py` | HTTP surface, SSE, cookie auth, rate limiting. |
| Scripts | `backend/scripts/{verify_ledger,demo_runaway,day1_gate}.py` | Offline verifier, deterministic demo, deployment gate. |
| Frontend | `frontend/` | React 18 + TS + Vite dashboard (no heavy UI libs). |
| Deploy | `deploy/` | systemd unit, nginx conf, idempotent install script, seccomp JSON, AppArmor profile. |

## 3. Intervention ladder + thresholds

Utilization is sampled **every 500 ms** (`GOVERNOR_SAMPLE_MS`). For each dimension
`d ∈ {cpu, memory, tokens, wall_clock, dollars}`:

```
ratio(d) = used(d) / budget(d)          # budgets from config.py (SSOT)
ratio    = max(ratio(d) for all d)
```

| Level | Threshold | Action |
|---|---|---|
| ALERT | ≥ 0.70 | Record evidence + SSE warning. No enforcement. |
| RECOMMEND | ≥ 0.80 | Record recommendation to finish/compact. No enforcement. |
| THROTTLE | ≥ 0.85 | Rewrite `cpu.max` (Linux cgroup v2) or `docker update --cpu-quota` (dev) to `THROTTLE_CPU_FRACTION` (0.25) of base quota. |
| PAUSE | ≥ 0.95 | Freeze: `cgroup.freeze=1` (Linux) or `docker pause` (dev). |
| KILL | ≥ 1.00 | Terminate + independent verification. |

Rules:
- Levels are **monotonic** within a session: the governor never downgrades. A user
  resume after PAUSE clears the pause but the ladder high-water mark stays; if the
  ratio is still ≥ threshold the next sample re-applies.
- **Catch-up:** if sampling jitter (e.g. slow dev stats) jumps the ratio past
  several rungs, every intermediate level is applied and recorded in order before
  the top level — the ledger always shows the full ladder.
- **Pause grace:** a governor-PAUSE not resumed by an operator within
  `PAUSE_GRACE_SECONDS` (10 s) escalates to KILL. This makes runaway termination
  deterministic even though freezing stops CPU accrual.
- **Fail-closed:** 5 consecutive governor errors (`GOVERNOR_ERROR_KILL_STREAK`) →
  KILL. Watchdog: no governor heartbeat for 15 s (`WATCHDOG_STALL_SECONDS`) → KILL.
- Every intervention records **requested / applied / verified** as separate fields
  in one evidence event; verification is an independent re-check, not an echo.
- Defaults (SSOT, `config.py`): cpu 30 s, memory 256 MB, tokens 20 000,
  wall-clock 300 s, dollars $0.50. Per-session overrides allowed at creation;
  they may only **tighten** below global caps, never exceed the configured maxima.
- Budget clocks measure **workload time**: the wall clock starts after the
  containment probe passes (attestation is platform overhead, not agent work).

## 4. Security model (honest — F6)

**Runtime class: `hardened_docker_shared_kernel`.** Containers share the host kernel.
This is **not** microVM equivalence and the UI/evidence must never claim it.
Defense-in-depth layers:

1. `network_mode=none` — no network at all inside the sandbox.
2. Read-only rootfs; writable surface is only tmpfs `/tmp` (16 MB) and `/workspace`
   (64 MB), both `rw,nosuid,nodev,noexec,mode=1777` with explicit sizes (mode=1777
   is required so `nobody` can write mount points the base image does not ship).
3. `cap_drop=ALL`, `no-new-privileges:true`, custom seccomp profile
   (`deploy/seccomp-restrictive.json`, passed inline to the daemon so it works on
   Docker Desktop too), AppArmor profile `agentlimit` on Linux hosts.
4. `user=nobody` (uid 65534), `environment={}` — no API keys or backend env ever
   enter the sandbox. The LLM adapter runs in the backend only.
5. `mem_limit` (+ equal memswap limit), `cpu_quota`, `pids_limit`.
6. No host bind mounts, no `docker.sock` mount, ever.
7. Governance ladder + watchdog + fail-closed kill with independent termination
   verification (container gone, cgroup gone, processes gone).
8. Containment probe attests the above from inside the guest at session start.

**Known limits (stated in README and UI banner):** a shared-kernel container is
only as strong as the host kernel; a kernel 0-day can escape. Seccomp/AppArmor
reduce but do not eliminate that surface. Evidence records `runtime_class` so
exports can never be mistaken for microVM isolation.

Auth: static `ACCESS_TOKEN` (≥ 24 chars) exchanged at `/api/auth/login` for an
HttpOnly, SameSite=Lax cookie. Login rate-limited (5/min/IP). Optional guest mode
(`GUEST_MODE=true`) allows unauthenticated demo sessions under stricter caps.
All session/evidence routes require auth or guest. Secrets never logged.

## 5. Inference contract (F1)

`LLM_PROVIDER ∈ {openai, qwen, anthropic, ollama, openrouter}`; base URL, key,
model from env (`.env.example` documents all). Startup health check (tiny
completion, cached 30 s). Generic pricing registry (`$/Mtok` input/output) with
env overrides; unknown models use a conservative non-zero fallback; ollama is $0.

```python
class LLMAdapter:
    async def health() -> HealthStatus          # ok, provider, model, detail
    async def complete(messages, max_tokens, temperature) -> InferenceResult
    # InferenceResult: text, usage{prompt,completion,total}, cost_usd, model, provider
```

Error taxonomy → session outcome (**fail-closed**):
- 401/403 → `InferenceError(auth)`, no retry → session **INFERENCE_FAILED**.
- 429 / timeout / network / 5xx → retryable, ≤ `LLM_MAX_RETRIES` (2) with backoff;
  exhaustion → session **INFERENCE_FAILED**.
- A session that hits an inference error is **never** closed `clean=True`.
  Terminal state is `INFERENCE_FAILED` with evidence; the container is killed and
  verified. `COMPLETED clean=True` is reserved for sessions that finished their
  task without fatal errors.

Pre-call reservation: before each call the orchestrator reserves
`estimate_cost(max_tokens)` + `max_tokens` against the session budget; if the
reservation would exceed a cap the session is killed via the ladder (spend cap)
before the call. Unused reservation is released after the call; actual usage is
then committed. Retries never double-commit usage.

## 6. Runtime / stats abstraction (F3)

```python
class StatsProvider(Protocol):
    name: str
    async def sample(handle) -> StatsSnapshot   # cpu_seconds, memory_bytes, pids, source

class Runtime(Protocol):
    async def create(spec) -> Handle
    async def exec_code(handle, code, timeout) -> ExecResult
    async def throttle(handle, fraction) -> Applied
    async def pause(handle) / resume(handle)
    async def kill(handle) -> TerminationProof  # independent verification
    async def containment_probe(handle) -> ContainmentReport
```

- **Linux prod:** `CgroupV2StatsProvider` reads `cpu.stat`, `memory.current`,
  `pids.current` from the container's cgroup v2 path; enforcement writes
  `cpu.max`, `cgroup.freeze`, `cgroup.kill`.
- **Windows/macOS dev:** `DockerStatsProvider` uses the Docker Stats API via a
  per-container streaming reader with a cached latest snapshot (one-shot stats on
  Docker Desktop can take 1–2 s; governor samples must never block). While a
  container is paused, stats failures are tolerated (wall/tokens/dollars still
  evaluated) and do not count toward the error streak. Enforcement uses
  `docker update` (throttle), `docker pause/unpause`, `docker kill` + remove.
  Kill verification is mandatory on **every** platform.
- Selection is automatic: Linux + cgroup v2 mounted → cgroup provider; otherwise
  Docker Stats provider. `/ready` reports which is active.
- `FakeRuntime`/`FakeStatsProvider` exist only for unit tests and the no-Docker
  demo variant; evidence from them carries `runtime_class="simulated"`.

## 7. Evidence format

Append-only JSONL, one file per session: `<LEDGER_DIR>/<session_id>.jsonl`.
Each line is a canonical-JSON record:

```json
{
  "seq": 3,
  "session_id": "…",
  "ts": "2026-12-15T12:00:00.000+00:00",
  "event_type": "intervention",
  "payload": { "level": "THROTTLE", "requested": true, "applied": true,
               "verified": true, "ratios": {"cpu": 0.86}, "detail": "…" },
  "runtime_class": "hardened_docker_shared_kernel",
  "prev_hash": "<sha256 hex of previous record, 64×'0' for genesis>",
  "hash": "<sha256 hex>",
  "signature": "<base64 Ed25519 over hash bytes>"
}
```

- `hash = SHA256(prev_hash_bytes || canonical_json_bytes(record without hash/signature))`.
  Canonical JSON = sorted keys, compact separators, UTF-8, no NaN.
- `signature = Ed25519(signing_key, bytes.fromhex(hash))`. Key: 32-byte seed at
  `SIGNING_KEY_PATH`, auto-generated on first start, never leaves the backend.
- **Terminal-event protection:** event types `session_completed`, `session_killed`,
  `session_inference_failed`, `session_failed` are terminal. After a terminal
  event the ledger rejects further appends for that session (except
  `termination_verification`, which must reference the terminal seq). The verifier
  rejects any post-terminal event other than that.
- Event types: `session_created`, `containment_probe`, `inference_call`,
  `inference_reserved`, `intervention`, `state_change`, `governor_error`,
  `exec_result`, `session_completed`, `session_killed`, `session_inference_failed`,
  `session_failed`, `termination_verification`, `pause`, `resume`,
  `loop_detected`, `session_agent_stuck`, `session_budget_exceeded` (P11),
  `budget_exceeded`, `budget_overage` (P13).
- **Offline verifier:** `python backend/scripts/verify_ledger.py <file.jsonl>
  --pubkey <hex>` checks genesis, chain, hashes, signatures, seq monotonicity,
  terminal protection. Exit 0 = intact, 1 = tampered/broken.
- **Tamper demo:** `POST /api/evidence/tamper-demo` copies a real ledger to a
  scratch file, flips a payload byte, re-runs the verifier, returns
  `{tampered: true, detected: true, reason}`. The live ledger is never modified.

## 8. Full API surface

Base: `/api`. Auth: cookie `agentlimit_session` (or guest). Errors are
`{"detail": …}` with proper status codes.

| Method | Path | Auth | Description |
|---|---|---|---|
| GET | `/health` | none | Liveness: `{status:"ok"}`. |
| GET | `/ready` | none | Readiness profile `hetzner_docker` (F4): Docker daemon, cgroup controllers (Linux) or Docker Desktop (dev), seccomp file present, signing key loaded, ledger dir writable, LLM health, ACCESS_TOKEN ≥ 24 chars. `{ready, profile, checks:{…}}`. |
| GET | `/api/defaults` | none | SSOT budgets, ladder thresholds, runtime label, caps (F5). |
| POST | `/api/auth/login` | none | `{token}` → HttpOnly cookie; rate-limited 5/min/IP; 401 on mismatch. |
| POST | `/api/auth/logout` | cookie | Clears cookie. |
| GET | `/api/auth/me` | cookie/guest | `{role: "operator"|"guest", caps}`. |
| POST | `/api/sessions` | cookie/guest | Create: `{mode:"agent"|"direct", task?, code?, budgets?, scenario?}` → session object. Enforces global caps; guest stricter. |
| GET | `/api/sessions` | cookie/guest | List (guest sees only guest sessions). |
| GET | `/api/sessions/{id}` | cookie/guest | Full state: status, usage, ratios, ladder level, interventions, containment. |
| POST | `/api/sessions/{id}/pause` | operator | Manual pause (records evidence). |
| POST | `/api/sessions/{id}/resume` | operator | Resume; clears governor pause grace. |
| POST | `/api/sessions/{id}/kill` | operator | Kill + verified termination. |
| GET | `/api/sessions/{id}/events` | cookie/guest | SSE stream: `state`, `intervention`, `usage`, `exec`, `inference`, `terminated`. |
| GET | `/api/sessions/{id}/evidence` | cookie/guest | Ledger records + `runtime_class` + pubkey. |
| POST | `/api/evidence/tamper-demo` | operator | Tamper a scratch copy; return detection result. |
| GET | `/api/scenarios` | none | Demo scenario catalog (useful_work, runaway, retry_loop, memory_pressure) with mode + LLM requirement. |

Session states: `PENDING, RUNNING, ALERT, RECOMMEND, THROTTLED, PAUSED, KILLED,
COMPLETED, INFERENCE_FAILED, FAILED`. Terminal: `KILLED, COMPLETED,
INFERENCE_FAILED, FAILED`. State machine enforced in `SessionManager`; illegal
transitions → 409.

Global caps (config SSOT): `MAX_CONCURRENT_SESSIONS=4`, `MAX_SESSIONS_PER_HOUR=20`,
`MAX_TOKENS_PER_DAY=200000`. Guest: 1 / 5 / 20000. Exceeding → 429 with detail.

## 9. Phase plan + verification commands

| Phase | Deliverable | Verification |
|---|---|---|
| P1 | Scaffold, `backend/config.py`, `.env.example`, `.gitignore` | `python -c "from backend.config import settings; print(settings.deployment_profile)"` |
| P2 | `inference/adapter.py`, `pricing.py`, health + fail-closed | `pytest backend/tests/unit/test_adapter.py -q` |
| P3 | `runtime/hetzner_docker.py`, seccomp JSON, AppArmor, both StatsProviders | `pytest backend/tests/unit/test_runtime.py -q` |
| P4 | `governance/{thresholds,interventions,engine}.py`, watchdog | `pytest backend/tests/unit/test_governance.py -q` |
| P5 | `evidence/{ledger,verifier}.py`, `scripts/verify_ledger.py` | `pytest backend/tests/unit/test_ledger.py -q` + tamper run showing detection |
| P6 | `api/{auth,sessions,health}.py`, `main.py`, SSE | app import + route list; curl `/health` `/ready` smoke |
| P7 | Orchestrator, containment, useful-work e2e | `pytest backend/tests/integration -q -k useful_work` |
| P8 | Runaway, pause/resume, kill-verification tests, `demo_runaway.py` | `pytest backend/tests/integration -q -k "runaway or pause"`; ledger ALERT..KILL + verified termination |
| P9 | Frontend dashboard, SSE, evidence viewer, demos, banner | `npm run build` |
| P10 | Deploy scripts, systemd, nginx, README, `day1_gate.py` | `bash -n deploy/install_hetzner.sh`; `python backend/scripts/day1_gate.py --dev` |

Rules: after each phase run its verification, fix until green, `git commit -m
"P<n>: …"`, tick `docs/PARITY.md`. No `# Placeholder`/TODO in shipped files.
Files > 400 lines split. Checks that cannot run on Windows run the Docker-based or
explicitly-marked-skip variant, recorded in `docs/DEV_NOTES.md` — silent skipping
forbidden. Same failure blocking twice → stop and ask the user.

## 10. Definition of Done

1. All P1–P10 verification commands green (or explicitly waived in DEV_NOTES with
   reason and a runnable alternative).
2. Every item in `docs/PARITY.md` ticked; all mandatory fixes F1–F8 demonstrably
   implemented and covered by tests.
3. `pytest backend/tests -q` passes: unit suite fully on Windows; real-Docker
   integration suite on Docker Desktop (or marked-skip + waiver if the daemon is
   absent, per user-approved plan).
4. `npm run build` succeeds; dashboard shows live sessions, intervention timeline,
   evidence viewer, demo buttons, and the honest runtime banner.
5. `day1_gate.py --dev` passes; `install_hetzner.sh` is idempotent and `bash -n`
   clean; systemd + nginx configs present.
6. Runaway demo fires ALERT→RECOMMEND→THROTTLE→PAUSE→KILL deterministically with
   **no LLM required**, and the ledger proves it with verified termination.
7. No legacy code copied; no Vultr references outside an optional legacy adapter;
   no TODO/placeholder in shipped files; no file > 400 lines.
8. Final summary table (phase, status, parity closed) + waiver list printed.

---

## 11. Loop & no-progress detection (P11 addendum)

Loop detection **adds a signal**; the resource budget ladder (§3) remains an
independent safeguard and is never replaced.

- `governance/actions.py`: `ActionRecord` (session/agent/step, tool_name,
  args/result **fingerprints — SHA-256 hashes only, raw args/outputs never
  stored**, state_change, tokens, cost, execution time, parent_action_id,
  timestamp) and `Detection` (detection_type ∈ {repetition, ping_pong,
  no_progress}, tool_class ∈ {read_only, write, retry, high_impact},
  confidence 0–1, repeated_signature, pattern, burn rates, message, evidence).
- `governance/loop_detector.py`: rolling buffer ≤100; classify_tool by keyword
  (high_impact > retry > write > read_only, default write). Repetition:
  read-only needs identical results AND N≥`LOOP_REPETITION_WINDOW` (5); write
  N≥3; high_impact N≥2; retry same tool+args > `LOOP_MAX_RETRIES_PER_TOOL` (3).
  Ping-pong: two-signature alternation ≥3 cycles within `LOOP_PING_PONG_WINDOW`
  (8). No-progress: tokens burning with state_change=False ≥
  `LOOP_STALL_SECONDS` (30); alone caps confidence at 0.7, combined with
  repetition/ping-pong it may exceed 0.8. Modifiers: high_impact +0.2,
  write +0.1, read_only −0.2, clamped 0–1.
- Engine routing: confidence <0.5 → `loop_detected` ledger event (info);
  0.5–0.8 → RECOMMEND with the detection message; >0.8 → THROTTLE, then PAUSE
  on recurrence. **Repetition alone never kills.** KILL only when the stall
  persists ≥ `LOOP_HARD_STOP_SECONDS` (120) with continued burn → end-state
  `AGENT_STUCK` with verified termination, or when the resource ladder
  triggers independently.
- End-states: `AGENT_STUCK` and `BUDGET_EXCEEDED` (orchestrator spend-cap
  reservation rejection) are terminal, with ledger events `session_agent_stuck`
  / `session_budget_exceeded`. `KILLED` retains its verified-termination
  semantics (the KILL_VERIFIED role); it is not renamed.
- The orchestrator emits one ActionRecord per agent step (`execute_code`,
  `finish`); state_change = result fingerprint differs from the previous step.
- All knobs are SSOT fields in `config.py` (`loop_*`).

---

## 12. BYOK vault + usage metering (P12 addendum)

Provider keys never leave the control plane; the sandbox env stays empty; after
storage the full key is never returned, logged, or rendered.

- `credentials/vault.py` (`CredentialVault`): master key = 32 random bytes,
  base64 at `MASTER_KEY_PATH` (dev default `backend/.master.key`, gitignored;
  POSIX 0600, Windows best-effort). Per credential: random DEK encrypts the API
  key with AES-256-GCM; the DEK is wrapped with the master key. SQLite stores
  provider, label, masked_key (last 4), wrapped DEK, ciphertext, model_config,
  created_at, last_used_at, is_active — never plaintext. `get_decrypted(id)` is
  the only full-key path, for in-memory gateway use. `health_check(id)` makes a
  minimal provider call and scrubs the key from every message/error path.
- `inference/usage.py` (`UsageDB`): `usage_records` rows (session_id,
  credential_id, provider, model, input/output/cached/reasoning tokens,
  cost_usd, request_count, ts). Aggregates: `by_credential`, `by_session`,
  `summary(since)`. Billed/failed attempts are metered too (zero tokens when
  the provider returned no usage block).
- `inference/gateway.py` (`InferenceGateway.call(session_id, credential_id,
  messages, model)`): decrypt in memory only, reuse the adapter's fail-closed
  retry taxonomy, parse the provider usage block (cached/reasoning where
  available), cost via the pricing registry, record usage, touch last_used.
  Keys and Authorization headers are never logged.
- Agent sessions may carry `credential_id` (agent mode only; validated at
  create). The orchestrator reserves and calls via the gateway when set; a
  missing/deleted credential is fail-closed `INFERENCE_FAILED`.
- API (operator-only): `POST/GET /api/credentials`, `DELETE
  /api/credentials/{id}`, `POST /api/credentials/{id}/health-check`,
  `GET /api/usage`, `GET /api/usage/by-credential`, `GET /api/usage/by-session`
  (optional `since` ISO-8601 filter). Responses are masked-only.
- Paths are SSOT fields in `config.py` (`master_key_path`, `vault_db_path`,
  `usage_db_path`).

---

## 13. Atomic budget reservations + envelopes (P13 addendum)

Envelopes add scoped spend caps on top of the per-session resource budgets (§3),
which remain independent safeguards.

- `budgets/envelopes.py`: `BudgetEnvelope` (scope ∈ {global, user, credential,
  session}, scope_id, optional limits max_tokens / max_cost_usd / max_requests /
  max_wall_clock_seconds / max_agent_steps, alert_thresholds warn/throttle/kill).
  `BudgetManager` (SQLite at `BUDGETS_DB_PATH`; tables envelopes, reservations,
  envelope_usage, usage_history; read-side reporting split into
  `budgets/reporting.py` for the 400-line rule).
- `check_and_reserve(session_ctx, est_tokens, est_cost)`: collects applicable
  envelopes (session → credential → user → global), computes
  available = limit − used − unexpired pending, and either returns
  `exceeded=True` naming the tightest envelope or inserts reservation rows for
  ALL applicable envelopes in ONE `BEGIN IMMEDIATE` transaction — concurrent
  callers can never jointly exceed a limit. Reservations expire after
  `BUDGET_RESERVATION_TTL_SECONDS` (120 s) and are purged lazily.
- `reconcile(reservation_id, actual_tokens, actual_cost)` moves the reservation
  into usage (requests +1) and appends history; actual > estimate is evidenced
  as ledger event `budget_overage` (severity warn). `release(reservation_id)`
  deletes without usage (failed/cancelled calls).
- Enforcement split: **tokens/cost/requests** → gateway reservation path
  (`InferenceGateway.call` estimates input + max_tokens, reserves BEFORE any
  provider call or key decryption, reconciles with provider-reported usage,
  releases on every exception path). **wall_clock/agent_steps** → governor tick
  check each 500 ms loop (no reservations); checked before the loop hard-stop
  so BUDGET_EXCEEDED wins over AGENT_STUCK.
- On exceed: `BudgetExceededError(envelope)` → session end-state
  `BUDGET_EXCEEDED` (distinct from INFERENCE_FAILED / AGENT_STUCK / KILLED's
  verified-termination semantics); ledger event `budget_exceeded` carries the
  envelope scope + numbers. `get_status` exposes limit/used/pending/available;
  `forecast_exhaustion(scope, scope_id, burn_rate)` returns the projected
  exhaustion time at a USD/second burn rate (None without a cost limit).
- API (operator-only): `POST/GET /api/budgets`,
  `DELETE /api/budgets/{scope}/{scope_id}`, `GET /api/budgets/status`
  (limit/used/pending/available/forecast), `GET /api/budgets/{scope}/{scope_id}/usage`
  (history + active reservations).
- User scope is keyed by session role (operator/guest) on this single-operator
  deployment. Paths/TTL are SSOT fields in `config.py`.

---

## 14. Evidence packs + blast radius (P14 addendum)

Honesty rule: a pack may never claim more than the evidence proves. Telemetry
limits and monitoring gaps are stated explicitly; shared-kernel runtime class
is never dressed up as microVM isolation. Reuses the existing containment
probe and ledger — no duplication.

- `evidence/blast_radius.py`: `BlastRadiusTracker(session_id,
  allowed_permissions)` — allowed = {network: none, filesystem: [/tmp,
  /workspace], tools, credentials, resource_limits} sourced from runtime config
  at session start; containment probe results fed via `record_probe` (failed
  checks become violations). `record_actual` feeds from the orchestrator
  (tools, path literals in executed code + exec workdir), the gateway path
  (credentials used), and governor errors (`record_gap`). `generate_report()`
  → allowed vs actual, violations (any actual outside allowed),
  unused_permissions, `containment_verified` (zero violations),
  `evidence_gaps` (failed telemetry recorded honestly; pack still generates),
  `runtime_class`. File telemetry is static code inspection + workdir, NOT a
  full filesystem/network audit — labeled as such in the report and summary.
- `evidence/packs.py`: `generate_pack(session_id, output_dir, *, ledger,
  record, usage_rows)` → zip with EXACTLY six files: `ledger.jsonl` (byte-exact
  copy), `public_key.txt`, `blast_radius.json`, `summary.md` (plain language:
  allowed / actually did / intervention timeline with human-readable reasons /
  end-state + verified termination facts / tokens+cost from session counters
  and usage DB / how to verify), `verification_result.json` (offline verifier
  output incl. VALID/INVALID + complete), `README.md` (standalone verification
  instructions with exact commands).
- `scripts/verify_ledger.py` additionally prints `VALID: COMPLETE - all N
  records checked` on success (exit codes unchanged).
- API (operator-only): `GET /api/sessions/{id}/evidence/pack` (zip download,
  generated on demand), `GET .../evidence/blast-radius`, `GET
  .../evidence/summary`, `POST .../evidence/verify` (runs the offline verifier
  logic, returns the result).
