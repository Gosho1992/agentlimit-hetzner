# WHAT WE LEARNED — findings, labels, repro (Cortensor Hackathon #5)

Tracker: https://github.com/openminion/openminion (checked directly; web
search once returned the wrong project). Label hygiene: **ORIGINAL** =
tracker searched, no matching issue; **DUPLICATE(#n)** = confirmed by direct
issue fetch; **UNCONFIRMED** = observation verified, originality NOT checked
against the tracker. "Observed" is not "original".

**Correction to our own draft:** the POWER_USER hard-deny was drafted as
ORIGINAL. It is **DUPLICATE(#1225)** — confirmed by direct fetch on
2026-12-17. It is labeled correctly below and everywhere in this submission.

---

## F1 — POWER_USER hard-deny cannot be overridden by approval — DUPLICATE(#1225)

`@tool(min_scope="POWER_USER")` + `approval_callback` returning True → tool
never executes; hard `missing_tool_scope` DENY; run still reports
`completed` with `tool_errors: 2` and the model answers by manual math.

- Source trace (0.1.25, VERIFIED): `modules/tool/registry/runtime.py:70-76`
  adds `tool.execute.elevated` for POWER_USER;
  `modules/policy/runtime/security.py:520-540` internal actor lacks it;
  `modules/tool/sidecars.py:187-200` approval overrides only
  require_approval decisions, never hard scope denies. No Agent-API config
  grants the elevated scope.
- Tracker: issue #1225 (open, `area:approvals` /
  `status:maintainer-investigation`, opened 2026-12-16 against 0.1.26/0.1.27)
  — same signature; maintainer position: confirmation ≠ scope
  authorization. **NOT ORIGINAL.**
- Our mitigation (documented, not hidden): use `WRITE_SAFE` like OpenMinion's
  own exec tools (`tools/exec/plugin.py`); the real boundary is the hardened
  sandbox + per-call confirmation + signed ledger.
- Repro: raw run-1 output in `spike/PHASE2_REPORT.md` (session `p2-spike-1`).

## F2 — Default prompt overhead vs small tiers (HTTP 413) — DUPLICATE(#1074)

A one-line turn ships a ~45 KB prompt (runtime-grounding block ~16.9 k
chars); against pollinations' 16 k-char free cap → HTTP 413 with retry
amplification (4× in our doctor log; 7–9× documented in the issue).

- Tracker: issue #1074 (open, bug/area:providers) — confirmed by direct
  fetch. Cite, don't claim.
- Repro: `spike/FINDINGS.md` §3 (`doctor --check-turn` raw output).
- Practical consequence for this submission: Groq/Cohere free/trial tiers
  with small TPM can hit the same wall in the multi-provider test; such a
  failure is reported as a tier limit, not a governor failure.

## F3 — Pollinations rejects its own advertised model names — ORIGINAL (provider-side)

Direct httpx probe (no SDK): `model=openai-fast` and `model=ovh-reasoning`
→ 400 `Invalid model or alias: "openai/gpt-6-luna:classic"`; `model=openai`
→ 200 OK, intermittently. The invalid canonical string is produced
provider-side (grep of the whole SDK venv: no such string).

- Tracker searches `is:issue gpt-6-luna`, `is:issue "Invalid model or alias"`
  → 0 results. ORIGINAL, but it is a **pollinations** bug, not an OpenMinion
  bug — file it with pollinations, cite it as provider-diligence.
- Repro: `spike/probe_pollinations.py <model>`; raw output FINDINGS.md §3.

## F4 — Pollinations free tier: 1 reply / 45 s / network — UNCONFIRMED

HTTP 402 "Retry after 24s"; a forced-tool turn needs ≥2 replies, so a
completed tool turn within 120 s is impractical on the zero-key tier.
Directly observed (provider message); originality not checked against the
tracker. Repro: FINDINGS.md §3.

## F5 — Cancellation semantics: best-effort cancel, guaranteed kill — UNCONFIRMED (vs tracker)

`governor.manual_kill("budget_exceeded")` + `cancel_event.set()` vs an
in-flight 60 s sandbox exec: run returned in **0.2 s**,
`agent.error="RuntimeError: Turn cancelled."`, killed exec `exit_code=137`,
`cgroup_gone=True`, `processes_gone=True`, 31-record chain + signatures OK,
terminal-lock refused post-kill append. **VERIFIED** (operator raw output,
2026-12-17, 8/8 PASS).

What we learned: the SDK's cancel stops the run fast but does not cleanly
abort an in-flight provider HTTP call; the external sandbox kill is what
guarantees compute stops. Also: `run_state`/`stats` are only available at
run end — mid-run token/cost governance needs pre-call reservation (open
architecture question, `spike/ARCHITECTURE_NOTE.md`). Originality of the
cancel-semantics observation not checked against the tracker → UNCONFIRMED.

- Repro: `.venv-om/bin/python governor_kill_test.py <fresh-id> gpt-4o-mini`.

## F6 — Terminal-lock on the evidence ledger — AgentLimit behavior (NOT an OpenMinion finding)

`EvidenceLedger.append` raises `LedgerError("session … is terminal; cannot
append '<event>'")` once a terminal event exists (only
`termination_verification` is allowed post-terminal). Live evidence: the
post-kill `usage` probe was refused in the 8/8 PASS run. This is our
backend's design, verified live — tracker check not applicable. Earlier
harness crashed catching `ValueError`; the ledger raises `LedgerError`
(`backend/evidence/ledger.py:33,108-109`). Repro: kill test terminal-lock
probe.

## F7 — Measure exec STARTS, not completions — harness lesson (internal)

A kill-interrupted exec still COMPLETES after the kill (exit 137) and
increments a completion counter — that looked like a post-kill execution
in p3-kill-2 (`no_exec_after_kill` FAIL). Fixed by comparing
`exec_started` at kill vs now; the assertion kept its teeth (a genuine new
exec still FAILs it). Lesson: when a check fails, fix the measurement only
after proving the governance behavior is correct — never auto-pass.

## F8 — SDK interface facts — UNCONFIRMED (vs tracker; inspect-verified)

`Agent.run` is SYNC; `forced_tools` takes name strings; config is cwd-local
(`.openminion/agents.json` + state db); `ProviderError`/`TurnTimeoutError`
importable from top level; openai-provider `base_url` override supported
(`base/config/providers.py`, adapter reads it; functional proof via
pollinations); `Agent(model=…)` is an opaque `override_model` passthrough —
no `provider:model` colon syntax found in inspected files. FINDINGS.md §5,
§11.

## F9 — Placeholder key → AUTH_ERROR; stop, don't retry — process lesson

A 22-char placeholder passed a naive presence check; the provider returned
AUTH_ERROR with a masked key + request ids. Rule applied: report the exact
code/message, STOP, no retry loops; real keys are ~51/~164 chars. Shape
checks (length + prefix) only, values never printed. FINDINGS.md §10.

---

## Bug bonus eligibility — honest answer

The bonus requires a reproducible bug report **plus a substantive fix PR**.
We have reproducible reports (F1–F4) but **no fix PRs to OpenMinion**. We do
not claim the bonus. F1/F2 are duplicates anyway; F3 is provider-side.

## Feedback actions before Dec 19 (findings block = 25% of score)

1. Comment on #1225 with our 0.1.25 source trace (file:line) + the
   WRITE_SAFE-with-sandbox mitigation pattern.
2. Comment on #1074 with our pollinations 413 doctor log as an independent
   reproduction on a different provider/tier.
3. File the pollinations alias-400 bug with pollinations (F3 repro).
4. Share the cancel-semantics + stats-at-run-end observations (F5) as a
   discussion issue: mid-run governance needs streaming usage or pre-call
   reservation — a concrete SDK feature request builders can rally behind.
