import { useState } from "react";
import { api } from "../../api.js";
import { formatDateTime } from "../../format.js";
import { useLoader, usePolling } from "../../hooks.js";

const ACTION_LABELS = {
  login: "Signed in",
  login_google: "Signed in with Google",
  signup_google: "Signed up with Google",
  google_linked: "Google account linked",
  settings_updated: "Alert settings changed",
  login_failed: "Failed sign-in",
  signup: "Signed up",
  admin_seeded: "Admin created",
  user_updated: "User updated",
  user_deleted: "User deleted",
  threshold_updated: "Threshold changed",
  host_added: "Server added",
  host_removed: "Server removed",
  website_added: "Website added",
  website_removed: "Website removed",
};

export default function Audit() {
  const [audit, loadAudit] = useLoader(() => api.audit(200), []);
  const [action, setAction] = useState("all");
  usePolling([loadAudit], 15000);

  const entries = (audit.data?.entries || []).filter((e) => action === "all" || e.action === action);

  return (
    <div className="page-stack">
      <section className="card">
        <div className="section-head">
          <h2>Recent activity</h2>
          <div className="row-actions">
            <select value={action} onChange={(e) => setAction(e.target.value)} aria-label="Filter by action">
              <option value="all">All actions</option>
              {Object.entries(ACTION_LABELS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </select>
            <button type="button" className="btn btn-secondary btn-sm" onClick={loadAudit}>Refresh</button>
          </div>
        </div>
        {audit.error && <p className="error">Could not load audit log: {audit.error}</p>}
        {audit.loading && !audit.data && <p className="muted">Loading…</p>}
        {audit.data && entries.length === 0 && <p className="muted">No matching activity.</p>}
        {entries.length > 0 && (
          <div className="table-wrap tall-xl">
            <table>
              <thead>
                <tr><th>Time</th><th>Who</th><th>Action</th><th>Details</th></tr>
              </thead>
              <tbody>
                {entries.map((e) => (
                  <tr key={e.id}>
                    <td>{formatDateTime(e.created_at)}</td>
                    <td>{e.actor_email || <span className="muted">—</span>}</td>
                    <td>
                      <span className={`pill ${e.action === "login_failed" ? "pill-warn" : "pill-neutral"}`}>
                        {ACTION_LABELS[e.action] || e.action}
                      </span>
                    </td>
                    <td className="wrap">{e.detail || <span className="muted">—</span>}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        <p className="muted small">Shows the latest 200 events.</p>
      </section>
    </div>
  );
}
