# Hackathon #5 submission package

Project: AgentLimit — an external runtime governor for OpenMinion agents

Repository: https://github.com/Gosho1992/agentlimit-hetzner

SDK: `openminion==0.1.25` (import/signature smoke-tested on Python 3.13.15; Python 3.11 and a live provider run remain to be executed on the demo host).

Workflow: a real OpenMinion agent uses four typed tools to inspect AgentLimit readiness, start only the bounded `useful_work` direct session, poll to terminal state, and retrieve signed evidence. AgentLimit governs the workload runtime and evidence path; it does not claim to govern OpenMinion's own inference.

Working example: `python -m backend.scripts.demo_openminion_governed` — requires a running API, Docker runtime, and configured real model provider.

Building Blocks Tested: [docs/BUILDING_BLOCKS_TESTED.md](BUILDING_BLOCKS_TESTED.md)

What We Learned: [docs/WHAT_WE_LEARNED.md](WHAT_WE_LEARNED.md)

Demo video: `https://youtu.be/vzbMzb-xowU` — **AgentLimit: Runtime Governance & Verifiable Termination for OpenMinion AI Agents**, verified as 4:51 with an accessible English auto-generated transcript. The transcript covers the OpenMinion bridge, hardened Docker execution, external kill, termination verification, signed/hash-chained evidence, runtime classification, and session persistence. Browser playback reported “Unable to play media”; pair the recording with fresh live-model evidence and confirm playback from the submission account before submitting.

Reproducibility: `python -m pytest backend/tests/unit -q` currently reproduces 146 passed and 1 expected SDK-environment skip; the isolated SDK test reproduces 4 passed. Docker integration reports 16 explicit skips because Docker is unavailable, and the frontend production build passes. Real-model evidence is not a current local run.

Known limitations: shared-kernel Docker rather than microVM; model inference outside AgentLimit's runtime boundary; no Python 3.11 interpreter or provider credential available in this workspace; no verified Hackathon #5 PR destination is exposed by the official page yet.

## Draft PR body

AgentLimit is a public OpenMinion 0.1.25 application that runs a bounded useful-work workflow through four typed tools, then returns the actual AgentLimit terminal state and signed-evidence verification. The repository includes setup/run instructions, source-level trust boundaries, unit tests, SDK building-block results, and actionable DX feedback. The live-model evidence and video URL must be attached after a fresh run on the Python 3.11 Docker host. The official Hackathon #5 page currently says the dedicated PR repository URL will be announced before kickoff; destination verification is pending.
