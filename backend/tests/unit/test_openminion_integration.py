"""Tests for the narrow OpenMinion/AgentLimit workflow.

The test suite uses a fake AgentLimit client; it does not claim model-backed
or Docker-backed evidence. The SDK-specific assertions are skipped when the
optional pinned SDK is not installed in the test interpreter.
"""
from __future__ import annotations

import json

import pytest

pytest.importorskip("openminion")

from backend.openminion_integration.agent import build_tools  # noqa: E402


class FakeClient:
    allowed_scenarios = frozenset({"useful_work"})

    def inspect(self):
        return {"readiness": {"ready": True, "runtime_class": "simulated"}}

    def start_useful_work(self):
        return {"id": "abc123", "status": "RUNNING"}

    def wait_for_terminal(self, session_id, *, timeout_seconds):
        assert session_id == "abc123"
        assert timeout_seconds == 60
        return {"id": session_id, "status": "COMPLETED", "runtime_class": "simulated"}

    def evidence(self, session_id):
        return {
            "session_id": session_id,
            "runtime_class": "simulated",
            "verification": {"ok": True},
        }


def test_public_sdk_import_and_tool_registration():
    tools = build_tools(FakeClient())
    assert [tool.tool_decl.name for tool in tools] == [
        "inspect_agentlimit",
        "start_safe_workload",
        "wait_for_agentlimit_session",
        "retrieve_signed_evidence",
    ]
    assert tools[0].tool_decl.min_scope == "READ_ONLY"
    assert tools[1].tool_decl.min_scope == "WRITE_SAFE"


def test_tools_execute_deterministically_with_fake_client():
    inspect_tool, start_tool, wait_tool, evidence_tool = build_tools(FakeClient())
    assert json.loads(inspect_tool())["readiness"]["ready"] is True
    assert json.loads(start_tool("useful_work"))["status"] == "RUNNING"
    assert json.loads(wait_tool("abc123"))["status"] == "COMPLETED"
    evidence = json.loads(evidence_tool("abc123"))
    assert evidence["runtime_class_label"] == "simulated"
    assert evidence["verification"]["ok"] is True


def test_arbitrary_scenario_is_rejected():
    start_tool = build_tools(FakeClient())[1]
    with pytest.raises(ValueError, match="only useful_work"):
        start_tool("runaway")


def test_invalid_session_id_is_rejected_by_client():
    from backend.openminion_integration.client import AgentLimitClient, AgentLimitClientError

    client = AgentLimitClient("http://example.invalid", http_client=object())
    with pytest.raises(AgentLimitClientError, match="invalid session_id"):
        client.wait_for_terminal("bad id")
