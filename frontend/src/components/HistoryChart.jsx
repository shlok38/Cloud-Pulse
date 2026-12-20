import { useState } from "react";
import {
  CartesianGrid,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { METRIC_LABELS, formatTime, formatValue, unitLabel } from "../format.js";

function ChartTooltip({ active, payload, unit }) {
  if (!active || !payload || !payload.length) return null;
  const p = payload[0].payload;
  return (
    <div className="chart-tooltip">
      <div className="tooltip-value">{formatValue(p.value, unit)}</div>
      <div className="tooltip-time">{new Date(p.t).toLocaleString()}</div>
    </div>
  );
}

export default function HistoryChart({ metric, history, thresholds, loading, error, minutes }) {
  const [showTable, setShowTable] = useState(false);
  const unit = history?.unit;
  const points = (history?.points || []).map((p) => ({
    t: new Date(p.collected_at).getTime(),
    value: p.value,
  }));
  const th = thresholds.find((t) => t.metric === metric);
  const isPercent = unit === "percent";

  return (
    <section className="card">
      <div className="section-head">
        <h2>
          History: {METRIC_LABELS[metric]}{" "}
          <span className="muted">(last {minutes} min, {unitLabel(unit)})</span>
        </h2>
        <button type="button" className="link-button" onClick={() => setShowTable((s) => !s)}>
          {showTable ? "Show chart" : "Show table"}
        </button>
      </div>

      {error && <p className="error">Could not load history: {error}</p>}
      {!error && loading && points.length === 0 && <p className="muted">Loading history…</p>}
      {!error && !loading && points.length === 0 && (
        <p className="muted">No stored values for this metric in the last {minutes} minutes yet.</p>
      )}

      {points.length > 0 && !showTable && (
        <div className="chart-wrap">
          <ResponsiveContainer width="100%" height={260}>
            <LineChart data={points} margin={{ top: 12, right: 64, bottom: 4, left: 8 }}>
              <CartesianGrid stroke="var(--grid)" vertical={false} />
              <XAxis
                dataKey="t"
                type="number"
                scale="time"
                domain={["dataMin", "dataMax"]}
                tickFormatter={(t) => formatTime(new Date(t).toISOString())}
                stroke="var(--text-secondary)"
                tick={{ fill: "var(--text-secondary)", fontSize: 12 }}
                minTickGap={40}
              />
              <YAxis
                domain={isPercent ? [0, 100] : [0, "auto"]}
                tickFormatter={(v) => (isPercent ? `${v}%` : formatValue(v, unit))}
                stroke="var(--text-secondary)"
                tick={{ fill: "var(--text-secondary)", fontSize: 12 }}
                width={isPercent ? 48 : 80}
              />
              <Tooltip
                content={<ChartTooltip unit={unit} />}
                cursor={{ stroke: "var(--text-secondary)", strokeDasharray: "3 3" }}
              />
              {th && (isPercent || th.warning <= Math.max(...points.map((p) => p.value)) * 2) && (
                <ReferenceLine
                  y={th.warning}
                  stroke="var(--status-warning)"
                  strokeDasharray="6 4"
                  label={{ value: "warning", position: "right", fill: "var(--text-secondary)", fontSize: 12 }}
                />
              )}
              {th && (isPercent || th.critical <= Math.max(...points.map((p) => p.value)) * 2) && (
                <ReferenceLine
                  y={th.critical}
                  stroke="var(--status-critical)"
                  strokeDasharray="6 4"
                  label={{ value: "critical", position: "right", fill: "var(--text-secondary)", fontSize: 12 }}
                />
              )}
              <Line
                type="monotone"
                dataKey="value"
                stroke="var(--series-1)"
                strokeWidth={2}
                dot={false}
                activeDot={{ r: 5, stroke: "var(--surface)", strokeWidth: 2 }}
                isAnimationActive={false}
              />
            </LineChart>
          </ResponsiveContainer>
        </div>
      )}

      {points.length > 0 && showTable && (
        <div className="table-wrap tall">
          <table>
            <thead>
              <tr>
                <th>Collected at</th>
                <th>Value</th>
              </tr>
            </thead>
            <tbody>
              {[...points].reverse().map((p) => (
                <tr key={p.t}>
                  <td>{new Date(p.t).toLocaleString()}</td>
                  <td>{formatValue(p.value, unit)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <p className="muted small">
        Historical values are read from PostgreSQL. Dashed lines show the current warning/critical thresholds.
      </p>
    </section>
  );
}
