"""Budget read-side reporting (P13 split): status, forecast, usage history.

Mixed into BudgetManager so the transactional core (envelopes.py) and the
read-only queries each stay under the project's 400-line rule.
"""
from __future__ import annotations

import asyncio
from contextlib import closing
from datetime import timedelta
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from datetime import datetime

    from backend.budgets.envelopes import BudgetEnvelope


class BudgetReportingMixin:
    async def list_envelopes(self) -> list[BudgetEnvelope]:
        def _select():
            with closing(self._connect()) as conn:
                return conn.execute("SELECT * FROM envelopes ORDER BY scope, scope_id").fetchall()

        return [self._row_to_envelope(r) for r in await asyncio.to_thread(_select)]

    async def get_status(self, scope: str, scope_id: str) -> dict:
        def _status():
            with closing(self._connect()) as conn:
                row = conn.execute(
                    "SELECT * FROM envelopes WHERE scope=? AND scope_id=?", (scope, scope_id)
                ).fetchone()
                if row is None:
                    return None
                env = self._row_to_envelope(row)
                used, pending = self._used_pending(conn, env.id)
                available = {
                    "tokens": env.max_tokens - used["tokens"] - pending["tokens"] if env.max_tokens is not None else None,
                    "cost_usd": round(env.max_cost_usd - used["cost_usd"] - pending["cost_usd"], 8) if env.max_cost_usd is not None else None,
                    "requests": env.max_requests - used["requests"] - pending["requests"] if env.max_requests is not None else None,
                }
                return {"scope": scope, "scope_id": scope_id, "limits": env.limits(),
                        "used": used, "pending": pending, "available": available}

        return await asyncio.to_thread(_status)

    async def forecast_exhaustion(
        self, scope: str, scope_id: str, burn_rate: float
    ) -> datetime | None:
        """burn_rate is USD per second; returns when available cost runs out."""
        from backend.budgets.envelopes import _now

        status = await self.get_status(scope, scope_id)
        if status is None or status["limits"]["max_cost_usd"] is None or burn_rate <= 0:
            return None
        remaining = max(0.0, status["available"]["cost_usd"])
        return _now() + timedelta(seconds=remaining / burn_rate)

    async def envelope_usage_detail(self, scope: str, scope_id: str) -> dict | None:
        from backend.budgets.envelopes import envelope_id

        def _detail():
            with closing(self._connect()) as conn:
                row = conn.execute(
                    "SELECT * FROM envelopes WHERE scope=? AND scope_id=?", (scope, scope_id)
                ).fetchone()
                if row is None:
                    return None
                eid = envelope_id(scope, scope_id)
                used, pending = self._used_pending(conn, eid)
                reservations = [
                    dict(r) for r in conn.execute(
                        "SELECT * FROM reservations WHERE envelope_id=? ORDER BY reserved_at", (eid,)
                    ).fetchall()
                ]
                history = [
                    dict(r) for r in conn.execute(
                        "SELECT * FROM usage_history WHERE envelope_id=? ORDER BY id DESC LIMIT 200", (eid,)
                    ).fetchall()
                ]
                return {"scope": scope, "scope_id": scope_id, "used": used,
                        "pending": pending, "reservations": reservations, "history": history}

        return await asyncio.to_thread(_detail)
