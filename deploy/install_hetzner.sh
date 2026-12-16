#!/usr/bin/env bash
# AgentLimit v4.1 — idempotent installer for Hetzner Cloud Ubuntu 24.04.
# Usage: sudo bash deploy/install_hetzner.sh
# Safe to re-run: every step guards on existing state.
# Secrets: ACCESS_TOKEN / signing key / vault master key are generated into
# /etc/agentlimit (0600). Only file paths + key fingerprints are ever printed.
# Python: system 3.12 on Ubuntu 24.04; deadsnakes 3.11 on 22.04 (code is
# 3.11+ compatible; verified on 3.13 locally). See docs/DEPLOY_HETZNER.md.
# Docker: an existing healthy daemon (e.g. docker.com repo) is kept as-is.
set -euo pipefail

APP_DIR=/opt/agentlimit
ETC_DIR=/etc/agentlimit
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SERVICE_USER=agentlimit

log() { printf '\n[agentlimit] %s\n' "$*"; }

if [[ $EUID -ne 0 ]]; then
  echo "run as root: sudo bash deploy/install_hetzner.sh" >&2
  exit 1
fi

# shellcheck disable=SC1091
. /etc/os-release
if [[ "${ID:-}" != "ubuntu" || ! "${VERSION_ID:-}" =~ ^(22\.04|24\.04)$ ]]; then
  log "WARNING: tested on Ubuntu 22.04/24.04; detected ${ID:-?} ${VERSION_ID:-?}"
fi

log "1/10 apt packages (apparmor, nginx, python) + docker decision"
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y apparmor apparmor-utils nginx curl ca-certificates rsync \
  software-properties-common

if command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
  log "docker daemon already present and healthy; keeping existing installation"
elif grep -rqs download.docker.com /etc/apt/sources.list.d/; then
  apt-get install -y docker-ce docker-ce-cli containerd.io
else
  apt-get install -y docker.io
fi

if command -v python3.12 >/dev/null 2>&1; then
  PYTHON_BIN=python3.12
  apt-get install -y python3.12-venv
elif command -v python3.11 >/dev/null 2>&1; then
  PYTHON_BIN=python3.11
  apt-get install -y python3.11-venv
else
  add-apt-repository -y ppa:deadsnakes/ppa
  apt-get update -y
  apt-get install -y python3.11 python3.11-venv
  PYTHON_BIN=python3.11
fi
log "python: $PYTHON_BIN ($($PYTHON_BIN --version 2>&1))"

log "2/10 docker daemon + AppArmor profile (enforced)"
systemctl enable --now docker
cp "$REPO_DIR/deploy/apparmor-agentlimit" /etc/apparmor.d/agentlimit
if command -v apparmor_parser >/dev/null 2>&1; then
  apparmor_parser -r /etc/apparmor.d/agentlimit \
    || log "WARNING: AppArmor profile load failed; containers still run with seccomp+caps+no-new-privileges"
  aa-enforce agentlimit \
    || log "WARNING: aa-enforce failed; check 'aa-status' manually"
else
  log "WARNING: apparmor_parser missing; profile not loaded"
fi

log "3/10 service user"
if ! id -u "$SERVICE_USER" >/dev/null 2>&1; then
  useradd --system --create-home --shell /usr/sbin/nologin "$SERVICE_USER"
fi
usermod -aG docker "$SERVICE_USER"

log "4/10 application files -> $APP_DIR"
mkdir -p "$APP_DIR"
if [[ "$REPO_DIR" != "$APP_DIR" ]]; then
  cp -r "$REPO_DIR/backend" "$REPO_DIR/deploy" "$REPO_DIR/frontend" \
        "$REPO_DIR/requirements.txt" "$REPO_DIR/pytest.ini" "$REPO_DIR/.gitignore" "$APP_DIR/"
else
  log "in-place install (repo already at $APP_DIR); skipping self-copy"
fi
mkdir -p "$APP_DIR/data/ledger" "$APP_DIR/data/keys" \
         "$APP_DIR/data/vault" "$APP_DIR/data/usage" "$APP_DIR/data/budgets"
chown -R "$SERVICE_USER":"$SERVICE_USER" "$APP_DIR"

log "5/10 $PYTHON_BIN venv + dependencies (incl. cryptography for the vault)"
if [[ ! -x "$APP_DIR/.venv/bin/python" ]]; then
  sudo -u "$SERVICE_USER" "$PYTHON_BIN" -m venv "$APP_DIR/.venv"
fi
sudo -u "$SERVICE_USER" "$APP_DIR/.venv/bin/python" -m pip install --upgrade pip >/dev/null
sudo -u "$SERVICE_USER" "$APP_DIR/.venv/bin/python" -m pip install -r "$APP_DIR/requirements.txt"

log "6/10 frontend build (skipped when dist already shipped)"
if [[ ! -f "$APP_DIR/frontend/dist/index.html" ]]; then
  apt-get install -y nodejs npm
  (
    cd "$APP_DIR/frontend"
    sudo -u "$SERVICE_USER" npm ci --no-audit --no-fund
    sudo -u "$SERVICE_USER" npm run build
  )
fi

