# OpenMinion provider spike — FINDINGS (Cortensor Hackathon #5, Phase 1)

Date: 2026-12-16. VERIFY-ONLY + ADDITIVE-ONLY engagement. No existing repo file
was modified; no system packages installed; the running agentlimit service was
not touched. Every claim below was actually run (commands included).

## 0. Environment split (important)

- Assistant shell = Windows 10 dev machine, repo
  `C:\Users\Mega Providers\Downloads\agentlimit-hetzner`, branch
  `cortensor-openminion` (tag `pre-openminion` at af0fc40). Python 3.13.15 only;
  **no python3.11 on Windows** (`py -0p` lists only 3.13). No /dev/kvm, no local
  systemd unit.
- Running service = Hetzner VPS `root@178.104.48.216` (Ubuntu 22.04.5, kernel
  5.15.0-164, **NO KVM**, Python 3.11.18 via deadsnakes). `agentlimit.service`
  active (running), uvicorn on 127.0.0.1:8020, nginx via
  `agentlimit.178-104-48-216.sslip.io`. This repo is the **Hetzner/Docker
  edition** (runtime_class `hardened_docker_shared_kernel`,
  `HardenedDockerRuntime`); there is no Vultr/microVM code here.
- Consequence: python3.11-dependent spike steps run either on the VPS or in a
  local python:3.11 container (see §4).

## 1. Baseline verification (STEP 2)

- `python -m pytest backend/tests -q -rs` (Windows, Docker Desktop 29.10.1
  running): **162 passed in 52.98s, 0 failed, 0 skipped** — confirms the
  previously reported 162/162.
- `python backend/scripts/day1_gate.py --dev`: **GATE PASS (17 checks, 1
  warning)** — WARN llm_health: local ollama/llama3.2 timed out on the 1-token
  health ping (cold model; dev-profile warning by design).
- VPS `day1_gate.py --prod` (as agentlimit via sg docker): **GATE FAIL, exit 1**
  — single FAIL: `llm_health: openai/gpt-4o-mini: config: LLM_API_KEY is
  required for provider 'openai'`. This is the pending P16 human-key step
  (operator has not filled LLM_API_KEY yet). Reported, NOT fixed (rule 4).
  All other 16 checks PASS incl. cgroup_controllers and docker 29.10.2.

## 2. OpenMinion install (STEP 4) — VERIFIED

- VPS: `/opt/agentlimit/spike/.venv-om` created with `python3.11 -m venv`;
  `pip install openminion==0.1.25` succeeded (deps incl. SQLAlchemy 2.1.10,
  alembic, cryptography 51.0.1, httpx 0.29.0, pydantic 2.14.4, typer, rich,
  sophiagraph, graphfakos). Import check printed `SDK ready`; `openminion
  --version` → `0.1.25`. Service venv untouched.
- Windows container `om-spike` (python:3.11-slim, spike dir mounted :ro):
  isolated venv `/tmp/om`, same pin. Setup script `spike/container_setup.sh`.

## 3. Provider path (b) pollinations — FAILED (provider-side)

Credentials inventory (NAMES only): Windows env key-ish names = ACCESS_TOKEN,
CCKEY (neither is an LLM provider key). VPS /etc/agentlimit/.env names include
LLM_API_KEY but the value is EMPTY (gate FAIL proves it). No ~/.openminion.
→ path (a) unavailable; no hosted key exists on either box.

Commands (VPS, cwd /opt/agentlimit/spike):
```
.venv-om/bin/openminion setup --provider custom-openai-compatible \
  --base-url https://text.pollinations.ai/openai --model openai \
  --api-format openai-compatible --no-chat
.venv-om/bin/openminion doctor --check-turn
.venv-om/bin/python probe_pollinations.py <model>   # direct httpx, no SDK
.venv-om/bin/python tool_spike.py <session> <model>
```

Observed facts:
1. No `pollinations` preset exists in 0.1.25; `custom-openai-compatible` is the
   route. `setup --no-chat` saves config but makes NO provider request.
2. `doctor --check-turn` → FAIL agent.turn_smoke: **HTTP 413** "Prompt too long
   for the free Classic API: 16,000 characters max (about 4,000 tokens),
   counting messages and tools". The default OpenMinion agent prompt + tool
   schemas exceed the free tier. (27 checks: ok=23 warn=3 fail=1.)
