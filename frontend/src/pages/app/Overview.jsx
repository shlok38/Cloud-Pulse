import { useState } from "react";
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

export default function Overview() {
  const { user } = useAuth();
  const [selected, setSelected] = useState("cpu_percent");
  const [status, loadStatus] = useLoader(() => api.status(), []);
  const [history, loadHistory] = useLoader(() => api.history(selected, HISTORY_MINUTES), [selected]);
  const [alerts, loadAlerts] = useLoader(() => api.alerts("active", 5), []);
  const [thresholds, loadThresholds] = useLoader(() => api.thresholds(), []);
  usePolling([loadStatus, loadHistory, loadAlerts], 5000);
  usePolling([loadThresholds], 30000);

  const metrics = [...(status.data?.metrics || [])].sort(
    (a, b) => METRIC_ORDER.indexOf(a.metric) - METRIC_ORDER.indexOf(b.metric)
  );
  const anySimulated = metrics.some((m) => m.source === "simulated");
  const firstName = user?.full_name?.split(" ")[0];

  return (
    <div className="page-stack">
      <section className="card overall">
        <div>
          <h2>Hello{firstName ? `, ${firstName}` : ""} 👋</h2>
          <p className="muted small">
            {status.data?.hosts?.length ? `Monitoring ${status.data.hosts.join(", ")}` : "Waiting for first metrics"}
            {status.data?.generated_at ? ` · updated ${formatTime(status.data.generated_at)}` : ""}
            {" · refreshes every 5 s"}
          </p>
        </div>
        <div className="overall-status">
          <span className="muted small">Overall health</span>
          <StatusBadge level={status.data?.overall || "unknown"} large />
        </div>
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

      <div className="metric-grid">
        {metrics.map((m) => (
          <MetricCard key={`${m.host}-${m.metric}`} m={m} selected={m.metric === selected} onSelect={setSelected} />
        ))}
      </div>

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

      <p className="muted small">
        On Docker Desktop the monitored "host" is Docker's Linux VM. Network throughput is measured inside the
        Node Exporter container's network namespace (see README → Limitations).
      </p>
    </div>
  );
}
