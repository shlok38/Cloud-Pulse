#!/usr/bin/env bash
# Demo: lower the CPU thresholds so the next real CPU reading opens an alert,
# then (with --restore) put the defaults back so the alert resolves.
#   bash scripts/trigger_alert.sh            # lower thresholds
#   bash scripts/trigger_alert.sh --restore  # restore defaults (70 / 90)
# Changing thresholds needs an admin; uses ADMIN_EMAIL / ADMIN_PASSWORD (defaults match .env.example).
set -euo pipefail
API="${API_URL:-http://localhost:8000}"
ADMIN_EMAIL="${ADMIN_EMAIL:-admin@cloudpulse.local}"
ADMIN_PASSWORD="${ADMIN_PASSWORD:-ChangeMe123}"

LOGIN=$(curl -s -X POST "$API/api/auth/login" -H 'Content-Type: application/json' \
  -d "{\"email\":\"$ADMIN_EMAIL\",\"password\":\"$ADMIN_PASSWORD\"}")
TOKEN=$(echo "$LOGIN" | sed -n 's/.*"access_token":"\([^"]*\)".*/\1/p')
if [ -z "$TOKEN" ]; then echo "Admin login failed: $LOGIN"; exit 1; fi

if [ "${1:-}" = "--restore" ]; then
  curl -fsS -X PUT "$API/api/thresholds/cpu_percent" -H "Authorization: Bearer $TOKEN" \
    -H 'Content-Type: application/json' -d '{"warning": 70, "critical": 90}'
  echo; echo "Restored CPU thresholds. The active alert resolves on the next event (~10 s)."
else
  curl -fsS -X PUT "$API/api/thresholds/cpu_percent" -H "Authorization: Bearer $TOKEN" \
    -H 'Content-Type: application/json' -d '{"warning": 0.1, "critical": 99}'
  echo; echo "CPU warning threshold set to 0.1 %. Wait ~10-20 s, then open the Alerts page."
fi