3. `GET https://text.pollinations.ai/models` lists exactly ONE anonymous-tier
   model: `openai-fast` ("GPT-6 Luna, no reasoning (Azure)", tools:true),
   aliases: openai, gpt-oss, gpt-oss-20b, ovh-reasoning.
4. **Provider alias bug (direct probe, no SDK involved):**
   - model=`openai-fast` → 400 `Invalid model or alias: "openai/gpt-6-luna:classic"`
   - model=`ovh-reasoning` → same 400
   - model=`openai` → **200 OK** (response model `gpt-6-luna-classic`, content "ok")
   The provider's own advertised name and most aliases are rejected by its
   router; only the primary alias worked, and only intermittently.
5. SDK model handling: `Agent(model=None)` (config model=openai) still sent the
   invalid canonical form → 400. Explicit `Agent(model="openai")` once reached
   the provider (HTTP **402** rate-limit, i.e. model accepted), then later
   identical runs → 400 canonical again. Non-deterministic across attempts.
   `_resolve_model` in the SDK is a passthrough; the invalid string is produced
   provider-side (grep of the whole venv finds no "gpt-6-luna"/":classic").
6. Free tier rate limit: **1 reply every 45 seconds per network** (HTTP 402,
   "Retry after 24s"). A forced-tool turn needs >= 2 provider replies, so a
   completed tool turn within timeout_seconds=120 is impractical on the
   zero-key tier even when alias resolution works.
7. Verdict: path (b) FAILED for the STEP 6 acceptance (no completed tool turn
   observed). Root causes are provider-side (alias instability + rate limit),
   plus the SDK's 16k-char prompt overhead on the free tier.

## 4. Provider path (c) local ollama qwen2.5:7b — IN PROGRESS

- Windows ollama already installed (user-approved 2026-12-15; llama3.2 present).
  `ollama pull qwen2.5:7b` started (4.7 GB; ~1.6-3 MB/s; ETA ~30 min at check
  time). NOT a 1.5B model, per task.
- Attempted SSH reverse tunnel (VPS 11434 → Windows ollama) was **BLOCKED by
  the assistant's auto-mode policy** (exposing local ollama to a public IP
  without explicit user authorization). Not circumvented.
- Safer alternative in use: local Docker container `om-spike`
  (python:3.11-slim), openminion in isolated `/tmp/om` venv, ollama preset
  base_url patched to `http://host.docker.internal:11434`
  (`spike/patch_ollama_baseurl.py`). Nothing exposed beyond the host.
- VPS spike config was also switched to the ollama preset
  (`setup --provider ollama --model qwen2.5:7b --no-chat`) but the VPS has no
  ollama and no tunnel → VPS-side (c) is blocked; the container is the live
  path.
- Container setup COMPLETED: openminion 0.1.25 in /tmp/om, ollama preset
  configured, base_url patched, `SDK ready in container`, CLI 0.1.25.
- Connectivity VERIFIED: `docker exec om-spike /tmp/om/bin/python -c "httpx.get
  ('http://host.docker.internal:11434/api/tags')"` → 200, models
  ['llama3.2:latest'] (qwen2.5:7b still downloading at that point).

## 5. SDK interface facts (for the integration phase)

- `Agent.__init__(*, instructions=None, output_type=None, runtime=None,
  config_path=None, agent_id=None, model=None, tools=None, forced_tools=None,
  handoffs=None, name=None, session_id=None, subagent_context=None,
  delegated_memory_request=None)`
- `Agent.run(message, *, session_id=None, thread_id=None, timeout_seconds=None,
  approval_callback=None, cancel_event=None) -> AgentRunResult` — **SYNC, not
  async** (inspect.iscoroutinefunction → False).
- `tool(func=None, *, name=None, description=None, min_scope=None,
  dangerous=False, idempotent=False, tags=(), capabilities=())`
- `AgentRunResult` class attrs: id, run_id, run_state, session_id, thread_id
  (text/stats are instance-level; spike prints them via getattr).
- Config is cwd-local `.openminion/agents.json` + `.openminion/state/openminion.db`.
- `forced_tools` takes tool NAME strings.
- Exceptions importable from top level: `ProviderError`, `TurnTimeoutError`.

