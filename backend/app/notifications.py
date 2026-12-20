"""Email alerts.

Flow:  alert opens (db.store_event) -> rows in the `notifications` outbox table
       -> EmailNotifier thread claims pending rows -> sends over SMTP -> marks sent / retries.

Works with any SMTP server: Gmail (smtp.gmail.com:587 + App Password), or the
local Mailpit test inbox that docker-compose starts by default.
"""

import html
import logging
import smtplib
import ssl
import threading
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import make_msgid

log = logging.getLogger("cloudpulse.notifier")

MAX_ATTEMPTS = 5
METRIC_LABELS = {
    "cpu_percent": "CPU usage",
    "memory_percent": "Memory usage",
    "disk_percent": "Disk usage (/)",
    "network_bytes_per_sec": "Network throughput",
}


def format_value(value: float, unit: str) -> str:
    if unit == "percent":
        return f"{value:.1f} %"
    if unit == "bytes_per_second":
        for suffix in ("B/s", "KB/s", "MB/s"):
            if value < 1000:
                return f"{value:.1f} {suffix}"
            value /= 1000
        return f"{value:.2f} GB/s"
    return f"{value:g} {unit}"


def _one_line(text: str) -> str:
    """Email headers must not contain line breaks."""
    return " ".join(str(text).split())


def build_website_down_email(*, website: str, message: str, status_code: float, triggered_at,
                             base_url: str) -> tuple[str, str]:
    subject = _one_line(f"[CloudPulse] DOWN: website {website}")
    body = "\n".join([
        f"Website {website} is DOWN",
        "",
        message or f"Website {website} is not reachable.",
        "",
        f"Website:    {website}",
        f"HTTP code:  {int(status_code) if status_code else 'no response'}",
        f"Since:      {triggered_at:%Y-%m-%d %H:%M:%S} UTC",
        "",
        f"View websites: {base_url}/app/websites",
        "",
        "You receive this because email alerts are turned on for your CloudPulse account.",
        f"Change it in Settings: {base_url}/app/settings",
    ])
    return subject, body


def build_alert_email(*, host: str, metric: str, severity: str, value: float, threshold: float,
                      unit: str, triggered_at, base_url: str, message: str = "") -> tuple[str, str]:
    if metric == "website_down":
        return build_website_down_email(website=host, message=message, status_code=value,
                                        triggered_at=triggered_at, base_url=base_url)
    label = METRIC_LABELS.get(metric, metric)
    subject = _one_line(f"[CloudPulse] {severity.upper()}: {label} on {host} is {format_value(value, unit)}")
    body = "\n".join([
        f"{severity.upper()} alert on {host}",
        "",
        f"{label} reached {format_value(value, unit)}, at or above the {severity} threshold of "
        f"{format_value(threshold, unit)}.",
        "",
        f"Host:       {host}",
        f"Metric:     {label} ({metric})",
        f"Severity:   {severity}",
        f"Value:      {format_value(value, unit)}",
        f"Threshold:  {format_value(threshold, unit)}",
        f"Triggered:  {triggered_at:%Y-%m-%d %H:%M:%S} UTC",
        "",
        f"View alerts: {base_url}/app/alerts",
        "",
        "You receive this because email alerts are turned on for your CloudPulse account.",
        f"Change it in Settings: {base_url}/app/settings",
    ])
    return subject, body


def build_test_email(full_name: str, base_url: str) -> tuple[str, str]:
    subject = "[CloudPulse] Test email"
    body = "\n".join([
        f"Hi {full_name},",
        "",
        "This is a test email from CloudPulse. If you can read it, email alerts can reach your inbox.",
        "",
        f"Manage your alert settings: {base_url}/app/settings",
    ])
    return subject, body


def build_rule_email(*, full_name: str, rule_name: str, host: str, metric: str, operator: str,
                     threshold: float, duration_minutes: int, value: float, unit: str, since,
                     base_url: str) -> tuple[str, str]:
    """Email for one of the user's own alert rules."""
    label = METRIC_LABELS.get(metric, metric)
    held = f"for {duration_minutes} minute{'s' if duration_minutes != 1 else ''}" if duration_minutes else "now"
    subject = _one_line(f"[CloudPulse] Your rule \"{rule_name}\": {label} on {host} is {operator} "
                        f"{format_value(threshold, unit)}")
    body = "\n".join([
        f"Hi {full_name},",
        "",
        f"Your alert rule \"{rule_name}\" fired.",
        "",
        f"Server:    {host}",
        f"Metric:    {label}",
        f"Condition: {operator} {format_value(threshold, unit)} {held}",
        f"Current:   {format_value(value, unit)}",
        f"Since:     {since:%Y-%m-%d %H:%M:%S} UTC",
        "",
        "You'll get another email only after the value goes back to normal and the rule fires again.",
        "",
        f"Manage your rules: {base_url}/app/rules",
    ])
    return subject, body


def build_password_reset_email(*, full_name: str, link: str, minutes: int) -> tuple[str, str]:
    subject = "[CloudPulse] Reset your password"
    body = "\n".join([
        f"Hi {full_name},",
        "",
        "Someone (hopefully you) asked to reset the password of your CloudPulse account.",
        f"Open this link within {minutes} minutes to choose a new password:",
        "",
        link,
        "",
        "The link works once. If you didn't ask for this, ignore this email: your password stays the same.",
    ])
    return subject, body


