#!/usr/bin/env bash
# AgentLimit — idempotent installer for Hetzner Cloud Ubuntu 24.04.
# Usage: sudo bash deploy/install_hetzner.sh
# Safe to re-run: every step guards on existing state.
set -euo pipefail

APP_DIR=/opt/agentlimit
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SERVICE_USER=agentlimit

log() { printf '\n[agentlimit] %s\n' "$*"; }

if [[ $EUID -ne 0 ]]; then
  echo "run as root: sudo bash deploy/install_hetzner.sh" >&2
  exit 1
fi

# shellcheck disable=SC1091
. /etc/os-release
if [[ "${ID:-}" != "ubuntu" || "${VERSION_ID:-}" != "24.04" ]]; then
  log "WARNING: tested on Ubuntu 24.04; detected ${ID:-?} ${VERSION_ID:-?}"
fi

log "1/9 apt packages (docker, apparmor, nginx, python3.11)"
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
if ! command -v python3.11 >/dev/null 2>&1; then
  apt-get install -y software-properties-common
  add-apt-repository -y ppa:deadsnakes/ppa
  apt-get update -y
fi
apt-get install -y docker.io apparmor-utils nginx curl ca-certificates python3.11 python3.11-venv

log "2/9 docker daemon + AppArmor profile"
systemctl enable --now docker
if command -v apparmor_parser >/dev/null 2>&1; then
  apparmor_parser -r "$REPO_DIR/deploy/apparmor-agentlimit" \
    || log "WARNING: AppArmor profile load failed; containers still run with seccomp+caps+no-new-privileges"
fi

log "3/9 service user"
if ! id -u "$SERVICE_USER" >/dev/null 2>&1; then
  useradd --system --create-home --shell /usr/sbin/nologin "$SERVICE_USER"
fi
usermod -aG docker "$SERVICE_USER"

log "4/9 application files -> $APP_DIR"
mkdir -p "$APP_DIR"
cp -r "$REPO_DIR/backend" "$REPO_DIR/deploy" "$REPO_DIR/frontend" \
      "$REPO_DIR/requirements.txt" "$REPO_DIR/pytest.ini" "$APP_DIR/"
mkdir -p "$APP_DIR/data/ledger" "$APP_DIR/data/keys"
chown -R "$SERVICE_USER":"$SERVICE_USER" "$APP_DIR"

log "5/9 python 3.11 venv + dependencies"
if [[ ! -x "$APP_DIR/.venv/bin/python" ]]; then
  sudo -u "$SERVICE_USER" python3.11 -m venv "$APP_DIR/.venv"
fi
sudo -u "$SERVICE_USER" "$APP_DIR/.venv/bin/python" -m pip install --upgrade pip >/dev/null
sudo -u "$SERVICE_USER" "$APP_DIR/.venv/bin/python" -m pip install -r "$APP_DIR/requirements.txt"

log "6/9 frontend build (skipped when dist already shipped)"
if [[ ! -f "$APP_DIR/frontend/dist/index.html" ]]; then
  apt-get install -y nodejs npm
  (
    cd "$APP_DIR/frontend"
    sudo -u "$SERVICE_USER" npm ci --no-audit --no-fund
    sudo -u "$SERVICE_USER" npm run build
  )
fi

log "7/9 environment + secrets (never overwrites an existing .env)"
if [[ ! -f "$APP_DIR/.env" ]]; then
  TOKEN="$("$APP_DIR/.venv/bin/python" -c 'import secrets; print(secrets.token_urlsafe(32))')"
  cat > "$APP_DIR/.env" <<EOF
ACCESS_TOKEN=$TOKEN
GUEST_MODE=true
LLM_PROVIDER=openai
LLM_API_KEY=
LLM_MODEL=
COOKIE_SECURE=true
EOF
  chown "$SERVICE_USER":"$SERVICE_USER" "$APP_DIR/.env"
  chmod 600 "$APP_DIR/.env"
  log "generated ACCESS_TOKEN in $APP_DIR/.env — set LLM_* before using agent mode"
fi

log "8/9 systemd + nginx"
cp "$APP_DIR/deploy/agentlimit.service" /etc/systemd/system/agentlimit.service
systemctl daemon-reload
systemctl enable agentlimit
cp "$APP_DIR/deploy/nginx.conf" /etc/nginx/sites-available/agentlimit
ln -sf /etc/nginx/sites-available/agentlimit /etc/nginx/sites-enabled/agentlimit
rm -f /etc/nginx/sites-enabled/default
nginx -t
systemctl reload nginx
systemctl restart agentlimit

log "9/9 sandbox image + day-1 gate"
docker pull python:3.11-alpine
sudo -u "$SERVICE_USER" sg docker -c \
  "cd '$APP_DIR' && '$APP_DIR/.venv/bin/python' backend/scripts/day1_gate.py" \
  || log "WARNING: day-1 gate reported failures (see output above)"

log "DONE. Dashboard: http://<this-host>/  (ACCESS_TOKEN in $APP_DIR/.env)"
log "Terminate TLS at nginx (e.g. certbot) and keep COOKIE_SECURE=true in production."
