import StatusBadge from "./StatusBadge.jsx";
import { METRIC_LABELS, formatDateTime, formatValue } from "../format.js";

// onFilter is optional: without it the filter buttons are hidden.
export default function AlertsTable({ title = "Alerts", alerts, error, loading, filter, onFilter, action }) {
  return (
    <section className="card">
      <div className="section-head">
        <h2>{title}</h2>
        {onFilter && (
          <div className="segmented" role="group" aria-label="Alert filter">
            {["active", "resolved", "all"].map((f) => (
              <button
                key={f}
                type="button"
                className={filter === f ? "active" : ""}
                aria-pressed={filter === f}
                onClick={() => onFilter(f)}
              >
                {f}
              </button>
            ))}
          </div>
        )}
        {action}
      </div>
      {error && <p className="error">Could not load alerts: {error}</p>}
      {!error && loading && alerts.length === 0 && <p className="muted">Loading alerts…</p>}
      {!error && !loading && alerts.length === 0 && (
        <div className="empty-state">
          <span aria-hidden="true">✓</span>
          <p>No {filter === "all" ? "" : filter + " "}alerts right now.</p>
        </div>
      )}
      {alerts.length > 0 && (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Severity</th>
                <th>Metric</th>
                <th>Host</th>
                <th>Trigger value</th>
                <th>Threshold</th>
                <th>Latest value</th>
                <th>Triggered</th>
                <th>Status</th>
              </tr>
            </thead>
            <tbody>
              {alerts.map((a) => (
                <tr key={a.id}>
                  <td><StatusBadge level={a.severity} /></td>
                  <td>{METRIC_LABELS[a.metric] || a.metric}</td>
                  <td>{a.host}</td>
                  <td>{formatValue(a.trigger_value, a.unit)}</td>
                  <td>{a.metric === "website_down" ? "—" : formatValue(a.threshold, a.unit)}</td>
                  <td>{formatValue(a.last_value, a.unit)}</td>
                  <td>{formatDateTime(a.triggered_at)}</td>
                  <td>
                    {a.status === "active" ? (
                      <strong>Active</strong>
                    ) : (
                      <span className="muted">Resolved {formatDateTime(a.resolved_at)}</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