log "7/10 environment + secrets -> $ETC_DIR (0600; paths + fingerprints only)"
mkdir -p "$ETC_DIR"
chown root:"$SERVICE_USER" "$ETC_DIR"
chmod 750 "$ETC_DIR"
if [[ ! -f "$ETC_DIR/.env" ]]; then
  TOKEN="$("$APP_DIR/.venv/bin/python" -c 'import secrets; print(secrets.token_urlsafe(32))')"
  cat > "$ETC_DIR/.env" <<EOF
DEPLOYMENT_PROFILE=hetzner_docker
ACCESS_TOKEN=$TOKEN
GUEST_MODE=true
COOKIE_SECURE=true
HOST=127.0.0.1
PORT=8020
# Inference: operator sets provider/model/key ON THE BOX (never in chat/logs).
LLM_PROVIDER=openai
LLM_BASE_URL=
LLM_API_KEY=
LLM_MODEL=
LLM_TIMEOUT_SECONDS=60
LLM_MAX_RETRIES=2
# Persistence + secret paths (P12/P13)
DATA_DIR=data
LEDGER_DIR=data/ledger
SIGNING_KEY_PATH=$ETC_DIR/ed25519.key
MASTER_KEY_PATH=$ETC_DIR/master.key
VAULT_DB_PATH=data/vault/credentials.db
USAGE_DB_PATH=data/usage/usage.db
BUDGETS_DB_PATH=data/budgets/budgets.db
BUDGET_RESERVATION_TTL_SECONDS=120
# Loop & no-progress detection (P11)
LOOP_REPETITION_WINDOW=5
LOOP_PING_PONG_WINDOW=8
LOOP_STALL_SECONDS=30
LOOP_MAX_RETRIES_PER_TOOL=3
LOOP_HARD_STOP_SECONDS=120
EOF
  chown "$SERVICE_USER":"$SERVICE_USER" "$ETC_DIR/.env"
  chmod 600 "$ETC_DIR/.env"
fi
ln -sf "$ETC_DIR/.env" "$APP_DIR/.env"
if [[ ! -f "$ETC_DIR/ed25519.key" ]]; then
  "$APP_DIR/.venv/bin/python" -c 'import os; open("'"$ETC_DIR"'/ed25519.key","wb").write(os.urandom(32))'
fi
chown "$SERVICE_USER":"$SERVICE_USER" "$ETC_DIR/ed25519.key"
chmod 600 "$ETC_DIR/ed25519.key"
if [[ ! -f "$ETC_DIR/master.key" ]]; then
  "$APP_DIR/.venv/bin/python" -c 'import os,base64; open("'"$ETC_DIR"'/master.key","w").write(base64.b64encode(os.urandom(32)).decode())'
fi
chown "$SERVICE_USER":"$SERVICE_USER" "$ETC_DIR/master.key"
chmod 600 "$ETC_DIR/master.key"
"$APP_DIR/.venv/bin/python" - <<'PY'
import base64, hashlib
from pathlib import Path
from nacl.signing import SigningKey
seed = Path("/etc/agentlimit/ed25519.key").read_bytes()
pub = SigningKey(seed).verify_key.encode()
print("[agentlimit] signing key: /etc/agentlimit/ed25519.key  fingerprint(sha256/pubkey)=" + hashlib.sha256(pub).hexdigest())
mk = base64.b64decode(Path("/etc/agentlimit/master.key").read_text().strip())
print("[agentlimit] vault master key: /etc/agentlimit/master.key  fingerprint(sha256)=" + hashlib.sha256(mk).hexdigest())
print("[agentlimit] ACCESS_TOKEN: /etc/agentlimit/.env  (value never printed)")
PY

log "8/10 systemd + nginx"
cp "$APP_DIR/deploy/agentlimit.service" /etc/systemd/system/agentlimit.service
systemctl daemon-reload
systemctl enable agentlimit
cp "$APP_DIR/deploy/nginx.conf" /etc/nginx/sites-available/agentlimit
# Enable as zz-agentlimit so this site loads LAST: on a shared host the
# first-loaded site is nginx's default server, and existing sites must keep
# their IP-default routing. AgentLimit is reached via its own server_name.
ln -sf /etc/nginx/sites-available/agentlimit /etc/nginx/sites-enabled/zz-agentlimit
rm -f /etc/nginx/sites-enabled/agentlimit /etc/nginx/sites-enabled/default
nginx -t
systemctl reload nginx
systemctl restart agentlimit

log "9/10 sandbox image"
docker pull python:3.11-alpine

log "10/10 day-1 gate (production profile)"
sudo -u "$SERVICE_USER" sg docker -c \
  "cd '$APP_DIR' && '$APP_DIR/.venv/bin/python' backend/scripts/day1_gate.py --prod" \
  || log "WARNING: day-1 gate reported failures (see output above; llm_health stays red until the operator sets LLM_* in /etc/agentlimit/.env)"

log "DONE. Dashboard: http://<this-host>/  (ACCESS_TOKEN in $ETC_DIR/.env — never printed)"
log "Operator: set LLM_PROVIDER/LLM_MODEL/LLM_API_KEY in $ETC_DIR/.env yourself, then: systemctl restart agentlimit"
log "Terminate TLS at nginx (e.g. certbot) and keep COOKIE_SECURE=true in production."
