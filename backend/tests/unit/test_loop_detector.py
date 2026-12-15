"""P11 unit tests: tool-classified loop & no-progress detection.

Pure detector tests — no Docker, no provider. Timestamps are synthetic so stall
windows are exercised deterministically on Windows.
"""
from __future__ import annotations

import re

from backend.config import Settings
from backend.governance.actions import ActionRecord, fingerprint
from backend.governance.loop_detector import LoopDetector, classify_tool


def make_cfg(**kw) -> Settings:
    base = dict(
        loop_repetition_window=5,
        loop_ping_pong_window=8,
        loop_stall_seconds=30.0,
        loop_max_retries_per_tool=3,
        loop_hard_stop_seconds=120.0,
    )
    base.update(kw)
    return Settings(_env_file=None, **base)


def action(detector_step: int, tool: str, args: str, result: str, *,
           state_change: bool = False, tokens: int = 100, cost: float = 0.001,
           t0: float = 1_000_000.0, dt: float = 1.0) -> ActionRecord:
    return ActionRecord(
        session_id="s", agent_id="a", step_number=detector_step, tool_name=tool,
        args_fingerprint=fingerprint(args), result_fingerprint=fingerprint(result),
        state_change=state_change, tokens_used=tokens, cost_usd=cost,
        execution_time_seconds=0.1, parent_action_id=None, timestamp=t0 + detector_step * dt,
    )


def test_classify_tool_keywords():
    assert classify_tool("list_files") == "read_only"
    assert classify_tool("read_file") == "read_only"
    assert classify_tool("get_status") == "read_only"
    assert classify_tool("describe_cluster") == "read_only"
    assert classify_tool("check_health") == "read_only"
    assert classify_tool("write_file") == "write"
    assert classify_tool("create_issue") == "write"
    assert classify_tool("modify_config") == "write"
    assert classify_tool("update_record") == "write"
    assert classify_tool("retry_request") == "retry"
    assert classify_tool("poll_job") == "retry"
    assert classify_tool("wait_for") == "retry"
    assert classify_tool("delete_row") == "high_impact"
    assert classify_tool("deploy_app") == "high_impact"
    assert classify_tool("publish_post") == "high_impact"
    assert classify_tool("send_email") == "high_impact"
    assert classify_tool("execute_code") == "high_impact"
    assert classify_tool("drop_table") == "high_impact"


def test_read_only_status_poll_changing_results_no_detection():
    detector = LoopDetector(make_cfg())
    for i in range(6):
        detection = detector.record_action(
            action(i, "get_status", "job=42", result=f"progress={i}", state_change=True)
        )
    assert detection is None


def test_read_only_identical_x5_low_confidence():
    detector = LoopDetector(make_cfg())
    detection = None
    for i in range(5):
        detection = detector.record_action(action(i, "read_file", "path=/x", "same-content"))
    assert detection is not None
    assert detection.detection_type == "repetition"
    assert detection.tool_class == "read_only"
    assert detection.confidence <= 0.5


def test_write_identical_x3_high_confidence():
    detector = LoopDetector(make_cfg())
    detection = None
    for i in range(3):
        detection = detector.record_action(action(i, "write_file", "path=/x", "ok"))
    assert detection is not None
    assert detection.detection_type == "repetition"
    assert detection.confidence >= 0.8


def test_retry_fourth_identical_attempt_detected():
    detector = LoopDetector(make_cfg())
    detection = None
    for i in range(4):
        detection = detector.record_action(action(i, "retry_request", "job=42", "pending"))
        if i < 3:
            assert detection is None
    assert detection is not None
    assert detection.detection_type == "repetition"
    assert detection.tool_class == "retry"


def test_ping_pong_list_read_four_cycles_detected():
    detector = LoopDetector(make_cfg())
    detection = None
    for i in range(8):
        tool, args = ("list_files", "dir=/x") if i % 2 == 0 else ("read_file", "path=/x/a")
        detection = detector.record_action(action(i, tool, args, result=tool))
    assert detection is not None
    assert detection.detection_type == "ping_pong"
    assert "x4" in detection.pattern


def test_no_progress_45s_capped_at_07():
    detector = LoopDetector(make_cfg())
    detection = None
    for i in range(4):
        detection = detector.record_action(
            action(i, "read_file", f"page={i}", f"content-{i}", tokens=200, dt=15.0)
        )
    assert detection is not None
    assert detection.detection_type == "no_progress"
    assert detection.confidence <= 0.7
    assert detection.burn_tokens_per_min > 0


def test_no_progress_combined_with_repetition_exceeds_08():
    detector = LoopDetector(make_cfg())
    detection = None
    for i in range(3):
        detection = detector.record_action(
            action(i, "write_file", "path=/x", "ok", tokens=200, dt=15.0)
        )
    assert detection is not None
    assert detection.detection_type == "no_progress"
    assert detection.confidence > 0.8
    assert "repetition" in detection.pattern


def test_high_impact_delete_identical_x2_detected():
    detector = LoopDetector(make_cfg())
    detection = None
    for i in range(2):
        detection = detector.record_action(action(i, "delete_row", "table=t id=1", "deleted"))
    assert detection is not None
    assert detection.detection_type == "repetition"
    assert detection.tool_class == "high_impact"
    assert detection.confidence > 0.8


def test_fingerprints_contain_no_raw_payload():
    secret_args = {"api_key": "sk-SUPERSECRETVALUE-123", "path": "/etc/shadow"}
    secret_result = "password=hunter2 token=abc123secret"
    record = action(0, "execute_code", secret_args, secret_result)
    for fp in (record.args_fingerprint, record.result_fingerprint):
        assert re.fullmatch(r"[0-9a-f]{64}", fp)
        assert "SUPERSECRET" not in fp
        assert "hunter2" not in fp
        assert "sk-" not in fp
    assert "SUPERSECRET" not in record.signature
    payload = record.evidence_payload()
    assert "SUPERSECRET" not in str(payload)
    assert "hunter2" not in str(payload)


def test_buffer_rolls_at_100():
    detector = LoopDetector(make_cfg())
    for i in range(150):
        detector.record_action(action(i, "get_status", f"job={i}", f"ok-{i}", state_change=True))
    assert len(detector.buffer) == 100
    assert detector.buffer[-1].step_number == 149