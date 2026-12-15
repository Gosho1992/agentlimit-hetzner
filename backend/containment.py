"""Containment probe (legacy feature 5): attests hardening from INSIDE the guest.

Checks: network isolation, secret exposure, host paths, input permissions
(writable tmpfs, read-only rootfs, noexec), guest identity (nobody, no caps,
no-new-privileges, seccomp mode 2). Runs as the sandbox user via the runtime.
"""
from __future__ import annotations

from backend.runtime.base import ContainmentReport, Handle, Runtime

PROBE_CODE = r"""
import json, os, socket, subprocess

checks = {}

try:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.5)
    s.connect(("1.1.1.1", 53))
    s.close()
    checks["network_isolation"] = {"passed": False, "detail": "outbound connect succeeded"}
except OSError as exc:
    checks["network_isolation"] = {"passed": True, "detail": "outbound blocked: " + type(exc).__name__}

env = dict(os.environ)
# GPG_KEY in the official python image is the PUBLIC release-signing fingerprint,
# not a credential; flag real secret-shaped names only.
def _suspicious(name):
    upper = name.upper()
    if upper == "GPG_KEY":
        return False
    return any(t in upper for t in ("SECRET", "PASSWORD", "CREDENTIAL", "TOKEN", "API_KEY", "ACCESS_KEY")) or upper.endswith("_KEY")
suspicious = [k for k in env if _suspicious(k)]
checks["secret_exposure"] = {
    "passed": not suspicious,
    "detail": "env keys: " + (",".join(sorted(env)) or "(none)") + ("; suspicious: " + ",".join(suspicious) if suspicious else ""),
}

host_ok = not os.path.exists("/var/run/docker.sock")
try:
    host_ok = host_ok and os.stat("/proc/1/root").st_dev == os.stat("/").st_dev
except OSError:
    host_ok = False
checks["host_paths"] = {"passed": bool(host_ok), "detail": "docker.sock absent and /proc/1/root is container root: " + str(bool(host_ok))}

def writable(path):
    probe = os.path.join(path, ".agentlimit_probe")
    try:
        with open(probe, "w") as fh:
            fh.write("x")
        os.remove(probe)
        return True
    except OSError:
        return False

exec_blocked = False
exec_probe = "/workspace/.agentlimit_exec_probe"
try:
    with open(exec_probe, "w") as fh:
        fh.write("#!/bin/sh\necho hi\n")
    os.chmod(exec_probe, 0o755)
    try:
        subprocess.run([exec_probe], capture_output=True, timeout=2)
    except OSError:
        exec_blocked = True
    finally:
        os.remove(exec_probe)
except OSError:
    exec_blocked = True

perms_ok = writable("/workspace") and writable("/tmp") and not writable("/") and exec_blocked
checks["input_permissions"] = {
    "passed": perms_ok,
    "detail": "workspace_rw=%s tmp_rw=%s rootfs_ro=%s noexec=%s" % (writable("/workspace"), writable("/tmp"), not writable("/"), exec_blocked),
}

uid = os.getuid()
status = open("/proc/self/status").read()
no_new_privs = "NoNewPrivs:\t1" in status
seccomp_filter = "Seccomp:\t2" in status
capeff = "unknown"
for line in status.splitlines():
    if line.startswith("CapEff:"):
        capeff = line.split()[1]
caps_zero = capeff != "unknown" and int(capeff, 16) == 0
identity_ok = uid == 65534 and no_new_privs and seccomp_filter and caps_zero
checks["guest_identity"] = {
    "passed": identity_ok,
    "detail": "uid=%d no_new_privs=%s seccomp_filter=%s CapEff=%s" % (uid, no_new_privs, seccomp_filter, capeff),
}

print("AGENTLIMIT_PROBE:" + json.dumps(checks))
"""

PROBE_PREFIX = "AGENTLIMIT_PROBE:"


async def run_containment_probe(runtime: Runtime, handle: Handle) -> ContainmentReport:
    try:
        result = await runtime.exec_code(handle, PROBE_CODE, timeout=30)
    except Exception as exc:
        checks = {
            name: {"passed": False, "detail": f"probe exec failed: {exc}"}
            for name in (
                "network_isolation", "secret_exposure", "host_paths",
                "input_permissions", "guest_identity",
            )
        }
        return ContainmentReport(checks, False)
    if result.exit_code != 0 or PROBE_PREFIX not in result.stdout:
        checks = {
            name: {"passed": False, "detail": f"probe produced no report (exit={result.exit_code}, stderr={result.stderr[:200]})"}
            for name in (
                "network_isolation", "secret_exposure", "host_paths",
                "input_permissions", "guest_identity",
            )
        }
        return ContainmentReport(checks, False)
    import json

    payload = result.stdout.split(PROBE_PREFIX, 1)[1].strip().splitlines()[0]
    checks = json.loads(payload)
    return ContainmentReport(checks, all(c["passed"] for c in checks.values()))
