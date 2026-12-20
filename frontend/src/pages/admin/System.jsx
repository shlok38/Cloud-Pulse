import { api } from "../../api.js";
import { formatDateTime } from "../../format.js";
import { useLoader, usePolling } from "../../hooks.js";

function Row({ label, children }) {
  return (
    <div className="kv-row">
      <span className="muted">{label}</span>
      <span>{children ?? "—"}</span>
    </div>
  );
}

function UpDown({ ok, yes = "Up", no = "Down" }) {
  return <span className={`pill ${ok ? "pill-ok" : "pill-bad"}`}>{ok ? yes : no}</span>;
}

export default function System() {
  const [sys, loadSys] = useLoader(() => api.system(), []);
  usePolling([loadSys], 5000);
  const d = sys.data;
  const k = d?.kafka_consumer || {};
  const s = d?.stats || {};

  return (
    <div className="page-stack">
      {sys.error && <p className="alert alert-error">Could not load system status: {sys.error}</p>}
      {!d && !sys.error && <p className="muted">Loading…</p>}
      {d && (
        <div className="grid-2">
          <section className="card">
            <h2>Kafka consumer</h2>
            <Row label="Running"><UpDown ok={k.running} yes="Running" no="Stopped" /></Row>
            <Row label="Connected"><UpDown ok={k.connected} yes="Connected" no="Not connected" /></Row>
            <Row label="Topic"><code>{d.kafka_topic}</code></Row>
            <Row label="Consumer group"><code>{d.kafka_consumer_group}</code></Row>
            <Row label="Events consumed (since restart)">{k.messages_consumed}</Row>
            <Row label="Events stored">{k.messages_stored}</Row>
            <Row label="Invalid events skipped">{k.messages_invalid}</Row>
            <Row label="Last event">{formatDateTime(k.last_message_at)}</Row>
            <Row label="Last error">{k.last_error ? <span className="error">{k.last_error}</span> : "None"}</Row>
          </section>

          <section className="card">
            <h2>Database</h2>
            <Row label="PostgreSQL"><UpDown ok={d.database === "up"} /></Row>
            <Row label="Database size">{s.database_size}</Row>
            <Row label="Stored metric rows">{s.metrics?.toLocaleString()}</Row>
            <Row label="First metric">{formatDateTime(s.first_metric_at)}</Row>
            <Row label="Latest metric">{formatDateTime(s.last_metric_at)}</Row>
            <Row label="Alerts (active / total)">{s.alerts_active} / {s.alerts_total}</Row>
            <Row label="Users (admins)">{s.users_total} ({s.admins})</Row>
          </section>

          <section className="card">
            <h2>Email alerts</h2>
            <Row label="Email sending"><UpDown ok={d.email?.enabled} yes="Configured" no="Not configured" /></Row>
            <Row label="Mail server">{d.email?.smtp_host ? `${d.email.smtp_host}:${d.email.smtp_port}` : null}</Row>
            <Row label="Sender">{d.email?.from}</Row>
            <Row label="Sender worker"><UpDown ok={d.email?.worker?.running} yes="Running" no="Stopped" /></Row>
            <Row label="Users with email alerts on">{d.email?.queue?.subscribers}</Row>
            <Row label="Emails sent / waiting / failed">
              {d.email?.queue ? `${d.email.queue.sent} / ${d.email.queue.pending} / ${d.email.queue.failed}` : null}
            </Row>
            <Row label="Cooldown per metric">{d.email?.cooldown_minutes} minutes</Row>
            <Row label="Last error">
              {d.email?.queue?.last_error ? <span className="error">{d.email.queue.last_error}</span> : "None"}
            </Row>
          </section>

          <section className="card">
            <h2>Access settings</h2>
            <Row label="Public sign-up"><UpDown ok={d.signup_enabled} yes="Enabled" no="Disabled" /></Row>
            <Row label="Sign in with Google"><UpDown ok={d.google_enabled} yes="Enabled" no="Not configured" /></Row>
            <Row label="Session length">{d.session_minutes} minutes</Row>
            <p className="muted small">Change these with ALLOW_SIGNUP, GOOGLE_CLIENT_ID/SECRET, SMTP_* and
              JWT_EXPIRE_MINUTES in .env, then restart the backend.</p>
          </section>
        </div>
      )}
    </div>
  );
}
