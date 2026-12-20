"""CloudPulse collector.

Every COLLECT_INTERVAL_SECONDS it:
  1. asks Prometheus for four host metrics (from Node Exporter), or generates
     random values when COLLECTOR_MODE=simulated,
  2. turns each value into a normalized JSON "metric event",
  3. publishes the events to the Kafka topic KAFKA_TOPIC (key = host name).

The pure functions (parse_query_result, build_events, SimulatedSource) have no
network access so they can be unit-tested.
"""

from __future__ import annotations

import json
import logging
import math
import os
import random
import signal
import time
import uuid
from datetime import datetime, timezone

import requests
from confluent_kafka import KafkaException, Producer
from confluent_kafka.admin import AdminClient, NewTopic

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s collector: %(message)s")
log = logging.getLogger("collector")

# metric name -> unit. Must match backend/app/models.py METRIC_UNITS.
METRIC_UNITS: dict[str, str] = {
    "cpu_percent": "percent",
    "memory_percent": "percent",
    "disk_percent": "percent",
    "network_bytes_per_sec": "bytes_per_second",
}

# PromQL queries. Each returns a single number for the host scraped by job="node".
QUERIES: dict[str, str] = {
    "cpu_percent": '100 * (1 - avg(rate(node_cpu_seconds_total{job="node",mode="idle"}[1m])))',
    "memory_percent": (
        '100 * (1 - sum(node_memory_MemAvailable_bytes{job="node"})'
        ' / sum(node_memory_MemTotal_bytes{job="node"}))'
    ),
    "disk_percent": (
        '100 * (1 - sum(node_filesystem_avail_bytes{job="node",mountpoint="/"})'
        ' / sum(node_filesystem_size_bytes{job="node",mountpoint="/"}))'
    ),
    "network_bytes_per_sec": (
        'sum(rate(node_network_receive_bytes_total{job="node",device!="lo"}[1m]))'
        ' + sum(rate(node_network_transmit_bytes_total{job="node",device!="lo"}[1m]))'
    ),
}


def parse_query_result(payload: dict) -> float | None:
    """Extract one finite number from a Prometheus /api/v1/query response.

    Returns None when the response is an error, empty (metric missing), or not a number.
    """
    if not isinstance(payload, dict) or payload.get("status") != "success":
        return None
    data = payload.get("data") or {}
    result = data.get("result")
    if data.get("resultType") == "scalar" and isinstance(result, list) and len(result) == 2:
        raw = result[1]
    elif data.get("resultType") == "vector" and isinstance(result, list) and result:
        raw = (result[0].get("value") or [None, None])[1]
    else:
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def build_events(values: dict[str, float | None], host: str, source: str,
                 now: datetime | None = None) -> list[dict]:
    """Turn {metric: value} into normalized event dicts. Missing (None) metrics are skipped."""
    collected_at = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    events = []
    for metric, value in values.items():
        if metric not in METRIC_UNITS or value is None:
            continue
        unit = METRIC_UNITS[metric]
        if unit == "percent":
            value = min(max(value, 0.0), 100.0)  # tiny rounding errors can give -0.0001 etc.
        else:
            value = max(value, 0.0)
        events.append({
            "event_id": str(uuid.uuid4()),
            "host": host,
            "metric": metric,
            "value": round(value, 3),
            "unit": unit,
            "source": source,
            "collected_at": collected_at.isoformat(),
        })
    return events


class PrometheusSource:
    source = "prometheus"

    def __init__(self, base_url: str, timeout: float = 5.0):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def read(self) -> dict[str, float | None]:
        values: dict[str, float | None] = {}
        for metric, query in QUERIES.items():
            try:
                resp = requests.get(f"{self.base_url}/api/v1/query", params={"query": query},
                                    timeout=self.timeout)
                resp.raise_for_status()
                values[metric] = parse_query_result(resp.json())
            except (requests.RequestException, ValueError) as exc:
                log.warning("Prometheus query for %s failed: %s", metric, exc)
                values[metric] = None
            if values[metric] is None:
                log.warning("No value for %s this cycle (Prometheus down or metric missing)", metric)
        return values


