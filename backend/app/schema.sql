-- CloudPulse schema. Safe to run repeatedly (the backend runs it at startup).

CREATE TABLE IF NOT EXISTS metrics (
    id            BIGSERIAL PRIMARY KEY,
    event_id      UUID NOT NULL UNIQUE,            -- makes Kafka re-deliveries harmless
    host          TEXT NOT NULL,
    metric        TEXT NOT NULL,
    value         DOUBLE PRECISION NOT NULL,
    unit          TEXT NOT NULL,
    source        TEXT NOT NULL CHECK (source IN ('prometheus', 'simulated')),
    collected_at  TIMESTAMPTZ NOT NULL,
    ingested_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_metrics_metric_time ON metrics (metric, collected_at DESC);
CREATE INDEX IF NOT EXISTS idx_metrics_host_metric_time ON metrics (host, metric, collected_at DESC);

CREATE TABLE IF NOT EXISTS thresholds (
    metric      TEXT PRIMARY KEY,
    unit        TEXT NOT NULL,
    warning     DOUBLE PRECISION NOT NULL CHECK (warning >= 0),
    critical    DOUBLE PRECISION NOT NULL CHECK (critical >= 0),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (warning < critical)
);

-- Default demo thresholds. ON CONFLICT keeps any values you edited.
INSERT INTO thresholds (metric, unit, warning, critical) VALUES
    ('cpu_percent',           'percent',          70,        90),
    ('memory_percent',        'percent',          80,        95),
    ('disk_percent',          'percent',          80,        95),
    ('network_bytes_per_sec', 'bytes_per_second', 50000000,  100000000)
ON CONFLICT (metric) DO NOTHING;

CREATE TABLE IF NOT EXISTS alerts (
    id            BIGSERIAL PRIMARY KEY,
    host          TEXT NOT NULL,
    metric        TEXT NOT NULL,
    severity      TEXT NOT NULL CHECK (severity IN ('warning', 'critical')),
    status        TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'resolved')),
    threshold     DOUBLE PRECISION NOT NULL,       -- threshold that was crossed
    trigger_value DOUBLE PRECISION NOT NULL,       -- value that opened the alert
    last_value    DOUBLE PRECISION NOT NULL,       -- most recent value while active
    unit          TEXT NOT NULL,
    message       TEXT NOT NULL,
    triggered_at  TIMESTAMPTZ NOT NULL,
    last_seen_at  TIMESTAMPTZ NOT NULL,
    resolved_at   TIMESTAMPTZ
);

-- Database-level guarantee: at most one ACTIVE alert per host + metric.
CREATE UNIQUE INDEX IF NOT EXISTS uq_alerts_one_active
    ON alerts (host, metric) WHERE status = 'active';
CREATE INDEX IF NOT EXISTS idx_alerts_triggered ON alerts (triggered_at DESC);

-- ---------- Accounts ----------
CREATE TABLE IF NOT EXISTS users (
    id             BIGSERIAL PRIMARY KEY,
    email          TEXT NOT NULL,
    full_name      TEXT NOT NULL,
    password_hash  TEXT NOT NULL,                  -- bcrypt hash, never the password
    role           TEXT NOT NULL DEFAULT 'user' CHECK (role IN ('user', 'admin')),
    is_active      BOOLEAN NOT NULL DEFAULT TRUE,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_login_at  TIMESTAMPTZ
);

-- Emails are unique regardless of upper/lower case.
CREATE UNIQUE INDEX IF NOT EXISTS uq_users_email ON users (lower(email));

