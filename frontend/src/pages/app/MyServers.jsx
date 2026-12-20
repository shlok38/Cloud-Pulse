import { useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../../api.js";
import { formatDateTime } from "../../format.js";
import { useLoader, usePolling } from "../../hooks.js";

const SITE = window.location.origin;

function Copyable({ text }) {
  const [copied, setCopied] = useState(false);
  async function copy() {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      setCopied(false);
    }
  }
  return (
    <div className="code-row">
      <div className="code-block">{text}</div>
      <button type="button" className="btn btn-ghost btn-sm" onClick={copy}>{copied ? "Copied ✓" : "Copy"}</button>
    </div>
  );
}

// Setup instructions with the token filled in. Shown right after adding a server or making a new token.
function SetupPanel({ name, token, onClose }) {
  const [os, setOs] = useState(() => {
    const ua = navigator.userAgent;
    return ua.includes("Windows") ? "windows" : ua.includes("Mac") ? "mac" : "linux";
  });
  const run = `--url ${SITE} --token ${token}`;
  return (
    <section className="card setup-panel">
      <div className="section-head">
        <h2>Connect “{name}”</h2>
        <button type="button" className="btn btn-ghost btn-sm" onClick={onClose}>Done</button>
      </div>
      <div className="alert alert-warning">
        Copy the token now: it is shown <strong>only once</strong>. Anyone with it can send data as this server.
        If you lose it, click “New token”.
      </div>
      <Copyable text={token} />

      <p className="muted small">Run these on the computer you want to monitor. It needs Python 3.8 or newer.</p>
      <div className="tabs" role="tablist">
        {[["linux", "Linux server (AWS, Azure, GCP…)"], ["windows", "Windows (PowerShell)"], ["mac", "macOS / manual"]].map(
          ([key, label]) => (
            <button key={key} type="button" role="tab" aria-selected={os === key}
                    className={os === key ? "tab active" : "tab"} onClick={() => setOs(key)}>
              {label}
            </button>
          ))}
      </div>
      {os === "linux" && (
        <>
          <p className="small">
            SSH into the server (e.g. your AWS EC2 instance) and run this one command. It installs Python and psutil
            with the system package manager (Ubuntu, Debian, Amazon Linux, RHEL, Fedora, openSUSE), sends a test
            report, and sets the agent up as a <strong>systemd service</strong> that keeps running after you log out
            and starts again after a reboot.
          </p>
          <Copyable text={`curl -fsSL ${SITE}/agent/install.sh | sudo sh -s -- ${run}`} />
          <p className="muted small">
            No inbound ports or security-group changes are needed: the agent only makes outgoing HTTPS requests.
            Check it with <code>systemctl status cloudpulse-agent</code>. Remove it with{" "}
            <code>{`curl -fsSL ${SITE}/agent/install.sh | sudo sh -s -- --uninstall`}</code>. You can{" "}
            <a href={`${SITE}/agent/install.sh`} target="_blank" rel="noreferrer">read the installer</a> first.
          </p>
        </>
      )}
      {os === "windows" && (
        <>
          <p className="small">1. Download the agent:</p>
          <Copyable text={`Invoke-WebRequest ${SITE}/agent/cloudpulse_agent.py -OutFile cloudpulse_agent.py`} />
          <p className="small">2. Install its one dependency:</p>
          <Copyable text="py -m pip install psutil" />
          <p className="small">3. Start it (keep the window open):</p>
          <Copyable text={`py cloudpulse_agent.py ${run}`} />
        </>
      )}
      {os === "mac" && (
        <>
          <p className="small">1. Download the agent:</p>
          <Copyable text={`curl -fsSLO ${SITE}/agent/cloudpulse_agent.py`} />
          <p className="small">2. Install its one dependency (in a virtual environment, which works everywhere):</p>
          <Copyable text="python3 -m venv cloudpulse-env && cloudpulse-env/bin/pip install psutil" />
          <p className="small">3. Start it (keep the terminal open):</p>
          <Copyable text={`cloudpulse-env/bin/python cloudpulse_agent.py ${run}`} />
        </>
      )}
      <p className="muted small">
        Within about 20 seconds this server shows <strong>Online</strong> below and appears as a tab on the{" "}
        <Link to="/app">Overview</Link>. The agent sends CPU, memory, disk and network every 10 seconds over HTTPS; it
        needs no open ports and never receives commands. Read the script first if you like:{" "}
        <a href={`${SITE}/agent/cloudpulse_agent.py`} target="_blank" rel="noreferrer">cloudpulse_agent.py</a>.
      </p>
    </section>
  );
}

