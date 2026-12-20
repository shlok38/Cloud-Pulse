import { useEffect, useState } from "react";
import { NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import { api } from "../api.js";
import { useAuth } from "../auth/AuthContext.jsx";
import Logo from "../components/Logo.jsx";
import { formatTime } from "../format.js";
import { useLoader, usePolling } from "../hooks.js";

const TITLES = {
  "/app": "Overview",
  "/app/alerts": "Alerts",
  "/app/websites": "Websites",
  "/app/rules": "My alert rules",
  "/app/servers": "My servers",
  "/app/settings": "Settings",
  "/admin/users": "Users",
  "/admin/hosts": "Servers",
  "/admin/thresholds": "Alert thresholds",
  "/admin/audit": "Audit log",
  "/admin/system": "System status",
};

function initials(name = "") {
  return name.split(" ").filter(Boolean).slice(0, 2).map((p) => p[0].toUpperCase()).join("") || "?";
}

export default function AppLayout() {
  const { user, logout } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const [menuOpen, setMenuOpen] = useState(false);
  const [health, loadHealth] = useLoader(() => api.health(), []);
  const [active, loadActive] = useLoader(() => api.alerts("active", 100), []);
  usePolling([loadHealth, loadActive], 10000);

  useEffect(() => setMenuOpen(false), [location.pathname]);

  async function signOut() {
    await logout();
    navigate("/login", { replace: true });
  }

  const activeCount = active.data?.count || 0;
  const kafka = health.data?.kafka_consumer;
  const systemOk = !health.error && health.data?.status === "ok";
  const isAdmin = user?.role === "admin";

  return (
    <div className={`app-shell${menuOpen ? " menu-open" : ""}`}>
      <aside className="sidebar">
        <div className="sidebar-top">
          <Logo to="/app" />
          <button type="button" className="icon-btn sidebar-close" onClick={() => setMenuOpen(false)}
                  aria-label="Close menu">✕</button>
        </div>

        <nav className="side-nav" aria-label="App">
          <div className="side-section">Monitoring</div>
          <NavLink to="/app" end><span aria-hidden="true">◧</span> Overview</NavLink>
          <NavLink to="/app/alerts">
            <span aria-hidden="true">◔</span> Alerts
            {activeCount > 0 && <span className="nav-count" title="Active alerts">{activeCount}</span>}
          </NavLink>
          <NavLink to="/app/servers"><span aria-hidden="true">▣</span> My servers</NavLink>
          <NavLink to="/app/websites"><span aria-hidden="true">◎</span> Websites</NavLink>
          <NavLink to="/app/rules"><span aria-hidden="true">⚑</span> My alert rules</NavLink>

          {isAdmin && (
            <>
              <div className="side-section">Administration</div>
              <NavLink to="/admin/users"><span aria-hidden="true">◉</span> Users</NavLink>
              <NavLink to="/admin/hosts"><span aria-hidden="true">▤</span> Servers</NavLink>
              <NavLink to="/admin/thresholds"><span aria-hidden="true">◫</span> Thresholds</NavLink>
              <NavLink to="/admin/audit"><span aria-hidden="true">≣</span> Audit log</NavLink>
              <NavLink to="/admin/system"><span aria-hidden="true">⚙</span> System</NavLink>
            </>
          )}

          <div className="side-section">Account</div>
          <NavLink to="/app/settings">
            <span aria-hidden="true">✉</span> Settings
            {!user?.email_alerts && <span className="nav-dot" title="Email alerts are off" />}
          </NavLink>
        </nav>

        <div className="sidebar-user">
          {user?.avatar_url ? (
            <img className="avatar" src={user.avatar_url} alt="" referrerPolicy="no-referrer" />
          ) : (
            <div className="avatar" aria-hidden="true">{initials(user?.full_name)}</div>
          )}
          <div className="sidebar-user-text">
            <strong title={user?.full_name}>{user?.full_name}</strong>
            <span title={user?.email}>{user?.email}</span>
          </div>
          <span className={`role-chip role-${user?.role}`}>{user?.role}</span>
        </div>
        <button type="button" className="btn btn-secondary btn-block" onClick={signOut}>Sign out</button>
      </aside>

      <div className="backdrop" onClick={() => setMenuOpen(false)} aria-hidden="true" />

      <div className="app-main">
        <header className="app-topbar">
          <button type="button" className="icon-btn menu-btn" onClick={() => setMenuOpen(true)}
                  aria-label="Open menu">☰</button>
          <h1>{TITLES[location.pathname] || "CloudPulse"}</h1>
          <div className="topbar-status" title="CloudPulse pipeline status">
            <span className={`dot ${systemOk ? "dot-ok" : "dot-bad"}`} aria-hidden="true" />
            <span>{health.error ? "API unreachable" : systemOk ? "Pipeline healthy" : "Pipeline degraded"}</span>
            <span className="muted hide-sm">
              · {kafka?.messages_consumed ?? "–"} events · last {formatTime(kafka?.last_message_at)}
            </span>
          </div>
        </header>
        <main className="app-content">
          <Outlet />
        </main>
      </div>
    </div>
  );
}
