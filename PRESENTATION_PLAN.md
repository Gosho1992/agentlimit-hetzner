# PRESENTATION PLAN — recorded terminal video (1–5 min, no frontend, no live demo)

Target length: **4:30**. Lead with the KILL, not the ledger. Terminal only.
Every command below runs on the VPS in `/opt/agentlimit/spike` with the
spike venv. Tags shown (`video-kill-1`, `video-1`, …) are FRESH session ids;
for every retake bump the number (terminal-locked ids cannot be reused —
that lock is itself a feature, but it will fail a retake on camera).

## Pre-recording checklist (off camera)

1. Keys loaded in the recording shell (never show the values, never `cat`
   the secrets file, never show shell history — it contains residual tokens):
   `set -a; . /root/.secrets/agentlimit.env; set +a` then
   `.venv-om/bin/python check_key.py` → expect `OK <len>`.
2. Multi-provider test ALREADY RUN with raw output saved:
   `.venv-om/bin/python multi_provider_kill_test.py video-mp-1 > mp-video.log 2>&1`
   (segment 3 shows this log; a live 3-provider run is too long for 5 min).
3. Dry run everything once with `dryrun-*` tags. Confirm provider health.
4. Fresh terminal, large font (≥18 pt), dark background, `clear` before
   recording. Record at 1080p. No editor, no browser, no frontend.
5. Docker image `python:3.11-alpine` present; `agentlimit.service` untouched.

## Segment 1 — THE KILL (0:00–1:10)

**0:00–0:08** — black screen → terminal. Say:
> "This is an OpenMinion agent running a real tool call. Watch what happens
> when an external governor decides it has used enough."

**0:08** — type and run:
```bash
.venv-om/bin/python governor_kill_test.py video-kill-1 gpt-4o-mini
```
While the LLM latency passes (~5–20 s), say:
> "OpenMinion owns the loop and the model call. AgentLimit owns the sandbox:
> no network, read-only rootfs, dropped capabilities, user nobody. The tool
> is now executing a 60-second loop inside that sandbox."

**Point at** `[container] created …` and `[wait] exec_in_flight=True`.

**~0:35** — the kill fires. Say:
> "Budget exceeded. The governor kills the container from OUTSIDE the SDK —
> cgroup kill plus SIGKILL — and sets OpenMinion's own cancel event."

**Point at, in order:**
- `[manual_kill] level=KILL applied=True verified=True`
- `[exec] exit_code=137` (137 = 128 + SIGKILL)
- `[cancel] run_returned=True seconds_after_kill=0.2`
- `[kill] … cgroup_gone=True processes_gone=True`
- `[terminal-lock] refused reuse: LedgerError: session video-kill-1 is terminal`
- the 8 `[PASS]` lines and `ACCEPTANCE: PASS`

**~1:00** — say:
> "Run stopped in 0.2 seconds. Container gone, cgroup gone, processes gone —
> independently re-verified, not assumed. And the evidence ledger is now
> locked: nothing can be appended to a dead session."

## Segment 2 — useful work, governed (1:10–2:10)

**1:10** — `clear`, then:
```bash
.venv-om/bin/python integration_spike.py video-1 gpt-4o-mini
```
Say:
> "Same stack, normal task: compute a sum of squares. The model must call the
> governed tool — forced_tools — and every call is approved and recorded."

**Point at:** `[approval] … -> True`, `[exec] exit_code=0 … ledger_seq=N`,
`result.run_state: completed`, `result.stats: {... 'tool_calls': 1, 'tool_errors': 0 ...}`.

**~1:50** — say:
> "The answer 2870 came from the sandbox's recorded stdout — not from the
> model doing math in its head. The acceptance checks verify the ledger
> record, not just the chat text."

**Point at** `[PASS] sandbox_stdout_has_value` and `ACCEPTANCE: PASS`.

## Segment 3 — provider-agnostic (2:10–3:10)

**2:10** — `clear`, then show the saved multi-provider run:
```bash
grep -E "provider=|manual_kill\]|exit_code=137|cgroup_gone|RESULT|ACCEPTANCE" mp-video.log
```
Say:
> "One governor, three providers: OpenRouter's free Nemotron Ultra, Groq
> Llama-3.3-70B, Cohere Command-A+. Same kill, same exit 137, same cgroup
> proof — the SDK drives, the governor enforces, the provider doesn't matter."

**Point at** each `provider=` header, each `killed_exec_exit_code=137`,
each `cgroup_gone=True`, the per-provider `[RESULT] … PASS` lines.

**Honesty branch:** if any provider FAILED in the raw log, show that line
too and say: "Provider X hit <exact error — e.g. tier rate limit>; reported,
not retried, not hidden. The governor result stands for the providers that
ran." NEVER edit the log. If all three failed, re-run before recording; do
not ship this segment on failure.

## Segment 4 — tamper-evident receipts (3:10–4:00)

**3:10** — `clear`, verify the kill session's ledger offline:
```bash
.venv-om/bin/python ../backend/scripts/verify_ledger.py \
  ../data/ledger/video-kill-1.jsonl --key-path ../data/keys/ed25519.key
```
**Point at** `VALID: COMPLETE - all N records checked (chain + signatures)`.

**3:30** — tamper a SCRATCH COPY (never the live ledger):
```bash
cp ../data/ledger/video-kill-1.jsonl /tmp/tampered.jsonl
sed -i 's/budget_exceeded/budget_exceeded_X/' /tmp/tampered.jsonl
.venv-om/bin/python ../backend/scripts/verify_ledger.py \
  /tmp/tampered.jsonl --key-path ../data/keys/ed25519.key
```
**Point at** `INVALID: verification failed` + the broken-hash error line.
Say:
> "Flip one fact in a copy and the hash chain plus Ed25519 signatures catch
> it. Every kill, every exec, every approval — sealed, ordered, verifiable
> offline by anyone with the public key."

## Segment 5 — honest close (4:00–4:30)

**4:00** — `clear`, then:
```bash
grep -m1 runtime_class ../data/ledger/video-kill-1.jsonl
```
Say:
> "Honest limits: this is hardened Docker on a shared kernel — no KVM on this
> host, so not a microVM; a kernel zero-day can escape. Cancellation is
> best-effort at the SDK layer; the KILL is what's guaranteed. BYOK — we
> ship no model weights. The records say exactly what isolation you got."

**4:20** — end card (typed or echoed):
> "OpenMinion runs the agent. AgentLimit proves it can stop it.
> Repo + repro: github.com/Gosho1992/agentlimit-hetzner (cortensor-openminion)"

## Timing fallbacks

- Over 5:00? Cut segment 2 to its acceptance lines (show, don't run) and
  trim narration; NEVER cut the kill or the tamper check.
- Provider slow on camera (segment 1 LLM latency > 40 s)? Keep rolling and
  narrate the sandbox spec; if it exceeds 90 s, stop the take, re-run with a
  fresh tag. Do not speed-ramp the kill itself — the 0.2 s number must be
  real-time.
- Any check FAILs on camera: keep it in the take only if you can explain it
  truthfully in one sentence; otherwise re-record with a fresh tag. Never
  edit output, never weaken a check to force PASS.
