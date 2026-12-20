import { useState } from "react";
import { api } from "../../api.js";
import { formatDateTime, formatValue, METRIC_LABELS, METRIC_ORDER } from "../../format.js";
import { useLoader, usePolling } from "../../hooks.js";

// Network thresholds are typed in KB/s and stored in bytes per second (1 KB = 1000 bytes).
const NETWORK = "network_bytes_per_sec";
const toStored = (metric, v) => (metric === NETWORK ? Number(v) * 1000 : Number(v));
const toInput = (metric, v) => (metric === NETWORK ? v / 1000 : v);
const unitOf = (metric) => (metric === NETWORK ? "bytes_per_second" : "percent");
const inputUnit = (metric) => (metric === NETWORK ? "KB/s" : "%");

const EMPTY = { name: "", metric: "memory_percent", host: "", operator: "above", threshold: "80", duration_minutes: "2",
  enabled: true };

function describe(rule) {
  const where = rule.host || "any server";
  const held = rule.duration_minutes ? `for ${rule.duration_minutes} min` : "(right away)";
  return `${METRIC_LABELS[rule.metric] || rule.metric} on ${where} ${rule.operator} ` +
    `${formatValue(rule.threshold, unitOf(rule.metric))} ${held}`;
}

export default function Rules() {
  const [rules, loadRules] = useLoader(() => api.rules(), []);
  const [hosts, loadHosts] = useLoader(() => api.hosts(), []);
  usePolling([loadRules], 10000);
  usePolling([loadHosts], 60000);
  const [form, setForm] = useState(EMPTY);
  const [editing, setEditing] = useState(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState(null);

  const rows = rules.data?.rules || [];
  const hostNames = (hosts.data?.hosts || []).map((h) => h.name);
  const limit = rules.data?.limit;
  const set = (key) => (e) => setForm((f) => ({ ...f, [key]: e.target.type === "checkbox" ? e.target.checked : e.target.value }));

  function startEdit(rule) {
    setEditing(rule.id);
    setMessage(null);
    setForm({ name: rule.name, metric: rule.metric, host: rule.host || "", operator: rule.operator,
      threshold: String(toInput(rule.metric, rule.threshold)), duration_minutes: String(rule.duration_minutes),
      enabled: rule.enabled });
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  function cancelEdit() {
    setEditing(null);
    setForm(EMPTY);
  }

  async function save(e) {
    e.preventDefault();
    setMessage(null);
    if (form.threshold === "" || Number.isNaN(Number(form.threshold))) {
      setMessage({ ok: false, text: "Enter a number for the threshold." });
      return;
    }
    const body = { name: form.name, metric: form.metric, host: form.host || null, operator: form.operator,
      threshold: toStored(form.metric, form.threshold), duration_minutes: Number(form.duration_minutes),
      enabled: form.enabled };
    setBusy(true);
    try {
      if (editing) {
        await api.updateRule(editing, body);
        setMessage({ ok: true, text: `Saved "${body.name}". It is checked again from now on.` });
      } else {
        await api.addRule(body);
        setMessage({ ok: true, text: `Added "${body.name}". You'll get an email when it fires.` });
      }
      setEditing(null);
      setForm(EMPTY);
      await loadRules();
    } catch (err) {
      setMessage({ ok: false, text: err.message });
    } finally {
      setBusy(false);
    }
  }

  async function toggle(rule) {
    try {
      await api.updateRule(rule.id, { name: rule.name, metric: rule.metric, host: rule.host, operator: rule.operator,
        threshold: rule.threshold, duration_minutes: rule.duration_minutes, enabled: !rule.enabled });
      await loadRules();
    } catch (err) {
      setMessage({ ok: false, text: err.message });
    }
  }

  async function remove(rule) {
    if (!window.confirm(`Delete the rule "${rule.name}"?`)) return;
    try {
      await api.deleteRule(rule.id);
      if (editing === rule.id) cancelEdit();
      await loadRules();
    } catch (err) {
      setMessage({ ok: false, text: err.message });
    }
  }

  return (
    <div className="page-stack">
      <section className="card">
        <h2>{editing ? "Edit rule" : "New alert rule"}</h2>
        <p className="muted small">
          Your own rules, separate from the admin's global thresholds. Example: email me if memory on docker-host is
          above 60 % for 2 minutes. Every metric event from Kafka is checked against your rules; you get one email when
          a rule starts firing, and another only after the value has gone back to normal.
        </p>
        <form className="rule-form" onSubmit={save}>
          <label className="field">
            <span>Rule name</span>
            <input value={form.name} onChange={set("name")} placeholder="High memory" maxLength={60} required />
          </label>
          <label className="field">
            <span>Metric</span>
            <select value={form.metric} onChange={set("metric")}>
              {METRIC_ORDER.map((m) => <option key={m} value={m}>{METRIC_LABELS[m]}</option>)}
            </select>
          </label>
          <label className="field">
            <span>Server</span>
            <select value={form.host} onChange={set("host")}>
              <option value="">Any server</option>
              {hostNames.map((h) => <option key={h} value={h}>{h}</option>)}
            </select>
          </label>
          <label className="field">
            <span>Condition</span>
            <select value={form.operator} onChange={set("operator")}>
              <option value="above">is above</option>
              <option value="below">is below</option>
            </select>
          </label>
          <label className="field">
            <span>Threshold ({inputUnit(form.metric)})</span>
            <input type="number" step="any" min="0" max={form.metric === NETWORK ? undefined : 100}
                   value={form.threshold} onChange={set("threshold")} required />
          </label>
          <label className="field">
            <span>For at least (minutes)</span>
            <input type="number" min="0" max="60" step="1" value={form.duration_minutes} onChange={set("duration_minutes")}
                   required />
          </label>
          <label className="switch-row rule-enabled">
            <input type="checkbox" className="switch" checked={form.enabled} onChange={set("enabled")} />
            <span><strong>Enabled</strong></span>
          </label>
          <div className="row-actions start rule-actions">
            <button type="submit" className="btn btn-primary" disabled={busy}>
              {busy ? "Saving…" : editing ? "Save changes" : "Add rule"}
            </button>
            {editing && <button type="button" className="btn btn-ghost" onClick={cancelEdit}>Cancel</button>}
          </div>
        </form>
        {message && <p className={`alert ${message.ok ? "alert-success" : "alert-error"}`}>{message.text}</p>}
      </section>

      <section className="card">
        <div className="section-head">
          <h2>My rules</h2>
          {limit && <span className="muted small">{rows.length} of {limit}</span>}
        </div>
        {rules.error && <p className="alert alert-error">Could not load rules: {rules.error}</p>}
        <div className="table-wrap">
          <table>
            <thead>
              <tr><th>Rule</th><th>Status</th><th>Last email</th><th aria-label="Actions" /></tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.id} className={r.enabled ? "" : "row-muted"}>
                  <td>
                    <strong>{r.name}</strong>
                    <div className="muted small">{describe(r)}</div>
                  </td>
                  <td>
                    {!r.enabled ? <span className="badge badge-unknown">Off</span>
                      : r.firing.length ? (
                        <>
                          <span className="badge badge-critical"><span aria-hidden="true" className="badge-icon">!</span>Firing</span>
                          {r.firing.map((f) => (
                            <div key={f.host} className="small">
                              {f.host}: {formatValue(f.value, unitOf(r.metric))} since {formatDateTime(f.since)}
                            </div>
                          ))}
                        </>
                      ) : <span className="badge badge-ok"><span aria-hidden="true" className="badge-icon">✓</span>Normal</span>}
                  </td>
                  <td className="muted small">{r.last_notified_at ? formatDateTime(r.last_notified_at) : "never"}</td>
                  <td className="nowrap">
                    <button type="button" className="btn btn-ghost btn-sm" onClick={() => startEdit(r)}>Edit</button>
                    <button type="button" className="btn btn-ghost btn-sm" onClick={() => toggle(r)}>
                      {r.enabled ? "Turn off" : "Turn on"}
                    </button>
                    <button type="button" className="btn btn-ghost btn-sm" onClick={() => remove(r)}>Delete</button>
                  </td>
                </tr>
              ))}
              {rules.data && rows.length === 0 && (
                <tr><td colSpan={4} className="muted">No rules yet. Add your first one above.</td></tr>
              )}
            </tbody>
          </table>
        </div>
        <p className="muted small">
          Rule emails go to your account's email address, even if general alert emails are off in Settings.
          {rules.data ? ` At most one email per rule and server every ${rules.data.cooldown_minutes} minutes.` : ""}
        </p>
      </section>
    </div>
  );
}
