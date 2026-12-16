# AgentLimit — Legacy Parity Checklist

Tick items as they are implemented and verified. Nothing may be lost.
Mandatory fixes F1–F8 are tracked separately; they are non-negotiable.

## Legacy features

- [x] 1. Session lifecycle API: create/list/get/pause/resume/kill + SSE event stream.
- [x] 2. Agent orchestrator with pre-call inference reservation, retries, spend caps.
      (unit-proven + real-Docker agent e2e passed 2026-12-15)
- [x] 3. Intervention ladder ALERT@70% / RECOMMEND@80% / THROTTLE@85% / PAUSE@95% /
      KILL@100% of max(cpu, memory, tokens, wall-clock, dollars), sampled every 500 ms.
      (unit-verified incl. free-running loop on Windows; real-Docker proof in P8)
- [x] 4. cgroup v2 enforcement: throttle via cpu.max rewrite, pause via cgroup freeze,
      kill via cgroup.kill, plus independent termination verification
      (container gone, cgroup gone, processes gone).
      (unit-verified; Docker API enforcement path proven on real Docker Desktop;
      cgroup writes apply on Linux hosts)
- [x] 5. Containment probe: network isolation, secret exposure, host paths,
      input permissions, guest identity. (all 5 attested in real guest 2026-12-15)
- [x] 6. Evidence ledger: SHA-256 hash chain + Ed25519 signatures, terminal-event
      protection; offline verifier CLI; tamper-demo endpoint.
- [x] 7. React dashboard: live session view, intervention timeline, evidence viewer,
      demo scenarios (useful work, runaway agent, retry loop, memory pressure).
      (retry_loop live PASS vs real ollama/llama3.2 on hardened Docker 2026-12-15:
      KILLED, verified termination, ALERT→RECOMMEND→THROTTLE→PAUSE in ledger)
- [x] 8. Auth: access token → HttpOnly cookie; login rate limiting.
- [x] 9. Global caps: concurrent sessions, sessions/hour, tokens/day; guest mode.
- [x] 10. Test suite: unit + real-Docker integration.
      (91 unit + 6 real-Docker integration passed on this machine, 2026-12-15)

## Mandatory fixes

- [x] F1. Provider-agnostic inference (openai/qwen/anthropic/ollama/openrouter),
      env-driven, startup health check, generic pricing registry; 401/429/timeout →
      INFERENCE_FAILED, never closed clean=True.
      (live fail-closed proof PASS on real Docker 2026-12-15: 401 no-retry,
      429 retry-exhaustion, invalid key vs real endpoint — all INFERENCE_FAILED,
      clean=False, verified fail-closed ledgers; demo_fail_closed.py)
- [x] F2. Hardened Docker primary runtime: network=none, read-only rootfs, sized
      tmpfs /tmp + /workspace (rw,nosuid,nodev,noexec), cap_drop=ALL,
      no-new-privileges, custom seccomp file, AppArmor on Linux, user=nobody,
      environment={}, mem/cpu/pids limits, no bind mounts, no docker.sock.
      (in-guest attestation passed on real Docker 2026-12-15)
- [x] F3. Cross-platform governance: StatsProvider interface with CgroupV2 (Linux)
      and DockerStats (dev) providers; pause = freeze/docker pause; kill verified
      everywhere; governor demonstrably works on the Windows dev machine.
      (full ladder proven on real Docker Desktop + simulated runtime)
- [x] F4. Readiness profile DEPLOYMENT_PROFILE=hetzner_docker; /ready checks Docker
      daemon, cgroup controllers (Linux) or Docker Desktop (dev), seccomp file,
      signing key, ledger dir writable, LLM health, ACCESS_TOKEN ≥ 24 chars;
      no KVM/microsandbox checks.
- [x] F5. Single source of truth for defaults (cpu budget 30 s in config, API,
      frontend).
- [x] F6. Honest branding: zero Vultr references except optional legacy adapter;
      UI labels runtime "Hardened Docker (shared-kernel)"; no microVM-equivalence
      claims; evidence exports carry runtime_class.
- [x] F7. Demonstrability: scripts/demo_runaway.py CPU-burning workload needs NO LLM
      (direct code-execution mode); ALERT→KILL deterministic in dev; integration
      test asserts ladder transitions in the ledger.
      (live HTTP demo PASS on real Docker + fake-mode PASS, 2026-12-15)
- [x] F8. Fail-closed everywhere: 5 consecutive governor errors → KILL; watchdog
      kills on 15 s heartbeat stall; inference revoked during kill; every
      intervention records requested / applied / verified separately.

## P12 extensions (BYOK)

- [x] 11. BYOK vault: envelope-encrypted credentials (AES-256-GCM DEK wrapped by
      a master key), masked-only list/get, delete, health-check with secret
      scrubbing even when a provider echoes the key back.
      (12 unit tests incl. at-rest ciphertext + gitignored master key checks)
