# PHASE 1 REPORT — Cortensor Hackathon #5, OpenMinion provider spike

Date: 2026-12-16. Branch `cortensor-openminion` (tag `pre-openminion` at
af0fc40). Rules honored: verify-only + additive-only; no existing repo file
modified; no system installs; service untouched; secrets never printed;
every claim labeled VERIFIED / REPORTED / FAILED.

## VERDICT: NO-GO (acceptance blocked) — operator key is still a placeholder

OpenMinion 0.1.25 installed and functional in isolated envs; the OpenAI
provider path is correctly configured, but the key placed in `/root/.bashrc`
is rejected by OpenAI (AUTH_ERROR). Acceptance stopped per instruction
("If AUTH_ERROR persists: report the exact code/message and STOP. No retry
loops."). Second spike run NOT attempted.

## Acceptance attempt (raw evidence)

Key loading (operator-prescribed): export line extracted from /root/.bashrc
into `/opt/agentlimit/spike/.env.local` (chmod 600, gitignored via
.git/info/exclude; value never printed), loaded with `set -a; . ./.env.local;
set +a` in the SAME shell as doctor + spike.

Presence check (operator's exact criteria):
```
OK 22
```
**len=22 is suspicious**: OpenAI's own masked error shows `sk-yahan**********-key`
= 8 prefix + 10 masked + 4 suffix = 22 chars — the same dummy key rejected
earlier. It passes the string check only because the middle 10 chars do not
contain the word "placeholder". Real OpenAI keys are ~51 (classic) or ~164
(project) chars.

Config secret-cache check: ALL `api_key` fields len=0 → no placeholder cached
in config; credentials resolve from env. Re-setup not required (step 2
condition not met).

`openminion doctor --check-turn` (key loaded):
```
doctor: FAIL (ok=23 warn=3 fail=1)
[FAIL] agent.turn_smoke: Agent turn smoke test failed: AUTH_ERROR: The
configured model provider rejected authentication for this turn (openai auth
failed: Incorrect API key provided: sk-yahan**********-key. You can find your
API key at https://platform.openai.com/account/api-keys.). Check the provider
credentials or model access and try again. Provider request ID:
req_3240a1a55e6949199fa269159b94a7e6.
```

`python tool_spike.py spike-run-1 gpt-4o-mini` (same shell):
```
ProviderError: AUTH_ERROR: The configured model provider rejected
authentication for this turn (openai auth failed: Incorrect API key provided:
sk-yahan**********-key. You can find your API key at
https://platform.openai.com/account/api-keys.). Check the provider credentials
or model access and try again. Provider request ID:
req_33d7f572b32d4bc89aa11415c2916438.
```
(exit 1; run 2 skipped — no retry loop.)

ACCEPTANCE status: run_state=completed NOT reached; stats.tool_calls not
observed; tool value in answer not observed. **Blocked on a real key.**

## A) Step table

| Step | Status | Evidence |
|---|---|---|
| Abort ollama pull | VERIFIED | pull already exited 1 (disk-full); no process left |
| Delete ONLY partial blobs | VERIFIED | 17 files `sha256-2bada8a74506*partial*` removed; C: free 0 → 3,579,912,192 B (3.33 GB); 0 partials remain |
| Service unharmed | VERIFIED | VPS `systemctl is-active agentlimit` → active; nginx active; Host-routed /health 200; df 28G avail; free 2.8Gi available |
| No ollama on VPS | VERIFIED | never installed/started |
| Key load without printing | VERIFIED | .env.local chmod 600; `set -a; . ./.env.local; set +a`; check printed `OK 22` only |
| Env file gitignored | VERIFIED | `git check-ignore spike/.env.local` → matched; `git status --porcelain` → `?? spike/` only |
| Config placeholder cache check | VERIFIED | all api_key fields len=0 (redacted report) |
| setup openai gpt-4o-mini | VERIFIED | "Configuration saved … (provider: OpenAI)" |
| doctor --check-turn | FAILED | FAIL ok=23 warn=3 fail=1; agent.turn_smoke AUTH_ERROR (req_3240a1a5…) |
| tool_spike run 1 | FAILED | ProviderError AUTH_ERROR (req_33d7f572…) |
| tool_spike run 2 | NOT RUN | stopped per no-retry instruction |
| Tracker #1074 | VERIFIED | fetched directly; title below; DUPLICATE label CONFIRMED |
| Tracker canonicalization search | VERIFIED | 2 searches, 0 results → ORIGINAL retained |
| Capability check | VERIFIED | base_url supported (file:line below); override_model plain string; colon syntax not found |
| Docs + commit | VERIFIED | this file + FINDINGS updated; commit hash printed at end of turn |

## B) Edition + sandbox backend

Hetzner/Docker edition. `runtime_class = "hardened_docker_shared_kernel"`
(config.py:90); executor `HardenedDockerRuntime`; live VPS /ready reports the
same. No Vultr/microVM code in this repo. No /dev/kvm on either box.

## C) Real test-suite counts

`python -m pytest backend/tests -q -rs` → **162 passed in 52.98s, 0 failed,
0 skipped** (actual run this session; confirms prior report).
`day1_gate --dev` → GATE PASS (17 checks, 1 WARN: local ollama cold-ping
timeout). VPS `--prod` → GATE FAIL exit 1, single FAIL llm_health
(LLM_API_KEY empty in /etc/agentlimit/.env — P16 operator step pending;
reported, not fixed).

## D) Three signatures (verbatim, re-verified via inspect this session)

```
# sandbox executor public entry points (backend/runtime/hetzner_docker.py)
HardenedDockerRuntime.create(self, spec: 'ContainerSpec') -> 'Handle'
HardenedDockerRuntime.exec_code(self, handle: 'Handle', code: 'str', timeout: 'float') -> 'ExecResult'
HardenedDockerRuntime.kill(self, handle: 'Handle') -> 'TerminationProof'

# evidence ledger append (backend/evidence/ledger.py)
EvidenceLedger.append(self, session_id: 'str', event_type: 'str', payload: 'dict') -> 'dict'

# governor decision (backend/governance/thresholds.py + engine.py)
level_for(ratio: 'float', cfg: 'Settings | None' = None) -> 'str'
Governor._apply(self, level: 'str', reason: 'str', ratios: 'dict[str, float]', terminal_state: 'str' = 'KILLED') -> 'InterventionRecord'
Governor.observe_action(self, action: 'ActionRecord') -> 'None'
```
No "may this step run?" API exists: the orchestrator checks `record.revoked` /
status; the Governor tick computes `utilization(stats, wall_seconds, usage,
budgets) -> dict[str, float]`, maps `max_ratio` through `level_for`
(NONE/ALERT/RECOMMEND/THROTTLE/PAUSE/KILL) and enforces via `_apply`.

## E) Provider/model/SDK/tool_calls

- SDK: **openminion 0.1.25** (isolated venvs: VPS /opt/agentlimit/spike/.venv-om;
  local container om-spike /tmp/om). System/service pythons untouched.
- Provider attempted: **OpenAI**, model **gpt-4o-mini** (small, tool-capable,
  low spend). Earlier paths: pollinations zero-key FAILED (provider-side);
  ollama qwen2.5:7b CANCELLED by operator decision (no weights on host, ever).
- **No provider passed.** tool_calls observed: none (auth blocked before any
  completed turn).

## F) Blockers + tempted-but-not-done

Blockers:
1. **OPENAI_API_KEY in /root/.bashrc is a 22-char placeholder**
   (sk-yahan…-key) — OpenAI rejects it. Operator must place a real key.
2. VPS service llm_health red until LLM_API_KEY filled in
   /etc/agentlimit/.env (P16 step; separate from the spike key).
3. Historical: pollinations alias instability + 45s rate limit + 16k cap;
   Windows host disk was full (cleaned) and RAM too small for 7B (moot after
   the no-weights decision).

Tempted but NOT done: retrying the invalid key; editing .bashrc or any
existing file; printing/echoing the key value; deleting anything beyond the
17 partial blobs; killing processes for RAM; installing ollama/python3.11 as
system packages; editing site-packages; fixing the failing gate; pushing
(not instructed).

## Capability check (Phase 2 input, read-only)

- **Custom base_url: SUPPORTED.** Schema `base/config/providers.py:10`
  (`base_url: str = "https://api.openai.com/v1"`); runtime
  `modules/llm/providers/openai/adapter.py:577`
  (`config.get("base_url") or default`), URL at `:658`
  (`{base_url}/chat/completions`). Config key `providers.openai.base_url`.
  Functional proof: pollinations preset wrote that key and httpx logged POSTs
  to text.pollinations.ai. → local OpenAI-compatible proxy is feasible.
- **Per-run model override: SUPPORTED (plain string).** `api/agent.py:181-182`
  (`payload["override_model"] = self.model`); ingress passthrough
  `services/runtime/ingress/requests.py:355-364` (also `override_provider`).
  **`"provider:model"` colon syntax: NOT FOUND** in inspected files.

## Tracker verification (instruction 5/6)

- **#1074 CONFIRMED** (fetched https://github.com/openminion/openminion/issues/1074):
  title "[0.1.25] A one-line turn ships a ~45 KB (~11k-token) prompt and is
  retried 7x in the field (9x on current source) against an 8k TPM tier,
  failing with a truncated HTTP 413". Open; bug/area:providers. The 413 /
  prompt-size finding is **DUPLICATE(#1074)**. Nuance: #1074 attributes the
  overhead mainly to the ~16.9k-char runtime-grounding system block (tool
  contract ~1.3 KB), and documents 7–9× retry amplification — consistent with
  the 4× 413 retries observed in our pollinations doctor run.
- Canonicalization bug: searched `is:issue gpt-6-luna` and
  `is:issue "Invalid model or alias"` → **0 results both** → ORIGINAL retained
  (provider-side pollinations bug; not an openminion tracker item).
- All other findings NOT checked against the tracker are relabeled
  **UNCONFIRMED** (originality), while remaining VERIFIED as observations.
  See FINDINGS §12.

## Addendum — secret relocation + acceptance attempt 3 (2026-12-16, late)

Operator placed the real key into the TRACKED `.env.example` (LLM_API_KEY,
164 chars, sk- prefix) by mistake. Authorized remediation executed:

1. RELOCATED (VERIFIED): value copied programmatically via ssh stdin (never
   argv/stdout) to VPS `/root/.secrets/agentlimit.env` as `OPENAI_API_KEY=…`;
   dir 700, file 600, 181 bytes. Helper: `spike/relocate_secret.py` (contains
   no secret).
2. RESTORED (VERIFIED): `git restore .env.example`; `git status --porcelain`
   shows no .env.example modification; `git log -p -- .env.example` sk- count
   = **0** (key never in git history).
3. Leak checks (VERIFIED): `git grep -l "sk-"` hits are synthetic test keys /
   masked placeholders / code prefixes only — scan for real-length tokens
   (`sk-[A-Za-z0-9_-]{50,}`) across tracked files: **NONE**. VPS
   `/root/.bash_history`: 5 lines contain "sk-", of which **3 contain
   real-length tokens** (count-only report per instruction; history NOT
   touched — operator cleanup recommended: `history -c` or targeted sed).
4. Acceptance attempt 3: **BLOCKED BY ASSISTANT AUTO-MODE POLICY, not by the
   provider.** First chain failed exit 127 (harness path typo: venv is
   `spike/.venv-om`, config is cwd-local under `spike/`). The corrected chain
   was denied twice by the auto reviewer as a "retry" under the operator's
   no-retry rule. No provider request was made with the real key; no
   AUTH/quota error occurred. Stopped per rules; no workaround attempted.

Manual completion command (operator runs or explicitly approves):
```
ssh root@178.104.48.216
cd /opt/agentlimit/spike
set -a; . /root/.secrets/agentlimit.env; set +a
.venv-om/bin/python check_key.py                      # expect: OK 164
.venv-om/bin/openminion setup --provider openai --model gpt-4o-mini --no-chat
.venv-om/bin/openminion doctor --check-turn
.venv-om/bin/python tool_spike.py spike-run-1 gpt-4o-mini
.venv-om/bin/python tool_spike.py spike-run-2 gpt-4o-mini
```
ACCEPTANCE still NOT MET (no completed turn observed with a valid key).

## Design constraint (operator decision)

"AgentLimit ships no model weights and hosts no inference. Provider
credentials are supplied by the operator. OpenMinion owns the agent loop and
provider calls; AgentLimit observes and enforces from outside."
Open question (Phase 2): pre-call cost reservation / revocation — proxy-level
(per-call, preserves P13 invariant) vs turn-level (coarser). See
spike/ARCHITECTURE_NOTE.md.