-- Who did what (logins, signups, user and threshold changes). Shown in the admin panel.
CREATE TABLE IF NOT EXISTS audit_log (
    id           BIGSERIAL PRIMARY KEY,
    actor_email  TEXT,
    action       TEXT NOT NULL,
    detail       TEXT NOT NULL DEFAULT '',
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_log (created_at DESC);

-- ---------- Google sign-in and email alerts (added later; safe on existing databases) ----------
-- Accounts created with "Sign in with Google" have no password.
ALTER TABLE users ALTER COLUMN password_hash DROP NOT NULL;
ALTER TABLE users ADD COLUMN IF NOT EXISTS google_sub TEXT;          -- Google's stable user id
ALTER TABLE users ADD COLUMN IF NOT EXISTS avatar_url TEXT;
ALTER TABLE users ADD COLUMN IF NOT EXISTS email_alerts BOOLEAN NOT NULL DEFAULT FALSE;  -- opt-in
ALTER TABLE users ADD COLUMN IF NOT EXISTS alert_min_severity TEXT NOT NULL DEFAULT 'warning';
DO $$ BEGIN
    ALTER TABLE users ADD CONSTRAINT users_alert_min_severity_check
        CHECK (alert_min_severity IN ('warning', 'critical'));
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;
CREATE UNIQUE INDEX IF NOT EXISTS uq_users_google_sub ON users (google_sub) WHERE google_sub IS NOT NULL;

-- Outbox: emails waiting to be sent. Rows are written in the same transaction as the alert,
-- then a background worker sends them with retries.
CREATE TABLE IF NOT EXISTS notifications (
    id               BIGSERIAL PRIMARY KEY,
    user_id          BIGINT REFERENCES users(id) ON DELETE CASCADE,
    email            TEXT NOT NULL,
    kind             TEXT NOT NULL CHECK (kind IN ('alert', 'test')),
    alert_id         BIGINT REFERENCES alerts(id) ON DELETE SET NULL,
    host             TEXT,
    metric           TEXT,
    severity         TEXT,
    subject          TEXT NOT NULL,
    body             TEXT NOT NULL,
    status           TEXT NOT NULL DEFAULT 'pending'
                     CHECK (status IN ('pending', 'sending', 'sent', 'failed')),
    attempts         INT NOT NULL DEFAULT 0,
    last_error       TEXT,
    next_attempt_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    sent_at          TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_notifications_pending ON notifications (next_attempt_at) WHERE status = 'pending';
CREATE INDEX IF NOT EXISTS idx_notifications_user ON notifications (user_id, created_at DESC);

-- ---------- Alert events through Kafka (outbox) ----------
-- New alerts start with published_at NULL; the backend's AlertPublisher sends them to the
-- Kafka topic cloudpulse.alerts and then sets published_at. Alerts that existed before this
-- column was added are marked as already published so they are not emailed again.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_name = 'alerts' AND column_name = 'published_at') THEN
        ALTER TABLE alerts ADD COLUMN published_at TIMESTAMPTZ;
        UPDATE alerts SET published_at = triggered_at;
    END IF;
END $$;
CREATE INDEX IF NOT EXISTS idx_alerts_unpublished ON alerts (id) WHERE published_at IS NULL;

-- One email per user per alert, even if Kafka delivers the same alert event twice.
CREATE UNIQUE INDEX IF NOT EXISTS uq_notifications_user_alert
    ON notifications (user_id, alert_id) WHERE alert_id IS NOT NULL;

-- Heartbeat of separate services (the notifier), shown in Admin -> System.
CREATE TABLE IF NOT EXISTS service_status (
    name      TEXT PRIMARY KEY,
    last_seen TIMESTAMPTZ NOT NULL DEFAULT now(),
    info      JSONB NOT NULL DEFAULT '{}'::jsonb
);

-- ---------- Monitored hosts (servers) ----------
-- Each row is one Node Exporter that Prometheus scrapes. The backend writes the non-built-in
-- rows to a targets file that Prometheus reads (file_sd_configs), so adding a server in the
-- website starts monitoring it without restarting anything.
CREATE TABLE IF NOT EXISTS hosts (
    id         BIGSERIAL PRIMARY KEY,
    name       TEXT NOT NULL UNIQUE,              -- becomes the `host` label and metrics.host
    address    TEXT NOT NULL UNIQUE,              -- host:port of the Node Exporter
    builtin    BOOLEAN NOT NULL DEFAULT FALSE,    -- defined in prometheus.yml, cannot be removed
    created_by TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
INSERT INTO hosts (name, address, builtin) VALUES ('docker-host', 'node-exporter:9100', TRUE)
ON CONFLICT DO NOTHING;

-- ---------- Website (URL) checks ----------
-- Websites to check. The backend writes them to websites.json on the shared volume; the
-- collector checks each URL every 30 s and publishes the result to Kafka topic cloudpulse.checks.
CREATE TABLE IF NOT EXISTS websites (
    id         BIGSERIAL PRIMARY KEY,
    name       TEXT NOT NULL UNIQUE,
    url        TEXT NOT NULL UNIQUE,
    created_by TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Each website belongs to the user who added it (owner_id). Users see and get emails only for
-- their own websites; admins see all. Two users may check the same URL, so the URL is unique
-- per owner instead of globally.
ALTER TABLE websites ADD COLUMN IF NOT EXISTS owner_id BIGINT REFERENCES users(id) ON DELETE CASCADE;
UPDATE websites w SET owner_id = u.id FROM users u
WHERE w.owner_id IS NULL AND lower(u.email) = lower(w.created_by);
ALTER TABLE websites DROP CONSTRAINT IF EXISTS websites_url_key;
CREATE UNIQUE INDEX IF NOT EXISTS uq_websites_owner_url ON websites (owner_id, url);

-- One row per check result consumed from Kafka. UNIQUE event_id makes re-delivery harmless.
CREATE TABLE IF NOT EXISTS website_checks (
    id          BIGSERIAL PRIMARY KEY,
    event_id    UUID NOT NULL UNIQUE,
    website     TEXT NOT NULL,
    url         TEXT NOT NULL,
    up          BOOLEAN NOT NULL,
    status_code INTEGER,
    response_ms DOUBLE PRECISION,
    error       TEXT,
    checked_at  TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_website_checks_site_time ON website_checks (website, checked_at DESC);

-- ---------- Profile, password reset and personal alert rules ----------
-- Changing or resetting a password sets this; sessions issued before it stop working.
ALTER TABLE users ADD COLUMN IF NOT EXISTS password_changed_at TIMESTAMPTZ;

-- New kinds of queued email: password-reset links and personal alert-rule emails.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'notifications_kind_check'
                   AND pg_get_constraintdef(oid) LIKE '%password_reset%') THEN
        ALTER TABLE notifications DROP CONSTRAINT IF EXISTS notifications_kind_check;
        ALTER TABLE notifications ADD CONSTRAINT notifications_kind_check
            CHECK (kind IN ('alert', 'test', 'password_reset', 'rule'));
    END IF;
END $$;

-- "Forgot password" links. Only a SHA-256 hash of the token is stored; the token itself is
-- only in the email. Single use, expires after 30 minutes.
CREATE TABLE IF NOT EXISTS password_resets (
    id          BIGSERIAL PRIMARY KEY,
    user_id     BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    token_hash  TEXT NOT NULL UNIQUE,
    expires_at  TIMESTAMPTZ NOT NULL,
    used_at     TIMESTAMPTZ,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_password_resets_user ON password_resets (user_id, created_at DESC);

-- Personal alert rules, e.g. "email me if memory_percent is above 60 for 2 minutes".
-- host NULL means "any server". Checked by the backend for every metric event from Kafka.
CREATE TABLE IF NOT EXISTS alert_rules (
    id                BIGSERIAL PRIMARY KEY,
    user_id           BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name              TEXT NOT NULL,
    metric            TEXT NOT NULL,
    host              TEXT,
    operator          TEXT NOT NULL CHECK (operator IN ('above', 'below')),
    threshold         DOUBLE PRECISION NOT NULL,
    duration_minutes  INT NOT NULL CHECK (duration_minutes BETWEEN 0 AND 60),
    enabled           BOOLEAN NOT NULL DEFAULT TRUE,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_alert_rules_metric ON alert_rules (metric) WHERE enabled;
CREATE INDEX IF NOT EXISTS idx_alert_rules_user ON alert_rules (user_id);

-- Whether a rule is currently firing, per server (a rule for "any server" can fire on several).
CREATE TABLE IF NOT EXISTS alert_rule_state (
    rule_id           BIGINT NOT NULL REFERENCES alert_rules(id) ON DELETE CASCADE,
    host              TEXT NOT NULL,
    firing            BOOLEAN NOT NULL DEFAULT FALSE,
    since             TIMESTAMPTZ,            -- when it started firing
    last_value        DOUBLE PRECISION,
    last_notified_at  TIMESTAMPTZ,
    resolved_at       TIMESTAMPTZ,
    PRIMARY KEY (rule_id, host)
);

-- ---------- User servers (CloudPulse agent) ----------
-- Besides Node Exporter targets that Prometheus scrapes (kind 'exporter', added by admins),
-- any user can add their own server (kind 'agent'): a small script on that machine pushes
-- metrics to POST /api/ingest with a secret token. Only a SHA-256 hash of the token is stored.
-- Agent servers belong to their owner: only the owner (and admins) see them.
ALTER TABLE hosts ALTER COLUMN address DROP NOT NULL;
ALTER TABLE hosts ADD COLUMN IF NOT EXISTS kind TEXT NOT NULL DEFAULT 'exporter';
ALTER TABLE hosts ADD COLUMN IF NOT EXISTS owner_id BIGINT REFERENCES users(id) ON DELETE CASCADE;
ALTER TABLE hosts ADD COLUMN IF NOT EXISTS agent_token_hash TEXT;
ALTER TABLE hosts ADD COLUMN IF NOT EXISTS agent_info TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS uq_hosts_agent_token ON hosts (agent_token_hash) WHERE agent_token_hash IS NOT NULL;
DO $$
BEGIN
    ALTER TABLE hosts ADD CONSTRAINT hosts_kind_check CHECK (kind IN ('exporter', 'agent'));
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;
-- Metrics sent by an agent are stored with source 'agent'.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'metrics_source_check'
                   AND pg_get_constraintdef(oid) LIKE '%agent%') THEN
        ALTER TABLE metrics DROP CONSTRAINT IF EXISTS metrics_source_check;
        ALTER TABLE metrics ADD CONSTRAINT metrics_source_check
            CHECK (source IN ('prometheus', 'simulated', 'agent'));
    END IF;
END $$;
