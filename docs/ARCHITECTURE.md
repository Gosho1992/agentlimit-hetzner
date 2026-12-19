# Architecture

```text
real model -> OpenMinion Agent 0.1.25 -> typed tools
                                      -> AgentLimit HTTP API
                                      -> SessionManager/Governor/Watchdog
                                      -> HardenedDockerRuntime
                                      -> signed hash-chain ledger + verifier
```

The new path is deliberately additive. OpenMinion owns model calls, agent turns, tool dispatch, session identity, and provider errors. AgentLimit owns the direct workload, Docker hardening, resource sampling, intervention/termination, and evidence verification.

Trust boundaries:

| Boundary | What is controlled | What is not claimed |
|---|---|---|
| OpenMinion -> tools | Four registered tools, read-only or bounded write scope | OpenMinion inference is not sandboxed by AgentLimit |
| Tools -> API | Fixed useful-work scenario, bounded polling, no shell/socket/path tool | No arbitrary workload execution |
| API -> runtime | Existing `SessionManager` and `HardenedDockerRuntime` | `simulated` is not hardened Docker proof |
| Runtime -> evidence | Signed records and independent termination verification | Ed25519 evidence is tamper-evident, not a microVM |

The useful-work request is complete only when the API reports a terminal session and the evidence endpoint reports verification. The output must carry either `hardened_docker_shared_kernel` or `simulated` exactly as observed.
