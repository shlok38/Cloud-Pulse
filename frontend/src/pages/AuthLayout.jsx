import Logo from "../components/Logo.jsx";

// Split screen used by the sign-in and sign-up pages.
export default function AuthLayout({ title, subtitle, children, footer }) {
  return (
    <div className="auth-page">
      <aside className="auth-aside">
        <Logo />
        <div className="auth-aside-copy">
          <h2>Event-driven monitoring for your infrastructure.</h2>
          <ul className="check-list">
            <li>Live CPU, memory, disk and network health</li>
            <li>Metrics streamed through Apache Kafka</li>
            <li>History and alerts stored in PostgreSQL</li>
            <li>Role-based access with an admin panel</li>
          </ul>
        </div>
        <p className="auth-aside-foot">CloudPulse · college project</p>
      </aside>
      <main className="auth-main">
        <div className="auth-card">
          <div className="auth-card-logo"><Logo /></div>
          <h1>{title}</h1>
          {subtitle && <p className="muted">{subtitle}</p>}
          {children}
          {footer && <div className="auth-footer">{footer}</div>}
        </div>
      </main>
    </div>
  );
}
