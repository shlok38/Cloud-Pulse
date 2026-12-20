#!/usr/bin/env bash
# Create a production .env on the server from .env.example.
#
#   bash deploy/make-prod-env.sh <domain> <your-gmail-address>
#   e.g. bash deploy/make-prod-env.sh cloudpulse-demo.centralindia.cloudapp.azure.com you@gmail.com
#
# What it does:
#   * HTTPS site address, secure cookies, Caddy enabled (COMPOSE_FILE)
#   * new random database password, JWT secret, admin password and Grafana password
#   * admin account = your email (so "Forgot password" works for it)
#   * Gmail sending prepared; you paste the App Password afterwards
#   * every service port bound to 127.0.0.1, so only Caddy (80/443) is public
# It never overwrites an existing .env.
set -euo pipefail

DOMAIN="${1:-}"
EMAIL="${2:-}"
if [ -z "$DOMAIN" ] || [ -z "$EMAIL" ]; then
  echo "Usage: bash deploy/make-prod-env.sh <domain> <your-gmail-address>" >&2
  exit 1
fi
case "$DOMAIN" in
  http://*|https://*|*/*) echo "Give the domain only, without http:// or slashes (e.g. cloudpulse.example.com)" >&2; exit 1 ;;
esac
cd "$(dirname "$0")/.."
if [ -e .env ]; then
  echo ".env already exists; not overwriting it. Move it away first if you want a fresh one." >&2
  exit 1
fi

rand() { openssl rand -base64 48 | tr -dc 'A-Za-z0-9' | head -c "$1"; }
ADMIN_PASSWORD="Cp$(rand 14)7"

cp .env.example .env
set_var() {  # set_var KEY VALUE: replace the line, or add it if missing
  local key="$1" value="$2"
  if grep -q "^${key}=" .env; then
    # use a separator that can't appear in our values
    sed -i "s|^${key}=.*|${key}=${value}|" .env
  else
    echo "${key}=${value}" >> .env
  fi
}

{
  echo ""
  echo "# ---- Production (written by deploy/make-prod-env.sh) ----"
} >> .env
set_var COMPOSE_FILE "docker-compose.yml:docker-compose.prod.yml"
set_var DOMAIN "$DOMAIN"
set_var APP_BASE_URL "https://$DOMAIN"
set_var COOKIE_SECURE "true"
set_var JWT_SECRET "$(rand 64)"
set_var POSTGRES_PASSWORD "$(rand 32)"
set_var ADMIN_EMAIL "$EMAIL"
set_var ADMIN_PASSWORD "$ADMIN_PASSWORD"
set_var GRAFANA_ADMIN_PASSWORD "$(rand 24)"
# Only Caddy is public; everything else is reachable only from the server itself.
set_var FRONTEND_PORT "127.0.0.1:3000"
set_var BACKEND_PORT "127.0.0.1:8000"
set_var PROMETHEUS_PORT "127.0.0.1:9090"
set_var MAILPIT_PORT "127.0.0.1:8025"
set_var GRAFANA_PORT "127.0.0.1:3001"
# Email through Gmail; paste the 16-character App Password into SMTP_PASSWORD.
set_var SMTP_HOST "smtp.gmail.com"
set_var SMTP_PORT "587"
set_var SMTP_SECURITY "starttls"
set_var SMTP_USERNAME "$EMAIL"
set_var SMTP_PASSWORD ""
set_var SMTP_FROM "CloudPulse Alerts <$EMAIL>"
chmod 600 .env

cat <<EOF

Created .env for https://$DOMAIN

  Admin sign-in:  $EMAIL
  Admin password: $ADMIN_PASSWORD
  (write this down now; it is also in .env as ADMIN_PASSWORD)

Next:
  1. nano .env   and fill in:
       SMTP_PASSWORD=<your Gmail App Password>
       GOOGLE_CLIENT_ID=... and GOOGLE_CLIENT_SECRET=...   (optional, for Google sign-in)
  2. docker compose up -d --build
EOF
