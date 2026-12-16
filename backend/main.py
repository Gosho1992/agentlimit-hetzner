"""AgentLimit FastAPI application factory + lifespan.

Startup: signing key, evidence ledger, inference adapter + startup health check
(F1), hardened Docker runtime (if the daemon is reachable), session manager +
watchdog. Fail-closed: an unreachable daemon or unhealthy LLM is surfaced via
/ready and blocks the affected session modes — never hidden.
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from backend.api import auth, budgets, credentials, evidence, health, sessions
from backend.budgets.envelopes import BudgetManager
from backend.config import PROJECT_ROOT, settings
from backend.credentials.vault import CredentialVault
from backend.evidence.ledger import EvidenceLedger, SigningKey
from backend.inference.adapter import LLMAdapter
from backend.inference.gateway import InferenceGateway
from backend.inference.usage import UsageDB
from backend.orchestrator import run_agent_session
from backend.runtime.hetzner_docker import HardenedDockerRuntime
from backend.sessions import SessionManager

log = logging.getLogger("agentlimit")


@asynccontextmanager
async def lifespan(app: FastAPI):
    signing_key = SigningKey.load_or_create(settings.signing_key_file)
    ledger = EvidenceLedger(settings.ledger_path, signing_key, settings.runtime_class)
    adapter = LLMAdapter(settings)
    vault = CredentialVault(settings.vault_db_file, settings.master_key_file, settings)
    usage_db = UsageDB(settings.usage_db_file)
    budget_manager = BudgetManager(settings.budgets_db_file, ledger=ledger, cfg=settings)
    gateway = InferenceGateway(vault, usage_db, settings, budget_manager=budget_manager)
    runtime = None
    try:
        runtime = HardenedDockerRuntime(settings)
    except Exception as exc:
        log.warning("Docker runtime unavailable at startup: %s", exc)
    manager = SessionManager(runtime, ledger, settings, budgets=budget_manager)
    manager.set_agent_runner(lambda mgr, rec: run_agent_session(mgr, rec, adapter, gateway))
    await manager.start()

    app.state.signing_key = signing_key
    app.state.ledger = ledger
    app.state.adapter = adapter
    app.state.vault = vault
    app.state.usage_db = usage_db
    app.state.budgets = budget_manager
    app.state.gateway = gateway
    app.state.runtime = runtime
    app.state.manager = manager

    app.state.llm_health = await adapter.health()
    log.info(
        "startup LLM health: provider=%s model=%s ok=%s detail=%s",
        app.state.llm_health.provider, app.state.llm_health.model,
        app.state.llm_health.ok, app.state.llm_health.detail,
    )
    try:
        yield
    finally:
        await manager.shutdown()
        await gateway.aclose()
        await adapter.aclose()


def create_app() -> FastAPI:
    app = FastAPI(
        title="AgentLimit",
        version="1.0.0",
        description="Governed agent execution on Hardened Docker (shared-kernel).",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(sessions.router)
    app.include_router(evidence.router)
    app.include_router(credentials.router)
    app.include_router(budgets.router)

    dist = PROJECT_ROOT / "frontend" / "dist"
    if dist.exists():
        app.mount("/", StaticFiles(directory=str(dist), html=True), name="frontend")
    return app


app = create_app()
