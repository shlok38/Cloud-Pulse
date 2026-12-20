import StatusBadge from "./StatusBadge.jsx";
import { METRIC_LABELS, formatTime, formatValue } from "../format.js";

export default function MetricCard({ m, selected, onSelect }) {
  return (
    <button
      type="button"
      className={`card metric-card${selected ? " selected" : ""}`}
      onClick={() => onSelect(m.metric)}
      aria-pressed={selected}
      title="Show history for this metric"
    >
      <div className="metric-head">
        <span className="metric-name">{METRIC_LABELS[m.metric] || m.metric}</span>
        <StatusBadge level={m.level} />
      </div>
      <div className="metric-value">{formatValue(m.value, m.unit)}</div>
      <div className="metric-sub">Current value</div>
      <div className="metric-meta">
        <span>
          Thresholds: warn {formatValue(m.warning, m.unit)} · crit {formatValue(m.critical, m.unit)}
        </span>
        <span>
          {m.collected_at ? `Collected ${formatTime(m.collected_at)}` : "No data yet"}
          {m.stale && m.collected_at ? " (stale)" : ""}
        </span>
        {m.source && (
          <span className={m.source === "simulated" ? "source source-simulated" : "source"}>
            Source: {m.source === "simulated" ? "SIMULATED demo data"
              : m.source === "agent" ? "CloudPulse agent" : "Prometheus / Node Exporter"}
          </span>
        )}
      </div>
    </button>
  );
}
