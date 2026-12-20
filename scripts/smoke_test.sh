#!/usr/bin/env bash
# End-to-end check of a running stack:  Prometheus -> collector -> Kafka -> backend -> PostgreSQL -> API,
# plus login/role checks.
# Usage (after `docker compose up -d --build`):   bash scripts/smoke_test.sh
# Works in Linux/macOS shells and Git Bash on Windows. Requires curl.
# Signs in with ADMIN_EMAIL / ADMIN_PASSWORD (defaults match .env.example).
set -euo pipefail

API="${API_URL:-http://localhost:8000}"
UI="${UI_URL:-http://localhost:3000}"
TIMEOUT="${SMOKE_TIMEOUT:-180}"
ADMIN_EMAIL="${ADMIN_EMAIL:-admin@cloudpulse.local}"
ADMIN_PASSWORD="${ADMIN_PASSWORD:-ChangeMe123}"

pass() { echo "  [PASS] $1"; }
fail() { echo "  [FAIL] $1"; exit 1; }

wait_for() {  # wait_for <description> <command...>
  local desc="$1"; shift
  local waited=0
  until "$@" > /dev/null 2>&1; do
    if [ "$waited" -ge "$TIMEOUT" ]; then fail "$desc (timed out after ${TIMEOUT}s)"; fi
    sleep 5; waited=$((waited + 5))
  done
  pass "$desc"
}

code_of() { curl -s -o /dev/null -w '%{http_code}' "$@"; }

echo "1) Services"
wait_for "backend /api/health reachable" curl -fsS "$API/api/health"
wait_for "website served on $UI" curl -fsS "$UI/"
wait_for "website proxies /api to backend" curl -fsS "$UI/api/health"
wait_for "Prometheus ready" curl -fsS "http://localhost:${PROMETHEUS_PORT:-9090}/-/ready"

echo "2) Authentication"
[ "$(code_of "$API/api/status")" = "401" ] && pass "data endpoints need a login (401)" || fail "expected 401 without login"
LOGIN=$(curl -s -X POST "$API/api/auth/login" -H 'Content-Type: application/json' \
  -d "{\"email\":\"$ADMIN_EMAIL\",\"password\":\"$ADMIN_PASSWORD\"}")
TOKEN=$(echo "$LOGIN" | sed -n 's/.*"access_token":"\([^"]*\)".*/\1/p')
[ -n "$TOKEN" ] && pass "admin login works ($ADMIN_EMAIL)" || fail "admin login failed: $LOGIN"
AUTH=(-H "Authorization: Bearer $TOKEN")
[ "$(code_of "${AUTH[@]}" "$API/api/admin/users")" = "200" ] && pass "admin can open /api/admin/users" \
  || fail "admin could not list users"

SUFFIX="$(date +%s)$RANDOM"
VIEWER_EMAIL="smoke-$SUFFIX@example.com"
SIGNUP=$(curl -s -X POST "$API/api/auth/signup" -H 'Content-Type: application/json' \
  -d "{\"full_name\":\"Smoke Test\",\"email\":\"$VIEWER_EMAIL\",\"password\":\"SmokeTest123\"}")
VTOKEN=$(echo "$SIGNUP" | sed -n 's/.*"access_token":"\([^"]*\)".*/\1/p')
VIEWER_ID=$(echo "$SIGNUP" | sed -n 's/.*"user":{"id":\([0-9]*\).*/\1/p')
[ -n "$VTOKEN" ] && pass "sign-up creates a user and session" || fail "sign-up failed: $SIGNUP"
[ "$(code_of -H "Authorization: Bearer $VTOKEN" "$API/api/status")" = "200" ] && pass "user can view status" \
  || fail "user could not view status"
curl -fsS -H "Authorization: Bearer $VTOKEN" "$API/api/status" | grep -q '"all_hosts":\[\]' \
  && pass "new user sees no servers (not docker-host)" || fail "new user can see servers they did not add"
[ "$(code_of -H "Authorization: Bearer $VTOKEN" "$API/api/admin/users")" = "403" ] \
  && pass "user is blocked from the admin API (403)" || fail "user reached the admin API"
RULE=$(curl -s -H "Authorization: Bearer $VTOKEN" -H 'Content-Type: application/json' -X POST "$API/api/rules" \
  -d '{"name":"smoke rule","metric":"cpu_percent","host":null,"operator":"above","threshold":99,"duration_minutes":5}')
