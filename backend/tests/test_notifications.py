"""Email alerts: message building, SMTP sending, the retry worker and the settings API."""

import smtplib
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from test_auth import FakeUserDB

from app import main, notifications
from app.auth import LoginRateLimiter, hash_password
from app.main import app, get_db
from app.notifications import (
    EmailNotifier,
    SmtpConfig,
    build_alert_email,
    format_value,
    render_html,
    send_email,
)

WHEN = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)


def test_alert_email_content():
    subject, body = build_alert_email(host="web-1", metric="cpu_percent", severity="critical", value=95.25,
                                      threshold=90, unit="percent", triggered_at=WHEN,
                                      base_url="http://localhost:3000")
    assert subject == "[CloudPulse] CRITICAL: CPU usage on web-1 is 95.2 %"
    assert "threshold of 90.0 %" in body
    assert "2026-01-02 03:04:05 UTC" in body
    assert "http://localhost:3000/app/alerts" in body
    assert "http://localhost:3000/app/settings" in body


def test_subject_has_no_line_breaks():
    subject, _ = build_alert_email(host="bad\r\nBcc: x@y.z", metric="cpu_percent", severity="warning",
                                   value=80, threshold=70, unit="percent", triggered_at=WHEN, base_url="")
    assert "\n" not in subject and "\r" not in subject


def test_format_value_units():
    assert format_value(12.345, "percent") == "12.3 %"
    assert format_value(950, "bytes_per_second") == "950.0 B/s"
    assert format_value(52_000_000, "bytes_per_second") == "52.0 MB/s"


def test_html_is_escaped_and_links_clickable():
    out = render_html("<b>Subject</b>", "Value <script>\nhttp://localhost:3000/app/alerts")
    assert "<script>" not in out and "&lt;script&gt;" in out
    assert '<a href="http://localhost:3000/app/alerts">' in out


class FakeSMTP:
    instances = []

    def __init__(self, host, port, timeout=None):
        self.host, self.port, self.calls, self.sent = host, port, [], []
        FakeSMTP.instances.append(self)

    def starttls(self, context=None):
        self.calls.append("starttls")

    def login(self, user, password):
        self.calls.append(("login", user, password))

    def send_message(self, msg):
        self.sent.append(msg)

    def quit(self):
        self.calls.append("quit")


class Cfg:
    smtp_host, smtp_port, smtp_username, smtp_password = "smtp.gmail.com", 587, "me@gmail.com", "apppassword"
    smtp_from, smtp_security = "CloudPulse <me@gmail.com>", "starttls"


def test_send_email_uses_starttls_and_login(monkeypatch):
    FakeSMTP.instances.clear()
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    send_email(SmtpConfig(Cfg), "ada@gmail.com", "Hello", "Body text")
    smtp = FakeSMTP.instances[0]
    assert (smtp.host, smtp.port) == ("smtp.gmail.com", 587)
    assert smtp.calls[0] == "starttls"
    assert ("login", "me@gmail.com", "apppassword") in smtp.calls
    msg = smtp.sent[0]
    assert msg["To"] == "ada@gmail.com" and msg["Subject"] == "Hello"
    assert msg.is_multipart()  # plain text + HTML


def test_friendly_error_for_gmail_auth():
    err = smtplib.SMTPAuthenticationError(535, b"Username and Password not accepted")
    assert "App Password" in notifications.friendly_error(err)


class FakeOutbox:
    def __init__(self, rows):
        self.rows = rows
        self.sent, self.failed = [], []

    def claim_notifications(self, limit):
        rows, self.rows = self.rows, []
        return rows

    def mark_notification_sent(self, nid):
        self.sent.append(nid)

    def mark_notification_failed(self, nid, error, attempts, max_attempts):
        self.failed.append((nid, error, attempts, max_attempts))


class S:
    smtp_host, smtp_port, smtp_username, smtp_password = "mailpit", 1025, "", ""
    smtp_from, smtp_security = "CloudPulse <alerts@cloudpulse.local>", "none"


def test_worker_sends_and_retries():
    rows = [{"id": 1, "email": "ok@x.io", "subject": "s", "body": "b", "attempts": 1},
            {"id": 2, "email": "bad@x.io", "subject": "s", "body": "b", "attempts": 2}]
    outbox = FakeOutbox(rows)

    def sender(cfg, to, subject, body):
        if to == "bad@x.io":
            raise ConnectionRefusedError("refused")

    worker = EmailNotifier(outbox, S, sender=sender)
    assert worker.process_once() == 2
    assert outbox.sent == [1]
    assert outbox.failed[0][0] == 2 and outbox.failed[0][2] == 2
    assert "Cannot reach the mail server" in outbox.failed[0][1]
    assert worker.stats["sent"] == 1 and worker.stats["failed_attempts"] == 1


# ---------- settings API ----------

class FakeNotifDB(FakeUserDB):
    def __init__(self):
        super().__init__()
        self.queued = []

    def queue_test_email(self, user, subject, body, min_interval_seconds=60):
        if any(q[0] == user["id"] for q in self.queued):
            return False
        self.queued.append((user["id"], user["email"], subject))
        return True

    def list_user_notifications(self, uid, limit):
        return [{"id": i, "kind": "test", "subject": s} for i, (u, _, s) in enumerate(self.queued) if u == uid]


@pytest.fixture
def client(monkeypatch):
    fake = FakeNotifDB()
    fake.create_user("ada@gmail.com", "Ada", hash_password("Engine123", rounds=4))
    app.dependency_overrides[get_db] = lambda: fake
    main.login_limiter = LoginRateLimiter()
    monkeypatch.setattr(main, "settings", main.settings.__class__(**{
        **main.settings.__dict__, "smtp_host": "mailpit", "smtp_from": "alerts@cloudpulse.local"}))
    c = TestClient(app)
    assert c.post("/api/auth/login", json={"email": "ada@gmail.com", "password": "Engine123"}).status_code == 200
    yield c, fake
    app.dependency_overrides.clear()


def test_settings_default_off_and_update(client):
    c, fake = client
    body = c.get("/api/me/settings").json()
    assert body["email_alerts"] is False and body["email_enabled"] is True
    resp = c.put("/api/me/settings", json={"email_alerts": True, "alert_min_severity": "critical"})
    assert resp.status_code == 200
    assert fake.users[1]["email_alerts"] is True and fake.users[1]["alert_min_severity"] == "critical"


def test_settings_validation(client):
    c, _ = client
    assert c.put("/api/me/settings", json={"email_alerts": True, "alert_min_severity": "info"}).status_code == 422


def test_test_email_queued_and_rate_limited(client):
    c, fake = client
    first = c.post("/api/me/notifications/test")
    assert first.status_code == 202 and first.json()["to"] == "ada@gmail.com"
    assert c.post("/api/me/notifications/test").status_code == 429
    assert len(c.get("/api/me/notifications").json()["notifications"]) == 1


def test_test_email_when_smtp_not_configured(client, monkeypatch):
    c, _ = client
    monkeypatch.setattr(main, "settings", main.settings.__class__(**{**main.settings.__dict__, "smtp_host": ""}))
    assert c.post("/api/me/notifications/test").status_code == 503


def test_settings_require_login():
    app.dependency_overrides[get_db] = lambda: FakeNotifDB()
    try:
        assert TestClient(app).get("/api/me/settings").status_code == 401
    finally:
        app.dependency_overrides.clear()
