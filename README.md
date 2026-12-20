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
| Dashboard | Overall health, 4 current-value cards, 30-min history chart, active alerts, full alert history page; tabs to switch between servers |
| Website checks | Any signed-in user adds their own URLs on the **Websites** page (up to 10; admins see all); the collector requests each one every 30 s and publishes the result to Kafka topic `cloudpulse.checks`; up/down status, response time, 24 h uptime, and a "website down" alert + email after 3 failed checks in a row |
| Several servers | Admins add servers (name + Node Exporter address) in **Admin → Servers**; Prometheus picks them up from a targets file without a restart, and the collector reads every server |
| Threshold alerts | Thresholds stored in PostgreSQL, editable by admins; state-based alerts without duplicates |
| Accounts | Sign-up/sign-in with email + password **or Google** (OAuth 2.0 / OpenID Connect), bcrypt password hashes, JWT session in an HttpOnly cookie, roles `user` and `admin` |
| Alert events | New alerts go to a second Kafka topic (`cloudpulse.alerts`) through a transactional outbox; a separate **notifier** service consumes them with its own consumer group and sends the emails |
| Flapping protection | An alert opens, escalates or closes only after 3 readings in a row agree (`ALERT_CONFIRM_COUNT`) |
| Email alerts | Opt-in per user: alert emails over SMTP (real Gmail via App Password, or the bundled Mailpit test inbox), outbox table with retries, 15-min cooldown, test-email button |
| Admin panel | Manage users (role, enable/disable, delete), edit thresholds, audit log, system status |
| Tests + CI | 209 pytest tests, ruff lint, frontend build, end-to-end Docker smoke test (incl. login/role checks) in GitHub Actions |
| Optional demos | Grafana + cAdvisor (Compose profile `extras`), Kubernetes manifests, AWS outline |

**Intentionally out of scope:** password reset by email, email verification for password
sign-ups, two-factor login, Slack/SMS notifications, multiple Kafka brokers, automatic server discovery,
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
    B -->|new alerts, via outbox<br/>topic cloudpulse.alerts| K
    K -->|consumer group<br/>cloudpulse-notifier| NT[Notifier<br/>Python]
    NT -->|queue + send| M[SMTP: Mailpit :8025<br/>or Gmail]
    W((Websites)) -. HTTP check every 30s .- C
    C -->|check results<br/>topic cloudpulse.checks| K
    P -. optional .-> G[Grafana :3001]
