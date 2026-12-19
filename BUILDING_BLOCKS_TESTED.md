# BUILDING BLOCKS TESTED — OpenMinion 0.1.25 × AgentLimit

Every block below was exercised by a real run, not by reading docs alone.
Labels: **VERIFIED** = raw operator output from the VPS (2026-12-17) or
source-inspected with file:line; **REPORTED** = operator-reported raw paste;
**PENDING** = written, not yet run. Repro commands assume the VPS layout:
`cd /opt/agentlimit/spike`, keys loaded
(`set -a; . /root/.secrets/agentlimit.env; set +a`), venv `.venv-om`.
Fresh session ids per run — terminal-locked ids cannot be reused.

| # | OpenMinion block | Where exercised | What happened | Label |
|---|---|---|---|---|
| 1 | Agent loop (`Agent.run`, sync) | `integration_spike.py`, `governor_kill_test.py`, `multi_provider_kill_test.py` | SDK owned the loop and provider calls end-to-end; AgentLimit only observed/enforced from outside | VERIFIED |
| 2 | `@tool` decorator (`min_scope`, `dangerous`, `idempotent`) | `run_python_governed` in both spikes | Tool registered, schema sent to provider, handler dispatched by SDK on its own thread; bridge marshals to one backend event loop | VERIFIED |
| 3 | `forced_tools=["run_python_governed"]` | both spikes | Model forced to call the governed tool; `stats.tool_calls=1`, `tool_errors=0` in the accepted Phase 2 run | VERIFIED |
| 4 | `session_id` | both spikes | `result.session_id` echoed; ledger keyed per session; fresh id required per run (terminal lock) | VERIFIED |
| 5 | `run_state` | `integration_spike.py` | `completed` on the accepted run; run-1 (POWER_USER deny) also reported `completed` despite tool_errors=2 — see finding F1 | VERIFIED |
| 6 | `stats` | both spikes | `input_tokens`, `output_tokens`, `cache_read_tokens`, `llm_calls`, `tool_calls`, `tool_errors`, `duration_ms` observed (run-1: 51961/2555/7552/21/2/2/51721 ms). Stats available only at run end — the mid-run enforcement gap | VERIFIED |
| 7 | Cancellation (`cancel_event`) | `governor_kill_test.py` | `cancel_event.set()` after `manual_kill`; run returned in 0.2 s with `RuntimeError: Turn cancelled.`; in-flight sandbox exec killed (exit 137). Best-effort at SDK layer, guaranteed at sandbox layer | VERIFIED |
| 8 | `approval_callback` | both spikes | Per-call confirmation for WRITE_SAFE tool; callback returned True and the tool executed. Cannot override hard scope denies (F1) | VERIFIED |
| 9 | `min_scope` policy (WRITE_SAFE vs POWER_USER) | Phase 2 run 1 + source trace | POWER_USER hard-denied `missing_tool_scope` for the internal actor; approval cannot override (`modules/tool/sidecars.py:194`). DUPLICATE(#1225) | VERIFIED (behavior), DUPLICATE label |
| 10 | Provider presets (`openminion setup --provider …`) | Phase 1 (openai, ollama, custom-openai-compatible); multi-provider setup (openrouter, groq, custom for cohere) | Presets write cwd-local `.openminion/agents.json`; `--no-chat` saves without a provider request | VERIFIED (openai/ollama/custom); PENDING (openrouter/groq/cohere runs) |
| 11 | Custom OpenAI-compatible endpoint (`--base-url`, `--api-format`) | pollinations (Phase 1), Cohere route (multi-provider) | `providers.openai.base_url` override honored end-to-end (httpx POST logged to the custom host) | VERIFIED (pollinations); PENDING (Cohere) |
| 12 | `Agent(model=…)` per-run override | both spikes (`gpt-4o-mini`), multi-provider (per-provider models) | `override_model` passthrough (`api/agent.py:181-182`); provider stays the configured one | VERIFIED |
| 13 | Exceptions (`ProviderError`, `TurnTimeoutError`) | Phase 1 AUTH_ERROR runs; kill test | AUTH_ERROR surfaced with provider-masked key + request id; stopped, no retry loop | VERIFIED |
| 14 | cwd-local config + state | Phase 1 | Wrong cwd → unconfigured state; config at `.openminion/agents.json`, state at `.openminion/state/openminion.db` | VERIFIED |
| 15 | Default prompt overhead vs small tiers | Phase 1 pollinations `doctor --check-turn` | ~45 KB prompt → HTTP 413 on a 16 k-char free cap; retry amplification. DUPLICATE(#1074) | VERIFIED (observation), DUPLICATE label |

## Repro commands

Blocks 1–8 (baseline governed turn + headline kill), one command:

```bash
bash DEMO.sh repro-1
# or individually:
.venv-om/bin/python integration_spike.py repro-1 gpt-4o-mini
.venv-om/bin/python governor_kill_test.py repro-kill-1 gpt-4o-mini
```

Blocks 10–12 across three providers (PENDING until raw output is pasted):

```bash
mkdir -p mp/openrouter mp/groq mp/cohere
(cd mp/openrouter && ../../.venv-om/bin/openminion setup --provider openrouter \
  --model nvidia/nemotron-3-ultra-550b-a55b:free --no-chat)
(cd mp/groq && ../../.venv-om/bin/openminion setup --provider groq \
  --model llama-3.3-70b-versatile --no-chat)
(cd mp/cohere && ../../.venv-om/bin/openminion setup --provider custom-openai-compatible \
  --api-format openai-compatible --base-url https://api.cohere.ai/compatibility/v1 \
  --model command-a-plus-05-2026 --no-chat)
.venv-om/bin/python multi_provider_kill_test.py repro-mp-1
```

Block 9 (POWER_USER deny): the Phase 2 run-1 raw output is preserved in
`spike/PHASE2_REPORT.md` (session `p2-spike-1`, 6 approvals True,
`tool_errors: 2`, no container created). Source trace:
`modules/tool/registry/runtime.py:70-76`,
`modules/policy/runtime/security.py:520-540`,
`modules/tool/sidecars.py:187-200` (openminion 0.1.25).

Block 15 (413): Phase 1 `doctor --check-turn` against pollinations, raw
output in `spike/FINDINGS.md` §3.

## What we did NOT test (honesty boundary)

- OpenMinion handoffs / subagents / memory / MCP-published tools — out of
  scope for the governor integration.
- Streaming token/cost usage mid-run — the SDK does not expose it; this is
  the open pre-call-reservation architecture question
  (`spike/ARCHITECTURE_NOTE.md`), not a hidden failure.
- Autonomous ladder escalation driven by OpenMinion stats — see
  STRATEGY.md "the gap".
