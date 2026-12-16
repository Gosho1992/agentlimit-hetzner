"""OpenMinion provider spike — real tool-calling go/no-go (Cortensor hackathon #5).

One harmless READ_ONLY idempotent tool (current UTC time), passed via tools=[...]
AND forced_tools=[...], explicit session_id, timeout_seconds=120. ProviderError
and TurnTimeoutError are caught separately. ACCEPTANCE: run_state completed,
stats tool_calls >= 1, and the tool's return value appears in the answer.

Usage: python tool_spike.py <session_id>
"""
from __future__ import annotations

import sys
from datetime import datetime, timezone

from openminion import Agent, ProviderError, TurnTimeoutError, tool


@tool(min_scope="READ_ONLY", idempotent=True)
def utc_now() -> str:
    """Return the current UTC time as an ISO-8601 string."""
    return datetime.now(timezone.utc).isoformat()


def main() -> int:
    session_id = sys.argv[1] if len(sys.argv) > 1 else "spike-session-1"
    model = sys.argv[2] if len(sys.argv) > 2 else "openai-fast"
    agent = Agent(
        instructions=(
            "You are a terse assistant. When asked for the time, call the utc_now "
            "tool and report its exact return value."
        ),
        tools=[utc_now],
        forced_tools=["utc_now"],
        session_id=session_id,
        model=model,
    )
    try:
        result = agent.run(
            "What is the current UTC time? Use the tool.", timeout_seconds=120
        )
    except ProviderError as exc:
        print(f"ProviderError: {exc}")
        return 1
    except TurnTimeoutError as exc:
        print(f"TurnTimeoutError: {exc}")
        return 1
    print("result.text:", getattr(result, "text", None))
    print("result.id:", result.id)
    print("result.session_id:", result.session_id)
    print("result.run_state:", result.run_state)
    print("result.stats:", getattr(result, "stats", None))
    if getattr(result, "text", None) is None or getattr(result, "stats", None) is None:
        print("result repr:", repr(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
