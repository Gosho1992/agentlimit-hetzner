# Hackathon #5 audit

Audit date: 2026-12-19 (workspace date); branch: `cortensor-openminion`; HEAD: `c8bf7cf`.

| Requirement | Current evidence | Gap | Status |
|---|---|---|---|
| OpenMinion 0.1 meaningfully in runtime | `backend/openminion_integration/agent.py`; pinned `openminion==0.1.25`; four tools drive the workflow | Live model run still needed | PARTIAL |
| Useful repeatable workflow | bounded `useful_work` -> terminal poll -> evidence retrieval | Docker/API run not reproduced locally | PARTIAL |
| Real model-backed run | Prior `spike/` notes report operator runs; no sanitized live log in this checkout | Fresh run with provider/model/timestamps/IDs required | NOT VERIFIED |
| Public repo and README | README links public project and explains prior spike | README still needs final live-run evidence and clean-install verification | PARTIAL |
| Explain SDK workflow | `docs/OPENMINION_INTEGRATION.md`, architecture and demo docs | None for source description | PASS |
| 1–5 minute demo video | YouTube page title and duration verified; accessible auto-generated transcript confirms architecture, hardened Docker, external intervention, termination verification, signed evidence, runtime classification, and session persistence | Browser player reported “Unable to play media”; transcript does not prove a fresh real-model tool call | PARTIAL |
| Building Blocks Tested note | `docs/BUILDING_BLOCKS_TESTED.md` | Live provider and Python 3.11 rows remain partial | PARTIAL |
| What We Learned note | `docs/WHAT_WE_LEARNED.md` distinguishes observations from feedback | No new SDK bug reproduced | PASS |
| Organizer PR | Official page says destination will be announced before kickoff | Destination not exposed/verified; no PR opened | NOT VERIFIED |

## Source audit

- Runtime entry point: `backend/main.py:create_app`, module app `backend.main:app`; lifespan initializes `EvidenceLedger`, `LLMAdapter`, `SessionManager`, watchdog, and `HardenedDockerRuntime`.
- Direct workload lifecycle: `backend/sessions.py:SessionManager.create`, `_run_direct`, `finish`, and `kill` create, govern, terminate, and independently verify sessions.
- Governance: `backend/governance/engine.py:Governor` samples the runtime and applies interventions; `backend/governance/watchdog.py:Watchdog` detects heartbeat stalls.
- Hardened boundary: `backend/runtime/hetzner_docker.py:HardenedDockerRuntime`; simulated test runtime is `backend/runtime/fake.py:FakeRuntime`.
- Evidence: `backend/evidence/ledger.py:EvidenceLedger` signs/hash-chains records; `backend/evidence/verifier.py` verifies offline; `backend/api/evidence.py` exposes evidence and verification.
- Existing OpenMinion spike: `backend/integrations/openminion_governor.py` and `spike/` are additive prior work; the new API workflow is separate and intentionally narrower.
- Tests: current local command `python -m pytest backend/tests/unit -q` -> `146 passed, 1 skipped in 9.75s`; SDK environment command `.venv-om-compat/Scripts/python -m pytest backend/tests/unit/test_openminion_integration.py -q` -> `4 passed in 7.42s`; Docker integration -> `16 skipped` because Docker is unavailable; frontend `npm run build` -> Vite production build passed. The skipped SDK test in the regular interpreter is expected because `openminion` is installed only in the isolated compatibility environment.

## Environment/security observations

The tracked file list contains no tracked `.env`, key, database, or log filename. The workspace contains a local `.env`, ignored `data/`, and generated virtual environments; these are not submission artifacts. History was inspected with `git log -8`; no secret values are reproduced here. A complete external secret scanner and live-history scan still requires a clean host/network review.

## Official references

- [Cortensor Hackathon #5](https://docs-v2.cortensor.network/ecosystem/hackathon-5/): requires a meaningful OpenMinion 0.1 app, useful workflow, real model-backed demo, Building Blocks Tested, and What We Learned; the PR repository URL is still stated as forthcoming.
- [OpenMinion Python SDK quickstart](https://www.openminion.com/docs/getting-started/quickstart-programmatic/): documents `openminion==0.1.25`, public imports, `Agent`, `@tool`, sessions, timeout, and error handling.
- [OpenMinion repository](https://github.com/openminion/openminion).
- [AgentLimit repository](https://github.com/Gosho1992/agentlimit-hetzner).
