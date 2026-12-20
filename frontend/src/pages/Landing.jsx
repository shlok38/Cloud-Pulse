import { Link } from "react-router-dom";
import { useAuth } from "../auth/AuthContext.jsx";
import Logo from "../components/Logo.jsx";

const FEATURES = [
  {
    icon: "📈",
    title: "Real host metrics",
    text: "CPU, memory, disk and network collected by Prometheus and Node Exporter, refreshed every 10 seconds.",
  },
  {
    icon: "⚡",
    title: "Event-driven pipeline",
    text: "Every reading becomes an event on an Apache Kafka topic, decoupling collection from storage and alerting.",
  },
  {
    icon: "🗄️",
    title: "Durable history",
    text: "Metrics and alerts are stored in PostgreSQL. Duplicate deliveries are ignored, so nothing is double-counted.",
  },
  {
    icon: "🔔",
    title: "Threshold alerts",
    text: "Warning and critical limits per metric, with one active alert per problem. No alert storms.",
  },
  {
    icon: "🛡️",
    title: "Accounts and roles",
    text: "Sign in to view dashboards. Administrators manage users and thresholds and can review an audit log.",
  },
  {
    icon: "🐳",
    title: "Cloud-native setup",
    text: "Docker Compose for local runs, GitHub Actions CI, plus optional Kubernetes manifests and an AWS outline.",
  },
];

const STEPS = [
  ["Collect", "Node Exporter exposes host counters; Prometheus scrapes them every 5 s."],
  ["Publish", "A Python collector queries Prometheus and publishes JSON events to Kafka."],
  ["Process", "The FastAPI backend consumes events, stores them and evaluates alert rules."],
  ["Visualise", "This React dashboard shows live health, history and alerts to signed-in users."],
];

const PIPELINE = ["Node Exporter", "Prometheus", "Kafka", "FastAPI", "PostgreSQL", "Dashboard"];

export default function Landing() {
  const { user } = useAuth();
  return (
    <div className="landing">
      <header className="site-header">
        <div className="container site-header-inner">
          <Logo />
          <nav className="site-nav" aria-label="Main">
            <a href="#features">Features</a>
            <a href="#how">How it works</a>
            <a href="#stack">Tech stack</a>
          </nav>
          <div className="site-actions">
            {user ? (
              <Link to="/app" className="btn btn-primary">Open dashboard</Link>
            ) : (
              <>
                <Link to="/login" className="btn btn-ghost">Sign in</Link>
                <Link to="/signup" className="btn btn-primary">Get started</Link>
              </>
            )}
          </div>
        </div>
      </header>

      <main>
        <section className="hero">
          <div className="container hero-inner">
            <div className="hero-copy">
              <span className="eyebrow">Infrastructure monitoring · Apache Kafka</span>
              <h1>See the health of your infrastructure as it happens.</h1>
              <p className="lead">
                CloudPulse streams host metrics through Apache Kafka into PostgreSQL and turns them into a clear,
                live dashboard with history and threshold alerts.
              </p>
              <div className="hero-cta">
                <Link to={user ? "/app" : "/signup"} className="btn btn-primary btn-lg">
                  {user ? "Go to dashboard" : "Create free account"}
                </Link>
                <a href="#how" className="btn btn-secondary btn-lg">How it works</a>
              </div>
              <p className="muted small">Runs locally with one command: <code>docker compose up -d --build</code></p>
            </div>

            <div className="hero-visual" aria-label="Data pipeline">
              <div className="pipeline-card">
                <div className="pipeline-title">Event pipeline</div>
                <ol className="pipeline-flow">
                  {PIPELINE.map((step, i) => (
                    <li key={step}>
                      <span className="pipeline-node">
                        <span className="pipeline-index">{i + 1}</span>
                        {step}
                      </span>
                    </li>
                  ))}
                </ol>
                <div className="pipeline-topic">
                  topic <code>cloudpulse.metrics</code> · one event per metric every 10 s
                </div>
              </div>
            </div>
          </div>
        </section>

        <section id="features" className="section">
          <div className="container">
            <div className="section-intro">
              <span className="eyebrow">Features</span>
              <h2>Everything a small monitoring platform needs</h2>
              <p className="muted">Focused on the essentials, and built so every part can be explained.</p>
            </div>
            <div className="feature-grid">
              {FEATURES.map((f) => (
                <article key={f.title} className="feature">
                  <div className="feature-icon" aria-hidden="true">{f.icon}</div>
                  <h3>{f.title}</h3>
                  <p className="muted">{f.text}</p>
                </article>
              ))}
            </div>
          </div>
        </section>

        <section id="how" className="section section-alt">
          <div className="container">
            <div className="section-intro">
              <span className="eyebrow">How it works</span>
              <h2>From a CPU counter to an alert in four steps</h2>
            </div>
            <ol className="steps">
              {STEPS.map(([title, text], i) => (
                <li key={title} className="step">
                  <span className="step-number">{i + 1}</span>
                  <h3>{title}</h3>
                  <p className="muted">{text}</p>
                </li>
              ))}
            </ol>
          </div>
        </section>

        <section id="stack" className="section">
          <div className="container">
            <div className="section-intro">
              <span className="eyebrow">Tech stack</span>
              <h2>Built on proven open-source tools</h2>
            </div>
            <ul className="stack-list">
              {["React", "FastAPI", "Apache Kafka", "PostgreSQL", "Prometheus", "Node Exporter", "Docker",
                "GitHub Actions", "Kubernetes (optional)", "Grafana (optional)"].map((t) => (
                <li key={t}>{t}</li>
              ))}
            </ul>
          </div>
        </section>

        <section className="section">
          <div className="container">
            <div className="cta-band">
              <div>
                <h2>Ready to look inside your stack?</h2>
                <p>Create an account to open the live dashboard.</p>
              </div>
              <Link to={user ? "/app" : "/signup"} className="btn btn-light btn-lg">
                {user ? "Open dashboard" : "Get started"}
              </Link>
            </div>
          </div>
        </section>
      </main>

      <footer className="site-footer">
        <div className="container site-footer-inner">
          <Logo />
          <p className="muted small">
            CloudPulse is a college project demonstrating event-driven monitoring. It is not a production
            monitoring service.
          </p>
        </div>
      </footer>
    </div>
  );
}
