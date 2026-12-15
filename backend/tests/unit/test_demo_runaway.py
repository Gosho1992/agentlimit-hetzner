"""P8 unit test: the deterministic runaway demo works on this machine (no Docker).

The simulated run is honestly labeled runtime_class="simulated"; the real-Docker
ladder proof lives in backend/tests/integration/test_runaway.py.
"""
from __future__ import annotations

from backend.evidence.verifier import verify_file
from backend.scripts.demo_runaway import run_fake_demo


async def test_fake_runaway_demo_full_ladder(tmp_path):
    result = await run_fake_demo(
        ledger_dir=str(tmp_path / "ledger"), key_path=str(tmp_path / "key")
    )
    assert result["status"] == "KILLED"
    assert result["ladder"] == ["ALERT", "RECOMMEND", "THROTTLE", "PAUSE", "KILL"]
    assert result["verified"] is True
    assert result["runtime_class"] == "simulated"
    verification = verify_file(result["ledger_path"], result["pubkey"])
    assert verification.ok, verification.summary()