class SimulatedSource:
    """Random-walk demo values. Every event it produces is labelled source="simulated"."""

    source = "simulated"

    def __init__(self, seed: int | None = None):
        self.rng = random.Random(seed)
        self.state = {"cpu_percent": 30.0, "memory_percent": 55.0, "disk_percent": 62.0,
                      "network_bytes_per_sec": 2_000_000.0}

    def read(self) -> dict[str, float | None]:
        s = self.state
        s["cpu_percent"] = min(max(s["cpu_percent"] + self.rng.uniform(-8, 8), 2), 99)
        s["memory_percent"] = min(max(s["memory_percent"] + self.rng.uniform(-3, 3), 20), 98)
        s["disk_percent"] = min(max(s["disk_percent"] + self.rng.uniform(-0.2, 0.3), 40), 95)
        s["network_bytes_per_sec"] = max(s["network_bytes_per_sec"] * self.rng.uniform(0.7, 1.4), 10_000)
        return dict(s)


def ensure_topic(bootstrap: str, topic: str, stop: dict) -> None:
    """Create the Kafka topic if it does not exist, retrying until Kafka is reachable."""
    admin = AdminClient({"bootstrap.servers": bootstrap})
    delay = 2
    while not stop["flag"]:
        try:
            existing = admin.list_topics(timeout=10).topics
            if topic in existing:
                log.info("Kafka topic '%s' already exists", topic)
                return
            futures = admin.create_topics([NewTopic(topic, num_partitions=1, replication_factor=1)])
            futures[topic].result(timeout=15)
            log.info("Created Kafka topic '%s'", topic)
            return
        except KafkaException as exc:
            if "TOPIC_ALREADY_EXISTS" in str(exc):
                return
            log.warning("Kafka not ready (%s); retrying in %ss", exc, delay)
        except Exception as exc:  # noqa: BLE001 - keep retrying on any startup error
            log.warning("Kafka not ready (%s); retrying in %ss", exc, delay)
        time.sleep(delay)
        delay = min(delay * 2, 30)


def main() -> None:
    bootstrap = os.getenv("KAFKA_BOOTSTRAP_SERVERS", "kafka:9092")
    topic = os.getenv("KAFKA_TOPIC", "cloudpulse.metrics")
    host = os.getenv("MONITORED_HOST", "docker-host")
    mode = os.getenv("COLLECTOR_MODE", "prometheus").strip().lower()
    interval = max(float(os.getenv("COLLECT_INTERVAL_SECONDS", "10")), 1.0)

    if mode == "simulated":
        source = SimulatedSource()
        log.warning("COLLECTOR_MODE=simulated: values are RANDOM DEMO DATA, not real metrics")
    elif mode == "prometheus":
        source = PrometheusSource(os.getenv("PROMETHEUS_URL", "http://prometheus:9090"))
    else:
        raise SystemExit(f"Invalid COLLECTOR_MODE '{mode}' (use 'prometheus' or 'simulated')")

    stop = {"flag": False}

    def handle_signal(signum, _frame):
        log.info("Received signal %s, shutting down", signum)
        stop["flag"] = True

    signal.signal(signal.SIGTERM, handle_signal)
    signal.signal(signal.SIGINT, handle_signal)

    ensure_topic(bootstrap, topic, stop)
    producer = Producer({
        "bootstrap.servers": bootstrap,
        "client.id": "cloudpulse-collector",
        "acks": "all",
        "message.timeout.ms": 30000,
    })

    def on_delivery(err, msg):
        if err is not None:
            log.error("Delivery failed for %s: %s", msg.key(), err)

    log.info("Collecting every %ss from %s, publishing to topic '%s'", interval, source.source, topic)
    while not stop["flag"]:
        started = time.monotonic()
        events = build_events(source.read(), host=host, source=source.source)
        for event in events:
            try:
                producer.produce(topic, key=host, value=json.dumps(event), on_delivery=on_delivery)
            except BufferError:
                log.warning("Producer queue full; dropping event %s", event["metric"])
            producer.poll(0)
        remaining = producer.flush(10)
        if remaining:
            log.warning("%d events still waiting for Kafka (broker unavailable?)", remaining)
        else:
            log.info("Published %d events: %s", len(events),
                     ", ".join(f"{e['metric']}={e['value']}" for e in events) or "none")
        sleep_for = interval - (time.monotonic() - started)
        while sleep_for > 0 and not stop["flag"]:
            time.sleep(min(sleep_for, 0.5))
            sleep_for -= 0.5

    producer.flush(10)
    log.info("Collector stopped")


if __name__ == "__main__":
    main()
