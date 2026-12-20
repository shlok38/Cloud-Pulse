# CloudPulse: Event-Driven Infrastructure Monitoring with Apache Kafka

CloudPulse is a four-credit college project. It collects real host metrics with Prometheus and
Node Exporter, publishes them as events to **Apache Kafka**, stores history and alerts in
**PostgreSQL**, serves them from a **FastAPI** REST API, and shows them in a **React** web app
with a public landing page, sign-up/sign-in, a monitoring dashboard and an admin panel.

> **This is a teaching/demo project, not production monitoring.** Login and roles are
> implemented carefully but have not been security-audited. It runs single-node Kafka and
> PostgreSQL, monitors one host, and ships with demo passwords you must change outside a laptop.

---

## 1. Scope and assumptions

**In the MVP (implemented and tested):**

| Requirement | How it is met |
|---|---|
| CPU, memory, disk, network metrics | Node Exporter → Prometheus → collector (PromQL queries) |
| Events through Kafka | Collector publishes JSON events to topic `cloudpulse.metrics` |
| Persist history + alerts | Backend consumes the topic and writes to PostgreSQL tables `metrics`, `alerts` |
| REST API | FastAPI: health, status, history, alerts, thresholds (GET/PUT) |
| Website | React + React Router: landing page, sign-in, sign-up, app shell with sidebar, light/dark theme, mobile layout |
| Dashboard | Overall health, 4 current-value cards, 30-min history chart, active alerts, full alert history page |
| Threshold alerts | Thresholds stored in PostgreSQL, editable by admins; state-based alerts without duplicates |
| Accounts | Sign-up/sign-in with email + password **or Google** (OAuth 2.0 / OpenID Connect), bcrypt password hashes, JWT session in an HttpOnly cookie, roles `user` and `admin` |
| Email alerts | Opt-in per user: alert emails over SMTP (real Gmail via App Password, or the bundled Mailpit test inbox), outbox table with retries, 15-min cooldown, test-email button |
| Admin panel | Manage users (role, enable/disable, delete), edit thresholds, audit log, system status |
| Tests + CI | 85 pytest tests, ruff lint, frontend build, end-to-end Docker smoke test (incl. login/role checks) in GitHub Actions |
| Optional demos | Grafana + cAdvisor (Compose profile `extras`), Kubernetes manifests, AWS outline |

**Intentionally out of scope:** password reset by email, email verification for password
sign-ups, two-factor login, Slack/SMS notifications, multiple Kafka brokers, monitoring many hosts,
data retention jobs, Terraform, autoscaling, TLS.

**Real vs. simulated:**