function StatePill({ host }) {
  if (host.receiving) return <span className="pill pill-ok">Online</span>;
  if (!host.last_metric_at) return <span className="pill pill-warn">Waiting for agent</span>;
  return <span className="pill pill-bad">Offline</span>;
}

export default function MyServers() {
  const [hosts, loadHosts] = useLoader(() => api.hosts(), []);
  usePolling([loadHosts], 5000);
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState(null);
  const [setup, setSetup] = useState(null); // {name, token}

  const mine = (hosts.data?.hosts || []).filter((h) => h.kind === "agent" && h.mine);

  async function add(e) {
    e.preventDefault();
    setBusy(true);
    setMessage(null);
    try {
      const res = await api.addServer(name);
      setSetup({ name: res.name, token: res.token });
      setName("");
      await loadHosts();
    } catch (err) {
      setMessage({ ok: false, text: err.message });
    } finally {
      setBusy(false);
    }
  }

  async function newToken(h) {
    if (!window.confirm(`Make a new token for ${h.name}? The old token stops working immediately, so the running agent must be restarted with the new one.`)) return;
    try {
      const res = await api.newServerToken(h.name);
      setSetup({ name: h.name, token: res.token });
    } catch (err) {
      setMessage({ ok: false, text: err.message });
    }
  }

  async function remove(h) {
    if (!window.confirm(`Remove ${h.name}? Its history is kept, its active alerts are resolved, and its token stops working.`)) return;
    try {
      await api.removeServer(h.name);
      if (setup?.name === h.name) setSetup(null);
      setMessage({ ok: true, text: `Removed ${h.name}.` });
      await loadHosts();
    } catch (err) {
      setMessage({ ok: false, text: err.message });
    }
  }

  return (
    <div className="page-stack">
      <section className="card">
        <h2>Monitor your own computer or server</h2>
        <p className="muted small">
          Add a server, then run the small CloudPulse agent on it (Windows, Linux or macOS). Its CPU, memory, disk and
          network appear on your dashboard with history, alerts and your own alert rules. Only you (and admins) can see
          your servers. The agent pushes its readings to CloudPulse, which puts them on the same Kafka topic as the
          Prometheus data.
        </p>
        <form className="host-form" onSubmit={add}>
          <label className="field">
            <span>Server name</span>
            <input value={name} onChange={(e) => setName(e.target.value)} placeholder="my-laptop" maxLength={32} required />
          </label>
          <button type="submit" className="btn btn-primary" disabled={busy}>{busy ? "Adding…" : "Add server"}</button>
        </form>
        {message && <p className={`alert ${message.ok ? "alert-success" : "alert-error"}`}>{message.text}</p>}
      </section>

      {setup && <SetupPanel name={setup.name} token={setup.token} onClose={() => setSetup(null)} />}

      <section className="card">
        <h2>My servers</h2>
        {hosts.error && <p className="alert alert-error">Could not load servers: {hosts.error}</p>}
        <div className="table-wrap">
          <table>
            <thead>
              <tr><th>Server</th><th>Status</th><th>Last data</th><th>Machine</th><th aria-label="Actions" /></tr>
            </thead>
            <tbody>
              {mine.map((h) => (
                <tr key={h.name}>
                  <td><strong>{h.name}</strong><div className="muted small">added {formatDateTime(h.created_at)}</div></td>
                  <td><StatePill host={h} /></td>
                  <td className="muted small">{h.last_metric_at ? formatDateTime(h.last_metric_at) : "never"}</td>
                  <td className="small">{h.agent_info || <span className="muted">—</span>}</td>
                  <td className="nowrap">
                    <Link className="btn btn-ghost btn-sm" to="/app" onClick={() => localStorage.setItem("cloudpulse.host", h.name)}>
                      Dashboard
                    </Link>
                    <button type="button" className="btn btn-ghost btn-sm" onClick={() => newToken(h)}>New token</button>
                    <button type="button" className="btn btn-ghost btn-sm" onClick={() => remove(h)}>Remove</button>
                  </td>
                </tr>
              ))}
              {hosts.data && mine.length === 0 && (
                <tr><td colSpan={5} className="muted">No servers yet. Add one above: your laptop, an AWS EC2 instance or any other cloud server.</td></tr>
              )}
            </tbody>
          </table>
        </div>
        <p className="muted small">Only you (and CloudPulse admins) can see your servers and their data.</p>
      </section>
    </div>
  );
}