```

| Component | Role |
|---|---|
| **Node Exporter** | Exposes host CPU, memory, filesystem and network counters. One runs in Compose (`docker-host`); more servers can be added. |
| **Prometheus** | Scrapes every Node Exporter every 5 s and answers PromQL queries. Each target carries a `host` label. |
| **Collector** (`collector/collector.py`) | Every 10 s runs 4 PromQL queries grouped `by (host)`, so one query returns a value for every server. Converts results to normalized events and publishes them to Kafka (key = host). A second thread requests every registered website every 30 s and publishes one check result per site to `cloudpulse.checks`. It creates the topics at startup if they are missing. |
| **Kafka** | Durable event log that decouples producers from consumers. |
| **Backend** (`backend/app`) | A background thread consumes events. It validates them, inserts each into `metrics`, and updates `alerts` in the same transaction, then commits the Kafka offset. It also serves the REST API. |
| **Alert publisher** (`backend/app/alert_publisher.py`) | Thread in the backend. Sends alerts that are not yet published to the Kafka topic `cloudpulse.alerts`, waits for Kafka to confirm, then marks them published (transactional outbox, see below). |
| **Notifier** (`backend/app/notifier.py`) | Separate container (same image, command `python -m app.notifier`). Consumes `cloudpulse.alerts` as consumer group `cloudpulse-notifier`, queues one email per subscribed user, and sends them over SMTP. |
| **PostgreSQL** | Stores metric history, alerts, thresholds, users, the email queue and the audit log. |
| **Frontend** | React app built by Vite and served by nginx, which proxies `/api` to the backend, so no CORS setup is needed. |

**Why is the metric consumer inside the backend, but the notifier separate?** The metric
consumer runs as a thread inside the FastAPI process: it shares the database code with the API,
and a separate container would add little. The notifier is separate on purpose: it shows the
main benefit of Kafka. Two consumer groups (`cloudpulse-backend` on metrics,
`cloudpulse-notifier` on alerts) each keep their own read position, so the notifier can be
stopped, restarted or replaced without the backend noticing, and no alert is lost meanwhile.

**Alert event flow (transactional outbox):**
1. The metric consumer stores a reading and, if needed, opens an alert in **one** database
   transaction. The new alert row has `published_at = NULL`.
2. The alert publisher reads unpublished alerts every 2 s, publishes them to
   `cloudpulse.alerts` (key = host, `acks=all`), and sets `published_at` only after Kafka
   confirms. If Kafka is down, alerts wait in the table and go out when it is back.
3. The notifier consumes the event, inserts the emails into `notifications`, and commits its
   Kafka offset only after that insert. A re-delivered event creates no duplicate emails
   (unique index on `notifications(user_id, alert_id)`).

Writing to the database and Kafka directly in one step could lose an alert (database commit
succeeds, Kafka publish fails) or announce one that was never saved. The outbox avoids both.

**Alert event format** (topic `cloudpulse.alerts`):

```json
{
  "type": "alert.opened",
  "alert_id": 8,
  "host": "docker-host",
  "metric": "cpu_percent",
  "severity": "warning",
  "threshold": 0.1,
  "trigger_value": 19.9,
  "unit": "percent",
  "message": "cpu_percent on docker-host is 19.9 percent, at or above the warning threshold of 0.1 percent",
  "triggered_at": "2026-12-20T08:53:01.911000+00:00"
}
```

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
- Level per reading: `ok`, `warning` (value ≥ warning threshold), or `critical` (value ≥ critical threshold). Thresholds are inclusive and use the metric's own unit.
- **Flapping protection** (`ALERT_CONFIRM_COUNT`, default 3): the alert follows the level the **last 3 readings agree on**, not the newest reading alone. It raises (opens or escalates) only when all 3 are at least that high, and lowers (de-escalates or resolves) only when all 3 are below the current level. With readings every 10 s, an alert opens or closes about 20–30 s after the value crosses the threshold. Set it to 1 to react to every reading.
- At most **one active alert** per host + metric (enforced by a partial unique index).
- Same level again: the existing alert's `last_value`/`last_seen_at` is updated, and no duplicate is created.
- Level changes (e.g. warning → critical): the old alert is resolved and a new one opens.
- Back to ok: the alert is resolved.
- Threshold changes apply from the next incoming event (≤ 10 s). The last 3 stored readings are compared with the **new** thresholds, so after a big threshold change the alert can open or close at once.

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
│   │   ├── consumer.py          # Kafka consumer thread (metrics -> PostgreSQL)
│   │   ├── alert_publisher.py   # outbox relay thread (new alerts -> Kafka cloudpulse.alerts)
│   │   ├── notifier.py          # separate notifier service (cloudpulse.alerts -> emails)
│   │   ├── notifications.py     # email building and SMTP sending
│   │   ├── google_oauth.py      # Sign in with Google (OAuth 2.0 / OpenID Connect)
│   │   ├── hosts.py             # shared config files (Prometheus targets, websites) + scrape health
│   │   └── schema.sql           # tables (metrics, alerts, thresholds, users, audit_log)
│   ├── Dockerfile
│   ├── .dockerignore
│   ├── pyproject.toml
│   ├── requirements.txt
│   ├── requirements-dev.txt
│   └── tests/
│       ├── test_alerting.py     # alert rules incl. flapping protection
│       ├── test_alert_events.py # outbox publisher + notifier consumer
│       ├── test_hosts.py        # add/remove servers, targets file, per-host status
│       ├── test_websites.py     # website validation, states, APIs, down email
│       ├── test_account.py      # alert rules, profile, password change and reset
│       ├── test_servers.py      # user servers: agent script, ingest, privacy
│       ├── test_notifications.py
│       ├── test_google.py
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
│   ├── public/agent/cloudpulse_agent.py  # the agent users run on their own machines (served at /agent/...)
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
│       │   ├── ForgotPassword.jsx   # asks for a reset link
│       │   ├── ResetPassword.jsx    # sets a new password from the emailed link
│       │   ├── NotFound.jsx
│       │   ├── app/Overview.jsx
│       │   ├── app/AlertsPage.jsx
│       │   ├── app/Websites.jsx     # website checks (each user's own)
│       │   ├── app/Rules.jsx        # personal alert rules
│       │   ├── app/MyServers.jsx    # user's own servers + agent setup
│       │   ├── app/Settings.jsx     # profile, password, email alerts
│       │   ├── admin/Users.jsx
│       │   ├── admin/Hosts.jsx      # monitored servers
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
    ├── aws-deployment.md        # OPTIONAL AWS outline (no account needed)
    └── azure-deployment.md      # deploy on an Azure VM with a domain and HTTPS (step by step)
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

Kafka (9092) is **not** published to your laptop. PostgreSQL is published only on
`127.0.0.1:5433` for database tools such as pgAdmin (user `cloudpulse`, password from `.env`,
database `cloudpulse`). You can also reach both with
`docker compose exec` (see Verification). Port 5433 (not 5432) avoids clashing with a local PostgreSQL.
If a port is already taken, change `FRONTEND_PORT` / `BACKEND_PORT` / `PROMETHEUS_PORT` / `POSTGRES_HOST_PORT` in `.env`.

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
| `user` | View the dashboard, metric history and alerts; manage their own websites and alert rules; edit their name and password |
| `admin` | Everything a user can, plus: change thresholds, manage users (make admin, disable, delete), read the audit log, view system status |

How it works and why:
- **Passwords** are stored only as bcrypt hashes. Rules: 8–72 bytes, at least one letter and one number.
- **Sessions** are signed JWTs (`JWT_SECRET`, HS256) valid for `JWT_EXPIRE_MINUTES` (default 8 h). The browser keeps the token in an `HttpOnly`, `SameSite=Strict` cookie, which page scripts can't read. Scripts and curl can send the same token as `Authorization: Bearer <token>`.
- **Role and active flag are checked on every request**, so disabling a user or removing admin rights takes effect immediately.
- **Brute-force protection:** 5 failed sign-ins for one email within 5 minutes blocks that email for the rest of the window (HTTP 429). The counter lives in memory and resets when the backend restarts.
- **No lock-outs:** an admin can't demote, disable or delete themselves, and the last active admin can't be removed.
- **Profile and password (Settings):** users change their name and password. Changing the
  password needs the current one (Google-only accounts can set one without), and ends every
  other session: tokens issued before `users.password_changed_at` are refused.
- **Forgot password:** "Forgot password?" on the sign-in page emails a reset link. The link holds
  a random 256-bit token; only its SHA-256 hash is stored (`password_resets`). It works once,
  expires after 30 minutes, and at most 3 links per account per hour are sent. The page gives
  the same answer whether or not the email has an account. Needs email to be configured.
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

How it works: when an alert opens, the backend publishes an `alert.opened` event to Kafka
(see "Alert event flow" above). The separate **notifier** service consumes it, writes one row
per subscribed user into the `notifications` table, and sends them over SMTP. Test emails from
Settings go straight into that table and are sent by the notifier too. A failed send is retried up to 5 times (after 1, 2, 4 and 8 minutes) and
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

### Monitoring more servers (Admin → Servers)

An admin can add any machine that runs **Node Exporter** and is reachable from your laptop:

1. On the other machine (Linux with Docker: a second laptop, VM, Raspberry Pi or cloud VM):
   ```bash
   docker run -d --name node-exporter --restart unless-stopped --net=host --pid=host \
     -v /:/host:ro,rslave prom/node-exporter:v1.8.2 --path.rootfs=/host
   ```
   Check from your laptop that `http://<its-ip>:9100/metrics` opens (port 9100 open in its firewall).
