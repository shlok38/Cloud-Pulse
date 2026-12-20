"""Background thread that reads events from Kafka and stores them in PostgreSQL.

It subscribes to two topics with one consumer group (cloudpulse-backend):
  * cloudpulse.metrics - server metrics from the collector  -> table metrics (+ alerts)
  * cloudpulse.checks  - website check results               -> table website_checks (+ alerts)

Offsets are committed only AFTER the database write succeeds ("at-least-once").
If the same event is delivered twice, the UNIQUE event_id makes the second insert a no-op.
"""

import json
import logging
import threading
import time
from datetime import datetime, timezone

from confluent_kafka import Consumer, KafkaError
from pydantic import ValidationError

from .db import Database
from .models import MetricEvent, WebsiteCheckEvent

log = logging.getLogger("cloudpulse.consumer")


class MetricConsumer(threading.Thread):
    def __init__(self, db: Database, bootstrap: str, topic: str, group: str, checks_topic: str | None = None):
        super().__init__(name="kafka-consumer", daemon=True)
        self.db = db
        self.topic = topic
        self.checks_topic = checks_topic
        self.config = {
            "bootstrap.servers": bootstrap,
            "group.id": group,
            "auto.offset.reset": "earliest",
            "enable.auto.commit": False,
        }
        self._stop_event = threading.Event()
        self.stats = {
            "running": False,
            "connected": False,
            "messages_consumed": 0,
            "messages_stored": 0,
            "messages_invalid": 0,
            "checks_stored": 0,
            "last_message_at": None,
            "last_error": None,
        }

    def stop(self) -> None:
        self._stop_event.set()

    def run(self) -> None:
        self.stats["running"] = True
        # Make sure tables exist before consuming (covers a database that started late).
        while not self._stop_event.is_set() and not self.db.init_schema_with_retry(attempts=1, delay=3):
            pass
        while not self._stop_event.is_set():
            consumer = None
            try:
                consumer = Consumer(self.config)
                topics = [self.topic] + ([self.checks_topic] if self.checks_topic else [])
                consumer.subscribe(topics)
                log.info("Subscribed to Kafka topic(s) %s", ", ".join(topics))
                self._poll_loop(consumer)
            except Exception as exc:  # noqa: BLE001 - never let the thread die
                self.stats["connected"] = False
                self.stats["last_error"] = str(exc)
                log.exception("Consumer error, restarting in 5s")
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
                log.warning("Kafka error: %s", err)
                if err.fatal():
                    raise RuntimeError(str(err))
                time.sleep(1)  # e.g. topic not created yet; keep polling
                continue

            self.stats["connected"] = True
            self.stats["messages_consumed"] += 1
            self.stats["last_message_at"] = datetime.now(timezone.utc).isoformat()

            is_check = self.checks_topic is not None and msg.topic() == self.checks_topic
            try:
                model = WebsiteCheckEvent if is_check else MetricEvent
                event = model.model_validate(json.loads(msg.value()))
            except (json.JSONDecodeError, UnicodeDecodeError, TypeError, ValidationError) as exc:
                self.stats["messages_invalid"] += 1
                log.warning("Skipping invalid message at offset %s: %s", msg.offset(), exc)
                consumer.commit(message=msg, asynchronous=False)
                continue

            # Retry the same message until the database accepts it; do not skip data.
            while not self._stop_event.is_set():
                try:
                    if is_check:
                        result = self.db.store_check(event)
                        if result["inserted"]:
                            self.stats["checks_stored"] += 1
                        if result["alert"]:
                            log.info("ALERT opened: website %s is down (%s)", event.website, event.error)
                    else:
                        result = self.db.store_event(event)
                        if result["inserted"]:
                            self.stats["messages_stored"] += 1
                            # Users' own alert rules (only for new events, not Kafka re-deliveries)
                            for hit in self.db.evaluate_rules(event):
                                log.info("RULE fired: #%s %s on %s", hit["rule_id"], hit["name"], event.host)
                        if result["alert"]:
                            log.info("ALERT opened: %s %s=%s", result["alert"], event.metric, event.value)
                    self.stats["last_error"] = None  # healthy again
                    break
                except Exception as exc:  # noqa: BLE001
                    self.stats["last_error"] = f"database: {exc}"
                    log.warning("Database write failed, retrying in 3s: %s", exc)
                    self._stop_event.wait(3)
            else:
                return  # stopping; leave offset uncommitted so the message is re-read later

            consumer.commit(message=msg, asynchronous=False)