- [x] 12. Usage metering: per-call usage_records (input/output/cached/reasoning
      tokens, cost, request_count) + by_credential / by_session / summary(since).
      (6 unit tests; billed/failed attempts metered)
- [x] 13. Gateway wiring: credential-backed agent sessions; keys decrypted in
      backend memory only; sandbox env contains no key material; ledger free of
      key material after kill. (2 real-Docker e2e tests passed 2026-12-16)

## P13 extensions (atomic budgets)

- [x] 14. Budget envelopes (global/user/credential/session) with atomic
      check_and_reserve: one BEGIN IMMEDIATE transaction across all applicable
      envelopes; 10-way concurrency test proves exactly 6 of 10 $0.15
      reservations succeed against $1.00.
- [x] 15. Gateway reservation wiring: reserve before any provider call,
      reconcile with provider usage, release on failure; overage evidenced as
      budget_overage (warn). BUDGET_EXCEEDED end-state + budget_exceeded ledger
      event with envelope scope + numbers.
- [x] 16. Engine-tick enforcement of wall_clock/agent_steps envelopes;
      BUDGET_EXCEEDED wins over AGENT_STUCK during an active loop (both signals
      in the ledger). Operator-only budgets API (CRUD/status/usage/forecast).
      (11 unit + 3 real-Docker enforcement tests passed 2026-12-16)

## P14 extensions (evidence packs)

- [x] 17. Blast-radius tracker: allowed (runtime config + containment probe) vs
      actual (orchestrator/gateway/probe feeds); violations, unused permissions,
      containment_verified, honest evidence_gaps. (8 unit tests)
- [x] 18. Evidence packs: zip with exactly six files (ledger, pubkey,
      blast_radius.json, plain-language summary.md, verification_result.json,
      README with exact verify commands); operator-only pack/blast-radius/
      summary/verify endpoints. (7 unit tests)
- [x] 19. Real-Docker pack proof: runaway -> governed kill -> pack -> extracted
      ledger verified by the offline CLI (exit 0, VALID + COMPLETE);
      containment_verified True; pack bytes scanned for token/seed material —
      absent. (1 integration test passed 2026-12-16)

## Phase log

| Phase | Status | Commit | Notes |
|---|---|---|---|
| P1 | PASS | P1 commit | config SSOT + scaffold; profile prints hetzner_docker |
| P2 | PASS | P2 commit | 19 adapter/pricing tests green; fail-closed taxonomy verified |
| P3 | PASS | P3 commit | 19 runtime tests green; hardened spec, both stats providers, cgroup+docker enforcement paths |
| P4 | PASS | P4 commit | 15 governance tests green incl. free-running ALERT→KILL loop on Windows (simulated runtime) |
| P5 | PASS | P5 commit | 11 ledger tests green; CLI tamper run: intact exit 0, tampered exit 1 (hash mismatch) |
| P6 | PASS | P6 commit | 18 routes import; curl /health ok, /ready honest fail-closed (docker+llm absent); 15 API tests green |
| P7 | PASS | P7 commit | orchestrator + containment; real-Docker useful_work e2e passed 2026-12-15 |
| P8 | PASS | P8 commit | real-Docker runaway/pause/kill/memory tests passed 2026-12-15; live demo PASS |
| P9 | PASS | P9 commit | tsc --noEmit + vite build green; dist served at /; /api/scenarios catalog verified; 88 unit tests |
| P10 | PASS | P10 commit | bash -n via Git bash OK; day1_gate --dev GATE PASS (12 checks, 3 honest WARN: docker/llm absent) |
| P11 | PASS | P11 commit | loop & no-progress detection: 11 detector unit tests + 4 real-Docker loop-governance integration tests; full suite 112 passed; tsc + vite build green; SPEC §11 addendum |
| P12 | PASS | 8f1431c | BYOK vault + usage metering: 18 unit tests + 2 real-Docker BYOK e2e tests; full suite 132 passed, 0 skips; SPEC §12 addendum |
| P13 | PASS | b6cdad0 | atomic budget reservations + envelopes: 11 unit tests + 3 real-Docker enforcement tests; full suite 146 passed, 0 skips; SPEC §13 addendum |
| P14 | PASS | 9bc7e6e | evidence packs + blast radius: 15 unit tests + 1 real-Docker pack proof; full suite 162 passed, 0 skips; SPEC §14 addendum |
| P15 | PASS | P15 commit | integration sweep: 3 new fake-provider demos PASS (loop/byok/budget); live runaway + retry_loop PASS unchanged; day1_gate --dev 17 checks 0 WARN; 162 tests + npm build green; tagged v4.1-backend |
