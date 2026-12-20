"""Alert events through Kafka: the backend's outbox publisher and the notifier's consumer."""

import json
from datetime import datetime, timezone

import pytest

from app.alert_publisher import AlertPublisher, alert_event
from app.main import notifier_status
from app.notifier import AlertEventConsumer, parse_alert_event

ALERT = {
    "id": 7, "host": "web-1", "metric": "cpu_percent", "severity": "critical", "threshold": 90.0,
    "trigger_value": 95.5, "unit": "percent", "message": "cpu high",
    "triggered_at": datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc),
}


# ---------- publisher (backend -> Kafka) ----------

class FakeOutboxDB:
    def __init__(self, alerts):
        self.alerts = list(alerts)
        self.marked = []

    def unpublished_alerts(self, limit):
        return [a for a in self.alerts if a["id"] not in self.marked][:limit]

    def mark_alerts_published(self, ids):
        self.marked.extend(ids)


class FakeProducer:
    def __init__(self, fail=False):
        self.fail = fail
        self.sent = []
        self._callbacks = []

    def produce(self, topic, key, value, on_delivery):
        self.sent.append((topic, key, json.loads(value)))
        self._callbacks.append(on_delivery)

    def flush(self, _timeout):
        for cb in self._callbacks:
            cb("broker down" if self.fail else None, None)
        self._callbacks.clear()
        return 0


def test_alert_event_contract():
    ev = alert_event(ALERT)
    assert ev["type"] == "alert.opened"
    assert ev["alert_id"] == 7 and ev["severity"] == "critical"
    assert ev["triggered_at"] == "2026-12-20T10:00:00+00:00"


def test_publisher_publishes_then_marks():
    db, producer = FakeOutboxDB([ALERT]), FakeProducer()
    pub = AlertPublisher(db, "kafka:9092", "cloudpulse.alerts")
    assert pub.publish_once(producer) == 1
    topic, key, value = producer.sent[0]
    assert topic == "cloudpulse.alerts" and key == b"web-1" and value["alert_id"] == 7
    assert db.marked == [7]
    assert pub.publish_once(producer) == 0  # nothing left


def test_publisher_does_not_mark_when_kafka_fails():
    db, producer = FakeOutboxDB([ALERT]), FakeProducer(fail=True)
    pub = AlertPublisher(db, "kafka:9092", "cloudpulse.alerts")
    with pytest.raises(RuntimeError):
        pub.publish_once(producer)
    assert db.marked == []  # stays in the outbox, published again later


# ---------- notifier (Kafka -> emails) ----------

def raw_event(**changes):
    ev = alert_event(ALERT)
    ev.update(changes)
    return json.dumps(ev).encode()


def test_parse_alert_event_roundtrip():
    alert = parse_alert_event(raw_event())
    assert alert["id"] == 7 and alert["trigger_value"] == 95.5
    assert alert["triggered_at"] == ALERT["triggered_at"]


@pytest.mark.parametrize("raw", [
    b"not json",
    json.dumps({"type": "something.else"}).encode(),
    raw_event(severity="panic"),
    raw_event(host=None),
    raw_event(trigger_value="abc"),
    raw_event(triggered_at="yesterday"),
])
def test_parse_alert_event_rejects_bad_messages(raw):
    with pytest.raises(ValueError):
        parse_alert_event(raw)


class FakeQueueDB:
    def __init__(self, fail=False):
        self.fail = fail
        self.queued = []

    def queue_alert_emails(self, alert):
        if self.fail:
            raise ConnectionError("database down")
        self.queued.append(alert["id"])
        return 2


def test_notifier_queues_emails_for_valid_event():
    db = FakeQueueDB()
    c = AlertEventConsumer(db, "kafka:9092", "cloudpulse.alerts", "cloudpulse-notifier", email_enabled=True)
    c.handle(raw_event())
    assert db.queued == [7]
    assert c.stats["events_consumed"] == 1 and c.stats["emails_queued"] == 2


def test_notifier_skips_invalid_event_without_error():
    db = FakeQueueDB()
    c = AlertEventConsumer(db, "kafka:9092", "cloudpulse.alerts", "cloudpulse-notifier", email_enabled=True)
    c.handle(b"{broken")
    assert db.queued == [] and c.stats["events_invalid"] == 1


def test_notifier_does_nothing_when_email_off():
    db = FakeQueueDB()
    c = AlertEventConsumer(db, "kafka:9092", "cloudpulse.alerts", "cloudpulse-notifier", email_enabled=False)
    c.handle(raw_event())
    assert db.queued == [] and c.stats["events_consumed"] == 1


def test_notifier_raises_on_database_error_so_offset_is_not_committed():
    c = AlertEventConsumer(FakeQueueDB(fail=True), "kafka:9092", "cloudpulse.alerts", "cloudpulse-notifier",
                           email_enabled=True)
    with pytest.raises(ConnectionError):
        c.handle(raw_event())


# ---------- admin view of the notifier heartbeat ----------

class FakeStatusDB:
    def __init__(self, row):
        self.row = row

    def get_service_status(self, _name):
        return self.row


def test_notifier_status_never_started():
    assert notifier_status(FakeStatusDB(None)) == {"running": False, "last_seen": None}


def test_notifier_status_fresh_and_stale():
    info = {"consumer": {"connected": True, "events_consumed": 3}, "sender": {"sent": 5, "last_error": None}}
    fresh = notifier_status(FakeStatusDB({"last_seen": "t", "info": info, "age_seconds": 4.0}))
    assert fresh["running"] is True and fresh["events_consumed"] == 3 and fresh["sent"] == 5
    stale = notifier_status(FakeStatusDB({"last_seen": "t", "info": info, "age_seconds": 120.0}))
    assert stale["running"] is False
