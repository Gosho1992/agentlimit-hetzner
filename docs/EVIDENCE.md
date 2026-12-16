# EVIDENCE — AgentLimit v4.1 (Hetzner Edition)

Progress report as of 2026-12-16. Every claim below is backed by a commit,
a test, or a recorded live run in `docs/DEV_NOTES.md`.

## Milestone commits

| Milestone | Commit | Result |
|---|---|---|
| v4.0 core + real-Docker verification (baseline) | `68db9fa` | 97/97 tests; live runaway demo PASS; waivers 1–3 closed |
| Live fail-closed inference proof | `a9cd3a6` | 3/3 forced-failure cases → INFERENCE_FAILED, clean=False, verified ledgers |
| P11 loop & no-progress detection | `209d224` | 11 unit + 4 real-Docker integration tests; SPEC §11 |
| Ollama live retry_loop demo | `6e88909` | KILLED + verified termination + ALERT→RECOMMEND→THROTTLE→PAUSE ladder; /ready fully green |
| P12 BYOK vault + usage metering | `8f1431c` | 18 unit + 2 real-Docker BYOK e2e tests; full suite 132 passed, 0 skips |
| P13 atomic budget reservations + envelopes | `b6cdad0` | 11 unit + 3 real-Docker enforcement tests; full suite 146 passed, 0 skips |
| P14 evidence packs + blast radius | `9bc7e6e` | 15 unit + 1 real-Docker pack proof; full suite 162 passed, 0 skips |
| P15 integration sweep + v4.1-backend freeze | P15 commit | 3 new demos PASS; live runaway + retry_loop PASS unchanged; day1_gate 17 checks 0 WARN; tag v4.1-backend |

## Test summary

**162/162 green** on Windows 10 + Docker Desktop 29.10.1 (97 core + 15 loop +
20 P12 + 14 P13 + 16 P14: 8 blast-radius unit, 7 pack unit, 1 real-Docker
pack-proof integration test).
0 skips. Frontend `tsc --noEmit` + `vite build` green. `day1_gate.py --dev`
GATE PASS. Integration tests use a scripted fake provider where no LLM is
needed; retry_loop used real local ollama/llama3.2.

## Key features implemented

- Provider-agnostic inference: OpenAI / Qwen / Anthropic / Ollama / OpenRouter,
  env-driven, startup health check, generic pricing registry.
- Hardened Docker runtime: default seccomp deny-list, no-new-privileges,
  cap-drop ALL, read-only rootfs, tmpfs /tmp, pids/memory/CPU limits,
  network=none, attestation probe before RUNNING; AppArmor profile shipped
  (enforced on Linux hosts).
- Governance engine: independent CPU / memory / tokens / cost / wall-clock
  budgets; monotonic ladder ALERT→RECOMMEND→THROTTLE→PAUSE→KILL with
  requested/applied/verified evidence per intervention; watchdog; pause grace.
- Loop & no-progress detection (P11): **3 detectors** (repetition, ping_pong,
  no_progress) over **4 tool classes** (read_only, write, retry, high_impact);
  hash-only fingerprints; confidence-routed responses; AGENT_STUCK hard-stop;
  BUDGET_EXCEEDED spend-cap end-state. Adds a signal — never replaces budgets.
- Evidence ledger: Ed25519-signed, SHA-256 hash-chained, one terminal event
  per session, independent offline verifier (`verify_ledger.py`).
- FastAPI backend (REST + SSE, cookie auth, guest caps) + React 18 / TS / Vite
  dashboard (live view, timeline, evidence viewer, demos).
- BYOK vault + usage metering (P12): envelope-encrypted provider keys
  (AES-256-GCM DEK wrapped by a gitignored master key), masked-only credential
  API with secret-scrubbed health checks, per-call usage records
  (input/output/cached/reasoning tokens + cost) with by-credential/by-session/
  summary aggregates, and a gateway that decrypts in backend memory only.
  Real-Docker e2e proves: sandbox env contains no key material, usage rows
  carry tokens+cost, and the ledger is key-free after verified kill.
- Atomic budget envelopes (P13): scoped caps (global/user/credential/session)
  reserved in ONE SQLite BEGIN IMMEDIATE transaction across all applicable
  envelopes — concurrent callers never jointly exceed (10-way gather of $0.15
  against $1.00: exactly 6 succeed / 4 exceeded). Gateway reserves before
  any provider call, reconciles with provider usage (overage evidenced as
  budget_overage warn), releases on failure; governor tick enforces
  wall_clock/agent_steps. Real-Docker proofs: session envelope stops an agent
  at BUDGET_EXCEEDED under the cap; a shared credential envelope bounds
  aggregate spend across 3 concurrent sessions; budget exceed during an active
  loop wins over AGENT_STUCK with both signals in the ledger.
