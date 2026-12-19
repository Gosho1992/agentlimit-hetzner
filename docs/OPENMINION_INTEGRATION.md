# OpenMinion integration

The pinned SDK is `openminion==0.1.25`, matching the official Python SDK quickstart. The integration lives in `backend/openminion_integration/` and uses only the documented root-level `Agent`, `tool`, `ProviderError`, and `TurnTimeoutError` surfaces.

## Workflow

`demo_openminion_governed.py` creates a real OpenMinion `Agent` with four typed, narrowly-scoped tools:

1. `inspect_agentlimit` reads `/health`, `/ready`, `/api/defaults`, and `/api/scenarios`.
2. `start_safe_workload` permits only the server-defined `useful_work` direct scenario. It never accepts arbitrary code from the model.
3. `wait_for_agentlimit_session` polls `/api/sessions/{id}` with a hard 60-second limit.
4. `retrieve_signed_evidence` reads `/api/sessions/{id}/evidence` and preserves the observed `runtime_class` and verification result.

The model summarizes the returned facts. AgentLimit remains the workload/governance boundary. It does not govern OpenMinion's provider request or internal inference; the demo says so explicitly.

## SDK lifecycle and errors

The agent uses `with Agent(...)` for cleanup and `agent.run(..., timeout_seconds=90)`. `ProviderError` and `TurnTimeoutError` are allowed to reach the CLI so provider/auth/deadline failures cannot be reported as successful governance. The API client raises `AgentLimitClientError` for unavailable, non-2xx, malformed, invalid-session, and polling-timeout responses.

## Reproduction

```bash
python3.11 -m venv .venv-om
.venv-om/bin/python -m pip install -r requirements.txt
export AGENTLIMIT_BASE_URL=http://127.0.0.1:8000
export AGENTLIMIT_ACCESS_TOKEN= # only if operator auth is enabled; do not commit it
.venv-om/bin/python -m backend.scripts.demo_openminion_governed
```

This environment did not have Python 3.11 installed, so the local compatibility smoke test was executed with Python 3.13.15. The required 3.11 command must be rerun on the demo host before claiming 3.11 compatibility.