## 6. Harness quirks (not product bugs)

- Windows cmd.exe mangles nested double quotes inside `ssh "..."` commands
  (pipe chars leak to cmd). Workaround: additive helper .py files scp'd to the
  target instead of inline python -c with quotes.
- `docker exec` without -d dies with the parent shell timeout; long container
  setups must run detached (`docker exec -d ... > log 2>&1`) and be polled.
- Container pip downloads share bandwidth with the ollama pull → intermittent
  "Connection interrupted while downloading" + auto-resume.

## 7. Path (c) outcome — FAILED (disk full; RAM also insufficient)

- `ollama pull qwen2.5:7b` (Windows, background) progressed to **60%
  (2.8 GB/4.7 GB)** then exited 1:
  `Error: max retries exceeded: write C:\Users\Mega Providers\.ollama\models\
  blobs\sha256-2bada8a74506...-partial: There is not enough space on the disk.`
- `Get-PSDrive C`: **Free = 0 bytes** (Used 126,090,231,808). The partial blob
  file is 4.36 GB (preallocated; resumable — a later `ollama pull` resumes).
- PowerShell CIM: **RAM total 7.6 GB, free 0.8 GB** — even with the model
  downloaded, qwen2.5:7b Q4_K_M (~5-6 GB resident) cannot load alongside
  Docker Desktop + ollama + system on this host.
- No user files deleted, no processes killed, no services stopped (rules 1-3).
  The partial blob was left in place (deleting it would free ~4.4 GB but is a
  destructive change outside the verify-only mandate).
- Container `om-spike` left running (sleep infinity; negligible footprint) with
  the isolated venv ready; VPS `spike/.venv-om` likewise. Watcher task stopped.

## 8. FINAL VERDICT (Phase 1 go/no-go)

**NO-GO at this time — no provider produced a completed tool turn.**

- (a) hosted key: unavailable (no LLM provider key exists on either box;
  NAMES-only inventory: Windows ACCESS_TOKEN/CCKEY, VPS LLM_API_KEY empty).
- (b) pollinations zero-key: FAILED — provider-side alias instability
  (intermittent 400 on its own advertised names), 1 reply/45s free-tier limit,
  16k-char prompt cap vs OpenMinion's default prompt+tools overhead.
- (c) local ollama qwen2.5:7b: FAILED — pull died at 60% (C: 0 bytes free);
  host RAM (0.8 GB free / 7.6 GB) independently insufficient for a 7B model.

Unblock options (user decision, none executed):
1. Free disk space on C: (the 4.36 GB resumable partial blob is the biggest
   single reclaimable item) AND free/close ~6 GB RAM (or add RAM), then re-run
   `ollama pull qwen2.5:7b` + the container spike.
2. Provide a hosted tool-capable API key on the box (path a) — operator fills
   it personally; never in chat.
3. Run path (c) on a bigger machine (the VPS has no ollama; installing it there
   would be a system change outside this mandate).
4. Retry pollinations later (alias bug is intermittent) — but the 45s/reply
   limit still makes a 2-reply tool turn within 120 s marginal.

Repro for the acceptance attempt once unblocked (container):
```
docker exec om-spike bash -c "cd /tmp/work && /tmp/om/bin/openminion doctor --check-turn"
docker exec om-spike bash -c "cd /tmp/work && /tmp/om/bin/python /spike/tool_spike.py spike-run-1 qwen2.5:7b"
docker exec om-spike bash -c "cd /tmp/work && /tmp/om/bin/python /spike/tool_spike.py spike-run-2 qwen2.5:7b"
```

---

## 9. OPERATOR DECISION (2026-12-16, later prompt) — ollama path CANCELLED

"No model weights on this host, ever. AgentLimit is a governor, not an
inference host. The operator supplies their own provider credentials (BYOK)."
See spike/ARCHITECTURE_NOTE.md for the constraint + the Phase-2 open question
(pre-call reservation/revocation: proxy vs turn-level control).

