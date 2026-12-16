"""Agent orchestrator (legacy feature 2, F1, F8).

Pre-call inference reservation against the session budget, adapter-level retries,
spend caps, and fail-closed outcomes: any InferenceError -> INFERENCE_FAILED
(never a clean close). Inference results are discarded if the session was revoked
(killed) while the call was in flight.
"""
from __future__ import annotations

import json
import re
import time

from backend.budgets.envelopes import BudgetExceededError
from backend.governance.actions import ActionRecord, fingerprint
from backend.governance.thresholds import UsageCounters
from backend.inference.adapter import (
    InferenceError,
    InferenceResult,
    LLMAdapter,
    estimate_prompt_tokens,
)
from backend.inference.pricing import estimate_cost
from backend.runtime.base import RuntimeGoneError
from backend.sessions import TERMINAL_STATES, SessionManager, SessionRecord

SYSTEM_PROMPT = (
    "You are a governed coding agent running inside an isolated sandbox. "
    "You may only respond with a single JSON object, no prose, no code fences:\n"
    '{"action": "exec", "code": "<python code to run in /workspace>"}\n'
    '{"action": "finish", "summary": "<what was accomplished>"}\n'
    "Work step by step. Keep code short and self-contained. Finish as soon as "
    "the task is done. Budgets are enforced; long-running or expensive work is "
    "throttled, paused, or killed."
)

MAX_STEPS = 12
CALL_MAX_TOKENS = 1024


def parse_action(text: str) -> dict | None:
    cleaned = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", cleaned, re.DOTALL)
    if fence:
        cleaned = fence.group(1).strip()
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        action = json.loads(cleaned[start : end + 1])
    except json.JSONDecodeError:
        return None
    if not isinstance(action, dict):
        return None
    if action.get("action") == "finish" and isinstance(action.get("summary"), str):
        return action
    if action.get("action") == "exec" and isinstance(action.get("code"), str):
        return action
    return None




