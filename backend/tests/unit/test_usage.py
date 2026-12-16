"""P12 unit tests: usage metering record + aggregates (no Docker needed)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from backend.inference.usage import UsageDB


@pytest.fixture
def usage_db(tmp_path):
    return UsageDB(tmp_path / "usage.db")


async def seed(usage_db):
    await usage_db.record_usage(
        session_id="s1", credential_id="cA", provider="openai", model="gpt-4o-mini",
        input_tokens=100, output_tokens=50, cached_tokens=10, reasoning_tokens=5,
        cost_usd=0.01, request_count=1,
    )
    await usage_db.record_usage(
        session_id="s2", credential_id="cA", provider="openai", model="gpt-4o-mini",
        input_tokens=200, output_tokens=100, cost_usd=0.02, request_count=1,
    )
    await usage_db.record_usage(
        session_id="s1", credential_id="cB", provider="qwen", model="qwen-plus",
        input_tokens=50, output_tokens=25, cost_usd=0.005, request_count=2,
    )


async def test_record_returns_row_id(usage_db):
    row_id = await usage_db.record_usage(
        session_id="s1", credential_id="cA", provider="openai", model="gpt-4o-mini",
        input_tokens=1, output_tokens=2, cost_usd=0.0,
    )
    assert row_id >= 1


async def test_by_credential_aggregates(usage_db):
    await seed(usage_db)
    rows = {r["credential_id"]: r for r in await usage_db.by_credential()}
    assert set(rows) == {"cA", "cB"}
    a = rows["cA"]
    assert a["input_tokens"] == 300 and a["output_tokens"] == 150
    assert a["cached_tokens"] == 10 and a["reasoning_tokens"] == 5
    assert a["cost_usd"] == pytest.approx(0.03)
    assert a["request_count"] == 2 and a["records"] == 2
    b = rows["cB"]
    assert b["input_tokens"] == 50 and b["output_tokens"] == 25
    assert b["cost_usd"] == pytest.approx(0.005)
    assert b["request_count"] == 2 and b["records"] == 1


async def test_by_session_aggregates(usage_db):
    await seed(usage_db)
    rows = {r["session_id"]: r for r in await usage_db.by_session()}
    assert set(rows) == {"s1", "s2"}
    s1 = rows["s1"]
    assert s1["input_tokens"] == 150 and s1["output_tokens"] == 75
    assert s1["cost_usd"] == pytest.approx(0.015)
    assert s1["request_count"] == 3 and s1["records"] == 2
    s2 = rows["s2"]
    assert s2["input_tokens"] == 200 and s2["output_tokens"] == 100
    assert s2["records"] == 1


async def test_summary_totals(usage_db):
    await seed(usage_db)
    summary = await usage_db.summary()
    assert summary["input_tokens"] == 350 and summary["output_tokens"] == 175
    assert summary["cached_tokens"] == 10 and summary["reasoning_tokens"] == 5
    assert summary["cost_usd"] == pytest.approx(0.035)
    assert summary["request_count"] == 4 and summary["records"] == 3


async def test_since_filter(usage_db):
    await seed(usage_db)
    future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(timespec="milliseconds")
    assert (await usage_db.summary(future))["records"] == 0
    assert await usage_db.by_credential(future) == []
    assert await usage_db.by_session(future) == []
    past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(timespec="milliseconds")
    assert (await usage_db.summary(past))["records"] == 3


async def test_empty_summary_is_zero(usage_db):
    summary = await usage_db.summary()
    assert summary["records"] == 0
    assert summary["input_tokens"] == 0 and summary["cost_usd"] == 0.0
    assert await usage_db.by_credential() == []
    assert await usage_db.by_session() == []
