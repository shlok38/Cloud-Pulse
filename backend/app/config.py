import logging
import os
import secrets
from dataclasses import dataclass

log = logging.getLogger("cloudpulse.config")


@dataclass(frozen=True)
class Settings:
    database_url: str
    kafka_bootstrap_servers: str
    kafka_topic: str
    kafka_consumer_group: str
    kafka_alerts_topic: str
    notifier_consumer_group: str
    alert_confirm_count: int
    prometheus_url: str
    targets_file: str
    kafka_checks_topic: str
    websites_file: str
    stale_after_seconds: int
    websites_per_user: int
    start_consumer: bool
    jwt_secret: str
    jwt_expire_minutes: int
    cookie_secure: bool
    allow_signup: bool
    admin_email: str
    admin_password: str
    admin_name: str
    app_base_url: str
    google_client_id: str
    google_client_secret: str
    google_redirect_uri: str
    smtp_host: str
    smtp_port: int
    smtp_username: str
    smtp_password: str
    smtp_from: str
    smtp_security: str  # "starttls", "ssl" or "none"
    notify_cooldown_minutes: int
    start_publisher: bool

    @property
    def google_enabled(self) -> bool:
        return bool(self.google_client_id and self.google_client_secret)

    @property
    def email_enabled(self) -> bool:
        return bool(self.smtp_host and self.smtp_from)


def _bool(name: str, default: str) -> bool:
    return os.getenv(name, default).strip().lower() in ("1", "true", "yes")


def load_settings() -> Settings:
    jwt_secret = os.getenv("JWT_SECRET", "").strip()
    if len(jwt_secret) < 32:
        # Still works, but every backend restart logs everyone out.
        log.warning("JWT_SECRET missing or shorter than 32 characters; using a random secret for this run")
        jwt_secret = secrets.token_urlsafe(48)
    # Public address of the website; used for links in emails and the Google redirect.
    app_base_url = os.getenv("APP_BASE_URL", "http://localhost:3000").strip().rstrip("/")

    return Settings(
        database_url=os.getenv(
            "DATABASE_URL",
            "postgresql://cloudpulse:cloudpulse_demo_password@localhost:5432/cloudpulse",
        ),
        kafka_bootstrap_servers=os.getenv("KAFKA_BOOTSTRAP_SERVERS", "localhost:9092"),
        kafka_topic=os.getenv("KAFKA_TOPIC", "cloudpulse.metrics"),
        kafka_consumer_group=os.getenv("KAFKA_CONSUMER_GROUP", "cloudpulse-backend"),
        kafka_alerts_topic=os.getenv("KAFKA_ALERTS_TOPIC", "cloudpulse.alerts"),
        notifier_consumer_group=os.getenv("NOTIFIER_CONSUMER_GROUP", "cloudpulse-notifier"),
        # How many readings in a row must agree before an alert opens, escalates or closes.
        alert_confirm_count=max(1, int(os.getenv("ALERT_CONFIRM_COUNT", "3"))),
        prometheus_url=os.getenv("PROMETHEUS_URL", "http://prometheus:9090").strip(),
        # JSON file shared with Prometheus (file_sd_configs). Empty = don't write one.
        targets_file=os.getenv("PROMETHEUS_TARGETS_FILE", "").strip(),
        kafka_checks_topic=os.getenv("KAFKA_CHECKS_TOPIC", "cloudpulse.checks"),
        # JSON list of websites, shared with the collector (which does the checks). Empty = off.
        websites_file=os.getenv("WEBSITES_FILE", "").strip(),
        stale_after_seconds=int(os.getenv("STALE_AFTER_SECONDS", "60")),
        websites_per_user=int(os.getenv("WEBSITES_PER_USER", "10")),
        start_consumer=_bool("START_CONSUMER", "true"),
        jwt_secret=jwt_secret,
        jwt_expire_minutes=int(os.getenv("JWT_EXPIRE_MINUTES", "480")),
        cookie_secure=_bool("COOKIE_SECURE", "false"),
        allow_signup=_bool("ALLOW_SIGNUP", "true"),
        admin_email=os.getenv("ADMIN_EMAIL", "").strip().lower(),
        admin_password=os.getenv("ADMIN_PASSWORD", ""),
        admin_name=os.getenv("ADMIN_NAME", "CloudPulse Admin").strip() or "CloudPulse Admin",
        app_base_url=app_base_url,
        google_client_id=os.getenv("GOOGLE_CLIENT_ID", "").strip(),
        google_client_secret=os.getenv("GOOGLE_CLIENT_SECRET", "").strip(),
        google_redirect_uri=os.getenv("GOOGLE_REDIRECT_URI", "").strip()
        or f"{app_base_url}/api/auth/google/callback",
        smtp_host=os.getenv("SMTP_HOST", "").strip(),
        smtp_port=int(os.getenv("SMTP_PORT", "587")),
        smtp_username=os.getenv("SMTP_USERNAME", "").strip(),
        # Gmail shows App Passwords as "abcd efgh ijkl mnop"; spaces are not part of the password.
        smtp_password=os.getenv("SMTP_PASSWORD", "").replace(" ", ""),
        smtp_from=os.getenv("SMTP_FROM", "").strip(),
        smtp_security=os.getenv("SMTP_SECURITY", "starttls").strip().lower(),
        notify_cooldown_minutes=int(os.getenv("NOTIFY_COOLDOWN_MINUTES", "15")),
        start_publisher=_bool("START_PUBLISHER", "true"),
    )