- Evidence packs + blast radius (P14): allowed-vs-actual permission tracking
  (violations, unused permissions, honest evidence gaps), and standalone
  six-file evidence zips (byte-exact ledger, pubkey, blast_radius.json,
  plain-language summary, verification result, README with exact commands).
  Real-Docker proof: runaway session governed to KILLED, pack extracted, the
  offline CLI verifier exits 0 with VALID + COMPLETE on the extracted ledger
  (byte-identical to the live ledger), containment_verified True, and pack
  bytes contain no token/seed material. Honesty-rule fallback: a session
  without a tracker yields a gap-recorded report with containment_verified
  False — never a false claim.

## Live demos completed (real hardened Docker)

| Demo | Result | Evidence |
|---|---|---|
| `demo_runaway.py` (HTTP) | PASS | full ladder, verified kill, 13-record ledger offline-verified (68db9fa) |
| `demo_fail_closed.py` | PASS 3/3 | 401 no-retry, 429 exhaustion (3 requests), invalid key vs real endpoint — all INFERENCE_FAILED, clean=False (a9cd3a6) |
| `demo_retry_loop.py` (real ollama/llama3.2) | PASS | KILLED, verified termination, 2 inference calls, CPU-driven ladder, 17-record ledger (6e88909; re-proven P15 2026-12-16) |
| `demo_loop.py` (fake provider, P15) | PASS | loop_detected ×3, RECOMMEND + THROTTLE interventions, operator KILL verified |
| `demo_byok.py` (fake provider, P15) | PASS | mid-run sandbox env key-free, usage 240/80 tokens + $0.000084, masked-only responses |
| `demo_budget.py` (fake provider, P15) | PASS | BUDGET_EXCEEDED, session envelope in ledger, spend $0.045 ≤ $0.10, verified termination |
| `demo_runaway.py` (HTTP, re-proven P15) | PASS | full ALERT→RECOMMEND→THROTTLE→PAUSE→KILL ladder, verified kill |

## Security invariants proven

- No secrets in container env (unit + real-Docker integration assertions).
- Fail-closed on inference errors: 401/429/timeout → INFERENCE_FAILED, never
  closed clean=True — the exact bug class that broke the old Hetzner build.
- Loop detection independent of resource budgets; repetition alone never kills.
- Cryptographic evidence tamper-evident: chain + signature tamper tests; one
  terminal event enforced; post-terminal writes rejected except verification.
- Sandbox has no network; backend-only egress; operator/guest authz + caps.

## Remaining work (honest status)

- P12–P15 delivered 2026-12-16 (SPEC §12–§14 + P15 integration sweep). The
  v4.1 BACKEND is complete and frozen as tag `v4.1-backend`.
- Deployment to the Hetzner box via `deploy/install_hetzner.sh` (idempotent,
  systemd + nginx) — not yet executed on a real server.

## Final summary (v4.1-backend freeze, 2026-12-16)

| Phase | Status | Parity closed |
|---|---|---|
| P1–P10 | PASS | legacy features 1–10, mandatory fixes F1–F8 |
| P11 | PASS | loop & no-progress detection (SPEC §11) |
| P12 | PASS | BYOK vault + usage metering (SPEC §12, items 11–13) |
| P13 | PASS | atomic budget reservations + envelopes (SPEC §13, items 14–16) |
| P14 | PASS | evidence packs + blast radius (SPEC §14, items 17–19) |
| P15 | PASS | integration sweep, day-1 gate 17/17, tag v4.1-backend |

Suite: 162/162, 0 skips. Frontend build green. day1_gate --dev: 17 checks,
0 warnings. Demos: runaway, retry_loop (real ollama), loop, byok, budget — all
PASS on real hardened Docker.

## Waivers

- AppArmor enforcement + cgroup v2 write path: Linux hosts only (profiles and
  code shipped; unit-verified). To be closed on the Hetzner deploy.
- Python 3.13 local vs 3.11 target (code is 3.11-compatible).
- `package-lock.json` > 400 lines (machine-generated).
- `llm_health` WARN: **CLOSED 2026-12-15** (ollama installed, /ready all green).