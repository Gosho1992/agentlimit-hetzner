"""AgentLimit configuration — the single source of truth (F5).

Every default (budgets, ladder thresholds, caps, container limits) lives here.
The API exposes these via /api/defaults and the frontend reads them from there;
nothing hardcodes a second copy.
"""
from __future__ import annotations

import platform
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent

ProviderName = Literal["openai", "qwen", "anthropic", "ollama", "openrouter"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    deployment_profile: Literal["hetzner_docker"] = "hetzner_docker"
    access_token: str = ""
    guest_mode: bool = True
    cookie_secure: bool = False
    host: str = "127.0.0.1"
    port: int = 8000

    # Inference (F1): provider-agnostic, env-driven.
    llm_provider: ProviderName = "openai"
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = ""
    llm_timeout_seconds: float = 60.0
    llm_health_timeout_seconds: float = 10.0
    llm_max_retries: int = 2
    llm_input_price_per_mtok: float | None = None
    llm_output_price_per_mtok: float | None = None

    # Session budgets (SSOT defaults; per-session overrides may only tighten).
    budget_cpu_seconds: float = 30.0
    budget_memory_mb: int = 256
    budget_tokens: int = 20_000
    budget_wall_seconds: float = 300.0
    budget_dollars: float = 0.50

    # Governance ladder + fail-closed policy (F8).
    governor_sample_ms: int = 500
    throttle_cpu_fraction: float = 0.25
    pause_grace_seconds: float = 10.0
    governor_error_kill_streak: int = 5
    watchdog_stall_seconds: float = 15.0
    ladder_alert: float = 0.70
    ladder_recommend: float = 0.80
    ladder_throttle: float = 0.85
    ladder_pause: float = 0.95
    ladder_kill: float = 1.00

    # Loop & no-progress detection (P11). Adds a signal; resource budgets above
    # remain independent safeguards.
    loop_repetition_window: int = 5
    loop_ping_pong_window: int = 8
    loop_stall_seconds: float = 30.0
    loop_max_retries_per_tool: int = 3
    loop_hard_stop_seconds: float = 120.0

    # Global caps + guest mode.
    max_concurrent_sessions: int = 4
    max_sessions_per_hour: int = 20
    max_tokens_per_day: int = 200_000
    guest_max_concurrent_sessions: int = 1
    guest_max_sessions_per_hour: int = 5
    guest_max_tokens_per_day: int = 20_000
    login_rate_limit_per_minute: int = 5

    # Hardened Docker runtime (F2).
    container_image: str = "python:3.11-alpine"
    container_mem_limit: str = "256m"
    container_cpu_quota: int = 100_000
    container_cpu_period: int = 100_000
    container_pids_limit: int = 64
    tmpfs_tmp_size: str = "16m"
    tmpfs_workspace_size: str = "64m"
    seccomp_profile_path: str = "deploy/seccomp-restrictive.json"
    apparmor_profile: str = "agentlimit"
    runtime_class: str = "hardened_docker_shared_kernel"
    runtime_label: str = "Hardened Docker (shared-kernel)"

    # Evidence + persistence.
    data_dir: str = "data"
    ledger_dir: str = "data/ledger"
    signing_key_path: str = "data/keys/ed25519.key"

    # BYOK vault + usage metering (P12). Provider keys never leave the control
    # plane; the sandbox env stays empty.
    master_key_path: str = "backend/.master.key"
    vault_db_path: str = "data/vault/credentials.db"
    usage_db_path: str = "data/usage/usage.db"

    # Atomic budget reservations + envelopes (P13).
    budgets_db_path: str = "data/budgets/budgets.db"
    budget_reservation_ttl_seconds: float = 120.0

    @property
    def is_linux(self) -> bool:
        return platform.system() == "Linux"

    @property
    def use_cgroup_enforcement(self) -> bool:
        """Cgroup v2 enforcement only on Linux with cgroup v2 mounted (F3)."""
        return self.is_linux and Path("/sys/fs/cgroup/cgroup.controllers").exists()

    def _resolve(self, value: str) -> Path:
        p = Path(value)
        return p if p.is_absolute() else PROJECT_ROOT / p

    @property
    def data_path(self) -> Path:
        return self._resolve(self.data_dir)

    @property
    def ledger_path(self) -> Path:
        return self._resolve(self.ledger_dir)

    @property
    def signing_key_file(self) -> Path:
        return self._resolve(self.signing_key_path)

    @property
    def seccomp_file(self) -> Path:
        return self._resolve(self.seccomp_profile_path)

    @property
    def master_key_file(self) -> Path:
        return self._resolve(self.master_key_path)

    @property
    def vault_db_file(self) -> Path:
        return self._resolve(self.vault_db_path)

    @property
    def usage_db_file(self) -> Path:
        return self._resolve(self.usage_db_path)

    @property
    def budgets_db_file(self) -> Path:
        return self._resolve(self.budgets_db_path)

    def public_defaults(self) -> dict:
        """SSOT payload served at /api/defaults and consumed by the frontend."""
        return {
            "deployment_profile": self.deployment_profile,
            "runtime_class": self.runtime_class,
            "runtime_label": self.runtime_label,
            "budgets": {
                "cpu_seconds": self.budget_cpu_seconds,
                "memory_mb": self.budget_memory_mb,
                "tokens": self.budget_tokens,
                "wall_seconds": self.budget_wall_seconds,
                "dollars": self.budget_dollars,
            },
            "ladder": {
                "ALERT": self.ladder_alert,
                "RECOMMEND": self.ladder_recommend,
                "THROTTLE": self.ladder_throttle,
                "PAUSE": self.ladder_pause,
                "KILL": self.ladder_kill,
            },
            "governor_sample_ms": self.governor_sample_ms,
            "pause_grace_seconds": self.pause_grace_seconds,
            "caps": {
                "max_concurrent_sessions": self.max_concurrent_sessions,
                "max_sessions_per_hour": self.max_sessions_per_hour,
                "max_tokens_per_day": self.max_tokens_per_day,
            },
            "guest_caps": {
                "max_concurrent_sessions": self.guest_max_concurrent_sessions,
                "max_sessions_per_hour": self.guest_max_sessions_per_hour,
                "max_tokens_per_day": self.guest_max_tokens_per_day,
            },
        }


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
