import { useState } from "react";
import { api } from "../../api.js";
import AlertsTable from "../../components/AlertsTable.jsx";
import { useLoader, usePolling } from "../../hooks.js";

export default function AlertsPage() {
  const [filter, setFilter] = useState("all");
  const [alerts, loadAlerts] = useLoader(() => api.alerts(filter, 200), [filter]);
  usePolling([loadAlerts], 5000);

  return (
    <div className="page-stack">
      <p className="muted">
        An alert opens when a metric reaches its warning or critical threshold. There is only one active alert per
        metric at a time; it resolves automatically when the value recovers.
      </p>
      <AlertsTable
        title="Alert history"
        alerts={alerts.data?.alerts || []}
        error={alerts.error}
        loading={alerts.loading}
        filter={filter}
        onFilter={setFilter}
      />
    </div>
  );
}