2. In CloudPulse: **Admin → Servers → Add a server**, name `web-1`, address `192.168.1.20:9100`.
3. Within ~10 s Prometheus starts scraping it (scrape status **Up** on the Servers page), ~10 s
   later the first metrics arrive, and a `web-1` tab appears on the dashboard.

How it works: the backend stores the server in the `hosts` table and rewrites
`hosts.json` on a Docker volume shared with Prometheus (`file_sd_configs` in
`prometheus/prometheus.yml`). Prometheus re-reads that file every 10 s and labels the target
`host=web-1`; the collector's queries group by that label, so new servers need no code or
restart. Removing a server stops scraping it, resolves its active alerts and keeps its history.
Thresholds are shared by all servers.

**Demo on one laptop:** `docker compose --profile demo-host up -d` starts a second Node
Exporter; add it as `demo-server` / `node-exporter-2:9100`. It runs in the same Docker VM, so its
CPU and memory match `docker-host`. It proves the add-a-server flow, not a second machine.
Windows machines need `windows_exporter`, whose metric names differ; CloudPulse reads Node
Exporter (Linux/macOS) metrics only.

### My servers (users monitor their own machines with the agent)

Any user can monitor their **own** computer or server, on Windows, Linux or macOS:

1. **My servers → Add server** (a name such as `my-laptop`). CloudPulse shows a secret token
   (`cpa_…`, shown once; only its SHA-256 hash is stored) and copy-paste commands.
