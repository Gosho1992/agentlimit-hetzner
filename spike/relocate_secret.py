"""One-shot secret relocation (operator-authorized 2026-12-16).

Reads LLM_API_KEY from .env.example and writes OPENAI_API_KEY=<value> to
/root/.secrets/agentlimit.env on the VPS via ssh stdin. The value is never
printed, never placed in argv, never committed.
"""
import re
import subprocess
import sys

t = open(".env.example", encoding="utf-8").read()
m = re.search(r"^LLM_API_KEY=(.*)$", t, re.M)
if not m:
    print("ABORT: no LLM_API_KEY line in .env.example")
    sys.exit(1)
k = m.group(1).strip().strip("\"'")
if not (k.startswith("sk-") and len(k) > 50):
    print("ABORT: value shape wrong, len", len(k))
    sys.exit(1)
payload = f"OPENAI_API_KEY={k}\n"
cmd = [
    "ssh", "-o", "BatchMode=yes", "root@178.104.48.216",
    "mkdir -p /root/.secrets && chmod 700 /root/.secrets && "
    "cat > /root/.secrets/agentlimit.env && chmod 600 /root/.secrets/agentlimit.env && "
    "wc -c < /root/.secrets/agentlimit.env",
]
r = subprocess.run(cmd, input=payload, text=True, capture_output=True)
print("ssh exit:", r.returncode, "| remote file bytes:", r.stdout.strip())
if r.returncode != 0:
    print("ABORT: relocation failed")
    sys.exit(1)
print("RELOCATED to /root/.secrets/agentlimit.env (value never printed)")
