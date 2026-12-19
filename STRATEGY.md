# STRATEGY — judge's-eye assessment (Cortensor Hackathon #5)

Written 2026-12-17, deadline Dec 19. Brutally honest, no cheerleading.
Evidence labels: **VERIFIED** = raw operator output from the VPS (pasted
2026-12-17) or source-inspected; **REPORTED** = operator-reported, raw paste
on file; **PENDING** = not yet run. Nothing here is claimed beyond that.

## The ONE headline sentence (lead with this, everywhere)

> **OpenMinion runs the agent; AgentLimit proves it can stop it — an external
> governor that kills a misbehaving agent mid-execution (SIGKILL, exit 137,
> cgroup gone, run stopped in 0.2 s) and seals every action in an
> Ed25519-signed, hash-chained evidence ledger — on any BYOK provider, with
> no model weights shipped.**

## Verdict: a credible top-5 entry, NOT a guaranteed winner

First screening advanced 5 of 22. We clear the hard gate honestly: the
OpenMinion 0.1 SDK owns the agent loop, provider calls, tool dispatch,
approvals and cancellation in every demo — this is not a thin wrapper or a
prompt tweak. But two rubric items are only partially covered, and one
claim in our own draft materials is WRONG and must be corrected before
submission (see "Credibility landmines").

## Score-by-score (rubric weights)

### Working functionality — 25%
**Strong, with one honest gap.**
- VERIFIED: governed tool turn — `run_state=completed`, `tool_calls=1`,
  `tool_errors=0`, the answer value (2870) came from recorded sandbox stdout,
  not model math (`integration_spike.py`).
- VERIFIED: headline kill — 8/8 checks PASS, `exit_code=137`,
  `cgroup_gone=True`, `processes_gone=True`, run returned 0.2 s after kill,
  31-record chain + signatures OK, terminal-lock refused post-kill append
  (`governor_kill_test.py`).
- **The gap:** the headline kill is `manual_kill("budget_exceeded")`, not the
  autonomous ALERT→RECOMMEND→THROTTLE→PAUSE→KILL ladder firing on live
  OpenMinion token/cost usage. OpenMinion exposes stats only at run end, so
  mid-run token/dollar enforcement is an open architecture question
  (pre-call reservation; see spike/ARCHITECTURE_NOTE.md). The governor
  samples wall/cpu/memory from the sandbox, but the *automatic* budget kill
  is demonstrated by the backend's own direct-mode demos, not through the
  OpenMinion loop. A sharp judge will ask "does it govern itself, or did you
  press the button?" Answer honestly: the button is the demo; the ladder is
  real backend code with its own tests, and the SDK-stats gap is a documented
  finding, not a hidden hole.

### Meaningful OpenMinion SDK usage — 20%
**Strong.** Agent loop, `@tool`, `forced_tools`, `session_id`, `run_state`,
`stats`, `approval_callback`, `cancel_event`, per-provider config via
`openminion setup`, `Agent(model=...)` overrides — all exercised for real
(see BUILDING_BLOCKS_TESTED.md). The integration is bidirectional: the SDK
drives, AgentLimit observes/enforces from outside, and the SDK's own
cancellation hook is what stops the run. That is a runtime integration, not
an API call.

### Reproducibility + demo — 20%
**Strong if the video lands.** One command (`bash DEMO.sh 1`), pinned
`openminion==0.1.25`, fresh session ids per run, raw acceptance output, a
recorded terminal video plan (PRESENTATION_PLAN.md). Risk: free-tier
providers can 429/queue on camera — the plan handles this without faking.