| Item | Status |
|---|---|
| CPU %, memory % | **Real** values from the Linux kernel of the machine running Docker. On Docker Desktop (Windows/macOS) that is Docker's Linux VM, not the whole laptop. |
| Disk % | **Real** usage of the filesystem behind the Node Exporter container's `/`, which is the Docker engine's disk. |
| Network bytes/s | **Real but narrow.** Measured in the Node Exporter container's own network namespace, so it mostly reflects Prometheus scrape traffic, not the laptop's total traffic. (The Kubernetes example uses `hostNetwork` to measure the node's real interfaces.) |
| `COLLECTOR_MODE=simulated` | **Simulated** random-walk values for demos without Prometheus. Every event carries `"source": "simulated"`, and the dashboard shows a warning banner and a red "SIMULATED demo data" label. |

## 2. Architecture

```mermaid
flowchart LR
    NE[Node Exporter<br/>:9100] -->|scraped every 5s| P[Prometheus<br/>:9090]
    P -->|PromQL every 10s| C[Collector<br/>Python]
    C -->|JSON events<br/>topic cloudpulse.metrics| K[(Kafka 3.8<br/>KRaft)]
    K -->|consumer group<br/>cloudpulse-backend| B[Backend<br/>FastAPI :8000]
    B -->|INSERT metrics,<br/>evaluate alerts| DB[(PostgreSQL 16)]
    DB -->|SELECT| B
    B -->|REST /api/*| N[nginx + React<br/>:3000]
    U((Browser)) --> N
    P -. optional .-> G[Grafana :3001]
```

| Component | Role |
|---|---|
| **Node Exporter** | Exposes host CPU, memory, filesystem and network counters. |
| **Prometheus** | Scrapes Node Exporter every 5 s and answers PromQL queries. |
| **Collector** (`collector/collector.py`) | Every 10 s runs 4 PromQL queries, converts results to normalized events, and publishes them to Kafka (key = host). It creates the topic at startup if it is missing. |
| **Kafka** | Durable event log that decouples producers from consumers. |
| **Backend** (`backend/app`) | A background thread consumes events. It validates them, inserts each into `metrics`, and updates `alerts` in the same transaction, then commits the Kafka offset. It also serves the REST API. |
| **PostgreSQL** | Stores metric history, alerts and thresholds. |
| **Frontend** | React app built by Vite and served by nginx, which proxies `/api` to the backend, so no CORS setup is needed. |

**Why one backend service instead of a separate consumer microservice?** The consumer runs
as a thread inside the FastAPI process. That removes one container, one Dockerfile and a
second database client while keeping the event-driven flow. The trade-off is that the API and
consumer cannot scale separately; for this project that is acceptable.

**Metric event format** (one message per metric per cycle):

```json
{
  "event_id": "150ccf95-afeb-4ba5-9e1e-3da16cc6c975",
  "host": "docker-host",
  "metric": "cpu_percent",
  "value": 83.85,
  "unit": "percent",
  "source": "prometheus",
  "collected_at": "2026-12-19T09:35:03.684030+00:00"
}
```

Metrics and units: `cpu_percent`, `memory_percent`, `disk_percent` (percent, 0–100) and
`network_bytes_per_sec` (bytes per second, receive + transmit, excluding loopback).
All timestamps are ISO 8601 in UTC.

**Delivery guarantees:** the backend commits a Kafka offset only after the database write
succeeds (at-least-once). Re-delivered events are ignored thanks to `UNIQUE(event_id)`.
If PostgreSQL is down, the consumer retries the same message until it is back, so no data is
skipped. Invalid messages are logged, counted (`messages_invalid`) and skipped.

**Alert behaviour** (`backend/app/alerting.py`):
- Level per (host, metric): `ok`, `warning` (value ≥ warning threshold), or `critical` (value ≥ critical threshold). Thresholds are inclusive and use the metric's own unit.
- At most **one active alert** per host + metric (enforced by a partial unique index).
- Same level again: the existing alert's `last_value`/`last_seen_at` is updated, and no duplicate is created.
- Level changes (e.g. warning → critical): the old alert is resolved and a new one opens.
- Back to ok: the alert is resolved.
- Threshold changes apply from the next incoming event (≤ 10 s).
- Known limitation: a value hovering right at a threshold can open/resolve repeatedly ("flapping"). See Optional extensions.

**Default demo thresholds:** CPU 70/90 %, memory 80/95 %, disk 80/95 %, network 50/100 MB/s
(entered as bytes/s: 50000000 / 100000000).

## 3. Repository structure

```
project-final/
├── .env.example                 # safe demo configuration (copy to .env)
├── .gitattributes               # LF line endings for scripts/config
├── .gitignore
├── docker-compose.yml           # the whole local stack (core + optional "extras" profile)
├── README.md
├── .github/workflows/ci.yml     # lint, tests, frontend build, end-to-end smoke test
├── prometheus/prometheus.yml    # scrape config (node, prometheus, optional cadvisor)
├── collector/
│   ├── collector.py             # Prometheus -> Kafka producer
│   ├── Dockerfile
│   ├── .dockerignore
│   ├── pyproject.toml           # pytest + ruff config
│   ├── requirements.txt
│   ├── requirements-dev.txt
│   └── tests/test_collector.py
├── backend/
│   ├── app/
│   │   ├── __init__.py
│   │   ├── main.py              # FastAPI app, routes, auth dependencies, admin API
│   │   ├── auth.py              # bcrypt hashing, JWT sessions, login rate limiter
│   │   ├── config.py            # env-var settings
│   │   ├── models.py            # event, threshold, sign-up/login validation
│   │   ├── alerting.py          # pure alert rules
│   │   ├── db.py                # PostgreSQL queries (parameterized)
│   │   ├── consumer.py          # Kafka consumer thread
│   │   └── schema.sql           # tables (metrics, alerts, thresholds, users, audit_log)
│   ├── Dockerfile
│   ├── .dockerignore
│   ├── pyproject.toml
│   ├── requirements.txt
│   ├── requirements-dev.txt
│   └── tests/
│       ├── test_alerting.py
│       ├── test_models.py
│       ├── test_api.py
│       └── test_auth.py         # sign-up, login, sessions, admin rules
├── frontend/
│   ├── package.json / package-lock.json
│   ├── vite.config.js
│   ├── index.html
│   ├── nginx.conf               # serves the app, proxies /api to backend:8000
│   ├── Dockerfile
│   ├── .dockerignore
│   └── src/
│       ├── main.jsx             # router + auth provider
│       ├── App.jsx              # route table (public / signed-in / admin)
│       ├── api.js               # fetch wrapper for every endpoint
│       ├── hooks.js             # useLoader / usePolling
│       ├── format.js
│       ├── styles.css           # design tokens, landing, auth, app shell, light/dark
│       ├── auth/
│       │   ├── AuthContext.jsx  # current user, login/signup/logout
│       │   └── ProtectedRoute.jsx
│       ├── layouts/AppLayout.jsx  # sidebar + top bar
│       ├── pages/
│       │   ├── Landing.jsx
│       │   ├── AuthLayout.jsx
│       │   ├── Login.jsx
│       │   ├── Signup.jsx
│       │   ├── NotFound.jsx
│       │   ├── app/Overview.jsx
│       │   ├── app/AlertsPage.jsx
│       │   ├── admin/Users.jsx
│       │   ├── admin/Thresholds.jsx
│       │   ├── admin/Audit.jsx
│       │   └── admin/System.jsx
│       └── components/
│           ├── Logo.jsx
│           ├── StatusBadge.jsx
│           ├── MetricCard.jsx
│           ├── HistoryChart.jsx
│           ├── AlertsTable.jsx
│           └── ThresholdEditor.jsx
├── scripts/
│   ├── smoke_test.sh            # end-to-end check of a running stack
│   └── trigger_alert.sh         # lower/restore CPU thresholds for the alert demo
├── grafana/                     # OPTIONAL
│   ├── provisioning/datasources/prometheus.yml
│   ├── provisioning/dashboards/dashboards.yml
│   └── dashboards/cloudpulse-host.json
├── k8s/                         # OPTIONAL
│   ├── README.md
│   ├── 00-namespace-config.yaml
│   ├── 10-postgres-kafka.yaml
│   ├── 20-monitoring.yaml
│   └── 30-apps.yaml
└── docs/
    ├── presentation.md          # talking points for the college presentation
    └── aws-deployment.md        # OPTIONAL AWS outline (no account needed)
```

**Versions used:** Python 3.12 (containers), FastAPI 0.115.6, Uvicorn 0.32.1, Pydantic 2.10.3,
psycopg 3.2.3, confluent-kafka 2.6.1, Apache Kafka 3.8.1 (KRaft), PostgreSQL 16.6,
Prometheus 2.55.1, Node Exporter 1.8.2, Node 20, React 18.3.1, Vite 5.4.11, Recharts 2.13.3,
nginx 1.27. Optional: Grafana 11.3.1, cAdvisor 0.49.1.

## 4. Run it

### Prerequisites
- Docker Desktop (Windows/macOS) or Docker Engine + Compose plugin (Linux), with at least ~4 GB RAM for Docker
- About 2 GB free disk for images
- `curl`. On Windows, run the commands in **Git Bash**, or use `curl.exe` in PowerShell.
- Optional, only for running tests outside Docker: Python 3.12+ and Node 20+

### Start

```bash
cp .env.example .env              # PowerShell: Copy-Item .env.example .env
docker compose up -d --build      # first build takes a few minutes
docker compose ps                 # wait until backend/postgres/kafka/prometheus show "healthy"
```

### URLs and ports

| What | URL |
|---|---|
| Website (landing page → sign in → dashboard) | http://localhost:3000 |
| API (interactive docs) | http://localhost:8000/docs |
| Prometheus | http://localhost:9090 (Status → Targets shows `node` UP) |
| Mailpit test inbox (emails sent by CloudPulse) | http://localhost:8025 |
| Grafana (optional) | http://localhost:3001 (user `admin`, password from `.env`) |

Kafka (9092) and PostgreSQL (5432) are **not** published to your laptop; you reach them with
`docker compose exec` (see Verification). This avoids clashing with any local installs.
If a port is already taken, change `FRONTEND_PORT` / `BACKEND_PORT` / `PROMETHEUS_PORT` in `.env`.

The first metrics appear 30–60 seconds after the stack is healthy.

### Accounts, sign-in and the admin panel

On first start the backend creates an administrator from `.env`:

| Setting | Default (demo only, change it) |
|---|---|
| `ADMIN_EMAIL` | `admin@cloudpulse.local` |
| `ADMIN_PASSWORD` | `ChangeMe123` |

Sign in at http://localhost:3000/login. Anyone can create a normal account at `/signup`
(set `ALLOW_SIGNUP=false` to turn that off). Changing `ADMIN_PASSWORD` later does **not**
change an existing account; to reset, run `docker compose down -v` (this deletes all data).

| Role | Can do |
|---|---|
| `user` | View the dashboard, metric history and alerts |
| `admin` | Everything a user can, plus: change thresholds, manage users (make admin, disable, delete), read the audit log, view system status |

How it works and why:
- **Passwords** are stored only as bcrypt hashes. Rules: 8–72 bytes, at least one letter and one number.
- **Sessions** are signed JWTs (`JWT_SECRET`, HS256) valid for `JWT_EXPIRE_MINUTES` (default 8 h). The browser keeps the token in an `HttpOnly`, `SameSite=Strict` cookie, which page scripts can't read. Scripts and curl can send the same token as `Authorization: Bearer <token>`.
- **Role and active flag are checked on every request**, so disabling a user or removing admin rights takes effect immediately.
- **Brute-force protection:** 5 failed sign-ins for one email within 5 minutes blocks that email for the rest of the window (HTTP 429). The counter lives in memory and resets when the backend restarts.
- **No lock-outs:** an admin can't demote, disable or delete themselves, and the last active admin can't be removed.
- **Audit log:** sign-ins, failed sign-ins, sign-ups, user changes and threshold changes are recorded in the `audit_log` table and shown in Admin → Audit log.
- `/api/health` stays public so Docker health checks keep working; every data endpoint needs a sign-in.

### Sign in with Google (optional)

The "Continue with Google" button appears on the sign-in and sign-up pages only once these
are set. It uses the standard OAuth 2.0 authorization-code flow with OpenID Connect: the
backend checks a random `state` and `nonce`, exchanges the code with Google, and verifies the
ID token's signature, issuer, audience and expiry with Google's public keys (`google-auth`).

1. Open https://console.cloud.google.com/, create (or pick) a project.
2. **APIs & Services → OAuth consent screen**: choose *External*, fill in the app name and your
   email, add the scopes `openid`, `email`, `profile`. While the app is in *Testing*, add the
   Google accounts that may sign in under **Test users**.
3. **APIs & Services → Credentials → Create credentials → OAuth client ID**, type *Web application*.
   Under **Authorized redirect URIs** add exactly: `http://localhost:3000/api/auth/google/callback`
4. Copy the client ID and secret into `.env`:
   ```
   GOOGLE_CLIENT_ID=1234567890-abc.apps.googleusercontent.com
   GOOGLE_CLIENT_SECRET=GOCSPX-...
   ```
5. `docker compose up -d backend`, then click **Continue with Google** at http://localhost:3000/login.

Rules: a new Google user gets the `user` role (an admin can promote them). If the Google
email matches an existing account, the Google login is linked to that account, which is safe
because Google has verified the address. Accounts made with Google have no password and
sign in only with Google. If you change the port or domain, update `APP_BASE_URL` and the
redirect URI in Google Cloud to match.

### Email alerts (Gmail)

Each user decides in **Settings** whether to get alert emails at their account address,
and whether for *warning and critical* or *critical only*. Emails are off by default.

How it works: when an alert opens, the backend writes one row per subscribed user into the
`notifications` table **in the same database transaction**, then a background worker sends
them over SMTP. A failed send is retried up to 5 times (after 1, 2, 4 and 8 minutes) and
the error is shown in Settings and Admin → System. A user gets at most one email per
host + metric + severity every `NOTIFY_COOLDOWN_MINUTES` (15), so a value hovering around a
threshold doesn't flood the inbox. An escalation from warning to critical still sends.

**Out of the box** emails go to **Mailpit**, a local test inbox: open http://localhost:8025
to read them. Nothing leaves your laptop.

**To send real email from your Gmail account:**
1. Turn on 2-Step Verification for the Gmail account: https://myaccount.google.com/security
2. Create an App Password at https://myaccount.google.com/apppasswords (16 characters).
   Gmail rejects your normal password for SMTP.
3. In `.env`:
   ```
   SMTP_HOST=smtp.gmail.com
   SMTP_PORT=587
   SMTP_USERNAME=your.address@gmail.com
   SMTP_PASSWORD=abcdefghijklmnop
   SMTP_FROM=CloudPulse Alerts <your.address@gmail.com>
   SMTP_SECURITY=starttls
   ```
4. `docker compose up -d backend`, then in the website go to **Settings → Send test email**.

Gmail limits personal accounts to roughly 500 emails per day, which is plenty for a demo.

### Optional extras (Grafana + cAdvisor)

```bash
docker compose --profile extras up -d
```
Grafana auto-loads the "CloudPulse - Host (Node Exporter)" dashboard. cAdvisor works best on
Linux. On Docker Desktop it may show little data; the Prometheus `cadvisor` target is DOWN
unless the profile is running, which is expected.

### Simulated mode (no real metrics)

Set `COLLECTOR_MODE=simulated` in `.env`, then `docker compose up -d collector`.
The dashboard shows a "SIMULATED demo data" banner.

### Stop and clean up

```bash
docker compose stop                       # stop, keep data
docker compose down                       # remove containers, keep the database volume
docker compose --profile extras down -v   # remove everything incl. stored metrics/alerts
```

## 5. Verification

### Automated end-to-end check
```bash
bash scripts/smoke_test.sh
```
Expected output ends with `All smoke checks passed.` It checks the API, website, nginx proxy,
Prometheus, that data endpoints need a login, admin sign-in, sign-up, that a normal user gets
403 from the admin API, stored history, Kafka consumption, a message read straight from the
topic, rows in PostgreSQL, and that an invalid threshold is rejected with 422. It deletes the
test user it created at the end.

### API examples

| Method & path | Access | Purpose |
|---|---|---|
| `GET /api/health` | public | CloudPulse's own health: database up/down, Kafka consumer counters. Always HTTP 200 (`status` = `ok` or `degraded`). |
| `POST /api/auth/signup` | public | Body `{"full_name","email","password"}` → 201, starts a session |
| `POST /api/auth/login` | public | Body `{"email","password"}` → user + `access_token`, sets the session cookie |
| `POST /api/auth/logout` | public | Clears the session cookie |
| `GET /api/auth/providers` | public | Which sign-in options are enabled (`google`, `signup`) |
| `GET /api/auth/google/login` | public | Redirects to Google's sign-in page |
| `GET /api/auth/google/callback` | public | Google redirects back here; starts a session, then redirects to the app |
| `GET` / `PUT /api/me/settings` | signed in | Email-alert preferences: `{"email_alerts": true, "alert_min_severity": "warning"}` |
| `GET /api/me/notifications` | signed in | Your recent emails and their delivery status |
| `POST /api/me/notifications/test` | signed in | Queue a test email to yourself (max one per minute) |
| `GET /api/auth/me` | signed in | The current user |
| `GET /api/status` | signed in | Monitored host: overall health (`healthy`/`warning`/`critical`/`unknown`) and latest value, level and staleness per metric |
| `GET /api/metrics/latest` | signed in | Latest stored value per host + metric |
| `GET /api/metrics/history?metric=cpu_percent&minutes=30&limit=500` | signed in | Stored points, oldest first (`minutes` 1–1440, `limit` 1–5000) |
| `GET /api/metrics/count` | signed in | Total stored metric rows |
| `GET /api/alerts?status=active\|resolved\|all&limit=50` | signed in | Alert history, newest first |
| `GET /api/thresholds` | signed in | Current thresholds |
| `PUT /api/thresholds/{metric}` | admin | Body `{"warning": 70, "critical": 90}` |
| `GET /api/admin/users` | admin | All users |
| `PATCH /api/admin/users/{id}` | admin | Body `{"role": "admin"}` and/or `{"is_active": false}` |
| `DELETE /api/admin/users/{id}` | admin | Delete a user |
| `GET /api/admin/audit?limit=100` | admin | Recent audit-log entries |
| `GET /api/admin/system` | admin | Kafka consumer, database and access-settings summary |

```bash
curl http://localhost:8000/api/health
# {"status":"ok","database":"up","kafka_consumer":{"running":true,"connected":true,
#  "messages_consumed":120,"messages_stored":120,"messages_invalid":0,...}}

curl http://localhost:8000/api/status
# HTTP 401 {"detail":"Please sign in."}

# Sign in and keep the token (copy "access_token" from the response):
curl -X POST http://localhost:8000/api/auth/login -H "Content-Type: application/json" \
     -d '{"email":"admin@cloudpulse.local","password":"ChangeMe123"}'
TOKEN=<paste access_token here>

curl -H "Authorization: Bearer $TOKEN" http://localhost:8000/api/status
# {"overall":"healthy","hosts":["docker-host"],"metrics":[{"metric":"cpu_percent","value":7.3,
#  "unit":"percent","source":"prometheus","level":"ok","stale":false,...}, ...]}

curl -H "Authorization: Bearer $TOKEN" "http://localhost:8000/api/metrics/history?metric=memory_percent&minutes=10"

curl -X PUT http://localhost:8000/api/thresholds/cpu_percent -H "Authorization: Bearer $TOKEN" \
     -H "Content-Type: application/json" -d '{"warning": 90, "critical": 10}'
# HTTP 422 {"detail":[{"msg":"Value error, warning must be lower than critical",...}]}
```

Error behaviour: not signed in or session expired → 401, signed in but not an admin → 403,
wrong email/password → 401 `Incorrect email or password.`, too many failed sign-ins → 429,
duplicate sign-up email → 409, unknown metric → 404 (PUT) or 422 (query parameter),
invalid values → 422, database unreachable → 503 `{"detail":"Database unavailable. Try again shortly."}`.
No data yet → `overall: "unknown"` with an explanatory `message`. A metric older than
`STALE_AFTER_SECONDS` (60) is marked `stale: true` with level `unknown`.

### See events in Kafka
```bash
# Git Bash on Windows: prefix with MSYS_NO_PATHCONV=1
docker compose exec kafka /opt/kafka/bin/kafka-console-consumer.sh \
  --bootstrap-server localhost:9092 --topic cloudpulse.metrics --max-messages 4
# (waits for the next 4 live events; add --from-beginning to replay history)

docker compose exec kafka /opt/kafka/bin/kafka-consumer-groups.sh \
  --bootstrap-server localhost:9092 --describe --group cloudpulse-backend
# LAG near 0 means the backend keeps up with the collector
```

### See rows in PostgreSQL
```bash
docker compose exec postgres psql -U cloudpulse -d cloudpulse -c \
  "SELECT metric, count(*), round(avg(value)::numeric,2) AS avg, max(collected_at) FROM metrics GROUP BY metric;"
docker compose exec postgres psql -U cloudpulse -d cloudpulse -c \
  "SELECT id, metric, severity, status, trigger_value, threshold, triggered_at FROM alerts ORDER BY id DESC LIMIT 5;"
```

### Trigger an alert (manual demo)
```bash
bash scripts/trigger_alert.sh            # signs in as admin, sets CPU warning threshold to 0.1 %
# wait 10-20 s: the dashboard shows a "Warning" alert, overall health turns Warning
bash scripts/trigger_alert.sh --restore  # back to 70/90; the alert resolves on the next event
```
You can do the same as an admin in **Admin → Thresholds**. For a "real" spike, you
can also create CPU load: `docker run --rm -d --name burn alpine sh -c "yes > /dev/null"`
(stop with `docker rm -f burn`). On a machine with many cores, one `yes` may stay below 70 %.

### Unit tests and lint (no Docker needed)
```bash
cd backend   && pip install -r requirements-dev.txt && ruff check . && pytest -q   # 79 tests
cd collector && pip install -r requirements-dev.txt && ruff check . && pytest -q   # 6 tests
cd frontend  && npm ci && npm run build
```

### Five-minute presentation demo
1. `docker compose ps` shows every service healthy.
2. Open http://localhost:9090/targets and show `node` is UP (real metrics source).
3. Run the `kafka-console-consumer` command and show live JSON events arriving every 10 s.
4. Open http://localhost:3000, show the landing page, create an account at Sign up, and show the dashboard cards (source: Prometheus / Node Exporter) and the history chart. Point out there is no Admin section for a normal user.
5. Run the `psql` query and show the row count growing.
6. Sign out, sign in as the admin, lower the CPU threshold in Admin → Thresholds, and show the alert appear. Then restore it and show it resolve. Open Admin → Audit log to show the change was recorded, and Admin → Users to promote or disable the account from step 4.
7. `docker compose stop postgres`: the dashboard shows an error, but the collector keeps publishing to Kafka. Run `docker compose start postgres` and the backend catches up from Kafka with no data lost. This shows why the event log matters.

## 6. CI (GitHub Actions)

`.github/workflows/ci.yml` runs on every push and pull request:
1. **backend**: ruff lint + pytest
2. **collector**: ruff lint + pytest
3. **frontend**: `npm ci` + production build
4. **smoke**: `docker compose up --build` on the runner, then `scripts/smoke_test.sh`, then teardown

## 7. Limitations (state these honestly)

- One monitored host; on Docker Desktop that host is Docker's Linux VM.
- The network metric covers only the Node Exporter container's network namespace in the Compose demo.
- Single Kafka broker and single PostgreSQL instance, so there is no high availability.
- Accounts are basic: no password reset, email verification or two-factor login. The demo
  `JWT_SECRET` and admin password in `.env.example` must be changed before exposing the site.
  The sign-in rate limit is per email and in memory only. The site runs on plain HTTP locally, so
  set `COOKIE_SECURE=true` once it is behind HTTPS.
- No data retention: metrics grow by about 35,000 rows/day (fine for a demo).
- Alerts can flap around a threshold (no hysteresis), and there are no notifications.
- The dashboard polls every 5 s rather than using push (WebSocket/SSE).

## 8. Optional extensions (only after the MVP works)

1. Alert hysteresis or "N consecutive readings" before opening/resolving an alert.
2. Email/Slack/webhook notifications as a **second Kafka consumer group**, a good demo of fan-out.
3. A retention job (e.g. delete metrics older than 7 days) or TimescaleDB.
4. Monitoring several hosts (several Node Exporters, host selector in the UI).
5. Server-Sent Events for live dashboard updates instead of polling.
6. Container metrics from cAdvisor as additional event types.
7. Deploy to AWS following `docs/aws-deployment.md`, or to minikube with `k8s/`.

## Troubleshooting

- **Port already in use:** change the port in `.env` and rerun `docker compose up -d`.
- **No metrics after 2 minutes:** run `docker compose logs collector` and check http://localhost:9090/targets.
- **Dashboard says API unreachable:** run `docker compose ps backend` and `docker compose logs backend`.
- **Reset all data:** `docker compose down -v && docker compose up -d --build`.
- This stack uses the Compose project name `cloudpulse-mvp`, so it never shares containers
  or volumes with other Compose projects on the same machine.
