"""Run the real OpenMinion -> AgentLimit governed useful-work workflow.

Requires a configured OpenMinion provider and a running AgentLimit API. This
script never writes a fake live-model evidence file; use --evidence-out only
after a successful run to save a redacted result envelope.
"""
from __future__ import annotations

import argparse
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from backend.openminion_integration import AgentLimitClient
from backend.openminion_integration.agent import run_workflow


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default=os.getenv("AGENTLIMIT_BASE_URL", "http://127.0.0.1:8000"))
    parser.add_argument("--evidence-out", type=Path)
    args = parser.parse_args()
    client = AgentLimitClient(args.base_url, access_token=os.getenv("AGENTLIMIT_ACCESS_TOKEN", ""))
    try:
        result = run_workflow(
            client,
            "Run the safe prime-counting workload under AgentLimit, inspect governance, "
            "and summarize the signed evidence.",
            session_id=f"openminion-demo-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}",
        )
        output = {
            "REAL_MODEL_RUN": True,
            "sdk": "openminion==0.1.25",
            "result": getattr(result, "text", str(result)),
            "session_id": getattr(result, "session_id", None),
            "run_state": getattr(result, "run_state", None),
            "stats": getattr(result, "stats", None),
            "warning": "OpenMinion inference itself is not governed by AgentLimit; only the requested workload is.",
        }
        print(json.dumps(output, indent=2, default=str))
        if args.evidence_out:
            args.evidence_out.parent.mkdir(parents=True, exist_ok=True)
            args.evidence_out.write_text(json.dumps(output, indent=2, default=str) + "\n", encoding="utf-8")
        return 0
    finally:
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())
