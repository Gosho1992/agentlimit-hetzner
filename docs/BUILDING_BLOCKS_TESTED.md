# Building Blocks Tested

Evidence labels mean: PASS = executed in this workspace; PARTIAL = source or fake-client coverage only; NOT TESTED = no claim.

| SDK block / public API | Purpose | Reproducible command/test | Result | Caveat |
|---|---|---|---|---|
| `Agent` construction and context manager | Own one governed assistant turn | `.venv-om-compat/Scripts/python -c ...`; `test_openminion_integration.py` | PASS | Smoke-tested on Python 3.13.15, not 3.11 |
| `@tool` registration and invocation | Expose the four bounded workflow tools | `python -m pytest backend/tests/unit/test_openminion_integration.py -q` with SDK env | PASS | Fake AgentLimit client; no live model |
| Typed tool arguments / scope metadata | Restrict scenario and label read/write intent | Same test; inspect `tool_decl` | PASS | SDK validates schema; application also enforces allowlist |
| `Agent.run(timeout_seconds=...)` | Bound model-backed turn | `backend/scripts/demo_openminion_governed.py` | PARTIAL | Requires a configured real provider; no live credential in this workspace |
| `ProviderError`, `TurnTimeoutError` | Surface provider/deadline failures | Import/signature smoke test | PASS | Failure path not live-tested here |
| Session IDs and result facts | Correlate model turn and AgentLimit session | Existing `spike/*.py`; new demo script | PARTIAL | Live run evidence was not generated in this workspace |
| AgentLimit direct session/evidence API | Execute governed workload and verify ledger | Existing 146 unit tests; Docker suite separately | PARTIAL | Current machine has not produced a fresh Docker run |
| Streaming, memory, skills, tasks, delegation, diagnostics, Cortensor Portal | Not needed for this workflow | No command | NOT TESTED | Not claimed |

The SDK import gate passed for `openminion==0.1.25` in an isolated Python 3.13.15 environment using the official documented imports. Python 3.11 was unavailable locally.
