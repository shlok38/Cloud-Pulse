import { useState } from "react";
import { CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { api } from "../../api.js";
import { useAuth } from "../../auth/AuthContext.jsx";
import { formatDateTime, formatTime } from "../../format.js";
import { useLoader, usePolling } from "../../hooks.js";

const STATE_INFO = {
  up: { label: "Up", icon: "✓", cls: "badge-ok" },
  failing: { label: "Failing", icon: "!", cls: "badge-warning" },
  down: { label: "Down", icon: "✕", cls: "badge-critical" },
  unknown: { label: "Checking…", icon: "?", cls: "badge-unknown" },
};
const HISTORY_MINUTES = 60;

function StateBadge({ state }) {
  const info = STATE_INFO[state] || STATE_INFO.unknown;
  return (
    <span className={`badge ${info.cls}`}>
      <span aria-hidden="true" className="badge-icon">{info.icon}</span>
      {info.label}
    </span>
  );
}

function ms(v) {
  return v === null || v === undefined ? "—" : `${Math.round(v)} ms`;
}

function ChartTooltip({ active, payload }) {
  if (!active || !payload || !payload.length) return null;
  const p = payload[0].payload;
  return (
    <div className="chart-tooltip">
      <div className="tooltip-value">{p.up ? ms(p.ms) : `DOWN: ${p.error || "no response"}`}</div>
      <div className="tooltip-time">{new Date(p.t).toLocaleString()}</div>
    </div>
  );
}

function WebsiteDetail({ site }) {
  const [history] = useLoaderWithPolling(() => api.websiteHistory(site.name, HISTORY_MINUTES), [site.name]);
  const points = (history.data?.points || []).map((p) => ({
    t: new Date(p.checked_at).getTime(), ms: p.up ? p.response_ms : null, up: p.up, error: p.error,
  }));
  return (
    <section className="card">
      <div className="section-head">
        <h2>{site.name}: last {HISTORY_MINUTES} minutes</h2>
        <a href={site.url} target="_blank" rel="noreferrer noopener" className="link-button">Open site ↗</a>
      </div>
      {history.error && <p className="alert alert-error">Could not load history: {history.error}</p>}
      {!history.error && points.length === 0 && <p className="muted">No checks yet. The first result arrives within 30 seconds.</p>}
      {points.length > 0 && (
        <>
          <p className="muted small">Each bar is one check (green = up, red = down). Hover for details.</p>
          <div className="uptime-bar" role="img" aria-label="Recent check results">
            {points.map((p) => (
              <span key={p.t} className={p.up ? "up" : "down"}
                    title={`${new Date(p.t).toLocaleTimeString()}: ${p.up ? ms(p.ms) : `DOWN (${p.error || "no response"})`}`} />
            ))}
          </div>
          <h3 className="small muted">Response time (ms)</h3>
          <div style={{ width: "100%", height: 220 }}>
            <ResponsiveContainer>
              <LineChart data={points} margin={{ top: 8, right: 16, bottom: 0, left: 0 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="var(--border)" />
                <XAxis dataKey="t" type="number" domain={["dataMin", "dataMax"]} scale="time"
                       tickFormatter={(t) => new Date(t).toLocaleTimeString()} stroke="var(--text-secondary)" fontSize={12} />
                <YAxis stroke="var(--text-secondary)" fontSize={12} width={48} />
                <Tooltip content={<ChartTooltip />} />
                <Line type="monotone" dataKey="ms" stroke="var(--brand)" strokeWidth={2} dot={false} connectNulls={false}
                      isAnimationActive={false} />
              </LineChart>
            </ResponsiveContainer>
          </div>
          <p className="muted small">Gaps in the line are failed checks. Response time includes DNS, connection and TLS.</p>
        </>
      )}
    </section>
  );
}

function useLoaderWithPolling(loader, deps) {
  const result = useLoader(loader, deps);
  usePolling([result[1]], 15000);
  return result;
}

export default function Websites() {
  const { user } = useAuth();
  const isAdmin = user?.role === "admin";
  const [sites, loadSites] = useLoader(() => api.websites(), []);
  usePolling([loadSites], 10000);
  const [selected, setSelected] = useState(null);
  const [name, setName] = useState("");
  const [url, setUrl] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState(null);

  const rows = sites.data?.websites || [];
  const summary = sites.data?.summary;
  const limit = sites.data?.limit;
  const mineCount = rows.filter((w) => w.mine).length;
  const atLimit = limit !== null && limit !== undefined && mineCount >= limit;
  const canRemove = (w) => isAdmin || w.mine;
  const current = rows.find((w) => w.name === selected) || null;

  async function add(e) {
    e.preventDefault();
    setBusy(true);
    setMessage(null);
    try {
      const w = await api.addWebsite(name, url);
      setMessage({ ok: true, text: `Added ${w.name}. The first check runs within 30 seconds.` });
      setName("");
      setUrl("");
      setSelected(w.name);
      await loadSites();
    } catch (err) {
      setMessage({ ok: false, text: err.message });
    } finally {
      setBusy(false);
    }
  }

  async function remove(w) {
    if (!window.confirm(`Stop checking ${w.name} (${w.url})? Its check history is kept.`)) return;
    try {
      await api.removeWebsite(w.name);
      if (selected === w.name) setSelected(null);
      setMessage({ ok: true, text: `Removed ${w.name}.` });
      await loadSites();
    } catch (err) {
      setMessage({ ok: false, text: err.message });
    }
  }

  return (
    <div className="page-stack">
      <section className="card">
        <div className="section-head">
          <h2>Website checks</h2>
          {summary && rows.length > 0 && (
            <span className="muted small">
              {summary.up} up · {summary.down} down{summary.failing ? ` · ${summary.failing} failing` : ""}
              {summary.unknown ? ` · ${summary.unknown} waiting` : ""}
            </span>
          )}
        </div>
        <p className="muted small">
          Every 30 seconds CloudPulse requests each URL. A site is <strong>up</strong> when it answers with an HTTP status
          below 400. After 3 failed checks in a row it is <strong>down</strong>, an alert opens and you get an email
          (if alert emails are on in Settings). Results travel through the Kafka topic <code>cloudpulse.checks</code>.
        </p>
        <p className="muted small">
          {isAdmin
            ? "You are an admin, so you see every user's websites."
            : <>You see only the websites you added{limit ? <> ({mineCount} of {limit} used)</> : null}. Only public
              addresses can be checked, so not localhost or private IPs.</>}
        </p>

        {!atLimit && (
          <form className="host-form" onSubmit={add}>
            <label className="field">
              <span>Name</span>
              <input value={name} onChange={(e) => setName(e.target.value)} placeholder="my-blog" maxLength={32} required />
            </label>
            <label className="field">
              <span>URL</span>
              <input value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://example.com" required />
            </label>
            <button type="submit" className="btn btn-primary" disabled={busy}>{busy ? "Adding…" : "Add website"}</button>
          </form>
        )}
        {atLimit && (
          <p className="alert alert-warning">You have reached the limit of {limit} websites. Remove one to add another.</p>
        )}
        {message && <p className={`alert ${message.ok ? "alert-success" : "alert-error"}`}>{message.text}</p>}
        {sites.data && !sites.data.enabled && (
          <p className="alert alert-error">Website checks are turned off: WEBSITES_FILE is not set for the backend.</p>
        )}
        {sites.error && <p className="alert alert-error">Could not load websites: {sites.error}</p>}

        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Website</th>{isAdmin && <th>Owner</th>}<th>Status</th><th>HTTP</th><th>Response</th>
                <th>Uptime 24 h</th><th>Last check</th><th aria-label="Actions" />
              </tr>
            </thead>
            <tbody>
              {rows.map((w) => (
                <tr key={w.name} className={`clickable${w.name === selected ? " selected-row" : ""}`}
                    onClick={() => setSelected(w.name)} title="Show history">
                  <td>
                    <strong>{w.name}</strong>
                    <div className="muted small url-cell">{w.url}</div>
                  </td>
                  {isAdmin && <td className="small">{w.mine ? "you" : w.created_by || "—"}</td>}
                  <td>
                    <StateBadge state={w.state} />
                    {w.last_error && !w.last_up && <div className="error small">{w.last_error}</div>}
                  </td>
                  <td>{w.last_status_code ?? "—"}</td>
                  <td>{ms(w.last_response_ms)}<div className="muted small">avg 1 h: {ms(w.avg_response_ms_1h)}</div></td>
                  <td>{w.uptime_24h === null || w.uptime_24h === undefined ? "—" : `${w.uptime_24h.toFixed(2)} %`}
                    <div className="muted small">{w.checks_24h} checks</div></td>
                  <td className="muted small">{w.last_checked_at ? formatTime(w.last_checked_at) : "not yet"}</td>
                  <td>
                    {canRemove(w) && (
                      <button type="button" className="btn btn-ghost btn-sm"
                              onClick={(e) => { e.stopPropagation(); remove(w); }}>Remove</button>
                    )}
                  </td>
                </tr>
              ))}
              {sites.data && rows.length === 0 && (
                <tr>
                  <td colSpan={isAdmin ? 8 : 7} className="muted">
                    No websites yet. Add your first one above, e.g. https://example.com.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
        {rows.length > 0 && !current && <p className="muted small">Click a website to see its history.</p>}
        {current && <p className="muted small">Added {formatDateTime(current.created_at)} by {current.created_by}.</p>}
      </section>

      {current && <WebsiteDetail site={current} />}
    </div>
  );
}