2. On that machine:
   - **Linux cloud server (AWS EC2, Azure VM, Google Cloud, DigitalOcean, …):** one command,
     `curl -fsSL https://<site>/agent/install.sh | sudo sh -s -- --url https://<site> --token cpa_…`.
     [`install.sh`](frontend/public/agent/install.sh) installs Python 3 and psutil with the
     system package manager (apt, dnf, yum or zypper; pip into `/opt/cloudpulse/lib` as a
     fallback), stores the URL and token in `/etc/cloudpulse/agent.env` (root-only), sends a
     test report, and creates the systemd service `cloudpulse-agent`. The service runs as an
     unprivileged dynamic user, survives logout and reboots, and stops (no retry loop) if the
     token is revoked. `--uninstall` removes it. Tested on Ubuntu 24.04, Debian 12 and Amazon
     Linux 2023 (and the service under systemd on Ubuntu 24.04). No inbound ports or
     security-group changes are needed: the agent only makes outgoing HTTPS requests.
   - **Windows / macOS:** download `https://<site>/agent/cloudpulse_agent.py`, install psutil
     (`py -m pip install psutil`, or a venv on macOS), and run
     `python cloudpulse_agent.py --url https://<site> --token cpa_…` (runs while the window is open).
3. Every 10 s the agent POSTs CPU, memory, disk and network to `/api/ingest`. The backend checks
   the token and value ranges and **publishes the readings to the Kafka topic
   `cloudpulse.metrics`**; the normal consumer stores them, checks thresholds and rules, and opens
   alerts. Same pipeline as Prometheus data, with `source = agent`.

Why push instead of Prometheus pulling? The user doesn't have to open a port to the internet,
it works behind home routers and on Windows, and users can't make the server's Prometheus
contact arbitrary addresses. (Admins can still add Node Exporter servers on Admin → Servers;
those, like the built-in `docker-host`, are visible to admins only.)

