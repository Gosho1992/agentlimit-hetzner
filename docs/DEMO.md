# Demo

## Clean setup

Use Python 3.11 on the demo host, Docker, and a provider supported by OpenMinion. Keep provider and AgentLimit credentials in environment variables or an external secret file.

```bash
python3.11 -m venv .venv-om
.venv-om/bin/python -m pip install -r requirements.txt
.venv-om/bin/python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

In another terminal, configure OpenMinion using its documented setup command, then run:

```bash
AGENTLIMIT_BASE_URL=http://127.0.0.1:8000 \
.venv-om/bin/python -m backend.scripts.demo_openminion_governed
```

## Expected result

The output includes `REAL_MODEL_RUN: true` only when the script itself completes a model-backed OpenMinion turn. The summary must show the safe workload's terminal status, the observed runtime class, governance/evidence facts, and verification. `simulated` must remain visibly labeled as simulated.

## Supplied video audit

URL: https://youtu.be/vzbMzb-xowU  
Title: **AgentLimit: Runtime Governance & Verifiable Termination for OpenMinion AI Agents**  
Duration: **4:51**  
Transcript: English, auto-generated. The video page and transcript were accessible on 2026-12-19; the browser player itself reported “Unable to play media,” so visual claims are limited to the transcript and visible player metadata.

Observed chapters from the transcript:

- `0:01–0:56` — AgentLimit problem statement and external runtime-governor thesis.
- `1:00–1:43` — Why OpenMinion is used and the distinction between SDK cancellation and OS-level termination.
- `2:00–2:38` — Integration bridge and hardened Docker execution boundary.
- `2:50–3:25` — New session, in-flight governed execution, external intervention, and termination check.
- `3:29–3:50` — Evidence verification, hash chaining, and Ed25519 signatures.
- `3:58–4:45` — Intervention/termination history, runtime classification, and persistent terminal session identity.

The recording clearly covers meaningful OpenMinion integration and AgentLimit governance/evidence. It does **not** establish from the transcript alone that a real model-backed turn selected and invoked a tool; the final submission should pair it with the new `demo_openminion_governed.py` run log and show the SDK version/provider/model on screen.
