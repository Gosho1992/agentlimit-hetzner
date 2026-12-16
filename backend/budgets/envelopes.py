"""Atomic budget envelopes + reservations (P13).

Envelopes cap spend at four scopes (session, credential, user, global).
check_and_reserve reads used + unexpired pending and inserts reservation rows
for ALL applicable envelopes in ONE BEGIN IMMEDIATE transaction, so concurrent
callers can never jointly exceed a limit. reconcile moves a reservation into
usage (overage vs estimate is evidenced as budget_overage); release drops it.

Enforcement split: tokens/cost/requests go through the gateway reservation
path; wall_clock/agent_steps are checked by the governor tick (no reservation).
Exceed -> BudgetExceededError -> session end-state BUDGET_EXCEEDED.
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import uuid
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from backend.budgets.reporting import BudgetReportingMixin
from backend.config import Settings, settings as default_settings

SCOPES = ("session", "credential", "user", "global")
GLOBAL_SCOPE_ID = "global"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS envelopes (
    scope TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    max_tokens INTEGER,
    max_cost_usd REAL,
    max_requests INTEGER,
    max_wall_clock_seconds REAL,
    max_agent_steps INTEGER,
    alert_thresholds TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (scope, scope_id)
);
CREATE TABLE IF NOT EXISTS reservations (
    id TEXT NOT NULL,
    envelope_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    reserved_tokens INTEGER NOT NULL,
    reserved_cost REAL NOT NULL,
    reserved_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    PRIMARY KEY (id, envelope_id)
);
CREATE TABLE IF NOT EXISTS envelope_usage (
    envelope_id TEXT PRIMARY KEY,
    tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0,
    requests INTEGER NOT NULL DEFAULT 0,
    wall_seconds REAL NOT NULL DEFAULT 0,
    steps INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS usage_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    envelope_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    tokens INTEGER NOT NULL,
    cost_usd REAL NOT NULL,
    ts TEXT NOT NULL
);
"""

