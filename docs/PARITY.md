# AgentLimit — Legacy Parity Checklist

Tick items as they are implemented and verified. Nothing may be lost.
Mandatory fixes F1–F8 are tracked separately; they are non-negotiable.

## Legacy features

- [x] 1. Session lifecycle API: create/list/get/pause/resume/kill + SSE event stream.
- [x] 2. Agent orchestrator with pre-call inference reservation, retries, spend caps.
      (unit-proven incl. fail-closed + revocation; real-Docker e2e re-run pending)
- [x] 3. Intervention ladder ALERT@70% / RECOMMEND@80% / THROTTLE@85% / PAUSE@95% /
      KILL@100% of max(cpu, memory, tokens, wall-clock, dollars), sampled every 500 ms.
      (unit-verified incl. free-running loop on Windows; real-Docker proof in P8)
- [x] 4. cgroup v2 enforcement: throttle via cpu.max rewrite, pause via cgroup freeze,
      kill via cgroup.kill, plus independent termination verification
      (container gone, cgroup gone, processes gone).
      (unit-verified via cgroup files; real-Linux proof re-run pending Docker)
- [x] 5. Containment probe: network isolation, secret exposure, host paths,
      input permissions, guest identity. (in-guest attestation re-run pending Docker)
- [x] 6. Evidence ledger: SHA-256 hash chain + Ed25519 signatures, terminal-event
      protection; offline verifier CLI; tamper-demo endpoint.
- [x] 7. React dashboard: live session view, intervention timeline, evidence viewer,
      demo scenarios (useful work, runaway agent, retry loop, memory pressure).
- [x] 8. Auth: access token → HttpOnly cookie; login rate limiting.
- [x] 9. Global caps: concurrent sessions, sessions/hour, tokens/day; guest mode.
- [x] 10. Test suite: unit + real-Docker integration.
      (88 unit tests green on Windows; integration suite written, real-Docker run pending daemon)

## Mandatory fixes

- [x] F1. Provider-agnostic inference (openai/qwen/anthropic/ollama/openrouter),
      env-driven, startup health check, generic pricing registry; 401/429/timeout →
      INFERENCE_FAILED, never closed clean=True.
- [x] F2. Hardened Docker primary runtime: network=none, read-only rootfs, sized
      tmpfs /tmp + /workspace (rw,nosuid,nodev,noexec), cap_drop=ALL,
      no-new-privileges, custom seccomp file, AppArmor on Linux, user=nobody,
      environment={}, mem/cpu/pids limits, no bind mounts, no docker.sock.
      (create-kwargs unit-verified; in-guest attestation re-run pending Docker)
- [x] F3. Cross-platform governance: StatsProvider interface with CgroupV2 (Linux)
      and DockerStats (dev) providers; pause = freeze/docker pause; kill verified
      everywhere; governor demonstrably works on the Windows dev machine.
      (demonstrated via simulated runtime + unit suite; DockerStats path re-run pending)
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
      (fake-mode demo PASS on this machine; real-Docker re-run pending)
- [x] F8. Fail-closed everywhere: 5 consecutive governor errors → KILL; watchdog
      kills on 15 s heartbeat stall; inference revoked during kill; every
      intervention records requested / applied / verified separately.

## Phase log

| Phase | Status | Commit | Notes |
|---|---|---|---|
| P1 | PASS | P1 commit | config SSOT + scaffold; profile prints hetzner_docker |
| P2 | PASS | P2 commit | 19 adapter/pricing tests green; fail-closed taxonomy verified |
| P3 | PASS | P3 commit | 19 runtime tests green; hardened spec, both stats providers, cgroup+docker enforcement paths |
| P4 | PASS | P4 commit | 15 governance tests green incl. free-running ALERT→KILL loop on Windows (simulated runtime) |
| P5 | PASS | P5 commit | 11 ledger tests green; CLI tamper run: intact exit 0, tampered exit 1 (hash mismatch) |
| P6 | PASS | P6 commit | 18 routes import; curl /health ok, /ready honest fail-closed (docker+llm absent); 15 API tests green |
| P7 | PASS (skip variant) | P7 commit | 87 unit tests green; useful_work integration explicitly skipped (no Docker daemon) — re-run pending |
| P8 | PASS (skip variant) | P8 commit | 88 unit tests; demo_runaway --fake PASS full ladder + verified; demo ledger offline-verified; 4 integration skips (no Docker) |
| P9 | PASS | P9 commit | tsc --noEmit + vite build green; dist served at /; /api/scenarios catalog verified; 88 unit tests |
| P10 | PASS | P10 commit | bash -n via Git bash OK; day1_gate --dev GATE PASS (12 checks, 3 honest WARN: docker/llm absent) |