def render_html(subject: str, body: str) -> str:
    """Simple, escaped HTML version of the plain-text body (links made clickable)."""
    lines = []
    for line in body.split("\n"):
        safe = html.escape(line)
        for word in line.split():
            if word.startswith(("http://", "https://")):
                safe = safe.replace(html.escape(word),
                                    f'<a href="{html.escape(word, quote=True)}">{html.escape(word)}</a>')
        lines.append(safe or "&nbsp;")
    rows = "<br>".join(lines)
    return f"""<!doctype html>
<html><body style="margin:0;background:#f6f8fb;font-family:Segoe UI,Arial,sans-serif;color:#0f172a">
<div style="max-width:560px;margin:24px auto;background:#fff;border:1px solid #e2e6ed;border-radius:12px">
  <div style="padding:16px 22px;border-bottom:1px solid #e2e6ed;font-weight:700;font-size:16px;color:#2563eb">
    CloudPulse</div>
  <div style="padding:22px;font-size:14px;line-height:1.6">
    <div style="font-weight:700;font-size:16px;margin-bottom:12px">{html.escape(subject)}</div>
    <div style="font-family:Consolas,monospace;font-size:13px">{rows}</div>
  </div>
</div></body></html>"""


class SmtpConfig:
    def __init__(self, settings):
        self.host = settings.smtp_host
        self.port = settings.smtp_port
        self.username = settings.smtp_username
        self.password = settings.smtp_password
        self.sender = settings.smtp_from
        self.security = settings.smtp_security


def send_email(cfg: SmtpConfig, to: str, subject: str, body: str) -> None:
    """Send one email. Raises an exception if the SMTP server refuses or is unreachable."""
    msg = EmailMessage()
    msg["From"] = cfg.sender
    msg["To"] = to
    msg["Subject"] = _one_line(subject)
    msg["Message-ID"] = make_msgid(domain="cloudpulse.local")
    msg.set_content(body)
    msg.add_alternative(render_html(subject, body), subtype="html")

    context = ssl.create_default_context()
    if cfg.security == "ssl":
        server = smtplib.SMTP_SSL(cfg.host, cfg.port, timeout=20, context=context)
    else:
        server = smtplib.SMTP(cfg.host, cfg.port, timeout=20)
    try:
        if cfg.security == "starttls":
            server.starttls(context=context)
        if cfg.username:
            server.login(cfg.username, cfg.password)
        server.send_message(msg)
    finally:
        try:
            server.quit()
        except Exception:  # noqa: BLE001
            pass


def friendly_error(exc: Exception) -> str:
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return ("SMTP login rejected. For Gmail use an App Password (Google Account > Security > "
                "App passwords), not your normal password.")
    if isinstance(exc, (ConnectionError, TimeoutError, OSError)) and not isinstance(exc, smtplib.SMTPException):
        return f"Cannot reach the mail server: {exc}"
    return f"{type(exc).__name__}: {exc}"[:500]


class EmailNotifier(threading.Thread):
    """Background worker that delivers queued notifications."""

    def __init__(self, db, settings, poll_seconds: float = 5.0, sender=send_email):
        super().__init__(name="email-notifier", daemon=True)
        self.db = db
        self.cfg = SmtpConfig(settings)
        self.poll_seconds = poll_seconds
        self.sender = sender
        self._stop_event = threading.Event()
        self.stats = {"running": False, "sent": 0, "failed_attempts": 0, "last_error": None, "last_sent_at": None}

    def stop(self) -> None:
        self._stop_event.set()

    def process_once(self) -> int:
        """Send one batch of pending emails. Returns how many were handled."""
        batch = self.db.claim_notifications(limit=20)
        for n in batch:
            try:
                self.sender(self.cfg, n["email"], n["subject"], n["body"])
                self.db.mark_notification_sent(n["id"])
                self.stats["sent"] += 1
                self.stats["last_sent_at"] = datetime.now(timezone.utc).isoformat()
                log.info("Email sent to %s: %s", n["email"], n["subject"])
            except Exception as exc:  # noqa: BLE001
                message = friendly_error(exc)
                self.db.mark_notification_failed(n["id"], message, n["attempts"], MAX_ATTEMPTS)
                self.stats["failed_attempts"] += 1
                self.stats["last_error"] = message
                log.warning("Email to %s failed (attempt %s/%s): %s", n["email"], n["attempts"],
                            MAX_ATTEMPTS, message)
        return len(batch)

    def run(self) -> None:
        self.stats["running"] = True
        try:
            self.db.reset_stuck_notifications()
        except Exception as exc:  # noqa: BLE001
            log.warning("Could not reset stuck notifications: %s", exc)
        while not self._stop_event.is_set():
            try:
                handled = self.process_once()
            except Exception as exc:  # noqa: BLE001 - database down etc.; try again later
                handled = 0
                self.stats["last_error"] = f"database: {exc}"
                log.warning("Notifier error: %s", exc)
            if handled == 0:
                self._stop_event.wait(self.poll_seconds)
        self.stats["running"] = False
