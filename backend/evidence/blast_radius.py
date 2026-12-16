"""Blast-radius tracking (P14): allowed vs actual, honestly scoped.

Allowed permissions come from the runtime config at session start; actual
behavior is fed by the orchestrator (tools, code paths), the gateway path
(credentials), and the containment probe. Telemetry is static code inspection
plus the exec workdir — NOT a full filesystem/network audit; anything unobserved
is reported as an evidence gap, never as proof of absence. The pack may never
claim more than the evidence proves.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from datetime import datetime, timezone

from backend.config import Settings, settings as default_settings

SANDBOX_PATH_RE = re.compile(r"(?:/tmp|/workspace)(?:/[\w.\-]+)*")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


@dataclass(frozen=True)
class BlastRadiusReport:
    session_id: str
    runtime_class: str
    allowed: dict
    actual: dict
    violations: list[dict]
    unused_permissions: dict
    containment_verified: bool
    evidence_gaps: list[dict]
    generated_at: str

    def as_dict(self) -> dict:
        return asdict(self)


def fallback_report(session_id: str, runtime_class: str, reason: str) -> BlastRadiusReport:
    """Honest report when no tracker fed the session: gaps, no false claims."""
    return BlastRadiusReport(
        session_id=session_id,
        runtime_class=runtime_class,
        allowed={},
        actual={"file_paths": [], "network_attempts": [], "tools": [], "credentials": []},
        violations=[],
        unused_permissions={},
        containment_verified=False,
        evidence_gaps=[{"source": "blast_radius", "reason": reason, "ts": _now_iso()}],
        generated_at=_now_iso(),
    )


class BlastRadiusTracker:
    def __init__(
        self,
        session_id: str,
        allowed_permissions: dict,
        runtime_class: str = "hardened_docker_shared_kernel",
    ):
        self.session_id = session_id
        self.runtime_class = runtime_class
        self.allowed = {
            "network": allowed_permissions.get("network", "none"),
            "filesystem": list(allowed_permissions.get("filesystem", [])),
            "tools": list(allowed_permissions.get("tools", [])),
            "credentials": list(allowed_permissions.get("credentials", [])),
            "resource_limits": dict(allowed_permissions.get("resource_limits", {})),
        }
        self._file_paths: set[str] = set()
        self._network_attempts: list[dict] = []
        self._tools: set[str] = set()
        self._credentials: set[str] = set()
        self._violations: list[dict] = []
        self._gaps: list[dict] = []

    @classmethod
    def from_session(
        cls, session_id: str, cfg: Settings | None = None, mode: str = "direct", credential_id: str = ""
    ) -> "BlastRadiusTracker":
        cfg = cfg or default_settings
        allowed = {
            "network": "none",
            "filesystem": ["/tmp", "/workspace"],
            "tools": ["execute_code", "finish"] if mode == "agent" else ["execute_code"],
            "credentials": [credential_id] if credential_id else [],
            "resource_limits": {
                "cpu_quota": cfg.container_cpu_quota,
                "cpu_period": cfg.container_cpu_period,
                "memory": cfg.container_mem_limit,
                "pids": cfg.container_pids_limit,
                "tmpfs": {"/tmp": cfg.tmpfs_tmp_size, "/workspace": cfg.tmpfs_workspace_size},
            },
        }
        return cls(session_id, allowed, cfg.runtime_class)

    def _path_allowed(self, path: str) -> bool:
        return any(
            path == base or path.startswith(base.rstrip("/") + "/")
            for base in self.allowed["filesystem"]
        )

    def record_actual(self, event_type: str, detail: dict | None = None) -> None:
        detail = detail or {}
        if event_type == "tool_invoked":
            tool = detail.get("tool", "")
            self._tools.add(tool)
            if tool not in self.allowed["tools"]:
                self._violations.append(
                    {"kind": "tool", "actual": tool, "allowed": self.allowed["tools"], "ts": _now_iso()}
                )
        elif event_type == "file_path":
            path = detail.get("path", "")
            self._file_paths.add(path)
            if not self._path_allowed(path):
                self._violations.append(
                    {"kind": "filesystem", "actual": path,
                     "allowed": self.allowed["filesystem"], "ts": _now_iso()}
                )
        elif event_type == "network_attempt":
            self._network_attempts.append({**detail, "ts": _now_iso()})
            if self.allowed["network"] == "none":
                self._violations.append(
                    {"kind": "network", "actual": detail,
                     "allowed": "none", "ts": _now_iso()}
                )
        elif event_type == "credential_used":
            credential_id = detail.get("credential_id", "")
            self._credentials.add(credential_id)
            if credential_id not in self.allowed["credentials"]:
                self._violations.append(
                    {"kind": "credential", "actual": credential_id,
                     "allowed": self.allowed["credentials"], "ts": _now_iso()}
                )
        elif event_type == "code_executed":
            self.record_actual("tool_invoked", {"tool": "execute_code"})
            self.record_actual("file_path", {"path": "/workspace"})
            for path in SANDBOX_PATH_RE.findall(detail.get("code", "")):
                self.record_actual("file_path", {"path": path})
        elif event_type == "telemetry_gap":
            self.record_gap(detail.get("source", "unknown"), detail.get("reason", ""))

    def record_probe(self, checks: dict) -> None:
        for name, check in checks.items():
            if check.get("passed"):
                continue
            if name == "network_isolation":
                self.record_actual(
                    "network_attempt",
                    {"source": "containment_probe", "detail": check.get("detail", "")},
                )
            else:
                self._violations.append(
                    {"kind": "containment_check", "check": name,
                     "detail": check.get("detail", ""), "ts": _now_iso()}
                )

    def record_gap(self, source: str, reason: str) -> None:
        self._gaps.append({"source": source, "reason": reason, "ts": _now_iso()})

    def generate_report(self) -> BlastRadiusReport:
        unused = {
            "filesystem": [
                base for base in self.allowed["filesystem"]
                if not any(
                    path == base or path.startswith(base.rstrip("/") + "/")
                    for path in self._file_paths
                )
            ],
            "tools": [t for t in self.allowed["tools"] if t not in self._tools],
            "credentials": [c for c in self.allowed["credentials"] if c not in self._credentials],
            "network": (
                [] if self.allowed["network"] == "none" or self._network_attempts
                else [self.allowed["network"]]
            ),
        }
        return BlastRadiusReport(
            session_id=self.session_id,
            runtime_class=self.runtime_class,
            allowed=self.allowed,
            actual={
                "file_paths": sorted(self._file_paths),
                "network_attempts": list(self._network_attempts),
                "tools": sorted(self._tools),
                "credentials": sorted(self._credentials),
            },
            violations=list(self._violations),
            unused_permissions=unused,
            containment_verified=not self._violations,
            evidence_gaps=list(self._gaps),
            generated_at=_now_iso(),
        )
