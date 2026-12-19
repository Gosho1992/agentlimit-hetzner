"""OpenMinion Agent facade for the governed useful-work workflow."""
from __future__ import annotations

import json
from typing import Literal

from openminion import Agent, ProviderError, TurnTimeoutError, tool

from .client import AgentLimitClient


def build_tools(client: AgentLimitClient) -> list:
    """Create four narrow tools closed over one non-secret API client."""

    @tool(name="inspect_agentlimit", min_scope="READ_ONLY", idempotent=True)
    def inspect_agentlimit() -> str:
        """Inspect AgentLimit readiness, budgets, scenarios, and runtime class."""
        return json.dumps(client.inspect(), sort_keys=True)

    @tool(name="start_safe_workload", min_scope="WRITE_SAFE", idempotent=False)
    def start_safe_workload(scenario_id: Literal["useful_work"] = "useful_work") -> str:
        """Start exactly one bounded useful_work session; arbitrary code is rejected."""
        if scenario_id not in client.allowed_scenarios:
            raise ValueError("only useful_work is permitted by this integration")
        return json.dumps(client.start_useful_work(), sort_keys=True)

    @tool(name="wait_for_agentlimit_session", min_scope="READ_ONLY", idempotent=True)
    def wait_for_agentlimit_session(session_id: str) -> str:
        """Poll one session to a terminal state with a hard 60-second cap."""
        return json.dumps(client.wait_for_terminal(session_id, timeout_seconds=60), sort_keys=True)

    @tool(name="retrieve_signed_evidence", min_scope="READ_ONLY", idempotent=True)
    def retrieve_signed_evidence(session_id: str) -> str:
        """Retrieve the signed ledger and offline verification result for one session."""
        evidence = client.evidence(session_id)
        runtime_class = evidence.get("runtime_class", "unknown")
        evidence["runtime_class_label"] = (
            runtime_class if runtime_class in {"hardened_docker_shared_kernel", "simulated"}
            else f"unclassified:{runtime_class}"
        )
        return json.dumps(evidence, sort_keys=True)

    return [inspect_agentlimit, start_safe_workload, wait_for_agentlimit_session, retrieve_signed_evidence]


def build_agent(client: AgentLimitClient, *, session_id: str | None = None) -> Agent:
    """Build an OpenMinion agent using only the public SDK facade."""
    return Agent(
        instructions=(
            "You are AgentLimit's governed execution assistant. First inspect readiness, "
            "then run only useful_work, wait for terminal state, retrieve signed evidence, "
            "and summarize the actual result. Always state runtime_class exactly and never "
            "claim simulated as hardened Docker."
        ),
        tools=build_tools(client),
        session_id=session_id,
    )


def run_workflow(client: AgentLimitClient, request: str, *, session_id: str | None = None):
    """Run one real model-backed turn; failures remain visible to the caller."""
    try:
        with build_agent(client, session_id=session_id) as agent:
            return agent.run(request, timeout_seconds=90)
    except (ProviderError, TurnTimeoutError):
        raise