RULE_ID=$(echo "$RULE" | sed -n 's/.*"id":\([0-9]*\).*/\1/p')
[ -n "$RULE_ID" ] && pass "user created a personal alert rule" || fail "could not create a rule: $RULE"
[ "$(code_of -H "Authorization: Bearer $VTOKEN" -X DELETE "$API/api/rules/$RULE_ID")" = "200" ] \
  && pass "user deleted the rule" || fail "could not delete the rule"
SRV=$(curl -s -H "Authorization: Bearer $VTOKEN" -H 'Content-Type: application/json' -X POST "$API/api/servers" \
  -d '{"name":"smoke-agent"}')
ATOKEN=$(echo "$SRV" | sed -n 's/.*"token":"\([^"]*\)".*/\1/p')
[ -n "$ATOKEN" ] && pass "user added their own server (agent token issued)" || fail "could not add a server: $SRV"
[ "$(code_of -H "Authorization: Bearer $ATOKEN" -H 'Content-Type: application/json' -X POST "$API/api/ingest" \
    -d '{"cpu_percent":12.5,"memory_percent":40,"disk_percent":55,"agent":"smoke test"}')" = "202" ] \
  && pass "agent report accepted and published to Kafka" || fail "agent report was not accepted"
agent_seen() { curl -fsS -H "Authorization: Bearer $VTOKEN" "$API/api/status?host=smoke-agent" | grep -q '"source":"agent"'; }
wait_for "agent metrics went through Kafka into PostgreSQL" agent_seen
[ "$(code_of "${AUTH[@]}" "$API/api/status?host=smoke-agent")" = "200" ] \
  && pass "admin can see the user's server" || fail "admin cannot see the user's server"
[ "$(code_of -H "Authorization: Bearer $VTOKEN" -X DELETE "$API/api/servers/smoke-agent")" = "200" ] \
  && pass "user removed their server" || fail "could not remove the server"

echo "3) Data flow"
has_history() { curl -fsS "${AUTH[@]}" "$API/api/metrics/history?metric=cpu_percent&minutes=10" | grep -q '"count":[1-9]'; }
wait_for "cpu_percent history stored (event went through Kafka into PostgreSQL)" has_history
consumed() { curl -fsS "$API/api/health" | grep -Eq '"messages_consumed":[1-9]'; }
wait_for "Kafka consumer has consumed messages" consumed

echo "4) Kafka topic contains events"
# MSYS_NO_PATHCONV=1 stops Git Bash (Windows) from rewriting /opt/... into a Windows path.
MSG=$(MSYS_NO_PATHCONV=1 docker compose exec -T kafka /opt/kafka/bin/kafka-console-consumer.sh \
  --bootstrap-server localhost:9092 --topic cloudpulse.metrics --from-beginning \
  --max-messages 1 --timeout-ms 20000 2>/dev/null || true)
echo "$MSG" | grep -q '"metric"' && pass "read an event from topic cloudpulse.metrics" || fail "no event read from Kafka"
has_alert_topic() { MSYS_NO_PATHCONV=1 docker compose exec -T kafka /opt/kafka/bin/kafka-topics.sh \
  --bootstrap-server localhost:9092 --list 2>/dev/null | grep -qx 'cloudpulse.alerts'; }
wait_for "alert topic cloudpulse.alerts exists (created by the backend's publisher)" has_alert_topic
notifier_up() { curl -fsS "${AUTH[@]}" "$API/api/admin/system" | grep -q '"worker":{"running":true'; }
wait_for "notifier service is running (heartbeat seen by the backend)" notifier_up

