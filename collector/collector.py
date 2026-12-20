"""CloudPulse collector.

Every COLLECT_INTERVAL_SECONDS it:
  1. asks Prometheus for four metrics for EVERY monitored host (Node Exporter targets,
     grouped by their `host` label), or generates
     random values when COLLECTOR_MODE=simulated,
  2. turns each value into a normalized JSON "metric event",
  3. publishes the events to the Kafka topic KAFKA_TOPIC (key = host name).

The pure functions (parse_values_by_host, build_events, SimulatedSource) have no
network access so they can be unit-tested.
"""

from __future__ import annotations

import json
import logging
import math
import os
import random
import signal
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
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

# PromQL queries. Each returns ONE number PER MONITORED HOST: every Node Exporter target of
# job="node" carries a `host` label (set in prometheus.yml, or in the targets file the backend
# writes when an admin adds a server), and the queries group by it.
QUERIES: dict[str, str] = {
    "cpu_percent": '100 * (1 - avg by (host) (rate(node_cpu_seconds_total{job="node",mode="idle"}[1m])))',
    "memory_percent": (
        '100 * (1 - sum by (host) (node_memory_MemAvailable_bytes{job="node"})'
        ' / sum by (host) (node_memory_MemTotal_bytes{job="node"}))'
    ),
    "disk_percent": (
        '100 * (1 - sum by (host) (node_filesystem_avail_bytes{job="node",mountpoint="/"})'
        ' / sum by (host) (node_filesystem_size_bytes{job="node",mountpoint="/"}))'
    ),
    "network_bytes_per_sec": (
        'sum by (host) (rate(node_network_receive_bytes_total{job="node",device!="lo"}[1m]))'
        ' + sum by (host) (rate(node_network_transmit_bytes_total{job="node",device!="lo"}[1m]))'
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


def parse_values_by_host(payload: dict) -> dict[str, float]:
    """Extract {host: value} from a Prometheus vector response grouped `by (host)`.

    Series without a host label, and values that are not finite numbers, are skipped.
    """
    if not isinstance(payload, dict) or payload.get("status") != "success":
        return {}
    data = payload.get("data") or {}
    if data.get("resultType") != "vector" or not isinstance(data.get("result"), list):
        return {}
    values: dict[str, float] = {}
    for series in data["result"]:
        host = (series.get("metric") or {}).get("host")
        try:
            value = float((series.get("value") or [None, None])[1])
        except (TypeError, ValueError):
            continue
        if host and math.isfinite(value):
            values[host] = value
    return values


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

    def read_hosts(self) -> dict[str, dict[str, float | None]]:
        """Return {host: {metric: value}} for every host Prometheus currently has data for."""
        by_metric: dict[str, dict[str, float]] = {}
        for metric, query in QUERIES.items():
            try:
                resp = requests.get(f"{self.base_url}/api/v1/query", params={"query": query},
                                    timeout=self.timeout)
                resp.raise_for_status()
                by_metric[metric] = parse_values_by_host(resp.json())
            except (requests.RequestException, ValueError) as exc:
                log.warning("Prometheus query for %s failed: %s", metric, exc)
                by_metric[metric] = {}
        hosts = sorted({h for values in by_metric.values() for h in values})
        if not hosts:
            log.warning("No host metrics this cycle (Prometheus down or no Node Exporter reachable)")
        return {h: {metric: by_metric[metric].get(h) for metric in QUERIES} for h in hosts}


class SimulatedSource:
    """Random-walk demo values. Every event it produces is labelled source="simulated"."""

    source = "simulated"

    def __init__(self, seed: int | None = None, host: str = "simulated-host"):
        self.host = host
        self.rng = random.Random(seed)
        self.state = {"cpu_percent": 30.0, "memory_percent": 55.0, "disk_percent": 62.0,
                      "network_bytes_per_sec": 2_000_000.0}

    def read_hosts(self) -> dict[str, dict[str, float | None]]:
        return {self.host: self.read()}

    def read(self) -> dict[str, float | None]:
        s = self.state
        s["cpu_percent"] = min(max(s["cpu_percent"] + self.rng.uniform(-8, 8), 2), 99)
        s["memory_percent"] = min(max(s["memory_percent"] + self.rng.uniform(-3, 3), 20), 98)
        s["disk_percent"] = min(max(s["disk_percent"] + self.rng.uniform(-0.2, 0.3), 40), 95)
        s["network_bytes_per_sec"] = max(s["network_bytes_per_sec"] * self.rng.uniform(0.7, 1.4), 10_000)
        return dict(s)


# ---------- website checks ----------

USER_AGENT = "CloudPulse-Checker/1.0 (college monitoring project)"


def load_websites(path: str) -> list[dict]:
    """Read [{"name", "url"}] from the file the backend writes. Missing/broken file -> []."""
    if not path:
        return []
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        log.warning("Could not read websites file %s: %s", path, exc)
        return []
    if not isinstance(data, list):
        return []
    return [{"name": str(d["name"]), "url": str(d["url"])} for d in data
            if isinstance(d, dict) and d.get("name") and str(d.get("url", "")).startswith(("http://", "https://"))]


def describe_error(exc: Exception) -> str:
    """Short, human-readable reason a check failed."""
    if isinstance(exc, requests.exceptions.SSLError):
        return "SSL/TLS certificate problem"
    if isinstance(exc, requests.exceptions.ConnectTimeout):
        return "connection timed out"
    if isinstance(exc, requests.exceptions.ReadTimeout):
        return "no response before the timeout"
    if isinstance(exc, requests.exceptions.ConnectionError):
        text = str(exc)
        if "Name or service not known" in text or "getaddrinfo" in text or "NameResolution" in text:
            return "domain name not found (DNS)"
        if "refused" in text.lower():
            return "connection refused"
        return "could not connect"
    if isinstance(exc, requests.exceptions.TooManyRedirects):
        return "too many redirects"
    return f"{type(exc).__name__}"


def check_website(site: dict, timeout: float = 10.0, get=requests.get,
                  now: datetime | None = None) -> dict:
    """GET the URL once and return a check event. UP means a response with status < 400."""
    started = time.monotonic()
    status_code = None
    error = None
    try:
        resp = get(site["url"], timeout=timeout, allow_redirects=True, stream=True,
                   headers={"User-Agent": USER_AGENT})
        status_code = resp.status_code
        resp.close()  # only the status matters; don't download the page
        if status_code >= 400:
            error = f"HTTP {status_code}"
    except requests.RequestException as exc:
        error = describe_error(exc)
    elapsed_ms = round((time.monotonic() - started) * 1000, 1)
    return {
        "event_id": str(uuid.uuid4()),
        "website": site["name"],
        "url": site["url"],
        "up": error is None,
        "status_code": status_code,
        "response_ms": elapsed_ms if status_code is not None else None,
        "error": error,
        "checked_at": (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat(),
    }


class WebsiteChecker(threading.Thread):
    """Every `interval` seconds: check every website in the file, publish results to Kafka."""

    def __init__(self, producer, topic: str, websites_file: str, interval: float, stop: dict,
                 timeout: float = 10.0):
        super().__init__(name="website-checker", daemon=True)
        self.producer = producer
        self.topic = topic
        self.websites_file = websites_file
        self.interval = interval
        self.timeout = timeout
        self.stop = stop

    def run_once(self) -> list[dict]:
        sites = load_websites(self.websites_file)
        if not sites:
            return []
        with ThreadPoolExecutor(max_workers=min(8, len(sites))) as pool:
            events = list(pool.map(lambda s: check_website(s, self.timeout), sites))
        for event in events:
            self.producer.produce(self.topic, key=event["website"], value=json.dumps(event))
        self.producer.flush(10)
        log.info("Checked %d website(s): %s", len(events),
                 ", ".join(f"{e['website']}={'UP' if e['up'] else 'DOWN'}" for e in events))
        return events

    def run(self) -> None:
        while not self.stop["flag"]:
            started = time.monotonic()
            try:
                self.run_once()
            except Exception as exc:  # noqa: BLE001 - keep checking
                log.warning("Website check cycle failed: %s", exc)
            while not self.stop["flag"] and time.monotonic() - started < self.interval:
                time.sleep(0.5)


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
    host = os.getenv("MONITORED_HOST", "docker-host")  # only used in simulated mode
    mode = os.getenv("COLLECTOR_MODE", "prometheus").strip().lower()
    interval = max(float(os.getenv("COLLECT_INTERVAL_SECONDS", "10")), 1.0)

    if mode == "simulated":
        source = SimulatedSource(host=host)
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
    checks_topic = os.getenv("KAFKA_CHECKS_TOPIC", "cloudpulse.checks")
    websites_file = os.getenv("WEBSITES_FILE", "").strip()
    if websites_file:
        ensure_topic(bootstrap, checks_topic, stop)
        checker_producer = Producer({"bootstrap.servers": bootstrap, "client.id": "cloudpulse-checker",
                                     "acks": "all", "message.timeout.ms": 30000})
        check_interval = max(float(os.getenv("WEBSITE_CHECK_INTERVAL_SECONDS", "30")), 5.0)
        WebsiteChecker(checker_producer, checks_topic, websites_file, check_interval, stop).start()
        log.info("Website checks every %ss from %s, publishing to topic '%s'", check_interval,
                 websites_file, checks_topic)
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
        events = [event for h, values in source.read_hosts().items()
                  for event in build_events(values, host=h, source=source.source)]
        for event in events:
            try:
                producer.produce(topic, key=event["host"], value=json.dumps(event), on_delivery=on_delivery)
            except BufferError:
                log.warning("Producer queue full; dropping event %s", event["metric"])
            producer.poll(0)
        remaining = producer.flush(10)
        if remaining:
            log.warning("%d events still waiting for Kafka (broker unavailable?)", remaining)
        else:
            log.info("Published %d events: %s", len(events),
                     ", ".join(f"{e['host']}/{e['metric']}={e['value']}" for e in events) or "none")
        sleep_for = interval - (time.monotonic() - started)
        while sleep_for > 0 and not stop["flag"]:
            time.sleep(min(sleep_for, 0.5))
            sleep_for -= 0.5

    producer.flush(10)
    log.info("Collector stopped")


if __name__ == "__main__":
    main()