_APPLICABLE_SQL = (
    "SELECT * FROM envelopes WHERE"
    " (scope='session' AND scope_id=?)"
    " OR (scope='credential' AND scope_id=?)"
    " OR (scope='user' AND scope_id=?)"
    " OR (scope='global' AND scope_id=?)"
    " ORDER BY CASE scope WHEN 'session' THEN 0 WHEN 'credential' THEN 1"
    " WHEN 'user' THEN 2 ELSE 3 END"
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(moment: datetime) -> str:
    return moment.isoformat(timespec="milliseconds")


def envelope_id(scope: str, scope_id: str) -> str:
    return f"{scope}:{scope_id}"


@dataclass(frozen=True)
class BudgetEnvelope:
    scope: str
    scope_id: str
    max_tokens: int | None = None
    max_cost_usd: float | None = None
    max_requests: int | None = None
    max_wall_clock_seconds: float | None = None
    max_agent_steps: int | None = None
    alert_thresholds: dict = field(
        default_factory=lambda: {"warn": 0.70, "throttle": 0.85, "kill": 1.00}
    )

    @property
    def id(self) -> str:
        return envelope_id(self.scope, self.scope_id)

    def limits(self) -> dict:
        return {
            "max_tokens": self.max_tokens,
            "max_cost_usd": self.max_cost_usd,
            "max_requests": self.max_requests,
            "max_wall_clock_seconds": self.max_wall_clock_seconds,
            "max_agent_steps": self.max_agent_steps,
        }


@dataclass(frozen=True)
class ReservationResult:
    exceeded: bool
    reservation_id: str | None = None
    envelope: BudgetEnvelope | None = None
    detail: str = ""
    numbers: dict = field(default_factory=dict)


class BudgetExceededError(Exception):
    def __init__(self, envelope: BudgetEnvelope, detail: str = "", numbers: dict | None = None):
        self.envelope = envelope
        self.numbers = numbers or {}
        super().__init__(f"budget exceeded on {envelope.id}: {detail}")


def _ctx_params(session_ctx: dict) -> tuple:
    return (
        session_ctx.get("session_id") or None,
        session_ctx.get("credential_id") or None,
        session_ctx.get("user_id") or None,
        GLOBAL_SCOPE_ID,
    )


class BudgetManager(BudgetReportingMixin):
    def __init__(self, db_path: Path, ledger=None, cfg: Settings | None = None):
        self._db_path = Path(db_path)
        self._ledger = ledger
        self._cfg = cfg or default_settings
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn:
            conn.executescript(_SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path, timeout=10, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=10000")
        return conn

    def _row_to_envelope(self, row: sqlite3.Row) -> BudgetEnvelope:
        return BudgetEnvelope(
            scope=row["scope"], scope_id=row["scope_id"],
            max_tokens=row["max_tokens"], max_cost_usd=row["max_cost_usd"],
            max_requests=row["max_requests"],
            max_wall_clock_seconds=row["max_wall_clock_seconds"],
            max_agent_steps=row["max_agent_steps"],
            alert_thresholds=json.loads(row["alert_thresholds"]),
        )

    async def upsert_envelope(self, env: BudgetEnvelope) -> None:
        def _upsert():
            with closing(self._connect()) as conn:
                conn.execute(
                    "INSERT INTO envelopes VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
                    " ON CONFLICT(scope, scope_id) DO UPDATE SET"
                    " max_tokens=excluded.max_tokens, max_cost_usd=excluded.max_cost_usd,"
                    " max_requests=excluded.max_requests,"
                    " max_wall_clock_seconds=excluded.max_wall_clock_seconds,"
                    " max_agent_steps=excluded.max_agent_steps,"
                    " alert_thresholds=excluded.alert_thresholds",
                    (
                        env.scope, env.scope_id, env.max_tokens, env.max_cost_usd,
                        env.max_requests, env.max_wall_clock_seconds, env.max_agent_steps,
                        json.dumps(env.alert_thresholds, sort_keys=True),
                    ),
                )

        await asyncio.to_thread(_upsert)

    async def delete_envelope(self, scope: str, scope_id: str) -> bool:
        def _delete():
            eid = envelope_id(scope, scope_id)
            with closing(self._connect()) as conn:
                conn.execute("BEGIN IMMEDIATE")
                cur = conn.execute("DELETE FROM envelopes WHERE scope=? AND scope_id=?", (scope, scope_id))
                conn.execute("DELETE FROM envelope_usage WHERE envelope_id=?", (eid,))
                conn.execute("DELETE FROM reservations WHERE envelope_id=?", (eid,))
                conn.execute("DELETE FROM usage_history WHERE envelope_id=?", (eid,))
                conn.execute("COMMIT")
                return cur.rowcount > 0

        return await asyncio.to_thread(_delete)

    def _used_pending(self, conn, eid: str) -> tuple[dict, dict]:
        used = conn.execute("SELECT * FROM envelope_usage WHERE envelope_id=?", (eid,)).fetchone()
        used_d = {
            "tokens": used["tokens"] if used else 0,
            "cost_usd": used["cost_usd"] if used else 0.0,
            "requests": used["requests"] if used else 0,
            "wall_seconds": used["wall_seconds"] if used else 0.0,
            "steps": used["steps"] if used else 0,
        }
        pend = conn.execute(
            "SELECT COALESCE(SUM(reserved_tokens),0) AS t,"
            " COALESCE(SUM(reserved_cost),0) AS c, COUNT(*) AS n"
            " FROM reservations WHERE envelope_id=?",
            (eid,),
        ).fetchone()
        return used_d, {"tokens": pend["t"], "cost_usd": pend["c"], "requests": pend["n"]}

    async def check_and_reserve(
        self, session_ctx: dict, est_tokens: int, est_cost: float, ttl_seconds: float | None = None
    ) -> ReservationResult:
        ttl = ttl_seconds if ttl_seconds is not None else self._cfg.budget_reservation_ttl_seconds

        def _reserve():
            with closing(self._connect()) as conn:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    now = _now()
                    conn.execute("DELETE FROM reservations WHERE expires_at <= ?", (_iso(now),))
                    rows = conn.execute(_APPLICABLE_SQL, _ctx_params(session_ctx)).fetchall()
                    if not rows:
                        conn.execute("COMMIT")
                        return ReservationResult(False, detail="no applicable envelopes")
                    failures = []
                    for row in rows:
                        env = self._row_to_envelope(row)
                        used, pending = self._used_pending(conn, env.id)
                        avail_t = env.max_tokens - used["tokens"] - pending["tokens"] if env.max_tokens is not None else None
                        avail_c = env.max_cost_usd - used["cost_usd"] - pending["cost_usd"] if env.max_cost_usd is not None else None
                        avail_r = env.max_requests - used["requests"] - pending["requests"] if env.max_requests is not None else None
                        headrooms = []
                        if avail_t is not None:
                            headrooms.append(avail_t - est_tokens)
                        if avail_c is not None:
                            headrooms.append(avail_c - est_cost)
                        if avail_r is not None:
                            headrooms.append(avail_r - 1)
                        if any(h < 0 for h in headrooms):
                            failures.append((min(headrooms), env, {
                                "limits": env.limits(), "used": used, "pending": pending,
                                "estimated_tokens": est_tokens, "estimated_cost": est_cost,
                            }))
                    if failures:
                        conn.execute("COMMIT")
                        _, env, numbers = min(failures, key=lambda f: f[0])
                        return ReservationResult(
                            True, None, env,
                            f"estimate {est_tokens} tok / ${est_cost:.6f} exceeds available",
                            {"scope": env.scope, "scope_id": env.scope_id, **numbers},
                        )
                    rid = uuid.uuid4().hex[:16]
                    expires = _iso(now + timedelta(seconds=ttl))
                    for row in rows:
                        env = self._row_to_envelope(row)
                        conn.execute(
                            "INSERT INTO reservations VALUES (?, ?, ?, ?, ?, ?, ?)",
                            (
                                rid, env.id, session_ctx.get("session_id", ""),
                                est_tokens, est_cost, _iso(now), expires,
                            ),
                        )
                    conn.execute("COMMIT")
                    return ReservationResult(False, rid)
                except Exception:
                    conn.execute("ROLLBACK")
                    raise

        return await asyncio.to_thread(_reserve)

    async def reconcile(self, reservation_id: str, actual_tokens: int, actual_cost: float) -> None:
        def _reconcile():
            with closing(self._connect()) as conn:
                conn.execute("BEGIN IMMEDIATE")
                rows = conn.execute("SELECT * FROM reservations WHERE id=?", (reservation_id,)).fetchall()
                if not rows:
                    conn.execute("COMMIT")
                    return None
                conn.execute("DELETE FROM reservations WHERE id=?", (reservation_id,))
                for row in rows:
                    conn.execute(
                        "INSERT INTO envelope_usage (envelope_id, tokens, cost_usd, requests)"
                        " VALUES (?, ?, ?, 1)"
                        " ON CONFLICT(envelope_id) DO UPDATE SET"
                        " tokens=tokens+excluded.tokens,"
                        " cost_usd=ROUND(cost_usd+excluded.cost_usd, 8),"
                        " requests=requests+1",
                        (row["envelope_id"], actual_tokens, actual_cost),
                    )
                    conn.execute(
                        "INSERT INTO usage_history (envelope_id, session_id, tokens, cost_usd, ts)"
                        " VALUES (?, ?, ?, ?, ?)",
                        (row["envelope_id"], row["session_id"], actual_tokens, actual_cost, _iso(_now())),
                    )
                conn.execute("COMMIT")
                first = rows[0]
                overage = (
                    actual_tokens > first["reserved_tokens"] or actual_cost > first["reserved_cost"]
                )
                return {
                    "session_id": first["session_id"],
                    "envelope_ids": [r["envelope_id"] for r in rows],
                    "reserved_tokens": first["reserved_tokens"],
                    "reserved_cost": first["reserved_cost"],
                    "actual_tokens": actual_tokens,
                    "actual_cost": actual_cost,
                    "overage": overage,
                }

        info = await asyncio.to_thread(_reconcile)
        if info and info["overage"] and self._ledger is not None:
            await self._ledger.append(
                info["session_id"], "budget_overage", {"severity": "warn", **info}
            )

    async def release(self, reservation_id: str) -> None:
        def _release():
            with closing(self._connect()) as conn:
                conn.execute("DELETE FROM reservations WHERE id=?", (reservation_id,))

        await asyncio.to_thread(_release)

    async def check_envelope_limits(
        self, session_ctx: dict, wall_seconds: float, steps: int
    ) -> BudgetEnvelope | None:
        """Engine-tick enforcement: wall_clock / agent_steps only (no reserve)."""
        def _check():
            with closing(self._connect()) as conn:
                rows = conn.execute(_APPLICABLE_SQL, _ctx_params(session_ctx)).fetchall()
                for row in rows:
                    env = self._row_to_envelope(row)
                    if env.max_wall_clock_seconds is not None and wall_seconds > env.max_wall_clock_seconds:
                        return env
                    if env.max_agent_steps is not None and steps > env.max_agent_steps:
                        return env
                return None

        return await asyncio.to_thread(_check)

    async def record_time_usage(self, session_ctx: dict, wall_seconds: float, steps: int) -> None:
        def _record():
            with closing(self._connect()) as conn:
                conn.execute("BEGIN IMMEDIATE")
                rows = conn.execute(_APPLICABLE_SQL, _ctx_params(session_ctx)).fetchall()
                for row in rows:
                    eid = envelope_id(row["scope"], row["scope_id"])
                    conn.execute(
                        "INSERT INTO envelope_usage (envelope_id, wall_seconds, steps)"
                        " VALUES (?, ?, ?)"
                        " ON CONFLICT(envelope_id) DO UPDATE SET"
                        " wall_seconds=MAX(wall_seconds, excluded.wall_seconds),"
                        " steps=MAX(steps, excluded.steps)",
                        (eid, wall_seconds, steps),
                    )
                conn.execute("COMMIT")

        await asyncio.to_thread(_record)
