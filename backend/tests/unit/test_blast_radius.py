"""P14 unit tests: blast-radius allowed vs actual, violations, honest gaps."""
from __future__ import annotations

import json
import zipfile

import pytest

from backend.config import settings
from backend.evidence.blast_radius import BlastRadiusTracker
from backend.evidence.ledger import EvidenceLedger, SigningKey
from backend.evidence.packs import generate_pack
from backend.governance.thresholds import Budgets, UsageCounters
from backend.sessions import SessionRecord


@pytest.fixture
def tracker():
    return BlastRadiusTracker.from_session("s1", settings, "agent", "c1")


def test_allowed_equals_actual_verified(tracker):
    tracker.record_actual("code_executed", {"code": "open('/workspace/out.txt', 'w').write('x')"})
    tracker.record_actual("tool_invoked", {"tool": "finish"})
    tracker.record_actual("credential_used", {"credential_id": "c1"})
    report = tracker.generate_report()
    assert report.containment_verified is True
    assert report.violations == []
    assert report.actual["tools"] == ["execute_code", "finish"]
    assert "/workspace/out.txt" in report.actual["file_paths"]
    assert report.actual["credentials"] == ["c1"]
    assert report.runtime_class == "hardened_docker_shared_kernel"


def test_network_attempt_while_none_is_violation(tracker):
    tracker.record_actual("network_attempt", {"target": "1.1.1.1:53"})
    report = tracker.generate_report()
    assert report.containment_verified is False
    assert any(v["kind"] == "network" for v in report.violations)
    assert len(report.actual["network_attempts"]) == 1


def test_unused_permissions_listed(tracker):
    tracker.record_actual("code_executed", {"code": "print(1)"})
    report = tracker.generate_report()
    assert report.unused_permissions["tools"] == ["finish"]
    assert report.unused_permissions["filesystem"] == ["/tmp"]
    assert report.unused_permissions["credentials"] == ["c1"]
    assert report.unused_permissions["network"] == []


def test_path_outside_allowed_is_violation(tracker):
    tracker.record_actual("file_path", {"path": "/etc/passwd"})
    report = tracker.generate_report()
    assert report.containment_verified is False
    assert any(v["kind"] == "filesystem" and v["actual"] == "/etc/passwd" for v in report.violations)


def test_unknown_tool_and_credential_are_violations(tracker):
    tracker.record_actual("tool_invoked", {"tool": "deploy"})
    tracker.record_actual("credential_used", {"credential_id": "other"})
    report = tracker.generate_report()
    kinds = {v["kind"] for v in report.violations}
    assert kinds == {"tool", "credential"}
    assert report.containment_verified is False


def test_failed_probe_check_is_violation(tracker):
    tracker.record_probe(
        {
            "network_isolation": {"passed": False, "detail": "outbound connect succeeded"},
            "guest_identity": {"passed": True, "detail": "ok"},
        }
    )
    report = tracker.generate_report()
    assert report.containment_verified is False
    assert any(v["kind"] == "network" for v in report.violations)
    assert len(report.actual["network_attempts"]) == 1


def test_telemetry_gap_is_not_a_violation(tracker):
    tracker.record_actual("code_executed", {"code": "print(1)"})
    tracker.record_gap("governor", "stats sampling timed out")
    report = tracker.generate_report()
    assert report.evidence_gaps and report.evidence_gaps[0]["source"] == "governor"
    assert report.containment_verified is True  # gaps are honest limits, not violations


async def test_gap_pack_generates_with_gaps_listed(tracker, tmp_path):
    tracker.record_actual("code_executed", {"code": "print(1)"})
    tracker.record_gap("governor", "stats sampling timed out")
    key = SigningKey.load_or_create(tmp_path / "key")
    ledger = EvidenceLedger(tmp_path / "ledger", key, settings.runtime_class)
    await ledger.append("s1", "session_created", {"mode": "direct"})
    await ledger.append("s1", "session_killed", {"clean": False, "error": "governor kill"})
    await ledger.append("s1", "termination_verification", {"verified": True, "detail": "gone"})
    record = SessionRecord(
        id="s1", mode="direct", role="operator",
        budgets=Budgets.from_settings(settings), status="KILLED", clean=False,
        error="governor kill", usage=UsageCounters(10, 0.001),
        runtime_class=settings.runtime_class, blast_radius=tracker,
    )
    zip_path = generate_pack("s1", tmp_path / "out", ledger=ledger, record=record)
    assert zip_path.exists()
    with zipfile.ZipFile(zip_path) as zf:
        blast = json.loads(zf.read("blast_radius.json"))
    assert blast["evidence_gaps"][0]["reason"] == "stats sampling timed out"
    assert blast["containment_verified"] is True