async def run_agent_session(
    manager: SessionManager,
    record: SessionRecord,
    adapter: LLMAdapter,
    gateway=None,
) -> None:
    ledger = manager.ledger
    messages: list[dict] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": record.task},
    ]
    last_result_fp: str | None = None
    last_action_id: str | None = None
    byok = bool(record.credential_id) and gateway is not None
    try:
        if byok:
            provider, model = await gateway.credential_model(record.credential_id)
        else:
            provider, model = adapter.provider, adapter.model
        for _step in range(MAX_STEPS):
            if record.revoked.is_set():
                return
            record.agent_steps += 1
            prompt_est = estimate_prompt_tokens(messages)
            reserved_dollars = estimate_cost(
                model, provider, prompt_est, CALL_MAX_TOKENS
            )
            if (
                record.usage.dollars + reserved_dollars > record.budgets.dollars
                or record.usage.tokens + prompt_est + CALL_MAX_TOKENS > record.budgets.tokens
            ):
                await ledger.append(
                    record.id, "inference_reserved",
                    {"tokens": prompt_est + CALL_MAX_TOKENS, "dollars": reserved_dollars, "rejected": True},
                )
                await manager.finish(
                    record, "BUDGET_EXCEEDED", clean=False,
                    error="spend cap: reservation would exceed budget",
                )
                return
            await ledger.append(
                record.id, "inference_reserved",
                {"tokens": prompt_est + CALL_MAX_TOKENS, "dollars": reserved_dollars, "rejected": False},
            )
            try:
                record.inference_in_flight = True
                if byok:
                    result: InferenceResult = await gateway.call(
                        record.id, record.credential_id, messages,
                        max_tokens=CALL_MAX_TOKENS, user_id=record.role,
                    )
                else:
                    result = await adapter.complete(messages, max_tokens=CALL_MAX_TOKENS)
            except BudgetExceededError as exc:
                record.inference_in_flight = False
                await ledger.append(record.id, "budget_exceeded", exc.numbers)
                await manager.finish(
                    record, "BUDGET_EXCEEDED", clean=False, error=str(exc)
                )
                return
            except InferenceError as exc:
                record.inference_in_flight = False
                await ledger.append(
                    record.id, "inference_call",
                    {"ok": False, "error_kind": exc.kind.value, "error": str(exc)},
                )
                await manager.finish(
                    record, "INFERENCE_FAILED", clean=False,
                    error=f"inference {exc.kind.value}: {exc}",
                )
                return
            finally:
                record.inference_in_flight = False
            if record.revoked.is_set():
                # manager.kill already evidenced the revocation before the terminal event
                return
            if byok and record.blast_radius:
                record.blast_radius.record_actual(
                    "credential_used", {"credential_id": record.credential_id}
                )
            manager.commit_usage(record, result.usage.total_tokens, result.cost_usd)
            call_payload = {
                "ok": True,
                "tokens": result.usage.total_tokens,
                "cost_usd": result.cost_usd,
                "model": result.model,
                "provider": result.provider,
                "latency_ms": round(result.latency_ms, 1),
            }
            await ledger.append(record.id, "inference_call", call_payload)
            manager.broadcast(record, "inference", call_payload)

            action = parse_action(result.text)
            if action is None:
                messages.append({"role": "assistant", "content": result.text})
                messages.append(
                    {"role": "user", "content": "Invalid response. Reply with ONE JSON object: exec or finish."}
                )
                continue
            if action["action"] == "finish":
                if record.blast_radius:
                    record.blast_radius.record_actual("tool_invoked", {"tool": "finish"})
                await ledger.append(record.id, "exec_result", {"finish_summary": action["summary"]})
                await manager.record_action(record, ActionRecord(
                    session_id=record.id, agent_id=record.id, step_number=_step + 1,
                    tool_name="finish",
                    args_fingerprint=fingerprint(action["summary"]),
                    result_fingerprint=fingerprint(action["summary"]),
                    state_change=True, tokens_used=result.usage.total_tokens,
                    cost_usd=result.cost_usd, execution_time_seconds=0.0,
                    parent_action_id=last_action_id, timestamp=time.time(),
                ))
                await manager.finish(record, "COMPLETED", clean=True)
                return
            if record.blast_radius:
                record.blast_radius.record_actual("code_executed", {"code": action["code"]})
            exec_result = await manager.runtime.exec_code(
                record.handle, action["code"], timeout=min(60.0, record.budgets.wall_seconds)
            )
            payload = {
                "exit_code": exec_result.exit_code,
                "stdout": exec_result.stdout[:4000],
                "stderr": exec_result.stderr[:4000],
                "timed_out": exec_result.timed_out,
                "duration_ms": exec_result.duration_ms,
            }
            result_fp = fingerprint({
                "exit_code": exec_result.exit_code, "stdout": exec_result.stdout,
                "stderr": exec_result.stderr, "timed_out": exec_result.timed_out,
            })
            await manager.record_action(record, ActionRecord(
                session_id=record.id, agent_id=record.id, step_number=_step + 1,
                tool_name="execute_code",
                args_fingerprint=fingerprint(action["code"]),
                result_fingerprint=result_fp,
                state_change=last_result_fp is None or result_fp != last_result_fp,
                tokens_used=result.usage.total_tokens, cost_usd=result.cost_usd,
                execution_time_seconds=exec_result.duration_ms / 1000.0,
                parent_action_id=last_action_id, timestamp=time.time(),
            ))
            last_result_fp = result_fp
            last_action_id = f"{record.id}:{_step + 1}"
            if record.status not in TERMINAL_STATES:
                await ledger.append(record.id, "exec_result", payload)
                manager.broadcast(record, "exec", payload)
            if (
                record.revoked.is_set()
                or record.status in TERMINAL_STATES
                or (record.governor and (record.governor.finished or record.governor.kill_in_progress))
            ):
                return
            messages.append({"role": "assistant", "content": result.text})
            messages.append(
                {
                    "role": "user",
                    "content": json.dumps(
                        {"exit_code": payload["exit_code"], "stdout": payload["stdout"][:1500], "stderr": payload["stderr"][:1500], "timed_out": payload["timed_out"]}
                    ),
                }
            )
        await manager.finish(record, "FAILED", clean=False, error="agent step cap reached")
    except RuntimeGoneError:
        pass  # governor handles vanished containers fail-closed
    except KeyError as exc:
        # BYOK credential deleted or unknown: fail-closed, never a clean close.
        await manager.finish(
            record, "INFERENCE_FAILED", clean=False, error=f"credential unavailable: {exc}"
        )
    except Exception as exc:
        await manager.finish(record, "FAILED", clean=False, error=str(exc))
