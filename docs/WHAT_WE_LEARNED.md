# What We Learned

## Reproduced

- `openminion==0.1.25` installed and imported successfully on Windows with Python 3.13.15. The documented imports for `Agent`, `tool`, `ProviderError`, `TurnTimeoutError`, `RuntimeTurnHandle`, and `TurnResponse` resolved, and signatures were inspected.
- The public `@tool` decorator retains a public `tool_decl` with name, generated args model, minimum scope, and idempotency metadata. The integration uses this surface only for registration checks; it does not import `openminion.modules` internals.

## Not a bug report

No new OpenMinion defect was reproduced in this workspace. Python 3.11 could not be tested because no Python 3.11 interpreter is installed, and no provider credential was available for a real-model run. Those are environment blockers, not SDK findings.

## Actionable feedback

1. Keep the official quickstart's root-level import contract stable and continue documenting exact signatures for `Agent.run`, tool registration, and result fields; this made a narrow integration auditable.
2. Provide a small no-network test-provider fixture that exercises model-selected tool calls without pretending to be a real model. That would let downstream projects test tool orchestration in CI while retaining a separate live-model gate.
3. Document the boundary between SDK cancellation and application-owned workload cancellation with one recommended pattern. AgentLimit therefore treats SDK turn timeout as a visible failure and keeps workload termination/evidence in its own bounded API.

## Environment and limitation

Observed on Windows, Python 3.13.15, `openminion==0.1.25`. The normal live proof still requires Python 3.11 on the target host, an AgentLimit API with a real Docker runtime, and a configured model provider. No `REAL_MODEL_RUN` evidence is included until those conditions are executed.
