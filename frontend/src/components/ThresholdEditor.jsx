import { useEffect, useState } from "react";
import { METRIC_LABELS, METRIC_ORDER, unitLabel } from "../format.js";

function ThresholdRow({ t, onSave }) {
  const [warning, setWarning] = useState(String(t.warning));
  const [critical, setCritical] = useState(String(t.critical));
  const [msg, setMsg] = useState(null);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    setWarning(String(t.warning));
    setCritical(String(t.critical));
  }, [t.warning, t.critical]);

  async function save(e) {
    e.preventDefault();
    const w = Number(warning);
    const c = Number(critical);
    if (warning.trim() === "" || critical.trim() === "" || !Number.isFinite(w) || !Number.isFinite(c)) {
      setMsg({ type: "error", text: "Enter numbers for both values." });
      return;
    }
    if (w < 0 || c < 0) return setMsg({ type: "error", text: "Values must be 0 or more." });
    if (w >= c) return setMsg({ type: "error", text: "Warning must be lower than critical." });
    if (t.unit === "percent" && c > 100) return setMsg({ type: "error", text: "Percent must be ≤ 100." });
    setSaving(true);
    try {
      await onSave(t.metric, w, c);
      setMsg({ type: "ok", text: "Saved. Applies to the next incoming metric." });
    } catch (err) {
      setMsg({ type: "error", text: err.message });
    } finally {
      setSaving(false);
    }
  }

  return (
    <form className="threshold-row" onSubmit={save}>
      <span className="threshold-name">
        {METRIC_LABELS[t.metric] || t.metric} <span className="muted">({unitLabel(t.unit)})</span>
      </span>
      <label>
        Warning ≥
        <input type="number" step="any" min="0" value={warning} onChange={(e) => setWarning(e.target.value)} />
      </label>
      <label>
        Critical ≥
        <input type="number" step="any" min="0" value={critical} onChange={(e) => setCritical(e.target.value)} />
      </label>
      <button type="submit" disabled={saving}>{saving ? "Saving…" : "Save"}</button>
      {msg && <span className={msg.type === "error" ? "error small" : "ok small"}>{msg.text}</span>}
    </form>
  );
}

export default function ThresholdEditor({ thresholds, error, onSave }) {
  const sorted = [...thresholds].sort(
    (a, b) => METRIC_ORDER.indexOf(a.metric) - METRIC_ORDER.indexOf(b.metric)
  );
  return (
    <section className="card">
      <h2>Alert thresholds</h2>
      <p className="muted small">
        An alert opens when a value is at or above a threshold. Percent metrics use 0–100;
        network uses bytes per second (e.g. 50000000 = 50 MB/s).
      </p>
      {error && <p className="error">Could not load thresholds: {error}</p>}
      {sorted.map((t) => (
        <ThresholdRow key={t.metric} t={t} onSave={onSave} />
      ))}
    </section>
  );
}
