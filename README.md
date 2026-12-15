# AgentLimit

Governed agent execution on **Hardened Docker (shared-kernel)**. Agents run inside
locked-down containers while a governor samples resource usage every 500 ms and
enforces an intervention ladder — **ALERT → RECOMMEND → THROTTLE → PAUSE → KILL** —
with a signed, hash-chained evidence ledger proving every decision.

- Constitution: [`docs/SPEC.md`](docs/SPEC.md)
- Legacy parity checklist: [`docs/PARITY.md`](docs/PARITY.md)
- Dev-machine deviations/skips: [`docs/DEV_NOTES.md`](docs/DEV_NOTES.md)

## Honest security model

The sandbox is a **shared-kernel container**, not a microVM. Layers:

- `network_mode=none` (no network at all), read-only rootfs
- tmpfs `/tmp` (16 MB) + `/workspace` (64 MB), `rw,nosuid,nodev,noexec`, explicit sizes
- `cap_drop=ALL`, `no-new-privileges`, custom seccomp profile
  (`deploy/seccomp-restrictive.json`, passed inline to the daemon), AppArmor
  `agentlimit` profile on Linux hosts
- `user=nobody`, `environment={}` — no keys or backend env ever enter the sandbox
- memory/CPU/PID limits, no host bind mounts, no `docker.sock`
- governor + watchdog + fail-closed kill with **independent termination
  verification** (container gone, cgroup gone, processes gone)
- in-guest containment probe attests network isolation, secret exposure, host
  paths, input permissions, guest identity at session start

**Known limits:** a container is only as strong as the host kernel; a kernel
0-day can escape. The seccomp profile is a denylist of dangerous syscall families
(mount/namespaces, ptrace, bpf, io_uring, modules, kexec, keyring, clock, raw IO,
file-handle escapes) layered on the container baseline — it reduces but does not
eliminate kernel attack surface. Evidence records carry
`runtime_class=hardened_docker_shared_kernel` so exports can never be mistaken
for microVM isolation. The UI states this plainly.

## Quickstart — Windows dev (Docker Desktop)

```bat
python -m pip install -r requirements.txt
copy .env.example .env
:: edit .env: set ACCESS_TOKEN (>= 24 chars); set LLM_* for agent mode
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

Frontend (dev server with API proxy, or production build served by the backend):

```bat
cd frontend
npm install
npm run dev      :: http://localhost:5173
npm run build    :: backend serves frontend/dist at /
```

No Docker yet? The governor is still demonstrable with the simulated runtime
(honestly labeled `runtime_class=simulated`):

```bat
python backend\scripts\demo_runaway.py --fake
```

With Docker Desktop running, the real runaway demo (no LLM needed):

```bat
python backend\scripts\demo_runaway.py --token <ACCESS_TOKEN>
```

Tests:

```bat
python -m pytest backend/tests/unit -q          :: runs everywhere, no Docker
python -m pytest backend/tests/integration -q   :: real Docker; explicit skips if absent
```

## Production — Hetzner Cloud Ubuntu 24.04

```bash
sudo bash deploy/install_hetzner.sh   # idempotent; safe to re-run
```

Installs Docker + AppArmor + nginx + Python 3.11 (deadsnakes), builds the app at
`/opt/agentlimit`, generates a strong `ACCESS_TOKEN`, loads the AppArmor profile,
pulls `python:3.11-alpine`, installs the systemd unit (`deploy/agentlimit.service`,
hardened with `ProtectSystem=strict` etc.) and the nginx reverse proxy
(`deploy/nginx.conf`, SSE-safe). Then:

1. Edit `/opt/agentlimit/.env`: set `LLM_PROVIDER`/`LLM_API_KEY`/`LLM_MODEL` for
   agent mode; keep `COOKIE_SECURE=true` behind TLS.
2. Terminate TLS at nginx (e.g. `certbot --nginx`).
3. `sudo systemctl restart agentlimit`
4. Gate: `sudo -u agentlimit sg docker -c "cd /opt/agentlimit && .venv/bin/python backend/scripts/day1_gate.py"`

`/ready` reports the `hetzner_docker` profile: Docker daemon, cgroup v2
controllers, seccomp file, signing key, ledger writability, LLM health, token
length. No KVM/microsandbox checks exist in this profile.

## Evidence

Each session writes `data/ledger/<session_id>.jsonl`: SHA-256 hash chain +
Ed25519 signatures, terminal-event protection. Verify offline:

```bash
python backend/scripts/verify_ledger.py data/ledger/<id>.jsonl --key-path data/keys/ed25519.key
```

The dashboard's **tamper demo** flips a fact in a *scratch copy* and shows the
verifier catching it; the live ledger is never touched.

## API (summary)

`/health`, `/ready`, `/api/defaults` (SSOT), `/api/scenarios`,
`/api/auth/{login,logout,me}`, `/api/sessions` (create/list/get),
`/api/sessions/{id}/{pause,resume,kill,events,evidence}`,
`/api/evidence/tamper-demo`. Full contract in `docs/SPEC.md` §8.

## Demo scenarios

| Scenario | Mode | LLM needed | What it proves |
|---|---|---|---|
| Useful work | direct | no | clean completion + containment + evidence |
| Runaway agent | direct | no | full ladder ALERT→KILL, verified termination |
| Retry loop | agent | yes | tokens/dollars dimensions drive the ladder |
| Memory pressure | direct | no | memory dimension drives the ladder |