Privacy: **a regular user sees only the servers they added.** A new account starts with an
empty dashboard and an "Add your first server" button. A user's servers, their metrics,
history and alerts are visible only to that user and admins. Threshold-alert emails for a
user's server go only to its owner; alerts for admin servers (e.g. `docker-host`) go only to
admins. "Any server" rules match only the rule owner's own servers. Limits: 5 servers per user (admins unlimited), at most one
report per server every 5 seconds. "New token" replaces a lost or leaked token; removing the
server revokes it.

### Website checks (Websites page)

Any signed-in user can add a website on the **Websites** page (name + `http://` or `https://`
URL). Each website belongs to the user who added it:

- Regular users see, remove and get emails for **only their own** websites, up to
  `WEBSITES_PER_USER` (default 10). Admins see everyone's websites, with an Owner column, and can
  remove any of them.
- Two users may check the same URL; website **names** are unique across all users, because the
  name labels the alert.
- Regular users can only add **public** addresses. `localhost`, private/loopback/link-local IPs
  (e.g. `192.168.x.x`, `169.254.169.254`), `.local` names and single-word names such as
  `postgres` are refused, so the checker can't be used to probe CloudPulse's own containers or
  your home network. This checks the address as typed; a public name whose DNS points to a
  private IP is not caught, so it is a demo safeguard, not a complete SSRF defence.

- Every 30 s (`WEBSITE_CHECK_INTERVAL_SECONDS`) the collector sends a GET request to each URL
  (10 s timeout, redirects followed, only the status line is read).
- **Up** = an HTTP status below 400. Anything else (4xx/5xx, timeout, DNS failure, refused
  connection, bad TLS certificate) is a failed check, with the reason shown.
- Results go to Kafka topic `cloudpulse.checks`; the backend stores them in `website_checks`.
- After **3 failed checks in a row** (`ALERT_CONFIRM_COUNT`) a critical "Website down" alert
  opens (state **Down**; a single failure only shows **Failing**). It closes after 3 good checks.
  The alert goes through the same outbox → `cloudpulse.alerts` → notifier path, and the
  website's **owner** gets a "[CloudPulse] DOWN: website …" email (if alert emails are on in
  Settings). Other users don't see the alert.
- The page shows status, HTTP code, response time (last and 1 h average), 24 h uptime, a bar of
  recent checks, and a response-time chart. The Overview shows an up/down summary.

The list of websites reaches the collector the same way servers reach Prometheus: the backend
writes `websites.json` to the shared volume, and the collector re-reads it every cycle.
Checks run from inside Docker, so `http://localhost` would mean the collector container itself.
Admins may add internal URLs such as `http://frontend/` (the CloudPulse site; the smoke test
uses this).

### My alert rules (personal alerts)

Every user can create their own rules on **My alert rules**, separate from the admin's global
thresholds, e.g. *"email me if Memory usage on my-laptop is above 60 % for 2 minutes"*.

- A rule has a metric, a server (or **any server**), **above/below**, a threshold (percent, or
  KB/s for network) and a duration of 0–60 minutes. Up to 20 rules per user.
- The backend's Kafka consumer checks every new metric event against the matching enabled
  rules. A rule fires when the value has been past the threshold for every reading of the last
  *duration* minutes (one normal reading restarts the count).
- When a rule starts firing, its owner gets one email ("[CloudPulse] Your rule …"), through the
  same notifications outbox. It emails again only after the value went back to normal and the
  rule fires again, and at most once per `NOTIFY_COOLDOWN_MINUTES` per rule and server.
- Rule emails are sent even if general alert emails are off: creating a rule is the opt-in.
- The page shows each rule's state (Normal / Firing on which server since when) and its last email.
- State is stored per rule and server in `alert_rule_state`. Editing a rule resets its state.

### Put it online (Azure VM, your own domain, HTTPS)

