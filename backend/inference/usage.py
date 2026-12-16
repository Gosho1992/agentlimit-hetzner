"""Per-call usage metering (P12): one row per gateway inference call.

Records token breakdown (input/output/cached/reasoning), cost from the pricing
registry, and request counts. Aggregates by credential, by session, and overall.
Failed/billed attempts are recorded too (zero tokens when the provider returned
no usage block), so spend attempts are never invisible.
"""
from __future__ import annotations

import asyncio
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS usage_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    credential_id TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    input_tokens INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    cached_tokens INTEGER NOT NULL DEFAULT 0,
    reasoning_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL,
    request_count INTEGER NOT NULL DEFAULT 1,
    ts TEXT NOT NULL
)
"""

_SUMS = (
    "SUM(input_tokens) AS input_tokens, SUM(output_tokens) AS output_tokens,"
    " SUM(cached_tokens) AS cached_tokens, SUM(reasoning_tokens) AS reasoning_tokens,"
    " ROUND(SUM(cost_usd), 8) AS cost_usd, SUM(request_count) AS request_count,"
    " COUNT(*) AS records"
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class UsageDB:
    def __init__(self, db_path: Path):
        self._db_path = Path(db_path)
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn, conn:
            conn.execute(_SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path)
        conn.row_factory = sqlite3.Row
        return conn

    async def record_usage(
        self,
        *,
        session_id: str,
        credential_id: str,
        provider: str,
        model: str,
        input_tokens: int,
        output_tokens: int,
        cached_tokens: int = 0,
        reasoning_tokens: int = 0,
        cost_usd: float = 0.0,
        request_count: int = 1,
    ) -> int:
        def _insert():
            with closing(self._connect()) as conn, conn:
                cur = conn.execute(
                    "INSERT INTO usage_records (session_id, credential_id, provider, model,"
                    " input_tokens, output_tokens, cached_tokens, reasoning_tokens,"
                    " cost_usd, request_count, ts)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        session_id, credential_id, provider, model,
                        input_tokens, output_tokens, cached_tokens, reasoning_tokens,
                        cost_usd, request_count, _now_iso(),
                    ),
                )
                return cur.lastrowid

        return await asyncio.to_thread(_insert)

    def _aggregate(self, group_by: str | None, since: str | None) -> list[dict]:
        sql = f"SELECT {_SUMS}"
        if group_by:
            sql = f"SELECT {group_by}, {_SUMS}"
        sql += " FROM usage_records"
        params: tuple = ()
        if since:
            sql += " WHERE ts >= ?"
            params = (since,)
        if group_by:
            sql += f" GROUP BY {group_by} ORDER BY {group_by}"
        with closing(self._connect()) as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    async def by_credential(self, since: str | None = None) -> list[dict]:
        return await asyncio.to_thread(self._aggregate, "credential_id, provider", since)

    async def by_session(self, since: str | None = None) -> list[dict]:
        return await asyncio.to_thread(self._aggregate, "session_id", since)

    async def summary(self, since: str | None = None) -> dict:
        rows = await asyncio.to_thread(self._aggregate, None, since)
        totals = rows[0] if rows else {}
        return {
            "since": since,
            "input_tokens": totals.get("input_tokens") or 0,
            "output_tokens": totals.get("output_tokens") or 0,
            "cached_tokens": totals.get("cached_tokens") or 0,
            "reasoning_tokens": totals.get("reasoning_tokens") or 0,
            "cost_usd": totals.get("cost_usd") or 0.0,
            "request_count": totals.get("request_count") or 0,
            "records": totals.get("records") or 0,
        }
