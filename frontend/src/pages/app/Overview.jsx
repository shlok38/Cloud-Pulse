import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../../api.js";
import { useAuth } from "../../auth/AuthContext.jsx";
import AlertsTable from "../../components/AlertsTable.jsx";
import HistoryChart from "../../components/HistoryChart.jsx";
import MetricCard from "../../components/MetricCard.jsx";
import StatusBadge from "../../components/StatusBadge.jsx";
import { METRIC_ORDER, formatTime } from "../../format.js";
import { useLoader, usePolling } from "../../hooks.js";

const HISTORY_MINUTES = 30;
const HOST_KEY = "cloudpulse.host";

function HostTabs({ summary, value, onChange }) {
  return (
    <div className="host-tabs" role="tablist" aria-label="Monitored server">
      {summary.map((h) => (
        <button key={h.host} type="button" role="tab" aria-selected={h.host === value}
                className={`host-tab${h.host === value ? " active" : ""}`} onClick={() => onChange(h.host)}>
          <span className={`dot dot-${h.overall}`} aria-hidden="true" />
          {h.host}
        </button>
      ))}
    </div>
  );
}

export default function Overview() {
  const { user } = useAuth();
  const [selected, setSelected] = useState("cpu_percent");
  const [host, setHostState] = useState(() => localStorage.getItem(HOST_KEY) || null);
  const setHost = (h) => {
    if (h) localStorage.setItem(HOST_KEY, h); else localStorage.removeItem(HOST_KEY);
    setHostState(h);
  };
  const [status, loadStatus] = useLoader(async () => {
    try {
      return await api.status(host || undefined);
    } catch (err) {
      if (err.status === 404 && host) setHost(null); // the saved server was removed
      throw err;
    }
  }, [host]);
  const allHosts = status.data?.all_hosts || [];
  // Until a server is chosen (or if it disappeared), show the first one.
  const current = host && allHosts.includes(host) ? host : allHosts[0] || null;
  useEffect(() => {
    if (current && current !== host) setHost(current);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [current]);
  const [history, loadHistory] = useLoader(() => api.history(selected, HISTORY_MINUTES, current || undefined),
    [selected, current]);
  const [alerts, loadAlerts] = useLoader(() => api.alerts("active", 5, current || undefined), [current]);
  const [thresholds, loadThresholds] = useLoader(() => api.thresholds(), []);
  const [sites, loadSites] = useLoader(() => api.websites(), []);
  usePolling([loadSites], 15000);
  const siteSummary = sites.data?.summary;
  const siteCount = sites.data?.websites?.length || 0;
  usePolling([loadStatus, loadHistory, loadAlerts], 5000);
  usePolling([loadThresholds], 30000);

  const metrics = [...(status.data?.metrics || [])].filter((m) => !current || m.host === current).sort(
    (a, b) => METRIC_ORDER.indexOf(a.metric) - METRIC_ORDER.indexOf(b.metric)
  );
  const anySimulated = metrics.some((m) => m.source === "simulated");
  const firstName = user?.full_name?.split(" ")[0];
  // Regular users only see servers they added; a new account has none yet.
  const noServers = user?.role !== "admin" && status.data && allHosts.length === 0;

  if (noServers) {
    return (
      <div className="page-stack">
        <section className="card overall">
          <div>
            <h2>Welcome{firstName ? `, ${firstName}` : ""} 👋</h2>
            <p className="muted small">Your dashboard is empty because you haven't added anything to monitor yet.</p>
          </div>
        </section>
        <section className="card onboarding">
          <h3>Add your first server</h3>
          <p className="muted">
            Give it a name, then run our small agent on that machine (Windows, Linux or macOS). Its CPU, memory,
            disk and network appear here within about 20 seconds, and you get alerts when they cross a threshold.
          </p>
          <Link to="/app/servers" className="btn btn-primary">+ Add a server</Link>
        </section>
        <section className="card onboarding">
          <h3>{siteCount > 0 ? `Websites: ${siteCount} monitored` : "Or check a website"}</h3>
          <p className="muted">
            {siteCount > 0
              ? `${siteSummary?.up ?? 0} up, ${siteSummary?.down ?? 0} down.`
              : "Add a URL and CloudPulse checks it every 30 seconds and emails you if it goes down."}
          </p>
          <Link to="/app/websites" className="btn btn-secondary">{siteCount > 0 ? "View websites" : "+ Add a website"}</Link>
        </section>
      </div>
    );
  }

  return (
    <div className="page-stack">
      <section className="card overall">
        <div>
          <h2>Hello{firstName ? `, ${firstName}` : ""} 👋</h2>
          <p className="muted small">
            {current ? `Monitoring ${current}` : "Waiting for first metrics"}
            {allHosts.length > 1 ? ` · ${allHosts.length} servers` : ""}
            {status.data?.generated_at ? ` · updated ${formatTime(status.data.generated_at)}` : ""}
            {" · refreshes every 5 s"}
          </p>
        </div>
        <div className="overall-status">
          <span className="muted small">Health of {current || "server"}</span>
          <StatusBadge level={status.data?.overall || "unknown"} large />
        </div>
        {allHosts.length > 1 && (
          <HostTabs summary={status.data.host_summary || []} value={current} onChange={setHost} />
        )}
      </section>

      {user && !user.email_alerts && (
        <div className="banner banner-info" role="note">
          <span>✉ Want alerts in your inbox? Turn on email alerts for <strong>{user.email}</strong>.</span>
          <Link to="/app/settings" className="btn btn-primary btn-sm">Set up email alerts</Link>
        </div>
      )}

      {anySimulated && (
        <div className="banner banner-sim" role="note">
          ⚠ Some values are <strong>SIMULATED demo data</strong> (COLLECTOR_MODE=simulated), not real measurements.
        </div>
      )}

      {status.error && <p className="alert alert-error">Could not load current status: {status.error}</p>}
      {!status.error && status.loading && <p className="muted">Loading current metrics…</p>}
      {!status.error && !status.loading && metrics.length === 0 && (
        <p className="card muted">
          {status.data?.message || "No metrics yet."} The collector publishes every ~10 seconds; the first values
          usually appear within a minute of starting the stack.
        </p>
      )}

      {current && metrics.length > 0 && metrics.every((m) => m.value === null) && (
        <p className="alert alert-warning">
          No data from <strong>{current}</strong> yet. A newly added server needs about 20 seconds. If it stays
          empty, check that its agent is running (see <Link to="/app/servers">My servers</Link>)
          {user?.role === "admin" ? <> or that its Node Exporter is reachable (<Link to="/admin/hosts">Admin → Servers</Link>)</> : ""}.
        </p>
      )}

      <div className="metric-grid">
        {metrics.map((m) => (
          <MetricCard key={`${m.host}-${m.metric}`} m={m} selected={m.metric === selected} onSelect={setSelected} />
        ))}
      </div>

      {siteCount > 0 && siteSummary && (
        <section className="card section-head">
          <div className="site-summary">
            <strong>Websites</strong>
            <span className="badge badge-ok"><span aria-hidden="true" className="badge-icon">✓</span>{siteSummary.up} up</span>
            {siteSummary.down > 0 && (
              <span className="badge badge-critical"><span aria-hidden="true" className="badge-icon">✕</span>{siteSummary.down} down</span>
            )}
            {siteSummary.failing > 0 && (
              <span className="badge badge-warning"><span aria-hidden="true" className="badge-icon">!</span>{siteSummary.failing} failing</span>
            )}
            {siteSummary.unknown > 0 && <span className="muted small">{siteSummary.unknown} waiting for first check</span>}
          </div>
          <Link to="/app/websites" className="link-button">View websites →</Link>
        </section>
      )}

      <HistoryChart
        metric={selected}
        history={history.data}
        thresholds={thresholds.data?.thresholds || []}
        loading={history.loading}
        error={history.error}
        minutes={HISTORY_MINUTES}
      />

      <AlertsTable
        title="Active alerts"
        alerts={alerts.data?.alerts || []}
        error={alerts.error}
        loading={alerts.loading}
        filter="active"
        action={<Link to="/app/alerts" className="link-button">View all alerts →</Link>}
      />

      {user?.role === "admin" && (
        <p className="muted small">
          On Docker Desktop the monitored "host" is Docker's Linux VM. Network throughput is measured inside the
          Node Exporter container's network namespace (see README → Limitations).
        </p>
      )}
    </div>
  );
}
