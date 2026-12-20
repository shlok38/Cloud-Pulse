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

**Flapping protection:** an alert changes state only when the last 3 readings agree. One
spike doesn't open an alert, and one dip doesn't close it. A value hovering around the
threshold therefore produces one alert instead of a stream of open/close pairs. The cost is
a delay of about 20–30 s, which is the usual trade-off in monitoring tools.

**Alert events through Kafka:** a new alert is published to a second topic,
`cloudpulse.alerts`, and a separate **notifier** service consumes it and sends the emails.
The backend writes the alert to PostgreSQL first, and a relay thread publishes it to Kafka
afterwards (the "transactional outbox" pattern), so an alert is never lost between the
database and Kafka. Demo: stop the notifier, trigger an alert, start the notifier, and the
email still arrives, because Kafka kept the event and the notifier's consumer group
remembers where it stopped.

## 5b. Monitoring several servers
Admins add a server in the website (name + Node Exporter address). The backend saves it and
rewrites a small JSON "targets file" that Prometheus watches, so Prometheus starts scraping the
new machine within seconds, with no restart and no code change. Every target carries a `host`
label, and the collector's PromQL queries group `by (host)`, so one query returns a value for
every server. Each value becomes a Kafka event keyed by host, and the dashboard gets a tab per
server. Thresholds are shared by all servers.

## 5c. Website checks
Every user adds their own URLs (they see and get emails only for their own; admins see all;
public addresses only); the collector requests each one every 30 seconds and publishes the result
(up/down, HTTP code, response time, error) to a third Kafka topic, `cloudpulse.checks`. The
backend stores the results, shows uptime and response-time charts, and opens a "website down"
alert after 3 failed checks in a row, which reaches users' inboxes through the same alert
topic and notifier. One producer, several topics, several consumer groups: the same
event-driven pattern applied to a second kind of monitoring.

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

**Email alerts:** users opt in from Settings. The notifier service writes one row per
subscriber into a `notifications` table and sends the emails over SMTP: real Gmail with an App
Password, or the local Mailpit inbox in the demo. Failed sends retry with back-off, and a
15-minute cooldown per metric stops a flapping value from flooding inboxes.

## 7. DevOps practices shown
Docker images for each service, Docker Compose with health checks, configuration through
environment variables, automated tests, GitHub Actions CI with an end-to-end smoke test,
and optional Kubernetes manifests plus an AWS deployment outline.

## 8. Honest limitations
Docker's VM as the built-in host on Windows/macOS, extra servers need Node Exporter (no Windows), single-broker Kafka, basic accounts (no password reset or 2FA), email as
the only notification channel, no data retention, a narrow network metric in the Compose demo, and possible
alert flapping. It is a demonstration, not production monitoring.

## 9. What I would do next
Slack/webhook notifications as another consumer group, multi-host support,
data retention, and live updates via Server-Sent Events.

## Likely questions
- *Why not let the dashboard query Prometheus directly?* That works for graphs (Grafana does
  it). The project's goal is to practise an event pipeline with persistence and custom alert
  logic; Kafka adds buffering, replay and fan-out.
- *Why is the consumer inside the API process?* Fewer moving parts for a student project. In
  production you would split it so the API and consumer scale independently.
- *What happens if Kafka goes down?* The collector logs delivery failures and keeps trying,
  and the API still serves stored data. Status becomes `unknown` once data is older than 60 s.
- *Why not send the email straight from the backend?* Then the backend must know about every
  way of notifying people, and a slow or broken mail server slows down metric processing. With
  an event, the backend just says "an alert opened"; any number of services (email today,
  Slack tomorrow) can react, each at its own pace.
- *Why the outbox instead of publishing to Kafka right after saving the alert?* If the backend
  crashed between the database commit and the Kafka publish, the alert would never be
  announced. With the outbox, the "not yet published" flag is saved in the same transaction as
  the alert, so the relay always finds it later.
- *Can an email be sent twice?* Kafka delivers at least once, so the notifier may see the same
  event again after a crash. A unique index on (user, alert) turns the repeat into a no-op.
- *How does Prometheus learn about a server added in the website?* File-based service discovery
  (`file_sd_configs`): the backend writes the list of servers to a JSON file on a volume shared
  with Prometheus, which re-reads it every 10 seconds.
- *How is a website check different from Prometheus metrics?* Prometheus pulls numbers from
  exporters; a website check is a synthetic request from outside, like a user visiting the page.
  It catches problems the server's own metrics can't show (DNS, TLS certificate, a crashed web app).
