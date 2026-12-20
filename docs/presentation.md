# CloudPulse: presentation notes

## 1. Problem
Servers and cloud resources fail gradually: CPU saturates, memory fills, disks run out. Teams
need to **see current health, look at recent history, and be alerted** when a resource crosses
a limit. A naive design has a dashboard query every machine directly, which couples everything
together and loses data whenever one part is down.

## 2. Solution in one sentence
CloudPulse collects host metrics with Prometheus, turns them into **events on an Apache Kafka
topic**, and a backend consumes those events to store history, evaluate alert thresholds, and
serve a React dashboard.

## 3. Architecture (walk through the diagram in the README)
Node Exporter → Prometheus → Collector → **Kafka** → Backend (FastAPI + consumer) → PostgreSQL → REST API → React

- **Producer:** the collector publishes one JSON event per metric every 10 seconds.
- **Broker:** Kafka stores events durably in topic `cloudpulse.metrics`.
- **Consumer:** the backend reads events in consumer group `cloudpulse-backend`, writes to
  PostgreSQL, and evaluates alerts in the same database transaction.

## 4. Why event-driven?
- **Decoupling:** the collector doesn't know who uses the data. A notification service could
  subscribe to the same topic without changing the collector.
- **Buffering / resilience:** if the database or backend is down, events wait in Kafka. When
  the backend returns, it resumes from its last committed offset (shown live in the demo).
- **Replay:** events can be re-read from the beginning, for example to rebuild a database.
- **Exactly-once effect with simple tools:** at-least-once delivery plus a unique `event_id`
  means duplicates are ignored.

## 5. Alerting design
Thresholds (warning/critical) are stored in PostgreSQL and editable from the dashboard.
Alerts are **state-based**: one active alert per metric, updated rather than duplicated,
resolved when the value recovers, and replaced when severity changes.

## 6. Accounts and roles
Visitors see a public landing page and can sign up. Signed-in users view the dashboard; admins
also manage users, change thresholds, and read an audit log. Passwords are bcrypt-hashed,
sessions are signed JWTs in an HttpOnly cookie, roles are re-checked on every request, failed
sign-ins are rate-limited, and the last admin can't be removed.

**Sign in with Google** uses the standard OAuth 2.0 authorization-code flow with OpenID
Connect: the browser goes to Google, Google sends back a one-time code, the backend swaps it
for an ID token and verifies the token's signature and audience with Google's public keys.
A random `state` value stops forged callbacks. Google is optional: without a client ID the
button is hidden and email + password still works.

**Email alerts:** users opt in from Settings. When an alert opens, the backend writes one row
per subscriber into a `notifications` table in the same transaction as the alert (an
"outbox"), and a background worker sends the emails over SMTP: real Gmail with an App
Password, or the local Mailpit inbox in the demo. Failed sends retry with back-off, and a
15-minute cooldown per metric stops a flapping value from flooding inboxes.

## 7. DevOps practices shown
Docker images for each service, Docker Compose with health checks, configuration through
environment variables, automated tests, GitHub Actions CI with an end-to-end smoke test,
and optional Kubernetes manifests plus an AWS deployment outline.

## 8. Honest limitations
Single host (Docker's VM on Windows/macOS), single-broker Kafka, basic accounts (no password reset or 2FA), email as
the only notification channel, no data retention, a narrow network metric in the Compose demo, and possible
alert flapping. It is a demonstration, not production monitoring.

## 9. What I would do next
Alert hysteresis, moving email sending into its own Kafka consumer (shows fan-out), multi-host support,
data retention, and live updates via Server-Sent Events.

## Likely questions
- *Why not let the dashboard query Prometheus directly?* That works for graphs (Grafana does
  it). The project's goal is to practise an event pipeline with persistence and custom alert
  logic; Kafka adds buffering, replay and fan-out.
- *Why is the consumer inside the API process?* Fewer moving parts for a student project. In
  production you would split it so the API and consumer scale independently.
- *What happens if Kafka goes down?* The collector logs delivery failures and keeps trying,
  and the API still serves stored data. Status becomes `unknown` once data is older than 60 s.
