"""CloudPulse notifier: a separate service that turns alert events into emails.

Run with:  python -m app.notifier   (the `notifier` service in docker-compose.yml)

Event flow:
    backend (AlertPublisher) --> Kafka topic cloudpulse.alerts --> this service
                                                                    1. queue emails in PostgreSQL
                                                                    2. send them over SMTP

It has its OWN consumer group (cloudpulse-notifier), so Kafka keeps its own read position for
it. If this service is stopped, alert events wait in Kafka; when it starts again it continues
where it left off and the emails still go out. The backend does not need to know this service
exists, which is the point of putting an event stream between them.
"""

import json
import logging
import signal
import threading
from datetime import datetime, timezone
from pathlib import Path

from confluent_kafka import Consumer, KafkaError

from .config import load_settings
from .db import Database
from .notifications import EmailNotifier

log = logging.getLogger("cloudpulse.notifier")
HEARTBEAT_FILE = Path("/tmp/notifier-heartbeat")  # read by the Docker health check
REQUIRED = ("alert_id", "host", "metric", "severity", "threshold", "trigger_value", "unit", "triggered_at")


def parse_alert_event(raw: bytes) -> dict:
    """Turn a Kafka message into the alert dict the database layer expects. Raises ValueError."""
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError, TypeError) as exc:
        raise ValueError(f"not JSON: {exc}") from exc
    if not isinstance(data, dict) or data.get("type") != "alert.opened":
        raise ValueError("not an alert.opened event")
    missing = [k for k in REQUIRED if data.get(k) is None]
    if missing:
        raise ValueError(f"missing fields: {', '.join(missing)}")
    if data["severity"] not in ("warning", "critical"):
        raise ValueError(f"unknown severity {data['severity']!r}")
    try:
        triggered_at = datetime.fromisoformat(str(data["triggered_at"]))
        return {
            "id": int(data["alert_id"]),
            "host": str(data["host"]),
            "metric": str(data["metric"]),
            "severity": data["severity"],
            "threshold": float(data["threshold"]),
            "trigger_value": float(data["trigger_value"]),
            "unit": str(data["unit"]),
            "triggered_at": triggered_at,
            "message": str(data.get("message") or "")[:500],
        }
    except (TypeError, ValueError) as exc:
        raise ValueError(f"bad field value: {exc}") from exc


class AlertEventConsumer(threading.Thread):
    """Reads cloudpulse.alerts and queues emails. Commits the Kafka offset only after the DB write."""

    def __init__(self, db: Database, bootstrap: str, topic: str, group: str, email_enabled: bool):
        super().__init__(name="alert-consumer", daemon=True)
        self.db = db
        self.topic = topic
        self.email_enabled = email_enabled
        self.config = {
            "bootstrap.servers": bootstrap,
            "group.id": group,
            "auto.offset.reset": "earliest",
            "enable.auto.commit": False,
        }
        self._stop_event = threading.Event()
        self.stats = {"running": False, "connected": False, "topic": topic, "group": group,
                      "events_consumed": 0, "emails_queued": 0, "events_invalid": 0,
                      "last_event_at": None, "last_error": None}

    def stop(self) -> None:
        self._stop_event.set()

    def handle(self, raw: bytes) -> None:
        """Process one message. Raises only for database errors (the caller retries)."""
        try:
            alert = parse_alert_event(raw)
        except ValueError as exc:
            self.stats["events_invalid"] += 1
            log.warning("Skipping invalid alert event: %s", exc)
            return
        self.stats["events_consumed"] += 1
        self.stats["last_event_at"] = datetime.now(timezone.utc).isoformat()
        if not self.email_enabled:
            log.info("Alert %s received; email is not configured, nothing to send", alert["id"])
            return
        queued = self.db.queue_alert_emails(alert)
        self.stats["emails_queued"] += queued
        log.info("Alert %s (%s %s on %s): queued %d email(s)", alert["id"], alert["severity"],
                 alert["metric"], alert["host"], queued)

    def run(self) -> None:
        self.stats["running"] = True
        while not self._stop_event.is_set():
            consumer = None
            try:
                consumer = Consumer(self.config)
                consumer.subscribe([self.topic])
                log.info("Subscribed to Kafka topic '%s' as group '%s'", self.topic, self.config["group.id"])
                self._poll_loop(consumer)
            except Exception as exc:  # noqa: BLE001 - never let the thread die
                self.stats["connected"] = False
                self.stats["last_error"] = str(exc)
                log.exception("Alert consumer error, restarting in 5s")
                self._stop_event.wait(5)
            finally:
                if consumer is not None:
                    try:
                        consumer.close()
                    except Exception:  # noqa: BLE001
                        pass
        self.stats["running"] = False

    def _poll_loop(self, consumer: Consumer) -> None:
        while not self._stop_event.is_set():
            msg = consumer.poll(1.0)
            if msg is None:
                continue
            if msg.error():
                err = msg.error()
                if err.code() == KafkaError._PARTITION_EOF:
                    continue
                self.stats["last_error"] = str(err)
                if err.fatal():
                    raise RuntimeError(str(err))
                self._stop_event.wait(1)  # e.g. topic not created yet
                continue
            self.stats["connected"] = True
            while not self._stop_event.is_set():
                try:
                    self.handle(msg.value())
                    self.stats["last_error"] = None
                    break
                except Exception as exc:  # noqa: BLE001 - database down; keep the event
                    self.stats["last_error"] = f"database: {exc}"
                    log.warning("Could not queue emails, retrying in 3s: %s", exc)
                    self._stop_event.wait(3)
            else:
                return  # stopping; offset not committed, the event is read again next start
            consumer.commit(message=msg, asynchronous=False)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = load_settings()
    db = Database(settings.database_url, notify_cooldown_minutes=settings.notify_cooldown_minutes,
                  app_base_url=settings.app_base_url)
    db.open()

    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())

    log.info("Waiting for the database schema (created by the backend)...")
    while not stop.is_set() and not db.schema_ready():
        stop.wait(3)

    consumer = AlertEventConsumer(db, settings.kafka_bootstrap_servers, settings.kafka_alerts_topic,
                                  settings.notifier_consumer_group, settings.email_enabled)
    consumer.start()
    sender = None
    if settings.email_enabled:
        sender = EmailNotifier(db, settings)
        sender.start()
        log.info("Email sending enabled via %s:%s", settings.smtp_host, settings.smtp_port)
    else:
        log.info("Email sending disabled (set SMTP_HOST and SMTP_FROM to enable)")

    while not stop.is_set():
        HEARTBEAT_FILE.touch()
        info = {"consumer": dict(consumer.stats), "sender": dict(sender.stats) if sender else None,
                "email_enabled": settings.email_enabled}
        try:
            db.set_service_status("notifier", info)
        except Exception as exc:  # noqa: BLE001
            log.warning("Could not write heartbeat: %s", exc)
        stop.wait(5)

    log.info("Stopping notifier")
    for worker in (consumer, sender):
        if worker is not None:
            worker.stop()
            worker.join(timeout=10)
    db.close()


if __name__ == "__main__":
    main()