echo "4b) Adding and removing a server"
[ "$(code_of "${AUTH[@]}" -X POST "$API/api/admin/hosts" -H 'Content-Type: application/json' \
    -d '{"name":"smoke-bad","address":"http://nope"}')" = "422" ] \
  && pass "invalid server address rejected (422)" || fail "invalid server address was accepted"
[ "$(code_of "${AUTH[@]}" -X POST "$API/api/admin/hosts" -H 'Content-Type: application/json' \
    -d '{"name":"smoke-host","address":"smoke-host.invalid:9100"}')" = "201" ] \
  && pass "admin added a server" || fail "could not add a server"
in_prometheus() { curl -fsS "http://localhost:${PROMETHEUS_PORT:-9090}/api/v1/targets" | grep -q 'smoke-host.invalid:9100'; }
wait_for "Prometheus picked up the new server from the targets file" in_prometheus
[ "$(code_of "${AUTH[@]}" -X DELETE "$API/api/admin/hosts/smoke-host")" = "200" ] \
  && pass "admin removed the server" || fail "could not remove the server"

echo "4c) Website checks"
[ "$(code_of "${AUTH[@]}" -X POST "$API/api/websites" -H 'Content-Type: application/json' \
    -d '{"name":"smoke-site","url":"not-a-url"}')" = "422" ] \
  && pass "invalid website URL rejected (422)" || fail "invalid website URL was accepted"
# Remove a leftover from an interrupted run, then add with a URL no real website uses.
code_of "${AUTH[@]}" -X DELETE "$API/api/websites/smoke-site" >/dev/null || true
CODE=$(code_of "${AUTH[@]}" -X POST "$API/api/websites" -H 'Content-Type: application/json' \
    -d '{"name":"smoke-site","url":"http://frontend/?smoke-test"}')
[ "$CODE" = "201" ] && pass "admin added a website (the CloudPulse site itself)" \
  || fail "could not add a website (HTTP $CODE)"
[ "$(code_of -H "Authorization: Bearer $VTOKEN" -X POST "$API/api/websites" -H 'Content-Type: application/json' \
    -d '{"name":"smoke-internal","url":"http://postgres:5432"}')" = "422" ] \
  && pass "regular user cannot add an internal address (422)" || fail "regular user added an internal address"
site_up() { curl -fsS "${AUTH[@]}" "$API/api/websites" | grep -q '"name":"smoke-site"[^}]*"state":"up"'; }
wait_for "website check went through Kafka (cloudpulse.checks) and shows UP" site_up
[ "$(code_of "${AUTH[@]}" -X DELETE "$API/api/websites/smoke-site")" = "200" ] \
  && pass "admin removed the website" || fail "could not remove the website"

echo "5) PostgreSQL has rows"
ROWS=$(docker compose exec -T postgres psql -U "${POSTGRES_USER:-cloudpulse}" -d "${POSTGRES_DB:-cloudpulse}" \
  -tAc "SELECT count(*) FROM metrics")
[ "${ROWS//[^0-9]/}" -gt 0 ] && pass "metrics table has ${ROWS//[^0-9]/} rows" || fail "metrics table is empty"

echo "6) Threshold validation"
CODE=$(code_of "${AUTH[@]}" -X PUT "$API/api/thresholds/cpu_percent" \
  -H 'Content-Type: application/json' -d '{"warning": 90, "critical": 10}')
[ "$CODE" = "422" ] && pass "invalid threshold rejected with 422" || fail "expected 422, got $CODE"

echo "7) Email alerts (via the local Mailpit inbox)"
MAILPIT="${MAILPIT_URL:-http://localhost:${MAILPIT_PORT:-8025}}"
SMTP_IN_USE=$(curl -fsS "${AUTH[@]}" "$API/api/admin/system" | sed -n 's/.*"smtp_host":"\([^"]*\)".*/\1/p')
if [ "$SMTP_IN_USE" != "mailpit" ]; then
  echo "  [SKIP] email is sent through '$SMTP_IN_USE', not Mailpit; not emailing $ADMIN_EMAIL from a real mailbox"
elif curl -fsS "$MAILPIT/api/v1/info" > /dev/null 2>&1; then
  [ "$(code_of "${AUTH[@]}" -X PUT "$API/api/me/settings" -H 'Content-Type: application/json' \
      -d '{"email_alerts": true, "alert_min_severity": "warning"}')" = "200" ] \
    && pass "admin turned on email alerts" || fail "could not update email settings"
  CODE=$(code_of "${AUTH[@]}" -X POST "$API/api/me/notifications/test")
  case "$CODE" in
    202) pass "test email queued" ;;
    429) pass "test email already queued in the last minute (rate limit works)" ;;
    *) fail "test email request returned $CODE" ;;
  esac
  got_mail() { curl -fsS "$MAILPIT/api/v1/search?query=subject:%22CloudPulse%22%20to:$ADMIN_EMAIL" | grep -q 'Test email'; }
  wait_for "test email delivered to Mailpit for $ADMIN_EMAIL" got_mail
else
  echo "  [SKIP] Mailpit not reachable at $MAILPIT (using a real SMTP server?)"
fi

echo "8) Clean up"
if [ -n "$VIEWER_ID" ]; then
  [ "$(code_of "${AUTH[@]}" -X DELETE "$API/api/admin/users/$VIEWER_ID")" = "200" ] \
    && pass "admin deleted the smoke-test user" || fail "could not delete smoke-test user"
fi

echo "All smoke checks passed."