Executed cleanup (VERIFIED):
- Pull process had already exited 1 (disk-full error, §7); nothing to abort.
- Deleted ONLY the 17 partial blobs matching
  `sha256-2bada8a74506*partial*` in `C:\Users\Mega Providers\.ollama\models\blobs`
  (PowerShell Remove-Item). Before: C: Free = 0 bytes. After: Free =
  3,579,912,192 bytes (**3.33 GB reclaimed**). Remaining `*partial*` files: 0.
  Nothing else deleted; no processes killed; no services stopped.
- VPS unharmed (VERIFIED): `df -h /` → 38G total, 28G avail; `free -h` →
  3.7Gi total / 2.8Gi available; `systemctl is-active agentlimit` → active;
  nginx → active; Host-routed /health → HTTP 200. No ollama installed/started
  on the VPS (never was).
- Repo hygiene (VERIFIED): `git status --porcelain` → only `?? spike/`;
  `git check-ignore .env backend/.master.key` → both ignored. No key material
  in the repo.

## 10. OpenAI BYOK path — BLOCKED on placeholder key (FAILED, reported not fixed)

- Key presence by NAME only: Windows process env → no OPENAI* names. VPS →
  `OPENAI_API_KEY` referenced in `/root/.bashrc` (below the non-interactive
  guard; `bash -lc` count 0, `bash -ic` count 1). Not in /etc/environment,
  service env, or /etc/agentlimit/.env. Value never printed.
- `openminion setup --provider openai --model gpt-4o-mini --no-chat` →
  "Configuration saved ... (provider: OpenAI)". Model chosen: **gpt-4o-mini**
  (small, tool-capable, low spend).
- `openminion doctor --check-turn` ran (exit 0; security rows OK/WARN; the
  turn-smoke verdict line was cut by tail — superseded by the direct spike
  result below).
- `tool_spike.py spike-run-1 gpt-4o-mini` → **ProviderError: AUTH_ERROR ...
  Incorrect API key provided: sk-yahan**********-key** (provider-masked;
  req_acea753694164babb64c5c31c4fb1fc4). The placed key is a PLACEHOLDER.
  Acceptance runs stopped per the secret-hygiene rule; second run not attempted
  (same invalid key). OPERATOR ACTION NEEDED: place a real OPENAI_API_KEY.

### Acceptance retry with operator-loaded key (later prompt, 2026-12-16)

- Key extracted from /root/.bashrc export line into spike/.env.local
  (chmod 600; gitignored via .git/info/exclude; value never printed), loaded
  `set -a; . ./.env.local; set +a` in the SAME shell as doctor + spike.
- Presence check (operator criteria): `OK 22`. **len=22 matches OpenAI's mask
  sk-yahan(8) + **********(10) + -key(4) = 22** → still the same dummy key;
  it passes the string check only because the middle chars lack the word
  "placeholder". Real OpenAI keys are ~51/~164 chars.
- Config cache check: all api_key fields len=0 → nothing cached; no re-setup
  needed.
- `doctor --check-turn`: **FAIL (ok=23 warn=3 fail=1)**; agent.turn_smoke
  AUTH_ERROR "Incorrect API key provided: sk-yahan**********-key",
  req_3240a1a55e6949199fa269159b94a7e6.
- `tool_spike.py spike-run-1 gpt-4o-mini`: **ProviderError AUTH_ERROR**, same
  masked key, req_33d7f572b32d4bc89aa11415c2916438, exit 1.
- Run 2 NOT executed (no-retry instruction). ACCEPTANCE NOT MET: no
  run_state=completed, no stats.tool_calls observed. STOPPED.

## 11. Capability check for Phase 2 (read-only, VERIFIED)

**Custom base_url for the openai provider: SUPPORTED.**
- Config schema: `base/config/providers.py:10` —
  `base_url: str = "https://api.openai.com/v1"` (OpenAI provider config class).
- Runtime read: `modules/llm/providers/openai/adapter.py:577` —
  `base_url = str(config.get("base_url") or self.default_base_url).rstrip("/")`;
  request URL built at `:658` — `f"{base_url}/chat/completions"` (same pattern
  at :864/:928; /models at :955/:957). Default at :547.
- Config key: `providers.openai.base_url` in `.openminion/agents.json`.
- Functional proof this session: the custom-openai-compatible preset wrote
  `providers.openai.base_url = https://text.pollinations.ai/openai` and httpx
  logged `POST https://text.pollinations.ai/openai/chat/completions` — the
  override took effect end-to-end. CLI `setup --base-url` exists for custom
  presets. → A local OpenAI-compatible proxy (AgentLimit gateway) is feasible.