### Building-block findings + feedback — 25%
**Our biggest differentiator, but thinner than it looks.** Source-verified
findings with file:line citations, tracker-checked labels, repro commands.
However: the two most "bug-shaped" findings are DUPLICATES (#1074, #1225),
and the bug bonus explicitly requires a reproducible bug **plus a
substantive fix PR** — we have no fix PRs, so **do not claim the bonus**.
The ORIGINAL items are integration semantics and one provider-side bug.
To maximize this score before Dec 19: post the findings as issues/comments
on github.com/openminion/openminion (the #1225 thread already exists — add
our 0.1.25 source trace as a comment; file the pollinations alias bug with
repro). Feedback that maintainers can act on beats a private report.

### Relevance to builder workflows — 10%
**Good.** "Run untrusted agent code, prove containment, prove termination,
keep tamper-evident receipts" is a real builder pain. BYOK + no weights
matches how builders actually deploy. Say this in one sentence, don't dwell.

## Credibility landmines (fix before submitting)

1. **POWER_USER is NOT original.** Our draft called the
   `min_scope=POWER_USER` hard-deny an ORIGINAL finding. It is
   **DUPLICATE(#1225)** — confirmed by direct fetch of
   github.com/openminion/openminion/issues/1225 on 2026-12-17 (same
   signature: approval True, `missing_tool_scope`, run `completed`;
   maintainer position: confirmation ≠ scope authorization). Claiming it as
   original in front of judges who know the tracker is fatal. Corrected
   everywhere in this submission.
2. **Prompt-size/413 is DUPLICATE(#1074).** Cite it, never claim it.
3. **Cancellation is best-effort, not graceful.** `cancel_event` + kill
   stopped the run in 0.2 s with `RuntimeError: Turn cancelled.` — the
   in-flight provider HTTP call is not cleanly aborted by the SDK; the
   sandbox kill is what guarantees compute stops. Say "best-effort cancel,
   guaranteed kill", never "graceful shutdown".
4. **Docker, not microVM.** The Hetzner host has NO KVM. The sandbox is a
   shared-kernel container (network=none, read-only rootfs, cap_drop=ALL,
   seccomp, AppArmor, nobody, cgroup v2). A kernel 0-day can escape. Every
   ledger record carries `runtime_class=hardened_docker_shared_kernel` so
   exports can't be mistaken for microVM isolation. Judges may dock points;
   the honest label is the mitigation. Do not imply Firecracker-grade
   isolation anywhere.
5. **Multi-provider proof is PENDING.** `spike/multi_provider_kill_test.py`
   is written and syntax-checked but NOT yet run on the VPS. Until the
   operator pastes raw output, "provider-agnostic" is a design claim, not a
   verified result. Run it before recording the video.

## Where we lose points, ranked

1. Autonomous-ladder-through-OpenMinion not demonstrated (functionality 25%).
2. No fix PR → no bug bonus; headline findings are duplicates (findings 25%).
3. Shared-kernel isolation ceiling (functionality / credibility).
4. Free-tier provider flakiness risk in the recorded demo (reproducibility 20%).
5. Terminal-only demo: no UI polish (allowed by rules, but less visceral).

## Before Dec 19 — do these, in order

1. Operator: add OPENROUTER_API_KEY / GROQ_API_KEY / COHERE_API_KEY to
   `/root/.secrets/agentlimit.env` (0600), run the three `openminion setup`
   commands (README.md), run `multi_provider_kill_test.py`, paste raw output.
2. If a provider fails on tier limits (Groq free TPM vs the ~45 KB SDK
   prompt is a real #1074 collision risk), report it honestly; 2-of-3 with
   exact errors still proves the governor is provider-agnostic. Do not
   retry-loop, do not swap in a paid key silently.
3. Dry-run `bash DEMO.sh dryrun-1`, then record per PRESENTATION_PLAN.md
   with fresh tags. One clean take; retakes bump the tag.
4. Post findings to the tracker (#1225 comment + pollinations alias issue).
5. Submit with the headline sentence, the video, and the labeled findings.

## Bottom line

We are not the flashiest entry; we are the one with receipts. The kill is
real, the ledger is real, the labels are honest, and the demo is one
command. That wins the 25% findings block and the 20% reproducibility block
outright, and scores well on SDK usage. Fix the POWER_USER label, run the
multi-provider test, record the video — then this is a top-5 entry. Without
those three things, it is a middling one.
