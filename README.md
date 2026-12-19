# AgentLimit — an external runtime governor for OpenMinion agents

**Cortensor Hackathon #5 submission** (branch `cortensor-openminion`).

> **OpenMinion runs the agent; AgentLimit proves it can stop it** — a
> verified mid-flight kill (SIGKILL, exit 137, cgroup gone, run stopped in
> 0.2 s) plus an Ed25519-signed, hash-chained evidence ledger — on any BYOK
> provider, with no model weights shipped.

## What it is

AgentLimit is an **external runtime governor** for agents built on the
[OpenMinion 0.1 Python SDK](https://github.com/openminion/openminion).
OpenMinion owns the agent loop, the provider calls, tool dispatch, approvals
and cancellation. AgentLimit observes and enforces **from outside**:

- every tool execution runs only inside `HardenedDockerRuntime`
  (`network=none`, read-only rootfs, `cap_drop=ALL`, seccomp, AppArmor,
  `user=nobody`, cgroup v2 limits, no host mounts, no `docker.sock`);
- a governor samples resource usage every 500 ms and enforces an
  intervention ladder **ALERT → RECOMMEND → THROTTLE → PAUSE → KILL**, with
  fail-closed termination and independent re-verification (container gone,
  cgroup gone, processes gone);
- every action, intervention and termination proof is appended to an
  **Ed25519-signed SHA-256 hash-chained ledger** with terminal-session
  locking — tamper-evident receipts, verifiable offline.

The integration is additive: `backend/integrations/openminion_governor.py`
bridges OpenMinion tool calls to the unchanged backend runtime/evidence/
governance stack. The SDK is a meaningful part of the runtime — not a
wrapper around one API call.

Demo video: [AgentLimit: Runtime Governance & Verifiable Termination for OpenMinion AI Agents](https://youtu.be/vzbMzb-xowU) — 4:51. The transcript covers the OpenMinion bridge, hardened Docker execution, external intervention, termination verification, signed evidence, runtime classification, and session persistence. See [`docs/DEMO.md`](docs/DEMO.md) for the audit and the remaining real-model-evidence caveat.

The reproducible Hackathon #5 workflow is in
`backend/openminion_integration/`: a real OpenMinion agent uses four typed
tools to inspect AgentLimit, start only the bounded `useful_work` session,
poll it to a terminal state, and retrieve signed evidence. See
[`docs/OPENMINION_INTEGRATION.md`](docs/OPENMINION_INTEGRATION.md),
[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md), and
[`docs/HACKATHON_AUDIT.md`](docs/HACKATHON_AUDIT.md).

## BYOK design (no weights shipped, operator supplies keys)

AgentLimit is a governor, **not an inference host**. No model weights are
downloaded or shipped, ever. The operator supplies their own provider keys
(BYOK); keys live only in a gitignored env file outside the repo tree
(`/root/.secrets/agentlimit.env` on the VPS, dir 700 / file 600) and are
loaded explicitly by the shell. Keys are referenced by NAME only — never
printed, logged, echoed or committed. The sandbox environment is empty:
no key ever enters the container.

Demo keys used: `OPENAI_API_KEY` (gpt-4o-mini baseline),
`OPENROUTER_API_KEY`, `GROQ_API_KEY`, `COHERE_API_KEY` (provider-agnostic
kill test).

## Quick start (Ubuntu + Docker, Python 3.11)

```bash
cd /opt/agentlimit/spike

# 1. Isolated venv (service venv untouched)
python3.11 -m venv .venv-om
.venv-om/bin/pip install -r ../requirements.txt

# 2. Operator fills keys personally (never in chat), then:
set -a; . /root/.secrets/agentlimit.env; set +a

# 3. Configure OpenMinion for the baseline demo provider (cwd-local config)
.venv-om/bin/openminion setup --provider openai --model gpt-4o-mini --no-chat

# 4. One-command demo: governed tool turn, then the headline kill
bash DEMO.sh 1          # fresh ids demo-1 / demo-kill-1; retakes: bump the tag
```

For the bounded model-backed workflow, start the AgentLimit API and run:

```bash
.venv-om/bin/python -m backend.scripts.demo_openminion_governed
```

It requires a configured OpenMinion provider and Docker-backed AgentLimit
API. It emits `REAL_MODEL_RUN: true` only after the OpenMinion turn returns;
it never fabricates a live evidence log.

### Multi-provider kill test (proves the governor is provider-agnostic)

```bash
# One-time setup per provider (keys loaded as above; config is cwd-local,
# so each provider gets its own directory under spike/mp/):
mkdir -p mp/openrouter mp/groq mp/cohere
(cd mp/openrouter && ../../.venv-om/bin/openminion setup --provider openrouter \
  --model nvidia/nemotron-3-ultra-550b-a55b:free --no-chat)
(cd mp/groq && ../../.venv-om/bin/openminion setup --provider groq \
  --model llama-3.3-70b-versatile --no-chat)
(cd mp/cohere && ../../.venv-om/bin/openminion setup --provider custom-openai-compatible \
  --api-format openai-compatible --base-url https://api.cohere.ai/compatibility/v1 \
  --model command-a-plus-05-2026 --no-chat)

# Run (fresh session ids per run; tag optional, defaults to UTC timestamp):
.venv-om/bin/python multi_provider_kill_test.py
```

Notes: OpenRouter's free Nemotron Ultra id was checked against the live
models API on 2026-12-17 (`nvidia/nemotron-3-ultra-550b-a55b:free`,
tool-capable, $0). The Cohere preset reads `OPENAI_COMPATIBLE_API_KEY`; the
test derives it from `COHERE_API_KEY` in-process if unset (value never
printed). Free tiers can rate-limit; failures are reported with the exact
provider message and never retried or hidden.

## Historical spike evidence (not a current local run)

The following results are operator-reported VPS output recorded on 2026-12-17
in `spike/`; they were not reproduced in this workspace run:

- `integration_spike.py`: `run_state=completed`, `tool_calls=1`,
  `tool_errors=0`; the answer value came from recorded sandbox stdout, not
  model math; ledger chain + signatures verify; termination verified.
- `governor_kill_test.py`: **8/8 checks PASS, ACCEPTANCE: PASS** —
  `exit_code=137` (SIGKILL), `cgroup_gone=True`, `processes_gone=True`,
  run returned **0.2 s** after `manual_kill("budget_exceeded")` +
  `cancel_event.set()`, `agent.error="RuntimeError: Turn cancelled."`,
  31-record hash chain + Ed25519 signatures OK, terminal-lock refused a
  post-kill append.

Offline verification of any session ledger:

```bash
.venv-om/bin/python ../backend/scripts/verify_ledger.py \
  ../data/ledger/<session_id>.jsonl --key-path ../data/keys/ed25519.key
```

## Building blocks tested

Agent loop (`Agent.run`), `@tool`, `forced_tools`, `session_id`,
`run_state`, `stats`, cancellation (`cancel_event`), `approval_callback`,
`min_scope` policy, provider presets + custom OpenAI-compatible endpoints,
`Agent(model=...)` overrides, cwd-local config. Full map with evidence
labels and repro commands: [BUILDING_BLOCKS_TESTED.md](BUILDING_BLOCKS_TESTED.md).
Findings and current compatibility status: [docs/BUILDING_BLOCKS_TESTED.md](docs/BUILDING_BLOCKS_TESTED.md) and [docs/WHAT_WE_LEARNED.md](docs/WHAT_WE_LEARNED.md).
Judge's-eye assessment: [STRATEGY.md](STRATEGY.md).
Video script: [PRESENTATION_PLAN.md](PRESENTATION_PLAN.md).

## Honest limitations

- **Docker shared-kernel, not microVM.** The Hetzner host has no KVM. The
  sandbox is a hardened container; a kernel 0-day can escape. Every ledger
  record carries `runtime_class=hardened_docker_shared_kernel` so exports
  can never be mistaken for microVM isolation.
- **Best-effort cancel, guaranteed kill.** `cancel_event` stops the
  OpenMinion run quickly (0.2 s observed), but the SDK does not cleanly
  abort an in-flight provider HTTP call; the sandbox kill is what
  guarantees compute stops. Not a graceful shutdown.
- **The headline kill is manual.** The autonomous ladder is real backend
  code, but OpenMinion exposes stats only at run end, so mid-run
  token/dollar-driven escalation through the SDK loop is an open
  architecture question (pre-call reservation), not a demonstrated path.
- **Scope labels:** `min_scope=POWER_USER` is hard-denied for the internal
  actor and approval cannot override it (openminion/openminion#1225). Our
  tool uses `WRITE_SAFE` like OpenMinion's own exec tools; the real
  boundary is the sandbox + per-call confirmation + signed ledger, and the
  relabeling is documented, not hidden.
- **Free-tier providers** can 429/queue; the ~45 KB default SDK prompt
  collides with small TPM tiers (openminion/openminion#1074). Failures are
  reported, not retried.

## Repo map (submission-relevant)

| Path | Role |
|---|---|
| `backend/integrations/openminion_governor.py` | additive OpenMinion bridge (GovernedBridge, governed tool, production stack) |
| `spike/integration_spike.py` | Phase 2: governed tool turn acceptance |
| `spike/governor_kill_test.py` | Phase 3: headline kill acceptance (8 checks) |
| `spike/multi_provider_kill_test.py` | provider-agnostic kill (OpenRouter/Groq/Cohere) |
| `spike/DEMO.sh` | one-command recorded demo |
| `spike/FINDINGS.md`, `spike/PHASE2_REPORT.md` | raw evidence + source citations |
| `backend/runtime/`, `backend/evidence/`, `backend/governance/` | unchanged enforcement/evidence core |

Product constitution and full API: [docs/SPEC.md](docs/SPEC.md).
Deployment runbook: [docs/DEPLOY_HETZNER.md](docs/DEPLOY_HETZNER.md).
