"""PostgreSQL access. All queries use parameters (%s), never string formatting."""

import logging
import time
from pathlib import Path

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from .alerting import classify, confirmed_level, plan_alert_action, rule_condition_met
from .models import MetricEvent, WebsiteCheckEvent
from .notifications import build_alert_email, build_rule_email

log = logging.getLogger("cloudpulse.db")
SCHEMA_PATH = Path(__file__).with_name("schema.sql")
QUERY_TIMEOUT = 5.0  # seconds to wait for a pooled connection before failing with 503


class Database:
    def __init__(self, url: str, *, alert_confirm_count: int = 3, notify_cooldown_minutes: int = 15,
                 app_base_url: str = "http://localhost:3000"):
        self.alert_confirm_count = max(1, alert_confirm_count)
        self.notify_cooldown_minutes = notify_cooldown_minutes
        self.app_base_url = app_base_url
        self.pool = ConnectionPool(
            url,
            min_size=1,
            max_size=5,
            open=False,
            kwargs={"row_factory": dict_row, "options": "-c TimeZone=UTC", "connect_timeout": 5},
        )

    def open(self) -> None:
        self.pool.open(wait=False)

    def close(self) -> None:
        self.pool.close()

    # ---------- setup ----------

    def init_schema(self) -> None:
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            conn.execute(SCHEMA_PATH.read_text(encoding="utf-8"))

    def init_schema_with_retry(self, attempts: int = 15, delay: float = 2.0) -> bool:
        for attempt in range(1, attempts + 1):
            try:
                self.init_schema()
                log.info("Database schema ready")
                return True
            except Exception as exc:  # noqa: BLE001
                log.warning("Database not ready (attempt %d/%d): %s", attempt, attempts, exc)
                time.sleep(delay)
        return False

    def ping(self) -> bool:
        try:
            with self.pool.connection(timeout=2) as conn:
                conn.execute("SELECT 1")
            return True
        except Exception:  # noqa: BLE001
            return False

    # ---------- write path (called by the Kafka consumer) ----------

    def store_event(self, event: MetricEvent) -> dict:
        """Insert one metric and update alerts, in a single transaction.

        Returns {"inserted": bool, "level": str|None, "alert": str|None}.
        Duplicate event_ids (Kafka re-delivery) are ignored.
        """
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn, conn.transaction():
            row = conn.execute(
                """
                INSERT INTO metrics (event_id, host, metric, value, unit, source, collected_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (event_id) DO NOTHING
                RETURNING id
                """,
                (event.event_id, event.host, event.metric, event.value, event.unit,
                 event.source, event.collected_at),
            ).fetchone()
            if row is None:
                return {"inserted": False, "level": None, "alert": None}

            th = conn.execute(
                "SELECT warning, critical FROM thresholds WHERE metric = %s", (event.metric,)
            ).fetchone()
            if th is None:
                return {"inserted": True, "level": None, "alert": None}

            level = classify(event.value, th["warning"], th["critical"])
            active = conn.execute(
                """
                SELECT id, severity FROM alerts
                WHERE host = %s AND metric = %s AND status = 'active'
                FOR UPDATE
                """,
                (event.host, event.metric),
            ).fetchone()
            # Flapping protection: decide from the last N readings, not just this one.
            recent = conn.execute(
                """
                SELECT value FROM metrics WHERE host = %s AND metric = %s
                ORDER BY collected_at DESC, id DESC LIMIT %s
                """,
                (event.host, event.metric, self.alert_confirm_count),
            ).fetchall()
            recent_levels = [classify(r["value"], th["warning"], th["critical"]) for r in recent]
            active_severity = active["severity"] if active else None
            target = confirmed_level(active_severity, recent_levels, self.alert_confirm_count)
            action = plan_alert_action(active_severity, target)

            if action.update_existing:
                conn.execute(
                    "UPDATE alerts SET last_value = %s, last_seen_at = %s WHERE id = %s",
                    (event.value, event.collected_at, active["id"]),
                )
            if action.resolve_existing:
                conn.execute(
                    """
                    UPDATE alerts SET status = 'resolved', resolved_at = %s,
                                      last_value = %s, last_seen_at = %s
                    WHERE id = %s
                    """,
                    (event.collected_at, event.value, event.collected_at, active["id"]),
                )
            if action.open_new:
                threshold = th[action.open_new]
                message = (f"{event.metric} on {event.host} is {event.value:g} {event.unit}, "
                           f"at or above the {action.open_new} threshold of {threshold:g} {event.unit}")
                # published_at stays NULL: the alerts table doubles as an "outbox". The
                # AlertPublisher thread sends unpublished alerts to Kafka after this commits.
                conn.execute(
                    """
                    INSERT INTO alerts (host, metric, severity, threshold, trigger_value, last_value,
                                        unit, message, triggered_at, last_seen_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (event.host, event.metric, action.open_new, threshold, event.value, event.value,
                     event.unit, message, event.collected_at, event.collected_at),
                )
            return {"inserted": True, "level": level, "alert": action.open_new}

    # ---------- alert outbox (backend -> Kafka topic cloudpulse.alerts) ----------

    def unpublished_alerts(self, limit: int = 50) -> list[dict]:
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            return conn.execute(
                """
                SELECT id, host, metric, severity, threshold, trigger_value, unit, message, triggered_at
                FROM alerts WHERE published_at IS NULL ORDER BY id LIMIT %s
                """,
                (limit,),
            ).fetchall()

    def mark_alerts_published(self, alert_ids: list[int]) -> None:
        if not alert_ids:
            return
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            conn.execute("UPDATE alerts SET published_at = now() WHERE id = ANY(%s)", (alert_ids,))

    # ---------- notifier service (reads cloudpulse.alerts, queues emails) ----------

    def queue_alert_emails(self, alert: dict) -> int:
        """Queue one email per opted-in user for an alert event. Returns how many were queued.

        Safe to call twice for the same alert (Kafka re-delivery): the unique index on
        (user_id, alert_id) turns repeats into no-ops. Skips users whose minimum severity is
        'critical' when this is a warning, and users who already got an email for the same
        host/metric/severity within the cooldown window (stops a flapping value flooding inboxes).
        """
        subject, body = build_alert_email(
            host=alert["host"], metric=alert["metric"], severity=alert["severity"],
            value=alert["trigger_value"], threshold=alert["threshold"], unit=alert["unit"],
            triggered_at=alert["triggered_at"], base_url=self.app_base_url, message=alert.get("message") or "")
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            cur = conn.execute(
                """
                INSERT INTO notifications (user_id, email, kind, alert_id, host, metric, severity, subject, body)
                SELECT u.id, u.email, 'alert', %(alert_id)s, %(host)s, %(metric)s, %(severity)s,
                       %(subject)s, %(body)s
                FROM users u
                WHERE u.is_active AND u.email_alerts
                  AND (u.alert_min_severity = 'warning' OR %(severity)s = 'critical')
                  -- website alerts go to the site's owner, server alerts to the server's owner;
                  -- shared servers (no owner, e.g. docker-host) only alert admins
                  AND CASE WHEN %(metric)s = 'website_down'
                           THEN u.id = (SELECT w.owner_id FROM websites w WHERE w.name = %(host)s)
                           ELSE COALESCE((SELECT h.owner_id FROM hosts h WHERE h.name = %(host)s) = u.id,
                                         u.role = 'admin') END
                  AND NOT EXISTS (
                      SELECT 1 FROM notifications n
                      WHERE n.user_id = u.id AND n.kind = 'alert' AND n.host = %(host)s
                        AND n.metric = %(metric)s AND n.severity = %(severity)s
                        AND n.alert_id <> %(alert_id)s
                        AND n.created_at > now() - make_interval(mins => %(cooldown)s))
                ON CONFLICT (user_id, alert_id) WHERE alert_id IS NOT NULL DO NOTHING
                """,
                {"alert_id": alert["id"], "host": alert["host"], "metric": alert["metric"],
                 "severity": alert["severity"], "subject": subject, "body": body,
                 "cooldown": self.notify_cooldown_minutes},
            )
            return cur.rowcount

    def schema_ready(self) -> bool:
        """True once the backend has created the tables this release needs."""
        try:
            with self.pool.connection(timeout=2) as conn:
                conn.execute("SELECT published_at FROM alerts LIMIT 0")
                conn.execute("SELECT name FROM service_status LIMIT 0")
            return True
        except Exception:  # noqa: BLE001
            return False

    def set_service_status(self, name: str, info: dict) -> None:
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            conn.execute(
                """
                INSERT INTO service_status (name, last_seen, info) VALUES (%s, now(), %s)
                ON CONFLICT (name) DO UPDATE SET last_seen = now(), info = EXCLUDED.info
                """,
                (name, Jsonb(info)),
            )

    def get_service_status(self, name: str) -> dict | None:
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            return conn.execute(
                """
                SELECT last_seen, info, EXTRACT(EPOCH FROM now() - last_seen)::float AS age_seconds
                FROM service_status WHERE name = %s
                """,
                (name,),
            ).fetchone()

    # ---------- read path (called by the REST API) ----------

    def latest_metrics(self) -> list[dict]:
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            return conn.execute(
                """
                SELECT DISTINCT ON (host, metric)
                       host, metric, value, unit, source, collected_at
                FROM metrics
                ORDER BY host, metric, collected_at DESC
                """
            ).fetchall()

    def history(self, metric: str, minutes: int, limit: int, host: str | None = None,
                only: list[str] | None = None) -> list[dict]:
        """Recent points, oldest first. With `only`, just those hosts (a regular user's own servers)."""
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            return conn.execute(
                """
                SELECT host, value, unit, source, collected_at FROM (
                    SELECT host, value, unit, source, collected_at
                    FROM metrics
                    WHERE metric = %(metric)s AND collected_at >= now() - make_interval(mins => %(minutes)s)
                      AND (%(host)s::text IS NULL OR host = %(host)s)
                      AND (%(all)s OR host = ANY(%(only)s))
                    ORDER BY collected_at DESC
                    LIMIT %(limit)s
                ) recent
                ORDER BY collected_at ASC
                """,
                {"metric": metric, "minutes": minutes, "limit": limit, "host": host,
                 "all": only is None, "only": only or []},
            ).fetchall()

    def list_alerts(self, status: str, limit: int, host: str | None = None,
                    viewer_id: int | None = None) -> list[dict]:
        """Alerts, newest first. With viewer_id (a non-admin user), only alerts of that user's
        own websites and own servers are returned."""
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            return conn.execute(
                """
                SELECT * FROM alerts a
                WHERE (%(status)s = 'all' OR a.status = %(status)s)
                  AND (%(host)s::text IS NULL OR a.host = %(host)s)
                  AND (%(viewer)s::bigint IS NULL
                       OR (a.metric = 'website_down' AND EXISTS (
                               SELECT 1 FROM websites w WHERE w.name = a.host AND w.owner_id = %(viewer)s))
                       OR (a.metric <> 'website_down' AND EXISTS (
                               SELECT 1 FROM hosts h WHERE h.name = a.host AND h.owner_id = %(viewer)s)))
                ORDER BY a.triggered_at DESC, a.id DESC LIMIT %(limit)s
                """,
                {"status": status, "host": host, "limit": limit, "viewer": viewer_id},
            ).fetchall()

    def get_thresholds(self) -> list[dict]:
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            return conn.execute(
                "SELECT metric, unit, warning, critical, updated_at FROM thresholds ORDER BY metric"
            ).fetchall()

    def update_threshold(self, metric: str, warning: float, critical: float) -> dict | None:
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            return conn.execute(
                """
                UPDATE thresholds SET warning = %s, critical = %s, updated_at = now()
                WHERE metric = %s
                RETURNING metric, unit, warning, critical, updated_at
                """,
                (warning, critical, metric),
            ).fetchone()

    def count_metrics(self) -> int:
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            return conn.execute("SELECT count(*) AS n FROM metrics").fetchone()["n"]

    def system_stats(self) -> dict:
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            return conn.execute(
                """
                SELECT (SELECT count(*) FROM metrics)                          AS metrics,
                       (SELECT min(collected_at) FROM metrics)                 AS first_metric_at,
                       (SELECT max(collected_at) FROM metrics)                 AS last_metric_at,
                       (SELECT count(*) FROM alerts)                           AS alerts_total,
                       (SELECT count(*) FROM alerts WHERE status = 'active')   AS alerts_active,
                       (SELECT count(*) FROM users)                            AS users_total,
                       (SELECT count(*) FROM users WHERE role = 'admin')       AS admins,
                       pg_size_pretty(pg_database_size(current_database()))    AS database_size
                """
            ).fetchone()

    # ---------- users ----------

    USER_COLUMNS = ("id, email, full_name, role, is_active, created_at, last_login_at, avatar_url, "
                    "email_alerts, alert_min_severity, "
                    "(password_hash IS NOT NULL) AS has_password, (google_sub IS NOT NULL) AS google_linked, "
                    "password_changed_at")

    def create_user(self, email: str, full_name: str, password_hash: str, role: str = "user") -> dict | None:
        """Returns the new user, or None if the email is already registered."""
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            return conn.execute(
                f"""
                INSERT INTO users (email, full_name, password_hash, role)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT ((lower(email))) DO NOTHING
                RETURNING {self.USER_COLUMNS}
                """,
                (email, full_name, password_hash, role),
            ).fetchone()

    def get_user_by_email(self, email: str) -> dict | None:
        """Includes password_hash: only for the login check."""
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            return conn.execute(
                f"SELECT {self.USER_COLUMNS}, password_hash FROM users WHERE lower(email) = lower(%s)",
                (email,),
            ).fetchone()

    def get_user_by_id(self, user_id: int) -> dict | None:
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            return conn.execute(
                f"SELECT {self.USER_COLUMNS} FROM users WHERE id = %s", (user_id,)
            ).fetchone()

    def list_users(self) -> list[dict]:
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            return conn.execute(
                f"SELECT {self.USER_COLUMNS} FROM users ORDER BY created_at, id"
            ).fetchall()

    def update_user(self, user_id: int, role: str | None, is_active: bool | None) -> dict | None:
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            return conn.execute(
                f"""
                UPDATE users SET role = COALESCE(%s, role), is_active = COALESCE(%s, is_active)
                WHERE id = %s
                RETURNING {self.USER_COLUMNS}
                """,
                (role, is_active, user_id),
            ).fetchone()

    def delete_user(self, user_id: int) -> bool:
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            return conn.execute("DELETE FROM users WHERE id = %s", (user_id,)).rowcount > 0

    def count_active_admins(self) -> int:
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            return conn.execute(
                "SELECT count(*) AS n FROM users WHERE role = 'admin' AND is_active"
            ).fetchone()["n"]

    def touch_login(self, user_id: int) -> None:
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            conn.execute("UPDATE users SET last_login_at = now() WHERE id = %s", (user_id,))

    # ---------- Google accounts ----------

    def get_user_by_google_sub(self, sub: str) -> dict | None:
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            return conn.execute(
                f"SELECT {self.USER_COLUMNS} FROM users WHERE google_sub = %s", (sub,)
            ).fetchone()

    def link_google(self, user_id: int, sub: str, avatar_url: str | None) -> dict | None:
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            return conn.execute(
                f"""
                UPDATE users SET google_sub = %s, avatar_url = COALESCE(%s, avatar_url)
                WHERE id = %s
                RETURNING {self.USER_COLUMNS}
                """,
                (sub, avatar_url, user_id),
            ).fetchone()

    def create_google_user(self, email: str, full_name: str, sub: str, avatar_url: str | None) -> dict | None:
        """New account without a password. None if the email is already registered."""
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            return conn.execute(
                f"""
                INSERT INTO users (email, full_name, password_hash, role, google_sub, avatar_url)
                VALUES (%s, %s, NULL, 'user', %s, %s)
                ON CONFLICT ((lower(email))) DO NOTHING
                RETURNING {self.USER_COLUMNS}
                """,
                (email, full_name, sub, avatar_url),
            ).fetchone()

    # ---------- per-user settings and notifications ----------

    def update_settings(self, user_id: int, email_alerts: bool, alert_min_severity: str) -> dict | None:
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            return conn.execute(
                f"""
                UPDATE users SET email_alerts = %s, alert_min_severity = %s WHERE id = %s
                RETURNING {self.USER_COLUMNS}
                """,
                (email_alerts, alert_min_severity, user_id),
            ).fetchone()

    # ---------- profile, password change and password reset ----------

    def update_profile(self, user_id: int, full_name: str) -> dict | None:
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            return conn.execute(
                f"UPDATE users SET full_name = %s WHERE id = %s RETURNING {self.USER_COLUMNS}",
                (full_name, user_id),
            ).fetchone()

    def get_password_hash(self, user_id: int) -> str | None:
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            row = conn.execute("SELECT password_hash FROM users WHERE id = %s", (user_id,)).fetchone()
            return row["password_hash"] if row else None

    def set_password(self, user_id: int, password_hash: str) -> dict | None:
        """Store a new password, end older sessions and cancel unused reset links."""
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn, conn.transaction():
            user = conn.execute(
                f"""
                UPDATE users SET password_hash = %s, password_changed_at = now() WHERE id = %s
                RETURNING {self.USER_COLUMNS}
                """,
                (password_hash, user_id),
            ).fetchone()
            conn.execute("UPDATE password_resets SET used_at = now() WHERE user_id = %s AND used_at IS NULL",
                         (user_id,))
            return user

    def create_password_reset(self, user: dict, token_hash: str, minutes: int, subject: str, body: str,
                              max_per_hour: int = 3) -> bool:
        """Store a reset token and queue its email. False if the user asked too often."""
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn, conn.transaction():
            recent = conn.execute(
                "SELECT count(*) AS n FROM password_resets "
                "WHERE user_id = %s AND created_at > now() - interval '1 hour'",
                (user["id"],),
            ).fetchone()["n"]
            if recent >= max_per_hour:
                return False
            conn.execute(
                "INSERT INTO password_resets (user_id, token_hash, expires_at) "
                "VALUES (%s, %s, now() + make_interval(mins => %s))",
                (user["id"], token_hash, minutes),
            )
            conn.execute(
                "INSERT INTO notifications (user_id, email, kind, subject, body) "
                "VALUES (%s, %s, 'password_reset', %s, %s)",
                (user["id"], user["email"], subject, body),
            )
            return True

    def use_password_reset(self, token_hash: str, password_hash: str) -> dict | None:
        """Set a new password with a valid reset token. Returns the user, or None if the token
        is unknown, used or expired. The token is marked used in the same transaction."""
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn, conn.transaction():
            row = conn.execute(
                """
                UPDATE password_resets SET used_at = now()
                WHERE token_hash = %s AND used_at IS NULL AND expires_at > now()
                RETURNING user_id
                """,
                (token_hash,),
            ).fetchone()
            if row is None:
                return None
            user = conn.execute(
                f"""
                UPDATE users SET password_hash = %s, password_changed_at = now()
                WHERE id = %s AND is_active
                RETURNING {self.USER_COLUMNS}
                """,
                (password_hash, row["user_id"]),
            ).fetchone()
            if user is None:
                return None
            conn.execute("UPDATE password_resets SET used_at = now() WHERE user_id = %s AND used_at IS NULL",
                         (row["user_id"],))
            return user

    # ---------- personal alert rules ----------

    RULE_COLUMNS = ("r.id, r.user_id, r.name, r.metric, r.host, r.operator, r.threshold, "
                    "r.duration_minutes, r.enabled, r.created_at, r.updated_at")

    def list_rules(self, user_id: int) -> list[dict]:
        """The user's rules, each with the servers it is currently firing on."""
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            return conn.execute(
                f"""
                SELECT {self.RULE_COLUMNS},
                       COALESCE(json_agg(json_build_object('host', s.host, 'since', s.since,
                                                           'value', s.last_value))
                                FILTER (WHERE s.firing), '[]') AS firing,
                       max(s.last_notified_at) AS last_notified_at
                FROM alert_rules r
                LEFT JOIN alert_rule_state s ON s.rule_id = r.id
                WHERE r.user_id = %s
                GROUP BY r.id
                ORDER BY r.created_at, r.id
                """,
                (user_id,),
            ).fetchall()

    def count_rules(self, user_id: int) -> int:
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            return conn.execute("SELECT count(*) AS n FROM alert_rules WHERE user_id = %s",
                                (user_id,)).fetchone()["n"]

    def get_rule(self, rule_id: int, user_id: int) -> dict | None:
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            return conn.execute(
                f"SELECT {self.RULE_COLUMNS} FROM alert_rules r WHERE r.id = %s AND r.user_id = %s",
                (rule_id, user_id),
            ).fetchone()

    def add_rule(self, user_id: int, rule: dict) -> dict:
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            return conn.execute(
                """
                INSERT INTO alert_rules (user_id, name, metric, host, operator, threshold, duration_minutes, enabled)
                VALUES (%(user_id)s, %(name)s, %(metric)s, %(host)s, %(operator)s, %(threshold)s,
                        %(duration_minutes)s, %(enabled)s)
                RETURNING id, user_id, name, metric, host, operator, threshold, duration_minutes, enabled,
                          created_at, updated_at
                """,
                {**rule, "user_id": user_id},
            ).fetchone()

    def update_rule(self, rule_id: int, user_id: int, rule: dict) -> dict | None:
        """Replace a rule's settings. Its firing state is cleared, so it is re-checked from scratch."""
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn, conn.transaction():
            row = conn.execute(
                """
                UPDATE alert_rules SET name = %(name)s, metric = %(metric)s, host = %(host)s,
                       operator = %(operator)s, threshold = %(threshold)s,
                       duration_minutes = %(duration_minutes)s, enabled = %(enabled)s, updated_at = now()
                WHERE id = %(id)s AND user_id = %(user_id)s
                RETURNING id, user_id, name, metric, host, operator, threshold, duration_minutes, enabled,
                          created_at, updated_at
                """,
                {**rule, "id": rule_id, "user_id": user_id},
            ).fetchone()
            if row is not None:
                conn.execute("DELETE FROM alert_rule_state WHERE rule_id = %s", (rule_id,))
            return row

    def delete_rule(self, rule_id: int, user_id: int) -> bool:
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            row = conn.execute("DELETE FROM alert_rules WHERE id = %s AND user_id = %s RETURNING id",
                               (rule_id, user_id)).fetchone()
            return row is not None

    def evaluate_rules(self, event: MetricEvent) -> list[dict]:
        """Check every enabled rule that matches this event's metric and server.

        Called by the Kafka consumer after a new metric event is stored. A rule that starts
        firing queues one email to its owner (unless one was sent within the cooldown); it
        can only email again after the value went back to normal. Returns the rules that
        started firing.
        """
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn, conn.transaction():
            rules = conn.execute(
                f"""
                SELECT {self.RULE_COLUMNS}, u.email, u.full_name
                FROM alert_rules r JOIN users u ON u.id = r.user_id
                WHERE r.enabled AND u.is_active AND r.metric = %s AND (r.host IS NULL OR r.host = %s)
                  -- own servers only; admins may also watch shared servers (no owner)
                  AND COALESCE((SELECT h.owner_id FROM hosts h WHERE h.name = %s),
                               CASE WHEN u.role = 'admin' THEN r.user_id END) = r.user_id
                """,
                (event.metric, event.host, event.host),
            ).fetchall()
            if not rules:
                return []
            window = max(r["duration_minutes"] for r in rules) + 1
            readings = [
                (row["collected_at"], row["value"]) for row in conn.execute(
                    """
                    SELECT collected_at, value FROM metrics
                    WHERE host = %s AND metric = %s AND collected_at <= %s
                      AND collected_at > %s - make_interval(mins => %s)
                    ORDER BY collected_at
                    """,
                    (event.host, event.metric, event.collected_at, event.collected_at, window),
                ).fetchall()
            ]
            fired = []
            for rule in rules:
                met = rule_condition_met(readings, rule["operator"], rule["threshold"],
                                         rule["duration_minutes"], event.collected_at)
                state = conn.execute(
                    "SELECT firing, last_notified_at FROM alert_rule_state "
                    "WHERE rule_id = %s AND host = %s FOR UPDATE",
                    (rule["id"], event.host),
                ).fetchone()
                firing = bool(state and state["firing"])
                if met and not firing:
                    last = state["last_notified_at"] if state else None
                    notify = last is None or (event.collected_at - last).total_seconds() >= \
                        self.notify_cooldown_minutes * 60
                    conn.execute(
                        """
                        INSERT INTO alert_rule_state (rule_id, host, firing, since, last_value, last_notified_at)
                        VALUES (%(rule)s, %(host)s, TRUE, %(now)s, %(value)s, CASE WHEN %(notify)s THEN %(now)s END)
                        ON CONFLICT (rule_id, host) DO UPDATE SET
                            firing = TRUE, since = %(now)s, last_value = %(value)s, resolved_at = NULL,
                            last_notified_at = CASE WHEN %(notify)s THEN %(now)s
                                                    ELSE alert_rule_state.last_notified_at END
                        """,
                        {"rule": rule["id"], "host": event.host, "now": event.collected_at,
                         "value": event.value, "notify": notify},
                    )
                    if notify:
                        subject, body = build_rule_email(
                            full_name=rule["full_name"], rule_name=rule["name"], host=event.host,
                            metric=event.metric, operator=rule["operator"], threshold=rule["threshold"],
                            duration_minutes=rule["duration_minutes"], value=event.value, unit=event.unit,
                            since=event.collected_at, base_url=self.app_base_url)
                        conn.execute(
                            "INSERT INTO notifications (user_id, email, kind, host, metric, subject, body) "
                            "VALUES (%s, %s, 'rule', %s, %s, %s, %s)",
                            (rule["user_id"], rule["email"], event.host, event.metric, subject, body),
                        )
                    fired.append({"rule_id": rule["id"], "name": rule["name"], "notified": notify})
                elif met:
                    conn.execute("UPDATE alert_rule_state SET last_value = %s WHERE rule_id = %s AND host = %s",
                                 (event.value, rule["id"], event.host))
                elif firing:
                    conn.execute(
                        "UPDATE alert_rule_state SET firing = FALSE, resolved_at = %s, last_value = %s "
                        "WHERE rule_id = %s AND host = %s",
                        (event.collected_at, event.value, rule["id"], event.host),
                    )
            return fired

    def queue_test_email(self, user: dict, subject: str, body: str, min_interval_seconds: int = 60) -> bool:
        """Queue a test email. False if the user already asked for one within the interval."""
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            row = conn.execute(
                """
                INSERT INTO notifications (user_id, email, kind, subject, body)
                SELECT %(id)s, %(email)s, 'test', %(subject)s, %(body)s
                WHERE NOT EXISTS (
                    SELECT 1 FROM notifications
                    WHERE user_id = %(id)s AND kind = 'test'
                      AND created_at > now() - make_interval(secs => %(secs)s))
                RETURNING id
                """,
                {"id": user["id"], "email": user["email"], "subject": subject, "body": body,
                 "secs": min_interval_seconds},
            ).fetchone()
            return row is not None

    def list_user_notifications(self, user_id: int, limit: int) -> list[dict]:
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            return conn.execute(
                """
                SELECT id, kind, subject, email, status, attempts, last_error, created_at, sent_at
                FROM notifications WHERE user_id = %s ORDER BY created_at DESC, id DESC LIMIT %s
                """,
                (user_id, limit),
            ).fetchall()

    def claim_notifications(self, limit: int) -> list[dict]:
        """Mark up to `limit` due emails as 'sending' and return them (safe with several workers)."""
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            return conn.execute(
                """
                UPDATE notifications SET status = 'sending', attempts = attempts + 1
                WHERE id IN (
                    SELECT id FROM notifications
                    WHERE status = 'pending' AND next_attempt_at <= now()
                    ORDER BY id LIMIT %s
                    FOR UPDATE SKIP LOCKED)
                RETURNING id, email, subject, body, attempts, created_at
                """,
                (limit,),
            ).fetchall()

    def mark_notification_sent(self, notification_id: int) -> None:
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            conn.execute(
                "UPDATE notifications SET status = 'sent', sent_at = now(), last_error = NULL WHERE id = %s",
                (notification_id,),
            )

    def mark_notification_failed(self, notification_id: int, error: str, attempts: int, max_attempts: int) -> None:
        """Retry later with growing delays (1, 2, 4, 8 min), or give up after max_attempts."""
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            conn.execute(
                """
                UPDATE notifications
                SET status = CASE WHEN %(attempts)s >= %(max)s THEN 'failed' ELSE 'pending' END,
                    last_error = %(error)s,
                    next_attempt_at = now() + make_interval(mins => power(2, %(attempts)s - 1)::int)
                WHERE id = %(id)s
                """,
                {"attempts": attempts, "max": max_attempts, "error": error[:500], "id": notification_id},
            )

    def reset_stuck_notifications(self) -> None:
        """Emails left in 'sending' (backend stopped mid-send) go back to the queue."""
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            conn.execute("UPDATE notifications SET status = 'pending' WHERE status = 'sending'")

    def notification_stats(self) -> dict:
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            row = conn.execute(
                """
                SELECT count(*) FILTER (WHERE status = 'pending')  AS pending,
                       count(*) FILTER (WHERE status = 'sent')     AS sent,
                       count(*) FILTER (WHERE status = 'failed')   AS failed,
                       (SELECT count(*) FROM users WHERE email_alerts AND is_active) AS subscribers,
                       (SELECT last_error FROM notifications WHERE last_error IS NOT NULL
                        ORDER BY id DESC LIMIT 1) AS last_error
                FROM notifications
                """
            ).fetchone()
            return dict(row)

    # ---------- monitored hosts ----------

    def list_hosts(self, viewer_id: int | None = None) -> list[dict]:
        """All servers, or with viewer_id only the servers that user added."""
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            return conn.execute(
                """
                SELECT h.id, h.name, h.address, h.builtin, h.kind, h.owner_id, u.email AS owner_email,
                       h.agent_info, h.created_by, h.created_at,
                       (SELECT max(collected_at) FROM metrics m WHERE m.host = h.name) AS last_metric_at
                FROM hosts h LEFT JOIN users u ON u.id = h.owner_id
                WHERE %(viewer)s::bigint IS NULL OR h.owner_id = %(viewer)s
                ORDER BY h.builtin DESC, h.owner_id NULLS FIRST, h.name
                """,
                {"viewer": viewer_id},
            ).fetchall()

    def add_agent_host(self, name: str, owner_id: int, created_by: str, token_hash: str) -> dict | None:
        """A user's own server that pushes metrics with the agent. None if the name is taken."""
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            return conn.execute(
                """
                INSERT INTO hosts (name, kind, owner_id, created_by, agent_token_hash)
                VALUES (%s, 'agent', %s, %s, %s)
                ON CONFLICT DO NOTHING
                RETURNING id, name, kind, owner_id, created_by, created_at
                """,
                (name, owner_id, created_by, token_hash),
            ).fetchone()

    def count_agent_hosts(self, owner_id: int) -> int:
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            return conn.execute("SELECT count(*) AS n FROM hosts WHERE kind = 'agent' AND owner_id = %s",
                                (owner_id,)).fetchone()["n"]

    def set_agent_token(self, name: str, token_hash: str) -> bool:
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            row = conn.execute("UPDATE hosts SET agent_token_hash = %s WHERE name = %s AND kind = 'agent' "
                               "RETURNING id", (token_hash, name)).fetchone()
            return row is not None

    def host_for_agent_token(self, token_hash: str) -> dict | None:
        """The agent server a token belongs to, if its owner's account is active."""
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            return conn.execute(
                """
                SELECT h.id, h.name, h.owner_id FROM hosts h JOIN users u ON u.id = h.owner_id
                WHERE h.agent_token_hash = %s AND h.kind = 'agent' AND u.is_active
                """,
                (token_hash,),
            ).fetchone()

    def set_agent_info(self, name: str, info: str | None) -> None:
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            conn.execute("UPDATE hosts SET agent_info = %s WHERE name = %s AND agent_info IS DISTINCT FROM %s",
                         (info, name, info))

    def add_host(self, name: str, address: str, created_by: str) -> dict | None:
        """Returns the new host, or None if the name or address is already used."""
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            return conn.execute(
                """
                INSERT INTO hosts (name, address, created_by) VALUES (%s, %s, %s)
                ON CONFLICT DO NOTHING
                RETURNING id, name, address, builtin, created_by, created_at
                """,
                (name, address, created_by),
            ).fetchone()

    def get_host(self, name: str) -> dict | None:
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            return conn.execute(
                "SELECT id, name, address, builtin, kind, owner_id FROM hosts WHERE name = %s", (name,)
            ).fetchone()

    def delete_host(self, name: str) -> bool:
        """Remove a (non-built-in) host and resolve its active alerts. Metric history is kept."""
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn, conn.transaction():
            row = conn.execute("DELETE FROM hosts WHERE name = %s AND NOT builtin RETURNING id",
                               (name,)).fetchone()
            if row is None:
                return False
            conn.execute(
                """
                UPDATE alerts SET status = 'resolved', resolved_at = now()
                WHERE host = %s AND status = 'active'
                """,
                (name,),
            )
            return True

    # ---------- website checks ----------

    def store_check(self, event: WebsiteCheckEvent) -> dict:
        """Insert one website check and open/resolve the "website down" alert, in one transaction.

        A website counts as DOWN only after the last N checks (ALERT_CONFIRM_COUNT) all failed,
        and as recovered only after N successful checks, like the metric alerts.
        Returns {"inserted": bool, "alert": "critical"|None}.
        """
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn, conn.transaction():
            row = conn.execute(
                """
                INSERT INTO website_checks (event_id, website, url, up, status_code, response_ms, error, checked_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (event_id) DO NOTHING
                RETURNING id
                """,
                (event.event_id, event.website, event.url, event.up, event.status_code, event.response_ms,
                 event.error, event.checked_at),
            ).fetchone()
            if row is None:
                return {"inserted": False, "alert": None}
            registered = conn.execute("SELECT 1 FROM websites WHERE name = %s", (event.website,)).fetchone()
            if registered is None:
                return {"inserted": True, "alert": None}  # removed meanwhile: keep the data, no alerts

            recent = conn.execute(
                "SELECT up FROM website_checks WHERE website = %s ORDER BY checked_at DESC, id DESC LIMIT %s",
                (event.website, self.alert_confirm_count),
            ).fetchall()
            levels = ["ok" if r["up"] else "critical" for r in recent]
            active = conn.execute(
                """
                SELECT id, severity FROM alerts
                WHERE host = %s AND metric = 'website_down' AND status = 'active'
                FOR UPDATE
                """,
                (event.website,),
            ).fetchone()
            active_severity = active["severity"] if active else None
            action = plan_alert_action(active_severity,
                                       confirmed_level(active_severity, levels, self.alert_confirm_count))
            value = float(event.status_code or 0)
            if action.update_existing:
                conn.execute("UPDATE alerts SET last_value = %s, last_seen_at = %s WHERE id = %s",
                             (value, event.checked_at, active["id"]))
            if action.resolve_existing:
                conn.execute(
                    """
                    UPDATE alerts SET status = 'resolved', resolved_at = %s, last_value = %s, last_seen_at = %s
                    WHERE id = %s
                    """,
                    (event.checked_at, value, event.checked_at, active["id"]),
                )
            if action.open_new:
                reason = event.error or "not reachable"
                message = f"Website {event.website} ({event.url}) is DOWN: {reason}"
                conn.execute(
                    """
                    INSERT INTO alerts (host, metric, severity, threshold, trigger_value, last_value,
                                        unit, message, triggered_at, last_seen_at)
                    VALUES (%s, 'website_down', 'critical', 0, %s, %s, 'status', %s, %s, %s)
                    """,
                    (event.website, value, value, message, event.checked_at, event.checked_at),
                )
            return {"inserted": True, "alert": action.open_new}

    def list_websites(self, owner_id: int | None = None) -> list[dict]:
        """Websites with their latest check, 24 h uptime, 1 h average response time and alert state.

        owner_id limits the list to one user's websites; None returns all (admins, checker file).
        """
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            return conn.execute(
                """
                SELECT w.id, w.name, w.url, w.owner_id, w.created_by, w.created_at,
                       last.up AS last_up, last.status_code AS last_status_code,
                       last.response_ms AS last_response_ms, last.error AS last_error,
                       last.checked_at AS last_checked_at,
                       stats.uptime_24h, stats.checks_24h, recent.avg_response_ms_1h,
                       EXISTS (SELECT 1 FROM alerts a WHERE a.host = w.name AND a.metric = 'website_down'
                               AND a.status = 'active') AS down_alert
                FROM websites w
                LEFT JOIN LATERAL (
                    SELECT up, status_code, response_ms, error, checked_at FROM website_checks c
                    WHERE c.website = w.name ORDER BY checked_at DESC, id DESC LIMIT 1) last ON TRUE
                LEFT JOIN LATERAL (
                    SELECT round(100.0 * avg(up::int), 2)::float AS uptime_24h, count(*) AS checks_24h
                    FROM website_checks c
                    WHERE c.website = w.name AND checked_at >= now() - interval '24 hours') stats ON TRUE
                LEFT JOIN LATERAL (
                    SELECT round(avg(response_ms)::numeric, 1)::float AS avg_response_ms_1h
                    FROM website_checks c
                    WHERE c.website = w.name AND up AND checked_at >= now() - interval '1 hour') recent ON TRUE
                WHERE %(owner)s::bigint IS NULL OR w.owner_id = %(owner)s
                ORDER BY w.name
                """,
                {"owner": owner_id},
            ).fetchall()

    def website_history(self, name: str, minutes: int, limit: int = 2000) -> list[dict]:
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            return conn.execute(
                """
                SELECT up, status_code, response_ms, error, checked_at FROM (
                    SELECT up, status_code, response_ms, error, checked_at FROM website_checks
                    WHERE website = %s AND checked_at >= now() - make_interval(mins => %s)
                    ORDER BY checked_at DESC LIMIT %s) recent
                ORDER BY checked_at ASC
                """,
                (name, minutes, limit),
            ).fetchall()

    def add_website(self, name: str, url: str, owner_id: int, created_by: str) -> dict | None:
        """Insert a website; None if the name is taken or this owner already checks this URL."""
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            return conn.execute(
                """
                INSERT INTO websites (name, url, owner_id, created_by) VALUES (%s, %s, %s, %s)
                ON CONFLICT DO NOTHING
                RETURNING id, name, url, owner_id, created_by, created_at
                """,
                (name, url, owner_id, created_by),
            ).fetchone()

    def get_website(self, name: str) -> dict | None:
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            return conn.execute("SELECT id, name, url, owner_id FROM websites WHERE name = %s",
                                (name,)).fetchone()

    def count_websites(self, owner_id: int) -> int:
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            return conn.execute("SELECT count(*) AS n FROM websites WHERE owner_id = %s",
                                (owner_id,)).fetchone()["n"]

    def delete_website(self, name: str) -> bool:
        """Remove a website and resolve its active alert. Check history is kept."""
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn, conn.transaction():
            row = conn.execute("DELETE FROM websites WHERE name = %s RETURNING id", (name,)).fetchone()
            if row is None:
                return False
            conn.execute(
                """
                UPDATE alerts SET status = 'resolved', resolved_at = now()
                WHERE host = %s AND metric = 'website_down' AND status = 'active'
                """,
                (name,),
            )
            return True

    # ---------- audit log ----------

    def add_audit(self, actor_email: str | None, action: str, detail: str = "") -> None:
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            conn.execute(
                "INSERT INTO audit_log (actor_email, action, detail) VALUES (%s, %s, %s)",
                (actor_email, action, detail[:500]),
            )

    def list_audit(self, limit: int) -> list[dict]:
        with self.pool.connection(timeout=QUERY_TIMEOUT) as conn:
            return conn.execute(
                "SELECT id, actor_email, action, detail, created_at FROM audit_log "
                "ORDER BY created_at DESC, id DESC LIMIT %s",
                (limit,),
            ).fetchall()
