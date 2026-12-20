import { useEffect, useState } from "react";
import { api } from "../../api.js";
import { useAuth } from "../../auth/AuthContext.jsx";
import { formatDateTime } from "../../format.js";
import { useLoader, usePolling } from "../../hooks.js";

const STATUS_PILL = { sent: "pill-ok", pending: "pill-neutral", sending: "pill-neutral", failed: "pill-bad" };

function ProfileCard({ user, setUser, methods }) {
  const [name, setName] = useState(user?.full_name || "");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState(null);
  const dirty = name.trim() && name.trim() !== user?.full_name;

  async function save(e) {
    e.preventDefault();
    setBusy(true);
    setMessage(null);
    try {
      const updated = await api.updateProfile(name);
      setUser(updated);
      setName(updated.full_name);
      setMessage({ ok: true, text: "Name saved." });
    } catch (err) {
      setMessage({ ok: false, text: err.message });
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="card">
      <h2>Profile</h2>
      <form className="inline-form" onSubmit={save}>
        <label className="field">
          <span>Full name</span>
          <input value={name} onChange={(e) => setName(e.target.value)} maxLength={100} required />
        </label>
        <button type="submit" className="btn btn-primary" disabled={busy || !dirty}>{busy ? "Saving…" : "Save"}</button>
      </form>
      {message && <div className={`alert ${message.ok ? "alert-ok" : "alert-error"}`}>{message.text}</div>}
      <div className="kv-row"><span className="muted">Email</span><span>{user?.email}</span></div>
      <div className="kv-row"><span className="muted">Role</span><span className={`role-chip role-${user?.role}`}>{user?.role}</span></div>
      <div className="kv-row"><span className="muted">Sign-in methods</span><span>{methods.join(" · ") || "—"}</span></div>
    </section>
  );
}

function PasswordCard({ user, setUser }) {
  const hasPassword = user?.has_password;
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState(null);

  async function save(e) {
    e.preventDefault();
    setMessage(null);
    if (next !== confirm) {
      setMessage({ ok: false, text: "The two new passwords don't match." });
      return;
    }
    setBusy(true);
    try {
      const res = await api.changePassword(hasPassword ? current : null, next);
      setUser(res.user);
      setCurrent("");
      setNext("");
      setConfirm("");
      setMessage({ ok: true, text: "Password saved. Your other sessions have been signed out." });
    } catch (err) {
      setMessage({ ok: false, text: err.message });
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="card">
      <h2>{hasPassword ? "Change password" : "Set a password"}</h2>
      <p className="muted small">
        {hasPassword
          ? "At least 8 characters, with a letter and a number. Saving signs you out on other devices."
          : "You sign in with Google. Set a password to also sign in with your email address."}
      </p>
      <form className="form password-form" onSubmit={save}>
        {hasPassword && (
          <label className="field">
            <span>Current password</span>
            <input type="password" autoComplete="current-password" value={current}
                   onChange={(e) => setCurrent(e.target.value)} required />
          </label>
        )}
        <label className="field">
          <span>New password</span>
          <input type="password" autoComplete="new-password" value={next} onChange={(e) => setNext(e.target.value)}
                 required />
        </label>
        <label className="field">
          <span>Repeat new password</span>
          <input type="password" autoComplete="new-password" value={confirm}
                 onChange={(e) => setConfirm(e.target.value)} required />
        </label>
        <div className="row-actions start">
          <button type="submit" className="btn btn-primary" disabled={busy || !next}>
            {busy ? "Saving…" : hasPassword ? "Change password" : "Set password"}
          </button>
        </div>
      </form>
      {message && <div className={`alert ${message.ok ? "alert-ok" : "alert-error"}`}>{message.text}</div>}
    </section>
  );
}

export default function Settings() {
  const { user, refresh, setUser } = useAuth();
  const [settings, loadSettings] = useLoader(() => api.settings(), []);
  const [history, loadHistory] = useLoader(() => api.myNotifications(20), []);
  const [form, setForm] = useState({ email_alerts: false, alert_min_severity: "warning" });
  const [message, setMessage] = useState(null);
  const [busy, setBusy] = useState(false);
  usePolling([loadHistory], 5000);

  useEffect(() => {
    loadSettings();
  }, [loadSettings]);

  useEffect(() => {
    if (settings.data) {
      setForm({ email_alerts: settings.data.email_alerts, alert_min_severity: settings.data.alert_min_severity });
    }
  }, [settings.data]);

  const emailEnabled = settings.data?.email_enabled;
  const dirty = settings.data && (form.email_alerts !== settings.data.email_alerts ||
    form.alert_min_severity !== settings.data.alert_min_severity);

  async function save(e) {
    e.preventDefault();
    setBusy(true);
    setMessage(null);
    try {
      await api.updateSettings(form.email_alerts, form.alert_min_severity);
      await Promise.all([loadSettings(), refresh()]);
      setMessage({ type: "ok", text: form.email_alerts ? `Email alerts on. We'll write to ${user.email}.`
        : "Email alerts turned off." });
    } catch (err) {
      setMessage({ type: "error", text: err.message });
    } finally {
      setBusy(false);
    }
  }

  async function sendTest() {
    setMessage(null);
    try {
      const res = await api.sendTestEmail();
      setMessage({ type: "ok", text: `Test email queued for ${res.to}. It usually arrives within a few seconds.` });
      loadHistory();
    } catch (err) {
      setMessage({ type: "error", text: err.message });
    }
  }

  const methods = [user?.has_password && "Email and password", user?.google_linked && "Google"].filter(Boolean);
  const notifications = history.data?.notifications || [];

  return (
    <div className="page-stack">
      <ProfileCard user={user} setUser={setUser} methods={methods} />
      <PasswordCard user={user} setUser={setUser} />

      <section className="card">
        <h2>Email alerts</h2>
        <p className="muted">
          Get an email at <strong>{user?.email}</strong> when a metric crosses its warning or critical threshold.
          {settings.data ? ` At most one email per metric and severity every ${settings.data.cooldown_minutes} minutes.` : ""}
        </p>
        {settings.data && !emailEnabled && (
          <div className="alert alert-error">
            Email sending isn't configured on this server, so no emails will be sent. An administrator needs to set
            the SMTP settings in .env.
          </div>
        )}
        {message && <div className={`alert ${message.type === "ok" ? "alert-ok" : "alert-error"}`}>{message.text}</div>}
        {settings.error && <p className="error">Could not load settings: {settings.error}</p>}
        <form className="settings-form" onSubmit={save}>
          <label className="switch-row">
            <input type="checkbox" className="switch" checked={form.email_alerts}
                   onChange={(e) => setForm((f) => ({ ...f, email_alerts: e.target.checked }))} />
            <span>
              <strong>Send me alert emails</strong>
              <small className="muted">You can turn this off at any time.</small>
            </span>
          </label>
          <fieldset className="radio-group" disabled={!form.email_alerts}>
            <legend>Which alerts?</legend>
            <label>
              <input type="radio" name="sev" value="warning" checked={form.alert_min_severity === "warning"}
                     onChange={() => setForm((f) => ({ ...f, alert_min_severity: "warning" }))} />
              Warning and critical
            </label>
            <label>
              <input type="radio" name="sev" value="critical" checked={form.alert_min_severity === "critical"}
                     onChange={() => setForm((f) => ({ ...f, alert_min_severity: "critical" }))} />
              Critical only
            </label>
          </fieldset>
          <div className="row-actions start">
            <button type="submit" className="btn btn-primary" disabled={busy || !dirty}>
              {busy ? "Saving…" : "Save preferences"}
            </button>
            <button type="button" className="btn btn-secondary" onClick={sendTest} disabled={!emailEnabled}>
              Send test email
            </button>
          </div>
        </form>
      </section>

      <section className="card">
        <div className="section-head">
          <h2>Recent emails to you</h2>
          <button type="button" className="btn btn-ghost btn-sm" onClick={loadHistory}>Refresh</button>
        </div>
        {history.error && <p className="error">Could not load history: {history.error}</p>}
        {history.data && notifications.length === 0 && <p className="muted">No emails sent to you yet.</p>}
        {notifications.length > 0 && (
          <div className="table-wrap">
            <table>
              <thead><tr><th>Queued</th><th>Subject</th><th>Status</th><th>Details</th></tr></thead>
              <tbody>
                {notifications.map((n) => (
                  <tr key={n.id}>
                    <td>{formatDateTime(n.created_at)}</td>
                    <td className="wrap">{n.subject}</td>
                    <td><span className={`pill ${STATUS_PILL[n.status] || "pill-neutral"}`}>{n.status}</span></td>
                    <td className="wrap">
                      {n.status === "sent" ? `Delivered to mail server ${formatDateTime(n.sent_at)}`
                        : n.last_error ? <span className="error">{n.last_error}</span>
                        : n.attempts ? `Attempt ${n.attempts}` : "Waiting to send"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
