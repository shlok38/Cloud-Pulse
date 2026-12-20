"""Backend thread that sends new alerts to the Kafka topic cloudpulse.alerts.

This is the "transactional outbox" pattern:
  1. The Kafka consumer stores a metric and, if needed, opens an alert, in ONE database
     transaction. The new alert row has published_at = NULL.
  2. This thread regularly reads alerts with published_at = NULL, publishes each one to Kafka,
     waits until Kafka confirms, and only then sets published_at.

So an alert can never be lost between PostgreSQL and Kafka: if Kafka is down, the alerts stay
unpublished and are sent when it is back. If the backend crashes after publishing but before
marking, the alert is published again; the notifier ignores the repeat (unique index on
notifications(user_id, alert_id)).
"""

import json
import logging
import threading
from datetime import datetime, timezone

from confluent_kafka import KafkaException, Producer
from confluent_kafka.admin import AdminClient, NewTopic

log = logging.getLogger("cloudpulse.publisher")


def alert_event(alert: dict) -> dict:
    """The JSON message published for an opened alert (the contract the notifier reads)."""
    return {
        "type": "alert.opened",
        "alert_id": alert["id"],
        "host": alert["host"],
        "metric": alert["metric"],
        "severity": alert["severity"],
        "threshold": alert["threshold"],
        "trigger_value": alert["trigger_value"],
        "unit": alert["unit"],
        "message": alert["message"],
        "triggered_at": alert["triggered_at"].isoformat(),
    }


def ensure_topic(bootstrap: str, topic: str, timeout: float = 10.0) -> None:
    """Create the topic if missing. Raises if Kafka is unreachable (the caller retries)."""
    admin = AdminClient({"bootstrap.servers": bootstrap})
    if topic in admin.list_topics(timeout=timeout).topics:
        return
    try:
        admin.create_topics([NewTopic(topic, num_partitions=1, replication_factor=1)])[topic].result(timeout=15)
        log.info("Created Kafka topic '%s'", topic)
    except KafkaException as exc:
        if "TOPIC_ALREADY_EXISTS" not in str(exc):
            raise


class AlertPublisher(threading.Thread):
    def __init__(self, db, bootstrap: str, topic: str, poll_seconds: float = 2.0):
        super().__init__(name="alert-publisher", daemon=True)
        self.db = db
        self.bootstrap = bootstrap
        self.topic = topic
        self.poll_seconds = poll_seconds
        self._stop_event = threading.Event()
        self.stats = {"running": False, "topic": topic, "published": 0, "last_published_at": None,
                      "last_error": None}

    def stop(self) -> None:
        self._stop_event.set()

    def publish_once(self, producer) -> int:
        """Publish one batch of unpublished alerts. Returns how many were published."""
        alerts = self.db.unpublished_alerts(limit=50)
        if not alerts:
            return 0
        failures: list[str] = []

        def on_delivery(err, _msg):
            if err is not None:
                failures.append(str(err))

        for alert in alerts:
            producer.produce(self.topic, key=alert["host"].encode(),
                             value=json.dumps(alert_event(alert)).encode(), on_delivery=on_delivery)
        remaining = producer.flush(15)
        if remaining or failures:
            raise RuntimeError(f"Kafka did not confirm {remaining + len(failures)} alert event(s): "
                               f"{failures[0] if failures else 'timeout'}")
        self.db.mark_alerts_published([a["id"] for a in alerts])
        self.stats["published"] += len(alerts)
        self.stats["last_published_at"] = datetime.now(timezone.utc).isoformat()
        for a in alerts:
            log.info("Published alert %s (%s %s on %s) to %s", a["id"], a["severity"], a["metric"],
                     a["host"], self.topic)
        return len(alerts)

    def run(self) -> None:
        self.stats["running"] = True
        producer = None
        while not self._stop_event.is_set():
            try:
                if producer is None:
                    ensure_topic(self.bootstrap, self.topic)
                    producer = Producer({"bootstrap.servers": self.bootstrap, "acks": "all",
                                         "enable.idempotence": True})
                published = self.publish_once(producer)
                self.stats["last_error"] = None
            except Exception as exc:  # noqa: BLE001 - Kafka or database down; retry later
                published = 0
                self.stats["last_error"] = str(exc)
                log.warning("Alert publisher error, retrying: %s", exc)
                self._stop_event.wait(5)
            if published == 0:
                self._stop_event.wait(self.poll_seconds)
        if producer is not None:
            producer.flush(5)
        self.stats["running"] = False