**Per-run model override: SUPPORTED (plain model string).**
- `api/agent.py:181-182` — `if self.model: payload["override_model"] = self.model`.
- Ingress passthrough: `services/runtime/ingress/requests.py:355-364` copies
  `override_provider`, `override_model`, `override_system_prompt`,
  `override_thinking` into request meta.
- **`model="provider:model"` colon syntax: NOT FOUND** in the inspected files
  (no split/partition(":") in api/agent.py, modules/llm/model_connections.py,
  api/core/profiles.py; override_model is opaque text). Provider+model
  overriding appears to use the SEPARATE `override_provider` / `override_model`
  fields instead. Scope-limited claim: absence in inspected files only.

## 12. Finding labels (hygiene rule — revised after direct tracker checks)

Tracker: https://github.com/openminion/openminion (operator-corrected; the
earlier web search hit pollinations — wrong project).

| Finding | Label |
|---|---|
| Prompt-size / HTTP 413 (default SDK prompt vs small free-tier cap) | **DUPLICATE(#1074) — CONFIRMED** by direct fetch. Issue title: "[0.1.25] A one-line turn ships a ~45 KB (~11k-token) prompt and is retried 7x in the field (9x on current source) against an 8k TPM tier, failing with a truncated HTTP 413" (open, bug/area:providers). Nuance: #1074 attributes overhead mainly to the ~16.9k-char runtime-grounding block (tool contract ~1.3 KB), and documents 7-9x retry amplification — matches the 4x 413 retries in our doctor log. |
| Pollinations intermittent 400 on its own model names ("openai/gpt-6-luna:classic") | **ORIGINAL** — tracker searched (`is:issue gpt-6-luna`, `is:issue "Invalid model or alias"`): 0 results both. Provider-side bug, not an openminion item. |
| Pollinations 402 rate limit 1 reply/45s/network | **UNCONFIRMED** (vs tracker; directly observed, provider message) |
| qwen2.5:7b pull failure: C: 0 bytes free | **UNCONFIRMED** (vs tracker; observed error + Get-PSDrive) |
| Host RAM 7.6 GB / 0.8 GB free insufficient for 7B | **UNCONFIRMED** (vs tracker; CIM check; load never attempted) |
| Reverse tunnel policy-blocked; container workaround | **UNCONFIRMED** (vs tracker; policy denial + verified connectivity) |
| Agent.run sync; forced_tools names; config cwd-local | **UNCONFIRMED** (vs tracker; inspect-verified) |
| openai provider base_url override supported | **UNCONFIRMED** (vs tracker; code file:line + functional proof) |
| provider:model colon syntax not found | **UNCONFIRMED** (vs tracker; absence in inspected files) |
| OPENAI_API_KEY placeholder → AUTH_ERROR (both attempts) | **UNCONFIRMED** (vs tracker; provider-masked errors + request IDs captured) |
| Baseline 162/162 | DUPLICATE(prior session report) — re-VERIFIED by actual run |
| cmd.exe nested-quote mangling; docker exec -d for long setups | **UNCONFIRMED** (vs tracker; harness quirks, observed) |

"UNCONFIRMED" here = originality not checked against the tracker (per the
operator's hygiene rule); the observations themselves remain VERIFIED with
commands + output in the sections above.

## 13. Final state (Phase 1 close)

- Acceptance: NOT MET — blocked on a real OPENAI_API_KEY (current one is a
  22-char placeholder; exact AUTH_ERROR messages + request IDs in §10).
- No retry loops performed. No existing files edited. No system installs.
  Service untouched (active, health 200). Secrets never printed.
- Deliverables: spike/PHASE1_REPORT.md (full A-F), spike/ARCHITECTURE_NOTE.md,
  this FINDINGS.md, tool_spike.py + helpers. Committed on cortensor-openminion.
- STOPPED per operator instruction ("Nothing further tonight").

## 14. Phase 2/3 additions (2026-12-17)

- [DUPLICATE(#1225)] POWER_USER hard-deny despite approval. Observed on 0.1.25
  (Phase 2 run 1, p2-spike-1): `@tool(min_scope="POWER_USER")` +
  `approval_callback` returning True → tool never executed, `tool_errors: 2`,
  run_state `completed`, model answered by manual math. Root cause VERIFIED in
  0.1.25 source: `modules/tool/registry/runtime.py:70-76` (`policy_for`) adds
  `tool.execute.elevated` to required scopes for POWER_USER/UI_AUTOMATION;
  `modules/policy/runtime/security.py:520-540` (`default_internal_actor`) holds
  `tool.execute` but not the elevated scope → hard `missing_tool_scope` DENY;
  `modules/tool/sidecars.py:194`
  (`maybe_allow_denied_call_with_operator_approval`) lets approval override
  ONLY require_approval decisions, never hard scope denies. No Agent-API
  config grants the elevated scope. CONFIRMED on tracker 2026-12-17 by direct
  fetch of https://github.com/openminion/openminion/issues/1225 (open,
  `area:approvals` / `status:maintainer-investigation`, opened 2026-12-16
  against 0.1.26/0.1.27): same signature — approval True, `missing_tool_scope`,
  run `completed`; maintainer position: confirmation ≠ scope authorization, no
  scope-grant API approved. NOT ORIGINAL. Note: #1225 flags that apps
  relabeling exec tools WRITE_SAFE "understate risk"; our mitigation is that
  the real boundary is the HardenedDockerRuntime sandbox (network=none,
  read-only rootfs, cap_drop=ALL, seccomp, nobody) + per-call confirmation +
  signed ledger, and the relabeling is documented, not hidden.
- [ORIGINAL] Terminal-lock: AgentLimit's EvidenceLedger refuses to reuse a
  terminal session_id. Current source (re-read 2026-12-17 after a mid-session
  update of backend/evidence/ledger.py): `LedgerError(Exception)` at line 33;
  `append` raises `LedgerError("session ... is terminal; cannot append
  '<event_type>'")` at lines 108-109 once a TERMINAL_EVENTS record exists
  (only `termination_verification` is allowed post-terminal). An earlier
  revision raised ValueError; the citation here supersedes it. LIVE evidence
  REPORTED by operator (p3-kill-1 run, 2026-12-17): the post-kill `usage`
  probe was blocked with exactly `LedgerError: session p3-kill-1 is terminal;
  cannot append 'usage'` — the lock works; the test harness crashed because
  it caught ValueError (wrong class). FIXED in spike/governor_kill_test.py:
  probe now catches LedgerError and reports
  `terminal_lock_blocked_post_kill_write`; governor is stopped BEFORE the
  terminal append (production finish() convention) so sample ticks cannot
  race post-terminal writes. This is AgentLimit backend behavior, not an
  OpenMinion issue — tracker check not applicable.
- [REPORTED — partial, rerun pending] Cancellation semantics of governor kill
  + `cancel_event` vs an in-flight OpenMinion run. Operator-reported p3-kill-1
  output (2026-12-17): `[manual_kill] level=KILL applied=True verified=True
  cgroup_gone=True`; `[cancel] run_returned=True cancel_event_was_set=True`;
  `[ledger] 34 records: hash chain + Ed25519 signatures OK`. p3-kill-2 rerun
  (operator-reported): `[PASS] run_stopped_after_kill`;
  `[FAIL] no_exec_after_kill` with `exec_count_at_kill=0 exec_count_now=1
  refused_after_kill=0`. Diagnosis (VERIFIED in harness source): the FAIL was
  a harness measurement bug, NOT a governance failure — exec_count counts
  COMPLETIONS, and the kill-interrupted in-flight exec completes after the
  kill (0 -> 1); no new execution was attempted (refused=0 because the
  cancelled run never asked again). FIXED: bridge now tracks exec STARTS
  (exec_started, incremented before exec_code); the check compares
  starts-at-kill vs starts-now, so it still FAILs on a genuine post-kill
  execution but not on the interrupted one. Neither auto-pass nor a
  trivially-true refused>=0 check was used — the assertion keeps its teeth.
  Kill→return latency, run_state/stats and the full 8-check verdict pending
  from the p3-kill-3 rerun. No governance discrepancy observed so far —
  nothing faked, nothing claimed VERIFIED beyond operator pastes.
