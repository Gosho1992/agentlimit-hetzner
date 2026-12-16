# ARCHITECTURE NOTE — AgentLimit x OpenMinion (operator decision, 2026-12-16)

> "AgentLimit ships no model weights and hosts no inference. Provider credentials
> are supplied by the operator. OpenMinion owns the agent loop and provider calls;
> AgentLimit observes and enforces from outside."

Consequences:
- The ollama/local-weights path is CANCELLED. No model weights on the AgentLimit
  host, ever. The qwen2.5:7b partial blobs were removed (17 files, 3.33 GB
  reclaimed); nothing else was touched.
- Provider = OpenAI (BYOK). The operator exports OPENAI_API_KEY personally;
  the assistant confirms presence by NAME only and never prints/commits it.
- OpenMinion (pinned 0.1.25) owns the agent loop, tool dispatch, and provider
  HTTP calls. AgentLimit's governor/ledger observe and enforce from outside
  the OpenMinion process.

## Open question (Phase 2 design)

With OpenMinion owning provider calls, where does pre-call cost reservation /
revocation live?

- **Proxy option:** point OpenMinion's openai provider at a local
  OpenAI-compatible proxy (supported: `providers.openai.base_url`, see
  FINDINGS §9). AgentLimit's gateway sits in-path: reserve budget before
  forwarding, reconcile from the provider usage block, refuse/kill by
  dropping or erroring the request. Per-call granularity; works with any
  OpenMinion turn structure; adds a hop and must stream SSE faithfully.
- **Turn-level option:** control at the OpenMinion turn boundary
  (approval_callback / cancel_event on Agent.run, forced_tools, timeout).
  Coarser: a turn may contain several provider calls; reservation would be
  per-turn estimate, revocation mid-turn relies on cancel_event propagation.
  No proxy hop, but pre-call per-request reservation is not expressible.

Unresolved: which layer guarantees "no provider call without a reservation"
(the P13 invariant) when the loop is owned by OpenMinion. The proxy option
preserves the invariant exactly; the turn-level option weakens it to
per-turn granularity. Decision deferred to Phase 2.
