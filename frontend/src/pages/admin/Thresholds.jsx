import { api } from "../../api.js";
import ThresholdEditor from "../../components/ThresholdEditor.jsx";
import { useLoader, usePolling } from "../../hooks.js";

export default function Thresholds() {
  const [thresholds, loadThresholds] = useLoader(() => api.thresholds(), []);
  usePolling([loadThresholds], 60000);

  async function save(metric, warning, critical) {
    await api.updateThreshold(metric, warning, critical);
    await loadThresholds();
  }

  return (
    <div className="page-stack">
      <ThresholdEditor thresholds={thresholds.data?.thresholds || []} error={thresholds.error} onSave={save} />
      <p className="muted small">Every change is recorded in the audit log.</p>
    </div>
  );
}
