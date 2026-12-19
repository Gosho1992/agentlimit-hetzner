#!/usr/bin/env bash
# AgentLimit x OpenMinion — one-command hackathon demo (Cortensor Hackathon #5).
#
# Runs, in order:
#   [1/2] integration_spike.py   — OpenMinion tool turn governed by AgentLimit
#   [2/2] governor_kill_test.py  — governor.manual_kill vs an in-flight exec
#
# Usage (on the VPS):
#   cd /opt/agentlimit/spike && bash DEMO.sh [tag]
#     tag optional; default = UTC timestamp, so session ids are ALWAYS fresh
#     (demo-<tag>, demo-kill-<tag>). For the recorded video use: bash DEMO.sh 1
#     Re-running with the SAME tag hits the ledger terminal-lock BY DESIGN —
#     bump the tag for a retake.
#
# Keys: loaded from /root/.secrets/agentlimit.env (0600, outside the repo).
#       Values are never printed. Override file: DEMO_SECRETS_FILE.
# Model: gpt-4o-mini by default. Override: DEMO_MODEL.
# Python: .venv-om/bin/python by default. Override: DEMO_PYTHON.
set -uo pipefail
cd "$(dirname "$0")"

TAG="${1:-$(date -u +%Y%m%d-%H%M%S)}"
PY="${DEMO_PYTHON:-.venv-om/bin/python}"
MODEL="${DEMO_MODEL:-gpt-4o-mini}"
SECRETS_FILE="${DEMO_SECRETS_FILE:-/root/.secrets/agentlimit.env}"

if [ ! -x "$PY" ]; then
  echo "[setup] missing spike venv python: $PY (create it: python3.11 -m venv .venv-om && .venv-om/bin/pip install -r ../requirements.txt openminion==0.1.25)"
  exit 1
fi

if [ -f "$SECRETS_FILE" ]; then
  set -a; . "$SECRETS_FILE"; set +a
  echo "[keys] loaded $SECRETS_FILE (names only; values never printed)"
else
  echo "[keys] $SECRETS_FILE not found — expecting OPENAI_API_KEY in the environment"
fi

if [ -z "${OPENAI_API_KEY:-}" ]; then
  echo "[keys] OPENAI_API_KEY is missing. Operator must fill $SECRETS_FILE (never paste keys into chat)."
  exit 1
fi
"$PY" check_key.py || { echo "[keys] shape check failed (placeholder?) — stopping, no provider request made"; exit 1; }

echo
echo "=== [1/2] governed tool turn | session=demo-${TAG} model=${MODEL} ==="
"$PY" integration_spike.py "demo-${TAG}" "$MODEL"
rc1=$?

echo
echo "=== [2/2] governor manual_kill vs in-flight exec | session=demo-kill-${TAG} model=${MODEL} ==="
"$PY" governor_kill_test.py "demo-kill-${TAG}" "$MODEL"
rc2=$?

echo
echo "=== DEMO SUMMARY ==="
echo "integration_spike.py  exit=${rc1}"
echo "governor_kill_test.py exit=${rc2}"
if [ "$rc1" -eq 0 ] && [ "$rc2" -eq 0 ]; then
  echo "DEMO: PASS"
  exit 0
fi
echo "DEMO: FAIL (see raw output above; nothing was faked or retried)"
exit 1