[docs/azure-deployment.md](docs/azure-deployment.md) deploys the same stack on one Azure for
Students VM: a free `*.cloudapp.azure.com` name (or your own domain), automatic HTTPS through
Caddy (`docker-compose.prod.yml`, `deploy/Caddyfile`), and only ports 80/443 public.
`bash deploy/make-prod-env.sh <domain> <email>` writes the production `.env` with new random
secrets. Not needed for the local demo.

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
| `PUT /api/me/profile` | signed in | Body `{"full_name":"..."}` |
| `PUT /api/me/password` | signed in | Body `{"current_password":"...","new_password":"..."}`; signs out other sessions |
| `POST /api/auth/forgot-password` | public | Body `{"email":"..."}` → 202, same answer for unknown emails; 503 if email isn't configured |
| `POST /api/auth/reset-password` | public | Body `{"token":"...","new_password":"..."}` → signs in; 400 invalid/used/expired |
| `POST /api/servers` | signed in | Body `{"name":"my-laptop"}` → 201 with the agent `token` (shown once); 409 name taken / limit |
| `POST /api/servers/{name}/token` | owner or admin | New token; the old one stops working |
| `DELETE /api/servers/{name}` | owner or admin | Remove an agent server |
| `POST /api/ingest` | agent token (`Authorization: Bearer cpa_…`) | Body `{"cpu_percent","memory_percent","disk_percent","network_bytes_per_sec"?,"agent"?}` → 202, published to Kafka; 401 bad token, 429 too often, 503 Kafka down |
| `GET /api/rules` | signed in | Your alert rules with firing state |
| `POST /api/rules`, `PUT /api/rules/{id}`, `DELETE /api/rules/{id}` | owner | Body `{"name","metric","host" (null = any),"operator":"above"\|"below","threshold","duration_minutes","enabled"}` |
| `GET /api/auth/me` | signed in | The current user |
| `GET /api/status?host=web-1` | signed in | Overall health (`healthy`/`warning`/`critical`/`unknown`) and latest value, level and staleness per metric. `host` is optional; `host_summary` gives the health of every server |
| `GET /api/hosts` | signed in | Registered servers with Prometheus scrape health and whether data is arriving |
| `GET /api/websites` | signed in | Your websites (admins: all) with state (`up`/`failing`/`down`/`unknown`), last check, 24 h uptime, average response time, plus a summary |
| `GET /api/websites/{name}/history?minutes=60` | signed in | Check results, oldest first (`minutes` 5–1440) |
| `POST /api/websites` | signed in | Body `{"name":"my-blog","url":"https://example.com"}` → 201, owned by you; 409 name taken / limit reached, 422 invalid or internal URL |
| `DELETE /api/websites/{name}` | owner or admin | Stop checking a website (history is kept) |
| `POST /api/admin/hosts` | admin | Body `{"name":"web-1","address":"192.168.1.20:9100"}` → 201; 409 if name/address used, 422 if invalid |
| `DELETE /api/admin/hosts/{name}` | admin | Stop monitoring a server (the built-in `docker-host` can't be removed) |
| `GET /api/metrics/latest` | signed in | Latest stored value per host + metric |
| `GET /api/metrics/history?metric=cpu_percent&minutes=30&limit=500&host=web-1` | signed in | Stored points, oldest first (`minutes` 1–1440, `limit` 1–5000, `host` optional) |
| `GET /api/metrics/count` | signed in | Total stored metric rows |
| `GET /api/alerts?status=active\|resolved\|all&limit=50&host=web-1` | signed in | Alert history, newest first (`host` optional) |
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

# Alert events (one message per opened alert) and the notifier's position:
docker compose exec kafka /opt/kafka/bin/kafka-console-consumer.sh \
  --bootstrap-server localhost:9092 --topic cloudpulse.alerts --from-beginning --timeout-ms 5000
docker compose exec kafka /opt/kafka/bin/kafka-consumer-groups.sh \
  --bootstrap-server localhost:9092 --describe --group cloudpulse-notifier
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
# wait up to ~30 s: the dashboard shows a "Warning" alert, overall health turns Warning
bash scripts/trigger_alert.sh --restore  # back to 70/90; resolves once 3 readings are below it
```
You can do the same as an admin in **Admin → Thresholds**. For a "real" spike, you
can also create CPU load: `docker run --rm -d --name burn alpine sh -c "yes > /dev/null"`
(stop with `docker rm -f burn`). On a machine with many cores, one `yes` may stay below 70 %.

### Unit tests and lint (no Docker needed)
```bash
cd backend   && pip install -r requirements-dev.txt && ruff check . && pytest -q   # 196 tests
cd collector && pip install -r requirements-dev.txt && ruff check . && pytest -q   # 13 tests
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
8. **Notifier catch-up (Kafka fan-out):** turn on email alerts in Settings, run `docker compose stop notifier`, then trigger an alert. The alert appears on the dashboard but no email arrives, and `kafka-consumer-groups.sh --describe --group cloudpulse-notifier` shows lag 1. Run `docker compose start notifier`: within ~10 s the email arrives (Mailpit at http://localhost:8025, or Gmail) and the lag drops to 0.
9. **Add a server:** `docker compose --profile demo-host up -d`, then Admin → Servers → add `demo-server` / `node-exporter-2:9100`. Show the scrape status turn **Up**, the new tab on the dashboard, and the collector log (`docker compose logs -f collector`) publishing events for both hosts.

## 6. CI (GitHub Actions)

`.github/workflows/ci.yml` runs on every push and pull request:
1. **backend**: ruff lint + pytest
2. **collector**: ruff lint + pytest
3. **frontend**: `npm ci` + production build
4. **smoke**: `docker compose up --build` on the runner, then `scripts/smoke_test.sh`, then teardown

## 7. Limitations (state these honestly)

- The built-in host is Docker's Linux VM on Docker Desktop. Extra servers need Node Exporter (no Windows support) and must be reachable from the laptop. The admin's thresholds are global; per-user rules only send emails, they don't create shared alerts.
- The network metric covers only the Node Exporter container's network namespace in the Compose demo.
- Single Kafka broker and single PostgreSQL instance, so there is no high availability.
- Accounts are basic: no email verification or two-factor login. Password-reset emails sit in
  the `notifications` table (their link expires after 30 minutes and works once). The demo
  `JWT_SECRET` and admin password in `.env.example` must be changed before exposing the site.
  The sign-in rate limit is per email and in memory only. The site runs on plain HTTP locally, so
  set `COOKIE_SECURE=true` once it is behind HTTPS.
- No data retention: metrics grow by about 35,000 rows/day (fine for a demo).
- Flapping protection only counts readings; a value that crosses the threshold every 3rd reading still keeps an alert open. Email is the only notification channel.
- The dashboard polls every 5 s rather than using push (WebSocket/SSE).

## 8. Optional extensions (only after the MVP works)

1. Slack or webhook notifications as a third consumer group on `cloudpulse.alerts`.
2. Publish `alert.resolved` events too, and email when an alert clears.
3. A retention job (e.g. delete metrics older than 7 days) or TimescaleDB.
4. Per-server thresholds, and server groups/tags.
5. Server-Sent Events for live dashboard updates instead of polling.
6. Container metrics from cAdvisor as additional event types.
7. Deploy to Azure following `docs/azure-deployment.md`, to AWS following `docs/aws-deployment.md`, or to minikube with `k8s/`.

## Troubleshooting

- **Port already in use:** change the port in `.env` and rerun `docker compose up -d`.
- **No metrics after 2 minutes:** run `docker compose logs collector` and check http://localhost:9090/targets.
- **Dashboard says API unreachable:** run `docker compose ps backend` and `docker compose logs backend`.
- **Reset all data:** `docker compose down -v && docker compose up -d --build`.
- This stack uses the Compose project name `cloudpulse-mvp`, so it never shares containers
  or volumes with other Compose projects on the same machine.
