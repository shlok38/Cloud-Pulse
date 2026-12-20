import { useState } from "react";
import { api } from "../../api.js";
import { formatDateTime } from "../../format.js";
import { useLoader, usePolling } from "../../hooks.js";

function ScrapePill({ scrape }) {
  if (scrape?.health === "up") return <span className="pill pill-ok">Up</span>;
  if (scrape?.health === "down") return <span className="pill pill-bad">Down</span>;
  return <span className="pill pill-warn">Waiting</span>;
}

export default function Hosts() {
  const [hosts, loadHosts] = useLoader(() => api.hosts(), []);
  usePolling([loadHosts], 5000);
  const [name, setName] = useState("");
  const [address, setAddress] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState(null);

  async function add(e) {
    e.preventDefault();
    setBusy(true);
    setMessage(null);
    try {
      const h = await api.addHost(name, address);
      setMessage({ ok: true, text: `Added ${h.name}. Prometheus picks it up within about 10 seconds, the first metrics follow ~10 seconds later.` });
      setName("");
      setAddress("");
      await loadHosts();
    } catch (err) {
      setMessage({ ok: false, text: err.message });
    } finally {
      setBusy(false);
    }
  }

  async function remove(h) {
    const what = h.kind === "agent" ? `${h.name} (agent server of ${h.owner_email})` : `${h.name} (${h.address})`;
    if (!window.confirm(`Stop monitoring ${what}? Its history is kept; active alerts are resolved.`)) return;
    try {
      await (h.kind === "agent" ? api.removeServer(h.name) : api.removeHost(h.name));
      setMessage({ ok: true, text: `Removed ${h.name}.` });
      await loadHosts();
    } catch (err) {
      setMessage({ ok: false, text: err.message });
    }
  }

  const rows = hosts.data?.hosts || [];
  return (
    <div className="page-stack">
      <section className="card">
        <h2>Add a server</h2>
        <p className="muted small">
          The server must run <strong>Node Exporter</strong> (port 9100) and be reachable from this computer.
          CloudPulse tells Prometheus about it; its metrics then flow through Kafka like the built-in host.
        </p>
        {hosts.data && !hosts.data.targets_file_enabled && (
          <p className="alert alert-error">Adding servers is disabled: PROMETHEUS_TARGETS_FILE is not set for the backend.</p>
        )}
        <form className="host-form" onSubmit={add}>
          <label className="field">
            <span>Name</span>
            <input value={name} onChange={(e) => setName(e.target.value)} placeholder="web-1" maxLength={32} required />
          </label>
          <label className="field">
            <span>Node Exporter address (host:port)</span>
            <input value={address} onChange={(e) => setAddress(e.target.value)} placeholder="192.168.1.20:9100" required />
          </label>
          <button type="submit" className="btn btn-primary" disabled={busy}>{busy ? "Adding…" : "Add server"}</button>
        </form>
        {message && <p className={`alert ${message.ok ? "alert-success" : "alert-error"}`}>{message.text}</p>}
      </section>

      <section className="card">
        <h2>Monitored servers</h2>
        {hosts.error && <p className="alert alert-error">Could not load servers: {hosts.error}</p>}
        {hosts.data && !hosts.data.prometheus_reachable && (
          <p className="muted small">Prometheus could not be reached, so scrape status is unknown.</p>
        )}
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Name</th><th>Address</th><th>Prometheus scrape</th><th>Receiving data</th>
                <th>Added</th><th aria-label="Actions" />
              </tr>
            </thead>
            <tbody>
              {rows.map((h) => (
                <tr key={h.name}>
                  <td><strong>{h.name}</strong>{h.builtin && <span className="muted small"> (built-in)</span>}</td>
                  <td>
                    {h.kind === "agent"
                      ? <><span className="pill pill-neutral">agent</span><div className="muted small">owner: {h.owner_email}</div></>
                      : <code>{h.address}</code>}
                  </td>
                  <td>
                    {h.kind === "agent" ? <span className="muted small">pushes (no scrape)</span> : <ScrapePill scrape={h.scrape} />}
                    {h.kind !== "agent" && h.scrape?.last_error && <div className="error small">{h.scrape.last_error}</div>}
                  </td>
                  <td>
                    {h.receiving ? <span className="pill pill-ok">Yes</span> : <span className="pill pill-warn">No</span>}
                    <div className="muted small">{h.last_metric_at ? `last ${formatDateTime(h.last_metric_at)}` : "no data yet"}</div>
                  </td>
                  <td className="muted small">{h.builtin ? "prometheus.yml" : `${formatDateTime(h.created_at)} by ${h.created_by}`}</td>
                  <td>
                    {!h.builtin && <button type="button" className="btn btn-ghost btn-sm" onClick={() => remove(h)}>Remove</button>}
                  </td>
                </tr>
              ))}
              {hosts.data && rows.length === 0 && (
                <tr><td colSpan={6} className="muted">No servers.</td></tr>
              )}
            </tbody>
          </table>
        </div>
      </section>

      <section className="card">
        <h2>How to prepare a server</h2>
        <p className="muted small"><strong>Linux machine with Docker</strong> (a second laptop, a VM, a Raspberry Pi or a cloud VM):</p>
        <div className="code-block">docker run -d --name node-exporter --restart unless-stopped --net=host --pid=host -v /:/host:ro,rslave prom/node-exporter:v1.8.2 --path.rootfs=/host</div>
        <p className="muted small">
          Then add it here with its IP address, e.g. <code>192.168.1.20:9100</code>. Check that port 9100 is open
          in its firewall: <code>http://192.168.1.20:9100/metrics</code> should open in your browser.
        </p>
        <p className="muted small">
          <strong>Quick demo on this laptop:</strong> start the extra exporter with{" "}
          <code>docker compose --profile demo-host up -d</code> and add <code>demo-server</code> /{" "}
          <code>node-exporter-2:9100</code>. It runs in the same Docker VM, so its CPU and memory match docker-host;
          it proves the add-a-server flow, not a different machine.
        </p>
        <p className="muted small">
          Windows computers need <em>windows_exporter</em>, whose metric names differ; CloudPulse only reads Node Exporter (Linux/macOS) metrics.
        </p>
      </section>
    </div>
  );
}
